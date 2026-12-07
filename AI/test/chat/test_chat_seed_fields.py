"""필드 seed 수신과 상품 카드(CH042 2.2, 2.15). postgres-vector에는 붙지 않는다 — 저장 함수를 바꿔 끼운다."""

import pytest
from pydantic import ValidationError

from app.chat import agent_eval, rag_store
from app.chat.agent import Tier1Agent, decide
from app.chat.agent_card import build_seed_sentence, card_from_fields, parse_seed
from app.chat.agent_tools import color_name
from app.chat.answers import InMemoryAnswerStore
from app.chat.classifier import RuleBasedClassifier
from app.chat.faq import QuestionClusterer, QuestionDetector
from app.chat.schemas import SeedDocumentRequest
from app.chat.service import ChatModerationService
from app.chat.spam import InMemoryStateStore, SpamDetector

FIELDS = {
    "product_id": 101,
    "title": "리바이스 501",
    "brand": "Levi's",
    "condition_grade": "A",
    "material": "Cotton 100%",
    "measurements": {"총장": 102, "허리단면": 40.5},
    "price": 78000,
    "sale_type": "DIRECT_SALE",
    "size_label": "FREE",
    "color": "navy",
    "description": "교환·환불 불가합니다.",
}


def test_sentence_has_the_be_format():
    assert build_seed_sentence(FIELDS) == (
        "리바이스 501 (Levi's), 상태등급 A, 소재 Cotton 100%, 실측치수는 총장 102cm, "
        "허리단면 40.5cm입니다. 가격은 78000원입니다."
    )
    assert build_seed_sentence({"title": "카고 팬츠"}) == "카고 팬츠. 가격은 경매로 진행됩니다."


def test_sentence_matches_every_captured_seed():
    # 0단계 수집 카드의 seed 문장은 BE 형식으로 만든 것이다. 필드에서 다시 만들어도 같아야 한다.
    for product in agent_eval.load_products().values():
        assert build_seed_sentence(product["fields"]) == product["seed_sentence"]


def test_card_from_fields():
    card = card_from_fields(9, FIELDS)
    assert card is not None
    assert (card.product_id, card.size_label, card.color, card.price) == (
        101,
        "FREE",
        "navy",
        78000,
    )
    assert card.measurements == {"총장": "102", "허리단면": "40.5"}
    assert card.source == build_seed_sentence(FIELDS)
    assert parse_seed(9, card.source) is not None  # 문장 파서로도 읽힌다
    assert card_from_fields(9, {"product_id": 1}) is None  # 제목 없음


def test_size_and_color_answers():
    card = card_from_fields(9, FIELDS)
    assert decide("사이즈 뭐예요?", [card]).answer == "등록된 사이즈 표기는 Free입니다."
    assert decide("색상 뭐예요?", [card]).answer == "등록된 색상은 네이비입니다."
    assert color_name("BLACK") == color_name("black") == "검정"
    assert color_name("민트") == "민트"  # 표에 없는 값은 그대로


def test_missing_values_abstain():
    card = card_from_fields(9, {"product_id": 1, "title": "티셔츠"})
    assert decide("사이즈 뭐예요?", [card]) is None
    assert decide("색상 뭐예요?", [card]) is None
    # 하자 요약이 없으면 "하자 없음"으로 답하지 않는다.
    assert decide("하자 있나요?", [card], defect=True) is None


def test_defect_answer_only_when_enabled():
    card = card_from_fields(9, {**FIELDS, "defect_summary": "소매 끝 얼룩"})
    assert decide("하자 있나요?", [card]) is None
    found = decide("하자 있나요?", [card], defect=True)
    assert found is not None and found.answer == "판매자가 등록한 하자는 '소매 끝 얼룩'입니다."


@pytest.mark.parametrize(
    "question", ["하자 있나요", "오염 있어요?", "A급이면 하자 없죠?", "목 늘어남 있나요"]
)
def test_defect_questions_get_the_registered_defects(question):
    card = card_from_fields(9, {**FIELDS, "defect_summary": "밑단 오염, 우측 소매 실밥 풀림"})
    found = decide(question, [card], defect=True)
    assert found is not None
    assert found.answer == "판매자가 등록한 하자는 '밑단 오염, 우측 소매 실밥 풀림'입니다."


@pytest.mark.parametrize("summary", ["없음", "하자 없음", "X", "-", "없습니다.", "없음, 해당 없음"])
def test_defect_written_as_none_abstains(summary):
    card = card_from_fields(9, {**FIELDS, "defect_summary": summary})
    assert decide("하자 있나요?", [card], defect=True) is None


def test_none_entries_are_dropped_from_the_defects():
    card = card_from_fields(9, {**FIELDS, "defect_summary": "없음, 밑단 오염"})
    assert (
        decide("하자 있나요?", [card], defect=True).answer
        == "판매자가 등록한 하자는 '밑단 오염'입니다."
    )


def test_too_long_defects_abstain():
    card = card_from_fields(9, {**FIELDS, "defect_summary": "가" * 121})
    assert decide("하자 있나요?", [card], defect=True) is None


