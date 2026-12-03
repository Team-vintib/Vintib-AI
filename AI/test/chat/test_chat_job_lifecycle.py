"""채팅 서비스의 `chat_rag` 대기 관리(CH037 1-B)와 방송 종료 시 상태 정리(1-C)."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from app.chat import rag_store, registry
from app.chat.answers import AnswerNotFound, InMemoryAnswerStore
from app.chat.classifier import RuleBasedClassifier
from app.chat.faq import QuestionClusterer, QuestionDetector
from app.chat.schemas import FaqAnswer, ModerateRequest
from app.chat.service import ChatModerationService
from app.chat.spam import InMemoryStateStore, SpamDetector
from app.chat.timeout import UserTimeoutTracker
from app.gateway import router as gateway_router
from app.gateway.schemas import Job

QUESTION = "이거 M 사이즈 있나요?"
SAME_QUESTION = "M 사이즈도 있나요?"


class _Redis:
    def __init__(self) -> None:
        self.pushed: list[tuple[str, str]] = []

    def rpush(self, key: str, value: str) -> int:
        self.pushed.append((key, value))
        return len(self.pushed)

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        return True


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def redis_stub(monkeypatch):
    fake = _Redis()
    monkeypatch.setattr(gateway_router, "r", fake)
    return fake


@pytest.fixture(autouse=True)
def _docs(monkeypatch):
    doc = rag_store.RagDocument(id=1, live_id=12, content="M 사이즈 있음", created_at=None)
    monkeypatch.setattr(rag_store, "fetch_documents", lambda *a, **k: [doc])
    monkeypatch.setattr(rag_store, "delete_for_live", lambda live_id: 0)


def _service(clock: _Clock | None = None, **overrides) -> ChatModerationService:
    kwargs = {
        "spam_detector": SpamDetector(InMemoryStateStore()),
        "classifier": RuleBasedClassifier(),
        "question_detector": QuestionDetector(),
        "clusterer": QuestionClusterer(
            similarity_threshold=registry.embedder_config()["cluster_similarity"]
        ),
        "answer_store": InMemoryAnswerStore(),
        "clock": clock or _Clock(),
    }
    kwargs.update(overrides)
    return ChatModerationService(**kwargs)


def _ask(service: ChatModerationService, content: str, *, live_id: int = 12, user_id: int = 1):
    request = ModerateRequest(live_id=live_id, message_id=1, user_id=user_id, content=content)
    response, deferred = service.moderate(request)
    if deferred is not None:
        deferred()
    return response


def _repeat(service: ChatModerationService, *, live_id: int = 12) -> str:
    _ask(service, QUESTION, live_id=live_id, user_id=1)
    return _ask(service, SAME_QUESTION, live_id=live_id, user_id=2).answer_ticket


# --- 1-B: 유효시간과 대기 ----------------------------------------------------


def test_chat_rag_job_is_enqueued_with_ttl(redis_stub):
    _repeat(_service())
    key, raw = redis_stub.pushed[0]
    job = Job.model_validate_json(raw)
    assert key == "queue:chat_rag"
    remaining = datetime.fromisoformat(job.expires_at) - datetime.now(UTC)
    assert timedelta(seconds=55) < remaining <= timedelta(seconds=registry.CHAT_RAG_JOB_TTL_SECONDS)


def test_pending_ticket_is_not_reenqueued_before_timeout(redis_stub):
    clock = _Clock()
    service = _service(clock)
    _repeat(service)
    clock.now += registry.CHAT_RAG_PENDING_TIMEOUT_SECONDS - 1
    _ask(service, "혹시 M 사이즈 있나요??", user_id=3)
    assert len(redis_stub.pushed) == 1


def test_pending_ticket_is_reenqueued_after_timeout(redis_stub):
    """워커가 꺼져 있어 결과도 만료 통지도 오지 않는 경우 — 시간으로 푼다."""
    clock = _Clock()
    service = _service(clock)
    _repeat(service)
    clock.now += registry.CHAT_RAG_PENDING_TIMEOUT_SECONDS
    _ask(service, "혹시 M 사이즈 있나요??", user_id=3)
    assert len(redis_stub.pushed) == 2


def test_release_pending_allows_immediate_reenqueue(redis_stub):
    service = _service()
    ticket = _repeat(service)
    service.release_pending(ticket)
    _ask(service, "혹시 M 사이즈 있나요??", user_id=3)
    assert len(redis_stub.pushed) == 2


def test_release_unknown_ticket_is_noop():
    _service().release_pending("a_99_none")


def test_gateway_expiry_releases_the_real_service(monkeypatch, redis_stub):
    """게이트웨이 만료 처리 → 싱글턴 서비스의 `release_pending`까지 이어지는지."""
    from app.chat import service as chat_service_module

    service = _service()
    monkeypatch.setattr(chat_service_module, "get_chat_service", lambda: service)
    ticket = _repeat(service)
    job = Job.model_validate_json(redis_stub.pushed[0][1])

    gateway_router._expire_job(job)
    _ask(service, "혹시 M 사이즈 있나요??", user_id=3)
    assert ticket == json.loads(redis_stub.pushed[1][1])["payload"]["ticket"]


# --- 1-C: 방송 종료 시 상태 정리 ---------------------------------------------


def _answer(ticket: str, live_id: int) -> FaqAnswer:
    return FaqAnswer(
        ticket=ticket,
        live_id=live_id,
        question=QUESTION,
        cluster_size=2,
        answer="있습니다",
        grounded=True,
        grounding_score=0.9,
        sources=[],
        created_at=datetime.now(UTC),
    )


def test_clear_documents_clears_only_that_live(redis_stub):
    timeouts = UserTimeoutTracker()
    service = _service(timeout_tracker=timeouts)
    ticket_12 = _repeat(service, live_id=12)
    ticket_13 = _repeat(service, live_id=13)
    service.save_generated_answer(_answer("a_12_saved", 12))
    service.save_generated_answer(_answer("a_13_saved", 13))
    for _ in range(registry.TIMEOUT_VIOLATION_THRESHOLD):
        timeouts.record_violation(12, 7, now=1.0)
        timeouts.record_violation(13, 7, now=1.0)

    service.clear_documents(12)

    with pytest.raises(AnswerNotFound):
        service.get_answer("a_12_saved")
    assert service.get_answer("a_13_saved").live_id == 13
    assert timeouts.status(12, 7, now=2.0).muted is False
    assert timeouts.status(13, 7, now=2.0).muted is True
    assert ticket_12 not in service._pending
    assert ticket_13 in service._pending

    # 클러스터도 비었으므로 같은 질문 한 번은 다시 "처음 나온 질문"이다.
    assert _ask(service, QUESTION, live_id=12).answer_ticket is None
    assert _ask(service, QUESTION, live_id=13).answer_ticket == ticket_13


def test_clear_documents_prunes_idle_spam_history(redis_stub):
    store = InMemoryStateStore()
    service = _service(spam_detector=SpamDetector(store))
    service._spam.check(1, "안녕", now=0.0)
    service._spam.check(2, "반가워요", now=0.0)

    service.clear_documents(12)  # 실제 시각 기준이라 둘 다 윈도우 밖이다

    assert store._history == {}


def test_spam_prune_keeps_users_still_inside_window():
    store = InMemoryStateStore()
    detector = SpamDetector(store)
    detector.check(1, "오래전 발화", now=0.0)
    detector.check(2, "방금 발화", now=100.0)

    assert detector.prune(now=100.0 + registry.SPAM_WINDOW_SECONDS - 1) == 1
    assert list(store._history) == ["2"]
