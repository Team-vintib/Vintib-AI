"""개인화 추천 오프라인 평가 — 추천 목록의 점수 분포와 코사인 하한별 지표.

PoC 코드다(프로덕션 아님). 설계·해석 규칙: `docs/plans/AI/CH038-rec-eval-cleanup.md` 2.10 A.

`merge`는 하한으로 상품을 빼기만 하므로 하한을 올려 SimHit가 오를 수 없다. 그래서 하한은 스윕의 채택
규칙이 아니라 여기서 본다 — 어디서부터 목록이 비기 시작하는지, 빠지는 상품이 실제로 덜 맞는 상품인지.

현재 설정으로 묶음별 최근접을 하한 없이 한 번 구하고, 하한마다 `profile.merge`만 다시 돌린다.

실행:
    python rec_eval_score_dist.py --embeddings artifacts/embeddings.npz --out artifacts/scoredist/
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import rec_eval_data as data
import rec_eval_metrics as metrics
import run_rec_eval as harness

from app.recommend.personalize import profile

FLOORS = tuple(round(0.40 + 0.05 * i, 2) for i in range(11))  # 0.40 ~ 0.90
NO_FLOOR = -1.0  # 코사인 최솟값이라 아무것도 거르지 않는다.
QUANTILES = (0.0, 0.01, 0.05, 0.25, 0.50)
# 해석 규칙(계획 2.10 A)
BIND_SHORTAGE = 0.01
USEFUL_PRECISION_RATIO = 0.5
USEFUL_MAX_SIM_HIT_DROP = 0.02

Row = dict[str, object]
VALUE_KEYS = (
    "shortage", "mean_len", "sim_hit", "cat_hit", "precision", "removed_share", "removed_precision",
)  # fmt: skip


@dataclass
class Sample:
    """페르소나 한 명의 하한 없는 최근접 결과(묶음별 상위 max(k)개)."""

    clusters: list[profile.InterestCluster]
    neighbors: list[list[profile.Neighbor]]
    exclude: set[int]
    heldout_id: int


def collect(personas: Sequence[data.Persona], index: harness.InMemoryIndex, now) -> list[Sample]:
    top = max(harness.KS)
    samples = []
    for persona in personas:
        clusters, exclude = harness.plan(persona.signals, harness.CURRENT, index.catalog, now)
        neighbors = [index.nearest(c.centroid, top, exclude) for c in clusters]
        samples.append(Sample(clusters, neighbors, exclude, persona.heldout_product_id))
    return samples


def merged(sample: Sample, k: int, floor: float) -> list[profile.Recommendation]:
    """묶음별 상위 `k`개만 넘겨 병합한다(상위 `k`개는 상위 max(k)개의 앞부분이다)."""
    if not sample.clusters:
        return []
    neighbors = [found[:k] for found in sample.neighbors]
    return profile.merge(sample.clusters, neighbors, k, sample.exclude, min_score=floor)


def relevant_count(rec_ids: Sequence[int], heldout_id: int, catalog, tau: float) -> int:
    """`rec_ids` 중 가린 상품과 코사인이 `tau` 이상인 개수(SimHit와 같은 기준)."""
    if not rec_ids or heldout_id not in catalog.index_of:
        return 0
    target = catalog.vectors[catalog.index_of[heldout_id]].astype(np.float64)
    rows = catalog.vectors[[catalog.index_of[pid] for pid in rec_ids]].astype(np.float64)
    sims = (rows @ target) / (np.linalg.norm(rows, axis=1) * float(np.linalg.norm(target)))
    return int(np.sum(sims >= tau))


def _ratio(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else math.nan


def floor_rows(
    samples: Sequence[Sample], k: int, floors: Sequence[float], catalog, tau: float
) -> list[Row]:
    """하한별 지표. 첫 행은 하한 없음(`floor` = NO_FLOOR)이다.

    정밀도는 상품 단위로 합쳐서 센다(목록 상품 중 가린 상품과 코사인 ≥ τ인 비율). 걸러진 상품은
    하한 없는 목록에는 있고 그 하한의 목록에는 없는 상품이다.
    """
    base = [[r.product_id for r in merged(s, k, NO_FLOOR)] for s in samples]
    base_total = sum(len(ids) for ids in base)
    rows: list[Row] = []
    for floor in (NO_FLOOR, *floors):
        kept_n = kept_rel = removed_n = removed_rel = short = 0
        sims, cats = [], []
        for sample, base_ids in zip(samples, base, strict=True):
            ids = [r.product_id for r in merged(sample, k, floor)]
            removed = sorted(set(base_ids) - set(ids))
            kept_n += len(ids)
            kept_rel += relevant_count(ids, sample.heldout_id, catalog, tau)
            removed_n += len(removed)
            removed_rel += relevant_count(removed, sample.heldout_id, catalog, tau)
            short += len(ids) < k
            sims.append(float(metrics.sim_hit(ids, sample.heldout_id, catalog, tau)))
            cat = metrics.cat_hit(ids, sample.heldout_id, catalog)
            if cat is not None:
                cats.append(float(cat))
        n = len(samples)
        rows.append(
            {
                "k": k,
                "floor": floor,
                "shortage": _ratio(short, n),
                "mean_len": _ratio(kept_n, n),
                "sim_hit": _ratio(sum(sims), n),
                "cat_hit": _ratio(sum(cats), len(cats)),
                "precision": _ratio(kept_rel, kept_n),
                "removed_share": _ratio(removed_n, base_total),
                "removed_precision": _ratio(removed_rel, removed_n),
            }
        )
    return rows


def score_arrays(samples: Sequence[Sample], k: int) -> tuple[np.ndarray, np.ndarray]:
    """하한 없는 목록의 (상품 점수 전체, 목록별 최저 점수)."""
    scores, minimums = [], []
    for sample in samples:
        found = [r.score for r in merged(sample, k, NO_FLOOR)]
        if found:
            scores.extend(found)
            minimums.append(min(found))
    return np.asarray(scores), np.asarray(minimums)


def average_seeds(runs: Sequence[list[Row]]) -> list[Row]:
    """시드별 행을 (k, 하한)으로 묶어 평균낸다. 값이 없는 시드(걸러진 상품 0개)는 빼고 평균한다."""
    grouped: dict[tuple, list[Row]] = {}
    for rows in runs:
        for row in rows:
            grouped.setdefault((row["k"], row["floor"]), []).append(row)
    out: list[Row] = []
    for (k, floor), rows in grouped.items():
        merged_row: Row = {"k": k, "floor": floor}
        for key in VALUE_KEYS:
            values = [float(r[key]) for r in rows if not math.isnan(float(r[key]))]
            merged_row[key] = sum(values) / len(values) if values else math.nan
        merged_row["sim_hit_std"] = float(np.std([float(r["sim_hit"]) for r in rows]))
        out.append(merged_row)
    return out


def binding_floor(rows: Sequence[Row], k: int) -> float | None:
    """부족률이 `BIND_SHORTAGE`를 넘는 가장 낮은 하한. 없으면 `None`."""
    hits = [
        float(r["floor"])
        for r in rows
        if r["k"] == k and r["floor"] != NO_FLOOR and float(r["shortage"]) > BIND_SHORTAGE
    ]
    return min(hits) if hits else None


def useful_floors(rows: Sequence[Row], k: int) -> list[float]:
    """걸러진 상품의 정밀도가 남은 목록의 절반 이하이고 SimHit 하락이 2%p 미만인 하한."""
    at_k = [r for r in rows if r["k"] == k]
    base = next((r for r in at_k if r["floor"] == NO_FLOOR), None)
    if base is None:
        return []
    out = []
    for row in at_k:
        removed = float(row["removed_precision"])
        if row["floor"] == NO_FLOOR or math.isnan(removed):
            continue
        if removed > USEFUL_PRECISION_RATIO * float(row["precision"]):
            continue
        if float(base["sim_hit"]) - float(row["sim_hit"]) >= USEFUL_MAX_SIM_HIT_DROP:
            continue
        out.append(float(row["floor"]))
    return out


def _fmt(value: object) -> str:
    number = float(value)
    return "-" if math.isnan(number) else f"{number:.4f}"


def _floor_label(floor: object) -> str:
    return "없음" if floor == NO_FLOOR else f"{float(floor):.2f}"


def build_report(
    rows: Sequence[Row],
    quantiles: dict[int, tuple[np.ndarray, np.ndarray]],
    *,
    catalog,
    n_categories: int,
    n_personas: int,
    n_seeds: int,
    tau: float,
) -> str:
    out = ["# 추천 목록 점수 분포와 코사인 하한별 지표", ""]
    out += [
        f"- 상품 {len(catalog)}건, 페르소나에 쓰인 카테고리 {n_categories}개",
        f"- 합성 페르소나 {n_personas}명 x 시드 {n_seeds}개, 현재 설정"
        f"(반감기 {profile.HALF_LIFE_DAYS:g}일 / 묶음 {profile.CLUSTER_SIMILARITY_THRESHOLD:.2f}),"
        f" 현재 하한 {profile.MIN_SCORE:.2f}",
        f"- SimHit τ = {tau:.4f}",
        "",
        "## 점수 분포 (하한 없는 목록, 시드 합침)",
        "",
        "| k | 대상 | 건수 | 최소 | 1% | 5% | 25% | 50% |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for k, (scores, minimums) in quantiles.items():
        for name, values in (("상품 점수", scores), ("목록 최저 점수", minimums)):
            cells = (
                [f"{float(np.quantile(values, q)):.4f}" for q in QUANTILES] if len(values) else []
            )
            out.append(f"| {k} | {name} | {len(values)} | " + " | ".join(cells) + " |")
    for k in harness.KS:
        out += [
            "",
            f"## 하한별 지표 (k={k})",
            "",
            "| 하한 | 부족률 | 평균 길이 | SimHit | CatHit | 목록 정밀도 | 걸러진 비율 | 걸러진 상품 정밀도 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for row in sorted((r for r in rows if r["k"] == k), key=lambda r: float(r["floor"])):
            out.append(
                f"| {_floor_label(row['floor'])} | "
                + " | ".join(_fmt(row[key]) for key in VALUE_KEYS)
                + " |"
            )
    out += ["", f"## 해석 (k={harness.REPORT_K}, 계획 2.10 A 규칙)", ""]
    bind = binding_floor(rows, harness.REPORT_K)
    if bind is None:
        out.append(f"- 하한이 걸리기 시작하는 지점: 없음({FLOORS[-1]:.2f}까지 부족률 1% 이하)")
    else:
        out.append(f"- 하한이 걸리기 시작하는 지점: {bind:.2f}")
        if profile.MIN_SCORE < bind:
            out.append(f"- 현재 하한 {profile.MIN_SCORE:.2f}은 이 데이터에서 동작하지 않는다.")
    useful = useful_floors(rows, harness.REPORT_K)
    if useful:
        out.append("- 하한이 쓸모 있는 값: " + ", ".join(f"{x:.2f}" for x in useful))
    else:
        out.append("- 이 데이터에서는 하한의 효과를 확인하지 못했다.")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--embeddings", required=True, help="npz(rec_eval_data.py export 형식)")
    parser.add_argument("--personas", type=int, default=3000)
    parser.add_argument("--seeds", type=int, default=3)
    parser.add_argument("--out", default="artifacts/scoredist/")
    args = parser.parse_args(argv)

    catalog = data.load_catalog(args.embeddings)
    index = harness.InMemoryIndex(catalog)
    now = harness.FIXED_NOW
    tau = metrics.similarity_tau(catalog, seed=0)
    names, counts = np.unique(catalog.categories[catalog.categories != ""], return_counts=True)
    n_categories = int(np.sum(counts >= data.MIN_CATEGORY_SIZE))
    print(f"상품 {len(catalog)}건, tau={tau:.4f}", file=sys.stderr, flush=True)

    runs: list[list[Row]] = []
    pooled: dict[int, tuple[list[np.ndarray], list[np.ndarray]]] = {k: ([], []) for k in harness.KS}
    for seed in range(args.seeds):
        print(f"시드 {seed}", file=sys.stderr, flush=True)
        personas = data.build_personas(catalog, n=args.personas, seed=seed, now=now)
        samples = collect(personas, index, now)
        rows: list[Row] = []
        for k in harness.KS:
            rows += floor_rows(samples, k, FLOORS, catalog, tau)
            scores, minimums = score_arrays(samples, k)
            pooled[k][0].append(scores)
            pooled[k][1].append(minimums)
        runs.append(rows)
    rows = average_seeds(runs)
    quantiles = {k: (np.concatenate(s), np.concatenate(m)) for k, (s, m) in pooled.items()}

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "rec_eval_score_dist.csv", "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=("k", "floor", *VALUE_KEYS, "sim_hit_std"))
        writer.writeheader()
        writer.writerows(rows)
    report = build_report(
        rows,
        quantiles,
        catalog=catalog,
        n_categories=n_categories,
        n_personas=args.personas,
        n_seeds=args.seeds,
        tau=tau,
    )
    (out / "rec_eval_score_dist.md").write_text(report, encoding="utf-8")
    print(f"-> {out / 'rec_eval_score_dist.md'}", file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
