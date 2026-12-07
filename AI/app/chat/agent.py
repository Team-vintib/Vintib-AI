"""채팅 에이전트 1층 — 질문 1건에 구조화 정보원으로 바로 답한다(모델 없음).

흐름: 항목 규칙(`agent_slots`) → 상품 고르기(`agent_card`) → 도구(`agent_tools`) → 틀 문장.
**셋 다 될 때만** 답한다: 규칙이 항목 하나로 확정, 상품이 하나로 확정, 정보원에 값이 있음.
하나라도 안 되면 기권하고, 기권한 질문은 지금의 2층(묶음 2건 이상 → 워커)으로 간다.

정보원은 셋이다: 상품 카드(필드 seed 또는 문장 seed), 정책 문서, BE 현재 경매 조회. 경매 항목은 조회한
경매의 상품이 질문의 상품과 같을 때만 답한다. 정책 항목은 상품 설명에 판매자 조건이 있으면 답하지 않는다.

`decide()`는 상태가 없는 순수 함수다(평가 하네스가 그대로 쓴다). `Tier1Agent`는 그 위에 방송별
상태를 얹는다.

- 재답변 대기: 같은 방송·상품·항목·세부의 답은 일정 시간 안에 다시 내지 않는다.
- 분당 상한: 방송 하나에서 1층 답변이 채팅창을 덮지 않게 한다.
- 카드 캐시: seed 문서를 질문마다 DB에서 읽지 않는다. seed가 들어오거나 방송이 끝나면 비운다.
- 상품 전환 시각: 소개 중인 상품이 바뀐 직후 일정 시간은 상품이 여러 개인 방송에서 이름이 있는 질문에만
  답한다(설계 2.17). 넘긴 직후 앞 상품을 묻는 질문에 새 상품 값으로 답하는 것을 막는다.

상태는 프로세스 인메모리다. 게이트웨이가 여러 개면 맞지 않는다 — 답변 저장소·대기 티켓과 같은
한계다(S15P11A108-188).

설계: docs/plans/AI/CH042-chat-agent.md (1.1, 1.4, 2.3~2.6, 2.15)
"""

from __future__ import annotations

import hashlib
import time
from collections import deque
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from app.chat import agent_slots, agent_tools
from app.chat.agent_card import (
    ProductCard,
    card_from_fields,
    named_product,
    parse_seed,
    resolve_product,
)
from app.chat.agent_slots import SlotMatch
from app.chat.agent_tools import AuctionState

logger = logging.getLogger(__name__)

# seed 문서 읽기 함수. 문서마다 (문서 id, 본문) 또는 (문서 id, 본문, 필드). 필드가 있으면 필드로 카드를
# 만들고(필드 seed), 없으면 본문을 문장 seed로 읽는다.
SeedRow = tuple[int, str] | tuple[int, str, Mapping[str, Any] | None]
SeedLoader = Callable[[int], Sequence[SeedRow]]
# 방송의 진행 중·준비 중 경매. 없거나 조회에 실패하면 `None`.
AuctionLoader = Callable[[int], AuctionState | None]


@dataclass(frozen=True)
class Tier1Answer:
    slot: str
    answer: str
    evidence: str
    key: str  # 재답변 대기 키(상품·항목·세부). 방송 id는 들어 있지 않다
    doc_id: int | None = None
    source: str | None = None  # 문서가 아닌 정보원(`auction:<id>`)
    product_id: int | None = None  # 답에 쓴 상품(필드 seed 카드). 정책 답이나 문장 seed 카드면 None

    @property
    def source_id(self) -> str:
        if self.source is not None:
            return self.source
        return str(self.doc_id) if self.doc_id is not None else f"policy:{self.slot}"


class Outcome(str, Enum):
    answered = "ANSWERED"
    # 같은 답을 방금 냈다. 다시 내지 않고, 2층으로도 보내지 않는다(같은 답이 두 번 나간다).
    suppressed = "SUPPRESSED"
    abstained = "ABSTAINED"


def _with_title(answer: str, card: ProductCard, cards: Sequence[ProductCard]) -> str:
    # 상품이 여러 개인 방송에서는 어느 상품의 값인지 답에 밝힌다.
    return f"[{card.title}] {answer}" if len(cards) > 1 else answer


def _auction_matches(
    auction: AuctionState | None, card: ProductCard, cards: Sequence[ProductCard]
) -> bool:
    """조회한 경매가 이 상품의 경매인가. 문장 seed 카드(상품 id 없음)는 편성 상품이 1건일 때만 본다."""
    if auction is None:
        return False
    if card.product_id is None:
        return len(cards) == 1
    return card.product_id == auction.product_id


