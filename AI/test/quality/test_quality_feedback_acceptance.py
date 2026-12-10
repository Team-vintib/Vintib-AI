"""품질검수 피드백 수용률 집계(`validation/QUAL/feedback-acceptance/aggregate.py`) 단위 테스트.

폴더 이름에 하이픈이 있어 import 경로로 가져올 수 없으므로 파일 경로로 불러온다. 경로는 테스트
파일 위치가 아니라 `app` 패키지 위치에서 잡는다.
"""

import csv
import importlib.util
import sys
from pathlib import Path

import pytest

import app

_AGGREGATE_PATH = (
    Path(app.__file__).resolve().parent.parent
    / "validation"
    / "QUAL"
    / "feedback-acceptance"
    / "aggregate.py"
)
_MODULE_NAME = "quality_feedback_acceptance_aggregate"


def _load_aggregate():
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, _AGGREGATE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module  # dataclass가 모듈을 찾을 수 있게
    spec.loader.exec_module(module)
    return module


agg = _load_aggregate()

_HEADER = list(agg.REQUIRED_COLUMNS)


def _finding(seq, *, reviewed="t", excluded="f", defect="STAIN", status="DETECTED", sev="MINOR"):
    return {
        "product_seq": str(seq),
        "reviewed": reviewed,
        "unmatched_excluded_keys": "0",
        "defect_type": defect,
        "status": status,
        "severity": sev,
        "confidence": "0.62",
        "excluded": excluded,
    }


def _empty_product(seq, reviewed="t"):
    return {
        "product_seq": str(seq),
        "reviewed": reviewed,
        "unmatched_excluded_keys": "0",
        "defect_type": "",
        "status": "",
        "severity": "",
        "confidence": "",
        "excluded": "",
    }


def _write(path: Path, rows) -> Path:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=_HEADER)
        writer.writeheader()
        writer.writerows(rows)
    return path


def _sufficient_rows():
    """제외 기록 있는 상품 20개 × 탐지 3건 = 60건, 그중 12건 제외. 기록 없는 상품 5개도 섞는다."""
    rows = []
    for seq in range(1, 21):
        rows.append(_finding(seq, excluded="t" if seq <= 12 else "f"))
        rows.append(_finding(seq, defect="PILLING", status="SUSPECTED"))
        rows.append(_finding(seq, defect="PILLING", status="SUSPECTED"))
    for seq in range(21, 26):
        rows.append(_finding(seq, reviewed="f", excluded=""))
    rows.append(_empty_product(26))
    return rows


def test_counts_include_unreviewed_and_empty_products(tmp_path):
    fb = agg.read_feedback(_write(tmp_path / "in.csv", _sufficient_rows()))

    assert fb.products == 26
    assert fb.findings == 65  # 하자 0건 상품의 자리 표시 줄은 탐지가 아니다
    assert fb.reviewed_products == 21  # 하자 0건이어도 빈 배열이 저장됐으면 기록 있음
    assert fb.products_with_exclusion == 12
    assert len(fb.reviewed) == 60  # 기록 없는 상품의 탐지 5건은 분모에서 빠진다


def test_shortfall_skips_rates_and_explains(tmp_path, capsys):
    rows = [_finding(1, excluded="t"), _finding(1), _finding(2, reviewed="f", excluded="")]
    src = _write(tmp_path / "in.csv", rows)
    out = tmp_path / "out"

    assert agg.run(src, out) == 0

    printed = capsys.readouterr().out
    assert "상품 수(검수 결과 있음): 2" in printed
    assert "탐지 수: 3" in printed
    assert "제외 기록이 있는 상품 수: 1 (1건 이상 제외: 1)" in printed
    assert "표본 부족" in printed
    assert f"기준 {agg.MIN_REVIEWED_PRODUCTS}개 이상" in printed
    assert f"기준 {agg.MIN_REVIEWED_FINDINGS}건 이상" in printed
    assert not (out / agg.RATES_CSV).exists()
    assert "수용률을 내지 않았다" in (out / agg.REPORT_MD).read_text(encoding="utf-8")


def test_rates_when_sample_is_sufficient(tmp_path, capsys):
    out = tmp_path / "out"
    assert agg.run(_write(tmp_path / "in.csv", _sufficient_rows()), out) == 0

    with (out / agg.RATES_CSV).open(encoding="utf-8") as fh:
        rates = list(csv.DictReader(fh))
    by_key = {
        (r["table"], r["defect_type"], r["status"], r["severity"], r["confidence_band"]): r
        for r in rates
    }

    overall = by_key[("overall", "", "", "", "")]
    assert (overall["findings"], overall["excluded"]) == ("60", "12")
    assert float(overall["acceptance_rate"]) == pytest.approx(1 - 12 / 60)

    stain = by_key[("type_status_severity", "STAIN", "DETECTED", "MINOR", "")]
    assert float(stain["acceptance_rate"]) == pytest.approx(1 - 12 / 20)
    pilling = by_key[("type_status_severity", "PILLING", "SUSPECTED", "MINOR", "")]
    assert float(pilling["acceptance_rate"]) == pytest.approx(1.0)

    band = by_key[("confidence_band", "", "", "", "0.55-0.70")]
    assert band["findings"] == "60"
    assert "전체 수용률: 0.800" in capsys.readouterr().out


def test_small_cell_has_no_rate():
    rows = tuple(
        agg.FindingRow(str(i), "HOLE_TEAR", "DETECTED", "MAJOR", 0.9, excluded=i == 0)
        for i in range(agg.MIN_CELL_FINDINGS - 1)
    )
    rates = agg.compute_rates(rows)

    overall = next(r for r in rates if r.table == "overall")
    assert overall.findings == agg.MIN_CELL_FINDINGS - 1
    assert overall.excluded == 1
    assert overall.acceptance_rate is None


@pytest.mark.parametrize(
    ("confidence", "band"),
    [
        (0.30, "<0.40"),
        (0.3999, "<0.40"),
        (0.40, "0.40-0.55"),
        (0.69, "0.55-0.70"),
        (0.85, ">=0.85"),
        (1.0, ">=0.85"),
    ],
)
def test_confidence_band_edges(confidence, band):
    assert agg.confidence_band(confidence) == band


def test_unmatched_exclusion_keys_are_warned_not_counted(tmp_path):
    stale = {"unmatched_excluded_keys": "2"}  # 상품 단위 값이라 그 상품의 줄마다 같다
    rows = [_finding(1) | stale, _finding(1, defect="FRAY") | stale]
    fb = agg.read_feedback(_write(tmp_path / "in.csv", rows))

    assert fb.unmatched_excluded_keys == 2  # 줄 수만큼 더하지 않고 상품당 한 번 센다
    assert fb.products_with_exclusion == 0
    assert any("결과에 없는 key" in line for line in agg.summary_lines(fb))


def test_missing_column_is_rejected(tmp_path):
    path = tmp_path / "in.csv"
    path.write_text("product_seq,reviewed\n1,t\n", encoding="utf-8")

    with pytest.raises(ValueError, match="필요한 컬럼"):
        agg.read_feedback(path)


def test_reviewed_finding_without_excluded_flag_is_rejected(tmp_path):
    path = _write(tmp_path / "in.csv", [_finding(1, excluded="")])

    with pytest.raises(ValueError, match="excluded가 비어"):
        agg.read_feedback(path)