def test_seller_condition_in_the_description_overrides_the_refund_policy():
    with_condition = card_from_fields(9, FIELDS)
    without = card_from_fields(9, {**FIELDS, "description": "새상품급입니다."})
    assert decide("환불 돼요?", [with_condition]) is None
    assert decide("환불 돼요?", [without]) is not None
    assert decide("결제 어떻게 해요?", [with_condition]) is not None  # 다른 정책 항목은 그대로
    # 상품이 가려지지 않으면 편성 상품 어느 하나에라도 조건이 있을 때 기권한다.
    other = card_from_fields(
        10, {**FIELDS, "product_id": 102, "title": "스투시", "description": None}
    )
    assert decide("환불 돼요?", [with_condition, other]) is None
    assert decide("환불 돼요?", [with_condition, other], current_product_id=102) is not None


def test_agent_reads_field_rows_and_sentence_rows():
    sentence = "티셔츠, 상태등급 B. 가격은 1000원입니다."
    rows = [(1, build_seed_sentence(FIELDS), FIELDS), (2, sentence, None), (3, sentence)]
    cards = Tier1Agent(lambda live: rows, cooldown_seconds=300, max_per_minute=6).cards_for(1)
    assert [c.product_id for c in cards] == [101, None, None]


# --- 요청 스키마 ------------------------------------------------------------------


def test_request_needs_content_or_product():
    with pytest.raises(ValidationError):
        SeedDocumentRequest()
    assert SeedDocumentRequest(content="문장").product_fields() is None
    request = SeedDocumentRequest(**FIELDS, content="무시되는 문장")
    fields = request.product_fields()
    assert fields["product_id"] == 101 and "content" not in fields
    assert fields["measurements"] == {"총장": 102.0, "허리단면": 40.5}


def test_long_description_is_cut():
    request = SeedDocumentRequest(product_id=1, title="t", description="가" * 1500)
    assert len(request.description) == 1000


# --- 서비스 ----------------------------------------------------------------------


@pytest.fixture
def store(monkeypatch):
    calls: dict[str, list] = {"replace": [], "save": [], "delete_product": [], "delete_live": []}
    monkeypatch.setattr(
        rag_store,
        "replace_product_documents",
        lambda *a, **k: calls["replace"].append((a, k)) or 1,
    )
    monkeypatch.setattr(
        rag_store, "save_document", lambda *a, **k: calls["save"].append((a, k)) or 1
    )
    monkeypatch.setattr(
        rag_store,
        "delete_product_documents",
        lambda *a: calls["delete_product"].append(a) or 2,
    )
    monkeypatch.setattr(
        rag_store, "delete_for_live", lambda live_id: calls["delete_live"].append(live_id) or 0
    )
    return calls


def _service(agent=None) -> ChatModerationService:
    return ChatModerationService(
        spam_detector=SpamDetector(InMemoryStateStore()),
        classifier=RuleBasedClassifier(),
        question_detector=QuestionDetector(),
        clusterer=QuestionClusterer(similarity_threshold=0.35),
        answer_store=InMemoryAnswerStore(),
        agent=agent,
    )


def test_field_seed_replaces_the_product_documents(store):
    _service().seed_document(12, SeedDocumentRequest(**FIELDS))
    args, kwargs = store["replace"][0]
    assert args[:3] == (12, 101, build_seed_sentence(FIELDS))
    assert args[3]["size_label"] == "FREE"
    assert kwargs["description"] == FIELDS["description"]
    assert store["save"] == []


def test_sentence_seed_is_stored_as_before(store):
    _service().seed_document(12, "티셔츠. 가격은 1000원입니다.")
    assert store["save"][0][1] == {"source_type": "seed", "content": "티셔츠. 가격은 1000원입니다."}
    assert store["replace"] == []


def test_remove_product_refreshes_the_cards(store):
    rows = [(1, build_seed_sentence(FIELDS), FIELDS)]
    tier1 = Tier1Agent(lambda live: list(rows), cooldown_seconds=300, max_per_minute=6)
    service = _service(tier1)
    assert len(tier1.cards_for(12)) == 1
    rows.clear()
    assert service.remove_product(12, 101) == 2
    assert store["delete_product"] == [(12, 101)]
    assert tier1.cards_for(12) == []  # 캐시가 비워졌다


def test_routes(store, monkeypatch):
    from fastapi.testclient import TestClient

    from app.chat import service as service_module
    from app.main import app

    monkeypatch.setattr(service_module, "get_chat_service", lambda: _service())
    app.dependency_overrides[service_module.get_chat_service] = lambda: _service()
    try:
        client = TestClient(app)
        assert client.post("/chat/lives/12/documents", json={}).status_code == 422
        assert client.post("/chat/lives/12/documents", json=FIELDS).status_code == 204
        assert client.delete("/chat/lives/12/products/101").status_code == 204
    finally:
        app.dependency_overrides.clear()
    assert store["delete_product"] == [(12, 101)]
