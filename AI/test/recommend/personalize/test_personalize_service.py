"""`PersonalizeService` 테스트 — 저장소 함수를 가짜로 갈아끼워 조율만 검증한다(DB 없음).

랭킹 세부(가중치·묶음·배분)는 `test_personalize_profile.py`가 본다. 여기서는 신호 → 임베딩
조회 → 묶음별 최근접 호출 → 병합의 연결과, 제외·커버리지·`strategy`·DB 장애 변환을 본다.
"""

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from sqlalchemy.exc import OperationalError

from app.recommend.personalize import profile
from app.recommend.personalize.embedding_store import CandidateSyncResult, NearestGarment
from app.recommend.personalize.schemas import PersonalizedRequest, Strategy
from app.recommend.personalize.service import PersonalizeService, VectorStoreUnavailable

NOW = datetime(2026, 12, 3, tzinfo=UTC)

DENIM = [1.0, 0.0, 0.0]
DRESS = [0.0, 1.0, 0.0]


class _FakeStore:
    def __init__(self, embeddings: dict[int, list[float]], catalog: dict[int, list[float]]):
        self.embeddings = embeddings
        self.catalog = catalog  # 후보 상품 → 벡터
        self.fetch_calls: list[list[int]] = []
        self.nearest_calls: list[dict] = []

    def fetch(self, product_ids):
        ids = list(product_ids)
        self.fetch_calls.append(ids)
        return {pid: self.embeddings[pid] for pid in ids if pid in self.embeddings}

    def nearest(self, embedding, k, exclude_product_ids=(), min_score=None):
        self.nearest_calls.append(
            {"k": k, "exclude": set(exclude_product_ids), "min_score": min_score}
        )
        query = np.asarray(embedding)
        scored = []
        for pid, vec in self.catalog.items():
            if pid in set(exclude_product_ids):
                continue
            v = np.asarray(vec) / np.linalg.norm(vec)
            scored.append(NearestGarment(product_id=pid, score=float(v @ query), embedding=vec))
        scored.sort(key=lambda m: (-m.score, m.product_id))
        return scored[:k]


def _service(store: _FakeStore, sync=None) -> PersonalizeService:
    return PersonalizeService(
        fetch_embeddings=store.fetch,
        find_nearest=store.nearest,
        sync_candidates=sync or (lambda ids: CandidateSyncResult(0, 0)),
        clock=lambda: NOW,
    )


def _request(signals, exclude=(), k=10) -> PersonalizedRequest:
    return PersonalizedRequest(
        signals=[
            {"product_id": pid, "type": t, "occurred_at": (NOW - timedelta(days=d)).isoformat()}
            for pid, t, d in signals
        ],
        exclude_product_ids=list(exclude),
        k=k,
    )


def test_no_signals_returns_none_strategy_without_db_call():
    store = _FakeStore({}, {})
    resp = _service(store).recommend(_request([]))
    assert resp.strategy == Strategy.none
    assert resp.items == []
    assert resp.signal_coverage.received == 0
    assert store.fetch_calls == []
    assert store.nearest_calls == []


def test_signals_without_embedding_return_none_strategy():
    store = _FakeStore({}, {10: DENIM})
    resp = _service(store).recommend(_request([(1, "BID", 0), (2, "WISH", 0)]))
    assert resp.strategy == Strategy.none
    assert resp.items == []
    assert (resp.signal_coverage.received, resp.signal_coverage.embedded) == (2, 0)
    assert store.nearest_calls == []


def test_two_interests_are_searched_separately_and_interleaved():
    store = _FakeStore(
        embeddings={1: DENIM, 2: DRESS},
        catalog={
            10: [1.0, 0.1, 0.0],
            11: [1.0, 0.3, 0.0],
            20: [0.1, 1.0, 0.0],
            21: [0.3, 1.0, 0.0],
            99: [0.0, 0.0, 1.0],  # 어느 관심사와도 멀다 → 하한에 걸린다
        },
    )
    resp = _service(store).recommend(_request([(1, "BID", 0), (2, "BID", 0)]))
    assert resp.strategy == Strategy.interaction
    assert len(store.nearest_calls) == 2
    assert [item.product_id for item in resp.items] == [10, 20, 11, 21]
    anchors = {item.product_id: item.anchor_product_id for item in resp.items}
    assert anchors == {10: 1, 11: 1, 20: 2, 21: 2}
    assert all(call["min_score"] == profile.MIN_SCORE for call in store.nearest_calls)


def test_signal_products_and_excludes_never_come_back():
    store = _FakeStore(
        embeddings={1: DENIM},
        catalog={1: DENIM, 2: DENIM, 10: [1.0, 0.1, 0.0], 55: [1.0, 0.05, 0.0]},
    )
    # 2는 신호로 왔지만 임베딩이 없다 — 그래도 결과에서 빠져야 한다.
    resp = _service(store).recommend(_request([(1, "BID", 0), (2, "WISH", 0)], exclude=[55]))
    assert [item.product_id for item in resp.items] == [10]
    assert store.nearest_calls[0]["exclude"] == {1, 2, 55}
    assert (resp.signal_coverage.received, resp.signal_coverage.embedded) == (2, 1)


def test_duplicate_signals_count_once_in_coverage():
    store = _FakeStore(embeddings={1: DENIM}, catalog={10: DENIM})
    resp = _service(store).recommend(_request([(1, "BID", 0), (1, "WISH", 3)]))
    assert resp.signal_coverage.received == 1
    assert resp.items[0].anchor_type.value == "BID"


def test_k_limits_items_and_is_passed_to_search():
    catalog = {pid: [1.0, pid * 0.01, 0.0] for pid in range(10, 30)}
    store = _FakeStore(embeddings={1: DENIM}, catalog=catalog)
    resp = _service(store).recommend(_request([(1, "BID", 0)], k=5))
    assert len(resp.items) == 5
    assert store.nearest_calls[0]["k"] == 5


def test_scores_are_rounded():
    store = _FakeStore(embeddings={1: DENIM}, catalog={10: [1.0, 0.123456, 0.0]})
    resp = _service(store).recommend(_request([(1, "BID", 0)]))
    assert resp.items[0].score == round(resp.items[0].score, 4)


def test_db_error_becomes_vector_store_unavailable():
    def _boom(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    service = PersonalizeService(
        fetch_embeddings=_boom, find_nearest=_boom, sync_candidates=_boom, clock=lambda: NOW
    )
    with pytest.raises(VectorStoreUnavailable):
        service.recommend(_request([(1, "BID", 0)]))
    with pytest.raises(VectorStoreUnavailable):
        service.sync_candidates([1, 2])


def test_sync_candidates_passes_ids_and_maps_result():
    received = []

    def _sync(ids):
        received.append(list(ids))
        return CandidateSyncResult(candidates=2, without_embedding=1)

    resp = _service(_FakeStore({}, {}), sync=_sync).sync_candidates([3, 4])
    assert received == [[3, 4]]
    assert (resp.candidates, resp.without_embedding) == (2, 1)
