"""채팅 에이전트 1층 — BE seed 문장을 상품 카드로 읽고, 질문이 가리키는 상품을 고른다.

BE는 상품을 방송에 편성할 때 상품 정보를 한 문장으로 이어 붙여 보낸다
(`BE/.../LiveProductService.buildSeedContent`). 형식은 다음과 같다.

    제목[ (브랜드)][, 상태등급 X][, 소재 …][, 실측치수는 부위 값cm, …입니다]. 가격은 N원입니다.
    제목[ (브랜드)][, 상태등급 X][, 소재 …][, 실측치수는 부위 값cm, …입니다]. 가격은 경매로 진행됩니다.

이 파서는 그 형식에 묶인 **임시 방식**이다. 형식이 맞지 않는 문장은 카드로 쓰지 않는다(`None`) —
그러면 1층은 기권하고 질문은 지금의 2층으로 간다. BE가 필드로 나눠 보내게 되면(2단계) 이 파서는
옛 형식 폴백으로만 남는다.

제목과 브랜드는 나누지 않는다. 브랜드가 없는 상품의 제목이 괄호로 끝나면 둘을 구분할 수 없고,
1층은 브랜드를 답하지 않으므로(정품 여부의 근거가 아니다) 나눌 필요도 없다. 앞부분 전체를
`title`로 두고 상품을 고를 때 낱말로만 쓴다.

설계: docs/plans/AI/CH042-chat-agent.md (1.2, 1.10 "BE 코드에서 확인한 것")
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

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


@dataclass(frozen=True)
class ProductCard:
    """seed 문장 한 건에서 읽은 상품 정보. 없는 값은 `None`/빈 dict다."""

    doc_id: int
    title: str
    condition_grade: str | None = None
    material: str | None = None
    measurements: dict[str, str] = field(default_factory=dict)
    price: int | None = None
    is_auction: bool = False
    source: str = ""  # seed 문장 원문(답변의 근거 표시용)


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
    return {w.lower() for w in _WORD_SPLIT.split(card.title) if len(w) >= _MIN_WORD}


def resolve_product(question: str, cards: Sequence[ProductCard]) -> ProductCard | None:
    """질문이 어느 상품을 가리키는지 고른다. 하나로 좁혀지지 않으면 `None`(기권).

    - 카드가 1건이면 그 상품.
    - 여러 건이면, 한 상품의 제목에만 나오는 낱말이 질문에 있고 그런 상품이 하나뿐일 때 그 상품.

    AI는 지금 소개 중인 상품을 모른다(2단계 BE 요청 대상). 그래서 상품이 여러 개인 방송에서는
    질문에 상품 이름이 들어 있을 때만 답한다.
    """
    if not cards:
        return None
    if len(cards) == 1:
        return cards[0]

    words_by_card = [_title_words(card) for card in cards]
    counts = Counter(word for words in words_by_card for word in words)
    squashed = re.sub(r"\s+", "", normalize_text(question))
    hits = [
        card
        for card, words in zip(cards, words_by_card, strict=True)
        if any(counts[word] == 1 and word in squashed for word in words)
    ]
    return hits[0] if len(hits) == 1 else None
