"""`PersonalizeService.recommend_lives` 테스트 — 저장소 함수를 가짜로 갈아끼운다(DB 없음).

점수 규칙은 `test_live_recommend_profile.py`가 본다. 여기서는 임베딩 조회 한 번으로 신호와
편성 상품을 함께 가져오는지, `strategy`·커버리지·임베딩 없는 라이브 수·DB 장애 변환을 본다.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import OperationalError

from app.recommend.personalize.embedding_store import CandidateSyncResult
from app.recommend.personalize.schemas import LivePersonalizedRequest, Strategy
from app.recommend.personalize.service import PersonalizeService, VectorStoreUnavailable

NOW = datetime(2026, 12, 5, tzinfo=UTC)

DENIM = [1.0, 0.0, 0.0]
DRESS = [0.0, 1.0, 0.0]


class _FakeStore:
    def __init__(self, embeddings: dict[int, list[float]]):
        self.embeddings = embeddings
        self.fetch_calls: list[list[int]] = []

    def fetch(self, product_ids):
        ids = list(product_ids)
        self.fetch_calls.append(ids)
        return {pid: self.embeddings[pid] for pid in ids if pid in self.embeddings}

    def nearest(self, *args, **kwargs):
        raise AssertionError("라이브 추천은 벡터 검색을 쓰지 않는다")


def _service(store: _FakeStore) -> PersonalizeService:
    return PersonalizeService(
        fetch_embeddings=store.fetch,
        find_nearest=store.nearest,
        sync_candidates=lambda ids: CandidateSyncResult(0, 0),
        clock=lambda: NOW,
    )


def _request(signals, lives, k=20) -> LivePersonalizedRequest:
    return LivePersonalizedRequest(
        signals=[
            {"product_id": pid, "type": t, "occurred_at": (NOW - timedelta(days=d)).isoformat()}
            for pid, t, d in signals
        ],
        lives=[{"live_id": live_id, "product_ids": pids} for live_id, pids in lives],
        k=k,
    )


def test_no_signals_returns_none_without_db_call():
    store = _FakeStore({10: DENIM})
    resp = _service(store).recommend_lives(_request([], [(1, [10])]))
    assert resp.strategy == Strategy.none
    assert resp.items == []
    assert (resp.signal_coverage.received, resp.lives_without_embedding) == (0, 0)
    assert store.fetch_calls == []


def test_signals_and_lineups_are_fetched_in_one_call():
    store = _FakeStore({1: DENIM, 10: [1.0, 0.1, 0.0], 20: DRESS})
    resp = _service(store).recommend_lives(
        _request([(1, "BID", 0)], [(7, [10, 20]), (8, [20, 404]), (9, [404])])
    )
    assert store.fetch_calls == [[1, 10, 20, 404]]
    assert resp.strategy == Strategy.interaction
    assert [item.live_id for item in resp.items] == [7]
    item = resp.items[0]
    assert (item.matched_product_id, item.anchor_product_id, item.anchor_type.value) == (
        10,
        1,
        "BID",
    )
    assert item.score == round(item.score, 4)
    assert (resp.signal_coverage.received, resp.signal_coverage.embedded) == (1, 1)
    assert resp.lives_without_embedding == 1  # 9번만 편성 임베딩이 하나도 없다


def test_wished_product_in_lineup_ranks_first_even_without_embedding():
    store = _FakeStore({1: DENIM, 10: [1.0, 0.1, 0.0]})
    resp = _service(store).recommend_lives(
        _request([(1, "BID", 0), (2, "WISH", 0)], [(7, [10]), (8, [2])])
    )
    assert [item.live_id for item in resp.items] == [8, 7]
    assert resp.items[0].score == 1.0
    assert (resp.items[0].matched_product_id, resp.items[0].anchor_product_id) == (2, 2)
    assert (resp.signal_coverage.received, resp.signal_coverage.embedded) == (2, 1)


def test_direct_match_alone_is_interaction_strategy():
    store = _FakeStore({})
    resp = _service(store).recommend_lives(_request([(2, "WISH", 0)], [(8, [2]), (9, [3])]))
    assert resp.strategy == Strategy.interaction
    assert [item.live_id for item in resp.items] == [8]
    assert resp.lives_without_embedding == 2


def test_unusable_signals_return_none():
    store = _FakeStore({10: DENIM})
    resp = _service(store).recommend_lives(_request([(1, "PURCHASE", 0)], [(7, [10]), (8, [404])]))
    assert resp.strategy == Strategy.none
    assert resp.items == []
    assert (resp.signal_coverage.received, resp.signal_coverage.embedded) == (1, 0)
    assert resp.lives_without_embedding == 0


def test_k_limits_items():
    store = _FakeStore({1: DENIM, 10: [1.0, 0.1, 0.0], 11: [1.0, 0.2, 0.0], 12: [1.0, 0.3, 0.0]})
    resp = _service(store).recommend_lives(
        _request([(1, "BID", 0)], [(1, [12]), (2, [11]), (3, [10])], k=2)
    )
    assert [item.live_id for item in resp.items] == [3, 2]


def test_db_failure_becomes_vector_store_unavailable():
    def boom(_ids):
        raise OperationalError("select", {}, Exception("down"))

    service = PersonalizeService(fetch_embeddings=boom, clock=lambda: NOW)
    with pytest.raises(VectorStoreUnavailable):
        service.recommend_lives(_request([(1, "BID", 0)], [(7, [10])]))
