"""품질검수 결과 제출 — 임베딩 적재 뒤 저장 결과에서 벡터 빼기(CH036 2-B).

BE가 `result:{id}`를 JSONB로 그대로 저장하므로 512개 실수가 상품마다 남았다. 적재는 원본으로
하고 저장 결과에서만 `garment_embedding`을 뺀다. 가짜 Redis는 `test/gateway/conftest.py`다.
"""

import json

import pytest

from app.gateway import router as gateway_router
from app.gateway.schemas import new_job

_KEY = "test-worker-key"  # conftest의 WORKER_KEY
_VECTOR = [0.1, 0.2, 0.3]


@pytest.fixture
def ingested(monkeypatch):
    """적재 경로에 넘어온 결과를 기록한다(pgvector·BE 조회는 하지 않는다)."""
    calls: dict[str, list[dict]] = {"embedding": [], "attention_maps": []}
    monkeypatch.setattr(
        gateway_router,
        "_ingest_quality_embedding_result",
        lambda result: calls["embedding"].append(dict(result)),
    )
    monkeypatch.setattr(
        gateway_router,
        "_ingest_quality_attention_maps",
        lambda result: calls["attention_maps"].append(dict(result)),
    )
    return calls


def _submit(job, result):
    gateway_router.submit_result(job, "success", result=result, x_api_key=_KEY)


def _stored(fake, job_id: str) -> dict:
    return json.loads(fake.stored[f"result:{job_id}"])


def test_embedding_only_result_is_ingested_then_stored_without_vector(redis_queue, ingested):
    job = new_job("quality_check", {"product_id": 7, "mode": "embedding_only"})
    result = {
        "product_id": 7,
        "mode": "embedding_only",
        "garment_embedding": _VECTOR,
        "garment_embedding_model_id": "patrickjohncyh/fashion-clip",
        "embedding_source": "full_image",
    }

    _submit(job, result)

    assert ingested["embedding"][0]["garment_embedding"] == _VECTOR
    stored = _stored(redis_queue, job.job_id)
    assert stored["status"] == "success"
    assert stored["result"] == {
        "product_id": 7,
        "mode": "embedding_only",
        "garment_embedding_model_id": "patrickjohncyh/fashion-clip",
        "embedding_source": "full_image",
    }


def test_full_result_is_stored_without_vector(redis_queue, ingested):
    job = new_job("quality_check", {"product_id": 7, "category": "TOP_KNIT"})
    result = {
        "product_id": 7,
        "condition_score": 92.0,
        "findings": [],
        "attention_maps": [],
        "garment_embedding": _VECTOR,
        "garment_embedding_model_id": "m",
        "embedding_source": "crop",
    }

    _submit(job, result)

    assert ingested["embedding"][0]["garment_embedding"] == _VECTOR
    assert ingested["attention_maps"] == [result]
    stored = _stored(redis_queue, job.job_id)["result"]
    assert "garment_embedding" not in stored
    assert (stored["condition_score"], stored["embedding_source"]) == (92.0, "crop")
    # 워커가 보낸 dict는 바꾸지 않는다.
    assert result["garment_embedding"] == _VECTOR


def test_result_without_vector_is_stored_as_is(redis_queue, ingested):
    """mock 백엔드·의류 미검출 — 벡터가 원래 없다."""
    job = new_job("quality_check", {"product_id": 7, "category": "TOP_KNIT"})
    result = {"product_id": 7, "condition_score": 100.0, "findings": []}

    _submit(job, result)

    assert _stored(redis_queue, job.job_id)["result"] == result
    assert len(ingested["embedding"]) == 1  # 적재 경로는 그대로 불린다(없으면 거기서 건너뛴다)


def test_other_features_keep_their_result_fields(redis_queue, ingested):
    job = new_job("tryon", {})

    _submit(job, {"url": "x", "garment_embedding": _VECTOR})

    assert _stored(redis_queue, job.job_id)["result"]["garment_embedding"] == _VECTOR
    assert ingested["embedding"] == []
