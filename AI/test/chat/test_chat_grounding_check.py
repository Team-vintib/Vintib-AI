"""2층 답변의 근거 이탈 검사(`app/chat/grounding.py`)와 워커 결과 수신 쪽 적용."""

import pytest

from app.chat import grounding
from app.chat.answers import InMemoryAnswerStore
from app.chat.classifier import RuleBasedClassifier
from app.chat.faq import QuestionClusterer, QuestionDetector
from app.chat.service import ChatModerationService
from app.chat.spam import InMemoryStateStore, SpamDetector

SEED = (
    "리바이스 501, 상태등급 A, 소재 Cotton 100%, 실측치수는 총장 62cm, 허벅지단면 31.5cm입니다. "
    "가격은 78000원입니다."
)


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("78,000원", {"78000"}),
        ("7만 8천원", {"78000"}),
        ("7만8천원", {"78000"}),
        ("칠만팔천원", {"78000"}),
        ("삼백칠십만원", {"3700000"}),
        ("만오천원", {"15000"}),
        ("12만 5000원", {"125000"}),
        ("1.5만", {"15000"}),
        ("총장 62cm, 허벅지 31.50cm", {"62", "31.5"}),
        ("면 100%", {"100"}),
        ("이천에서 만났어요 일이 많아", set()),  # 금액이 아닌 한글 수 낱말은 읽지 않는다
        ("숫자가 없는 문장", set()),
    ],
)
def test_extract_numbers(text, numbers):
    assert grounding.extract_numbers(text) == numbers


@pytest.mark.parametrize(
    "answer",
    [
        "가격은 78,000원입니다.",
        "7만 8천원이에요.",
        "칠만팔천원입니다.",
        "총장은 62cm, 허벅지는 31.5cm입니다.",
        "면 100% 소재입니다.",
        "네, 상태가 좋은 편입니다.",  # 숫자가 없는 답은 통과
    ],
)
def test_grounded_answers_pass(answer):
    assert grounding.is_grounded(answer, SEED)


@pytest.mark.parametrize(
    ("answer", "missing"),
    [
        ("가격은 87,000원입니다.", {"87000"}),
        ("8만 7천원이에요.", {"87000"}),
        ("총장은 64cm입니다.", {"64"}),
        ("총장 62cm, 어깨 45cm입니다.", {"45"}),  # 하나만 틀려도 걸린다
        ("면 90%입니다.", {"90"}),
    ],
)
def test_ungrounded_numbers_are_found(answer, missing):
    assert grounding.ungrounded_numbers(answer, SEED) == missing


def _service(**overrides) -> ChatModerationService:
    kwargs = {
        "spam_detector": SpamDetector(InMemoryStateStore()),
        "classifier": RuleBasedClassifier(),
        "question_detector": QuestionDetector(),
        "clusterer": QuestionClusterer(similarity_threshold=0.35),
        "answer_store": InMemoryAnswerStore(),
    }
    kwargs.update(overrides)
    return ChatModerationService(**kwargs)


DOCS = [{"id": 5, "content": SEED}, {"id": 6, "content": "소매 끝에 작은 얼룩이 있습니다."}]
SOURCES = [{"doc_id": "5", "score": 0.82}]


def test_grounded_answer_is_kept():
    assert _service().check_generated_answer("가격은 7만 8천원입니다.", SOURCES, DOCS) == (
        "가격은 7만 8천원입니다."
    )


def test_ungrounded_number_is_replaced_with_the_source_text():
    assert _service().check_generated_answer("가격은 87,000원입니다.", SOURCES, DOCS) == SEED


def test_number_from_a_document_that_is_not_the_source_does_not_count():
    # 62는 5번 문서에만 있다. 출처가 6번이면 근거가 아니다.
    answer = "총장은 62cm입니다."
    sources = [{"doc_id": "6", "score": 0.8}]
    assert _service().check_generated_answer(answer, sources, DOCS) == DOCS[1]["content"]


def test_missing_source_document():
    service = _service()
    gone = [{"doc_id": "99", "score": 0.8}]
    assert service.check_generated_answer("가격은 78,000원입니다.", gone, DOCS) is None  # 확인 불가
    assert service.check_generated_answer("상태가 좋습니다.", gone, DOCS) == "상태가 좋습니다."
    assert service.check_generated_answer("가격은 78,000원입니다.", [], []) is None


def test_check_can_be_turned_off():
    service = _service(grounding_check=False)
    assert service.check_generated_answer("가격은 87,000원입니다.", SOURCES, DOCS) == (
        "가격은 87,000원입니다."
    )
