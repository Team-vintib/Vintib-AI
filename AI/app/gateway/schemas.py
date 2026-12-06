import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel

FeatureType = Literal[
    "tryon",
    "quality_check",
    "chat_rag",
    "recommend_offline",
    "stt",
    "garment_measurement",
    "product_classifier",
]
JobStatus = Literal["queued", "processing", "success", "failed"]


class Job(BaseModel):
    job_id: str
    type: FeatureType
    payload: dict
    created_at: str
    retry_count: int = 0
    # 선택적 유효시간(ISO 8601, UTC). 이 시각이 지난 job은 워커에 넘기지 않고 실패(만료)로
    # 기록한다. 실시간성이 있는 기능(`chat_rag`)만 값을 준다 — 나머지는 None이라 지금처럼
    # 늦게라도 처리된다(CH037 1-B).
    expires_at: str | None = None

    def is_expired(self, now: datetime | None = None) -> bool:
        if self.expires_at is None:
            return False
        moment = now or datetime.now(UTC)
        return datetime.fromisoformat(self.expires_at) <= moment


class JobResult(BaseModel):
    job_id: str
    status: JobStatus
    result: dict | None = None
    error: str | None = None
    worker_id: str | None = None
    finished_at: str | None = None


def new_job(feature: FeatureType, data: dict, *, ttl_seconds: float | None = None) -> Job:
    created = datetime.now(UTC)
    expires_at = None
    if ttl_seconds is not None:
        expires_at = (created + timedelta(seconds=ttl_seconds)).isoformat()
    return Job(
        job_id=str(uuid.uuid4()),
        type=feature,
        payload=data,
        created_at=created.isoformat(),
        expires_at=expires_at,
    )
