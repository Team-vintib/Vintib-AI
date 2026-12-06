"""개인화 추천 오프라인 평가 — 인메모리 최근접, 기준선, 상수 스윕, 리포트.

PoC 코드다(프로덕션 아님). 설계·채택 규칙: `docs/plans/AI/CH038-rec-eval-cleanup.md` 2단계.

운영과 같은 `profile` 함수(`weigh_signals` → `build_clusters` → 묶음별 최근접 → `merge`)를 그대로
부르고, 최근접 조회만 numpy 인메모리(`InMemoryIndex`)로 바꾼다. 운영의 후보 필터는 없다 — 가린
상품은 대개 이미 팔려 후보가 아니라서 운영 함수로는 잴 수 없기 때문이다(계획 사실 3).

실행:
    python run_rec_eval.py --embeddings artifacts/embeddings.npz [--signals artifacts/signals.csv] \
        --personas 3000 --seeds 3 --out artifacts/
"""

from __future__ import annotations

import argparse
import csv
import itertools
import math
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

_AI_ROOT = Path(__file__).resolve().parents[3]
if str(_AI_ROOT) not in sys.path:
    sys.path.insert(0, str(_AI_ROOT))

import rec_eval_data as data  # noqa: E402
import rec_eval_metrics as metrics  # noqa: E402
from app.recommend.personalize import profile  # noqa: E402

KS = (8, 20, 60)
REPORT_K = 20  # 채택 규칙은 k=20 기준이다.

HALF_LIVES = (7.0, 14.0, 30.0, 60.0, math.inf)
CLUSTER_THRESHOLDS = (0.60, 0.65, 0.70, 0.75, 0.80)
MIN_SCORES = (0.45, 0.50, 0.55, 0.60)
WEIGHT_SETS: dict[str, dict[str, float]] = {
    "current": dict(profile.TYPE_WEIGHTS),
    "equal": {t: 1.0 for t in profile.TYPE_WEIGHTS},
}

# 데이터에 시각이 없을 때(합성만 돌릴 때) 쓰는 고정 기준 시각 — 재현성을 위해 고정한다.
FIXED_NOW = datetime(2026, 1, 1, tzinfo=UTC)
# 채택 규칙(계획 2.6)
MIN_GAIN = 0.02
MAX_ILD_DROP = 0.05
MIN_REAL_MEMBERS = 30

METRIC_KEYS = ("sim_hit", "cat_hit", "exact_hit", "ild", "near_dup", "shortage", "coverage")


@dataclass(frozen=True)
class EvalConfig:
    half_life_days: float
    cluster_threshold: float
    min_score: float
    type_weights: Mapping[str, float]
    max_clusters: int = profile.MAX_CLUSTERS


CURRENT = EvalConfig(
    half_life_days=profile.HALF_LIFE_DAYS,
    cluster_threshold=profile.CLUSTER_SIMILARITY_THRESHOLD,
    min_score=profile.MIN_SCORE,
    type_weights=profile.TYPE_WEIGHTS,
)


class InMemoryIndex:
    """운영 `find_nearest`의 인메모리 대용. 후보 필터는 없다(전체가 후보)."""

    def __init__(self, catalog: data.Catalog) -> None:
        self.catalog = catalog
        self._matrix = np.asarray(catalog.vectors, dtype=np.float32)

    def nearest(
        self,
        vector: Sequence[float] | np.ndarray,
        k: int,
        exclude: Iterable[int] = (),
        min_score: float | None = None,
    ) -> list[profile.Neighbor]:
        """코사인 유사도 내림차순(동점은 id 오름차순)으로 최대 `k`개."""
        query = np.asarray(vector, dtype=np.float64)
        norm = float(np.linalg.norm(query))
        if k <= 0 or norm == 0.0 or not np.isfinite(norm):
            return []
        scores = self._matrix @ (query / norm).astype(np.float32)
        valid = np.ones(len(scores), dtype=bool)
        for product_id in exclude:
            index = self.catalog.index_of.get(product_id)
            if index is not None:
                valid[index] = False
        if min_score is not None:
            valid &= scores >= min_score
        candidates = np.flatnonzero(valid)
        if len(candidates) > k:
            part = np.argpartition(-scores[candidates], k - 1)[:k]
            candidates = candidates[part]
        order = np.lexsort((self.catalog.ids[candidates], -scores[candidates]))
        return [
            profile.Neighbor(
                product_id=int(self.catalog.ids[i]),
                score=float(scores[i]),
                embedding=self._matrix[i],
            )
            for i in candidates[order]
        ]


