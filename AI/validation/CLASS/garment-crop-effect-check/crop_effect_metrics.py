"""의류 크롭 효과 평가 — 지표·집계·리포트 렌더링(순수 파이썬, 무거운 의존성 없음).

`crop_effect_eval.py`가 상품마다 "원본 사진"과 "SAM3 의류 마스크 크롭" 두 경로로 분류한 결과
(`ItemResult`)를 모아 이 모듈에 넘기면, 정확도·임계값 구간별 정밀도·장당 지연을 계산하고 CSV와
markdown 요약을 만든다. torch/SAM3/네트워크를 전혀 쓰지 않아 CI에서 그대로 테스트된다
(`test_crop_effect_metrics.py`).

**비교는 짝지은(paired) 항목만으로 한다.** 어떤 지표든 정답이 있고 두 경로 모두 예측을 낸
항목만 분모에 넣는다 — 한쪽만 실패한 항목이 있으면 두 경로의 분모가 달라져 정확도 차이가
왜곡되기 때문이다.

설계: docs/plans/AI/CH036-registration-pipeline.md §1-A
"""

from __future__ import annotations

import csv
import math
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PATHS = ("original", "crop")
BAND_AUTOFILL = "autofill"
BAND_SUGGEST = "suggest"
BAND_BELOW = "below"
BANDS = (BAND_AUTOFILL, BAND_SUGGEST, BAND_BELOW)

# 계획서가 **제안한** 채택 기준(CH036 §1-A, 미결정 1번). 사용자가 확정하기 전까지는 제안값이다.
PROPOSED_MIN_SUB_GAIN_PP = 5.0  # 소분류 top-1이 이만큼(%p) 이상 올라야 한다
PROPOSED_MAX_LATENCY_INCREASE_S = 2.0  # 장당 지연 증가가 이 이하여야 한다(초)

# 정확도 지표 이름 -> (정답 필드, 예측 필드)
FIELDS = {
    "sub": ("gt_sub", "sub"),
    "major": ("gt_major", "major"),
    "color": ("gt_color", "color"),
}
# 임계값 구간 정밀도를 내는 지표 -> 점수 필드(대분류는 소분류 예측의 점수를 같이 쓴다)
SCORE_FIELDS = {"sub": "sub_score", "color": "color_score"}


@dataclass(frozen=True)
class PathResult:
    """한 경로(원본 또는 크롭)의 분류 결과. 실패하면 `error`만 채우고 나머지는 None."""

    sub: str | None = None  # 소분류 top-1 (Subcategory 값, 예: "TSHIRT")
    sub_score: float | None = None
    major: str | None = None  # 대분류 (MajorCategory 값, 예: "TOP")
    color: str | None = None  # 주색상 top-1 (팔레트 코드, 대문자)
    color_score: float | None = None
    latency_ms: float | None = None  # 이 경로의 장당 전처리+분류 시간(이미지 다운로드 제외)
    error: str | None = None


@dataclass(frozen=True)
class ItemResult:
    """상품 하나의 정답(판매자 지정값)과 두 경로의 결과."""

    product_id: int
    image_url: str
    gt_sub: str | None
    gt_major: str | None
    gt_color: str | None  # 팔레트 코드(대문자)로 정규화된 값. 팔레트 밖이면 None
    original: PathResult
    crop: PathResult
    crop_found: bool  # False면 SAM3가 의류를 못 찾아 crop 경로도 원본으로 폴백했다


@dataclass(frozen=True)
class BandStat:
    count: int
    correct: int

    @property
    def precision(self) -> float | None:
        return self.correct / self.count if self.count else None


# --- BE 응답 -> 정답 변환 ----------------------------------------------------


