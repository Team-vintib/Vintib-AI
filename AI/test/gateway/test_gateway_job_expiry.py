"""게이트웨이 job 유효시간(CH037 1-B) — 만료 job 건너뛰기와 기능별 뒷정리.

실 Redis는 없다. 큐(BLPOP)까지 흉내 내는 가짜를 이 파일에 둔다(conftest의 `FakeRedis`는
rpush 기록만 한다).
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import settings
from app.gateway import router as gateway_router
from app.gateway.schemas import Job, new_job

_KEY = "test-worker-key"


class _QueueRedis:
    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.stored: dict[str, str] = {}

    def rpush(self, key: str, value: str) -> int:
        self.lists.setdefault(key, []).append(value)
        return len(self.lists[key])

    def blpop(self, keys, timeout=0):
        for key in keys:
            if self.lists.get(key):
                return key, self.lists[key].pop(0)
        return None

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.stored[key] = value
        return True

    def get(self, key: str) -> str | None:
        return self.stored.get(key)


@pytest.fixture
def redis_queue(monkeypatch):
    fake = _QueueRedis()
    monkeypatch.setattr(gateway_router, "r", fake)
    monkeypatch.setattr(settings, "worker_api_key", _KEY)
    return fake


@pytest.fixture
def released(monkeypatch):
    """`chat_rag` 대기 해제 호출을 기록한다(실제 채팅 서비스 싱글턴은 만들지 않는다)."""
    from app.chat import service as chat_service_module

    tickets: list[str] = []

    class _Service:
        def release_pending(self, ticket: str) -> None:
            tickets.append(ticket)

    monkeypatch.setattr(chat_service_module, "get_chat_service", lambda: _Service())
    return tickets


def _expired_chat_job(ticket: str = "a_12_abc") -> Job:
    job = new_job("chat_rag", {"ticket": ticket, "live_id": 12}, ttl_seconds=60)
    job.expires_at = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    return job


def _status(fake: _QueueRedis, job_id: str) -> dict:
    return json.loads(fake.stored[f"result:{job_id}"])


# --- Job 모델 ----------------------------------------------------------------


def test_ttl_sets_expiry_and_default_never_expires():
    timed = new_job("chat_rag", {}, ttl_seconds=60)
    assert timed.expires_at is not None
    assert timed.is_expired() is False
    assert timed.is_expired(datetime.now(UTC) + timedelta(seconds=61)) is True

    untimed = new_job("quality_check", {})
    assert untimed.expires_at is None
    assert untimed.is_expired(datetime.now(UTC) + timedelta(days=365)) is False


def test_http_enqueue_has_no_expiry(redis_queue):
    """BE가 부르는 `POST /ai/{feature}`는 유효시간을 두지 않는다 — 지금처럼 늦게라도 처리된다."""
    job_id = gateway_router.enqueue_job("quality_check", {"product_id": 1})["job_id"]
    (raw,) = redis_queue.lists["queue:quality_check"]
    assert Job.model_validate_json(raw).expires_at is None
    assert _status(redis_queue, job_id)["status"] == "queued"


def test_old_queue_entries_without_expiry_still_parse():
    """배포 전에 큐에 들어간 항목(`expires_at` 키 없음)도 그대로 읽힌다."""
    legacy = {"job_id": "x", "type": "stt", "payload": {}, "created_at": "2026-12-01T00:00:00"}
    assert Job.model_validate(legacy).is_expired() is False


# --- 폴링 ----------------------------------------------------------------------


def test_poll_skips_expired_job_and_returns_next(redis_queue, released):
    expired = _expired_chat_job()
    fresh = new_job("chat_rag", {"ticket": "a_12_def", "live_id": 12}, ttl_seconds=60)
    redis_queue.rpush("queue:chat_rag", expired.model_dump_json())
    redis_queue.rpush("queue:chat_rag", fresh.model_dump_json())

    body = gateway_router.poll_job(feature="chat_rag", x_api_key=_KEY)

    assert body["job"]["job_id"] == fresh.job_id
    assert _status(redis_queue, fresh.job_id)["status"] == "processing"
    expired_status = _status(redis_queue, expired.job_id)
    assert (expired_status["status"], expired_status["error"]) == ("failed", "expired")
    assert released == ["a_12_abc"]


def test_poll_returns_none_when_only_expired_jobs(redis_queue, released):
    redis_queue.rpush("queue:chat_rag", _expired_chat_job("t1").model_dump_json())
    redis_queue.rpush("queue:chat_rag", _expired_chat_job("t2").model_dump_json())

    assert gateway_router.poll_job(feature="chat_rag", x_api_key=_KEY) == {"job": None}
    assert released == ["t1", "t2"]
    assert redis_queue.lists["queue:chat_rag"] == []


def test_expired_non_chat_job_is_failed_without_release(redis_queue, released):
    job = new_job("stt", {"live_id": 1}, ttl_seconds=1)
    job.expires_at = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    redis_queue.rpush("queue:stt", job.model_dump_json())

    assert gateway_router.poll_job(feature="stt", x_api_key=_KEY) == {"job": None}
    assert _status(redis_queue, job.job_id)["status"] == "failed"
    assert released == []


# --- 실패 처리 -------------------------------------------------------------------


def test_final_failure_of_chat_job_releases_pending(redis_queue, released):
    job = new_job("chat_rag", {"ticket": "a_12_abc", "live_id": 12}, ttl_seconds=60)
    job.retry_count = gateway_router.MAX_RETRY

    gateway_router.submit_result(job, "failed", error="boom", x_api_key=_KEY)

    assert _status(redis_queue, job.job_id)["status"] == "failed"
    assert released == ["a_12_abc"]


def test_retry_keeps_expiry_and_does_not_release(redis_queue, released):
    job = new_job("chat_rag", {"ticket": "a_12_abc", "live_id": 12}, ttl_seconds=60)

    gateway_router.submit_result(job, "failed", error="boom", x_api_key=_KEY)

    (raw,) = redis_queue.lists["queue:chat_rag"]
    requeued = Job.model_validate_json(raw)
    assert requeued.retry_count == 1
    assert requeued.expires_at == job.expires_at
    assert released == []