def plan(
    signals: Sequence[profile.Signal],
    config: EvalConfig,
    catalog: data.Catalog,
    now: datetime,
) -> tuple[list[profile.InterestCluster], set[int]]:
    """신호 → 가중치 → 관심사 묶음. 제외할 상품(신호 상품 전부)도 함께 돌려준다."""
    weighted = profile.weigh_signals(
        signals, now, config.half_life_days, type_weights=config.type_weights
    )
    ids = [ws.product_id for ws in weighted]
    vectors = {
        pid: catalog.vectors[catalog.index_of[pid]] for pid in ids if pid in catalog.index_of
    }
    clusters = profile.build_clusters(
        weighted, vectors, config.cluster_threshold, config.max_clusters
    )
    return clusters, set(ids)


def recommend(
    signals: Sequence[profile.Signal],
    config: EvalConfig,
    index: InMemoryIndex,
    k: int,
    now: datetime,
) -> list[int]:
    """운영 서비스와 같은 순서로 추천 상품 id를 돌려준다. 신호 상품은 제외한다."""
    clusters, exclude = plan(signals, config, index.catalog, now)
    if not clusters:
        return []
    neighbors = [
        index.nearest(c.centroid, k, exclude, min_score=config.min_score) for c in clusters
    ]
    ranked = profile.merge(clusters, neighbors, k, exclude, min_score=config.min_score)
    return [r.product_id for r in ranked]


# --- 기준선 ------------------------------------------------------------------

MEAN_VECTOR = EvalConfig(
    half_life_days=math.inf,
    cluster_threshold=-1.0,
    min_score=profile.MIN_SCORE,
    type_weights=WEIGHT_SETS["equal"],
    max_clusters=1,
)


def recommend_last_signal(
    signals: Sequence[profile.Signal], index: InMemoryIndex, k: int
) -> list[int]:
    """가장 최근 신호 1건(임베딩이 있는 것)의 kNN."""
    exclude = {s.product_id for s in signals}
    for signal in sorted(signals, key=lambda s: (s.occurred_at, s.product_id), reverse=True):
        i = index.catalog.index_of.get(signal.product_id)
        if i is not None:
            found = index.nearest(index.catalog.vectors[i], k, exclude, min_score=profile.MIN_SCORE)
            return [n.product_id for n in found]
    return []


def recommend_random(
    signals: Sequence[profile.Signal], index: InMemoryIndex, k: int, rng: np.random.Generator
) -> list[int]:
    exclude = {s.product_id for s in signals}
    pool = [int(p) for p in index.catalog.ids if int(p) not in exclude]
    if not pool:
        return []
    picked = rng.choice(len(pool), size=min(k, len(pool)), replace=False)
    return [pool[int(i)] for i in picked]


# --- 지표 집계 ---------------------------------------------------------------


def _mean(values: Iterable[float | None]) -> float:
    kept = [v for v in values if v is not None and not math.isnan(v)]
    return float(np.mean(kept)) if kept else float("nan")


