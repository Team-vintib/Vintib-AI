"""게이트웨이 job 유효시간(CH037 1-B) — 만료 job 건너뛰기와 기능별 뒷정리.

실 Redis는 없다. 큐(BLPOP)까지 흉내 내는 가짜는 `test/gateway/conftest.py`의 `redis_queue`다.
"""

import json
from datetime import UTC, datetime, timedelta

from app.gateway import router as gateway_router
from app.gateway.schemas import Job, new_job

_KEY = "test-worker-key"  # conftest의 WORKER_KEY


def _expired_chat_job(ticket: str = "a_12_abc") -> Job:
    job = new_job("chat_rag", {"ticket": ticket, "live_id": 12}, ttl_seconds=60)
    job.expires_at = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    return job


def _status(fake, job_id: str) -> dict:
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


def _hand_out(fake, job: Job) -> Job:
    """job을 큐에 넣고 워커처럼 꺼내 간다 — 실패 보고는 처리 중인 job에 대해서만 받는다(CH036 2-A)."""
    fake.rpush(f"queue:{job.type}", job.model_dump_json())
    body = gateway_router.poll_job(feature=job.type, x_api_key=_KEY)
    return Job.model_validate(body["job"])


def test_final_failure_of_chat_job_releases_pending(redis_queue, released):
    job = new_job("chat_rag", {"ticket": "a_12_abc", "live_id": 12}, ttl_seconds=60)
    job.retry_count = gateway_router.MAX_RETRY
    job = _hand_out(redis_queue, job)

    gateway_router.submit_result(job, "failed", error="boom", x_api_key=_KEY)

    assert _status(redis_queue, job.job_id)["status"] == "failed"
    assert released == ["a_12_abc"]


def test_retry_keeps_expiry_and_does_not_release(redis_queue, released):
    job = _hand_out(
        redis_queue, new_job("chat_rag", {"ticket": "a_12_abc", "live_id": 12}, ttl_seconds=60)
    )

    gateway_router.submit_result(job, "failed", error="boom", x_api_key=_KEY)

    (raw,) = redis_queue.lists["queue:chat_rag"]
    requeued = Job.model_validate_json(raw)
    assert requeued.retry_count == 1
    assert requeued.expires_at == job.expires_at
    assert released == []
