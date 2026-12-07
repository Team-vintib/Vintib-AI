"""채팅 에이전트 1층의 도구와 `decide()` — 항목 → 상품 → 값 → 틀 문장(`agent_tools.py`, `agent.py`)."""

import pytest

from app.chat import agent, agent_tools
from app.chat.agent import Outcome, Tier1Agent, decide
from app.chat.agent_card import parse_seed

SHIRT = parse_seed(
    1,
    "메종키츠네 폭스 티셔츠 (Maison Kitsune), 상태등급 A, 소재 Cotton 100%, "
    "실측치수는 총장 62cm, 어깨너비 47cm, 가슴단면 48cm입니다. 가격은 80000원입니다.",
)
JEANS = parse_seed(
    2,
    "리바이스 501 데님 팬츠 (Levi's), 상태등급 B, 소재 Cotton, "
    "실측치수는 총장 100cm, 허리단면 40cm입니다. 가격은 경매로 진행됩니다.",
)
BARE = parse_seed(3, "빈티지 스카프. 가격은 12000원입니다.")


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("총장 몇이에요", "등록된 실측치수는 총장 62cm입니다."),
        ("어깨 47 맞나요?", "등록된 실측치수는 어깨너비 47cm입니다."),
        ("총장이랑 가슴 단면 몇 cm 나오나요?", "등록된 실측치수는 총장 62cm, 가슴단면 48cm입니다."),
        ("실측 알려주세요", "등록된 실측치수는 총장 62cm, 어깨너비 47cm, 가슴단면 48cm입니다."),
        ("소재가 뭔가요?", "등록된 소재는 Cotton 100%입니다."),
        ("스판 섞였나요?", "등록된 소재는 Cotton 100%입니다."),  # 부정형에도 틀리지 않은 답
        ("상태 A급 맞죠?", "등록된 상태등급은 A입니다."),
        ("얼마예요", "등록된 가격은 80,000원입니다."),
    ],
)
def test_card_answers_state_the_registered_value(question, answer):
    found = decide(question, [SHIRT])
    assert found is not None and found.answer == answer
    assert found.doc_id == 1
    assert found.evidence == SHIRT.source
    assert not found.answer.startswith(("네", "아니"))  # 참·거짓을 판단하지 않는다


@pytest.mark.parametrize(
    "question",
    [
        "허벅지 몇이에요",  # 카드에 없는 부위
        "암홀 몇cm?",
        "총장이랑 허벅지 몇이에요",  # 하나라도 없으면 답하지 않는다
    ],
)
def test_measurement_part_not_on_card_abstains(question):
    assert decide(question, [SHIRT]) is None


def test_missing_value_abstains():
    assert decide("소재가 뭔가요?", [BARE]) is None
    assert decide("상태 등급 알려주세요", [BARE]) is None
    assert decide("총장 몇이에요", [BARE]) is None
    assert decide("얼마예요", [BARE]).answer == "등록된 가격은 12,000원입니다."


def test_composition_question_needs_a_ratio_on_the_card():
    # 등록 소재가 "Cotton"뿐이면 "면 100 맞죠?"에 그 값은 답이 아니다.
    assert decide("면 100프로 마자여?", [JEANS]) is None
    assert decide("소재가 뭔가요?", [JEANS]).answer == "등록된 소재는 Cotton입니다."


def test_auction_product_price():
    # 그냥 "얼마예요"는 현재 입찰가일 수 있다 — AI는 그 값을 모른다.
    assert decide("얼마예요", [JEANS]) is None
    assert decide("즉구가 얼마임?", [JEANS]).answer == agent_tools.AUCTION_NOTICE


def test_policy_answers_do_not_need_a_card():
    policy = agent_tools.load_policy()
    assert decide("환불 돼요?", []).answer == policy["refund"]
    assert decide("카드 결제 ㄱㄴ?", []).answer == policy["payment"]
    assert decide("환불 돼요?", []).doc_id is None


def test_policy_slot_without_a_sentence_abstains():
    assert decide("환불 돼요?", [], policy={"payment": "결제 안내"}) is None
    assert "shipping" not in agent_tools.load_policy()  # 확인되지 않은 정책은 문장이 없다
    assert "bid_method" not in agent_tools.load_policy()


def test_multiple_products():
    cards = [SHIRT, JEANS]
    assert decide("총장 몇이에요", cards) is None  # 어느 상품인지 모른다
    found = decide("리바이스 총장 몇이에요", cards)
    assert found.answer == "[리바이스 501 데님 팬츠 (Levi's)] 등록된 실측치수는 총장 100cm입니다."
    assert decide("환불 돼요?", cards) is not None  # 정책은 상품과 무관하다


def test_no_cards_abstains_for_card_slots():
    assert decide("총장 몇이에요", []) is None


