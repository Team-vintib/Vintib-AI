"""`app/recommend/personalize/profile.py` 순수 로직 테스트 — 합성 벡터만 쓴다(DB 없음)."""

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from app.recommend.personalize import profile
from app.recommend.personalize.profile import (
    InterestCluster,
    Neighbor,
    Signal,
    WeightedSignal,
    allocate_slots,
    build_clusters,
    merge,
    weigh_signals,
)

NOW = datetime(2026, 12, 3, tzinfo=UTC)


def _unit(*values: float) -> list[float]:
    arr = np.asarray(values, dtype=np.float64)
    return (arr / np.linalg.norm(arr)).tolist()


def _signal(pid: int, type_: str, days_ago: float = 0.0) -> Signal:
    return Signal(product_id=pid, type=type_, occurred_at=NOW - timedelta(days=days_ago))


# --- weigh_signals -----------------------------------------------------------


def test_type_weight_order_at_same_time():
    weighted = weigh_signals(
        [_signal(1, "WISH"), _signal(2, "TRYON"), _signal(3, "PURCHASE"), _signal(4, "BID")],
        now=NOW,
    )
    assert [ws.product_id for ws in weighted] == [4, 3, 2, 1]
    assert [ws.weight for ws in weighted] == pytest.approx([1.0, 0.8, 0.6, 0.5])


def test_custom_type_weights_change_order():
    signals = [_signal(1, "WISH"), _signal(2, "BID")]
    default = weigh_signals(signals, now=NOW)
    assert [ws.product_id for ws in default] == [2, 1]

    custom = weigh_signals(signals, now=NOW, type_weights={"BID": 0.1, "WISH": 0.9})
    assert [ws.product_id for ws in custom] == [1, 2]
    assert [ws.weight for ws in custom] == pytest.approx([0.9, 0.1])
    # 사용자 가중치에 없는 유형은 버린다.
    only_bid = weigh_signals(signals, now=NOW, type_weights={"BID": 1.0})
    assert [ws.product_id for ws in only_bid] == [2]


def test_infinite_half_life_disables_decay():
    weighted = weigh_signals(
        [_signal(1, "BID", days_ago=0), _signal(2, "BID", days_ago=400)],
        now=NOW,
        half_life_days=math.inf,
    )
    assert [ws.weight for ws in weighted] == [1.0, 1.0]


def test_half_life_decay():
    (ws,) = weigh_signals([_signal(1, "BID", days_ago=30)], now=NOW)
    assert ws.weight == pytest.approx(0.5)
    (ws,) = weigh_signals([_signal(1, "BID", days_ago=60)], now=NOW)
    assert ws.weight == pytest.approx(0.25)


def test_old_bid_ranks_below_fresh_wish():
    weighted = weigh_signals([_signal(1, "BID", days_ago=90), _signal(2, "WISH")], now=NOW)
    assert [ws.product_id for ws in weighted] == [2, 1]


def test_future_signal_counts_as_zero_days():
    (ws,) = weigh_signals([_signal(1, "TRYON", days_ago=-5)], now=NOW)
    assert ws.weight == pytest.approx(0.6)


def test_naive_datetime_is_treated_as_utc():
    naive = Signal(product_id=1, type="BID", occurred_at=datetime(2026, 11, 3))
    (ws,) = weigh_signals([naive], now=NOW)
    assert ws.weight == pytest.approx(0.5)


def test_same_product_keeps_strongest_signal():
    weighted = weigh_signals(
        [_signal(1, "WISH"), _signal(1, "BID", days_ago=60), _signal(1, "PURCHASE")], now=NOW
    )
    assert weighted == [WeightedSignal(product_id=1, type="PURCHASE", weight=pytest.approx(0.8))]


def test_tie_breaks_by_product_id():
    weighted = weigh_signals([_signal(9, "BID"), _signal(3, "BID")], now=NOW)
    assert [ws.product_id for ws in weighted] == [3, 9]


def test_unknown_type_is_dropped():
    assert weigh_signals([_signal(1, "VIEW")], now=NOW) == []


# --- build_clusters ----------------------------------------------------------


def _weighted(*pairs: tuple[int, float]) -> list[WeightedSignal]:
    return [WeightedSignal(product_id=pid, type="BID", weight=w) for pid, w in pairs]


def test_similar_signals_join_one_cluster():
    vectors = {1: _unit(1, 0, 0), 2: _unit(1, 0.1, 0)}
    clusters = build_clusters(_weighted((1, 1.0), (2, 0.5)), vectors)
    assert len(clusters) == 1
    assert [m.product_id for m in clusters[0].members] == [1, 2]
    assert clusters[0].weight == pytest.approx(1.5)
    assert np.linalg.norm(clusters[0].centroid) == pytest.approx(1.0)


def test_distinct_interests_stay_separate():
    """데님과 원피스를 함께 좋아하는 사람 — 평균 벡터 하나로 뭉개지 않는다."""
    vectors = {1: _unit(1, 0, 0), 2: _unit(0, 1, 0), 3: _unit(0.1, 1, 0)}
    clusters = build_clusters(_weighted((1, 1.0), (2, 0.8), (3, 0.6)), vectors)
    assert len(clusters) == 2
    # 가중치 합: {2,3}=1.4 > {1}=1.0
    assert [m.product_id for m in clusters[0].members] == [2, 3]
    assert [m.product_id for m in clusters[1].members] == [1]


def test_signal_without_embedding_is_skipped():
    clusters = build_clusters(_weighted((1, 1.0), (2, 0.5)), {2: _unit(0, 1)})
    assert len(clusters) == 1
    assert [m.product_id for m in clusters[0].members] == [2]