def resolve_category(
    category_id: int | None, categories: list[dict[str, Any]]
) -> tuple[str | None, str | None]:
    """BE 카테고리 평탄 목록(`GET /api/categories`)에서 (소분류, 대분류) nameEn을 찾는다.

    상품의 `categoryId`가 depth3(소분류)가 아니면 (None, None) — 정답으로 쓸 수 없다.
    대분류는 소분류의 부모(depth2) `nameEn`이다.
    """
    by_id = {c["id"]: c for c in categories}
    node = by_id.get(category_id)
    if node is None or node.get("depth") != 3:
        return None, None
    parent = by_id.get(node.get("parentId"))
    major = parent.get("nameEn") if parent and parent.get("depth") == 2 else None
    return node.get("nameEn"), major


def normalize_color(raw: str | None, palette: set[str]) -> str | None:
    """BE `color`(등록 폼 옵션 id, 소문자일 수 있음)를 팔레트 코드(대문자)로. 밖이면 None."""
    if not raw:
        return None
    code = raw.strip().upper()
    return code if code in palette else None


# --- 지표 -------------------------------------------------------------------


def _paired(items: list[ItemResult], field: str) -> list[ItemResult]:
    """정답이 있고 두 경로 모두 에러 없이 예측을 낸 항목."""
    gt_attr, pred_attr = FIELDS[field]
    out = []
    for item in items:
        if getattr(item, gt_attr) is None:
            continue
        if any(
            r.error is not None or getattr(r, pred_attr) is None for r in (item.original, item.crop)
        ):
            continue
        out.append(item)
    return out


def top1_accuracy(items: list[ItemResult], field: str, path: str) -> tuple[int, int]:
    """(정답 수, 분모). 분모는 `_paired` 기준이라 두 경로가 같다."""
    gt_attr, pred_attr = FIELDS[field]
    paired = _paired(items, field)
    correct = sum(1 for i in paired if getattr(getattr(i, path), pred_attr) == getattr(i, gt_attr))
    return correct, len(paired)


def band_of(score: float, autofill_min: float, suggest_min: float) -> str:
    """`worker/models/product_classifier/thresholds.py::resolve_action`과 같은 경계 규칙."""
    if score >= autofill_min:
        return BAND_AUTOFILL
    if score >= suggest_min:
        return BAND_SUGGEST
    return BAND_BELOW


def band_stats(
    items: list[ItemResult],
    field: str,
    path: str,
    autofill_min: float,
    suggest_min: float,
) -> dict[str, BandStat]:
    """임계값 구간(autofill/suggest/below)별 건수와 정답 수. field는 sub 또는 color."""
    gt_attr, pred_attr = FIELDS[field]
    score_attr = SCORE_FIELDS[field]
    counts = {band: [0, 0] for band in BANDS}
    for item in _paired(items, field):
        result = getattr(item, path)
        score = getattr(result, score_attr)
        if score is None:
            continue
        slot = counts[band_of(score, autofill_min, suggest_min)]
        slot[0] += 1
        slot[1] += int(getattr(result, pred_attr) == getattr(item, gt_attr))
    return {band: BandStat(count=c, correct=k) for band, (c, k) in counts.items()}


def latency_stats(values_ms: list[float]) -> dict[str, float] | None:
    """평균·중앙값·p95(nearest-rank, ms). 값이 없으면 None."""
    if not values_ms:
        return None
    ordered = sorted(values_ms)
    p95_index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return {
        "mean": statistics.fmean(ordered),
        "median": statistics.median(ordered),
        "p95": ordered[p95_index],
    }


def path_latencies(items: list[ItemResult], path: str) -> list[float]:
    return [
        getattr(i, path).latency_ms
        for i in items
        if getattr(i, path).error is None and getattr(i, path).latency_ms is not None
    ]


