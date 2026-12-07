"""채팅 에이전트 1층 — 질문 1건에 구조화 정보원으로 바로 답한다(모델 없음).

흐름: 항목 규칙(`agent_slots`) → 상품 고르기(`agent_card`) → 도구(`agent_tools`) → 틀 문장.
**셋 다 될 때만** 답한다: 규칙이 항목 하나로 확정, 상품이 하나로 확정, 정보원에 값이 있음.
하나라도 안 되면 기권하고, 기권한 질문은 지금의 2층(묶음 2건 이상 → 워커)으로 간다.

`decide()`는 상태가 없는 순수 함수다(평가 하네스가 그대로 쓴다). `Tier1Agent`는 그 위에 방송별
상태를 얹는다.

- 재답변 대기: 같은 방송·상품·항목·세부의 답은 일정 시간 안에 다시 내지 않는다.
- 분당 상한: 방송 하나에서 1층 답변이 채팅창을 덮지 않게 한다.
- 카드 캐시: seed 문서를 질문마다 DB에서 읽지 않는다. seed가 들어오거나 방송이 끝나면 비운다.

상태는 프로세스 인메모리다. 게이트웨이가 여러 개면 맞지 않는다 — 답변 저장소·대기 티켓과 같은
한계다(S15P11A108-188).

설계: docs/plans/AI/CH042-chat-agent.md (1.1, 1.4)
"""

from __future__ import annotations

import hashlib
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum

from app.chat import agent_slots, agent_tools
from app.chat.agent_card import ProductCard, parse_seed, resolve_product
from app.chat.agent_slots import SlotMatch

# (문서 id, 문서 본문) 목록을 돌려주는 seed 문서 읽기 함수.
SeedLoader = Callable[[int], Sequence[tuple[int, str]]]


@dataclass(frozen=True)
class Tier1Answer:
    slot: str
    answer: str
    evidence: str
    key: str  # 재답변 대기 키(상품·항목·세부). 방송 id는 들어 있지 않다
    doc_id: int | None = None


class Outcome(str, Enum):
    answered = "ANSWERED"
    # 같은 답을 방금 냈다. 다시 내지 않고, 2층으로도 보내지 않는다(같은 답이 두 번 나간다).
    suppressed = "SUPPRESSED"
    abstained = "ABSTAINED"


def decide(
    text: str,
    cards: Sequence[ProductCard],
    *,
    match: SlotMatch | None = None,
    policy: dict[str, str] | None = None,
) -> Tier1Answer | None:
    """질문 1건의 1층 답. 답할 수 없으면 `None`. 상태를 보지 않는다."""
    match = match if match is not None else agent_slots.classify(text)
    if match is None:
        return None

    if match.slot not in agent_slots.CARD_SLOTS:
        found = agent_tools.policy_tool(match, policy)
        if found is None:
            return None
        return Tier1Answer(match.slot, found.answer, found.evidence, key=f"policy|{match.slot}")

    card = resolve_product(text, cards)
    if card is None:
        return None
    found = agent_tools.card_tool(match, card)
    if found is None:
        return None
    # 상품이 여러 개인 방송에서는 어느 상품의 값인지 답에 밝힌다.
    answer = f"[{card.title}] {found.answer}" if len(cards) > 1 else found.answer
    return Tier1Answer(
        match.slot,
        answer,
        found.evidence,
        key=f"{card.doc_id}|{match.slot}|{found.detail}",
        doc_id=found.doc_id,
    )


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
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._load_seeds = load_seeds
        self._cooldown_seconds = cooldown_seconds
        self._max_per_minute = max_per_minute
        self._card_cache_seconds = card_cache_seconds
        self._policy = policy
        self._clock = clock
        self._answered_at: dict[tuple[int, str], float] = {}
        self._recent: dict[int, deque[float]] = {}
        self._cards: dict[int, tuple[float, list[ProductCard]]] = {}

    def classify(self, text: str) -> SlotMatch | None:
        return agent_slots.classify(text)

    def cards_for(self, live_id: int) -> list[ProductCard]:
        """이 방송의 seed 문서 중 형식이 맞는 것만 카드로 돌려준다."""
        now = self._clock()
        cached = self._cards.get(live_id)
        if cached is not None and now - cached[0] < self._card_cache_seconds:
            return cached[1]
        cards = [
            card
            for doc_id, content in self._load_seeds(live_id)
            if (card := parse_seed(doc_id, content)) is not None
        ]
        self._cards[live_id] = (now, cards)
        return cards

    def answer(
        self, live_id: int, text: str, match: SlotMatch
    ) -> tuple[Outcome, Tier1Answer | None]:
        cards: Sequence[ProductCard] = ()
        if match.slot in agent_slots.CARD_SLOTS:
            cards = self.cards_for(live_id)
        found = decide(text, cards, match=match, policy=self._policy)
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

    def invalidate_cards(self, live_id: int) -> None:
        self._cards.pop(live_id, None)

    def clear_live(self, live_id: int) -> None:
        self._cards.pop(live_id, None)
        self._recent.pop(live_id, None)
        for key in [k for k in self._answered_at if k[0] == live_id]:
            del self._answered_at[key]
