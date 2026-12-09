"""품질검수 판매자 피드백 수용률 집계(CH036 2-D). PoC — 운영 코드가 아니다.

`export.sql`이 내보낸 CSV(finding 한 줄씩)를 읽어 표본 수를 먼저 출력하고, 표본이 충분할 때만
수용률 = 1 − 제외 수 / 탐지 수를 낸다. 임계값·가중치는 바꾸지 않는다 — 근거 데이터를 만드는 데까지다.

    python aggregate.py --input artifacts/quality_feedback.csv --out artifacts/

표준 라이브러리만 쓴다(CI에서 단위 테스트가 돈다: test/quality/test_quality_feedback_acceptance.py).
설계: docs/plans/AI/CH036-registration-pipeline.md 2-D
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

# 표본 기준. 이보다 적으면 수용률을 내지 않는다(미결정 9). README "표본 기준"과 같이 바꾼다.
MIN_REVIEWED_PRODUCTS = 20  # 제외 기록(배열)이 저장된 상품 수
MIN_REVIEWED_FINDINGS = 50  # 그 상품들의 탐지 수 = 수용률 전체의 분모
MIN_CELL_FINDINGS = 10  # 표의 한 칸에서 수용률을 적는 최소 탐지 수(미만은 빈칸)

# 신뢰도 구간 경계(finding.confidence). 0.40은 워커 registry의 confident_threshold(DETECTED/
# SUSPECTED 경계)다. 나머지는 보기용 구간이며 임계값이 아니다. score_threshold(0.30) 미만은 결과에 없다.
CONFIDENCE_EDGES: tuple[float, ...] = (0.40, 0.55, 0.70, 0.85)

REQUIRED_COLUMNS = (
    "product_seq",
    "reviewed",
    "unmatched_excluded_keys",
    "defect_type",
    "status",
    "severity",
    "confidence",
    "excluded",
)

RATES_CSV = "acceptance.csv"
REPORT_MD = "acceptance_report.md"


@dataclass(frozen=True)
class FindingRow:
    product_seq: str
    defect_type: str
    status: str
    severity: str
    confidence: float
    excluded: bool


@dataclass(frozen=True)
class Feedback:
    products: int
    findings: int
    reviewed_products: int
    products_with_exclusion: int
    unmatched_excluded_keys: int
    reviewed: tuple[FindingRow, ...]  # 제외 기록이 있는 상품의 finding만(수용률 분모)


@dataclass(frozen=True)
class RateRow:
    table: str
    defect_type: str
    status: str
    severity: str
    confidence_band: str
    findings: int
    excluded: int
    acceptance_rate: float | None  # 표본 부족이면 None


def _bool(value: str) -> bool | None:
    """psql CSV 출력의 불리언(t/f, 빈칸=NULL). true/false도 받는다."""
    text = value.strip().lower()
    if text in ("t", "true"):
        return True
    if text in ("f", "false"):
        return False
    if text == "":
        return None
    raise ValueError(f"불리언이 아닌 값: {value!r}")


def read_feedback(path: Path) -> Feedback:
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{path}: 필요한 컬럼이 없다: {', '.join(missing)}")
        rows = list(reader)

    products: set[str] = set()
    reviewed_products: set[str] = set()
    excluding_products: set[str] = set()
    unmatched: dict[str, int] = {}
    findings = 0
    reviewed: list[FindingRow] = []

    for line_no, row in enumerate(rows, start=2):
        seq = row["product_seq"].strip()
        products.add(seq)
        unmatched[seq] = int(row["unmatched_excluded_keys"] or 0)
        is_reviewed = _bool(row["reviewed"]) is True
        if is_reviewed:
            reviewed_products.add(seq)
        if not row["defect_type"].strip():
            continue  # 하자 0건 상품의 자리 표시 줄
        findings += 1
        if not is_reviewed:
            continue
        excluded = _bool(row["excluded"])
        if excluded is None:
            raise ValueError(f"{path}:{line_no}: 제외 기록이 있는 상품인데 excluded가 비어 있다")
        if excluded:
            excluding_products.add(seq)
        reviewed.append(
            FindingRow(
                product_seq=seq,
                defect_type=row["defect_type"].strip(),
                status=row["status"].strip(),
                severity=row["severity"].strip(),
                confidence=float(row["confidence"]),
                excluded=excluded,
            )
        )

    return Feedback(
        products=len(products),
        findings=findings,
        reviewed_products=len(reviewed_products),
        products_with_exclusion=len(excluding_products),
        unmatched_excluded_keys=sum(unmatched.values()),
        reviewed=tuple(reviewed),
    )


def shortfall_reasons(fb: Feedback) -> list[str]:
    """표본이 부족한 이유. 빈 목록이면 수용률을 낸다."""
    reasons = []
    if fb.reviewed_products < MIN_REVIEWED_PRODUCTS:
        reasons.append(
            f"제외 기록이 있는 상품이 {fb.reviewed_products}개다(기준 {MIN_REVIEWED_PRODUCTS}개 이상)."
        )
    if len(fb.reviewed) < MIN_REVIEWED_FINDINGS:
        reasons.append(
            f"제외 기록이 있는 상품의 탐지가 {len(fb.reviewed)}건이다"
            f"(기준 {MIN_REVIEWED_FINDINGS}건 이상)."
        )
    return reasons


def confidence_band(confidence: float) -> str:
    lower = 0.0
    for edge in CONFIDENCE_EDGES:
        if confidence < edge:
            return f"{lower:.2f}-{edge:.2f}" if lower else f"<{edge:.2f}"
        lower = edge
    return f">={lower:.2f}"


def _band_order() -> list[str]:
    probes = [0.0, *CONFIDENCE_EDGES]
    return [confidence_band(p) for p in probes]


def acceptance_rate(findings: int, excluded: int) -> float | None:
    if findings < MIN_CELL_FINDINGS:
        return None
    return 1 - excluded / findings


def _group(rows, table: str, key_fn) -> list[RateRow]:
    counts: dict[tuple[str, str, str, str], list[int]] = defaultdict(lambda: [0, 0])
    for r in rows:
        cell = counts[key_fn(r)]
        cell[0] += 1
        cell[1] += int(r.excluded)
    return [
        RateRow(table, dt, st, sv, band, n, ex, acceptance_rate(n, ex))
        for (dt, st, sv, band), (n, ex) in counts.items()
    ]


def compute_rates(rows: tuple[FindingRow, ...]) -> list[RateRow]:
    """전체, 유형·상태·심각도 각각, 유형 × 상태 × 심각도, 신뢰도 구간별 수용률."""
    out: list[RateRow] = []
    out += _group(rows, "overall", lambda r: ("", "", "", ""))
    out += _group(rows, "defect_type", lambda r: (r.defect_type, "", "", ""))
    out += _group(rows, "status", lambda r: ("", r.status, "", ""))
    out += _group(rows, "severity", lambda r: ("", "", r.severity, ""))
    out += sorted(
        _group(rows, "type_status_severity", lambda r: (r.defect_type, r.status, r.severity, "")),
        key=lambda r: (r.defect_type, r.status, r.severity),
    )
    order = {band: i for i, band in enumerate(_band_order())}
    out += sorted(
        _group(rows, "confidence_band", lambda r: ("", "", "", confidence_band(r.confidence))),
        key=lambda r: order[r.confidence_band],
    )
    return out


def summary_lines(fb: Feedback) -> list[str]:
    lines = [
        f"상품 수(검수 결과 있음): {fb.products}",
        f"탐지 수: {fb.findings}",
        f"제외 기록이 있는 상품 수: {fb.reviewed_products}"
        f" (1건 이상 제외: {fb.products_with_exclusion})",
        f"제외 기록이 있는 상품의 탐지 수(수용률 분모): {len(fb.reviewed)}",
    ]
    if fb.unmatched_excluded_keys:
        lines.append(
            f"경고: 결과에 없는 key를 가리키는 제외 기록 {fb.unmatched_excluded_keys}건"
            " (재검수로 결과가 바뀐 상품일 수 있다. 수용률에는 넣지 않았다)"
        )
    return lines


def _fmt_rate(rate: float | None) -> str:
    return "표본 부족" if rate is None else f"{rate:.3f}"


def render_report(fb: Feedback, reasons: list[str], rates: list[RateRow]) -> str:
    parts = [
        "# 품질검수 판매자 피드백 수용률",
        "",
        *[f"- {line}" for line in summary_lines(fb)],
        "",
    ]
    if reasons:
        parts += ["수용률을 내지 않았다 — 표본 부족:", "", *[f"- {r}" for r in reasons], ""]
        return "\n".join(parts)
    parts += [
        f"수용률 = 1 − 제외 수 / 탐지 수. 탐지 {MIN_CELL_FINDINGS}건 미만 칸은 '표본 부족'.",
        "",
    ]
    titles = {
        "overall": "전체",
        "defect_type": "하자 유형",
        "status": "상태",
        "severity": "심각도",
        "type_status_severity": "하자 유형 × 상태 × 심각도",
        "confidence_band": "신뢰도 구간",
    }
    for table, title in titles.items():
        parts += [
            f"## {title}",
            "",
            "| 유형 | 상태 | 심각도 | 신뢰도 | 탐지 | 제외 | 수용률 |",
            "|---|---|---|---|---:|---:|---:|",
        ]
        for r in rates:
            if r.table == table:
                parts.append(
                    f"| {r.defect_type} | {r.status} | {r.severity} | {r.confidence_band}"
                    f" | {r.findings} | {r.excluded} | {_fmt_rate(r.acceptance_rate)} |"
                )
        parts.append("")
    return "\n".join(parts)


def write_rates_csv(rates: list[RateRow], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            [
                "table",
                "defect_type",
                "status",
                "severity",
                "confidence_band",
                "findings",
                "excluded",
                "acceptance_rate",
            ]
        )
        for r in rates:
            rate = "" if r.acceptance_rate is None else f"{r.acceptance_rate:.4f}"
            writer.writerow(
                [
                    r.table,
                    r.defect_type,
                    r.status,
                    r.severity,
                    r.confidence_band,
                    r.findings,
                    r.excluded,
                    rate,
                ]
            )


def run(input_path: Path, out_dir: Path) -> int:
    fb = read_feedback(input_path)
    for line in summary_lines(fb):
        print(line)

    reasons = shortfall_reasons(fb)
    rates: list[RateRow] = []
    out_dir.mkdir(parents=True, exist_ok=True)
    if reasons:
        print("수용률을 내지 않았다 — 표본 부족:")
        for reason in reasons:
            print(f"  - {reason}")
    else:
        rates = compute_rates(fb.reviewed)
        write_rates_csv(rates, out_dir / RATES_CSV)
        overall = next(r for r in rates if r.table == "overall")
        print(f"전체 수용률: {_fmt_rate(overall.acceptance_rate)}")
        print(f"표: {out_dir / RATES_CSV}")

    (out_dir / REPORT_MD).write_text(render_report(fb, reasons, rates), encoding="utf-8")
    print(f"리포트: {out_dir / REPORT_MD}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", type=Path, default=Path("artifacts/quality_feedback.csv"))
    parser.add_argument("--out", type=Path, default=Path("artifacts"))
    args = parser.parse_args(argv)
    return run(args.input, args.out)


if __name__ == "__main__":
    sys.exit(main())
