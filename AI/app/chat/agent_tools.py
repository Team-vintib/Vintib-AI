"""채팅 에이전트 1층 — 항목별 정보원(도구)과 틀 문장.

도구는 모두 같은 꼴이다: (항목 일치 결과, 상품 카드) → 찾은 값과 답변 문장, 못 찾으면 `None`.
모델을 쓰지 않는다. 값은 정보원에서 읽은 그대로 문장에 끼워 넣는다.

답변은 **등록된 값을 말하는 서술형**이다("등록된 소재는 Cotton 100%입니다"). "네/아니요"를 붙이지
않는다 — 1층은 값을 조회할 뿐 질문의 참·거짓을 판단하지 않는다. 그래서 "면 100 맞죠?"와 "스판
섞였나요?"에 같은 문장이 틀리지 않은 답이 된다.

세부 일치: 실측치수는 질문의 부위가 카드에 있을 때만 그 부위 값을 답한다. 질문에 카드에 없는
부위가 하나라도 있으면 답하지 않는다(있는 부위만 답하면 묻지 않은 값을 답한 것이 된다).

값이 없으면 답하지 않는다. 특히 하자 요약이 없다고 "하자 없음"으로 답하지 않는다 — 등록하지 않은 것과
하자가 없는 것은 다르다(설계 2.4).

경매: 현재 입찰가와 남은 시간은 숫자로 답하지 않는다. 답이 화면에 뜰 때는 값이 이미 바뀌었을 수 있고,
같은 값이 시청 화면의 경매 창에 늘 보인다. 바뀌지 않는 값(입찰 단위, 시작가)만 숫자로 답한다. 금액은
경매 창과 같은 포인트(`P`)로 쓴다(설계 2.15).

설계: docs/plans/AI/CH042-chat-agent.md (1.2, 1.10 "세부 일치", 2.4, 2.5, 2.6, 2.15)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.chat.agent_card import ProductCard
from app.chat.agent_slots import (
    SLOT_BID_UNIT,
    SLOT_BUY_NOW_PRICE,
    SLOT_COLOR,
    SLOT_CONDITION,
    SLOT_CURRENT_BID,
    SLOT_MATERIAL,
    SLOT_MEASUREMENT,
    SLOT_REFUND,
    SLOT_SIZE_LABEL,
    SLOT_TIME_LEFT,
    SlotMatch,
)

_POLICY_FILE = Path(__file__).resolve().parent / "data" / "agent_policy.json"

AUCTION_NOTICE = "이 상품은 경매로 진행됩니다."
AUCTION_LIVE_NOTICE = (
    "현재 입찰가와 남은 시간은 화면의 경매 창에서 실시간으로 확인하실 수 있습니다."
)
AUCTION_READY_NOTICE = "아직 경매가 시작되지 않았습니다."
AUCTION_OPEN_STATUSES = frozenset({"READY", "RUNNING"})

# 색상 값 → 답변에 쓰는 이름. FE 등록 폼의 색상 14종(id는 소문자, 표시 이름)과 시드 데이터의 값.
# 대소문자를 가리지 않는다. 표에 없는 값은 받은 그대로 쓴다.
COLOR_NAMES = {
    "black": "검정",
    "white": "흰색",
    "gray": "회색",
    "red": "빨강",
    "orange": "주황",
    "pink": "분홍",
    "yellow": "노랑",
    "brown": "갈색",
    "green": "초록",
    "blue": "파랑",
    "purple": "보라",
    "beige": "베이지",
    "navy": "네이비",
    "mixed": "혼합",
    "khaki": "카키",
    "ivory": "아이보리",
}
# FE 등록 폼 사이즈 값 가운데 표시가 다른 것.
SIZE_NAMES = {"free": "Free"}

# 설명에 이 말이 있는 상품은 그 정책 항목을 1층이 답하지 않는다. 판매자 조건("교환·환불 불가")이
# 플랫폼 일반 안내보다 우선이다(설계 2.6).
_DESCRIPTION_OVERRIDES = {SLOT_REFUND: re.compile(r"환불|반품|교환")}
# 답하기 전에 상품 카드(설명)를 봐야 하는 정책 항목.
DESCRIPTION_OVERRIDE_SLOTS = frozenset(_DESCRIPTION_OVERRIDES)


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
    if match.asks_defect:
        return _defect(card)
    if not card.condition_grade:
        return None
    return ToolResult(
        answer=f"등록된 상태등급은 {card.condition_grade}입니다.",
        evidence=card.source,
        doc_id=card.doc_id,
    )


# 판매자가 하자 칸에 "없다"는 뜻으로 쓴 값(CH042 2.18.3). 이런 값만 있으면 기권한다 — 판매자의 "없음"을
# "하자 없습니다"로 옮기면, 등록하지 않은 것과 하자가 없는 것을 섞는 것과 같은 위험이 생긴다.
DEFECT_NONE_VALUES = frozenset(
    {
        "없음",
        "없습니다",
        "없어요",
        "하자없음",
        "하자없습니다",
        "무",
        "x",
        "-",
        "해당없음",
        "none",
        "n/a",
    }
)
# 이보다 긴 하자 요약은 기권한다. 채팅 한 줄로 읽기 어렵다(BE AI 메시지 상한 500자보다 훨씬 짧게 둔다).
DEFECT_MAX_CHARS = 120


def _defect_text(summary: str | None) -> str | None:
    """하자 요약에서 "없음"류 항목을 뺀 값. 남는 게 없거나 너무 길면 `None`."""
    if not summary:
        return None
    parts = [part.strip() for part in summary.split(",")]
    kept = [
        part
        for part in parts
        if part and re.sub(r"[\s.!~]+", "", part).lower() not in DEFECT_NONE_VALUES
    ]
    text = ", ".join(kept)
    if not text or len(text) > DEFECT_MAX_CHARS:
        return None
    return text


def _defect(card: ProductCard) -> ToolResult | None:
    text = _defect_text(card.defect_summary)
    if text is None:
        return None
    return ToolResult(
        answer=f"판매자가 등록한 하자는 '{text}'입니다.",
        evidence=text,
        detail="defect",
        doc_id=card.doc_id,
    )


def color_name(value: str) -> str:
    return COLOR_NAMES.get(value.strip().lower(), value.strip())


def size_name(value: str) -> str:
    return SIZE_NAMES.get(value.strip().lower(), value.strip())


def _size_label(match: SlotMatch, card: ProductCard) -> ToolResult | None:
    if not card.size_label:
        return None
    return ToolResult(
        answer=f"등록된 사이즈 표기는 {size_name(card.size_label)}입니다.",
        evidence=card.size_label,
        doc_id=card.doc_id,
    )


def _color(match: SlotMatch, card: ProductCard) -> ToolResult | None:
    if not card.color:
        return None
    return ToolResult(
        answer=f"등록된 색상은 {color_name(card.color)}입니다.",
        evidence=card.color,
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
    SLOT_SIZE_LABEL: _size_label,
    SLOT_COLOR: _color,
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


def description_overrides(slot: str, card: ProductCard) -> bool:
    """상품 설명에 이 정책 항목의 판매자 조건이 있는가. 있으면 정책 문서로 답하지 않는다."""
    pattern = _DESCRIPTION_OVERRIDES.get(slot)
    return bool(pattern and card.description and pattern.search(card.description))


@dataclass(frozen=True)
class AuctionState:
    """BE 현재 경매 조회(`GET /api/lives/{liveId}/auctions/current`) 가운데 답에 쓰는 값."""

    auction_id: int
    product_id: int
    status: str  # READY | RUNNING (끝난 경매는 BE가 내지 않는다)
    start_price: int
    bid_unit: int


def _points(value: int) -> str:
    return f"{value:,}P"


def auction_tool(match: SlotMatch, auction: AuctionState) -> ToolResult | None:
    """경매 항목 답. 시작 전·진행 중이 아니면 `None`."""
    if auction.status not in AUCTION_OPEN_STATUSES:
        return None
    start = f"시작가는 {_points(auction.start_price)}입니다."
    if match.slot in (SLOT_CURRENT_BID, SLOT_TIME_LEFT):
        answer = (
            AUCTION_LIVE_NOTICE
            if auction.status == "RUNNING"
            else f"{AUCTION_READY_NOTICE} {start}"
        )
    elif match.slot == SLOT_BID_UNIT:
        answer = f"입찰 단위는 {_points(auction.bid_unit)}이고 {start}"
    else:
        return None
    return ToolResult(
        answer=answer,
        evidence=f"auction:{auction.auction_id}:{auction.status}",
        detail=f"{auction.auction_id}|{auction.status}",
    )


def auction_start_notice(auction: AuctionState) -> str | None:
    """경매 상품의 즉시구매가 질문에 덧붙이는 시작가 문장."""
    if auction.status not in AUCTION_OPEN_STATUSES:
        return None
    return f"{AUCTION_NOTICE} 시작가는 {_points(auction.start_price)}입니다."