def adoption_verdict(
    sub_original: float | None,
    sub_crop: float | None,
    latency_increase_s: float | None,
    min_gain_pp: float = PROPOSED_MIN_SUB_GAIN_PP,
    max_latency_increase_s: float = PROPOSED_MAX_LATENCY_INCREASE_S,
) -> tuple[bool | None, str]:
    """제안된 채택 기준 판정. 입력이 모자라 판정할 수 없으면 (None, 사유).

    정확도는 0~1 비율, 지연 증가는 초 단위다. **이 기준은 계획서의 제안값이지 확정이 아니다.**
    """
    if sub_original is None or sub_crop is None or latency_increase_s is None:
        return None, "판정 불가(짝지은 평가 항목이 없거나 지연 측정값이 없다)"
    gain_pp = (sub_crop - sub_original) * 100
    gain_ok = gain_pp >= min_gain_pp
    latency_ok = latency_increase_s <= max_latency_increase_s
    verdict = gain_ok and latency_ok
    reason = (
        f"소분류 top-1 {gain_pp:+.1f}%p (기준 >= {min_gain_pp:g}%p: {'충족' if gain_ok else '미달'}), "
        f"장당 지연 {latency_increase_s:+.2f}s (기준 <= {max_latency_increase_s:g}s: "
        f"{'충족' if latency_ok else '초과'})"
    )
    return verdict, reason


# --- 요약 -------------------------------------------------------------------


def summarize(
    items: list[ItemResult],
    category_thresholds: dict[str, float],
    color_thresholds: dict[str, float],
) -> dict[str, Any]:
    """리포트에 필요한 모든 숫자를 한 dict로 모은다(렌더링과 분리해 테스트하기 쉽게)."""
    accuracy: dict[str, dict[str, Any]] = {}
    for field in FIELDS:
        row: dict[str, Any] = {}
        for path in PATHS:
            correct, total = top1_accuracy(items, field, path)
            row[path] = {
                "correct": correct,
                "total": total,
                "acc": correct / total if total else None,
            }
        accuracy[field] = row

    thresholds = {"sub": category_thresholds, "color": color_thresholds}
    bands: dict[str, dict[str, dict[str, BandStat]]] = {}
    for field, thr in thresholds.items():
        bands[field] = {
            path: band_stats(
                items, field, path, thr["autofill_min_score"], thr["suggest_min_score"]
            )
            for path in PATHS
        }

    latency = {path: latency_stats(path_latencies(items, path)) for path in PATHS}
    increase_s = None
    if latency["original"] and latency["crop"]:
        increase_s = (latency["crop"]["mean"] - latency["original"]["mean"]) / 1000

    sub = accuracy["sub"]
    verdict, reason = adoption_verdict(sub["original"]["acc"], sub["crop"]["acc"], increase_s)

    found = [i for i in items if i.crop_found]
    return {
        "n_items": len(items),
        "n_crop_found": len(found),
        "accuracy": accuracy,
        # 크롭이 실제로 적용된 항목만(폴백 항목 제외)으로 본 소분류 정확도 — 참고용
        "sub_accuracy_crop_found_only": {path: top1_accuracy(found, "sub", path) for path in PATHS},
        "bands": bands,
        "latency_ms": latency,
        "latency_increase_s": increase_s,
        "verdict": verdict,
        "verdict_reason": reason,
        "thresholds": {"category": category_thresholds, "color": color_thresholds},
    }


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.1f}%"


