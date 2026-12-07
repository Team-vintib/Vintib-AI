"""경매 항목 답(`agent_tools.auction_tool`, `agent.decide`)과 BE 경매 조회(CH042 2.5, 2.15)."""

import httpx
import pytest

from app.chat import agent
from app.chat.agent_card import card_from_fields
from app.chat.agent_tools import AUCTION_LIVE_NOTICE, AuctionState
from app.shared import be_client

CARD = card_from_fields(
    7, {"product_id": 70, "title": "카고 팬츠", "sale_type": "AUCTION", "size_label": "M"}
)
OTHER = card_from_fields(8, {"product_id": 80, "title": "데님 자켓", "price": 50000})


def _auction(status: str = "RUNNING", product_id: int = 70) -> AuctionState:
    return AuctionState(
        auction_id=5, product_id=product_id, status=status, start_price=10000, bid_unit=1000
    )


@pytest.mark.parametrize("text", ["지금 입찰가 얼마임?", "경매 몇 분 남음?"])
def test_running_auction_points_to_the_auction_panel(text):
    found = agent.decide(text, [CARD], auction=_auction("RUNNING"))
    assert found is not None and found.answer == AUCTION_LIVE_NOTICE
    assert found.source_id == "auction:5"
    # 바뀌는 값(현재가, 남은 시간)은 숫자로 답하지 않는다.
    assert not any(ch.isdigit() for ch in found.answer)


def test_ready_auction():
    found = agent.decide("지금 입찰가 얼마임?", [CARD], auction=_auction("READY"))
    assert found is not None
    assert found.answer == "아직 경매가 시작되지 않았습니다. 시작가는 10,000P입니다."


def test_bid_unit():
    found = agent.decide("입찰 단위 얼마임?", [CARD], auction=_auction())
    assert found is not None and found.answer == "입찰 단위는 1,000P이고 시작가는 10,000P입니다."


def test_buy_now_question_on_an_auction_product_gets_the_start_price():
    found = agent.decide("즉구가 얼마임?", [CARD], auction=_auction())
    assert found is not None
    assert found.answer == "이 상품은 경매로 진행됩니다. 시작가는 10,000P입니다."
    without = agent.decide("즉구가 얼마임?", [CARD])
    assert without is not None and without.answer == "이 상품은 경매로 진행됩니다."


@pytest.mark.parametrize(
    "auction",
    [None, _auction("SUCCESS"), _auction("FAILED"), _auction(product_id=999)],
    ids=["no_auction", "success", "failed", "other_product"],
)
def test_abstains(auction):
    assert agent.decide("지금 입찰가 얼마임?", [CARD], auction=auction) is None


def test_auction_of_another_product_in_the_live():
    # 소개 중인 상품은 데님 자켓인데 진행 중인 경매는 카고 팬츠다.
    cards = [CARD, OTHER]
    assert (
        agent.decide("현재가 얼마예요?", cards, current_product_id=80, auction=_auction()) is None
    )
    found = agent.decide("카고 현재가 얼마예요?", cards, current_product_id=80, auction=_auction())
    assert found is not None and found.answer == f"[카고 팬츠] {AUCTION_LIVE_NOTICE}"


def test_status_change_allows_a_new_answer():
    ready = agent.decide("입찰 단위 얼마임?", [CARD], auction=_auction("READY"))
    running = agent.decide("입찰 단위 얼마임?", [CARD], auction=_auction("RUNNING"))
    assert ready is not None and running is not None and ready.key != running.key


# --- BE 조회 ----------------------------------------------------------------------


class _Response:
    def __init__(self, status_code: int, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


def _stub_get(monkeypatch, result):
    calls = []

    def fake_get(url, timeout):
        calls.append((url, timeout))
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(httpx, "get", fake_get)
    return calls


def test_fetch_current_auction(monkeypatch):
    body = {
        "data": {
            "auctionId": 5,
            "liveId": 3,
            "productId": 70,
            "status": "RUNNING",
            "startPrice": 10000,
            "bidUnit": 1000,
            "currentPrice": 45000,
        }
    }
    calls = _stub_get(monkeypatch, _Response(200, body))
    found = be_client.fetch_current_auction(3)
    assert found == be_client.BeAuction(5, 70, "RUNNING", 10000, 1000)
    assert calls[0][0].endswith("/api/lives/3/auctions/current")
    assert calls[0][1] == 0.3


@pytest.mark.parametrize(
    "result",
    [
        _Response(200, {"data": None}),  # 경매가 없거나 끝났다
        _Response(404, {}),
        _Response(200, {"data": {"auctionId": 5}}),  # 계약과 다른 응답
        httpx.ReadTimeout("slow"),
    ],
    ids=["no_auction", "not_found", "bad_body", "timeout"],
)
def test_fetch_current_auction_never_raises(monkeypatch, result):
    _stub_get(monkeypatch, result)
    assert be_client.fetch_current_auction(3) is None
