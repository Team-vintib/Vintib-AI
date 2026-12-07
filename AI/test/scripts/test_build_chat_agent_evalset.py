"""채팅 에이전트 평가셋 만들기 스크립트(`scripts/build_chat_agent_evalset.py`) — 라벨 규칙과 분할."""

import json
import os
import sys
from collections import Counter

_AI_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SCRIPTS = os.path.join(_AI_ROOT, "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import build_chat_agent_evalset as builder  # noqa: E402

SEED = "티셔츠, 상태등급 A, 소재 Cotton 100%. 가격은 1000원입니다."
CARD = {
    "product_id": 1,
    "origin": "seed_product:1",
    "title": "티셔츠",
    "sale_type": "DIRECT_SALE",
    "seed_sentence": SEED,
}
POLICY = {"payment", "refund"}


def test_split_is_by_product_and_reproducible():
    ids = list(range(1, 102))
    first = builder.split_products(ids)
    assert first == builder.split_products(list(reversed(ids)))
    assert Counter(first.values()) == {"train": 60, "dev": 20, "test": 21}


def test_gold_slot_for_seller_questions():
    mention = {"slot": "seller_said", "mention": True, "about": "material"}
    plain = {"slot": "seller_said", "mention": False, "about": "material"}
    assert builder.gold_slot(mention) == "seller_said"  # "아까 ~라고 하셨나요"
    assert builder.gold_slot(plain) == "material"  # 문장으로는 발언 질문인지 알 수 없다
    assert builder.gold_slot({"slot": "color", "mention": None, "about": None}) == "color"


def test_evidence_in_seed_ignores_spacing():
    assert builder.evidence_in_seed("소재 Cotton 100%", SEED)
    assert builder.evidence_in_seed("소재  Cotton100%", SEED)
    assert not builder.evidence_in_seed("원단이 톡톡합니다", SEED)
    assert not builder.evidence_in_seed(None, SEED)
    assert not builder.evidence_in_seed("", SEED)


def test_tier1_label_for_spec_questions_needs_seed_evidence():
    question = {"slot": "material"}
    in_seed = {"answerable": True, "evidence": "소재 Cotton 100%"}
    in_talk = {"answerable": True, "evidence": "원단이 톡톡합니다"}
    assert builder.tier1_label(question, in_seed, CARD, POLICY) is True
    assert builder.tier1_label(question, in_talk, CARD, POLICY) is False  # 2층 몫
    assert builder.tier1_label(question, {"answerable": False}, CARD, POLICY) is False
    assert builder.tier1_label(question, None, CARD, POLICY) is False


def test_tier1_label_for_price_and_policy_is_by_rule():
    def label(slot: str) -> bool:
        return builder.tier1_label({"slot": slot}, None, CARD, POLICY)

    assert label("buy_now_price") is True
    assert [label(s) for s in ("current_bid", "time_left", "bid_method", "negotiation")] == [
        False,
        False,
        False,
        False,
    ]
    assert label("payment") is True and label("refund") is True
    assert label("shipping") is False  # 정책 문서에 문장이 없다


def _write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")


def test_build_writes_labels_without_teacher_text(tmp_path):
    capture_dir = tmp_path / "capture"
    _write_jsonl(capture_dir / builder.capture.CARDS_SUBPATH, [CARD])
    questions = [
        {"id": "q:1:1", "text": "면 100 맞죠?", "slot": "material", "style": "standard"},
        {"id": "q:1:2", "text": "얼마예요", "slot": "buy_now_price", "style": "abbrev"},
        {
            "id": "q:1:3",
            "text": "원단 톡톡한가요",
            "slot": "seller_said",
            "style": "typo",
            "mention": False,
            "about": "material",
        },
    ]
    _write_jsonl(
        capture_dir / builder.capture.QUESTIONS_FILE,
        [
            {
                "phase": "A",
                "task_id": "seed_product:1",
                "ok": True,
                "seller_utterance": "원단이 톡톡합니다.",
                "questions": questions,
            }
        ],
    )
    _write_jsonl(
        capture_dir / builder.capture.TEACHER_FILE,
        [
            {
                "phase": "B",
                "task_id": "seed_product:1",
                "ok": True,
                "answers": {
                    "q:1:1": {
                        "answerable": True,
                        "evidence": "소재 Cotton 100%",
                        "answer": "네, Cotton 100%입니다.",
                    },
                    "q:1:3": {
                        "answerable": True,
                        "evidence": "원단이 톡톡합니다",
                        "answer": "네, 톡톡합니다.",
                    },
                },
            }
        ],
    )
    _write_jsonl(
        capture_dir / builder.capture.RELABEL_FILE,
        [
            {
                "phase": "C",
                "task_id": "c:1",
                "ok": True,
                "labels": {"q:1:1": "material", "q:1:2": "current_bid", "q:1:3": "material"},
            }
        ],
    )

    out_dir = tmp_path / "out"
    assert builder.main(["--capture-dir", str(capture_dir), "--out-dir", str(out_dir)]) == 0

    products = [json.loads(line) for line in (out_dir / builder.PRODUCTS_FILE).open()]
    rows = {row["id"]: row for row in map(json.loads, (out_dir / builder.QUESTIONS_FILE).open())}
    assert products == [
        {
            "product_id": 1,
            "split": "train",
            "sale_type": "DIRECT_SALE",
            "seed_sentence": SEED,
            "fields": {"product_id": 1, "title": "티셔츠", "sale_type": "DIRECT_SALE"},
        }
    ]
    assert rows["q:1:1"]["tier1"] is True and rows["q:1:1"]["teacher_numbers"] == ["100"]
    assert rows["q:1:2"]["ambiguous"] is True  # A는 buy_now_price, C는 current_bid
    assert rows["q:1:3"]["slot"] == "material" and rows["q:1:3"]["assigned_slot"] == "seller_said"
    assert rows["q:1:3"]["tier1"] is False and rows["q:1:3"]["teacher_numbers"] == []
    # 교사 답변 문장과 근거 구절은 정리본에 싣지 않는다.
    assert all("answer" not in row and "evidence" not in row for row in rows.values())

    # 근거 이탈 검사 측정: 교사 답변 2개는 통과하고, 숫자가 있는 1개의 변형은 걸린다.
    assert builder.measure_grounding(capture_dir) == {
        "answers": 2,
        "false_positive": 0,
        "mutated": 1,
        "detected": 1,
    }


def test_stage2_labels():
    labels = {"size_color": {"q:1:1": True, "q:1:2": True}, "bid_unit": {"q:1:5": True}}
    card = {**CARD, "size_label": "M", "color": None, "description": "교환 불가"}
    # 사이즈·색상은 사람 라벨이 참이고 카드에 값이 있을 때만 참이다(교사 라벨은 쓰지 않는다).
    assert builder.stage2_tier1("q:1:1", "size_label", False, card, labels) is True
    assert builder.stage2_tier1("q:1:2", "color", True, card, labels) is False  # 색상 값 없음
    assert builder.stage2_tier1("q:1:3", "size_label", True, card, labels) is False
    # 설명에 판매자 조건이 있으면 환불은 1층 정답이 아니다.
    assert builder.stage2_tier1("q:1:4", "refund", True, card, labels) is False
    assert builder.stage2_tier1("q:1:4", "payment", True, card, labels) is True

    auction = {**CARD, "sale_type": "AUCTION"}
    assert builder.auction_label("q:1:5", "bid_method", auction, labels) == "unit"
    assert builder.auction_label("q:1:6", "bid_method", auction, labels) is None
    assert builder.auction_label("q:1:7", "current_bid", auction, labels) == "dynamic"
    assert builder.auction_label("q:1:7", "current_bid", CARD, labels) is None  # 정찰제