def summarize(
    results: Sequence[tuple[data.Persona, list[int]]], k: int, catalog: data.Catalog, tau: float
) -> dict[str, float]:
    """페르소나별 추천 목록을 지표 평균으로 줄인다."""
    sims, cats, exacts, ilds, dups, shorts = [], [], [], [], [], []
    for persona, rec_ids in results:
        held = persona.heldout_product_id
        sims.append(float(metrics.sim_hit(rec_ids, held, catalog, tau)))
        cat = metrics.cat_hit(rec_ids, held, catalog)
        cats.append(None if cat is None else float(cat))
        exacts.append(float(metrics.exact_hit(rec_ids, held)))
        vectors = catalog.vectors[[catalog.index_of[p] for p in rec_ids]] if rec_ids else None
        ilds.append(metrics.intra_list_diversity(vectors) if vectors is not None else math.nan)
        dups.append(metrics.near_dup_rate(vectors) if vectors is not None else math.nan)
        shorts.append(float(len(rec_ids) < k))
    return {
        "sim_hit": _mean(sims),
        "cat_hit": _mean(cats),
        "exact_hit": _mean(exacts),
        "ild": _mean(ilds),
        "near_dup": _mean(dups),
        "shortage": _mean(shorts),
        "coverage": metrics.coverage([r for _, r in results], len(catalog)),
    }


Row = dict[str, object]


def _row(config: str, hl, th, ms, weights: str, k: int, summary: dict[str, float], n: int) -> Row:
    return {
        "config": config,
        "half_life_days": hl,
        "cluster_threshold": th,
        "min_score": ms,
        "weights": weights,
        "k": k,
        "n_personas": n,
        **summary,
    }


def evaluate_baselines(
    personas: Sequence[data.Persona],
    catalog: data.Catalog,
    index: InMemoryIndex,
    tau: float,
    now: datetime,
    seed: int,
) -> list[Row]:
    rows: list[Row] = []
    for k in KS:
        rng = np.random.default_rng(seed)
        lists = {
            "baseline:mean_vector": [
                recommend(p.signals, MEAN_VECTOR, index, k, now) for p in personas
            ],
            "baseline:last_signal": [recommend_last_signal(p.signals, index, k) for p in personas],
            "baseline:random": [recommend_random(p.signals, index, k, rng) for p in personas],
        }
        for name, recs in lists.items():
            summary = summarize(list(zip(personas, recs, strict=True)), k, catalog, tau)
            rows.append(_row(name, "", "", profile.MIN_SCORE, "", k, summary, len(personas)))
    return rows


def evaluate_sweep(
    personas: Sequence[data.Persona],
    catalog: data.Catalog,
    index: InMemoryIndex,
    tau: float,
    now: datetime,
    progress=None,
) -> list[Row]:
    """200개 조합(반감기 × 묶음 임계값 × 하한 × 유형 가중치)을 모두 잰다.

    하한은 최근접 결과를 `merge`가 다시 거르므로, 묶음·최근접은 (반감기, 임계값, 가중치, k)당 한 번만
    계산하고 하한만 바꿔 병합한다(하한 필터 후 상위 k = 상위 k 후 하한 필터라 결과가 같다).
    """
    rows: list[Row] = []
    groups = list(itertools.product(HALF_LIVES, CLUSTER_THRESHOLDS, WEIGHT_SETS))
    for number, (hl, th, wname) in enumerate(groups, 1):
        config = EvalConfig(hl, th, MIN_SCORES[0], WEIGHT_SETS[wname])
        lists: dict[tuple[int, float], list[list[int]]] = {
            (k, ms): [] for k in KS for ms in MIN_SCORES
        }
        for persona in personas:
            clusters, exclude = plan(persona.signals, config, catalog, now)
            for k in KS:
                neighbors = [index.nearest(c.centroid, k, exclude) for c in clusters]
                for ms in MIN_SCORES:
                    ranked = (
                        profile.merge(clusters, neighbors, k, exclude, min_score=ms)
                        if clusters
                        else []
                    )
                    lists[(k, ms)].append([r.product_id for r in ranked])
        for (k, ms), recs in lists.items():
            summary = summarize(list(zip(personas, recs, strict=True)), k, catalog, tau)
            rows.append(_row("sweep", hl, th, ms, wname, k, summary, len(personas)))
        if progress:
            progress(f"  조합 묶음 {number}/{len(groups)}")
    return rows


