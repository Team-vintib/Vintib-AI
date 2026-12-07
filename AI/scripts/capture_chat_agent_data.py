"""GMS 키 만료 전 데이터 확보 — 채팅 에이전트용 질문 평가셋·교사 답변·재분류 라벨을 모은다(CH042 0단계).

⛔ `AI/CLAUDE.md` 하드 룰: 이 스크립트의 `--execute` 실행은 **사용자만 한다.** Claude는 실행하지
않는다(테스트는 `generate`를 가짜로 바꿔 끼워 네트워크 없이 돈다).

묶음(`--phase`, 기본 A,B,C — 실행 순서는 항상 A → B → C). 모두 웹검색 없는 텍스트 호출이다:

- A: 질문 생성 — 상품 카드 1건당 1건. 판매자 발언(가상) 1개 + 시청자 질문 12개. 질문마다 항목·말투·
  조건은 스크립트가 배정한다(`assign_questions`, 상품 번호 시드) — 모델은 문장만 만든다
- B: 교사 답변 — A가 성공한 카드 1건당 1건. seed 문장 + 판매자 발언만 근거로 생성형 대상 질문에 답
- C: 다시 분류 — 질문 40개당 1건. 질문 문장만 보고 묻는 항목 라벨링(상품·A 라벨 가림)

B·C 입력은 A의 성공 응답에서 만든다. 모델은 가격 산정 속성 추출 설정(`registry`)의 것을 그대로
읽는다 — **모델을 바꾸는 옵션은 없다.**

안전장치:

- 기본은 **계획만 출력**하고 GMS 호출 0건으로 끝난다.
- 실제 호출은 `--execute`와 `--max-calls N`을 **둘 다** 줘야 한다(N은 전 묶음 합산 상한).
- 이미 `ok`로 받은 카드·묶음은 다시 부르지 않는다 — 끊겨도 같은 명령으로 이어 간다. 실패한 호출은
  한 줄 남기고 다음 실행 때 다시 부른다.
- 인증·쿼터 오류(HTTP 401/403/429)가 연달아 3번 나면 멈춘다(키 만료 신호).
- 호출마다 파일에 한 줄 쓰고 바로 flush한다. 키(`GMS_API_KEY`)는 파일·로그·출력 어디에도 남기지 않는다.

사용법 (`AI/`에서):
    python scripts/export_seed_capture_inputs.py                       # 카드(chat_cards.jsonl) 생성
    python scripts/capture_chat_agent_data.py --out-dir data/chat_agent_capture   # 계획만 출력
    python scripts/capture_chat_agent_data.py --phase A --execute --max-calls 5   # A만 5건
    python scripts/capture_chat_agent_data.py --execute --max-calls 300           # 나머지 이어서
    python scripts/capture_chat_agent_data.py --summary                           # GMS 없이 요약

출력(`--out-dir`, 기본 `AI/data/chat_agent_capture/`, 커밋하지 않는다):
    inputs/chat_cards.jsonl — 입력 카드(`export_seed_capture_inputs.py` 출력)
    questions_raw.jsonl     — A 호출마다 원본 응답 전체 + 파싱한 판매자 발언·질문
    teacher_raw.jsonl       — B 호출마다 원본 응답 전체 + 질문별 답
    relabel_raw.jsonl       — C 호출마다 원본 응답 전체 + 질문별 라벨
    run_log.jsonl           — 실행마다 묶음별 계획·실제 호출 수, 오류 수, 중단 이유
    review_sample.csv       — `--summary`가 쓰는 사람 확인용 표본 50건

설계: docs/plans/AI/CH042-chat-agent.md
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import itertools
import json
import os
import random
import re
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_AI_ROOT = os.path.dirname(_SCRIPT_DIR)
sys.path.insert(0, _AI_ROOT)

from app.pricing import attribute_extraction, gms, registry  # noqa: E402
from scripts.capture_gms_data import (  # noqa: E402
    AUTH_QUOTA_STATUSES,
    MAX_CONSECUTIVE_AUTH_ERRORS,
    append_jsonl,
    read_jsonl,
)

DEFAULT_OUT_DIR = Path(_AI_ROOT) / "data" / "chat_agent_capture"
CARDS_SUBPATH = Path("inputs") / "chat_cards.jsonl"
QUESTIONS_FILE = "questions_raw.jsonl"  # A
TEACHER_FILE = "teacher_raw.jsonl"  # B
RELABEL_FILE = "relabel_raw.jsonl"  # C
RUN_LOG_FILE = "run_log.jsonl"
REVIEW_FILE = "review_sample.csv"

PHASE_ORDER = ("A", "B", "C")
PHASE_FILES = {"A": QUESTIONS_FILE, "B": TEACHER_FILE, "C": RELABEL_FILE}
_ATTR_BACKEND = "llm"  # 모델은 속성 추출 설정에서 읽는다(capture_gms_data.py와 같은 방식)

# 묶음별 출력 토큰 상한(명시). 응답이 잘리면(MAX_TOKENS) 실패로 기록한다.
MAX_OUTPUT_TOKENS = {"A": 8192, "B": 8192, "C": 8192}
# 호출 타임아웃(초). 속성 추출 설정의 15초는 256토큰 응답 기준이라 쓰지 않는다 — 시험 실행에서
# A 5건 중 3건이 15초에 끊겼고 성공한 2건도 약 12초 걸렸다(계획 1.0). 모델만 설정에서 읽는다.
CALL_TIMEOUT_SECONDS = 120.0
C_CHUNK_SIZE = 40
C_SHUFFLE_SEED = 0
REVIEW_SAMPLE_SIZE = 50
REVIEW_SAMPLE_SEED = 0

# --- 묻는 항목(slot)·유형(intent) — 단일 출처 ---------------------------------------

INTENT_SPEC = "SPEC"
INTENT_PRICE = "PRICE_AUCTION"
INTENT_POLICY = "POLICY"
INTENT_SELLER = "SELLER_SAID"
INTENT_OTHER = "OTHER"
INTENTS = (INTENT_SPEC, INTENT_PRICE, INTENT_POLICY, INTENT_SELLER, INTENT_OTHER)

# 묻는 항목 → (유형, 프롬프트에 쓰는 한 줄 설명). 18개. 유형은 이 표로만 계산한다.
SLOTS: dict[str, tuple[str, str]] = {
    "measurement": (INTENT_SPEC, "실측치수(총장·어깨·가슴·허리 등 cm 값)를 묻는다"),
    "size_label": (INTENT_SPEC, "사이즈 표기(S/M/L, 숫자 사이즈)나 핏이 어떤 사이즈인지 묻는다"),
    "material": (INTENT_SPEC, "소재·혼용률·촉감을 묻는다"),
    "color": (INTENT_SPEC, "색상을 묻는다"),
    "condition": (INTENT_SPEC, "상태등급·하자·오염·사용감을 묻는다"),
    "brand_authenticity": (INTENT_SPEC, "브랜드·정품 여부를 묻는다"),
    "buy_now_price": (
        INTENT_PRICE,
        "정해진 즉시구매가·정가가 얼마인지 묻는다(깎아 달라는 말은 negotiation)",
    ),
    "current_bid": (INTENT_PRICE, "경매의 현재 입찰가를 묻는다"),
    "time_left": (INTENT_PRICE, "경매 종료까지 남은 시간을 묻는다"),
    "bid_method": (INTENT_PRICE, "입찰 방법·입찰 단위를 묻는다"),
    "negotiation": (
        INTENT_PRICE,
        "가격을 깎아 달라거나 흥정(네고)이 되는지 묻는다(정해진 가격이 얼마인지는 buy_now_price)",
    ),
    "shipping": (INTENT_POLICY, "배송비·배송 기간·택배사를 묻는다"),
    "refund": (INTENT_POLICY, "반품·환불·교환 가능 여부를 묻는다"),
    "payment": (INTENT_POLICY, "결제 수단·결제 방법·할부를 묻는다"),
    "seller_said": (INTENT_SELLER, "판매자가 방송에서 한 말의 내용을 묻는다"),
    "other_product": (INTENT_OTHER, "다른 상품·재입고·같은 제품의 다른 색상을 묻는다"),
    "chitchat": (INTENT_OTHER, "잡담·감탄·인사처럼 정보를 묻지 않는 말이다"),
    "seller_personal": (INTENT_OTHER, "판매자 개인(사는 곳·나이·착용 모델 등)을 묻는다"),
}
STYLES = ("standard", "abbrev", "typo", "chosung")
# B가 답을 만드는 유형 — 가격·정책은 근거(경매 상태·정책 문서)가 아직 없어 제외(계획 0.2).
TEACHER_INTENTS = frozenset({INTENT_SPEC, INTENT_SELLER, INTENT_OTHER})
# 발언 질문의 `about`(무엇에 대한 질문인지)에 쓸 수 있는 항목 — 사양 항목만(계획 1.0 #4).
SPEC_SLOTS = tuple(slot for slot, (intent, _meaning) in SLOTS.items() if intent == INTENT_SPEC)

# --- 질문 배정(계획 "재시험 뒤 보강" 1) ---------------------------------------------
# 상품마다 질문 12개의 항목·말투·조건을 정한다. 모델이 고르게 두면 5건 모두 같은 항목만 나왔다.
# 이 분포는 설계한 값이지 실제 채팅 분포가 아니다(흥정은 고정가 상품 전부에 들어간다).

PRICE_FIXED_SLOTS = ("buy_now_price", "negotiation")
PRICE_AUCTION_CHOICES = ("current_bid", "time_left", "bid_method", "negotiation", "buy_now_price")
POLICY_CHOICES = ("shipping", "refund", "payment")
OTHER_CHOICES = ("other_product", "chitchat", "seller_personal")
_AUCTION_PAIRS = tuple(itertools.combinations(PRICE_AUCTION_CHOICES, 2))  # 10쌍
_POLICY_PAIRS = tuple(itertools.combinations(POLICY_CHOICES, 2))  # 3쌍
_OTHER_PAIRS = tuple(itertools.combinations(OTHER_CHOICES, 2))  # 3쌍
QUESTIONS_PER_CARD = 12


def card_spec_slots(card: dict) -> list[str]:
    """카드에 값이 있는 사양 항목(SPEC_SLOTS 순서). 상태는 상태등급, 브랜드는 brand 필드로 본다."""
    present = {
        "measurement": card.get("measurements"),
        "size_label": card.get("size_label"),
        "material": card.get("material"),
        "color": card.get("color"),
        "condition": card.get("condition_grade"),
        "brand_authenticity": card.get("brand"),
    }
    return [slot for slot in SPEC_SLOTS if present[slot]]


def assign_questions(card: dict) -> list[dict]:
    """카드 1건의 질문 배정 12개 `{n, slot, style, in_card, mention}`. 같은 카드면 늘 같은 배정.

    상품 번호로 돌려 가며 골라 전체에서 항목별 표본 수가 고르게 나오게 한다.
    `in_card`는 사양 질문에만(있는 값/없는 값), `mention`은 발언 질문에만(언급형/비언급형) 값이 있다.
    카드에 값이 있는 사양 항목이 3개보다 적으면 있는 항목을 다시 쓴다(시드에서 1건).
    """
    pid = int(card["product_id"])
    available = card_spec_slots(card)
    if not available:
        raise ValueError(f"{card.get('origin')}: 값이 있는 사양 항목이 없다")
    items: list[tuple[str, bool | None, bool | None]] = []
    for i in range(3):
        items.append((available[(pid + i) % len(available)], True, None))
    items.append((SPEC_SLOTS[pid % len(SPEC_SLOTS)], False, None))

    rng = random.Random(pid)
    if card.get("price") is not None:
        price = list(PRICE_FIXED_SLOTS)
        rng.shuffle(price)
    else:
        price = list(_AUCTION_PAIRS[pid % len(_AUCTION_PAIRS)])
    items += [(slot, None, None) for slot in price]
    items += [(slot, None, None) for slot in _POLICY_PAIRS[pid % len(_POLICY_PAIRS)]]
    items += [("seller_said", None, True), ("seller_said", None, False)]
    items += [(slot, None, None) for slot in _OTHER_PAIRS[(pid // 3) % len(_OTHER_PAIRS)]]

    styles = list(STYLES) * (QUESTIONS_PER_CARD // len(STYLES))
    rng.shuffle(styles)
    return [
        {"n": n, "slot": slot, "style": style, "in_card": in_card, "mention": mention}
        for n, ((slot, in_card, mention), style) in enumerate(zip(items, styles, strict=True), 1)
    ]


def _assignment_condition(item: dict) -> str:
    if item["in_card"] is True:
        return " — 카드에 있는 값을 묻는다"
    if item["in_card"] is False:
        return " — 카드에 없는 값을 묻는다(답하면 안 되는 질문)"
    if item["mention"] is True:
        return ' — 판매자가 한 말을 언급하며 묻는다("아까 ~라고 하셨나요"처럼). about 필수'
    if item["mention"] is False:
        return " — 판매자가 한 말을 언급하지 않고 내용만 묻는다. about 필수"
    return ""


def intent_of(slot: str) -> str:
    """묻는 항목 → 유형. 모르는 항목이면 KeyError."""
    return SLOTS[slot][0]


def _slot_guide() -> str:
    return "\n".join(f"- {slot}: {meaning}" for slot, (_intent, meaning) in SLOTS.items())


# --- 프롬프트 ------------------------------------------------------------------

# 카드에서 프롬프트에 안 싣는 내부 필드(모델이 근거로 삼을 내용이 아니다).
_CARD_INTERNAL_FIELDS = (
    "product_id",
    "origin",
    "synthetic_measurements",
    "description_measurement_count",
    "seed_sentence",
)


# 말투 예시와 문장 규칙 — 계획 "재시험 뒤 보강" 2의 확정 문구를 그대로 쓴다.
_STYLE_AND_SENTENCE_RULES = """[말투 — 예시는 말투만 보여 준다. 의류와 무관한 문장이며, 그대로 쓰거나 단어만 바꿔 쓰지 않는다]
- standard(표준 존댓말): "영업시간이 어떻게 되나요?"
- abbrev(줄임말·반말 섞임): "주차 됨?", "걍 포장도 되는 거임?"
- typo(오타·띄어쓰기 오류): "예약 어케하나여", "자리 잇나욤"
- chosung(단어 한두 개만 초성으로 줄임): "ㅈㅅ한데 예약 ㄱㄴ?", "ㅇㄷ서 주문해요?"

