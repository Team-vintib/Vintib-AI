"""채팅 에이전트 1층이 판정 서비스에 붙는 방식(`app/chat/service.py`, CH042 1단계).

1층은 기존 흐름에 더하기만 한다. 1층이 기권하면 CH042 이전과 똑같이 동작해야 한다.
Redis와 postgres-vector에는 붙지 않는다 — 큐는 `_FakeRedis`, seed 문서는 목록으로 대신한다.
"""

import json
from datetime import UTC, datetime

import pytest

from app.chat import rag_store, registry
from app.chat import service as chat_service_module
from app.chat.agent import Tier1Agent, ticket_for
from app.chat.answers import InMemoryAnswerStore
from app.chat.classifier import RuleBasedClassifier
from app.chat.faq import QuestionClusterer, QuestionDetector
from app.chat.schemas import ModerateRequest, Verdict
from app.chat.service import ChatModerationService
from app.chat.spam import InMemoryStateStore, SpamDetector
from app.gateway import router as gateway_router
from app.gateway.schemas import Job

LIVE = 12
SEED = (
    "메종키츠네 폭스 티셔츠 (Maison Kitsune), 상태등급 A, 소재 Cotton 100%, "
    "실측치수는 총장 62cm, 어깨너비 47cm입니다. 가격은 80000원입니다."
)


class _FakeRedis:
    def __init__(self) -> None:
        self.pushed: list[tuple[str, str]] = []

    def rpush(self, key: str, value: str) -> int:
        self.pushed.append((key, value))
        return len(self.pushed)

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        return True


