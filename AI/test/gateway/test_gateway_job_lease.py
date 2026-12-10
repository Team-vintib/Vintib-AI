"""게이트웨이 처리 중 job 임대·회수(CH036 2-A).

워커가 job을 꺼낸 뒤 결과 없이 죽어도 job 본문을 잃지 않는지 본다. 가짜 Redis는
`test/gateway/conftest.py`의 `redis_queue`다. 임대 시계는 `_now_epoch`를 바꿔서 돌린다 — job의
유효시간(`expires_at`)은 실제 시각 기준이라 시계를 돌려도 만료되지 않는다.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import get_args

import pytest

from app.gateway import router as gateway_router
from app.gateway.registry import PROCESSING_LEASE_SECONDS
from app.gateway.schemas import FeatureType, Job, new_job

_KEY = "test-worker-key"  # conftest의 WORKER_KEY


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now

    def pass_lease(self, feature: str) -> None:
        self.now += PROCESSING_LEASE_SECONDS[feature] + 1


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(gateway_router, "_now_epoch", fake)
    return fake


def _status(fake, job_id: str) -> dict:
    return json.loads(fake.stored[f"result:{job_id}"])


def _inflight(fake, feature: str, job_id: str) -> dict | None:
    raw = fake.hget(f"inflight:{feature}", job_id)
    return json.loads(raw) if raw is not None else None


def _queue(fake, feature: str) -> list[Job]:
    return [Job.model_validate_json(raw) for raw in fake.lists.get(f"queue:{feature}", [])]


def _poll(feature: str) -> Job | None:
    body = gateway_router.poll_job(feature=feature, x_api_key=_KEY)
    return Job.model_validate(body["job"]) if body["job"] is not None else None


def _hand_out(fake, job: Job) -> Job:
    """job을 큐에 넣고 워커처럼 꺼내 간다."""
    fake.rpush(f"queue:{job.type}", job.model_dump_json())
    handed = _poll(job.type)
    assert handed is not None and handed.job_id == job.job_id
    return handed


def _fail(job: Job) -> None:
    gateway_router.submit_result(job, "failed", error="boom", x_api_key=_KEY)


# --- 임대 상수 ------------------------------------------------------------------


def test_lease_covers_every_feature():
    """기능을 추가하고 임대를 빠뜨리면 poll이 KeyError로 죽는다."""
    assert set(PROCESSING_LEASE_SECONDS) == set(get_args(FeatureType))
    assert all(seconds > 0 for seconds in PROCESSING_LEASE_SECONDS.values())


def test_lease_initial_values():
    assert PROCESSING_LEASE_SECONDS["quality_check"] == 900  # FE 폴링 한도 600초보다 길게
    assert PROCESSING_LEASE_SECONDS["product_classifier"] == 120
    assert PROCESSING_LEASE_SECONDS["chat_rag"] == 60  # job 유효시간과 같게
    assert PROCESSING_LEASE_SECONDS["tryon"] == 600


# --- 접수 기록 ------------------------------------------------------------------


def test_poll_records_job_and_lease(redis_queue, clock):
    job = _hand_out(redis_queue, new_job("quality_check", {"product_id": 1}))

    entry = _inflight(redis_queue, "quality_check", job.job_id)
    assert entry["job"]["job_id"] == job.job_id
    assert entry["job"]["payload"] == {"product_id": 1}
    assert entry["lease_until"] == clock.now + 900
    assert _status(redis_queue, job.job_id)["status"] == "processing"


def test_success_removes_inflight(redis_queue, clock):
    job = _hand_out(redis_queue, new_job("tryon", {"a": 1}))

    gateway_router.submit_result(job, "success", result={"url": "x"}, x_api_key=_KEY)

    assert _inflight(redis_queue, "tryon", job.job_id) is None
    assert _status(redis_queue, job.job_id)["status"] == "success"


# --- poll 쪽 회수 ----------------------------------------------------------------


def test_poll_reclaims_expired_lease_to_queue_front(redis_queue, clock):
    lost = _hand_out(redis_queue, new_job("tryon", {"n": "lost"}))
    waiting = new_job("tryon", {"n": "waiting"})
    redis_queue.rpush("queue:tryon", waiting.model_dump_json())
    clock.pass_lease("tryon")

    handed = _poll("tryon")

    # 회수된 job이 기다리던 job보다 먼저 나간다.
    assert handed.job_id == lost.job_id
    assert handed.retry_count == 1
    assert [j.job_id for j in _queue(redis_queue, "tryon")] == [waiting.job_id]
    assert _inflight(redis_queue, "tryon", lost.job_id)["job"]["retry_count"] == 1


def test_poll_leaves_live_lease_alone(redis_queue, clock):
    job = _hand_out(redis_queue, new_job("tryon", {}))
    clock.now += PROCESSING_LEASE_SECONDS["tryon"] - 1

    assert _poll("tryon") is None
    assert _inflight(redis_queue, "tryon", job.job_id)["job"]["retry_count"] == 0
    assert _status(redis_queue, job.job_id)["status"] == "processing"


def test_poll_reclaims_only_its_own_feature(redis_queue, clock):
    job = _hand_out(redis_queue, new_job("tryon", {}))
    clock.pass_lease("tryon")

    assert _poll("stt") is None
    assert _inflight(redis_queue, "tryon", job.job_id) is not None


# --- 조회 쪽 회수 ----------------------------------------------------------------


def test_status_lookup_reclaims_and_returns_queued(redis_queue, clock):
    """워커가 전부 꺼져 있어도 BE 폴링이 오래된 `processing`을 보지 않는다."""
    job = _hand_out(redis_queue, new_job("quality_check", {"product_id": 1}))
    clock.pass_lease("quality_check")

    body = gateway_router.get_job_status(job.job_id)

    assert body["status"] == "queued"
    assert _inflight(redis_queue, "quality_check", job.job_id) is None
    (requeued,) = _queue(redis_queue, "quality_check")
    assert (requeued.job_id, requeued.retry_count) == (job.job_id, 1)


def test_status_lookup_keeps_processing_within_lease(redis_queue, clock):
    job = _hand_out(redis_queue, new_job("quality_check", {}))
    clock.now += 899

    assert gateway_router.get_job_status(job.job_id)["status"] == "processing"
    assert _queue(redis_queue, "quality_check") == []


def test_status_lookup_ignores_processing_without_inflight(redis_queue, clock):
    """배포 전에 꺼내 간 job이나 큐를 거치지 않는 가격 책정 job은 손대지 않는다."""
    job_id = gateway_router.new_local_job_id()
    gateway_router.store_job_result(job_id, "processing")
    clock.now += 10**9

    assert gateway_router.get_job_status(job_id)["status"] == "processing"


# --- 회수 규칙 ------------------------------------------------------------------


def test_reclaim_is_done_once(redis_queue, clock):
    """HDEL이 1을 돌려준 호출만 회수한다 — 같은 job이 큐에 두 벌 생기지 않는다."""
    job = _hand_out(redis_queue, new_job("tryon", {}))
    clock.pass_lease("tryon")

    assert gateway_router._reclaim("tryon", job.job_id, job.model_copy()) is True
    assert gateway_router._reclaim("tryon", job.job_id, job.model_copy()) is False
    gateway_router.get_job_status(job.job_id)

    assert len(_queue(redis_queue, "tryon")) == 1


def test_reclaim_past_retry_limit_goes_to_dead_letter(redis_queue, clock, released):
    job = new_job("chat_rag", {"ticket": "a_12_abc", "live_id": 12}, ttl_seconds=600)
    job.retry_count = gateway_router.MAX_RETRY
    job = _hand_out(redis_queue, job)
    clock.pass_lease("chat_rag")

    assert _poll("chat_rag") is None

    (dead,) = [Job.model_validate_json(raw) for raw in redis_queue.lists["dead_letter"]]
    assert (dead.job_id, dead.retry_count) == (job.job_id, gateway_router.MAX_RETRY + 1)
    status = _status(redis_queue, job.job_id)
    assert (status["status"], status["error"]) == ("failed", "lease_expired")
    assert _queue(redis_queue, "chat_rag") == []
    assert released == ["a_12_abc"]


def test_reclaim_of_expired_job_marks_expired(redis_queue, clock, released):
    job = _hand_out(
        redis_queue,
        new_job("chat_rag", {"ticket": "a_12_abc", "live_id": 12}, ttl_seconds=60),
    )
    # 처리 중에 유효시간이 지났다.
    entry = _inflight(redis_queue, "chat_rag", job.job_id)
    entry["job"]["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    redis_queue.hset("inflight:chat_rag", job.job_id, json.dumps(entry))
    clock.pass_lease("chat_rag")

    body = gateway_router.get_job_status(job.job_id)

    assert (body["status"], body["error"]) == ("failed", "expired")
    assert _queue(redis_queue, "chat_rag") == []
    assert "dead_letter" not in redis_queue.lists
    assert released == ["a_12_abc"]


# --- 성공 보고 ------------------------------------------------------------------


def test_late_success_is_accepted_and_copy_skipped(redis_queue, clock):
    job = _hand_out(redis_queue, new_job("tryon", {}))
    clock.pass_lease("tryon")
    assert gateway_router.get_job_status(job.job_id)["status"] == "queued"

    # 죽은 줄 알았던 워커가 늦게 결과를 보낸다(회수 전 사본, retry_count 0).
    gateway_router.submit_result(job, "success", result={"url": "late"}, x_api_key=_KEY)
    assert _status(redis_queue, job.job_id)["status"] == "success"

    # 큐에 다시 들어간 사본은 넘기지 않는다.
    assert _poll("tryon") is None
    assert _queue(redis_queue, "tryon") == []
    body = _status(redis_queue, job.job_id)
    assert (body["status"], body["result"]) == ("success", {"url": "late"})


def test_copy_of_succeeded_job_is_skipped_even_if_expired(redis_queue, clock):
    """성공한 job의 사본은 만료 검사보다 먼저 건너뛴다 — 성공을 `expired`로 덮지 않는다."""
    job = new_job("chat_rag", {"ticket": "t", "live_id": 1}, ttl_seconds=60)
    job.expires_at = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    redis_queue.rpush("queue:chat_rag", job.model_dump_json())
    gateway_router.store_job_result(job.job_id, "success", result={"ok": 1})

    assert _poll("chat_rag") is None
    assert _status(redis_queue, job.job_id)["status"] == "success"


# --- 실패 보고 세 갈래 ------------------------------------------------------------


def test_failure_with_matching_retry_count_is_processed(redis_queue, clock):
    job = _hand_out(redis_queue, new_job("tryon", {}))

    _fail(job)

    assert _inflight(redis_queue, "tryon", job.job_id) is None
    (requeued,) = _queue(redis_queue, "tryon")
    assert requeued.retry_count == 1
    assert _status(redis_queue, job.job_id)["status"] == "queued"


def test_failure_with_mismatched_retry_count_is_ignored(redis_queue, clock):
    """회수 뒤 다른 워커가 처리 중인데 옛 사본의 실패 보고가 늦게 왔다."""
    old_copy = _hand_out(redis_queue, new_job("tryon", {}))
    clock.pass_lease("tryon")
    new_copy = _poll("tryon")  # 회수 → 다른 워커가 다시 꺼내 감
    assert new_copy.retry_count == 1

    _fail(old_copy)

    assert _queue(redis_queue, "tryon") == []
    assert _inflight(redis_queue, "tryon", old_copy.job_id)["job"]["retry_count"] == 1
    assert _status(redis_queue, old_copy.job_id)["status"] == "processing"


def test_failure_without_inflight_while_processing_is_processed(redis_queue, clock):
    """배포 전에 꺼내 간 job — 임대 항목은 없고 상태는 `processing`이다."""
    job = new_job("tryon", {})
    gateway_router.store_job_result(job.job_id, "processing")

    _fail(job)

    (requeued,) = _queue(redis_queue, "tryon")
    assert requeued.retry_count == 1
    assert _status(redis_queue, job.job_id)["status"] == "queued"


def test_failure_after_reclaim_is_ignored(redis_queue, clock):
    """회수돼 `queued`인 job의 실패 보고 — 받으면 같은 job이 큐에 두 벌 생긴다."""
    job = _hand_out(redis_queue, new_job("tryon", {}))
    clock.pass_lease("tryon")
    gateway_router.get_job_status(job.job_id)

    _fail(job)

    assert len(_queue(redis_queue, "tryon")) == 1
    assert _status(redis_queue, job.job_id)["status"] == "queued"


@pytest.mark.parametrize("status", ["success", "failed"])
def test_failure_without_inflight_on_finished_job_is_ignored(redis_queue, clock, status):
    job = new_job("tryon", {})
    gateway_router.store_job_result(job.job_id, status)

    _fail(job)

    assert _queue(redis_queue, "tryon") == []
    assert "dead_letter" not in redis_queue.lists
    assert _status(redis_queue, job.job_id)["status"] == status


# --- 깨진 임대 항목 -------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    ["not json", json.dumps({"job": {"job_id": "x"}}), json.dumps({"lease_until": 1})],
    ids=["json", "job-invalid", "job-missing"],
)
def test_poll_drops_unreadable_inflight_entry(redis_queue, clock, raw):
    """깨진 항목 하나 때문에 그 기능의 poll이 매번 500이 되면 안 된다."""
    lost = _hand_out(redis_queue, new_job("tryon", {"n": "lost"}))
    redis_queue.hset("inflight:tryon", "broken", raw)
    clock.pass_lease("tryon")

    handed = _poll("tryon")

    assert redis_queue.hget("inflight:tryon", "broken") is None
    # 나머지 항목은 그대로 회수한다.
    assert (handed.job_id, handed.retry_count) == (lost.job_id, 1)


def test_status_lookup_drops_unreadable_inflight_entry(redis_queue, clock):
    job = _hand_out(redis_queue, new_job("quality_check", {}))
    redis_queue.hset("inflight:quality_check", job.job_id, "not json")
    clock.pass_lease("quality_check")

    body = gateway_router.get_job_status(job.job_id)

    # 본문을 읽을 수 없어 회수하지 못한다 — processing으로 두고 항목만 지운다.
    assert body["status"] == "processing"
    assert _inflight(redis_queue, "quality_check", job.job_id) is None
    assert _queue(redis_queue, "quality_check") == []


def test_failure_with_unreadable_inflight_entry_is_processed(redis_queue, clock):
    """깨진 항목은 "항목 없음"으로 본다 — 본문을 잃었으니 이 보고가 유일한 재시도 경로다."""
    job = _hand_out(redis_queue, new_job("tryon", {}))
    redis_queue.hset("inflight:tryon", job.job_id, "not json")

    _fail(job)

    assert _inflight(redis_queue, "tryon", job.job_id) is None
    (requeued,) = _queue(redis_queue, "tryon")
    assert (requeued.job_id, requeued.retry_count) == (job.job_id, 1)
