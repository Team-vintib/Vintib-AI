import json
import math
import os
import time
import uuid
from datetime import UTC, datetime
from typing import get_args

import aiofiles
import redis
from fastapi import APIRouter, Body, File, Header, HTTPException, Query, UploadFile

from app.chat import rag_store
from app.core.config import settings
from app.gateway.registry import PROCESSING_LEASE_SECONDS
from app.gateway.schemas import FeatureType, Job, JobResult, new_job
from app.quality import attention_map_store
from app.recommend.personalize import embedding_store
from app.shared import be_client

# app.chat.service가 이 모듈의 enqueue_job()을 가져다 쓰므로(순환 import 방지를 위해
# 여기서는 최상단에서 app.chat.service를 import하지 않는다 — 아래 _ingest_chat_rag_result()
# 안에서 지연 import한다).

router = APIRouter()

r = redis.Redis(
    host=settings.redis_host,
    port=settings.redis_port,
    password=settings.redis_password or None,
    decode_responses=True,
)

QUEUE_PREFIX = "queue:"
RESULT_PREFIX = "result:"
# 워커에 넘긴 job의 본문과 임대 만료 시각. 해시 `inflight:{feature}`의 필드는 job_id, 값은
# `{"job": <Job>, "lease_until": <epoch 초>}`다. 워커가 결과 없이 죽어도 여기서 job을 되살린다
# (CH036 2-A).
INFLIGHT_PREFIX = "inflight:"
DEAD_LETTER_KEY = "dead_letter"
RESULT_TTL_SECONDS = 3600
POLL_TIMEOUT_SECONDS = 5
MAX_RETRY = 3

# 워커 생존 신호. 워커가 팀원 노트북이라 항상 떠 있지 않은데, 이게 없으면 BE·FE가
# "처리 중"과 "아무도 안 듣고 있음"을 구별할 수 없다 — job은 둘 다 queued로 보인다.
# poll 할 때마다 갱신하고, poll 주기(최대 5초)의 여유를 둔 값으로 만료시킨다.
WORKER_SEEN_PREFIX = "worker:last_seen:"
WORKER_SEEN_TTL_SECONDS = POLL_TIMEOUT_SECONDS * 6

# S3 권한이 없어서 EC2 로컬 디스크에 저장 → Caddy가 /results/* 로 서빙
RESULTS_DIR = os.getenv("RESULTS_DIR", "/app/results")
os.makedirs(RESULTS_DIR, exist_ok=True)


def _check_worker_key(x_api_key: str | None):
    if not settings.worker_api_key or x_api_key != settings.worker_api_key:
        raise HTTPException(status_code=401, detail="invalid worker api key")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _now_epoch() -> float:
    """임대 시각 기준. 테스트가 시계를 돌리려고 함수로 뺐다."""
    return time.time()


def store_job_result(
    job_id: str,
    status: str,
    *,
    result: dict | None = None,
    error: str | None = None,
    worker_id: str | None = None,
) -> None:
    """`result:{job_id}`에 상태를 기록한다. 모든 상태 전이가 거치는 유일한 지점.

    TTL을 한 곳에서만 관리하려고 뽑아냈다 — 이전에는 같은 `r.set(RESULT_PREFIX...)`가 네 곳에
    흩어져 있었다. `r`을 전역으로 조회하므로 테스트의 `monkeypatch.setattr(gateway_router, "r", ...)`
    가 이 함수를 통과하는 경로에도 그대로 먹는다.
    """
    payload = JobResult(
        job_id=job_id, status=status, result=result, error=error, worker_id=worker_id
    )
    r.set(f"{RESULT_PREFIX}{job_id}", payload.model_dump_json(), ex=RESULT_TTL_SECONDS)


