"""`profile.score_lives` 순수 로직 테스트 — 합성 벡터만 쓴다(DB 없음)."""

from datetime import UTC, datetime

import numpy as np
import pytest

from app.recommend.personalize import profile
from app.recommend.personalize.profile import (
    LiveLineup,
    Signal,
    build_clusters,
    score_lives,
    weigh_signals,
)

NOW = datetime(2026, 12, 5, tzinfo=UTC)

DENIM = [1.0, 0.0, 0.0]
DRESS = [0.0, 1.0, 0.0]


def _cos(*values: float) -> float:
    """첫 축(DENIM)과의 코사인."""
    arr = np.asarray(values, dtype=np.float64)
    return float(arr[0] / np.linalg.norm(arr))


def _profile(signals: list[tuple[int, str]], vectors: dict[int, list[float]]):
    weighted = weigh_signals([Signal(pid, type_, NOW) for pid, type_ in signals], now=NOW)
    return build_clusters(weighted, vectors), weighted


def test_live_score_is_mean_of_top_three_lineup_items():
    vectors = {
        1: DENIM,
        10: [1.0, 0.1, 0.0],
        11: [1.0, 0.2, 0.0],
        12: [1.0, 0.3, 0.0],
        13: [1.0, 0.9, 0.0],
    }
    clusters, weighted = _profile([(1, "PURCHASE")], vectors)
    (rec,) = score_lives(clusters, weighted, [LiveLineup(7, [13, 12, 11, 10])], vectors, k=5)
    expected = (_cos(1.0, 0.1) + _cos(1.0, 0.2) + _cos(1.0, 0.3)) / 3
    assert rec.live_id == 7
    assert rec.score == pytest.approx(expected)
    assert rec.matched_product_id == 10
    assert (rec.anchor_product_id, rec.anchor_type) == (1, "PURCHASE")


def test_fewer_than_three_items_average_what_exists():
    vectors = {1: DENIM, 10: [1.0, 0.1, 0.0], 11: [1.0, 0.4, 0.0]}
    clusters, weighted = _profile([(1, "PURCHASE")], vectors)
    (rec,) = score_lives(clusters, weighted, [LiveLineup(7, [10, 11])], vectors, k=5)
    assert rec.score == pytest.approx((_cos(1.0, 0.1) + _cos(1.0, 0.4)) / 2)


def test_long_lineup_is_not_penalized():
    vectors = {1: DENIM, 10: [1.0, 0.1, 0.0], 90: DRESS, 91: DRESS, 92: DRESS}
    clusters, weighted = _profile([(1, "PURCHASE")], vectors)
    short, long_ = score_lives(
        clusters,
        weighted,
        [LiveLineup(1, [10]), LiveLineup(2, [10, 90, 91, 92])],
        vectors,
        k=5,
    )
    assert short.score == pytest.approx(long_.score)
    assert [short.live_id, long_.live_id] == [1, 2]  # 동점은 live_id 오름차순


@pytest.mark.parametrize("type_", ["WISH", "TRYON", "BID"])
def test_lineup_item_that_is_a_signal_product_scores_one(type_):
    vectors = {1: DENIM, 10: [1.0, 0.1, 0.0]}
    clusters, weighted = _profile([(1, type_)], vectors)
    direct, similar = score_lives(
        clusters, weighted, [LiveLineup(1, [10]), LiveLineup(2, [1])], vectors, k=5
    )
    assert (direct.live_id, direct.score) == (2, profile.DIRECT_MATCH_SCORE)
    assert (direct.matched_product_id, direct.anchor_product_id, direct.anchor_type) == (
        1,
        1,
        type_,
    )
    assert similar.live_id == 1


def test_direct_match_works_without_any_embedding():
    clusters, weighted = _profile([(1, "WISH")], {})
    assert clusters == []
    (rec,) = score_lives(clusters, weighted, [LiveLineup(3, [1, 2])], {}, k=5)
    assert (rec.live_id, rec.score, rec.matched_product_id) == (3, 1.0, 1)


def test_purchased_product_is_not_a_direct_match():
    clusters, weighted = _profile([(1, "PURCHASE")], {})
    assert score_lives(clusters, weighted, [LiveLineup(3, [1])], {}, k=5) == []


def test_items_below_floor_or_without_embedding_are_skipped():
    vectors = {1: DENIM, 10: [1.0, 0.1, 0.0], 90: DRESS}
    clusters, weighted = _profile([(1, "PURCHASE")], vectors)
    recs = score_lives(
        clusters,
        weighted,
        [
            LiveLineup(1, [10, 90, 404]),  # 90은 하한 미만, 404는 임베딩 없음
            LiveLineup(2, [90]),  # 하한 미만뿐
            LiveLineup(3, [404]),  # 임베딩 없음뿐
        ],
        vectors,
        k=5,
    )
    assert [rec.live_id for rec in recs] == [1]
    assert recs[0].score == pytest.approx(_cos(1.0, 0.1))


def test_item_takes_best_cluster_and_its_anchor():
    vectors = {1: DENIM, 2: DRESS, 20: [0.1, 1.0, 0.0]}
    clusters, weighted = _profile([(1, "BID"), (2, "WISH")], vectors)
    assert len(clusters) == 2
    (rec,) = score_lives(clusters, weighted, [LiveLineup(5, [20])], vectors, k=5)
    assert (rec.anchor_product_id, rec.anchor_type) == (2, "WISH")


def test_duplicate_lineup_ids_count_once():
    vectors = {1: DENIM, 10: [1.0, 0.1, 0.0], 11: [1.0, 0.6, 0.0]}
    clusters, weighted = _profile([(1, "PURCHASE")], vectors)
    (rec,) = score_lives(clusters, weighted, [LiveLineup(7, [10, 10, 10, 11])], vectors, k=5)
    assert rec.score == pytest.approx((_cos(1.0, 0.1) + _cos(1.0, 0.6)) / 2)


def test_sorted_by_score_and_cut_to_k():
    vectors = {1: DENIM, 10: [1.0, 0.1, 0.0], 11: [1.0, 0.3, 0.0], 12: [1.0, 0.5, 0.0]}
    clusters, weighted = _profile([(1, "PURCHASE")], vectors)
    lives = [LiveLineup(1, [12]), LiveLineup(2, [10]), LiveLineup(3, [11])]
    assert [r.live_id for r in score_lives(clusters, weighted, lives, vectors, k=2)] == [2, 3]
    assert score_lives(clusters, weighted, lives, vectors, k=0) == []
