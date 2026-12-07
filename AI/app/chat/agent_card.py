"""채팅 에이전트 1층 — 상품 카드를 만들고, 질문이 가리키는 상품을 고른다.

카드는 두 곳에서 온다(CH042 2.2, 2.15).

- **필드 seed**(2단계): BE가 상품 필드를 나눠 보낸다. `card_from_fields()`가 그대로 카드로 만들고,
  `build_seed_sentence()`가 BE 한 줄 문장과 같은 형식의 문장을 만들어 2층 근거 문서로 쓴다.
- **문장 seed**(1단계, BE 전환 전): BE가 상품 정보를 한 문장으로 이어 붙여 보낸다
  (`BE/.../LiveProductService.buildSeedContent`). `parse_seed()`가 다시 쪼갠다. 형식은 다음과 같다.

    제목[ (브랜드)][, 상태등급 X][, 소재 …][, 실측치수는 부위 값cm, …입니다]. 가격은 N원입니다.
    제목[ (브랜드)][, 상태등급 X][, 소재 …][, 실측치수는 부위 값cm, …입니다]. 가격은 경매로 진행됩니다.

이 파서는 그 형식에 묶인 **임시 방식**이다. 형식이 맞지 않는 문장은 카드로 쓰지 않는다(`None`) —
그러면 1층은 기권하고 질문은 지금의 2층으로 간다. BE가 필드 seed로 바꾼 것을 확인하면 지운다.

제목과 브랜드는 나누지 않는다. 브랜드가 없는 상품의 제목이 괄호로 끝나면 둘을 구분할 수 없고,
1층은 브랜드를 답하지 않으므로(정품 여부의 근거가 아니다) 나눌 필요도 없다. 앞부분 전체를
`title`로 두고 상품을 고를 때 낱말로만 쓴다. 필드 seed는 브랜드가 따로 오므로 낱말에 더한다.

설계: docs/plans/AI/CH042-chat-agent.md (1.2, 1.10 "BE 코드에서 확인한 것", 2.2, 2.3, 2.15)
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.chat.agent_slots import normalize_text

_SEED = re.compile(
    r"^(?P<title>.+?)"
    r"(?:, 상태등급 (?P<grade>[^\s,]+))?"
    r"(?:, 소재 (?P<material>.+?))?"
    r"(?:, 실측치수는 (?P<measurements>.+?)입니다)?"
    r"\. 가격은 (?:(?P<price>\d+)원입니다|(?P<auction>경매로 진행됩니다))\.$",
    re.DOTALL,
)
_MEASUREMENT = re.compile(r"^(?P<name>.+?) (?P<value>\d+(?:\.\d+)?)cm$")
_WORD_SPLIT = re.compile(r"[\s()\[\],/·\-]+")
_MIN_WORD = 2


SALE_TYPE_AUCTION = "AUCTION"


@dataclass(frozen=True)
class ProductCard:
    """상품 한 건의 정보. 없는 값은 `None`/빈 dict다.

    `product_id`는 필드 seed에만 있다(문장 seed에는 상품 id가 없다).
    """

    doc_id: int
    title: str
    condition_grade: str | None = None
    material: str | None = None
    measurements: dict[str, str] = field(default_factory=dict)
    price: int | None = None
    is_auction: bool = False
    source: str = ""  # seed 문장(답변의 근거 표시용)
    product_id: int | None = None
    brand: str | None = None
    size_label: str | None = None
    color: str | None = None
    defect_summary: str | None = None
    description: str | None = None


def _text(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _cm(value: Any) -> str:
    """실측 값 문자열. 정수로 떨어지면 소수점을 붙이지 않는다(BE는 정수를 보낸다)."""
    number = float(value)
    return str(int(number)) if number.is_integer() else str(number)


def build_seed_sentence(fields: Mapping[str, Any]) -> str:
    """필드 seed → BE `buildSeedContent`와 같은 형식의 한 줄 문장(2층 근거 문서, 0단계 교사 입력).

    BE 코드를 그대로 옮겼다. 2층 워커와 0단계 수치가 이 형식을 전제한다.
    """
    content = _text(fields.get("title")) or ""
    if _text(fields.get("brand")):
        content += f" ({_text(fields.get('brand'))})"
    if _text(fields.get("condition_grade")):
        content += f", 상태등급 {_text(fields.get('condition_grade'))}"
    if _text(fields.get("material")):
        content += f", 소재 {_text(fields.get('material'))}"
    measurements = fields.get("measurements") or {}
    if measurements:
        joined = ", ".join(f"{name} {_cm(value)}cm" for name, value in measurements.items())
        content += f", 실측치수는 {joined}입니다"
    if fields.get("price") is not None:
        content += f". 가격은 {int(fields['price'])}원입니다."
    else:
        content += ". 가격은 경매로 진행됩니다."
    return content


def card_from_fields(doc_id: int, fields: Mapping[str, Any]) -> ProductCard | None:
    """필드 seed → 카드. 제목이 없으면 `None`(상품을 가릴 수도, 답에 밝힐 수도 없다)."""
    title = _text(fields.get("title"))
    if title is None:
        return None
    price = fields.get("price")
    return ProductCard(
        doc_id=doc_id,
        title=title,
        condition_grade=_text(fields.get("condition_grade")),
        material=_text(fields.get("material")),
        measurements={
            str(name).strip(): _cm(value)
            for name, value in (fields.get("measurements") or {}).items()
            if value is not None
        },
        price=int(price) if price is not None else None,
        is_auction=(_text(fields.get("sale_type")) or "").upper() == SALE_TYPE_AUCTION,
        source=build_seed_sentence(fields),
        product_id=int(fields["product_id"]) if fields.get("product_id") is not None else None,
        brand=_text(fields.get("brand")),
        size_label=_text(fields.get("size_label")),
        color=_text(fields.get("color")),
        defect_summary=_text(fields.get("defect_summary")),
        description=_text(fields.get("description")),
    )


def parse_seed(doc_id: int, content: str) -> ProductCard | None:
    """seed 문장을 카드로 읽는다. 형식이 다르면 `None`."""
    text = content.strip()
    match = _SEED.match(text)
    if match is None:
        return None

    measurements: dict[str, str] = {}
    raw_measurements = match.group("measurements")
    if raw_measurements is not None:
        for entry in raw_measurements.split(", "):
            parsed = _MEASUREMENT.match(entry.strip())
            if parsed is None:
                return None  # 실측치수 구역이 깨졌으면 문장 전체를 믿지 않는다
            measurements[parsed.group("name").strip()] = parsed.group("value")

    price = match.group("price")
    return ProductCard(
        doc_id=doc_id,
        title=match.group("title").strip(),
        condition_grade=match.group("grade"),
        material=(match.group("material") or "").strip() or None,
        measurements=measurements,
        price=int(price) if price is not None else None,
        is_auction=match.group("auction") is not None,
        source=text,
    )


def _title_words(card: ProductCard) -> set[str]:
    names = f"{card.title} {card.brand or ''}"
    return {normalize_text(w) for w in _WORD_SPLIT.split(names) if len(w) >= _MIN_WORD}


def named_product(question: str, cards: Sequence[ProductCard]) -> ProductCard | None:
    """질문에 한 상품의 제목·브랜드에만 나오는 낱말이 있고, 그런 상품이 하나뿐이면 그 상품."""
    if len(cards) < 2:
        return None
    words_by_card = [_title_words(card) for card in cards]
    counts = Counter(word for words in words_by_card for word in words)
    squashed = re.sub(r"\s+", "", normalize_text(question))
    hits = [
        card
        for card, words in zip(cards, words_by_card, strict=True)
        if any(counts[word] == 1 and word in squashed for word in words)
    ]
    return hits[0] if len(hits) == 1 else None


def resolve_product(
    question: str,
    cards: Sequence[ProductCard],
    current_product_id: int | None = None,
    *,
    require_name: bool = False,
) -> ProductCard | None:
    """질문이 어느 상품을 가리키는지 고른다(설계 2.3). 하나로 좁혀지지 않으면 `None`(기권).

    위에서부터 처음 맞는 것:

    1. 질문에 한 상품의 제목·브랜드 낱말이 있으면 그 상품(소개 중이 아닌 상품을 이름으로 묻는 경우).
    2. BE가 알려 준 지금 소개 중인 상품(`current_product_id`)이 카드에 있으면 그 상품.
    3. 카드가 1건이면 그 상품. 단, 소개 중인 상품이 따로 있는데 그 카드가 다른 상품이면 기권한다.
    4. 그 밖은 기권.

    `require_name`이면 상품이 여러 건인 방송에서 1번만 쓴다(2.10의 상품 가리기 기준을 넘을 때 좁히는 방식).
    """
    if not cards:
        return None
    named = named_product(question, cards)
    if named is not None:
        return named
    if len(cards) > 1 and require_name:
        return None
    if current_product_id is not None:
        for card in cards:
            if card.product_id == current_product_id:
                return card
    if len(cards) == 1:
        only = cards[0]
        if current_product_id is None or only.product_id is None:
            return only
    return None