def test_answer_keys_separate_products_slots_and_details():
    keys = {
        decide(q, [SHIRT]).key
        for q in ("총장 몇이에요", "어깨 몇 나와요?", "소재가 뭔가요?", "실측 알려주세요")
    }
    assert len(keys) == 4
    assert decide("총장 몇이에요", [SHIRT]).key == decide("총장 62 맞음?", [SHIRT]).key


# --- 상태가 있는 층: 재답변 대기, 분당 상한, 카드 캐시 -------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _agent(seeds, clock, **overrides) -> Tier1Agent:
    kwargs = {"cooldown_seconds": 300.0, "max_per_minute": 6, "clock": clock}
    kwargs.update(overrides)
    return Tier1Agent(lambda live_id: seeds, **kwargs)


def _ask(tier1: Tier1Agent, text: str, live_id: int = 12):
    return tier1.answer(live_id, text, tier1.classify(text))


def test_same_answer_is_suppressed_during_cooldown():
    clock = _Clock()
    tier1 = _agent([(1, SHIRT.source)], clock)

    outcome, found = _ask(tier1, "총장 몇이에요")
    assert outcome is Outcome.answered and found.answer.endswith("총장 62cm입니다.")
    assert _ask(tier1, "총장 62 맞음?") == (Outcome.suppressed, None)  # 같은 값
    assert _ask(tier1, "소재가 뭔가요?")[0] is Outcome.answered  # 다른 항목은 답한다
    assert _ask(tier1, "총장 몇이에요", live_id=13)[0] is Outcome.answered  # 다른 방송

    clock.now += 300.0
    assert _ask(tier1, "총장 몇이에요")[0] is Outcome.answered


def test_per_minute_cap_abstains():
    clock = _Clock()
    tier1 = _agent([(1, SHIRT.source)], clock, max_per_minute=2)

    assert _ask(tier1, "총장 몇이에요")[0] is Outcome.answered
    assert _ask(tier1, "소재가 뭔가요?")[0] is Outcome.answered
    assert _ask(tier1, "얼마예요") == (Outcome.abstained, None)  # 상한

    clock.now += 60.0
    assert _ask(tier1, "얼마예요")[0] is Outcome.answered


def test_cards_are_cached_until_invalidated():
    clock = _Clock()
    calls: list[int] = []
    seeds = [(1, SHIRT.source)]

    def load(live_id: int):
        calls.append(live_id)
        return list(seeds)

    tier1 = Tier1Agent(load, cooldown_seconds=0.0, max_per_minute=100, clock=clock)
    _ask(tier1, "총장 몇이에요")
    _ask(tier1, "소재가 뭔가요?")
    assert calls == [12]  # 두 번째는 캐시

    seeds.append((2, JEANS.source))
    tier1.invalidate_cards(12)  # seed가 들어오면 서비스가 부른다
    assert _ask(tier1, "총장 몇이에요") == (Outcome.abstained, None)  # 이제 상품이 둘이다
    assert calls == [12, 12]

    clock.now += 31.0
    _ask(tier1, "얼마예요")
    assert calls == [12, 12, 12]  # 캐시 유효 시간이 지나면 다시 읽는다


def test_policy_question_does_not_read_seeds():
    def load(live_id: int):
        raise AssertionError("정책 질문은 seed 문서를 읽지 않는다")

    tier1 = Tier1Agent(load, cooldown_seconds=300.0, max_per_minute=6)
    assert _ask(tier1, "결제 어떻게 해요?")[0] is Outcome.answered


def test_refund_question_reads_seeds_for_seller_conditions():
    # 환불은 상품 설명의 판매자 조건을 먼저 본다(설계 2.6). 문장 seed에는 설명이 없어 그대로 답한다.
    read = []
    tier1 = Tier1Agent(
        lambda live_id: read.append(live_id) or [], cooldown_seconds=300.0, max_per_minute=6
    )
    assert _ask(tier1, "환불 돼요?")[0] is Outcome.answered
    assert read == [12]


def test_non_card_documents_are_ignored():
    clock = _Clock()
    tier1 = _agent([(1, "형식이 다른 문장입니다."), (2, SHIRT.source)], clock)
    assert [card.doc_id for card in tier1.cards_for(12)] == [2]


def test_clear_live_resets_state():
    clock = _Clock()
    tier1 = _agent([(1, SHIRT.source)], clock)
    _ask(tier1, "총장 몇이에요")
    tier1.clear_live(12)
    assert _ask(tier1, "총장 몇이에요")[0] is Outcome.answered


def test_ticket_is_stable_per_live_and_key():
    assert agent.ticket_for(12, "1|material|") == agent.ticket_for(12, "1|material|")
    assert agent.ticket_for(12, "1|material|") != agent.ticket_for(13, "1|material|")
    assert agent.ticket_for(12, "1|material|").startswith("agent-")