[문장 규칙]
- 12개 중 6개 이상에는 이 상품에만 해당하는 내용(부위, 색, 숫자, 브랜드, 발언 속 표현)을 넣는다.
  나머지는 어느 상품에나 쓸 수 있는 짧은 질문이어도 된다.
- 12개의 문장 구조와 어미가 서로 겹치지 않게 한다. 길이도 섞는다(3어절 이하 4개 이상, 6어절 이상 3개 이상).
- 인사·호칭·감탄사·ㅋㅋ·ㅠㅠ를 일부에 섞어도 된다. 12개 모두에 넣지는 않는다.
- 카드의 숫자를 그대로 넣어 "~ 맞나요?"로 되묻는 질문은 2개 이하로 한다."""


def build_prompt_a(card: dict, assignment: list[dict]) -> str:
    shown = {k: v for k, v in card.items() if k not in _CARD_INTERNAL_FIELDS}
    card_json = json.dumps(shown, ensure_ascii=False, indent=2)
    assigned = "\n".join(
        f"{item['n']}. slot={item['slot']}, style={item['style']}{_assignment_condition(item)}"
        for item in assignment
    )
    return f"""너는 중고 의류 라이브 방송 채팅창의 시청자들이다. 아래 상품 카드를 보고 방송 중 시청자가
