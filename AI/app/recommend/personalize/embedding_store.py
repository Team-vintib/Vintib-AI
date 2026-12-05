"""상품 의류 임베딩 저장소(`postgres-vector`) — 저장/조회 DAO.

`app/chat/rag_store.py`와 같은 패턴(같은 AI 전용 pgvector 인스턴스, `app/core/db.py`의
`get_vector_engine()`)을 그대로 따른다 — 이 모듈은 **DB 왕복만** 한다. 임베딩 계산(torch
필요)은 `worker/models/sam3/garment_embedding.py`가 이미 끝내서 넘겨준다.

`rag_store.py`의 `ChatRagDocument`와 다른 점 — **여기는 upsert다.** 품질검수는 상품 하나에
대해 재검수(재촬영 등)로 여러 번 돌 수 있는데, 그때마다 새 행이 쌓이면 안 되고 상품당 최신
임베딩 1개만 유지해야 한다(추천은 "이 상품의 지금 임베딩"이 필요하지, 이력이 필요하지 않다).

`find_similar()`가 실제 조회·서빙 로직이다 — `app/recommend/similar/service.py`가 이걸 쓴다.
pgvector의 코사인 거리 연산자(`<=>`)를 이 프로젝트에서 처음 실시간 쿼리로 쓰는 곳이다(CH020은
"동일 상품" 판별에 이 방식이 안 맞아 의도적으로 안 썼다 — 여긴 다른 목적).

**추천 후보 테이블(`product_recommend_candidate`, CH035).** 임베딩 테이블에는 판매상태가 없어서,
팔린 상품이 쌓일수록 최근접 결과가 팔린 상품으로 채워진다. BE 배치가 노출 가능 상품 id 전체를
`sync_candidates()`로 넘기면 추천·유사 상품 검색이 그 안에서만 고른다. 임베딩 테이블을 바꾸지 않고
별도 테이블에 두는 이유는 운영 DB 마이그레이션 없이 기존 조회(가격 책정·백필)를 그대로 두기
위해서다. 후보 테이블이 비어 있으면(한 번도 동기화되지 않았으면) 전체를 후보로 본다.

설계: `docs/plans/AI/CH020-internal-clip-price-comps.md`(zero-shot 선택 근거),
`docs/plans/AI/CH035-personalized-rec-clip.md`(후보 테이블·다건 조회·벡터 최근접),
`worker/models/sam3/garment_embedding.py`(임베딩 계산)
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    ColumnElement,
    DateTime,
    Engine,
    Integer,
    String,
    delete,
    exists,
    func,
    insert as generic_insert,
    or_,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from app.core.db import get_vector_engine

# fashion-clip / CLIP ViT-B/32 projection_dim. worker/models/sam3/garment_embedding.py의
# EMBEDDING_DIM과 반드시 같아야 한다.
EMBEDDING_DIM = 512

# 노출 가능한 판매 상태. BE 배치가 후보 동기화 대상으로 고르는 상태와 같다(docs/plans/BE/CH004-home-recommend.md).
# `scripts/backfill_garment_embeddings.py`도 백필 대상을 이것으로 고른다.
VISIBLE_SALE_STATUS = frozenset({"ON_SALE", "AUCTION_SCHEDULED", "AUCTION_IN_PROGRESS"})

# `IN (...)` 한 번에 넣는 id 수. PostgreSQL 바인드 파라미터 한도(65,535개)보다 충분히 작게 둔다.
_ID_CHUNK_SIZE = 10_000


class Base(DeclarativeBase):
    pass


class ProductGarmentEmbedding(Base):
    """상품(`product_id`) 하나의 최신 의류 임베딩. `product_id`는 유니크 — 재검수 시 덮어쓴다."""

    __tablename__ = "product_garment_embedding"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(Integer, nullable=False, unique=True, index=True)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM), nullable=False)
    model_id: Mapped[str] = mapped_column(String(128), nullable=False)
    # 품질검수 payload의 GarmentCategory 값(예: "TOP_KNIT"). nullable — 이 컬럼 추가 이전에
    # 저장된 행은 값이 없고, category 필터를 안 쓰는 조회엔 영향 없다.
    category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class ProductRecommendCandidate(Base):
    """추천 후보로 노출 가능한 상품 id. `sync_candidates()`가 통째로 교체한다."""

    __tablename__ = "product_recommend_candidate"

    product_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


@dataclass(frozen=True)
class GarmentEmbeddingRecord:
    """DAO 반환용 — 순수 데이터."""

    product_id: int
    embedding: list[float]
    model_id: str
    updated_at: datetime


@dataclass(frozen=True)
class SimilarGarmentMatch:
    """`find_similar()` 결과 한 건 — 코사인 유사도(거리의 역, 1에 가까울수록 유사)."""

    product_id: int
    score: float


def init_schema() -> None:
    """`CREATE EXTENSION vector` + 테이블 생성. 이미 있으면 아무 것도 안 한다(멱등).

    `rag_store.py`와 동일하게 앱 기동에 안 묶는다 — 배포/로컬 셋업 스크립트에서 명시적으로
    호출한다. 후보 테이블(`product_recommend_candidate`)도 같은 `Base`라 함께 만들어진다.
    """
    engine = get_vector_engine()
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        Base.metadata.create_all(conn)


def save_garment_embedding(
    product_id: int,
    embedding: list[float],
    model_id: str,
    category: str | None = None,
) -> None:
    """상품 하나의 임베딩을 upsert한다 — 같은 `product_id`가 이미 있으면 덮어쓴다(재검수)."""
    with Session(get_vector_engine()) as session:
        stmt = insert(ProductGarmentEmbedding).values(
            product_id=product_id, embedding=embedding, model_id=model_id, category=category
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[ProductGarmentEmbedding.product_id],
            set_={
                "embedding": stmt.excluded.embedding,
                "model_id": stmt.excluded.model_id,
                "category": stmt.excluded.category,
                "updated_at": func.now(),
            },
        )
        session.execute(stmt)
        session.commit()


def fetch_garment_embedding(product_id: int) -> GarmentEmbeddingRecord | None:
    """상품 하나의 최신 임베딩을 가져온다. 없으면 `None`."""
    with Session(get_vector_engine()) as session:
        row = session.execute(
            select(ProductGarmentEmbedding).where(ProductGarmentEmbedding.product_id == product_id)
        ).scalar_one_or_none()
        if row is None:
            return None
        return GarmentEmbeddingRecord(
            product_id=row.product_id,
            embedding=list(row.embedding),
            model_id=row.model_id,
            updated_at=row.updated_at,
        )


def find_similar(
    product_id: int,
    k: int,
    category: str | None = None,
    candidates_only: bool = False,
) -> list[SimilarGarmentMatch]:
    """`product_id` 상품과 코사인 거리가 가까운 순으로 최대 `k`개를 돌려준다.

    대상 상품 자체에 임베딩이 없으면(품질검수 미완료·옷 미검출) 빈 리스트 — 에러가 아니다,
    호출부(`app/recommend/similar/service.py`)가 "아직 추천 불가"로 정상 처리한다.
    `category`를 주면 그 값이 일치하는 상품으로만 후보를 좁힌다(카테고리 컬럼이 없던 시절에
    저장된 행은 `category is None`이라 이 필터에 걸리지 않는다 — 의도된 동작).

    `candidates_only=True`면 추천 후보 테이블에 있는 상품만 고른다(유사 상품 서빙용). 기본값이
    꺼져 있는 이유는 가격 책정의 내부 시세 비교(`app/pricing/comps.py`)가 같은 함수로 **팔린
    상품**을 찾기 때문이다.
    """
    if candidates_only:
        _ensure_candidate_table()
    with Session(get_vector_engine()) as session:
        query_embedding = session.execute(
            select(ProductGarmentEmbedding.embedding).where(
                ProductGarmentEmbedding.product_id == product_id
            )
        ).scalar_one_or_none()
        if query_embedding is None:
            return []

        distance = ProductGarmentEmbedding.embedding.cosine_distance(query_embedding)
        stmt = (
            select(ProductGarmentEmbedding.product_id, distance.label("distance"))
            .where(ProductGarmentEmbedding.product_id != product_id)
            .order_by(distance)
            .limit(k)
        )
        if category is not None:
            stmt = stmt.where(ProductGarmentEmbedding.category == category)
        if candidates_only:
            stmt = stmt.where(_candidate_filter())

        rows = session.execute(stmt).all()
        return [
            SimilarGarmentMatch(product_id=row.product_id, score=round(1 - row.distance, 4))
            for row in rows
        ]


# ---------------------------------------------------------------------------
# 추천 후보·다건 조회·벡터 최근접 (CH035)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CandidateSyncResult:
    """`sync_candidates()` 결과 — 후보 수와, 그중 임베딩이 없는 상품 수(백필 필요량)."""

    candidates: int
    without_embedding: int


@dataclass(frozen=True)
class NearestGarment:
    """`find_nearest()` 결과 한 건. 앵커 계산에 쓰도록 상품 벡터를 함께 싣는다."""

    product_id: int
    score: float  # 코사인 유사도
    embedding: list[float]


_candidate_table_lock = threading.Lock()
_candidate_table_ready = False


def _ensure_candidate_table() -> None:
    """후보 테이블이 없으면 만든다. 프로세스당 한 번만 DB에 확인한다.

    `init_schema()`를 다시 돌리지 않은 운영 DB에서도 새 경로가 바로 동작하게 하기 위해서다.
    기존 임베딩 테이블은 건드리지 않는다.
    """
    global _candidate_table_ready
    if _candidate_table_ready:
        return
    with _candidate_table_lock:
        if _candidate_table_ready:
            return
        with get_vector_engine().begin() as conn:
            ProductRecommendCandidate.__table__.create(conn, checkfirst=True)
        _candidate_table_ready = True


def _candidate_filter() -> ColumnElement[bool]:
    """ "후보 테이블이 비어 있거나, 그 상품이 후보 테이블에 있다"."""
    candidate = ProductRecommendCandidate
    return or_(
        ~exists(select(candidate.product_id)),
        exists(
            select(candidate.product_id).where(
                candidate.product_id == ProductGarmentEmbedding.product_id
            )
        ),
    )


def _chunks(ids: Sequence[int], size: int = _ID_CHUNK_SIZE) -> Iterable[Sequence[int]]:
    for start in range(0, len(ids), size):
        yield ids[start : start + size]


def sync_candidates(product_ids: Iterable[int]) -> CandidateSyncResult:
    """후보 목록을 통째로 교체한다(한 트랜잭션). 중복 id는 하나로 친다.

    빈 목록을 넘기면 테이블이 비어 "전체가 후보"인 상태로 돌아간다 — API 스키마가 빈 배열을
    422로 막으므로 운영 경로에서는 일어나지 않는다.
    """
    unique_ids = sorted(set(product_ids))
    _ensure_candidate_table()
    candidate = ProductRecommendCandidate
    engine: Engine = get_vector_engine()
    with engine.begin() as conn:
        conn.execute(delete(candidate))
        # 행마다 파라미터가 따로 묶이는 executemany라 바인드 한도와 무관하지만, 한 번에 싣는
        # 리스트 크기를 줄이려고 나눠 넣는다.
        for chunk in _chunks(unique_ids):
            conn.execute(generic_insert(candidate), [{"product_id": pid} for pid in chunk])
        without_embedding = conn.execute(
            select(func.count())
            .select_from(candidate)
            .where(
                ~exists(
                    select(ProductGarmentEmbedding.product_id).where(
                        ProductGarmentEmbedding.product_id == candidate.product_id
                    )
                )
            )
        ).scalar_one()
    return CandidateSyncResult(candidates=len(unique_ids), without_embedding=int(without_embedding))


def fetch_garment_embeddings(product_ids: Iterable[int]) -> dict[int, list[float]]:
    """여러 상품의 임베딩을 한 번에 가져온다. 임베딩이 없는 id는 결과에서 빠진다."""
    unique_ids = sorted(set(product_ids))
    result: dict[int, list[float]] = {}
    if not unique_ids:
        return result
    with Session(get_vector_engine()) as session:
        for chunk in _chunks(unique_ids):
            rows = session.execute(
                select(ProductGarmentEmbedding.product_id, ProductGarmentEmbedding.embedding).where(
                    ProductGarmentEmbedding.product_id.in_(chunk)
                )
            ).all()
            for row in rows:
                result[row.product_id] = [float(x) for x in row.embedding]
    return result


def find_nearest(
    embedding: Sequence[float],
    k: int,
    exclude_product_ids: Iterable[int] = (),
    min_score: float | None = None,
) -> list[NearestGarment]:
    """벡터 하나와 코사인 거리가 가까운 후보 상품을 최대 `k`개 돌려준다.

    후보 필터는 항상 적용한다. `min_score`(코사인 유사도 하한)를 주면 그보다 먼 상품은 버린다.
    `exclude_product_ids`는 개인화 요청 기준 최대 600건(제외 500 + 신호 100)이라 한 번의
    `NOT IN`으로 충분하다.
    """
    _ensure_candidate_table()
    excluded = sorted(set(exclude_product_ids))
    vector = [float(x) for x in embedding]
    with Session(get_vector_engine()) as session:
        distance = ProductGarmentEmbedding.embedding.cosine_distance(vector)
        stmt = (
            select(
                ProductGarmentEmbedding.product_id,
                ProductGarmentEmbedding.embedding,
                distance.label("distance"),
            )
            .where(_candidate_filter())
            .order_by(distance, ProductGarmentEmbedding.product_id)
            .limit(k)
        )
        if excluded:
            stmt = stmt.where(ProductGarmentEmbedding.product_id.not_in(excluded))
        if min_score is not None:
            stmt = stmt.where(distance <= 1 - min_score)
        rows = session.execute(stmt).all()
    return [
        NearestGarment(
            product_id=row.product_id,
            score=float(1 - row.distance),
            embedding=[float(x) for x in row.embedding],
        )
        for row in rows
    ]


def delete_product_embedding(product_id: int) -> bool:
    """상품 하나의 임베딩과 추천 후보 행을 한 트랜잭션으로 지운다(CH038).

    임베딩 행을 지웠는지를 돌려준다. 없는 상품이면 `False`이고 예외는 아니다(멱등). 후보 테이블이
    아직 없는 DB에서도 동작하도록 먼저 만든다. `SQLAlchemyError`는 잡지 않는다 — 서비스가
    `VectorStoreUnavailable`로 바꾼다.
    """
    _ensure_candidate_table()
    with Session(get_vector_engine()) as session:
        session.execute(
            delete(ProductRecommendCandidate).where(
                ProductRecommendCandidate.product_id == product_id
            )
        )
        result = session.execute(
            delete(ProductGarmentEmbedding).where(ProductGarmentEmbedding.product_id == product_id)
        )
        session.commit()
    return result.rowcount > 0
