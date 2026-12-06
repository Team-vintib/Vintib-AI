"""라이브 추천 라우터 테스트 — 서비스를 가짜로 바꿔 요청 검증·응답 형태·503 매핑만 본다."""

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.recommend.personalize.schemas import (
    LivePersonalizedItem,
    LivePersonalizedRequest,
    LivePersonalizedResponse,
    SignalCoverage,
    SignalType,
    Strategy,
)
from app.recommend.personalize.service import (
    PersonalizeService,
    VectorStoreUnavailable,
    get_personalize_service,
)

_URL = "/recommend/lives/personalized"
_SIGNAL = {"product_id": 101, "type": "WISH", "occurred_at": "2026-12-01T12:00:00+09:00"}


class _FakeService(PersonalizeService):
    def __init__(self, fail: bool = False) -> None:
        self.requests: list[LivePersonalizedRequest] = []
        self._fail = fail

    def recommend_lives(self, request):
        if self._fail:
            raise VectorStoreUnavailable("down")
        self.requests.append(request)
        return LivePersonalizedResponse(
            strategy=Strategy.interaction,
            items=[
                LivePersonalizedItem(
                    live_id=7,
                    score=0.91,
                    matched_product_id=33,
                    anchor_product_id=101,
                    anchor_type=SignalType.WISH,
                )
            ],
            signal_coverage=SignalCoverage(received=1, embedded=1),
            lives_without_embedding=2,
        )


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


def test_live_personalized_contract(fake):
    body = {"signals": [_SIGNAL], "lives": [{"live_id": 7, "product_ids": [33, 34]}], "k": 10}
    resp = client.post(_URL, json=body)
    assert resp.status_code == 200
    assert resp.json() == {
        "strategy": "interaction",
        "items": [
            {
                "live_id": 7,
                "score": 0.91,
                "matched_product_id": 33,
                "anchor_product_id": 101,
                "anchor_type": "WISH",
            }
        ],
        "signal_coverage": {"received": 1, "embedded": 1},
        "lives_without_embedding": 2,
    }
    (request,) = fake.requests
    assert request.k == 10
    assert request.lives[0].product_ids == [33, 34]


def test_defaults(fake):
    assert (
        client.post(_URL, json={"lives": [{"live_id": 1, "product_ids": [2]}]}).status_code == 200
    )
    assert fake.requests[0].k == 20
    assert fake.requests[0].signals == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"lives": []},
        {"lives": [{"live_id": 1, "product_ids": []}]},
        {"lives": [{"live_id": 0, "product_ids": [1]}]},
        {"lives": [{"live_id": 1, "product_ids": [0]}]},
        {"lives": [{"live_id": 1, "product_ids": list(range(1, 102))}]},
        {"lives": [{"live_id": i, "product_ids": [1]} for i in range(1, 202)]},
        {"lives": [{"live_id": 1, "product_ids": [1]}, {"live_id": 1, "product_ids": [2]}]},
        {"lives": [{"live_id": 1, "product_ids": [1]}], "k": 0},
        {"lives": [{"live_id": 1, "product_ids": [1]}], "k": 51},
        {"lives": [{"live_id": 1, "product_ids": [1]}], "signals": [_SIGNAL] * 101},
        {
            "lives": [{"live_id": 1, "product_ids": [1]}],
            "signals": [{**_SIGNAL, "type": "VIEW"}],
        },
    ],
)
def test_live_personalized_422(fake, body):
    assert client.post(_URL, json=body).status_code == 422
    assert fake.requests == []


def test_vector_store_failure_is_503(failing):
    resp = client.post(_URL, json={"lives": [{"live_id": 1, "product_ids": [2]}]})
    assert resp.status_code == 503