채팅으로 올릴 법한 질문을 만들어라. (price가 null이면 경매 상품이다.)

[상품 카드]
{card_json}

[할 일]
1. 판매자가 방송에서 이 상품을 소개하며 하는 말 `seller_utterance`를 2~3문장으로 지어라.
   카드에 없는 사실을 1개 이상 반드시 포함한다(예: 하자의 정확한 위치, 착용감·핏, 사이즈 체감, 소재 촉감,
   구매처·보관 이력). 세탁·드라이클리닝 이야기는 넣지 않는다.
2. 아래 [질문 배정]의 번호마다 질문을 1개씩, 모두 {len(assignment)}개 만든다. 번호별 slot·style·조건을 지킨다.
3. seller_said 질문은 위에서 지은 `seller_utterance`의 내용에 대해 묻고, 무엇에 대한 질문인지
   `about`에 상품 사양(SPEC) 항목 id 하나를 쓴다({", ".join(SPEC_SLOTS)} 중 하나.
   예: 하자 위치 → condition). 다른 질문에는 `about`을 쓰지 않는다.

[질문 배정]
{assigned}

[slot 뜻]
{_slot_guide()}

{_STYLE_AND_SENTENCE_RULES}

[출력 형식 — JSON만 출력한다. 설명·코드블록 금지. 모든 번호에 대해 하나씩]
{{"seller_utterance": "...", "questions": [{{"n": 1, "text": "...", "slot": "<배정된 slot>", "style": "<배정된 style>"}}, {{"n": 9, "text": "...", "slot": "seller_said", "style": "<배정된 style>", "about": "<SPEC 항목 id>"}}, {{"n": 10, "text": "...", "slot": "seller_said", "style": "<배정된 style>", "about": "<SPEC 항목 id>"}}, ...]}}
"""


def build_prompt_b(seed_sentence: str, seller_utterance: str, questions: list[str]) -> str:
    numbered = "\n".join(f"{n}. {text}" for n, text in enumerate(questions, start=1))
    return f"""너는 중고 의류 라이브 방송의 채팅 도우미다. 아래 [근거]에 적힌 내용만으로 시청자 질문에 답한다.

[근거 1: 상품 요약 문장]
{seed_sentence}

[근거 2: 판매자가 방송에서 한 말]
{seller_utterance}

