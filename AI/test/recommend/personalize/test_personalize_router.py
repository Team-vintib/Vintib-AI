"""개인화 추천 라우터 테스트 — 서비스를 가짜로 바꿔 요청 검증·응답 형태·503 매핑만 본다."""

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.recommend.personalize.schemas import (
    CandidateSyncResponse,
    PersonalizedItem,
    PersonalizedRequest,
    PersonalizedResponse,
    SignalCoverage,
    SignalType,
    Strategy,
)
from app.recommend.personalize.service import (
    PersonalizeService,
    VectorStoreUnavailable,
    get_personalize_service,
)


class _FakeService(PersonalizeService):
    def __init__(self, fail: bool = False) -> None:
        self.requests: list[PersonalizedRequest] = []
        self.synced: list[list[int]] = []
        self.deleted: list[int] = []
        self._fail = fail

    def recommend(self, request):
        if self._fail:
            raise VectorStoreUnavailable("down")
        self.requests.append(request)
        return PersonalizedResponse(
            strategy=Strategy.interaction,
            items=[
                PersonalizedItem(
                    product_id=7, score=0.83, anchor_product_id=101, anchor_type=SignalType.BID
                )
            ],
            signal_coverage=SignalCoverage(received=1, embedded=1),
        )

    def sync_candidates(self, product_ids):
        if self._fail:
            raise VectorStoreUnavailable("down")
        self.synced.append(list(product_ids))
        return CandidateSyncResponse(candidates=len(set(product_ids)), without_embedding=0)

    def delete_embedding(self, product_id):
        if self._fail:
            raise VectorStoreUnavailable("down")
        self.deleted.append(product_id)
        return product_id != 404


@pytest.fixture
def fake():
    service = _FakeService()
    app.dependency_overrides[get_personalize_service] = lambda: service
    yield service
    app.dependency_overrides.clear()


@pytest.fixture
def failing():
    app.dependency_overrides[get_personalize_service] = lambda: _FakeService(fail=True)
    yield
    app.dependency_overrides.clear()


client = TestClient(app)

_BODY = {
    "signals": [{"product_id": 101, "type": "BID", "occurred_at": "2026-12-01T12:00:00+09:00"}],
    "exclude_product_ids": [55, 56],
    "k": 60,
}


def test_personalized_contract(fake):
    resp = client.post("/recommend/products/personalized", json=_BODY)
    assert resp.status_code == 200
    assert resp.json() == {
        "strategy": "interaction",
        "items": [{"product_id": 7, "score": 0.83, "anchor_product_id": 101, "anchor_type": "BID"}],
        "signal_coverage": {"received": 1, "embedded": 1},
    }
    (request,) = fake.requests
    assert request.k == 60
    assert request.exclude_product_ids == [55, 56]


def test_naive_occurred_at_is_utc(fake):
    body = {"signals": [{"product_id": 1, "type": "WISH", "occurred_at": "2026-12-01T00:00:00"}]}
    assert client.post("/recommend/products/personalized", json=body).status_code == 200
    assert fake.requests[0].signals[0].occurred_at.utcoffset().total_seconds() == 0


def test_empty_body_uses_defaults(fake):
    assert client.post("/recommend/products/personalized", json={}).status_code == 200
    assert fake.requests[0].k == 60
    assert fake.requests[0].signals == []


@pytest.mark.parametrize(
    "body",
    [
        {"k": 0},
        {"k": 201},
        {
            "signals": [{"product_id": 1, "type": "BID", "occurred_at": "2026-12-01T00:00:00Z"}]
            * 101
        },
        {"exclude_product_ids": list(range(1, 502))},
        {"signals": [{"product_id": 1, "type": "VIEW", "occurred_at": "2026-12-01T00:00:00Z"}]},
        {"signals": [{"product_id": 0, "type": "BID", "occurred_at": "2026-12-01T00:00:00Z"}]},
    ],
)
def test_personalized_422(fake, body):
    assert client.post("/recommend/products/personalized", json=body).status_code == 422


def test_personalized_503_when_vector_store_down(failing):
    resp = client.post("/recommend/products/personalized", json=_BODY)
    assert resp.status_code == 503


def test_sync_candidates_contract(fake):
    resp = client.put("/recommend/products/candidates", json={"product_ids": [1, 2, 2, 3]})
    assert resp.status_code == 200
    assert resp.json() == {"candidates": 3, "without_embedding": 0}
    assert fake.synced == [[1, 2, 2, 3]]


@pytest.mark.parametrize("body", [{"product_ids": []}, {}, {"product_ids": [-1]}])
def test_sync_candidates_422(fake, body):
    assert client.put("/recommend/products/candidates", json=body).status_code == 422


def test_sync_candidates_503_when_vector_store_down(failing):
    resp = client.put("/recommend/products/candidates", json={"product_ids": [1]})
    assert resp.status_code == 503


def test_mock_listing_endpoint_is_gone():
    """CH035에서 목업 `GET /recommend/products`를 제거했다."""
    assert client.get("/recommend/products").status_code in (404, 405)


def test_similar_route_still_resolves(fake):
    """새 경로가 `/recommend/products/{id}/similar`를 가로채지 않는다."""
    resp = client.get("/recommend/products/42/similar", params={"k": 0})
    assert resp.status_code == 422  # similar 라우터의 k 검증에 도달했다는 뜻


def test_delete_embedding_204(fake):
    resp = client.delete("/recommend/products/7/embedding")
    assert resp.status_code == 204
    assert resp.content == b""
    assert fake.deleted == [7]


def test_delete_embedding_204_even_when_nothing_deleted(fake):
    assert client.delete("/recommend/products/404/embedding").status_code == 204


@pytest.mark.parametrize("product_id", ["0", "-1"])
def test_delete_embedding_422_for_non_positive_id(fake, product_id):
    assert client.delete(f"/recommend/products/{product_id}/embedding").status_code == 422
    assert fake.deleted == []


def test_delete_embedding_503_when_vector_store_down(failing):
    assert client.delete("/recommend/products/7/embedding").status_code == 503