def decide(
    text: str,
    cards: Sequence[ProductCard],
    *,
    match: SlotMatch | None = None,
    policy: dict[str, str] | None = None,
    current_product_id: int | None = None,
    auction: AuctionState | None = None,
    require_name: bool = False,
    defect: bool = False,
) -> Tier1Answer | None:
    """질문 1건의 1층 답. 답할 수 없으면 `None`. 상태를 보지 않는다."""
    match = match if match is not None else agent_slots.classify(text, defect=defect)
    if match is None:
        return None
    card = resolve_product(text, cards, current_product_id, require_name=require_name)

    if match.slot in agent_slots.POLICY_SLOTS:
        found = agent_tools.policy_tool(match, policy)
        if found is None:
            return None
        # 상품이 가려지지 않으면 편성 상품 어느 하나에라도 판매자 조건이 있을 때 기권한다.
        targets = [card] if card is not None else cards
        if any(agent_tools.description_overrides(match.slot, c) for c in targets):
            return None
        return Tier1Answer(match.slot, found.answer, found.evidence, key=f"policy|{match.slot}")

    if card is None:
        return None

    if match.slot in agent_slots.AUCTION_SLOTS:
        if auction is None or not _auction_matches(auction, card, cards):
            return None
        found = agent_tools.auction_tool(match, auction)
        if found is None:
            return None
        return Tier1Answer(
            match.slot,
            _with_title(found.answer, card, cards),
            found.evidence,
            key=f"auction|{found.detail}|{match.slot}",
            source=f"auction:{auction.auction_id}",
            product_id=card.product_id,
        )

    found = agent_tools.card_tool(match, card)
    if found is None:
        return None
    answer, detail = found.answer, found.detail
    if (
        match.slot == agent_slots.SLOT_BUY_NOW_PRICE
        and answer == agent_tools.AUCTION_NOTICE
        and auction is not None
        and _auction_matches(auction, card, cards)
    ):
        notice = agent_tools.auction_start_notice(auction)
        if notice is not None:
            answer, detail = notice, f"{auction.auction_id}|{auction.status}"
    return Tier1Answer(
        match.slot,
        _with_title(answer, card, cards),
        found.evidence,
        key=f"{card.doc_id}|{match.slot}|{detail}",
        doc_id=found.doc_id,
        product_id=card.product_id,
    )


@dataclass(frozen=True)
class DecisionContext:
    product_count: int
    seconds_since_switch: float | None
    named_product_id: int | None
    products: dict[str, str]


def ticket_for(live_id: int, key: str) -> str:
    """방송·대기 키마다 고정된 답변 티켓. 같은 답을 다시 내면 같은 티켓을 덮어쓴다."""
    digest = hashlib.sha256(f"{live_id}|{key}".encode()).hexdigest()[:16]
    return f"agent-{digest}"


