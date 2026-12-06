"""개인화 상품 추천 서비스 — 저장소 조회와 `profile.py`를 잇는 조율만 한다.

흐름: 신호 가중치 → 신호 상품 임베딩 다건 조회 → 관심사 묶음 → 묶음별 벡터 최근접 → 병합.
라이브 추천(`recommend_lives`)은 신호 상품과 편성 상품의 임베딩을 한 번에 조회해 라이브별 점수를
낸다. 벡터 검색도 후보 테이블도 쓰지 않는다. 방송 상태·본인 방송 제외·폴백은 BE 몫이다.
AI는 무상태다. 회원 식별자도 판매상태도 모르고, "이 신호와 벡터 공간에서 가까운 후보 상품"만
답한다. 판매상태 재확인·본인 상품·판매자 다양성·폴백은 BE 몫이다(`docs/plans/BE/CH004-home-recommend.md`).

저장소 함수는 주입받는다. 테스트는 가짜로 갈아끼우고, 운영은 `embedding_store`를 쓴다.
벡터 DB 예외는 `VectorStoreUnavailable`로 바꿔 올리고 라우터가 503으로 매핑한다.

설계: `docs/plans/AI/CH035-personalized-rec-clip.md`, `docs/plans/AI/CH043-live-recommend.md`
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from functools import lru_cache

from sqlalchemy.exc import SQLAlchemyError

from app.recommend.personalize import embedding_store, profile
from app.recommend.personalize.schemas import (
    CandidateSyncResponse,
    LivePersonalizedItem,
    LivePersonalizedRequest,
    LivePersonalizedResponse,
    PersonalizedItem,
    PersonalizedRequest,
    PersonalizedResponse,
    SignalCoverage,
    SignalType,
    Strategy,
)

FetchEmbeddings = Callable[[Iterable[int]], dict[int, Sequence[float]]]
FindNearest = Callable[..., Sequence[embedding_store.NearestGarment]]
SyncCandidates = Callable[[Iterable[int]], embedding_store.CandidateSyncResult]
DeleteEmbedding = Callable[[int], bool]


class VectorStoreUnavailable(Exception):
    """벡터 DB(`postgres-vector`) 왕복 실패. 라우터가 503으로 바꾼다."""


class PersonalizeService:
    def __init__(
        self,
        fetch_embeddings: FetchEmbeddings = embedding_store.fetch_garment_embeddings,
        find_nearest: FindNearest = embedding_store.find_nearest,
        sync_candidates: SyncCandidates = embedding_store.sync_candidates,
        delete_embedding: DeleteEmbedding = embedding_store.delete_product_embedding,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._fetch_embeddings = fetch_embeddings
        self._find_nearest = find_nearest
        self._sync_candidates = sync_candidates
        self._delete_embedding = delete_embedding
        self._clock = clock

    def recommend(self, request: PersonalizedRequest) -> PersonalizedResponse:
        signals = [
            profile.Signal(product_id=s.product_id, type=s.type.value, occurred_at=s.occurred_at)
            for s in request.signals
        ]
        weighted = profile.weigh_signals(signals, now=self._clock())
        signal_ids = [ws.product_id for ws in weighted]

        vectors = self._call(self._fetch_embeddings, signal_ids) if signal_ids else {}
        coverage = SignalCoverage(
            received=len(signal_ids), embedded=sum(1 for pid in signal_ids if pid in vectors)
        )
        clusters = profile.build_clusters(weighted, vectors)
        if not clusters:
            return PersonalizedResponse(strategy=Strategy.none, items=[], signal_coverage=coverage)

        # 신호로 보낸 상품은 임베딩 유무와 관계없이 결과에서 뺀다.
        exclude = set(request.exclude_product_ids) | set(signal_ids)
        neighbors = [
            [
                profile.Neighbor(product_id=m.product_id, score=m.score, embedding=m.embedding)
                for m in self._call(
                    self._find_nearest,
                    cluster.centroid.tolist(),
                    request.k,
                    exclude_product_ids=sorted(exclude),
                    min_score=profile.MIN_SCORE,
                )
            ]
            for cluster in clusters
        ]
        ranked = profile.merge(clusters, neighbors, request.k, exclude_product_ids=exclude)
        items = [
            PersonalizedItem(
                product_id=r.product_id,
                score=round(r.score, 4),
                anchor_product_id=r.anchor_product_id,
                anchor_type=SignalType(r.anchor_type),
            )
            for r in ranked
        ]
        return PersonalizedResponse(
            strategy=Strategy.interaction, items=items, signal_coverage=coverage
        )

    def recommend_lives(self, request: LivePersonalizedRequest) -> LivePersonalizedResponse:
        signals = [
            profile.Signal(product_id=s.product_id, type=s.type.value, occurred_at=s.occurred_at)
            for s in request.signals
        ]
        weighted = profile.weigh_signals(signals, now=self._clock())
        signal_ids = [ws.product_id for ws in weighted]
        if not signal_ids:
            return LivePersonalizedResponse(
                strategy=Strategy.none,
                items=[],
                signal_coverage=SignalCoverage(received=0, embedded=0),
                lives_without_embedding=0,
            )

        lineup_ids = {pid for live in request.lives for pid in live.product_ids}
        vectors = self._call(self._fetch_embeddings, sorted(lineup_ids | set(signal_ids)))
        coverage = SignalCoverage(
            received=len(signal_ids), embedded=sum(1 for pid in signal_ids if pid in vectors)
        )
        clusters = profile.build_clusters(weighted, vectors)
        lives = [
            profile.LiveLineup(live_id=live.live_id, product_ids=live.product_ids)
            for live in request.lives
        ]
        ranked = profile.score_lives(clusters, weighted, lives, vectors, request.k)
        items = [
            LivePersonalizedItem(
                live_id=r.live_id,
                score=round(r.score, 4),
                matched_product_id=r.matched_product_id,
                anchor_product_id=r.anchor_product_id,
                anchor_type=SignalType(r.anchor_type),
            )
            for r in ranked
        ]
        # 신호 상품에 임베딩이 없어도, 그 상품 자체가 편성된 라이브는 추천할 수 있다.
        strategy = Strategy.interaction if clusters or items else Strategy.none
        without_embedding = sum(
            1 for live in request.lives if not any(pid in vectors for pid in live.product_ids)
        )
        return LivePersonalizedResponse(
            strategy=strategy,
            items=items,
            signal_coverage=coverage,
            lives_without_embedding=without_embedding if strategy is Strategy.interaction else 0,
        )

    def sync_candidates(self, product_ids: Iterable[int]) -> CandidateSyncResponse:
        result = self._call(self._sync_candidates, product_ids)
        return CandidateSyncResponse(
            candidates=result.candidates, without_embedding=result.without_embedding
        )

    def delete_embedding(self, product_id: int) -> bool:
        """상품 임베딩·후보 행을 지운다. 지운 임베딩이 있었는지를 돌려준다(없어도 정상)."""
        return self._call(self._delete_embedding, product_id)

    @staticmethod
    def _call(func, *args, **kwargs):
        try:
            return func(*args, **kwargs)
        except SQLAlchemyError as exc:
            raise VectorStoreUnavailable(str(exc)) from exc


@lru_cache
def get_personalize_service() -> PersonalizeService:
    """FastAPI 의존성 주입용 싱글턴. 테스트는 `app.dependency_overrides`로 교체한다."""
    return PersonalizeService()
