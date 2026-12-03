"""`embedding_store`의 후보 테이블·다건 조회·벡터 최근접 테스트 (CH035).

두 부류로 나뉜다.

- **SQLite(CI에서 그대로 돈다)**: 후보 동기화, 다건 임베딩 조회, 후보 필터의 의미. `Vector`
  컬럼은 SQLite에서도 생성·왕복된다.
- **PostgreSQL + pgvector(로컬 전용)**: 코사인 연산자(`<=>`)를 쓰는 `find_nearest()`와
  `find_similar(candidates_only=...)`. 설정의 `postgres-vector`에 접속하지 못하면 skip한다.
  운영 테이블을 건드리지 않도록 임시 스키마를 만들어 그 안에서만 돌고 끝나면 지운다.
"""

import uuid

import numpy as np
import pytest
from sqlalchemy import create_engine, insert, select, text
from sqlalchemy.exc import OperationalError

from app.recommend.personalize import embedding_store
from app.recommend.personalize.embedding_store import (
    EMBEDDING_DIM,
    Base,
    ProductGarmentEmbedding,
    ProductRecommendCandidate,
)


def _vec(*head: float) -> list[float]:
    """앞 몇 차원만 값을 준 512차원 단위 벡터."""
    arr = np.zeros(EMBEDDING_DIM)
    arr[: len(head)] = head
    return (arr / np.linalg.norm(arr)).tolist()


def _use_engine(monkeypatch, engine) -> None:
    monkeypatch.setattr(embedding_store, "get_vector_engine", lambda: engine)
    monkeypatch.setattr(embedding_store, "_candidate_table_ready", False)


def _insert_embeddings(engine, rows: dict[int, list[float]]) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(ProductGarmentEmbedding),
            [
                {"product_id": pid, "embedding": vec, "model_id": "test"}
                for pid, vec in rows.items()
            ],
        )


# --- SQLite -----------------------------------------------------------------


@pytest.fixture
def sqlite_engine(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'store.db'}")
    # 임베딩 테이블만 미리 만든다. 후보 테이블은 새 경로가 첫 사용 시 만들어야 한다.
    ProductGarmentEmbedding.__table__.create(engine)
    _use_engine(monkeypatch, engine)
    yield engine
    engine.dispose()


def _candidate_ids(engine) -> list[int]:
    with engine.connect() as conn:
        return sorted(conn.execute(select(ProductRecommendCandidate.product_id)).scalars())


def test_sync_creates_table_and_replaces_whole_set(sqlite_engine):
    _insert_embeddings(sqlite_engine, {1: _vec(1), 2: _vec(0, 1)})

    first = embedding_store.sync_candidates([1, 2, 3, 3])
    assert (first.candidates, first.without_embedding) == (3, 1)
    assert _candidate_ids(sqlite_engine) == [1, 2, 3]

    second = embedding_store.sync_candidates([2, 4])
    assert (second.candidates, second.without_embedding) == (2, 1)
    assert _candidate_ids(sqlite_engine) == [2, 4]


def test_sync_handles_more_ids_than_one_chunk(sqlite_engine, monkeypatch):
    monkeypatch.setattr(embedding_store, "_ID_CHUNK_SIZE", 3)
    # _chunks의 기본 인자는 정의 시점에 고정되므로 함수도 같이 바꾼다.
    original = embedding_store._chunks
    monkeypatch.setattr(embedding_store, "_chunks", lambda ids, size=3: original(ids, size))
    result = embedding_store.sync_candidates(range(1, 11))
    assert result.candidates == 10
    assert _candidate_ids(sqlite_engine) == list(range(1, 11))


def test_fetch_garment_embeddings_skips_missing(sqlite_engine, monkeypatch):
    _insert_embeddings(sqlite_engine, {1: _vec(1), 2: _vec(0, 1)})
    original = embedding_store._chunks
    monkeypatch.setattr(embedding_store, "_chunks", lambda ids, size=1: original(ids, size))

    found = embedding_store.fetch_garment_embeddings([2, 1, 99, 2])
    assert sorted(found) == [1, 2]
    assert len(found[1]) == EMBEDDING_DIM
    assert found[2] == pytest.approx(_vec(0, 1))
    assert embedding_store.fetch_garment_embeddings([]) == {}