def test_no_embedding_means_no_cluster():
    assert build_clusters(_weighted((1, 1.0)), {}) == []


def test_zero_vector_is_skipped():
    assert build_clusters(_weighted((1, 1.0)), {1: [0.0, 0.0]}) == []


def test_keeps_at_most_max_clusters_by_weight():
    eye = np.eye(6)
    vectors = {pid: eye[pid - 1].tolist() for pid in range(1, 7)}
    weights = [(1, 0.2), (2, 0.9), (3, 0.5), (4, 0.7), (5, 0.1), (6, 0.8)]
    clusters = build_clusters(_weighted(*weights), vectors)
    assert len(clusters) == profile.MAX_CLUSTERS
    assert [c.members[0].product_id for c in clusters] == [2, 6, 4, 3]


# --- allocate_slots ----------------------------------------------------------


def test_slots_follow_weight_ratio_with_minimum_one():
    assert allocate_slots([3.0, 1.0], 10) == [7, 3]  # 1+1 기본, 남은 8을 6:2
    assert allocate_slots([100.0, 0.001], 5) == [4, 1]


def test_slots_sum_to_k_with_largest_remainder():
    slots = allocate_slots([1.0, 1.0, 1.0], 10)
    assert sum(slots) == 10
    assert slots == [4, 3, 3]  # 잔여 동점은 앞 묶음이 먼저


def test_fewer_slots_than_clusters():
    assert allocate_slots([1.0, 2.0, 3.0], 2) == [1, 1, 0]


def test_no_clusters():
    assert allocate_slots([], 10) == []


# --- merge -------------------------------------------------------------------


def _cluster(*members: tuple[int, str, float, list[float]]) -> InterestCluster:
    weighted = [WeightedSignal(pid, type_, w) for pid, type_, w, _ in members]
    vectors = [np.asarray(v, dtype=np.float64) for _, _, _, v in members]
    centroid = np.sum([w * v for (_, _, w, _), v in zip(members, vectors, strict=True)], axis=0)
    return InterestCluster(
        centroid=centroid / np.linalg.norm(centroid),
        weight=sum(w for _, _, w, _ in members),
        members=weighted,
        member_vectors=vectors,
    )


def _nb(pid: int, score: float, vec: list[float] | None = None) -> Neighbor:
    return Neighbor(product_id=pid, score=score, embedding=vec or [1.0, 0.0])


def test_interleaves_clusters():
    a = _cluster((1, "BID", 1.0, _unit(1, 0)))
    b = _cluster((2, "WISH", 1.0, _unit(0, 1)))
    neighbors = [
        [_nb(10, 0.9), _nb(11, 0.8), _nb(12, 0.7)],
        [_nb(20, 0.95, _unit(0, 1)), _nb(21, 0.85, _unit(0, 1)), _nb(22, 0.75, _unit(0, 1))],
    ]
    result = merge([a, b], neighbors, k=4)
    assert [r.product_id for r in result] == [10, 20, 11, 21]


def test_shared_product_goes_to_closest_cluster():
    a = _cluster((1, "BID", 1.0, _unit(1, 0)))
    b = _cluster((2, "WISH", 1.0, _unit(0, 1)))
    neighbors = [[_nb(10, 0.6)], [_nb(10, 0.9, _unit(0, 1))]]
    (only,) = merge([a, b], neighbors, k=5)
    assert only.product_id == 10
    assert only.score == pytest.approx(0.9)
    assert (only.anchor_product_id, only.anchor_type) == (2, "WISH")


def test_drops_below_min_score_and_does_not_pad():
    a = _cluster((1, "BID", 1.0, _unit(1, 0)))
    result = merge([a], [[_nb(10, 0.9), _nb(11, profile.MIN_SCORE - 0.01)]], k=10)
    assert [r.product_id for r in result] == [10]


def test_excluded_ids_are_dropped():
    a = _cluster((1, "BID", 1.0, _unit(1, 0)))
    result = merge(
        [a], [[_nb(1, 0.99), _nb(10, 0.9), _nb(55, 0.8)]], k=10, exclude_product_ids={1, 55}
    )
    assert [r.product_id for r in result] == [10]


def test_shortfall_is_filled_by_other_clusters():
    """작은 묶음이 몫을 못 채우면 큰 묶음의 다음 결과가 그 자리를 쓴다."""
    big = _cluster((1, "BID", 3.0, _unit(1, 0)))
    small = _cluster((2, "WISH", 1.0, _unit(0, 1)))
    neighbors = [[_nb(pid, 0.9 - pid * 0.01) for pid in range(10, 16)], []]
    result = merge([big, small], neighbors, k=4)
    assert [r.product_id for r in result] == [10, 11, 12, 13]


def test_anchor_is_closest_member_in_cluster():
    cluster = _cluster(
        (1, "BID", 1.0, _unit(1, 0.3)),
        (2, "TRYON", 0.6, _unit(1, -0.3)),
    )
    result = merge(
        [cluster],
        [[_nb(10, 0.9, _unit(1, 0.35)), _nb(11, 0.8, _unit(1, -0.35))]],
        k=2,
    )
    assert [(r.product_id, r.anchor_product_id, r.anchor_type) for r in result] == [
        (10, 1, "BID"),
        (11, 2, "TRYON"),
    ]


def test_deterministic_tie_order():
    a = _cluster((1, "BID", 1.0, _unit(1, 0)))
    result = merge([a], [[_nb(12, 0.8), _nb(10, 0.8), _nb(11, 0.8)]], k=3)
    assert [r.product_id for r in result] == [10, 11, 12]


def test_length_mismatch_raises():
    a = _cluster((1, "BID", 1.0, _unit(1, 0)))
    with pytest.raises(ValueError):
        merge([a], [], k=3)
