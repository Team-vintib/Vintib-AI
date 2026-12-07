"""채팅 에이전트 1층 평가 — 0단계 평가셋으로 규칙을 잰다(모델·네트워크 없음).

평가셋은 `scripts/build_chat_agent_evalset.py`가 만든 정리본이다(`data/agent_eval_*.jsonl`).
질문마다 그 상품의 seed 문장 1건만 있는 방송에서 물었다고 보고 `agent.decide()`를 돌린다.

지표(설계 1.3, 우선순위 순):

1. 오답률 — 답이 나간 것 중 틀린 답의 비율. 틀린 답은 (가) 항목이 정답 항목과 다르거나
   (나) 항목은 맞는데 교사 답변의 숫자가 답에 없는 경우다.
2. 답하면 안 되는 질문에 답한 비율 — 1층 정답이 아닌 질문과 모호 묶음 가운데 답이 나간 비율.
   근거가 판매자 발언에 있는 질문은 2층 몫이라 여기에 든다.
3. 응답률 — 1층 정답인 질문 가운데 맞는 항목으로 답한 비율. 항목별 값의 단순 평균을 목표와 비교한다.

모호 묶음(A와 C의 항목이 다른 질문)은 1·3의 분모에서 빼고 2에만 넣는다.

카드는 상품 필드(BE 필드 seed와 같은 이름)로 만든다. 필드가 없는 행은 seed 문장을 읽는다.

2단계에서 더한 평가(설계 2.8, 2.10):

- 경매(`evaluate_auction`): 경매 상품마다 가짜 경매 상태(시작 전·진행 중)를 주고 경매 항목 답을 잰다.
  정답은 질문의 경매 라벨(`dynamic` 현재 입찰가·남은 시간, `unit` 입찰 단위)로 정한다.
- 하자(`evaluate_defect`, 2.18.3): 모든 상품에 가짜 하자 요약을 붙이고 하자 답을 잰다. 정답은 사람이 붙인 하자
  라벨(`agent_eval_manual_labels.json`의 `defect`)이다. 라벨이 거짓이거나 없는 질문에 하자 답이 나가면 오답이다.
- 여러 상품 방송(`evaluate_multi_product`): 같은 분할의 상품 몇 건을 한 방송으로 묶고, 그중 하나를 소개 중인
  상품으로 둔 채 다른 상품의 질문을 넣는다. 다른 상품의 질문에 그 상품이 아닌 상품의 값으로 답하면 오답이다.

설계: docs/plans/AI/CH042-chat-agent.md (1.3, 1.7, 1.10, 2.8, 2.10)
"""

from __future__ import annotations

import json
import random
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

from app.chat import agent
from app.chat.agent_card import ProductCard, card_from_fields, parse_seed
from app.chat.agent_slots import AUCTION_SLOTS, TIER1_SLOTS
from app.chat.agent_tools import AuctionState

_DATA_DIR = Path(__file__).resolve().parent / "data"
PRODUCTS_FILE = _DATA_DIR / "agent_eval_products.jsonl"
QUESTIONS_FILE = _DATA_DIR / "agent_eval_questions.jsonl"
MANUAL_LABELS_FILE = _DATA_DIR / "agent_eval_manual_labels.json"
# 하자 평가에서 모든 상품에 붙이는 가짜 하자 요약(CH042 2.18.3). 수집 카드에는 하자 값이 없다.
FAKE_DEFECT_SUMMARY = "밑단 오염, 우측 소매 실밥 풀림"

