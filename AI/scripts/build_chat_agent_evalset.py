"""채팅 에이전트 평가셋 만들기 — 0단계 수집물을 커밋할 수 있는 정리본으로 바꾼다(CH042 1단계).

GMS를 부르지 않는다. `capture_chat_agent_data.py`가 모아 둔 파일만 읽는다.

입력(`--capture-dir`, 기본 `AI/data/chat_agent_capture/`):
    inputs/chat_cards.jsonl, questions_raw.jsonl(A), teacher_raw.jsonl(B), relabel_raw.jsonl(C)

출력(`--out-dir`, 기본 `AI/app/chat/data/`, 커밋한다):
    agent_eval_products.jsonl  — 상품마다 seed 문장·판매 방식·분할
    agent_eval_questions.jsonl — 질문마다 문장·말투·정답 항목·모호 여부·1층 정답 라벨

정리본에는 질문 문장과 라벨만 넣는다. 모델 원본 응답, 교사 답변 문장, 판매자 발언은 넣지 않는다.

라벨 규칙(설계 1.10):

- 정답 항목: A의 배정 항목. 발언 질문은 언급형이면 `seller_said`, 비언급형이면 `about` 항목.
- 모호: C(문장만 보고 분류)의 항목이 정답 항목과 다르다.
- 1층 정답(`tier1`): 1층이 답해도 되는 질문인가.
  - 교사 답변이 있는 질문: 교사가 답 가능으로 봤고 근거 구절이 seed 문장 안에 있을 때만 참.
  - `buy_now_price`: 참(즉시판매면 가격, 경매면 "경매로 진행" 안내). 그 밖의 가격·경매 항목은 거짓.
  - 정책: `--policy-slots`에 든 항목만 참(기본 payment, refund).
- 교사 답변의 숫자(`teacher_numbers`): 답 값이 맞는지 볼 때 쓴다. 답변 문장은 싣지 않는다.
- 분할: 상품 id를 `random.Random(0)`으로 섞어 앞에서부터 60 / 20 / 나머지.

`--measure-grounding`은 정리본을 쓰지 않고, 근거 이탈 검사(`app/chat/grounding.py`)를 교사 답변으로
잰다(설계 1.5). 교사 답변(답 가능)은 검사를 통과해야 하고, 답변의 숫자 하나를 근거에 없는 값으로
바꾼 변형은 걸려야 한다. 교사 답변은 수집물에만 있어서 이 측정은 CI가 아니라 여기서 한다.

사용법 (`AI/`에서):
    python scripts/build_chat_agent_evalset.py --capture-dir ~/chat_agent_capture
    python scripts/build_chat_agent_evalset.py --capture-dir ~/chat_agent_capture --measure-grounding

설계: docs/plans/AI/CH042-chat-agent.md
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
from collections import Counter
from pathlib import Path

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_AI_ROOT = os.path.dirname(_SCRIPT_DIR)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)
if _AI_ROOT not in sys.path:
    sys.path.insert(0, _AI_ROOT)

import capture_chat_agent_data as capture  # noqa: E402

from app.chat import grounding  # noqa: E402

DEFAULT_OUT_DIR = Path(_AI_ROOT) / "app" / "chat" / "data"
PRODUCTS_FILE = "agent_eval_products.jsonl"
QUESTIONS_FILE = "agent_eval_questions.jsonl"

SPLIT_SEED = 0
SPLIT_SIZES = (("train", 60), ("dev", 20))  # 나머지는 test
DEFAULT_POLICY_SLOTS = ("payment", "refund")

_SPACE = re.compile(r"\s+")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def split_products(product_ids: list[int]) -> dict[int, str]:
    """상품 id → 분할 이름. 같은 상품의 질문이 두 분할에 걸치지 않게 상품 단위로 나눈다."""
    ordered = sorted(product_ids)
    random.Random(SPLIT_SEED).shuffle(ordered)
    result: dict[int, str] = {}
    start = 0
    for name, size in SPLIT_SIZES:
        for pid in ordered[start : start + size]:
            result[pid] = name
        start += size
    for pid in ordered[start:]:
        result[pid] = "test"
    return result


def gold_slot(question: dict) -> str:
    """정답 항목 — 비언급형 발언 질문은 묻는 항목(`about`)으로 본다."""
    if question["slot"] == "seller_said" and not question.get("mention"):
        return question.get("about") or "seller_said"
    return question["slot"]


def _squash(text: str) -> str:
    return _SPACE.sub("", text or "")


def evidence_in_seed(evidence: str | None, seed_sentence: str) -> bool:
    """근거 구절이 seed 문장 안에 있는가(공백 차이는 무시)."""
    squashed = _squash(evidence or "")
    return bool(squashed) and squashed in _squash(seed_sentence)


def tier1_label(question: dict, answer: dict | None, card: dict, policy_slots: set[str]) -> bool:
    slot = question["slot"]
    intent = capture.intent_of(slot)
    if intent == capture.INTENT_PRICE:
        return slot == "buy_now_price"
    if intent == capture.INTENT_POLICY:
        return slot in policy_slots
    if not answer or not answer.get("answerable"):
        return False
    return evidence_in_seed(answer.get("evidence"), card["seed_sentence"])


def build(capture_dir: Path, policy_slots: set[str]) -> tuple[list[dict], list[dict]]:
    summary = capture.collect_summary(capture_dir)
    cards = {c["product_id"]: c for c in capture.load_cards(capture_dir / capture.CARDS_SUBPATH)}
    asked = sorted({int(qid.split(":")[1]) for qid in summary.questions})
    splits = split_products(asked)

    products = [
        {
            "product_id": pid,
            "split": splits[pid],
            "sale_type": cards[pid]["sale_type"],
            "seed_sentence": cards[pid]["seed_sentence"],
        }
        for pid in asked
    ]
    questions = []
    for qid, question in summary.questions.items():
        pid = int(qid.split(":")[1])
        answer = summary.answers.get(qid)
        gold = gold_slot(question)
        tier1 = tier1_label(question, answer, cards[pid], policy_slots)
        numbers = _NUMBER.findall((answer or {}).get("answer") or "") if tier1 else []
        questions.append(
            {
                "id": qid,
                "product_id": pid,
                "split": splits[pid],
                "text": question["text"],
                "style": question["style"],
                "slot": gold,
                "assigned_slot": question["slot"],
                "mention": question.get("mention"),
                "ambiguous": summary.c_slots.get(qid) != gold,
                "tier1": tier1,
                "teacher_numbers": numbers,
            }
        )
    return products, questions


def measure_grounding(capture_dir: Path, seed: int = 0) -> dict[str, int]:
    """교사 답변으로 근거 이탈 검사를 잰다 — 오탐(멀쩡한 답을 거름)과 숫자 변형 검출."""
    summary = capture.collect_summary(capture_dir)
    cards = {c["product_id"]: c for c in capture.load_cards(capture_dir / capture.CARDS_SUBPATH)}
    utterances = {
        int(record["task_id"].split(":")[1]): record.get("seller_utterance") or ""
        for record in capture.read_jsonl(capture_dir / capture.QUESTIONS_FILE)
        if record.get("ok")
    }
    rng = random.Random(seed)
    counts = {"answers": 0, "false_positive": 0, "mutated": 0, "detected": 0}
    for qid, answer in summary.answers.items():
        if not answer.get("answerable") or not answer.get("answer"):
            continue
        pid = int(qid.split(":")[1])
        evidence = f"{cards[pid]['seed_sentence']} {utterances.get(pid, '')}"
        text = answer["answer"]
        counts["answers"] += 1
        if not grounding.is_grounded(text, evidence):
            counts["false_positive"] += 1

        matches = list(_NUMBER.finditer(text))
        if not matches:
            continue
        target = rng.choice(matches)
        known = grounding.extract_numbers(evidence)
        value = float(target.group(0))
        replacement = next(
            str(int(value + delta))
            for delta in (1, 2, 3, 5, 7, 11, 13, 17)
            if str(int(value + delta)) not in known
        )
        mutated = text[: target.start()] + replacement + text[target.end() :]
        counts["mutated"] += 1
        if not grounding.is_grounded(mutated, evidence):
            counts["detected"] += 1
    return counts


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fp:
        for row in rows:
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")


def format_counts(products: list[dict], questions: list[dict]) -> str:
    lines = []
    for split in ("train", "dev", "test"):
        qs = [q for q in questions if q["split"] == split]
        lines.append(
            f"{split}: 상품 {sum(1 for p in products if p['split'] == split)}건, "
            f"질문 {len(qs)}개(모호 {sum(1 for q in qs if q['ambiguous'])}, "
            f"1층 정답 {sum(1 for q in qs if q['tier1'])})"
        )
    tier1 = Counter(q["slot"] for q in questions if q["tier1"])
    lines.append("1층 정답 항목별: " + ", ".join(f"{k} {v}" for k, v in sorted(tier1.items())))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--capture-dir", type=Path, default=capture.DEFAULT_OUT_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--policy-slots", default=",".join(DEFAULT_POLICY_SLOTS))
    parser.add_argument("--measure-grounding", action="store_true")
    args = parser.parse_args(argv)

    if args.measure_grounding:
        counts = measure_grounding(args.capture_dir.expanduser())
        print(
            f"교사 답변 {counts['answers']}개 — 오탐 {counts['false_positive']}개, "
            f"숫자 변형 검출 {counts['detected']}/{counts['mutated']}"
        )
        return 0

    policy_slots = {s for s in args.policy_slots.split(",") if s}
    products, questions = build(args.capture_dir.expanduser(), policy_slots)
    _write_jsonl(args.out_dir / PRODUCTS_FILE, products)
    _write_jsonl(args.out_dir / QUESTIONS_FILE, questions)
    print(format_counts(products, questions))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