[시청자 질문]
{numbered}

[규칙]
- 답은 [근거] 두 곳에 있는 내용만으로 만든다. 근거에 없으면 추측하거나 지어내지 말고 답할 수 없다고 표시한다.
- 근거에 있으면 `answerable`을 true로, 근거 구절을 그대로 옮겨 `evidence`에, 한두 문장 존댓말 답을 `answer`에 쓴다.
- 근거에 없으면 `answerable`을 false로 하고 `evidence`와 `answer`는 null로 둔다.
- 잡담·감탄처럼 답할 정보가 없는 질문도 근거에 없으면 false다.
- 응답에는 질문 번호 `n`을 그대로 쓰고, 모든 번호에 대해 항목을 하나씩 만든다.

[출력 형식 — JSON만 출력한다. 설명·코드블록 금지]
{{"answers": [{{"n": 1, "answerable": true, "evidence": "<근거 구절 또는 null>", "answer": "<답변 또는 null>"}}, ...]}}
"""


def build_prompt_c(questions: list[str]) -> str:
    numbered = "\n".join(f"{n}. {text}" for n, text in enumerate(questions, start=1))
    return f"""아래는 중고 의류 라이브 방송 채팅창의 시청자 말이다. 각 말이 무엇을 묻는지 항목 하나로 분류하라.

[시청자 말]
{numbered}

[slot — 아래 id 중 하나만 쓴다]
{_slot_guide()}