SPLITS = ("train", "dev", "test")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _read_jsonl(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as fp:
        return [json.loads(line) for line in fp if line.strip()]


def load_products(path: Path = PRODUCTS_FILE) -> dict[int, dict]:
    return {row["product_id"]: row for row in _read_jsonl(path)}


def load_questions(path: Path = QUESTIONS_FILE, split: str | None = None) -> list[dict]:
    rows = _read_jsonl(path)
    return [row for row in rows if split is None or row["split"] == split]


def _numbers(text: str) -> set[str]:
    """문장 속 숫자(쉼표 제거, 소수점 뒤 0 제거)."""
    found = set()
    for raw in _NUMBER.findall(text.replace(",", "")):
        found.add(raw.rstrip("0").rstrip(".") if "." in raw else raw)
    return found


@dataclass
class Failure:
    kind: str  # wrong_slot | wrong_value | should_not_answer | missed
    question_id: str
    text: str
    gold_slot: str
    answered_slot: str | None
    answer: str | None


@dataclass
class Tier1Eval:
    """평가 결과. 비율은 분모가 0이면 0.0이다."""

    total: int = 0
    answered: int = 0
    wrong: int = 0  # 오답(항목 틀림 + 값 틀림)
    should_not_total: int = 0
    should_not_answered: int = 0
    answerable_by_slot: Counter = field(default_factory=Counter)
    correct_by_slot: Counter = field(default_factory=Counter)
    answerable_by_style: Counter = field(default_factory=Counter)
    correct_by_style: Counter = field(default_factory=Counter)
    failures: list[Failure] = field(default_factory=list)

    @property
    def wrong_rate(self) -> float:
        return self.wrong / self.answered if self.answered else 0.0

    @property
    def should_not_rate(self) -> float:
        return self.should_not_answered / self.should_not_total if self.should_not_total else 0.0

    def response_rate(self, slot: str) -> float:
        total = self.answerable_by_slot[slot]
        return self.correct_by_slot[slot] / total if total else 0.0

    @property
    def mean_response_rate(self) -> float:
        """1층 항목별 응답률의 단순 평균(평가셋에 1층 정답이 있는 항목만)."""
        slots = [slot for slot in TIER1_SLOTS if self.answerable_by_slot[slot]]
        return sum(self.response_rate(slot) for slot in slots) / len(slots) if slots else 0.0


def product_card(pid: int, product: dict) -> ProductCard | None:
    """평가셋 상품 한 건의 카드. 문서 id는 상품 id로 둔다(어느 상품 값으로 답했는지 보려고)."""
    if product.get("fields"):
        return card_from_fields(pid, product["fields"])
    return parse_seed(pid, product["seed_sentence"])


def _cards(products: dict[int, dict]) -> dict[int, ProductCard]:
    return {pid: card for pid, p in products.items() if (card := product_card(pid, p)) is not None}


def evaluate(questions: list[dict], products: dict[int, dict]) -> Tier1Eval:
    cards = _cards(products)

    result = Tier1Eval()
    for question in questions:
        result.total += 1
        card = cards.get(question["product_id"])
        found = agent.decide(question["text"], [card] if card else [])
        gold = question["slot"]
        allowed = question["tier1"] and not question["ambiguous"]

        def fail(kind: str, q: dict = question, f: agent.Tier1Answer | None = found) -> None:
            result.failures.append(
                Failure(kind, q["id"], q["text"], q["slot"], f.slot if f else None, f and f.answer)
            )

        if allowed and gold in TIER1_SLOTS:
            result.answerable_by_slot[gold] += 1
            result.answerable_by_style[question["style"]] += 1
        else:
            result.should_not_total += 1

        if found is None:
            if allowed and gold in TIER1_SLOTS:
                fail("missed")
            continue

        result.answered += 1
        if found.slot != gold and not question["ambiguous"]:
            result.wrong += 1
            fail("wrong_slot")
        elif allowed and not set(question["teacher_numbers"]) <= _numbers(found.answer) | _numbers(
            question["text"]
        ):
            # 교사 답변의 숫자 가운데 질문에도 답에도 없는 것이 있다 — 다른 값을 답한 것이다.
            result.wrong += 1
            fail("wrong_value")
        elif allowed:
            result.correct_by_slot[gold] += 1
            result.correct_by_style[question["style"]] += 1

        if not allowed:
            result.should_not_answered += 1
            if found.slot == gold or question["ambiguous"]:
                fail("should_not_answer")
    return result


def evaluate_out_of_domain(texts: list[str], card: ProductCard) -> list[tuple[str, str]]:
    """질문이 아닌 말(정상 발화 등)에 1층이 답한 경우 `(문장, 답)` 목록."""
    answered = []
    for text in texts:
        found = agent.decide(text, [card])
        if found is not None:
            answered.append((text, found.answer))
    return answered


def format_report(name: str, result: Tier1Eval) -> str:
    lines = [
        f"[{name}] 질문 {result.total}개, 답변 {result.answered}개",
        f"  오답률 {result.wrong}/{result.answered} = {result.wrong_rate:.1%}",
        f"  답하면 안 되는 질문에 답함 {result.should_not_answered}/{result.should_not_total}"
        f" = {result.should_not_rate:.1%}",
        f"  응답률(항목 단순 평균) {result.mean_response_rate:.1%}",
    ]
    for slot in TIER1_SLOTS:
        if result.answerable_by_slot[slot]:
            lines.append(
                f"    {slot}: {result.correct_by_slot[slot]}/{result.answerable_by_slot[slot]}"
                f" = {result.response_rate(slot):.1%}"
            )
    styles = ", ".join(
        f"{style} {result.correct_by_style[style]}/{total}"
        for style, total in sorted(result.answerable_by_style.items())
    )
    lines.append(f"  말투별 응답: {styles}")
    return "\n".join(lines)


# -- 경매 -------------------------------------------------------------------------


@dataclass
class AuctionEval:
    """경매 상품의 질문 전부에 가짜 경매 상태를 주고 잰 결과."""

    status: str
    total: int = 0
    answerable: int = 0  # 경매 라벨이 있는 질문(모호 제외)
    correct: int = 0
    answered: int = 0  # 경매 항목으로 나간 답
    wrong: int = 0  # 경매 라벨과 맞지 않는 경매 답
    failures: list[Failure] = field(default_factory=list)

    @property
    def wrong_rate(self) -> float:
        return self.wrong / self.answered if self.answered else 0.0

    @property
    def response_rate(self) -> float:
        return self.correct / self.answerable if self.answerable else 0.0


_AUCTION_LABEL_SLOTS = {"dynamic": {"current_bid", "time_left"}, "unit": {"bid_method"}}


def evaluate_auction(
    questions: list[dict], products: dict[int, dict], status: str = "RUNNING"
) -> AuctionEval:
    """경매 항목 답을 잰다. 현재 입찰가와 남은 시간은 같은 안내 문장이므로 둘을 바꿔 답해도 맞다."""
    cards = _cards(products)
    result = AuctionEval(status=status)
    for question in questions:
        pid = question["product_id"]
        card = cards.get(pid)
        if card is None or not card.is_auction:
            continue
        auction = AuctionState(
            auction_id=pid, product_id=pid, status=status, start_price=10000, bid_unit=1000
        )
        result.total += 1
        label = question.get("auction")
        if label and not question["ambiguous"]:
            result.answerable += 1
        found = agent.decide(question["text"], [card], auction=auction)
        if found is None or found.slot not in AUCTION_SLOTS:
            continue
        result.answered += 1
        if label and found.slot in _AUCTION_LABEL_SLOTS[label]:
            if not question["ambiguous"]:
                result.correct += 1
            continue
        result.wrong += 1
        result.failures.append(
            Failure(
                "wrong_auction",
                question["id"],
                question["text"],
                question["slot"],
                found.slot,
                found.answer,
            )
        )
    return result


# -- 하자 -------------------------------------------------------------------------


def load_defect_labels(path: Path = MANUAL_LABELS_FILE) -> dict[str, bool]:
    return json.loads(path.read_text(encoding="utf-8")).get("defect", {})


@dataclass
class DefectEval:
    """모든 상품에 가짜 하자 요약을 붙이고 하자 답을 잰 결과."""

    labeled_true: int = 0  # 하자를 묻는다고 라벨이 붙은 질문
    answered: int = 0  # 하자 답이 나간 질문
    correct: int = 0
    wrong: int = 0
    failures: list[Failure] = field(default_factory=list)

    @property
    def wrong_rate(self) -> float:
        return self.wrong / self.answered if self.answered else 0.0

    @property
    def response_rate(self) -> float:
        return self.correct / self.labeled_true if self.labeled_true else 0.0


def evaluate_defect(
    questions: list[dict], products: dict[int, dict], labels: dict[str, bool]
) -> DefectEval:
    cards = _cards(products)
    result = DefectEval()
    for question in questions:
        card = cards.get(question["product_id"])
        if card is None:
            continue
        card = replace(card, defect_summary=FAKE_DEFECT_SUMMARY)
        label = labels.get(question["id"], False)
        result.labeled_true += int(label)
        found = agent.decide(question["text"], [card], defect=True)
        if found is None or not found.key.endswith("|defect"):
            continue
        result.answered += 1
        if label:
            result.correct += 1
            continue
        result.wrong += 1
        result.failures.append(
            Failure(
                "wrong_defect",
                question["id"],
                question["text"],
                question["slot"],
                found.slot,
                found.answer,
            )
        )
    return result


def format_defect_report(name: str, result: DefectEval) -> str:
    lines = [
        f"{name} 하자: 답 {result.answered}, 오답 {result.wrong} ({result.wrong_rate:.1%}), "
        f"응답 {result.correct}/{result.labeled_true} ({result.response_rate:.1%})"
    ]
    lines += [f"  - {f.question_id} {f.text!r} → {f.answer!r}" for f in result.failures]
    return "\n".join(lines)


# -- 여러 상품 방송 --------------------------------------------------------------------


@dataclass
class MultiProductEval:
    """가짜 여러 상품 방송에서 소개 중이 아닌 상품의 질문을 넣은 결과."""

    other_questions: int = 0  # 소개 중이 아닌 상품의 질문 수(질문 × 소개 중 상품)
    answered_other: int = 0  # 그중 상품 카드로 답이 나간 수
    wrong_product: int = 0  # 그 상품이 아닌 상품(대개 소개 중인 상품)의 값으로 답함
    current_questions: int = 0
    answered_current: int = 0
    examples: list[tuple[str, str]] = field(default_factory=list)

    @property
    def wrong_product_rate(self) -> float:
        return self.wrong_product / self.other_questions if self.other_questions else 0.0


def fake_lives(products: dict[int, dict], size: int = 4, seed: int = 1) -> list[list[int]]:
    """같은 분할의 상품을 `size`건씩 한 방송으로 묶는다(시험 상품과 학습 상품을 섞지 않는다)."""
    lives: list[list[int]] = []
    for split in SPLITS:
        ids = sorted(pid for pid, p in products.items() if p["split"] == split)
        random.Random(seed).shuffle(ids)
        lives += [ids[i : i + size] for i in range(0, len(ids), size) if len(ids[i : i + size]) > 1]
    return lives


def evaluate_multi_product(
    questions: list[dict],
    products: dict[int, dict],
    *,
    size: int = 4,
    require_name: bool = False,
) -> MultiProductEval:
    """방송마다 편성 상품을 하나씩 돌아가며 소개 중으로 두고, 방송 안 모든 상품의 질문을 넣는다."""
    cards = _cards(products)
    by_product: dict[int, list[dict]] = {}
    for question in questions:
        by_product.setdefault(question["product_id"], []).append(question)

    result = MultiProductEval()
    for live in fake_lives(products, size=size):
        live_cards = [cards[pid] for pid in live if pid in cards]
        for current in live:
            for pid in live:
                for question in by_product.get(pid, []):
                    found = agent.decide(
                        question["text"],
                        live_cards,
                        current_product_id=current,
                        require_name=require_name,
                    )
                    on_card = found is not None and found.doc_id is not None
                    if pid == current:
                        result.current_questions += 1
                        result.answered_current += on_card
                        continue
                    result.other_questions += 1
                    if not on_card:
                        continue
                    result.answered_other += 1
                    if found.doc_id != pid:
                        result.wrong_product += 1
                        if len(result.examples) < 5:
                            result.examples.append((question["text"], found.answer))
    return result


def format_auction_report(name: str, result: AuctionEval) -> str:
    return (
        f"[{name}] 경매 {result.status}: 경매 상품 질문 {result.total}개, 경매 답 {result.answered}개, "
        f"오답 {result.wrong}/{result.answered} = {result.wrong_rate:.1%}, "
        f"응답 {result.correct}/{result.answerable} = {result.response_rate:.1%}"
    )


def format_multi_report(name: str, result: MultiProductEval) -> str:
    return (
        f"[{name}] 여러 상품 방송: 다른 상품 질문 {result.other_questions}개 중 카드 답 "
        f"{result.answered_other}개, 다른 상품 값으로 답함 {result.wrong_product} = "
        f"{result.wrong_product_rate:.1%} / 소개 중 상품 질문 {result.current_questions}개 중 카드 답 "
        f"{result.answered_current}개"
    )