def _filtered_ids(engine) -> list[int]:
    with engine.connect() as conn:
        stmt = select(ProductGarmentEmbedding.product_id).where(embedding_store._candidate_filter())
        return sorted(conn.execute(stmt).scalars())


def test_candidate_filter_is_open_until_first_sync(sqlite_engine):
    _insert_embeddings(sqlite_engine, {1: _vec(1), 2: _vec(0, 1), 3: _vec(1, 1)})
    embedding_store._ensure_candidate_table()
    assert _filtered_ids(sqlite_engine) == [1, 2, 3]

    embedding_store.sync_candidates([2, 3, 77])
    assert _filtered_ids(sqlite_engine) == [2, 3]


def test_delete_removes_embedding_and_candidate_together(sqlite_engine):
    _insert_embeddings(sqlite_engine, {1: _vec(1), 2: _vec(0, 1)})
    embedding_store.sync_candidates([1, 2])

    assert embedding_store.delete_product_embedding(1) is True
    assert _candidate_ids(sqlite_engine) == [2]
    with sqlite_engine.connect() as conn:
        left = conn.execute(select(ProductGarmentEmbedding.product_id)).scalars().all()
    assert left == [2]


def test_delete_missing_product_is_false_and_idempotent(sqlite_engine):
    _insert_embeddings(sqlite_engine, {1: _vec(1)})
    assert embedding_store.delete_product_embedding(99) is False
    assert embedding_store.delete_product_embedding(1) is True
    assert embedding_store.delete_product_embedding(1) is False


def test_delete_works_without_candidate_table(sqlite_engine):
    # sqlite_engine은 후보 테이블 없이 시작한다(첫 사용 시 만들어야 한다).
    _insert_embeddings(sqlite_engine, {1: _vec(1)})
    assert embedding_store.delete_product_embedding(1) is True


def test_init_schema_includes_candidate_table():
    assert "product_recommend_candidate" in Base.metadata.tables


# --- PostgreSQL + pgvector (로컬 전용) ----------------------------------------


@pytest.fixture
def pg_engine(monkeypatch):
    from app.core.db import _vector_db_url

    schema = f"test_ch035_{uuid.uuid4().hex[:8]}"
    engine = create_engine(
        _vector_db_url(),
        connect_args={"connect_timeout": 2, "options": f"-csearch_path={schema},public"},
    )
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError:
        engine.dispose()
        pytest.skip("postgres-vector에 접속할 수 없다(로컬 전용 테스트)")

    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector SCHEMA public"))
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        ProductGarmentEmbedding.__table__.create(conn)
    _use_engine(monkeypatch, engine)
    try:
        yield engine
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()


def test_pg_find_nearest_order_exclude_min_score(pg_engine):
    _insert_embeddings(
        pg_engine,
        {1: _vec(1, 0), 2: _vec(1, 0.2), 3: _vec(1, 0.5), 4: _vec(0, 1), 5: _vec(1, 0.1)},
    )
    result = embedding_store.find_nearest(_vec(1, 0), k=10, exclude_product_ids=[5], min_score=0.8)
    assert [m.product_id for m in result] == [1, 2, 3]
    assert result[0].score == pytest.approx(1.0, abs=1e-5)
    assert len(result[0].embedding) == EMBEDDING_DIM

    assert [m.product_id for m in embedding_store.find_nearest(_vec(1, 0), k=2)] == [1, 5]


def test_pg_find_nearest_respects_candidates(pg_engine):
    _insert_embeddings(pg_engine, {1: _vec(1, 0), 2: _vec(1, 0.2), 3: _vec(1, 0.5)})
    embedding_store.sync_candidates([2, 3])
    assert [m.product_id for m in embedding_store.find_nearest(_vec(1, 0), k=10)] == [2, 3]


def test_pg_find_similar_filter_is_opt_in(pg_engine):
    _insert_embeddings(pg_engine, {1: _vec(1, 0), 2: _vec(1, 0.2), 3: _vec(1, 0.5)})
    embedding_store.sync_candidates([3])

    # 기본값(가격 책정 경로)은 후보와 무관하게 팔린 상품까지 찾는다.
    assert [m.product_id for m in embedding_store.find_similar(1, 10)] == [2, 3]
    assert [m.product_id for m in embedding_store.find_similar(1, 10, candidates_only=True)] == [3]
