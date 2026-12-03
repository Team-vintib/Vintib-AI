"""`crop_effect_metrics.py` 단위 테스트 — 순수 파이썬이라 CI에서 그대로 돈다."""

import csv

import pytest
from crop_effect_metrics import (
    BAND_AUTOFILL,
    BAND_BELOW,
    BAND_SUGGEST,
    ItemResult,
    PathResult,
    adoption_verdict,
    band_of,
    band_stats,
    latency_stats,
    normalize_color,
    render_markdown,
    resolve_category,
    summarize,
    top1_accuracy,
    write_csv,
)

CATEGORY_THR = {"autofill_min_score": 0.9, "suggest_min_score": 0.55}
COLOR_THR = {"autofill_min_score": 0.95, "suggest_min_score": 0.5}


def _path(sub="TSHIRT", score=0.95, color="BLACK", color_score=0.96, latency=100.0, **kw):
    major = kw.pop("major", "TOP")
    return PathResult(
        sub=sub,
        sub_score=score,
        major=major,
        color=color,
        color_score=color_score,
        latency_ms=latency,
        **kw,
    )


def _item(pid, original, crop, gt_sub="TSHIRT", gt_color="BLACK", found=True):
    return ItemResult(
        product_id=pid,
        image_url=f"https://img/{pid}.jpg",
        gt_sub=gt_sub,
        gt_major="TOP",
        gt_color=gt_color,
        original=original,
        crop=crop,
        crop_found=found,
    )


def test_resolve_category_maps_depth3_to_sub_and_major():
    cats = [
        {"id": 1, "parentId": None, "nameEn": "MEN", "depth": 1},
        {"id": 5, "parentId": 1, "nameEn": "TOP", "depth": 2},
        {"id": 30, "parentId": 5, "nameEn": "TSHIRT", "depth": 3},
    ]
    assert resolve_category(30, cats) == ("TSHIRT", "TOP")
    assert resolve_category(5, cats) == (None, None)  # 소분류가 아니면 정답으로 못 쓴다
    assert resolve_category(999, cats) == (None, None)
    assert resolve_category(None, cats) == (None, None)


def test_normalize_color_uppercases_and_rejects_unknown():
    palette = {"BLACK", "NAVY"}
    assert normalize_color("black", palette) == "BLACK"
    assert normalize_color(" Navy ", palette) == "NAVY"
    assert normalize_color("teal", palette) is None
    assert normalize_color(None, palette) is None


def test_top1_accuracy_uses_paired_items_only():
    items = [
        _item(1, _path("TSHIRT"), _path("TSHIRT")),
        _item(2, _path("SHIRT"), _path("TSHIRT")),  # 크롭만 맞음
        _item(3, _path("TSHIRT"), PathResult(error="boom")),  # 크롭 실패 -> 짝 없음, 제외
        _item(4, _path("TSHIRT"), _path("TSHIRT"), gt_sub=None),  # 정답 없음, 제외
    ]
    assert top1_accuracy(items, "sub", "original") == (1, 2)
    assert top1_accuracy(items, "sub", "crop") == (2, 2)


def test_top1_accuracy_empty_has_zero_denominator():
    assert top1_accuracy([], "sub", "crop") == (0, 0)


@pytest.mark.parametrize(
    ("score", "band"),
    [
        (0.95, BAND_AUTOFILL),
        (0.9, BAND_AUTOFILL),  # 경계는 위 구간(resolve_action과 동일)
        (0.7, BAND_SUGGEST),
        (0.55, BAND_SUGGEST),
        (0.54, BAND_BELOW),
    ],
)
def test_band_of_boundaries(score, band):
    assert band_of(score, 0.9, 0.55) == band


def test_band_stats_counts_and_precision():
    items = [
        _item(1, _path("TSHIRT", 0.95), _path()),  # autofill, 정답
        _item(2, _path("SHIRT", 0.92), _path()),  # autofill, 오답
        _item(3, _path("TSHIRT", 0.6), _path()),  # suggest, 정답
        _item(4, _path("TSHIRT", 0.2), _path()),  # below, 정답
    ]
    stats = band_stats(items, "sub", "original", 0.9, 0.55)
    assert (stats[BAND_AUTOFILL].count, stats[BAND_AUTOFILL].correct) == (2, 1)
    assert stats[BAND_AUTOFILL].precision == 0.5
    assert stats[BAND_SUGGEST].precision == 1.0
    assert stats[BAND_BELOW].count == 1
    empty = band_stats([], "sub", "original", 0.9, 0.55)
    assert empty[BAND_AUTOFILL].precision is None


def test_latency_stats_mean_median_p95():
    stats = latency_stats([100.0, 200.0, 300.0, 400.0, 1000.0])
    assert stats["mean"] == 400.0
    assert stats["median"] == 300.0
    assert stats["p95"] == 1000.0
    assert latency_stats([]) is None


def test_adoption_verdict_applies_proposed_rule():
    ok, _ = adoption_verdict(0.60, 0.67, 1.5)  # +7%p, +1.5s
    assert ok is True
    gain_short, reason = adoption_verdict(0.60, 0.63, 0.5)  # +3%p
    assert gain_short is False and "미달" in reason
    slow, reason = adoption_verdict(0.60, 0.70, 2.5)  # 지연 초과
    assert slow is False and "초과" in reason
    assert adoption_verdict(0.60, 0.65, 2.0)[0] is True  # 경계값 포함
    assert adoption_verdict(None, 0.7, 1.0)[0] is None


def test_summarize_and_render_label_verdict_as_proposed(tmp_path):
    items = [
        _item(1, _path("SHIRT", latency=100), _path("TSHIRT", latency=900)),
        _item(2, _path("TSHIRT", latency=100), _path("TSHIRT", latency=900)),
        _item(3, _path("SHIRT", latency=100), _path("SHIRT", latency=900), found=False),
    ]
    summary = summarize(items, CATEGORY_THR, COLOR_THR)

    assert summary["n_items"] == 3
    assert summary["n_crop_found"] == 2
    assert summary["accuracy"]["sub"]["original"]["acc"] == pytest.approx(1 / 3)
    assert summary["accuracy"]["sub"]["crop"]["acc"] == pytest.approx(2 / 3)
    assert summary["latency_increase_s"] == pytest.approx(0.8)
    assert summary["verdict"] is True  # +33%p, +0.8s

    markdown = render_markdown(summary, {"BE": "http://be"})
    assert "제안 기준" in markdown and "확정 아님" in markdown
    assert "채택 기준 충족" in markdown

    csv_path = tmp_path / "out" / "items.csv"
    write_csv(items, csv_path)
    rows = list(csv.DictReader(csv_path.open(encoding="utf-8-sig")))
    assert len(rows) == 3
    assert rows[0]["original_sub"] == "SHIRT" and rows[0]["crop_sub"] == "TSHIRT"
    assert rows[2]["crop_found"] == "False"