@pytest.fixture
def fake_redis(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(gateway_router, "r", fake)
    return fake


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _service(
    seeds, *, clock=None, agent=True, decision_log=None, **agent_overrides
) -> ChatModerationService:
    clock = clock or _Clock()
    agent_kwargs = {"cooldown_seconds": 300.0, "max_per_minute": 6, "clock": clock}
    agent_kwargs.update(agent_overrides)
    tier1 = Tier1Agent(lambda live_id: list(seeds), **agent_kwargs) if agent else None
    return ChatModerationService(
        spam_detector=SpamDetector(InMemoryStateStore()),
        classifier=RuleBasedClassifier(),
        question_detector=QuestionDetector(),
        clusterer=QuestionClusterer(
            similarity_threshold=registry.embedder_config()["cluster_similarity"]
        ),
        answer_store=InMemoryAnswerStore(),
        agent=tier1,
        decision_log=decision_log,
        clock=clock,
    )


def _send(service: ChatModerationService, content: str, *, user_id: int = 1, live_id: int = LIVE):
    request = ModerateRequest(live_id=live_id, message_id=1, user_id=user_id, content=content)
    response, deferred = service.moderate(request)
    if deferred is not None:
        deferred()  # 라우터의 BackgroundTasks를 흉내 낸다
    return response


def _answers(service: ChatModerationService, live_id: int = LIVE) -> list[str]:
    return [a.answer for a in service.list_answers(live_id).answers]


def _stub_rag_docs(monkeypatch, docs: list[tuple[int, str]]) -> None:
    rows = [
        rag_store.RagDocument(id=i, live_id=LIVE, content=c, created_at=datetime.now(UTC))
        for i, c in docs
    ]
    monkeypatch.setattr(rag_store, "fetch_documents", lambda *a, **k: rows)


def test_single_question_is_answered_without_waiting_for_a_repeat(fake_redis):
    service = _service([(1, SEED)])
    response = _send(service, "총장 몇이에요?")

    assert response.verdict is Verdict.normal  # 판정은 그대로다. 답변은 답변 저장소로 나간다
    saved = service.list_answers(LIVE).answers
    assert [a.answer for a in saved] == ["등록된 실측치수는 총장 62cm입니다."]
    assert saved[0].cluster_size == 1
    assert saved[0].grounded is True
    assert saved[0].question == "총장 몇이에요?"
    assert saved[0].sources[0].doc_id == "1"
    assert saved[0].ticket.startswith("agent-")
    assert fake_redis.pushed == []  # 워커를 부르지 않는다


def test_policy_answer_has_a_policy_source(fake_redis):
    service = _service([])
    _send(service, "환불 돼요?")
    saved = service.list_answers(LIVE).answers
    assert len(saved) == 1
    assert saved[0].sources[0].doc_id == "policy:refund"


def test_blocked_messages_are_not_answered(fake_redis):
    service = _service([(1, SEED)])
    response = _send(service, "미친놈아 총장 몇이에요?")
    assert response.verdict is Verdict.abusive
    assert _answers(service) == []


def test_same_question_again_is_neither_answered_twice_nor_sent_to_the_worker(
    fake_redis, monkeypatch
):
    _stub_rag_docs(monkeypatch, [(1, SEED)])
    service = _service([(1, SEED)])

    _send(service, "총장 몇이에요?", user_id=1)
    first = service.list_answers(LIVE).answers[0]
    # 같은 질문이 또 오면 묶음은 2건이 되지만, 방금 1층이 답했으므로 워커로 보내지 않는다.
    response = _send(service, "총장 몇이에요?", user_id=2)

    assert response.verdict is Verdict.repeated_question
    assert fake_redis.pushed == []
    assert service.list_answers(LIVE).answers == [first]


def test_answer_is_given_again_after_the_cooldown(fake_redis):
    clock = _Clock()
    service = _service([(1, SEED)], clock=clock)

    _send(service, "총장 몇이에요?", user_id=1)
    first = service.list_answers(LIVE).answers[0]
    clock.now += 300.0
    _send(service, "총장 몇이에요?", user_id=2)

    again = service.list_answers(LIVE).answers
    assert len(again) == 1  # 같은 티켓을 덮어쓴다
    assert again[0].ticket == first.ticket
    assert again[0].created_at > first.created_at  # BE 폴링(since)이 다시 가져간다


def test_per_minute_cap(fake_redis):
    service = _service([(1, SEED)], max_per_minute=2)
    _send(service, "총장 몇이에요?", user_id=1)
    _send(service, "소재가 뭔가요?", user_id=2)
    _send(service, "가격 알려주세요", user_id=3)
    assert len(_answers(service)) == 2


def test_abstention_falls_back_to_the_existing_flow(fake_redis, monkeypatch):
    # 카드에 없는 부위를 묻는다 — 1층은 기권하고, 2건이 모이면 지금처럼 워커로 간다.
    _stub_rag_docs(monkeypatch, [(1, SEED)])
    service = _service([(1, SEED)])

    first = _send(service, "허벅지 단면 몇이에요?", user_id=1)
    assert first.verdict is Verdict.normal
    assert fake_redis.pushed == []

    second = _send(service, "허벅지 단면 몇이에요?", user_id=2)
    assert second.verdict is Verdict.repeated_question
    assert _answers(service) == []
    key, raw = fake_redis.pushed[-1]
    assert key == "queue:chat_rag"
    assert Job(**json.loads(raw)).payload["ticket"] == second.answer_ticket


def test_seed_read_failure_falls_back_instead_of_breaking(fake_redis, monkeypatch):
    _stub_rag_docs(monkeypatch, [(1, SEED)])

    def broken(live_id: int):
        raise RuntimeError("db down")

    service = _service([(1, SEED)])
    service._agent = Tier1Agent(broken, cooldown_seconds=300.0, max_per_minute=6)

    _send(service, "총장 몇이에요?", user_id=1)
    _send(service, "총장 몇이에요?", user_id=2)  # 예외가 새어 나오지 않는다

    assert _answers(service) == []
    assert fake_redis.pushed[-1][0] == "queue:chat_rag"  # 기존 흐름으로 넘어갔다


def test_without_the_agent_nothing_changes(fake_redis):
    service = _service([(1, SEED)], agent=False)
    response = _send(service, "총장 몇이에요?")
    assert response.verdict is Verdict.normal
    assert _answers(service) == []


def test_seeding_a_product_refreshes_the_cards(fake_redis, monkeypatch):
    seeds: list[tuple[int, str]] = []
    monkeypatch.setattr(
        rag_store,
        "save_document",
        lambda live_id, source_type, content, embedding=None: seeds.append((1, content)) or 1,
    )
    service = _service(seeds)

    _send(service, "총장 몇이에요?", user_id=1)  # 아직 상품이 없다 — 빈 카드가 캐시된다
    assert _answers(service) == []

    service.seed_document(LIVE, SEED)
    _send(service, "총장 몇이에요?", user_id=2)
    assert _answers(service) == ["등록된 실측치수는 총장 62cm입니다."]


def test_ending_the_live_clears_agent_state(fake_redis):
    service = _service([(1, SEED)])
    _send(service, "총장 몇이에요?", user_id=1)
    service.clear_live_state(LIVE)
    assert _answers(service) == []

    _send(service, "총장 몇이에요?", user_id=2)  # 재답변 대기도 지워졌다
    assert len(_answers(service)) == 1


def test_lives_are_isolated(fake_redis):
    service = _service([(1, SEED)])
    _send(service, "총장 몇이에요?", live_id=12)
    _send(service, "총장 몇이에요?", live_id=13)
    assert len(_answers(service, 12)) == 1
    assert len(_answers(service, 13)) == 1
    assert ticket_for(12, "1|measurement|총장") != ticket_for(13, "1|measurement|총장")


# --- 워커 결과 수신: 근거 이탈 검사 ---------------------------------------


def _ingest(monkeypatch, service: ChatModerationService, answer: str, docs: list[dict]):
    monkeypatch.setattr(chat_service_module, "get_chat_service", lambda: service)
    job = Job(
        job_id="j1",
        type="chat_rag",
        created_at=datetime.now(UTC).isoformat(),
        payload={
            "ticket": "t1",
            "live_id": LIVE,
            "question": "가격이 얼마예요?",
            "cluster_size": 2,
            "docs": docs,
        },
    )
    gateway_router._ingest_chat_rag_result(
        job,
        {
            "grounded": True,
            "answer": answer,
            "grounding_score": 0.8,
            "sources": [{"doc_id": "1", "score": 0.8}],
        },
    )


def test_worker_answer_with_a_wrong_number_is_replaced_by_the_source(monkeypatch):
    service = _service([])
    _ingest(monkeypatch, service, "가격은 90,000원입니다.", [{"id": 1, "content": SEED}])
    assert _answers(service) == [SEED]


def test_worker_answer_with_grounded_numbers_is_kept(monkeypatch):
    service = _service([])
    _ingest(monkeypatch, service, "가격은 8만원입니다.", [{"id": 1, "content": SEED}])
    assert _answers(service) == ["가격은 8만원입니다."]


def test_worker_answer_that_cannot_be_checked_is_dropped(monkeypatch):
    service = _service([])
    _ingest(monkeypatch, service, "가격은 8만원입니다.", [])
    assert _answers(service) == []


# --- 2단계: 소개 중인 상품, 묶음 키, 후보 문서 (설계 2.3, 2.7) ----------------------

FIELDS_A = {"product_id": 101, "title": "리바이스 501", "size_label": "32", "price": 78000}
FIELDS_B = {"product_id": 102, "title": "스투시 후드", "size_label": "L", "price": 99000}


def _field_rows():
    from app.chat.agent_card import build_seed_sentence

    return [
        (1, build_seed_sentence(FIELDS_A), FIELDS_A),
        (2, build_seed_sentence(FIELDS_B), FIELDS_B),
    ]


def _send_with_product(service, content, product_id, *, user_id=1, message_id=1):
    request = ModerateRequest(
        live_id=LIVE,
        message_id=message_id,
        user_id=user_id,
        content=content,
        current_product_id=product_id,
    )
    response, deferred = service.moderate(request)
    if deferred is not None:
        deferred()
    return response


def test_current_product_is_used_when_names_are_not_required(fake_redis):
    service = _service(_field_rows(), require_name=False)
    _send_with_product(service, "사이즈 뭐예요?", 102)
    assert _answers(service) == ["[스투시 후드] 등록된 사이즈 표기는 L입니다."]


def test_multi_product_live_needs_a_name_by_default(fake_redis):
    service = _service(_field_rows(), require_name=registry.AGENT_MULTI_PRODUCT_REQUIRE_NAME)
    _send_with_product(service, "사이즈 뭐예요?", 102, user_id=1)
    assert _answers(service) == []
    _send_with_product(service, "스투시 사이즈 뭐예요?", 101, user_id=2)
    assert _answers(service) == ["[스투시 후드] 등록된 사이즈 표기는 L입니다."]


def test_questions_are_grouped_per_current_product(fake_redis, monkeypatch):
    _stub_rag_docs(monkeypatch, [(1, SEED)])
    service = _service([], agent=False)
    _send_with_product(service, "배송 언제 와요?", 101, user_id=1)
    second = _send_with_product(service, "배송 언제 와요?", 102, user_id=2)
    assert second.verdict is Verdict.normal  # 다른 상품 때의 같은 질문은 묶이지 않는다
    third = _send_with_product(service, "배송 언제 와요?", 102, user_id=3)
    assert third.verdict is Verdict.repeated_question
    assert "_p102_" in third.answer_ticket


def test_worker_candidates_are_narrowed_to_the_product(fake_redis, monkeypatch):
    rows = [
        rag_store.RagDocument(
            id=i, live_id=LIVE, content=c, created_at=datetime.now(UTC), product_id=p
        )
        for i, c, p in [(1, "리바이스 문서", 101), (2, "스투시 문서", 102), (3, "전사문", None)]
    ]
    monkeypatch.setattr(rag_store, "fetch_documents", lambda *a, **k: rows)
    service = _service([], agent=False)
    _send_with_product(service, "배송 언제 와요?", 102, user_id=1)
    _send_with_product(service, "배송 언제 와요?", 102, user_id=2)
    docs = Job(**json.loads(fake_redis.pushed[-1][1])).payload["docs"]
    assert [d["id"] for d in docs] == [2, 3]

    # 소개 중인 상품을 모르고 상품도 가려지지 않으면 방송 전체 문서를 싣는다.
    _send(service, "포장 어떻게 해요?", user_id=3)
    _send(service, "포장 어떻게 해요?", user_id=4)
    docs = Job(**json.loads(fake_redis.pushed[-1][1])).payload["docs"]
    assert [d["id"] for d in docs] == [1, 2, 3]


# --- 상품 전환 직후에만 이름 요구 (설계 2.17) ------------------------------------


def test_name_is_required_only_right_after_the_product_switch(fake_redis):
    clock = _Clock()
    service = _service(_field_rows(), clock=clock, require_name=False, switch_grace_seconds=60.0)

    _send_with_product(service, "사이즈 뭐예요?", 101, user_id=1)
    assert _answers(service) == []  # 처음 본 방송은 방금 바뀐 것으로 본다

    clock.now += 60.0
    _send_with_product(service, "사이즈 뭐예요?", 101, user_id=2)
    assert _answers(service) == ["[리바이스 501] 등록된 사이즈 표기는 32입니다."]

    # 상품을 넘긴 직후: 이름 없는 질문은 기권(앞 상품을 묻는 것일 수 있다), 이름 있는 질문은 답한다.
    clock.now += 1.0
    _send_with_product(service, "사이즈 뭐예요?", 102, user_id=3)
    assert len(_answers(service)) == 1
    _send_with_product(service, "리바이스 색상 알려주세요?", 102, user_id=4)
    assert len(_answers(service)) == 1  # 색상 값이 없어 기권
    _send_with_product(service, "리바이스 가격 알려주세요", 102, user_id=5)
    assert "[리바이스 501] 등록된 가격은 78,000원입니다." in _answers(service)

    clock.now += 60.0
    _send_with_product(service, "사이즈 뭐예요?", 102, user_id=6)
    assert "[스투시 후드] 등록된 사이즈 표기는 L입니다." in _answers(service)


def test_grace_is_ignored_while_names_are_always_required():
    tier1 = Tier1Agent(lambda live: [], cooldown_seconds=300, max_per_minute=6, clock=_Clock())
    assert tier1.requires_name(LIVE) is False  # 둘 다 꺼져 있으면 바로 소개 중인 상품으로 답한다
    strict = Tier1Agent(
        lambda live: [],
        cooldown_seconds=300,
        max_per_minute=6,
        require_name=True,
        switch_grace_seconds=60.0,
    )
    strict.note_current_product(LIVE, 101)
    assert strict.requires_name(LIVE) is True


def test_single_product_live_is_not_affected_by_the_switch(fake_redis):
    clock = _Clock()
    service = _service([(1, SEED)], clock=clock, require_name=False, switch_grace_seconds=60.0)
    _send_with_product(service, "총장 몇이에요?", None)
    assert _answers(service) == ["등록된 실측치수는 총장 62cm입니다."]


# -- 판정 기록(CH042 2.18.1) ------------------------------------------------------


class _Log:
    """큐 없이 받은 기록만 모은다."""

    def __init__(self, fail: bool = False) -> None:
        self.records = []
        self.fail = fail

    def record(self, record) -> None:
        if self.fail:
            raise RuntimeError("queue broken")
        self.records.append(record)


def test_decisions_are_recorded_with_the_live_state(fake_redis):
    clock = _Clock()
    log = _Log()
    service = _service(_field_rows(), clock=clock, decision_log=log, require_name=True)

    _send_with_product(service, "사이즈 뭐예요?", 101, user_id=1, message_id=7)
    clock.now += 30
    _send_with_product(service, "사이즈 뭐예요?", 102, user_id=2, message_id=8)
    clock.now += 5
    _send_with_product(service, "스투시 사이즈 뭐예요?", 102, user_id=3, message_id=9)

    first, second, third = log.records
    # 게이트웨이가 처음 보는 방송이라 실제 전환 시각을 모른다.
    assert first.seconds_since_switch is None
    assert first.products == {"101": "리바이스 501", "102": "스투시 후드"}
    assert (first.live_id, first.message_id, first.slot) == (LIVE, 7, "size_label")
    assert (first.current_product_id, first.product_count) == (101, 2)
    assert (first.named_product_id, first.outcome, first.answered_product_id) == (
        None,
        "ABSTAINED",
        None,
    )
    assert second.seconds_since_switch == 0.0  # 101 → 102로 막 바뀌었다
    assert second.outcome == "ABSTAINED"
    assert third.seconds_since_switch == 5.0
    assert third.named_product_id == 102
    assert (third.outcome, third.answered_product_id, third.source_id) == ("ANSWERED", 102, "2")
    assert third.content == "스투시 사이즈 뭐예요?"


def test_suppressed_and_policy_decisions_are_recorded(fake_redis):
    log = _Log()
    service = _service([], decision_log=log)
    _send(service, "환불 돼요?", user_id=1)
    _send(service, "환불 돼요?", user_id=2)
    assert [(r.slot, r.outcome, r.source_id) for r in log.records] == [
        ("refund", "ANSWERED", "policy:refund"),
        ("refund", "SUPPRESSED", None),
    ]


def test_messages_without_a_slot_are_not_recorded(fake_redis):
    log = _Log()
    service = _service(_field_rows(), decision_log=log)
    _send(service, "안녕하세요 반가워요")
    assert log.records == []


def test_recording_failure_does_not_change_the_answer(fake_redis):
    service = _service(_field_rows(), decision_log=_Log(fail=True), require_name=True)
    _send_with_product(service, "스투시 사이즈 뭐예요?", 102)
    assert _answers(service) == ["[스투시 후드] 등록된 사이즈 표기는 L입니다."]
