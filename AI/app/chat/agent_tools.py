"""채팅 에이전트 1층 — 항목별 정보원(도구)과 틀 문장.

도구는 모두 같은 꼴이다: (항목 일치 결과, 상품 카드) → 찾은 값과 답변 문장, 못 찾으면 `None`.
모델을 쓰지 않는다. 값은 정보원에서 읽은 그대로 문장에 끼워 넣는다.

답변은 **등록된 값을 말하는 서술형**이다("등록된 소재는 Cotton 100%입니다"). "네/아니요"를 붙이지
않는다 — 1층은 값을 조회할 뿐 질문의 참·거짓을 판단하지 않는다. 그래서 "면 100 맞죠?"와 "스판
섞였나요?"에 같은 문장이 틀리지 않은 답이 된다.

세부 일치: 실측치수는 질문의 부위가 카드에 있을 때만 그 부위 값을 답한다. 질문에 카드에 없는
부위가 하나라도 있으면 답하지 않는다(있는 부위만 답하면 묻지 않은 값을 답한 것이 된다).

설계: docs/plans/AI/CH042-chat-agent.md (1.2, 1.10 "세부 일치")
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.chat.agent_card import ProductCard
from app.chat.agent_slots import (
    SLOT_BUY_NOW_PRICE,
    SLOT_CONDITION,
    SLOT_MATERIAL,
    SLOT_MEASUREMENT,
    SlotMatch,
)

_POLICY_FILE = Path(__file__).resolve().parent / "data" / "agent_policy.json"

AUCTION_NOTICE = "이 상품은 경매로 진행됩니다."


@dataclass(frozen=True)
class ToolResult:
    """도구가 찾은 답.

    `detail`: 같은 항목 안에서 답을 구분하는 값(실측 부위 등). 재답변 대기 키에 쓴다.
    `doc_id`: 근거 문서 id(상품 카드면 seed 문서, 정책이면 `None`).
    """

    answer: str
    evidence: str
    detail: str = ""
    doc_id: int | None = None


def _match_part(part: str, card: ProductCard) -> str | None:
    """부위 대표 이름에 해당하는 카드 실측 키. 없거나 둘 이상이면 `None`."""
    if part in card.measurements:
        return part
    keys = [key for key in card.measurements if part in key]
    return keys[0] if len(keys) == 1 else None


def _measurement(match: SlotMatch, card: ProductCard) -> ToolResult | None:
    if not card.measurements:
        return None
    if match.parts:
        keys = []
        for part in match.parts:
            key = _match_part(part, card)
            if key is None:
                return None
            if key not in keys:
                keys.append(key)
    else:
        keys = list(card.measurements)
    values = ", ".join(f"{key} {card.measurements[key]}cm" for key in keys)
    return ToolResult(
        answer=f"등록된 실측치수는 {values}입니다.",
        evidence=card.source,
        detail="+".join(keys) if match.parts else "all",
        doc_id=card.doc_id,
    )


def _material(match: SlotMatch, card: ProductCard) -> ToolResult | None:
    if not card.material:
        return None
    # 비율을 묻는데 등록된 소재에 비율이 없으면("Cotton") 그 값은 답이 아니다.
    if match.asks_composition and not any(ch.isdigit() for ch in card.material):
        return None
    return ToolResult(
        answer=f"등록된 소재는 {card.material}입니다.",
        evidence=card.source,
        doc_id=card.doc_id,
    )


def _condition(match: SlotMatch, card: ProductCard) -> ToolResult | None:
    if not card.condition_grade:
        return None
    return ToolResult(
        answer=f"등록된 상태등급은 {card.condition_grade}입니다.",
        evidence=card.source,
        doc_id=card.doc_id,
    )


def _buy_now_price(match: SlotMatch, card: ProductCard) -> ToolResult | None:
    if card.price is not None:
        return ToolResult(
            answer=f"등록된 가격은 {card.price:,}원입니다.",
            evidence=card.source,
            doc_id=card.doc_id,
        )
    # 경매 상품에서 그냥 "얼마예요"는 현재 입찰가를 묻는 말일 수 있다(AI는 그 값을 모른다).
    # 즉시구매를 분명히 가리킬 때만 경매로 진행된다고 안내한다.
    if card.is_auction and match.explicit_buy_now:
        return ToolResult(answer=AUCTION_NOTICE, evidence=card.source, doc_id=card.doc_id)
    return None


_CARD_TOOLS = {
    SLOT_MEASUREMENT: _measurement,
    SLOT_MATERIAL: _material,
    SLOT_CONDITION: _condition,
    SLOT_BUY_NOW_PRICE: _buy_now_price,
}


def card_tool(match: SlotMatch, card: ProductCard) -> ToolResult | None:
    """상품 카드에서 항목 값을 찾는다. 카드 항목이 아니거나 값이 없으면 `None`."""
    tool = _CARD_TOOLS.get(match.slot)
    return tool(match, card) if tool is not None else None


@lru_cache
def load_policy(path: Path = _POLICY_FILE) -> dict[str, str]:
    """정책 문서 → `{항목: 답변 문장}`. 문장이 없는 항목은 빠진다."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {
        slot: entry["answer"]
        for slot, entry in raw.items()
        if isinstance(entry, dict) and entry.get("answer")
    }


def policy_tool(match: SlotMatch, policy: dict[str, str] | None = None) -> ToolResult | None:
    """정책 문서에서 항목 문장을 찾는다. 항목이 없으면 `None`."""
    answer = (policy if policy is not None else load_policy()).get(match.slot)
    if not answer:
        return None
    return ToolResult(answer=answer, evidence=answer)