def aggregate_seeds(runs: Sequence[list[Row]]) -> list[Row]:
    """시드별 결과를 평균내고 SimHit의 시드 간 표준편차(`sim_hit_std`)를 붙인다."""
    buckets: dict[tuple, list[Row]] = defaultdict(list)
    for rows in runs:
        for row in rows:
            key = tuple(
                row[c]
                for c in (
                    "config",
                    "half_life_days",
                    "cluster_threshold",
                    "min_score",
                    "weights",
                    "k",
                )
            )
            buckets[key].append(row)
    merged: list[Row] = []
    for items in buckets.values():
        row = dict(items[0])
        for key in METRIC_KEYS:
            row[key] = _mean(float(r[key]) for r in items)
        hits = [float(r["sim_hit"]) for r in items]
        row["sim_hit_std"] = float(np.std(hits, ddof=1)) if len(hits) > 1 else 0.0
        row["n_personas"] = int(sum(int(r["n_personas"]) for r in items))
        merged.append(row)
    return merged


# --- 채택 규칙·리포트 ----------------------------------------------------------


def _label(row: Row) -> str:
    hl = "inf" if row["half_life_days"] == math.inf else f"{row['half_life_days']:g}"
    return (
        f"반감기 {hl}일 / 묶음 {float(row['cluster_threshold']):.2f} / "
        f"하한 {float(row['min_score']):.2f} / 가중치 {row['weights']}"
    )


def _is_current(row: Row) -> bool:
    return (
        row["config"] == "sweep"
        and row["half_life_days"] == profile.HALF_LIFE_DAYS
        and math.isclose(float(row["cluster_threshold"]), profile.CLUSTER_SIMILARITY_THRESHOLD)
        and math.isclose(float(row["min_score"]), profile.MIN_SCORE)
        and row["weights"] == "current"
    )


@dataclass
class Verdict:
    adopted: list[Row] = field(default_factory=list)
    margin: float = MIN_GAIN
    current: Row | None = None
    real_used: bool = False
    notes: list[str] = field(default_factory=list)


def judge(synthetic: Sequence[Row], real: Sequence[Row], real_members: int) -> Verdict:
    """계획 2.6의 채택 규칙을 적용한다(k=REPORT_K 기준).

    합성 SimHit@20이 현재보다 margin 이상 높고, ILD@20이 0.05 넘게 안 떨어지고, 부족률이 안 늘어야
    한다. margin은 2%p이되 현재 설정의 시드 간 표준편차가 2%p보다 크면 그 2배로 올린다. 실데이터가
    충분하면(회원 30명 이상) 실데이터 SimHit@20도 현재보다 낮지 않아야 한다.

    실데이터 조건을 쓰지 않을 때는 반감기·유형 가중치가 현재값인 조합만 후보다. 합성 신호는 유형과
    경과일이 취향과 무관해 두 상수의 차이가 노이즈이기 때문이다(계획 2.10 B-2).
    """
    at_k = [r for r in synthetic if r["config"] == "sweep" and r["k"] == REPORT_K]
    current = next((r for r in at_k if _is_current(r)), None)
    verdict = Verdict(current=current)
    if current is None:
        verdict.notes.append("현재 설정 행을 찾지 못했다.")
        return verdict
    std = float(current["sim_hit_std"])
    verdict.margin = 2 * std if std > MIN_GAIN else MIN_GAIN

    real_current = None
    real_by_key: dict[tuple, Row] = {}
    if real and real_members >= MIN_REAL_MEMBERS:
        verdict.real_used = True
        for r in real:
            if r["config"] == "sweep" and r["k"] == REPORT_K:
                real_by_key[_key(r)] = r
        real_current = real_by_key.get(_key(current))
    elif real:
        verdict.notes.append(
            f"실데이터 회원이 {real_members}명(<{MIN_REAL_MEMBERS})이라 결론에 쓰지 않는다."
        )

    candidates = at_k
    if not verdict.real_used:
        candidates = [
            r
            for r in at_k
            if r["half_life_days"] == current["half_life_days"]
            and r["weights"] == current["weights"]
        ]
        verdict.notes.append(
            f"합성만: 반감기·유형 가중치는 판정에서 제외했다(후보 {len(candidates) - 1}개 조합)."
        )

    for row in candidates:
        if row is current:
            continue
        if float(row["sim_hit"]) - float(current["sim_hit"]) < verdict.margin:
            continue
        if float(row["ild"]) < float(current["ild"]) - MAX_ILD_DROP:
            continue
        if float(row["shortage"]) > float(current["shortage"]):
            continue
        if verdict.real_used and real_current is not None:
            real_row = real_by_key.get(_key(row))
            if real_row is None or float(real_row["sim_hit"]) < float(real_current["sim_hit"]):
                continue
        verdict.adopted.append(row)
    verdict.adopted.sort(key=lambda r: -float(r["sim_hit"]))
    return verdict


