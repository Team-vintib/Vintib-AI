"""판정 기록 집계 스크립트(CH042 2.18.2). DB에는 붙지 않는다 — 고정 행으로 본다."""

import os
import sys

_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import report_chat_agent_decisions as report  # noqa: E402

PRODUCTS = {"101": "리바이스 501", "102": "스투시 후드"}


def _row(
    i, content, *, slot="size_label", live=1, count=2, named=None, seconds=5.0, outcome="ABSTAINED"
):
    return {
        "id": i,
        "live_id": live,
        "message_id": i,
        "created_at": f"2026-12-08T20:00:{i:02d}",
        "content": content,
        "slot": slot,
        "current_product_id": 101,
        "product_count": count,
        "seconds_since_switch": seconds,
        "named_product_id": named,
        "products": PRODUCTS if count > 1 else {"101": "리바이스 501"},
        "outcome": outcome,
    }


ROWS = [
    _row(1, "사이즈 뭐예요?", seconds=None),
    _row(2, "스투시 사이즈?", named=102, outcome="ANSWERED"),
    _row(3, "색상 뭐에요", slot="color", seconds=15.0),
    _row(4, "환불 돼요?", slot="refund", outcome="ANSWERED"),
    _row(5, "총장 몇", slot="measurement", live=2, count=1, outcome="ANSWERED"),
]


def test_summary_counts_nameless_card_questions_in_multi_product_lives():
    summary = report.summarize(ROWS)
    assert summary["rows"] == 5
    assert summary["lives"] == 2
    assert summary["multi_card_questions"] == 3  # 환불은 카드 항목이 아니고, 방송 2는 상품 1건
    assert summary["nameless_card_questions"] == 2
    assert summary["switch_buckets"] == {"10-20초": 1, "모름": 1}
    assert summary["by_size"]["상품 1건"] == {"ANSWERED": 1}
    assert "상품 이름 없음 2개 (66.7%)" in report.format_summary(summary)


def test_sample_has_product_names_and_neighbors():
    sample = report.sample_for_review(ROWS, size=10)
    assert [s["decision_id"] for s in sample] == [1, 3]
    first = sample[1]
    assert first["current_product"] == "101:리바이스 501"
    assert first["products"] == "101:리바이스 501 / 102:스투시 후드"
    assert (first["prev_2"], first["prev_1"], first["next_1"]) == (
        "사이즈 뭐예요?",
        "스투시 사이즈?",
        "환불 돼요?",
    )
    assert first["next_2"] == ""  # 다른 방송의 질문은 붙이지 않는다
    assert sample[0]["seconds_since_switch"] == ""
    assert set(sample[0]) == set(report.SAMPLE_COLUMNS)


def test_sample_is_capped_and_reproducible():
    rows = [_row(i, f"사이즈 {i}") for i in range(1, 40)]
    assert len(report.sample_for_review(rows, size=10)) == 10
    assert report.sample_for_review(rows, size=10) == report.sample_for_review(rows, size=10)


def test_sample_csv_round_trip(tmp_path):
    path = tmp_path / "review.csv"
    report.write_sample(path, report.sample_for_review(ROWS))
    assert [r["content"] for r in report.read_labels(path)] == ["사이즈 뭐예요?", "색상 뭐에요"]


def _labels(current, other, *, other_seconds="10"):
    rows = [{"label": "current", "seconds_since_switch": "100"} for _ in range(current)]
    rows += [{"label": "other", "seconds_since_switch": other_seconds} for _ in range(other)]
    return rows


def test_too_few_labels_are_not_judged():
    result = report.judge(_labels(40, 0) + [{"label": "unknown"}] * 20 + [{"label": ""}] * 5)
    assert result.labeled == 40
    assert result.require_name is True
    assert "표본 부족" in result.decision


def test_rare_other_product_questions_turn_names_off():
    result = report.judge(_labels(98, 2))
    assert (result.require_name, result.grace_seconds) == (False, 0.0)
    assert "AGENT_MULTI_PRODUCT_REQUIRE_NAME = False" in report.format_judgement(result)


def test_other_product_questions_right_after_the_switch_use_the_grace():
    result = report.judge(_labels(90, 10, other_seconds="45"))
    assert (result.require_name, result.grace_seconds) == (False, 60.0)
    assert result.within_grace == 1.0


def test_other_product_questions_spread_over_time_keep_names_required():
    rows = _labels(90, 5, other_seconds="45") + _labels(0, 5, other_seconds="300")
    result = report.judge(rows)
    assert result.require_name is True
    assert result.decision == "지금 설정 유지"


def test_unknown_switch_time_does_not_count_as_within_the_grace():
    result = report.judge(_labels(90, 10, other_seconds=""))
    assert result.within_grace == 0.0
    assert result.require_name is True