class Tier1Agent:
    """방송별 상태(재답변 대기, 분당 상한, 카드 캐시)를 가진 1층."""

    def __init__(
        self,
        load_seeds: SeedLoader,
        *,
        cooldown_seconds: float,
        max_per_minute: int,
        card_cache_seconds: float = 30.0,
        policy: dict[str, str] | None = None,
        load_auction: AuctionLoader | None = None,
        defect_enabled: bool = False,
        require_name: bool = False,
        switch_grace_seconds: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`require_name`: 상품이 여러 개인 방송에서 늘 이름이 있는 질문에만 답한다.
        `switch_grace_seconds`: `require_name`이 꺼져 있을 때, 소개 중인 상품이 바뀐 뒤 이 시간 동안만
        이름을 요구한다. 0이면 바로 소개 중인 상품으로 답한다.
        """
        self._load_seeds = load_seeds
        self._load_auction = load_auction
        self._defect_enabled = defect_enabled
        self._require_name = require_name
        self._switch_grace_seconds = switch_grace_seconds
        # 방송 → (마지막으로 본 소개 중 상품, 바뀐 시각, 바뀐 시각이 실제인가). 게이트웨이가 다시 뜬 뒤
        # 처음 보는 방송은 처음 본 시각을 바뀐 시각으로 쓰지만 실제 전환 시각은 아니다.
        self._current: dict[int, tuple[int | None, float, bool]] = {}
        self._cooldown_seconds = cooldown_seconds
        self._max_per_minute = max_per_minute
        self._card_cache_seconds = card_cache_seconds
        self._policy = policy
        self._clock = clock
        self._answered_at: dict[tuple[int, str], float] = {}
        self._recent: dict[int, deque[float]] = {}
        self._cards: dict[int, tuple[float, list[ProductCard]]] = {}

    def classify(self, text: str) -> SlotMatch | None:
        return agent_slots.classify(text, defect=self._defect_enabled)

    def cards_for(self, live_id: int) -> list[ProductCard]:
        """이 방송의 seed 문서 중 형식이 맞는 것만 카드로 돌려준다."""
        now = self._clock()
        cached = self._cards.get(live_id)
        if cached is not None and now - cached[0] < self._card_cache_seconds:
            return cached[1]
        cards = [card for row in self._load_seeds(live_id) if (card := _card(row)) is not None]
        self._cards[live_id] = (now, cards)
        return cards

    def cards_by_product(self, live_id: int) -> dict[int, ProductCard]:
        """상품 id가 있는 카드(필드 seed)만 상품 id로."""
        return {c.product_id: c for c in self.cards_for(live_id) if c.product_id is not None}

    def _auction(self, live_id: int, match: SlotMatch) -> AuctionState | None:
        wanted = match.slot in agent_slots.AUCTION_SLOTS or (
            match.slot == agent_slots.SLOT_BUY_NOW_PRICE and match.explicit_buy_now
        )
        if not wanted or self._load_auction is None:
            return None
        try:
            return self._load_auction(live_id)
        except Exception:  # noqa: BLE001 — 조회 실패는 경매 정보 없음과 같다
            logger.exception("경매 조회 실패(live_id=%s)", live_id)
            return None

    def answer(
        self,
        live_id: int,
        text: str,
        match: SlotMatch,
        *,
        current_product_id: int | None = None,
    ) -> tuple[Outcome, Tier1Answer | None]:
        needs_cards = (
            match.slot in agent_slots.CARD_SLOTS
            or match.slot in agent_slots.AUCTION_SLOTS
            or match.slot in agent_tools.DESCRIPTION_OVERRIDE_SLOTS
        )
        cards: Sequence[ProductCard] = self.cards_for(live_id) if needs_cards else ()
        found = decide(
            text,
            cards,
            match=match,
            policy=self._policy,
            current_product_id=current_product_id,
            auction=self._auction(live_id, match),
            require_name=self.requires_name(live_id),
        )
        if found is None:
            return Outcome.abstained, None

        now = self._clock()
        last = self._answered_at.get((live_id, found.key))
        if last is not None and now - last < self._cooldown_seconds:
            return Outcome.suppressed, None

        recent = self._recent.setdefault(live_id, deque())
        while recent and now - recent[0] >= 60.0:
            recent.popleft()
        if len(recent) >= self._max_per_minute:
            return Outcome.abstained, None

        recent.append(now)
        self._answered_at[(live_id, found.key)] = now
        return Outcome.answered, found

    def note_current_product(self, live_id: int, product_id: int | None) -> None:
        """판정 요청마다 BE가 알려 준 소개 중 상품을 기록한다. 바뀌었으면 바뀐 시각을 남긴다.

        게이트웨이가 다시 뜬 뒤 처음 보는 방송은 방금 바뀐 것으로 본다(전환 시각을 모르므로 안전한 쪽).
        """
        seen = self._current.get(live_id)
        if seen is None:
            self._current[live_id] = (product_id, self._clock(), False)
        elif seen[0] != product_id:
            self._current[live_id] = (product_id, self._clock(), True)

    def requires_name(self, live_id: int) -> bool:
        """지금 이 방송에서 상품이 여러 개면 이름이 있는 질문에만 답해야 하는가."""
        if self._require_name:
            return True
        if self._switch_grace_seconds <= 0:
            return False
        seen = self._current.get(live_id)
        return seen is None or self._clock() - seen[1] < self._switch_grace_seconds

    def seconds_since_switch(self, live_id: int) -> float | None:
        """소개 중 상품이 바뀐 뒤 지난 초. 실제 전환을 보지 못했으면(게이트웨이가 다시 뜬 뒤 처음) `None`."""
        seen = self._current.get(live_id)
        if seen is None or not seen[2]:
            return None
        return self._clock() - seen[1]

    def decision_context(self, live_id: int, text: str) -> DecisionContext:
        """판정 기록(CH042 2.18.1)에 남길 방송 상태. 카드는 캐시에서 읽는다."""
        cards = self.cards_for(live_id)
        named = named_product(text, cards)
        return DecisionContext(
            product_count=len(cards),
            seconds_since_switch=self.seconds_since_switch(live_id),
            named_product_id=named.product_id if named is not None else None,
            products={str(c.product_id): c.title for c in cards if c.product_id is not None},
        )

    def invalidate_cards(self, live_id: int) -> None:
        self._cards.pop(live_id, None)

    def clear_live(self, live_id: int) -> None:
        self._cards.pop(live_id, None)
        self._current.pop(live_id, None)
        self._recent.pop(live_id, None)
        for key in [k for k in self._answered_at if k[0] == live_id]:
            del self._answered_at[key]


def _card(row: SeedRow) -> ProductCard | None:
    doc_id, content = row[0], row[1]
    fields = row[2] if len(row) > 2 else None
    if fields:
        return card_from_fields(doc_id, fields)
    return parse_seed(doc_id, content)