def _key(row: Row) -> tuple:
    return (row["half_life_days"], row["cluster_threshold"], row["min_score"], row["weights"])


def _fmt(value: object) -> str:
    return "-" if isinstance(value, float) and math.isnan(value) else f"{float(value):.3f}"


def _table(rows: Sequence[Row], label_fn=_label) -> list[str]:
    lines = [
        "| 설정 | SimHit | CatHit | Hit | ILD | 근접중복률 | 부족률 | 커버리지 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        lines.append(
            f"| {label_fn(r)} | "
            + " | ".join(
                _fmt(r[m])
                for m in (
                    "sim_hit",
                    "cat_hit",
                    "exact_hit",
                    "ild",
                    "near_dup",
                    "shortage",
                    "coverage",
                )
            )
            + " |"
        )
    return lines


def build_report(
    *,
    synthetic: Sequence[Row],
    real: Sequence[Row],
    tau: float,
    catalog: data.Catalog,
    n_personas: int,
    n_seeds: int,
    real_stats: data.RealLoadStats | None,
    now: datetime,
) -> str:
    verdict = judge(synthetic, real, real_stats.members_kept if real_stats else 0)
    out = ["# 개인화 추천 오프라인 평가 리포트", ""]
    out += [
        f"- 상품 {len(catalog)}건, 카테고리 있는 상품 {int(np.sum(catalog.categories != ''))}건",
        f"- 합성 페르소나 {n_personas}명 x 시드 {n_seeds}개, 기준 시각 {now.isoformat()}",
        f"- 유형 분포(가정 상수): {data.TYPE_MIX}",
        f"- SimHit τ = {tau:.4f} (같은 카테고리 쌍 코사인의 상위 10% 지점)",
        "- 후보 풀은 전체 임베딩에서 신호 상품을 뺀 것이다(운영 후보 필터 없음). 합성은 카테고리 = 취향"
        " 가정이라 절대값이 아니라 설정 간 비교용이다.",
        "",
    ]
    if real_stats:
        out += [
            "## 실데이터 적재",
            f"- 회원 {real_stats.members_total}명 중 {real_stats.members_kept}명 사용"
            f"(신호 3건 미만 {real_stats.members_dropped_few_signals}명 제외)",
            f"- 신호 {real_stats.signals_total}건 중 임베딩 없는 {real_stats.signals_dropped_no_embedding}건 제외",
            "",
        ]

    sweep = [r for r in synthetic if r["config"] == "sweep" and r["k"] == REPORT_K]
    out += [f"## 현재 설정 (k={REPORT_K}, 합성)"]
    if verdict.current is not None:
        c = verdict.current
        out += _table([c]) + [f"SimHit 시드 간 표준편차 {float(c['sim_hit_std']):.4f}", ""]
    base = float(verdict.current["sim_hit"]) if verdict.current is not None else 0.0
    out += [f"## 상위 10개 조합 (k={REPORT_K}, SimHit 기준, 합성)", ""]
    top = sorted(sweep, key=lambda r: -float(r["sim_hit"]))[:10]
    out += _table(top)
    out += [
        "",
        "현재 대비 SimHit 차이(%p): "
        + ", ".join(f"{(float(r['sim_hit']) - base) * 100:+.1f}" for r in top),
        "",
    ]

    out += ["## 기준선"]
    for k in KS:
        out += ["", f"### k={k} (합성)"]
        rows = [
            r
            for r in synthetic
            if r["k"] == k
            and (r["config"].startswith("baseline") or (r["config"] == "sweep" and _is_current(r)))
        ]
        out += _table(rows, lambda r: "현재 설정" if r["config"] == "sweep" else r["config"])
    out += [""]

    if real:
        out += ["## 실데이터 (k=20)", ""]
        rows = [
            r
            for r in real
            if r["k"] == REPORT_K
            and (r["config"].startswith("baseline") or (r["config"] == "sweep" and _is_current(r)))
        ]
        out += _table(rows, lambda r: "현재 설정" if r["config"] == "sweep" else r["config"]) + [""]

    out += ["## 채택 규칙 판정", ""]
    out += [
        f"- SimHit@20 개선 기준: {verdict.margin * 100:.1f}%p, ILD@20 하락 허용 {MAX_ILD_DROP}, 부족률 증가 불가",
        f"- 실데이터 조건 사용: {'예' if verdict.real_used else '아니오'}",
    ]
    out += [f"- {n}" for n in verdict.notes]
    if verdict.adopted:
        out += ["", "규칙을 만족한 조합(SimHit 내림차순):", ""] + _table(verdict.adopted[:10])
    else:
        out += ["", "**규칙을 만족한 조합이 없다 — 상수를 그대로 둔다.**"]
    return "\n".join(out) + "\n"