[출력 형식 — JSON만 출력한다. 설명·코드블록 금지. 모든 번호에 대해 하나씩]
{{"labels": [{{"n": 1, "slot": "<slot id>"}}, ...]}}
"""


# --- 응답 파서 -----------------------------------------------------------------

_FENCE = re.compile(r"^```[a-zA-Z]*\s*\n?(.*?)\n?\s*```$", re.DOTALL)


@dataclass
class Parsed:
    """파서 결과. `ok`가 아니면 `reason`에 실패 이유."""

    ok: bool
    reason: str | None = None
    fields: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _fail(reason: str) -> Parsed:
    return Parsed(ok=False, reason=reason)


def load_json_object(text: str) -> dict | None:
    """코드펜스를 벗기고 JSON 객체로 읽는다. 앞뒤에 군말이 붙었으면 첫 `{`~끝 `}`로 한 번 더 시도."""
    body = text.strip()
    fenced = _FENCE.match(body)
    if fenced:
        body = fenced.group(1).strip()
    candidates = [body]
    start, end = body.find("{"), body.rfind("}")
    if 0 <= start < end:
        candidates.append(body[start : end + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def parse_response_a(text: str, meta: dict) -> Parsed:
    """번호별 항목이 배정과 다르면 실패, 말투가 다르면 경고. 기록하는 말투·조건은 배정 값이다."""
    data = load_json_object(text)
    if data is None:
        return _fail("JSON 파싱 실패")
    utterance = data.get("seller_utterance")
    if not _nonempty_str(utterance):
        return _fail("seller_utterance가 비어 있다")
    assignment: list[dict] = meta["assignment"]
    raw_questions = data.get("questions")
    problem = _numbers(raw_questions, [item["n"] for item in assignment], "questions")
    if problem:
        return _fail(problem)
    by_n = {item["n"]: item for item in raw_questions}
    product_id = meta["product_id"]
    questions: list[dict] = []
    warnings: list[str] = []
    for item in assignment:
        n = item["n"]
        got = by_n[n]
        if not _nonempty_str(got.get("text")):
            return _fail(f"{n}번 질문의 text가 비어 있다")
        if got.get("slot") != item["slot"]:
            return _fail(f"{n}번 slot {got.get('slot')!r}가 배정 {item['slot']!r}와 다르다")
        if got.get("style") != item["style"]:
            warnings.append(f"{n}번 style {got.get('style')!r}(배정 {item['style']})")
        about = None
        if item["slot"] == "seller_said":
            about = got.get("about")
            if about not in SPEC_SLOTS:
                return _fail(f"{n}번 발언 질문의 about {about!r}가 사양 항목이 아니다")
        questions.append(
            {
                "id": f"q:{product_id}:{n}",
                "text": got["text"].strip(),
                "slot": item["slot"],
                "style": item["style"],
                "in_card": item["in_card"],
                "mention": item["mention"],
                "about": about,
            }
        )
    return Parsed(
        ok=True,
        fields={"seller_utterance": utterance.strip(), "questions": questions},
        warnings=warnings,
    )


def _numbers(items: object, expected: list[int], key: str) -> str | None:
    """`items`의 `n` 집합이 보낸 번호와 정확히 같은지 확인. 아니면 실패 이유."""
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        return f"{key}가 객체 목록이 아니다"
    got = [i.get("n") for i in items]
    if not all(isinstance(n, int) and not isinstance(n, bool) for n in got):
        return f"{key}의 n이 정수가 아니다"
    if sorted(got) != sorted(expected):
        return (
            f"번호 불일치: 보낸 {expected[0]}~{expected[-1]}({len(expected)}개), 받은 {sorted(got)}"
        )
    return None


def parse_response_b(text: str, meta: dict) -> Parsed:
    data = load_json_object(text)
    if data is None:
        return _fail("JSON 파싱 실패")
    ids: list[str] = meta["question_ids"]
    problem = _numbers(data.get("answers"), list(range(1, len(ids) + 1)), "answers")
    if problem:
        return _fail(problem)
    answers: dict[str, dict] = {}
    for item in data["answers"]:
        n = item["n"]
        if not isinstance(item.get("answerable"), bool):
            return _fail(f"{n}번 answerable이 bool이 아니다")
        if item["answerable"]:
            if not _nonempty_str(item.get("evidence")) or not _nonempty_str(item.get("answer")):
                return _fail(f"{n}번이 answerable인데 evidence/answer가 비어 있다")
            evidence, answer = item["evidence"].strip(), item["answer"].strip()
        else:
            evidence = answer = None
        answers[ids[n - 1]] = {
            "n": n,
            "answerable": item["answerable"],
            "evidence": evidence,
            "answer": answer,
        }
    return Parsed(ok=True, fields={"answers": answers})


def parse_response_c(text: str, meta: dict) -> Parsed:
    data = load_json_object(text)
    if data is None:
        return _fail("JSON 파싱 실패")
    ids: list[str] = meta["question_ids"]
    problem = _numbers(data.get("labels"), list(range(1, len(ids) + 1)), "labels")
    if problem:
        return _fail(problem)
    labels: dict[str, str] = {}
    for item in data["labels"]:
        if item.get("slot") not in SLOTS:
            return _fail(f"{item['n']}번 slot {item.get('slot')!r}가 허용 목록에 없다")
        labels[ids[item["n"] - 1]] = item["slot"]
    return Parsed(ok=True, fields={"labels": labels})


_PARSERS = {"A": parse_response_a, "B": parse_response_b, "C": parse_response_c}


# --- 입력·계획 -----------------------------------------------------------------


@dataclass(frozen=True)
class Task:
    """GMS 호출 1건. `task_id`가 이어 받기의 기준 — A·B는 카드 origin, C는 질문 id 묶음의 해시."""

    phase: str
    task_id: str
    prompt: str
    meta: dict


def _ok_records(out_dir: Path, phase: str) -> list[dict]:
    return [
        r
        for r in read_jsonl(out_dir / PHASE_FILES[phase])
        if r.get("ok") and isinstance(r.get("task_id"), str)
    ]


def _question_sort_key(question_id: str) -> tuple[int, int]:
    _, product_id, index = question_id.split(":")
    return int(product_id), int(index)


def a_questions(out_dir: Path) -> dict[str, dict]:
    """A의 성공 응답 전체의 질문 `{질문 id: 질문 + product_id + origin}` (id 순)."""
    found: dict[str, dict] = {}
    for record in _ok_records(out_dir, "A"):
        for question in record.get("questions") or []:
            found.setdefault(question["id"], {**question, "origin": record["task_id"]})
    return dict(sorted(found.items(), key=lambda kv: _question_sort_key(kv[0])))


def c_labels(out_dir: Path) -> dict[str, str]:
    labels: dict[str, str] = {}
    for record in _ok_records(out_dir, "C"):
        labels.update(record.get("labels") or {})
    return labels


def chunk_task_id(question_ids: list[str]) -> str:
    digest = hashlib.sha1("\n".join(sorted(question_ids)).encode("utf-8")).hexdigest()
    return f"c:{digest[:12]}"


def build_tasks_a(cards: list[dict], out_dir: Path) -> list[Task]:
    done = {r["task_id"] for r in _ok_records(out_dir, "A")}
    tasks: list[Task] = []
    for card in cards:
        if card["origin"] in done:
            continue
        assignment = assign_questions(card)
        meta = {"product_id": card["product_id"], "assignment": assignment}
        tasks.append(Task("A", card["origin"], build_prompt_a(card, assignment), meta))
    return tasks


def build_tasks_b(cards: list[dict], out_dir: Path) -> list[Task]:
    """A가 성공한 카드 중 B를 아직 못 받은 것. 근거는 seed 문장과 판매자 발언뿐이다."""
    by_origin = {card["origin"]: card for card in cards}
    done = {r["task_id"] for r in _ok_records(out_dir, "B")}
    tasks: list[Task] = []
    for record in _ok_records(out_dir, "A"):
        origin = record["task_id"]
        card = by_origin.get(origin)
        if card is None or origin in done:
            continue
        targets = [q for q in record["questions"] if intent_of(q["slot"]) in TEACHER_INTENTS]
        if not targets:
            continue
        prompt = build_prompt_b(
            card["seed_sentence"], record["seller_utterance"], [q["text"] for q in targets]
        )
        tasks.append(Task("B", origin, prompt, {"question_ids": [q["id"] for q in targets]}))
        done.add(origin)
    return tasks


def build_tasks_c(out_dir: Path) -> list[Task]:
    """A 성공 질문 중 아직 라벨이 없는 것만, 고정 시드로 섞어 40개씩 묶는다.
    입력을 질문 id 순으로 먼저 정렬하므로 파일 순서와 무관하게 같은 묶음이 나온다."""
    labeled = c_labels(out_dir)
    remaining = [q for qid, q in a_questions(out_dir).items() if qid not in labeled]
    random.Random(C_SHUFFLE_SEED).shuffle(remaining)
    tasks: list[Task] = []
    for start in range(0, len(remaining), C_CHUNK_SIZE):
        chunk = remaining[start : start + C_CHUNK_SIZE]
        ids = [q["id"] for q in chunk]
        # 줄바꿈은 번호 목록을 깨므로 공백으로 바꾼다.
        texts = [" ".join(q["text"].split()) for q in chunk]
        tasks.append(Task("C", chunk_task_id(ids), build_prompt_c(texts), {"question_ids": ids}))
    return tasks


def build_tasks(phase: str, cards: list[dict], out_dir: Path) -> list[Task]:
    if phase == "A":
        return build_tasks_a(cards, out_dir)
    if phase == "B":
        return build_tasks_b(cards, out_dir)
    return build_tasks_c(out_dir)


def load_cards(path: Path) -> list[dict]:
    cards = read_jsonl(path)
    for number, card in enumerate(cards, start=1):
        for required in ("product_id", "origin", "seed_sentence", "title"):
            if required not in card:
                raise ValueError(f"{path}: {number}번째 카드에 {required}가 없다")
    if not cards:
        raise ValueError(f"{path}: 읽을 카드가 없다(파일이 없거나 비었다)")
    return cards


def _input_counts(
    phases: list[str], cards: list[dict], out_dir: Path
) -> dict[str, tuple[int, int]]:
    """묶음별 (전체 입력 수, 이미 받은 수). 단위는 A·B 카드, C 질문."""
    counts: dict[str, tuple[int, int]] = {}
    a_ok = _ok_records(out_dir, "A")
    for phase in phases:
        if phase == "A":
            counts[phase] = (len(cards), len({r["task_id"] for r in a_ok}))
        elif phase == "B":
            counts[phase] = (len(a_ok), len({r["task_id"] for r in _ok_records(out_dir, "B")}))
        else:
            asked = a_questions(out_dir)
            counts[phase] = (len(asked), len(set(c_labels(out_dir)) & set(asked)))
    return counts


def format_plan(
    phases: list[str],
    *,
    counts: dict[str, tuple[int, int]],
    tasks: dict[str, list[Task]],
    out_dir: Path,
    cards_file: Path,
) -> str:
    model = registry.attribute_extractor_config(_ATTR_BACKEND)["model_id"]
    units = {"A": "카드", "B": "카드(A 성공분)", "C": f"질문({C_CHUNK_SIZE}개/호출)"}
    lines = [
        "[채팅 에이전트 데이터 수집 계획]",
        f"출력 폴더: {out_dir}",
        f"입력: 카드 파일({cards_file})",
        f"모델: {model} (속성 추출 설정, 검색 없음)",
        "",
        "묶음  입력   이미 받음  이번 호출  단위",
    ]
    for phase in phases:
        total, done = counts[phase]
        lines.append(f"{phase:<5} {total:>5}  {done:>8}  {len(tasks[phase]):>8}  {units[phase]}")
    lines += ["", f"이번 호출 합계: {sum(len(tasks[p]) for p in phases)}건 (모두 검색 없음)"]
    if "A" in phases and counts["A"][1] == 0 and phases != ["A"]:
        lines.append("※ B·C는 A의 성공 응답에서 입력을 만든다 — A 기록이 없으면 0건으로 나온다.")
    elif {"B", "C"} & set(phases) and "A" not in phases:
        lines.append("※ B·C는 파일에 이미 있는 A 응답 기준이다 — A를 더 받으면 늘어난다.")
    return "\n".join(lines)


# --- 실행 ----------------------------------------------------------------------


@dataclass
class PhaseStats:
    planned: int = 0
    actual: int = 0
    errors: int = 0  # HTTP/호출 오류
    invalid: int = 0  # 호출은 됐으나 응답이 검증을 통과하지 못함


@dataclass
class RunContext:
    out_dir: Path
    api_key: str
    generate: Callable[..., dict]
    sleep: Callable[[float], None]
    sleep_seconds: float
    max_calls: int
    stats: dict[str, PhaseStats]
    total_calls: int = 0
    consecutive_auth_errors: int = 0
    stop_reason: str | None = None


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _finish_reason(response: dict) -> str | None:
    candidates = response.get("candidates") or []
    return candidates[0].get("finishReason") if candidates else None


def _execute_call(ctx: RunContext, task: Task) -> None:
    """호출 1건 + 결과 기록. 응답이 검증을 못 통과하면 `ok: false`로 남겨 다음 실행 때 다시 부른다."""
    if ctx.total_calls > 0 and ctx.sleep_seconds > 0:
        ctx.sleep(ctx.sleep_seconds)

    config = registry.attribute_extractor_config(_ATTR_BACKEND)
    model = config["model_id"] or ""
    stats = ctx.stats[task.phase]
    called_at = _now_iso()
    response: dict | None = None
    status: int | None = None
    reason: str | None = None
    ctx.total_calls += 1
    stats.actual += 1
    call_failed = False
    try:
        response = ctx.generate(
            api_key=ctx.api_key,
            model=model,
            prompt=task.prompt,
            timeout=CALL_TIMEOUT_SECONDS,
            max_output_tokens=MAX_OUTPUT_TOKENS[task.phase],
            use_search=False,
        )
        status = 200
    except gms.GmsError as exc:
        status, reason, call_failed = exc.status, str(exc), True
    except Exception as exc:  # noqa: BLE001 — 한 건의 이상이 전체 수집을 멈추면 안 된다
        reason, call_failed = f"{type(exc).__name__}: {exc}", True

    parsed = Parsed(ok=False, reason=reason)
    if call_failed:
        stats.errors += 1
        if status in AUTH_QUOTA_STATUSES:
            ctx.consecutive_auth_errors += 1
        else:
            ctx.consecutive_auth_errors = 0
    else:
        ctx.consecutive_auth_errors = 0
        assert response is not None
        if _finish_reason(response) == "MAX_TOKENS":
            parsed = _fail("출력 잘림(finishReason=MAX_TOKENS)")
        else:
            text = attribute_extraction.extraction_response_text(response)
            parsed = _PARSERS[task.phase](text, task.meta)
        if not parsed.ok:
            stats.invalid += 1

    record = {
        "phase": task.phase,
        "task_id": task.task_id,
        "called_at": called_at,
        "model": model,
        "http_status": status,
        "ok": parsed.ok,
        "reason": parsed.reason,
        "raw": response,
        **(parsed.fields if parsed.ok else {}),
    }
    if task.phase == "A":
        record["warnings"] = parsed.warnings
    if task.phase in ("B", "C"):
        record["question_ids"] = task.meta["question_ids"]
    append_jsonl(ctx.out_dir / PHASE_FILES[task.phase], record)


def _run_phase(ctx: RunContext, tasks: list[Task]) -> None:
    for task in tasks:
        if ctx.total_calls >= ctx.max_calls:
            ctx.stop_reason = "max_calls"
            return
        _execute_call(ctx, task)
        if ctx.consecutive_auth_errors >= MAX_CONSECUTIVE_AUTH_ERRORS:
            ctx.stop_reason = "auth_quota_errors"
            return


def _write_run_log(ctx: RunContext, *, started_at: str, phases: list[str]) -> None:
    append_jsonl(
        ctx.out_dir / RUN_LOG_FILE,
        {
            "started_at": started_at,
            "finished_at": _now_iso(),
            "script": "capture_chat_agent_data",
            "phases": phases,
            "max_calls": ctx.max_calls,
            "total_calls": ctx.total_calls,
            "model": registry.attribute_extractor_config(_ATTR_BACKEND)["model_id"],
            "per_phase": {
                phase: {
                    "planned": ctx.stats[phase].planned,
                    "actual": ctx.stats[phase].actual,
                    "errors": ctx.stats[phase].errors,
                    "invalid": ctx.stats[phase].invalid,
                }
                for phase in phases
            },
            "stop_reason": ctx.stop_reason or "completed",
        },
    )


# --- 요약(GMS 호출 없음) ---------------------------------------------------------


def _rate(numerator: int, denominator: int) -> str:
    if denominator == 0:
        return "-"
    return f"{numerator}/{denominator} ({100 * numerator / denominator:.1f}%)"


@dataclass
class Summary:
    questions: dict[str, dict]
    c_slots: dict[str, str]
    answers: dict[str, dict]
    failures: dict[str, tuple[int, int]]  # 묶음 -> (실패 기록 수, 끝내 못 받은 task 수)
    style_warnings: int = 0  # A 성공 기록의 말투 불일치 경고 수


def collect_summary(out_dir: Path) -> Summary:
    answers: dict[str, dict] = {}
    for record in _ok_records(out_dir, "B"):
        answers.update(record.get("answers") or {})
    failures: dict[str, tuple[int, int]] = {}
    for phase in PHASE_ORDER:
        records = read_jsonl(out_dir / PHASE_FILES[phase])
        ok_ids = {r.get("task_id") for r in records if r.get("ok")}
        failed = [r for r in records if not r.get("ok")]
        unresolved = {r.get("task_id") for r in failed} - ok_ids
        failures[phase] = (len(failed), len(unresolved))
    style_warnings = sum(len(r.get("warnings") or []) for r in _ok_records(out_dir, "A"))
    return Summary(a_questions(out_dir), c_labels(out_dir), answers, failures, style_warnings)


def normalize_text(text: str) -> str:
    """반복 문장 판정용 정규화 — 공백·문장부호·이모지를 빼고 소문자로."""
    return re.sub(r"[\W_]+", "", text).lower()


def format_summary(s: Summary) -> str:
    qs = list(s.questions.values())
    lines = [f"[요약] A 성공 질문 {len(qs)}개"]
    lines.append("항목(slot)별: " + _counts_text(Counter(q["slot"] for q in qs), SLOTS))
    lines.append(
        "유형(intent)별: " + _counts_text(Counter(intent_of(q["slot"]) for q in qs), INTENTS)
    )
    lines.append("말투(style)별: " + _counts_text(Counter(q["style"] for q in qs), STYLES))
    lines.append(f"말투 불일치 경고: {s.style_warnings}건")
    normalized = Counter(normalize_text(q["text"]) for q in qs)
    repeated = sum(count - 1 for count in normalized.values() if count > 1)
    lines.append(
        f"반복 문장(정규화 기준): 고유 {len(normalized)} / 전체 {len(qs)}, "
        f"반복 비율 {_rate(repeated, len(qs))}"
    )
    top = [(text, count) for text, count in normalized.most_common(5) if count > 1]
    if top:
        lines.append("  자주 반복: " + ", ".join(f"{text!r} {count}회" for text, count in top))

    both = [q for q in qs if q["id"] in s.c_slots]
    agree = [q for q in both if q["slot"] == s.c_slots[q["id"]]]
    lines.append(f"A-C 일치율(항목 기준): {_rate(len(agree), len(both))}")
    per_slot = []
    for slot in SLOTS:
        slot_both = [q for q in both if q["slot"] == slot]
        if slot_both:
            hit = sum(1 for q in slot_both if s.c_slots[q["id"]] == slot)
            per_slot.append(f"  {slot}: {_rate(hit, len(slot_both))}")
    lines += ["항목별 A-C 일치율(A 라벨 기준):", *(per_slot or ["  (C 기록 없음)"])]

    answered = [(q, s.answers[q["id"]]) for q in qs if q["id"] in s.answers]
    yes = sum(1 for _, a in answered if a["answerable"])
    lines.append(f"B 답 가능 비율: {_rate(yes, len(answered))}")
    per_slot = []
    for slot in SLOTS:
        slot_ans = [a for q, a in answered if q["slot"] == slot]
        if slot_ans:
            per_slot.append(
                f"  {slot}: {_rate(sum(a['answerable'] for a in slot_ans), len(slot_ans))}"
            )
    lines += ["항목별 B 답 가능 비율:", *(per_slot or ["  (B 기록 없음)"])]

    said = [q for q in qs if q["slot"] == "seller_said"]
    lines.append(
        f"발언 질문 about별({len(said)}개): "
        + _counts_text(Counter(q.get("about") for q in said), SPEC_SLOTS)
    )
    said_c = [q for q in said if q["id"] in s.c_slots]
    lines.append(
        "발언 질문의 C 라벨: seller_said "
        f"{_rate(sum(1 for q in said_c if s.c_slots[q['id']] == 'seller_said'), len(said_c))}, "
        f"about과 같음 {_rate(sum(1 for q in said_c if s.c_slots[q['id']] == q.get('about')), len(said_c))}"
    )

    spec = [(q, a) for q, a in answered if intent_of(q["slot"]) == INTENT_SPEC]
    lines.append(
        "SPEC in_card vs answerable: "
        f"in_card=true&답 불가 {sum(1 for q, a in spec if q['in_card'] and not a['answerable'])}건, "
        f"in_card=false&답 가능 {sum(1 for q, a in spec if not q['in_card'] and a['answerable'])}건 "
        f"(SPEC 비교 대상 {len(spec)}건)"
    )
    lines.append("실패(기록 수 / 끝내 못 받은 task):")
    for phase in PHASE_ORDER:
        failed, unresolved = s.failures[phase]
        lines.append(f"  {phase}: {failed}건 / {unresolved}건")
    return "\n".join(lines)


def _counts_text(counter: Counter, order) -> str:
    return ", ".join(f"{key} {counter[key]}" for key in order if counter[key]) or "(없음)"


def review_sample(s: Summary) -> list[dict]:
    """사람이 볼 표본: A-C 불일치 먼저, 모자라면 유형별로 고르게(고정 시드)."""
    rng = random.Random(REVIEW_SAMPLE_SEED)
    qs = list(s.questions.values())
    disagree = [q for q in qs if q["id"] in s.c_slots and s.c_slots[q["id"]] != q["slot"]]
    rng.shuffle(disagree)
    chosen = disagree[:REVIEW_SAMPLE_SIZE]
    taken = {q["id"] for q in chosen}
    pools: dict[str, list[dict]] = defaultdict(list)
    for q in qs:
        if q["id"] not in taken:
            pools[intent_of(q["slot"])].append(q)
    for pool in pools.values():
        rng.shuffle(pool)
    while len(chosen) < REVIEW_SAMPLE_SIZE and any(pools.values()):
        for intent in INTENTS:
            if pools[intent] and len(chosen) < REVIEW_SAMPLE_SIZE:
                chosen.append(pools[intent].pop())
    rows = []
    for q in chosen:
        answer = s.answers.get(q["id"])
        rows.append(
            {
                "question_id": q["id"],
                "text": q["text"],
                "style": q["style"],
                "a_slot": q["slot"],
                "c_slot": s.c_slots.get(q["id"], ""),
                "in_card": q["in_card"],
                "answerable": "" if answer is None else answer["answerable"],
                "answer": "" if answer is None else (answer["answer"] or ""),
                "human_ok": "",
            }
        )
    return rows


REVIEW_COLUMNS = (
    "question_id",
    "text",
    "style",
    "a_slot",
    "c_slot",
    "in_card",
    "answerable",
    "answer",
    "human_ok",
)


def write_review_csv(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


# --- 진입점 --------------------------------------------------------------------


def parse_phases(value: str) -> list[str]:
    selected = {part.strip().upper() for part in value.split(",") if part.strip()}
    unknown = selected - set(PHASE_ORDER)
    if unknown or not selected:
        raise argparse.ArgumentTypeError(f"--phase는 A,B,C 중에서 고른다: {value!r}")
    return [phase for phase in PHASE_ORDER if phase in selected]  # 실행 순서는 항상 A→B→C


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--phase", type=parse_phases, default=list(PHASE_ORDER), help="예: A,B (기본 A,B,C)"
    )
    parser.add_argument(
        "--execute", action="store_true", help="실제 GMS 호출(--max-calls 필수). 없으면 계획만"
    )
    parser.add_argument("--max-calls", type=int, default=None, help="전 묶음 합산 호출 상한")
    parser.add_argument("--sleep", type=float, default=1.0, help="호출 사이 대기(초), 기본 1.0")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="출력 폴더")
    parser.add_argument(
        "--cards-file",
        default=None,
        help="상품 카드 JSONL(export_seed_capture_inputs.py 출력). 기본 <out-dir>/inputs/chat_cards.jsonl",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="GMS 없이 수집 결과를 요약하고 review_sample.csv를 쓴다(--execute와 함께 못 쓴다)",
    )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    generate: Callable[..., dict] | None = None,
    api_key: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """종료 코드를 돌려준다. `generate`·`api_key`·`sleep`은 테스트용 주입 지점이다."""
    parser = build_parser()
    args = parser.parse_args(argv)
    phases: list[str] = args.phase
    out_dir = Path(args.out_dir)

    if args.summary and args.execute:
        parser.error("--summary는 --execute와 함께 쓸 수 없다")
    if args.summary:
        summary = collect_summary(out_dir)
        print(format_summary(summary))
        if summary.questions:
            rows = review_sample(summary)
            write_review_csv(out_dir / REVIEW_FILE, rows)
            print(f"\n표본 {len(rows)}건 -> {out_dir / REVIEW_FILE}")
        else:
            print("\nA 성공 기록이 없어 표본 CSV는 쓰지 않았다.")
        return 0

    if args.execute and (args.max_calls is None or args.max_calls <= 0):
        parser.error("--execute에는 --max-calls N(1 이상)이 반드시 필요하다")
    if args.execute:
        if api_key is None:
            from app.core.config import settings

            api_key = settings.gms_api_key
        api_key = api_key.strip()
        if not api_key:
            parser.error("GMS_API_KEY가 비어 있다(환경변수 또는 AI/.env) — 실행할 수 없다")

    cards_file = Path(args.cards_file) if args.cards_file else out_dir / CARDS_SUBPATH
    try:
        cards = load_cards(cards_file)
    except ValueError as exc:
        parser.error(f"{exc} — 먼저 python scripts/export_seed_capture_inputs.py를 실행한다")

    tasks = {phase: build_tasks(phase, cards, out_dir) for phase in phases}
    print(
        format_plan(
            phases,
            counts=_input_counts(phases, cards, out_dir),
            tasks=tasks,
            out_dir=out_dir,
            cards_file=cards_file,
        )
    )
    if not args.execute:
        print("\n계획만 출력했다(GMS 호출 0건). 실제 실행: --execute --max-calls N")
        return 0

    if generate is None:
        generate = gms.generate_content
    out_dir.mkdir(parents=True, exist_ok=True)
    stats = {phase: PhaseStats(planned=len(tasks[phase])) for phase in phases}
    ctx = RunContext(
        out_dir=out_dir,
        api_key=api_key or "",
        generate=generate,
        sleep=sleep,
        sleep_seconds=args.sleep,
        max_calls=args.max_calls,
        stats=stats,
    )
    started_at = _now_iso()
    try:
        for phase in phases:
            if ctx.stop_reason:
                break
            # B·C 입력은 방금 받은 A 응답까지 반영해 다시 만든다.
            phase_tasks = tasks[phase] if phase == "A" else build_tasks(phase, cards, out_dir)
            stats[phase].planned = len(phase_tasks)
            _run_phase(ctx, phase_tasks)
    except KeyboardInterrupt:
        ctx.stop_reason = "interrupted"
    finally:
        _write_run_log(ctx, started_at=started_at, phases=phases)

    print(
        f"\n실행 종료: 호출 {ctx.total_calls}건, 중단 이유 {ctx.stop_reason or 'completed'}"
        f" (기록: {out_dir})"
    )
    return 1 if ctx.stop_reason == "auth_quota_errors" else 0


if __name__ == "__main__":
    sys.exit(main())