def new_local_job_id() -> str:
    """**큐를 거치지 않는** job을 발급한다 — 이 프로세스가 직접 처리할 작업용.

    `enqueue_job`과 달리 `queue:{feature}`에 넣지 않는다. 가격 책정처럼 워커가 없는 기능은
    큐에 넣어 봐야 아무도 꺼내가지 않고 `/ai/workers/status`의 대기 건수만 부풀린다.

    **`FeatureType`을 쓰지 않는 것도 의도다.** 조회 경로(`GET /ai/jobs/{job_id}`)는
    `result:{job_id}`만 읽고 `JobResult`에는 `type` 필드가 없다 — 폴링 계약은 이미
    feature 와 무관하다. 반대로 `FeatureType`에 항목을 추가하면 워커가 없는 기능이
    `/ai/workers/status`에 영구 오프라인으로 노출되고, `POST /ai/{feature}`·
    `GET /ai/workers/poll`로 고아 job이 만들어질 수 있다.

    설계: .claude/plans/ai/CH003-pricing-service-prototype.md
    """
    job_id = str(uuid.uuid4())
    store_job_result(job_id, "queued")
    return job_id


def _ingest_stt_result(result: dict) -> None:
    """STT 워커 결과(텍스트+임베딩)를 pgvector에 저장한다. 계산은 워커가 이미 끝냈으므로
    여기선 통과만 시킨다(`AI/docs/chat-rag-storage.md`).

    저장 실패가 job 제출 자체를 실패로 만들면 안 된다 — 워커 입장에선 전사는 이미 끝난
    일이라, 저장소 장애 때문에 재시도 루프를 돌게 하지 않는다(다른 도메인의 그라운딩
    실패 처리와 같은 원칙, `app/chat/service.py` 참고).
    """
    try:
        rag_store.save_document(
            live_id=int(result["live_id"]),
            source_type="stt",
            content=result["text"],
            embedding=result.get("embedding"),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[gateway] STT 결과 저장 실패(live_id={result.get('live_id')}): {exc}")


def _resolve_be_category(product_id: int) -> str | None:
    """`product_garment_embedding.category`에 남길 값 — **BE가 지정한 categoryId 그대로**다
    (CH024 Q4).

    예전엔 품질검수 요청의 `category`(`GarmentCategory`, SAM3 하자-탐지 프롬프트 선택용
    6종)를 그대로 저장했는데, 이건 BE 카테고리 체계와 무관한 값이라 BE/FE가 이 컬럼으로
    필터링할 근거가 될 수 없었다. BE `categoryId`를 그대로 쓰면 AI 쪽에서 별도 taxonomy를
    복제하지 않고도(배포 이미지가 `worker/models/`를 갖고 있지 않다) BE 지정값과 항상
    일치한다.

    조회 실패(BE 다운·상품 없음 등)는 `None` — 카테고리 없이도 임베딩 저장 자체는 유효하다.
    """
    product = be_client.fetch_product(product_id)
    if product is None or product.category_id is None:
        return None
    return str(product.category_id)


def _ingest_quality_embedding_result(result: dict) -> None:
    """품질검수 워커가 실어 보낸 의류 임베딩(`garment_embedding`)을 pgvector에 upsert한다.

    계산은 워커가 이미 끝냈으므로 여기선 통과만 시킨다(`_ingest_stt_result`와 같은 구조).
    `garment_embedding`이 없으면(mock 백엔드, 의류 미검출, 임베딩 계산 실패) 조용히
    건너뛴다 — 검수 결과 자체는 이 필드 없이도 완결된 응답이다.

    저장 실패가 job 제출 자체를 실패로 만들면 안 된다 — 검수는 이미 끝난 일이라, 저장소
    장애 때문에 재시도 루프를 돌게 하지 않는다(`_ingest_stt_result`와 같은 원칙).
    """
    embedding = result.get("garment_embedding")
    if not embedding:
        return
    product_id = int(result["product_id"])
    try:
        embedding_store.save_garment_embedding(
            product_id=product_id,
            embedding=embedding,
            model_id=result.get("garment_embedding_model_id", "unknown"),
            category=_resolve_be_category(product_id),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[gateway] 의류 임베딩 저장 실패(product_id={result.get('product_id')}): {exc}")


def _without_garment_embedding(result: dict) -> dict:
    """적재를 시도한 뒤 `result:{id}`에 저장할 검수 결과 — 벡터만 뺀다(CH036 2-B).

    BE가 결과를 JSONB로 그대로 저장해 512개 실수가 상품마다 남던 것을 없앤다. BE·FE는 이
    필드를 읽지 않는다. 모델 id와 `embedding_source`는 남긴다(어떤 벡터가 적재됐는지 확인용).
    """
    return {key: value for key, value in result.items() if key != "garment_embedding"}


def _ingest_quality_attention_maps(result: dict) -> None:
    """검수 워커가 낸 `attention_maps[]`를 로그 테이블에 append한다(판단 근거 확인용, 성능/
    임계치 튜닝 시 다시 들여다보기 위함). `include_attention_maps`를 안 요청했으면 빈 리스트라
    조용히 넘어간다. AI 쪽 Redis 결과는 TTL(1시간) 뒤 사라지므로, 여기서 영구 로그로 옮긴다.

    저장 실패가 job 제출 자체를 실패로 만들면 안 된다(`_ingest_quality_embedding_result`와 같은
    원칙) — 로그 저장은 best-effort다.
    """
    attention_maps = result.get("attention_maps")
    if not attention_maps:
        return
    try:
        attention_map_store.save_attention_maps(
            product_id=int(result["product_id"]),
            inspection_id=result.get("inspection_id", ""),
            attention_maps=attention_maps,
        )
    except Exception as exc:  # noqa: BLE001
        print(
            f"[gateway] attention map 로그 저장 실패(product_id={result.get('product_id')}): {exc}"
        )


def _release_abandoned_job(job: Job) -> None:
    """워커가 끝내 결과를 내지 못한 job(만료·최종 실패)의 기능별 뒷정리.

    `chat_rag`는 답변을 기다리는 티켓을 서비스의 대기 목록(`_pending`)에 올려 두는데, 결과가
    오지 않으면 그 질문 묶음은 다시 접수되지 못한다. 여기서 대기를 풀어 다음 질문에서 다시
    접수되게 한다(CH037 1-B). 다른 기능은 할 일이 없다.
    """
    if job.type != "chat_rag":
        return
    from app.chat.service import get_chat_service  # 순환 import 방지(아래 함수와 같은 이유)

    ticket = job.payload.get("ticket")
    if ticket:
        get_chat_service().release_pending(ticket)


def _ingest_chat_rag_result(job: Job, result: dict) -> None:
    """`chat_rag` 워커 결과(검색+랭킹+그라운딩+생성을 이미 마친 상태)를 답변 저장소에 반영한다.

    지연 import: `app.chat.service`가 이 모듈의 `enqueue_job()`을 top-level에서 import하므로,
    여기서 `app.chat.service`를 top-level에서 import하면 순환 import가 된다.
    """
    from app.chat.schemas import AnswerSource, FaqAnswer
    from app.chat.service import get_chat_service

    service = get_chat_service()
    ticket = job.payload["ticket"]

    if not result.get("grounded"):
        service.mark_chat_rag_ungrounded(ticket)
        return

    try:
        # 근거 이탈 검사(CH042 1.5): 근거에 없는 숫자가 있으면 근거 원문으로 대신하고,
        # 확인할 수 없으면 답하지 않는다.
        checked = service.check_generated_answer(
            result["answer"], result.get("sources", []), job.payload.get("docs", [])
        )
        if checked is None:
            service.mark_chat_rag_ungrounded(ticket)
            return
        answer = FaqAnswer(
            ticket=ticket,
            live_id=job.payload["live_id"],
            question=job.payload["question"],
            cluster_size=job.payload["cluster_size"],
            answer=checked,
            grounded=True,
            grounding_score=result.get("grounding_score", 0.0),
            sources=[AnswerSource(**s) for s in result.get("sources", [])],
            created_at=datetime.now(UTC),
        )
        service.save_generated_answer(answer)
    except Exception as exc:  # noqa: BLE001
        print(f"[gateway] chat_rag 결과 저장 실패(ticket={ticket}): {exc}")
        service.mark_chat_rag_ungrounded(ticket)


@router.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


# ---------- 백엔드(Spring Boot)가 호출하는 쪽 ----------


def enqueue(feature: FeatureType, data: dict, *, ttl_seconds: float | None = None) -> Job:
    """job을 큐에 넣는다. 프로세스 안에서 job을 만들 때(채팅 서비스 등) 쓰는 함수다.

    `ttl_seconds`를 주면 그 시간 안에 워커가 가져가지 않은 job은 폴링 때 만료로 버려진다.
    HTTP 경로(`POST /ai/{feature}`)는 유효시간을 받지 않는다 — 쿼리 파라미터로 노출하지 않으려고
    라우트 함수와 분리했다.
    """
    job = new_job(feature, data, ttl_seconds=ttl_seconds)
    r.rpush(f"{QUEUE_PREFIX}{feature}", job.model_dump_json())
    store_job_result(job.job_id, "queued")
    return job


@router.post("/{feature}")
def enqueue_job(feature: FeatureType, data: dict):
    return {"job_id": enqueue(feature, data).job_id}


@router.get("/jobs/{job_id}")
def get_job_status(job_id: str):
    raw = r.get(f"{RESULT_PREFIX}{job_id}")
    if raw is None:
        raise HTTPException(status_code=404, detail="job not found or expired")
    body = json.loads(raw)
    # 워커가 전부 꺼져 있으면 poll 쪽 회수가 돌지 않는다. 조회하는 자리에서도 회수해서
    # BE 폴링이 죽은 워커의 `processing`을 계속 보지 않게 한다.
    if body.get("status") == "processing" and _reclaim_job_if_lease_expired(job_id):
        raw = r.get(f"{RESULT_PREFIX}{job_id}")
        if raw is not None:
            body = json.loads(raw)
    return body


@router.get("/workers/status")
def get_worker_status():
    """기능별 워커 가용성. **워커가 팀원 노트북이라 항상 떠 있지 않다.**

    워커가 없으면 job은 `queued`로 남아 있다가 TTL(1시간)에 조용히 만료된다. BE·FE가 그걸
    "처리 중"과 구별하려면 이 정보가 필요하다 — 상품 등록 화면에서 "지금 검수 가능/불가"를
    미리 알리거나, 폴링을 언제 포기할지 판단하는 데 쓴다.

    `online`은 최근 poll 기록이 살아 있다는 뜻일 뿐, 그 워커가 지금 한가하다는 보장은 아니다.
    `queued`는 대기 중인 job 수다.

    **다른 `/workers/*`와 달리 API 키를 요구하지 않는다.** 저 셋은 워커가 *호출하는* 쪽이라
    인증이 필요하지만, 이건 워커에 *대한* 정보를 BE·FE에 알려주는 용도다. 노출되는 건 기능
    목록·온라인 여부·대기 job 수뿐이고, 이걸 못 보면 FE가 "지금 검수 가능한지"를 표시할 수 없다.
    """
    features: dict[str, dict] = {}
    for feature in get_args(FeatureType):
        last_seen = r.get(f"{WORKER_SEEN_PREFIX}{feature}")
        features[feature] = {
            "online": last_seen is not None,
            "last_seen": last_seen,
            "queued": r.llen(f"{QUEUE_PREFIX}{feature}"),
        }
    return {"features": features, "checked_at": _now_iso()}


# ---------- 로컬 노트북 워커가 호출하는 쪽 ----------


@router.get("/workers/poll")
def poll_job(
    feature: FeatureType = Query(...), x_api_key: str | None = Header(default=None)
):  # noqa: B008
    _check_worker_key(x_api_key)

    # 생존 신호를 BLPOP **전에** 찍는다. 뒤에 찍으면 job이 없어 5초를 블로킹하는 동안
    # 키가 만료돼, 한가한 워커가 죽은 것처럼 보인다.
    r.set(f"{WORKER_SEEN_PREFIX}{feature}", _now_iso(), ex=WORKER_SEEN_TTL_SECONDS)

    # 임대가 지난 job을 먼저 큐 앞으로 되돌린다 — 이번 BLPOP에서 바로 꺼내 갈 수 있다.
    _reclaim_expired_leases(feature)

    # 만료된 job은 넘기지 않고 실패로 기록한 뒤 다음 job을 꺼낸다. 전체 대기 시간은 원래의
    # BLPOP 한 번과 같게 맞춘다(만료 job이 쌓여 있어도 폴링이 길어지지 않게).
    deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"job": None}
        item = r.blpop([f"{QUEUE_PREFIX}{feature}"], timeout=max(1, math.ceil(remaining)))
        if item is None:
            return {"job": None}

        _, raw_job = item
        job = json.loads(raw_job)
        parsed = Job.model_validate(job)
        # 회수 뒤 늦게 온 성공 보고로 이미 끝난 job의 사본이다. 만료 검사보다 먼저 봐야
        # 성공 결과를 `expired`로 덮어쓰지 않는다.
        if _current_status(parsed.job_id) == "success":
            print(
                f"[gateway] 이미 성공한 job의 사본을 건너뜀(type={feature}, job_id={parsed.job_id})"
            )
            continue
        if parsed.is_expired():
            _expire_job(parsed)
            continue

        # 임대를 먼저 쓴다 — `processing`이 보이는 순간에는 항상 회수할 본문이 있다.
        lease_until = _now_epoch() + PROCESSING_LEASE_SECONDS[feature]
        r.hset(
            f"{INFLIGHT_PREFIX}{feature}",
            parsed.job_id,
            json.dumps({"job": job, "lease_until": lease_until}, ensure_ascii=False),
        )
        store_job_result(job["job_id"], "processing")
        return {"job": job}


def _current_status(job_id: str) -> str | None:
    raw = r.get(f"{RESULT_PREFIX}{job_id}")
    return json.loads(raw).get("status") if raw is not None else None


def _parse_inflight(raw: str) -> tuple[Job, float]:
    entry = json.loads(raw)
    return Job.model_validate(entry["job"]), float(entry["lease_until"])


def _load_inflight(inflight_key: str, job_id: str, raw: str) -> tuple[Job, float] | None:
    """임대 항목을 읽는다. 깨진 항목은 로그를 남기고 지운 뒤 None이다.

    지우지 않으면 그 기능의 poll이 매번 같은 항목에서 500이 된다. 본문을 읽을 수 없으니
    회수할 수도 없다 — 결과 키는 `processing`으로 남아 워커의 결과 제출을 그대로 받고,
    결과가 오지 않으면 TTL(1시간) 뒤 사라진다.
    """
    try:
        return _parse_inflight(raw)
    except (ValueError, KeyError, TypeError) as exc:  # JSON·검증 오류는 ValueError 하위다
        print(
            f"[gateway] 읽을 수 없는 임대 항목을 지움(key={inflight_key}, job_id={job_id}): {exc}"
        )
        r.hdel(inflight_key, job_id)
        return None


def _reclaim_expired_leases(feature: str) -> None:
    """그 기능의 `inflight`에서 임대가 지난 job을 모두 회수한다."""
    now = _now_epoch()
    inflight_key = f"{INFLIGHT_PREFIX}{feature}"
    for job_id, raw in r.hgetall(inflight_key).items():
        loaded = _load_inflight(inflight_key, job_id, raw)
        if loaded is None:
            continue
        job, lease_until = loaded
        if lease_until <= now:
            _reclaim(feature, job_id, job)


def _reclaim_job_if_lease_expired(job_id: str) -> bool:
    """job 하나의 임대가 지났으면 회수한다. 회수했으면 True.

    결과 키에는 job 종류가 없어서 모든 기능의 `inflight`를 찾아본다(`processing`일 때만 부르고,
    기능 수만큼의 HGET이다). 항목이 없으면(배포 전에 꺼내 간 job, 큐를 거치지 않는 가격 책정
    job) 손대지 않는다.
    """
    for feature in get_args(FeatureType):
        inflight_key = f"{INFLIGHT_PREFIX}{feature}"
        raw = r.hget(inflight_key, job_id)
        if raw is None:
            continue
        loaded = _load_inflight(inflight_key, job_id, raw)
        if loaded is None:
            return False
        job, lease_until = loaded
        if lease_until > _now_epoch():
            return False
        return _reclaim(feature, job_id, job)
    return False


def _reclaim(feature: str, job_id: str, job: Job) -> bool:
    """임대가 지난 job을 되살린다. 회수했으면 True.

    `HDEL`이 1을 돌려준 호출만 회수한다 — poll·조회·결과 제출이 스레드풀에서 동시에 돌아도
    같은 job을 두 번 큐에 넣지 않는다(게이트웨이는 단일 프로세스라 이걸로 충분하다).
    """
    if r.hdel(f"{INFLIGHT_PREFIX}{feature}", job_id) != 1:
        return False
    if job.is_expired():
        _expire_job(job)
        return True

    job.retry_count += 1
    if job.retry_count > MAX_RETRY:
        print(f"[gateway] 임대 만료가 재시도 한도를 넘음(type={feature}, job_id={job_id})")
        r.rpush(DEAD_LETTER_KEY, job.model_dump_json())
        store_job_result(job_id, "failed", error="lease_expired")
        _release_abandoned_job(job)
    else:
        print(f"[gateway] 임대가 지난 job을 회수함(type={feature}, job_id={job_id})")
        # 큐 앞에 넣는다 — 이미 한 번 차례가 왔던 job이라 뒤에 줄 세우지 않는다.
        r.lpush(f"{QUEUE_PREFIX}{feature}", job.model_dump_json())
        store_job_result(job_id, "queued")
    return True


def _expire_job(job: Job) -> None:
    """유효시간이 지난 job을 실패(만료)로 기록하고 기능별 뒷정리를 한다."""
    print(f"[gateway] 만료된 job을 건너뜀(type={job.type}, job_id={job.job_id})")
    store_job_result(job.job_id, "failed", error="expired")
    _release_abandoned_job(job)


@router.post("/workers/result")
def submit_result(
    job: Job,
    status: str,
    result: dict | None = None,
    error: str | None = Body(default=None),
    worker_id: str | None = None,
    x_api_key: str | None = Header(default=None),
):
    _check_worker_key(x_api_key)
    inflight_key = f"{INFLIGHT_PREFIX}{job.type}"

    if status == "success":
        # 이미 회수된 job의 결과가 늦게 와도 받는다(결과 덮어쓰기·임베딩 upsert라 멱등).
        # 큐에 다시 들어간 사본은 poll이 꺼낼 때 건너뛴다.
        r.hdel(inflight_key, job.job_id)
        stored = result
        if job.type == "quality_check" and result is not None:
            _ingest_quality_embedding_result(result)
            _ingest_quality_attention_maps(result)
            stored = _without_garment_embedding(result)
        store_job_result(job.job_id, "success", result=stored, worker_id=worker_id)
        if job.type == "stt" and result is not None:
            _ingest_stt_result(result)
        elif job.type == "chat_rag" and result is not None:
            _ingest_chat_rag_result(job, result)
        return {"ok": True}

    if not _accept_failure_report(job, inflight_key):
        return {"ok": True}

    job.retry_count += 1
    if job.retry_count > MAX_RETRY:
        r.rpush(DEAD_LETTER_KEY, job.model_dump_json())
        store_job_result(job.job_id, "failed", error=error, worker_id=worker_id)
        _release_abandoned_job(job)
    else:
        # 다시 큐에 넣어도 `expires_at`은 그대로라, 유효시간이 지나면 다음 폴링에서 만료된다.
        r.rpush(f"{QUEUE_PREFIX}{job.type}", job.model_dump_json())
        store_job_result(job.job_id, "queued", worker_id=worker_id)

    return {"ok": True}


def _accept_failure_report(job: Job, inflight_key: str) -> bool:
    """실패 보고를 처리할지 가린다. 회수된 job의 보고가 늦게 오면 같은 job이 큐에 두 벌 생긴다.

    - 임대 항목이 있고 `retry_count`가 같다 → 지금 처리 중인 그 사본이다. 항목을 지우고 처리한다.
    - 항목이 있는데 `retry_count`가 다르다 → 회수 뒤 다른 워커가 처리 중이다. 무시한다.
    - 항목이 없다 → `processing`이면 배포 전에 꺼내 간 job이라 처리하고, 그 외(이미 회수돼
      `queued`, 끝난 `success`·`failed`, 결과 키 만료)는 무시한다.
    """
    raw = r.hget(inflight_key, job.job_id)
    # 깨진 항목은 지우고 "항목 없음"으로 본다 — 본문을 잃었으니 이 보고가 유일한 재시도 경로다.
    loaded = _load_inflight(inflight_key, job.job_id, raw) if raw is not None else None
    if loaded is not None:
        current, _ = loaded
        if current.retry_count != job.retry_count:
            print(
                f"[gateway] 회수된 사본의 실패 보고를 무시함(job_id={job.job_id}, "
                f"보고 retry_count={job.retry_count}, 처리 중 retry_count={current.retry_count})"
            )
            return False
        # 그 사이 회수됐으면 회수 쪽이 이미 다시 넣었다.
        return r.hdel(inflight_key, job.job_id) == 1

    status = _current_status(job.job_id)
    if status != "processing":
        print(
            f"[gateway] 처리 중이 아닌 job의 실패 보고를 무시함(job_id={job.job_id}, 상태={status})"
        )
        return False
    return True


@router.post("/workers/upload-image")
async def upload_result_image(
    prefix: str = Query(...),
    file: UploadFile = File(...),  # noqa: B008
    x_api_key: str | None = Header(default=None),
):
    """
    워커(노트북)가 만든 결과 이미지를 EC2 디스크에 저장한다.
    S3 권한이 없어서 쓰는 대체 경로 — 저장 후 Caddy가 서빙 가능한 URL을 돌려준다.
    """
    _check_worker_key(x_api_key)

    target_dir = os.path.join(RESULTS_DIR, prefix)
    os.makedirs(target_dir, exist_ok=True)

    filename = f"{uuid.uuid4().hex}.png"
    filepath = os.path.join(target_dir, filename)
    async with aiofiles.open(filepath, "wb") as f:
        await f.write(await file.read())

    url = f"{settings.public_base_url}/results/{prefix}/{filename}"
    return {"url": url}


@router.post("/workers/upload-json")
async def upload_result_json(
    prefix: str = Query(...),
    name: str = Query(...),
    data: dict | None = None,
    x_api_key: str | None = Header(default=None),
):
    """품질검수 리포트처럼 JSON 결과물을 저장할 때 쓰는 엔드포인트."""
    _check_worker_key(x_api_key)

    target_dir = os.path.join(RESULTS_DIR, prefix)
    os.makedirs(target_dir, exist_ok=True)

    filepath = os.path.join(target_dir, f"{name}.json")
    async with aiofiles.open(filepath, "w", encoding="utf-8") as f:
        await f.write(json.dumps(data, ensure_ascii=False))

    url = f"{settings.public_base_url}/results/{prefix}/{name}.json"
    return {"url": url}