CSV_FIELDS = (
    "dataset", "config", "half_life_days", "cluster_threshold", "min_score", "weights", "k",
    "sim_hit", "sim_hit_std", "cat_hit", "exact_hit", "ild", "near_dup", "shortage", "coverage",
    "n_personas",
)  # fmt: skip


def write_csv(path: Path, datasets: Mapping[str, Sequence[Row]]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for name, rows in datasets.items():
            for row in rows:
                writer.writerow({"dataset": name, "sim_hit_std": "", **row})


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="개인화 추천 오프라인 평가")
    parser.add_argument("--embeddings", required=True, help="rec_eval_data.py export 결과(npz)")
    parser.add_argument("--signals", help="export_rec_signals.sql 결과(csv, 선택)")
    parser.add_argument("--personas", type=int, default=3000)
    parser.add_argument("--seeds", type=int, default=3)
    parser.add_argument("--out", default="artifacts/")
    args = parser.parse_args(argv)

    def log(message: str) -> None:
        print(message, file=sys.stderr, flush=True)

    catalog = data.load_catalog(args.embeddings)
    index = InMemoryIndex(catalog)
    now = data.max_occurred_at(args.signals) + timedelta(days=1) if args.signals else FIXED_NOW
    tau = metrics.similarity_tau(catalog, seed=0)
    log(f"상품 {len(catalog)}건, tau={tau:.4f}")

    runs: list[list[Row]] = []
    for seed in range(args.seeds):
        log(f"합성 시드 {seed}")
        personas = data.build_personas(catalog, n=args.personas, seed=seed, now=now)
        rows = evaluate_baselines(personas, catalog, index, tau, now, seed)
        rows += evaluate_sweep(personas, catalog, index, tau, now, progress=log)
        runs.append(rows)
    synthetic = aggregate_seeds(runs)

    real: list[Row] = []
    real_stats = None
    if args.signals:
        log("실데이터")
        real_personas, real_stats = data.load_real_personas(args.signals, catalog)
        if real_personas:
            real = evaluate_baselines(real_personas, catalog, index, tau, now, 0)
            real += evaluate_sweep(real_personas, catalog, index, tau, now, progress=log)
            for row in real:
                row["sim_hit_std"] = 0.0

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "rec_eval_results.csv", {"synthetic": synthetic, "real": real})
    report = build_report(
        synthetic=synthetic,
        real=real,
        tau=tau,
        catalog=catalog,
        n_personas=args.personas,
        n_seeds=args.seeds,
        real_stats=real_stats,
        now=now,
    )
    (out / "rec_eval_report.md").write_text(report, encoding="utf-8")
    log(f"-> {out / 'rec_eval_results.csv'}, {out / 'rec_eval_report.md'}")


if __name__ == "__main__":
    main()
