"""질문이 어느 상품을 가리키는지 고르는 규칙(`agent_card.resolve_product`, CH042 2.3)."""

from app.chat import agent
from app.chat.agent_card import card_from_fields, resolve_product


def _card(doc_id: int, product_id: int | None, title: str, **fields):
    return card_from_fields(doc_id, {"product_id": product_id, "title": title, **fields})


LEVIS = _card(1, 101, "리바이스 501 청바지", size_label="32", color="BLUE", price=78000)
KITSUNE = _card(2, 102, "메종키츠네 폭스 티셔츠", size_label="M", color="black", price=85000)
STUSSY = _card(3, 103, "스투시 로고 후드", size_label="L", price=99000)
CARDS = [LEVIS, KITSUNE, STUSSY]


def test_named_product_wins_over_the_current_product():
    assert resolve_product("메종키츠네 사이즈 뭐예요?", CARDS, current_product_id=101) is KITSUNE


def test_current_product_is_used_when_no_name_is_given():
    assert resolve_product("사이즈 뭐예요?", CARDS, current_product_id=103) is STUSSY


def test_a_word_shared_by_two_products_does_not_name_one():
    a = _card(1, 1, "나이키 후드 블랙")
    b = _card(2, 2, "나이키 후드 그레이")
    assert resolve_product("나이키 후드 사이즈?", [a, b], current_product_id=2) is b  # 2번 규칙으로


def test_abstains_without_current_product_in_a_multi_product_live():
    assert resolve_product("사이즈 뭐예요?", CARDS) is None


def test_single_product_live():
    assert resolve_product("사이즈 뭐예요?", [LEVIS]) is LEVIS
    assert resolve_product("사이즈 뭐예요?", [LEVIS], current_product_id=101) is LEVIS
    # 소개 중인 상품의 카드가 없는데 하나 남은 카드가 다른 상품이면 그 값으로 답하지 않는다.
    assert resolve_product("사이즈 뭐예요?", [LEVIS], current_product_id=999) is None


def test_sentence_seed_card_without_product_id_in_a_single_product_live():
    legacy = card_from_fields(1, {"title": "리바이스 501"})
    assert resolve_product("사이즈?", [legacy], current_product_id=101) is legacy


def test_require_name_in_a_multi_product_live():
    assert resolve_product("사이즈?", CARDS, current_product_id=101, require_name=True) is None
    assert resolve_product("스투시 사이즈?", CARDS, 101, require_name=True) is STUSSY
    assert resolve_product("사이즈?", [LEVIS], 101, require_name=True) is LEVIS  # 1건이면 상관없다


def test_answer_names_the_product_in_a_multi_product_live():
    found = agent.decide("사이즈 뭐예요?", CARDS, current_product_id=102)
    assert found is not None
    assert found.answer == "[메종키츠네 폭스 티셔츠] 등록된 사이즈 표기는 M입니다."
    single = agent.decide("사이즈 뭐예요?", [KITSUNE])
    assert single is not None and single.answer == "등록된 사이즈 표기는 M입니다."
