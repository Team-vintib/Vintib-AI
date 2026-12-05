"""개인화 추천 API 레이어 — BE 야간 배치 전용(내부망, Caddy 라우트 없음).

- `PUT /recommend/products/candidates`: 노출 가능 상품 id 전체로 추천 후보를 교체한다.
- `POST /recommend/products/personalized`: 회원 1명의 행동 신호로 추천 후보를 계산한다.
- `DELETE /recommend/products/{product_id}/embedding`: 상품 임베딩·후보 행을 지운다(204, 멱등).
- `POST /recommend/lives/personalized`: 회원 1명의 행동 신호로 라이브에 점수를 매긴다.

요청 검증·응답 변환만 하고 로직은 service에 위임한다. 쓸 수 있는 신호가 없는 것은 정상
경로(200, `strategy: "none"`)이고, 벡터 DB 장애만 503이다. 응답은 BE 봉투 없이 그대로 내려간다.

설계: `docs/plans/AI/CH035-personalized-rec-clip.md`, `docs/plans/AI/CH043-live-recommend.md`
"""

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status

from app.recommend.personalize.schemas import (
    CandidateSyncRequest,
    CandidateSyncResponse,
    LivePersonalizedRequest,
    LivePersonalizedResponse,
    PersonalizedRequest,
    PersonalizedResponse,
)
from app.recommend.personalize.service import (
    PersonalizeService,
    VectorStoreUnavailable,
    get_personalize_service,
)

router = APIRouter()

_VECTOR_DB_UNAVAILABLE = "vector store unavailable"


@router.post("/products/personalized", response_model=PersonalizedResponse)
def recommend_personalized(
    body: PersonalizedRequest,
    service: PersonalizeService = Depends(get_personalize_service),
) -> PersonalizedResponse:
    try:
        return service.recommend(body)
    except VectorStoreUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, _VECTOR_DB_UNAVAILABLE) from exc


@router.post("/lives/personalized", response_model=LivePersonalizedResponse)
def recommend_lives_personalized(
    body: LivePersonalizedRequest,
    service: PersonalizeService = Depends(get_personalize_service),
) -> LivePersonalizedResponse:
    try:
        return service.recommend_lives(body)
    except VectorStoreUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, _VECTOR_DB_UNAVAILABLE) from exc


@router.put("/products/candidates", response_model=CandidateSyncResponse)
def sync_candidates(
    body: CandidateSyncRequest,
    service: PersonalizeService = Depends(get_personalize_service),
) -> CandidateSyncResponse:
    try:
        return service.sync_candidates(body.product_ids)
    except VectorStoreUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, _VECTOR_DB_UNAVAILABLE) from exc


@router.delete("/products/{product_id}/embedding", status_code=status.HTTP_204_NO_CONTENT)
def delete_embedding(
    product_id: int = Path(gt=0),
    service: PersonalizeService = Depends(get_personalize_service),
) -> Response:
    """지운 게 없어도 204다(멱등). BE가 상품 삭제 커밋 뒤에 부른다."""
    try:
        service.delete_embedding(product_id)
    except VectorStoreUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, _VECTOR_DB_UNAVAILABLE) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
