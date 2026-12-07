"""채팅 에이전트 1층 회귀 게이트 — 0단계 평가셋의 수치가 설계 1.7 기준 안에 있는지 본다.

규칙(`agent_slots.py`)을 고쳤을 때 오답이 늘면 여기서 걸린다. 기준값은 설계 문서에 미리 고정한
것이고, 현재 수치에 맞춰 조인 값이 아니다.

- 오답률 2% 이하
- 답하면 안 되는 질문에 답한 비율 2% 이하
- 응답률(1층 항목별 단순 평균) 50% 이상

2단계(설계 2.10)에서 더한 것:

- 경매 항목 오답률 2% 이하(가짜 경매 상태: 시작 전, 진행 중)
- 가짜 여러 상품 방송에서 다른 상품 질문에 다른 상품 값으로 답한 비율 2% 이하(운영 설정 기준)
"""

import json

import pytest

from app.chat import agent_eval, registry
from app.chat.agent_card import parse_seed
from app.chat.agent_slots import TIER1_SLOTS
from app.chat.eval_dataset import NORMAL, build_set_a, build_set_b, build_set_d

MAX_WRONG_RATE = 0.02
MAX_SHOULD_NOT_RATE = 0.02
MIN_MEAN_RESPONSE_RATE = 0.50


@pytest.fixture(scope="module")
def products():
    return agent_eval.load_products()


def test_evalset_shape(products):
    questions = agent_eval.load_questions()
    assert len(products) == 101
    assert len(questions) == 1212
    assert {q["split"] for q in questions} == set(agent_eval.SPLITS)
    # 같은 상품의 질문이 두 분할에 걸치지 않는다.
    assert all(q["split"] == products[q["product_id"]]["split"] for q in questions)
    # seed 문장은 전부 카드로 읽히고, 상품 필드로도 카드가 만들어진다.
    assert all(parse_seed(pid, p["seed_sentence"]) is not None for pid, p in products.items())
    assert all(agent_eval.product_card(pid, p).product_id == pid for pid, p in products.items())


@pytest.mark.parametrize("split", agent_eval.SPLITS)
def test_tier1_stays_within_the_fixed_criteria(products, split):
    result = agent_eval.evaluate(agent_eval.load_questions(split=split), products)
    report = agent_eval.format_report(split, result)

    assert result.answered > 0, report
    assert result.wrong_rate <= MAX_WRONG_RATE, report
    assert result.should_not_rate <= MAX_SHOULD_NOT_RATE, report
    assert result.mean_response_rate >= MIN_MEAN_RESPONSE_RATE, report


def test_every_tier1_slot_is_exercised(products):
    result = agent_eval.evaluate(agent_eval.load_questions(), products)
    assert all(result.correct_by_slot[slot] > 0 for slot in TIER1_SLOTS)


def test_non_questions_get_no_answer(products):
    pid, product = next(iter(products.items()))
    card = agent_eval.product_card(pid, product)  # 사이즈 표기·색상까지 있는 카드
    mock_file = agent_eval.QUESTIONS_FILE.parent / "mock_comments.json"
    texts = [row["content"] for row in json.loads(mock_file.read_text(encoding="utf-8"))]
    # mock_comments의 질문(배송 기간, 매장 위치)은 1층 항목이 아니다. "M 사이즈 있나요?"는 2단계부터
    # 사이즈 표기 질문이다 — 상품이 한 벌이라 등록된 표기를 말하면 답이 된다(네/아니요는 붙이지 않는다).
    for cases in (build_set_a(), build_set_b(), build_set_d()):
        texts += [case.comment for case in cases if case.expected == NORMAL]
    answered = agent_eval.evaluate_out_of_domain(texts, card)
    assert {answer for _, answer in answered} <= {"등록된 사이즈 표기는 M입니다."}
    assert all("사이즈 있나요" in text for text, _ in answered)


def test_evaluate_counts_wrong_slot_and_should_not_answer():
    products = {1: {"product_id": 1, "seed_sentence": "티셔츠, 소재 면 100%. 가격은 1000원입니다."}}
    base = {"product_id": 1, "style": "standard", "ambiguous": False, "teacher_numbers": []}
    questions = [
        # 맞는 항목으로 답함
        {**base, "id": "a", "text": "소재가 뭔가요?", "slot": "material", "tier1": True},
        # 답이 나갔는데 정답 항목이 다르다 → 오답이자 답하면 안 되는 질문
        {**base, "id": "b", "text": "얼마예요", "slot": "current_bid", "tier1": False},
        # 항목은 맞지만 1층이 답하면 안 되는 질문(근거가 발언에 있다)
        {**base, "id": "c", "text": "소재 뭐예요", "slot": "material", "tier1": False},
        # 답해야 하는데 기권
        {**base, "id": "d", "text": "이 옷감 뭘로 만들었어요", "slot": "material", "tier1": True},
        # 교사 답변의 숫자가 답에 없다 → 값 오답
        {
            **base,
            "id": "e",
            "text": "소재가 뭔가요?",
            "slot": "material",
            "tier1": True,
            "teacher_numbers": ["80"],
        },
    ]
    result = agent_eval.evaluate(questions, products)

    assert result.answered == 4
    assert result.wrong == 2
    assert (result.should_not_answered, result.should_not_total) == (2, 2)
    assert (result.correct_by_slot["material"], result.answerable_by_slot["material"]) == (1, 3)
    assert sorted(f.kind for f in result.failures) == [
        "missed",
        "should_not_answer",
        "wrong_slot",
        "wrong_value",
    ]


@pytest.mark.parametrize("status", ["READY", "RUNNING"])
@pytest.mark.parametrize("split", agent_eval.SPLITS)
def test_auction_answers_stay_within_the_fixed_criteria(products, split, status):
    result = agent_eval.evaluate_auction(agent_eval.load_questions(split=split), products, status)
    report = agent_eval.format_auction_report(split, result)
    assert result.answered > 0, report
    assert result.wrong_rate <= MAX_WRONG_RATE, report


def test_multi_product_lives_do_not_answer_with_another_products_value(products):
    result = agent_eval.evaluate_multi_product(
        agent_eval.load_questions(),
        products,
        require_name=registry.AGENT_MULTI_PRODUCT_REQUIRE_NAME,
    )
    report = agent_eval.format_multi_report("all", result)
    assert result.answered_other > 0, report  # 이름으로 다른 상품을 가리킨 질문에는 답한다
    assert result.wrong_product_rate <= MAX_WRONG_RATE, report


# -- 하자(CH042 2.18.3) -----------------------------------------------------------


@pytest.mark.parametrize("split", agent_eval.SPLITS)
def test_defect_answers_stay_within_the_fixed_criteria(products, split):
    # 학습·조정 묶음은 오답 0, 시험 묶음은 2% 이하일 때만 하자 답변을 켠다(2.18.3).
    result = agent_eval.evaluate_defect(
        agent_eval.load_questions(split=split), products, agent_eval.load_defect_labels()
    )
    assert result.answered > 0
    if split == "test":
        assert result.wrong_rate <= MAX_WRONG_RATE, agent_eval.format_defect_report(split, result)
    else:
        assert result.wrong == 0, agent_eval.format_defect_report(split, result)


def test_defect_labels_cover_every_condition_question(products):
    labels = agent_eval.load_defect_labels()
    condition = {q["id"] for q in agent_eval.load_questions() if q["slot"] == "condition"}
    assert condition <= set(labels)


def test_defect_answers_are_enabled_only_because_the_gate_passes():
    assert registry.AGENT_DEFECT_ANSWER_ENABLED is True
