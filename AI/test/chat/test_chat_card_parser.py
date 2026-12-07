"""BE seed 문장 → 상품 카드(`app/chat/agent_card.py`).

문장 형식은 BE `LiveProductService.buildSeedContent`가 만든다. 아래 문장은 그 형식을 손으로 조합한 것이다.
"""

import pytest

from app.chat.agent_card import parse_seed, resolve_product

FULL = (
    "Brunello Cucinelli BC 로고 반팔 티셔츠 (Brunello Cucinelli), 상태등급 S, 소재 Cotton 100%, "
    "실측치수는 총장 62cm, 어깨너비 47cm, 가슴단면 48cm입니다. 가격은 330000원입니다."
)


def test_direct_sale_with_all_fields():
    card = parse_seed(7, FULL)
    assert card.doc_id == 7
    assert card.title == "Brunello Cucinelli BC 로고 반팔 티셔츠 (Brunello Cucinelli)"
    assert card.condition_grade == "S"
    assert card.material == "Cotton 100%"
    assert card.measurements == {"총장": "62", "어깨너비": "47", "가슴단면": "48"}
    assert card.price == 330000
    assert card.is_auction is False
    assert card.source == FULL


def test_auction_has_no_price():
    card = parse_seed(1, "리바이스 501 (Levi's), 상태등급 A. 가격은 경매로 진행됩니다.")
    assert card.price is None
    assert card.is_auction is True
    assert card.condition_grade == "A"
    assert card.material is None
    assert card.measurements == {}


def test_title_only():
    card = parse_seed(1, "빈티지 스카프. 가격은 12000원입니다.")
    assert card.title == "빈티지 스카프"
    assert card.condition_grade is None and card.material is None
    assert card.price == 12000


@pytest.mark.parametrize(
    ("material", "expected"),
    [
        ("면 98%, 스판덱스 2%", "면 98%, 스판덱스 2%"),  # 소재 안의 쉼표
        ("나일론, 폴리에스터", "나일론, 폴리에스터"),
        ("45% Nylon 45% Polyester 10% Polyurethane", "45% Nylon 45% Polyester 10% Polyurethane"),
    ],
)
def test_material_with_commas(material, expected):
    card = parse_seed(
        1,
        f"데님 팬츠, 상태등급 B, 소재 {material}, 실측치수는 총장 100cm입니다. 가격은 5000원입니다.",
    )
    assert card.material == expected
    assert card.measurements == {"총장": "100"}


def test_material_without_measurements_and_decimal_measurement():
    card = parse_seed(1, "가죽 벨트, 소재 소가죽, 합성피혁. 가격은 경매로 진행됩니다.")
    assert card.material == "소가죽, 합성피혁"
    card = parse_seed(2, "바지, 실측치수는 허벅지단면 31.5cm입니다. 가격은 1000원입니다.")
    assert card.measurements == {"허벅지단면": "31.5"}


@pytest.mark.parametrize(
    "content",
    [
        "이 니트는 M 사이즈로도 나왔습니다.",  # 판매자 발언 등 다른 글
        "티셔츠, 상태등급 A. 가격은 삼만원입니다.",  # 가격 꼴이 다르다
        "티셔츠, 상태등급 A, 실측치수는 총장 길다입니다. 가격은 1000원입니다.",  # 실측 구역이 깨짐
        "티셔츠, 상태등급 A",  # 가격 문장이 없다
        "",
    ],
)
def test_other_formats_are_not_cards(content):
    assert parse_seed(1, content) is None


def test_single_card_is_always_the_product():
    card = parse_seed(1, FULL)
    assert resolve_product("총장 몇이에요", [card]) is card
    assert resolve_product("총장 몇이에요", []) is None


def test_multiple_cards_need_a_title_word():
    shirt = parse_seed(
        1, "메종키츠네 폭스 티셔츠 (Maison Kitsune), 상태등급 A. 가격은 80000원입니다."
    )
    jeans = parse_seed(2, "리바이스 501 데님 팬츠 (Levi's), 상태등급 B. 가격은 경매로 진행됩니다.")
    cards = [shirt, jeans]

    assert resolve_product("총장 몇이에요", cards) is None  # 어느 상품인지 모른다
    assert resolve_product("리바이스 총장 몇이에요", cards) is jeans
    assert resolve_product("폭스티셔츠 소재 뭐예요", cards) is shirt
    assert resolve_product("리바이스랑 메종키츠네 얼마예요", cards) is None  # 둘 다 가리킨다


def test_shared_title_words_do_not_pick_a_product():
    a = parse_seed(1, "리바이스 501 블랙. 가격은 1000원입니다.")
    b = parse_seed(2, "리바이스 505 블루. 가격은 2000원입니다.")
    assert resolve_product("리바이스 얼마예요", [a, b]) is None  # 두 상품 제목에 다 있는 낱말
    assert resolve_product("505 얼마예요", [a, b]) is b
