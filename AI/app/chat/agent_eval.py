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

설계: docs/plans/AI/CH042-chat-agent.md (1.3, 1.7, 1.10)
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from app.chat import agent
from app.chat.agent_card import ProductCard, parse_seed
from app.chat.agent_slots import TIER1_SLOTS

_DATA_DIR = Path(__file__).resolve().parent / "data"
PRODUCTS_FILE = _DATA_DIR / "agent_eval_products.jsonl"
QUESTIONS_FILE = _DATA_DIR / "agent_eval_questions.jsonl"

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


def evaluate(questions: list[dict], products: dict[int, dict]) -> Tier1Eval:
    cards: dict[int, list[ProductCard]] = defaultdict(list)
    for pid, product in products.items():
        card = parse_seed(pid, product["seed_sentence"])
        if card is not None:
            cards[pid].append(card)

    result = Tier1Eval()
    for question in questions:
        result.total += 1
        found = agent.decide(question["text"], cards[question["product_id"]])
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