def render_markdown(summary: dict[str, Any], meta: dict[str, Any] | None = None) -> str:
    """`summarize()` 결과를 markdown 요약으로 렌더링한다."""
    lines = ["# 의류 크롭 효과 평가 요약", ""]
    for key, value in (meta or {}).items():
        lines.append(f"- {key}: {value}")
    lines += [
        f"- 평가 상품 수: {summary['n_items']} (SAM3가 의류를 찾아 크롭이 실제 적용된 항목: "
        f"{summary['n_crop_found']})",
        "- 크롭 경로는 의류를 못 찾으면 원본으로 폴백한다(워커 연결 시와 같은 동작).",
        "- 정확도는 정답이 있고 **두 경로 모두 예측을 낸 항목**만 분모로 쓴다(짝지은 비교).",
        "",
        "## top-1 정확도",
        "",
        "| 지표 | 원본 | 크롭 | 차이(%p) | 분모 |",
        "| --- | --- | --- | --- | --- |",
    ]
    names = {"sub": "소분류", "major": "대분류", "color": "색상"}
    for field, label in names.items():
        row = summary["accuracy"][field]
        o, c = row["original"]["acc"], row["crop"]["acc"]
        diff = "-" if o is None or c is None else f"{(c - o) * 100:+.1f}"
        lines.append(f"| {label} | {_pct(o)} | {_pct(c)} | {diff} | {row['original']['total']} |")

    c_correct, c_total = summary["sub_accuracy_crop_found_only"]["crop"]
    o_correct, o_total = summary["sub_accuracy_crop_found_only"]["original"]
    lines += [
        "",
        f"참고: 크롭이 적용된 항목만의 소분류 top-1 — 원본 {o_correct}/{o_total}, "
        f"크롭 {c_correct}/{c_total}.",
        "",
        "## 임계값 구간별 건수·정밀도",
        "",
        "정밀도 = 구간 안에서 top-1이 정답인 비율. 구간 경계는 `thresholds.py`의 현재 값이다.",
    ]
    for field, label, key in (("sub", "소분류", "category"), ("color", "색상", "color")):
        thr = summary["thresholds"][key]
        lines += [
            "",
            f"### {label} (autofill >= {thr['autofill_min_score']}, "
            f"suggest >= {thr['suggest_min_score']})",
            "",
            "| 경로 | 구간 | 건수 | 정답 | 정밀도 |",
            "| --- | --- | --- | --- | --- |",
        ]
        for path in PATHS:
            for band in BANDS:
                stat = summary["bands"][field][path][band]
                lines.append(
                    f"| {path} | {band} | {stat.count} | {stat.correct} | {_pct(stat.precision)} |"
                )

    lines += [
        "",
        "## 장당 지연(ms)",
        "",
        "이미지 다운로드를 뺀 전처리+분류(카테고리+색상) 시간. 크롭 경로는 SAM3 의류 검출·크롭을 포함한다.",
        "",
        "| 경로 | 평균 | 중앙값 | p95 |",
        "| --- | --- | --- | --- |",
    ]
    for path in PATHS:
        stats = summary["latency_ms"][path]
        if stats is None:
            lines.append(f"| {path} | - | - | - |")
        else:
            lines.append(
                f"| {path} | {stats['mean']:.0f} | {stats['median']:.0f} | {stats['p95']:.0f} |"
            )
    inc = summary["latency_increase_s"]
    lines += ["", f"평균 지연 증가: {'-' if inc is None else f'{inc:+.2f}s'}"]

    verdict = summary["verdict"]
    label = {True: "채택 기준 충족", False: "채택 기준 미충족", None: "판정 불가"}[verdict]
    lines += [
        "",
        "## 채택 판정 (계획서의 **제안 기준** — 확정 아님)",
        "",
        f"- 제안 기준: 소분류 top-1 >= +{PROPOSED_MIN_SUB_GAIN_PP:g}%p 그리고 "
        f"장당 지연 증가 <= {PROPOSED_MAX_LATENCY_INCREASE_S:g}s (CH036 §1-A, 미결정 1번)",
        f"- 결과: **{label}** — {summary['verdict_reason']}",
        "- 표본이 작으면(60건 안팎이면 5%p = 3건) 우연일 수 있다. 숫자를 보고 사용자가 최종 결정한다.",
        "",
    ]
    return "\n".join(lines)


CSV_COLUMNS = [
    "product_id",
    "image_url",
    "gt_sub",
    "gt_major",
    "gt_color",
    "crop_found",
    *[f"{path}_{col}" for path in PATHS for col in PathResult.__dataclass_fields__],
]


def write_csv(items: list[ItemResult], path: Path) -> None:
    """항목별 결과 CSV. 열 이름은 `{original|crop}_{PathResult 필드}`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for item in items:
            row: dict[str, Any] = {
                "product_id": item.product_id,
                "image_url": item.image_url,
                "gt_sub": item.gt_sub,
                "gt_major": item.gt_major,
                "gt_color": item.gt_color,
                "crop_found": item.crop_found,
            }
            for p in PATHS:
                result = getattr(item, p)
                for col in PathResult.__dataclass_fields__:
                    row[f"{p}_{col}"] = getattr(result, col)
            writer.writerow(row)
