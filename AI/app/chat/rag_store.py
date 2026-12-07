"""RAG 지식베이스 저장소(`postgres-vector`, S15P11A108-375) — 저장/조회 DAO.

이 모듈은 **DB 왕복만** 한다. 임베딩 계산(torch 필요)은 여기서 하지 않는다 — `embedding`은
호출부가 이미 계산해서 넘겨준다(2단계 STT 워커가 KURE-v1로 계산). 검색·랭킹·그라운딩 판단·
생성은 3단계 `chat_rag` 워커가 `fetch_documents()`로 받은 후보 텍스트를 가지고 처리한다 —
여기서 벡터 유사도 연산(`<=>`)을 하지 않는 이유는 게이트웨이(`ai` 컨테이너)에 torch가 없고
(`mem_limit: 1g`), 방송 하나당 문서 수가 적어(수십~수백 건) 워커 쪽 인메모리 비교로 충분하기
때문이다.

`embedding` 컬럼은 지금 당장 검색에 쓰이지 않지만, 나중에 대규모(여러 방송을 넘나드는) 검색이
필요해지면 pgvector의 `<=>` 검색으로 바로 전환할 수 있도록 미리 채워 둔다.

**상품 문서(CH042 2단계).** BE가 상품 필드를 나눠 보내면(필드 seed) seed 문서에 `product_id`와 받은 필드
그대로(`card`, JSONB)를 함께 저장한다. 채팅 에이전트 1층은 `card`로 상품 카드를 만들고, 2층 워커는 지금처럼
`content`(AI가 만든 한 줄 문장)를 읽는다. 상품 설명은 같은 `product_id`의 `description` 문서 1건으로 따로 둔다.
같은 방송·상품으로 다시 오면 그 상품의 문서를 지우고 다시 넣는다(`replace_product_documents`).
카드를 따로 두는 테이블을 만들지 않은 이유: seed 문서와 카드가 늘 함께 바뀌고 함께 지워진다(편성 해제,
방송 종료). 한 행에 두면 둘이 어긋날 수 없다.

두 열은 기존 테이블에 더한 것이라 `create_all`로는 생기지 않는다. 운영 DB에서 `init_schema()`를 다시
돌리지 않아도 되게, 첫 DB 접근 때 한 번 `ALTER TABLE … ADD COLUMN IF NOT EXISTS`를 건다(`_ensure_schema`).

설계: .claude/plans/ai/007-pgvector-rag-storage.md, docs/plans/AI/CH042-chat-agent.md (2.2, 2.15)
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, Integer, String, Text, func, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from app.core.db import get_vector_engine

# nlpai-lab/KURE-v1은 BAAI/bge-m3 파인튜닝이라 출력 차원이 1024다. 3단계에서 실제 모델을
# 로드해 재확인하기 전까지는 이 값을 가정한다(TODO: 007 계획 "미결정 사항" 참고).
EMBEDDING_DIM = 1024

SourceType = Literal["stt", "seed", "description"]


class Base(DeclarativeBase):
    pass


class ChatRagDocument(Base):
    """방송(`live_id`) 하나에 속한 RAG 근거 문서 한 건 — 지금은 STT 전사문만 채운다."""

    __tablename__ = "chat_rag_document"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    live_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # 상품 문서(필드 seed의 seed 문서, 설명 문서)에만 있다. 전사문과 문장 seed는 None.
    product_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 필드 seed로 받은 상품 필드 그대로. seed 문서에만 있다.
    card: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)


# 기존 테이블에 더한 열. `create_all`은 이미 있는 테이블에 열을 더하지 않는다.
_ADDED_COLUMNS = (
    "ALTER TABLE chat_rag_document ADD COLUMN IF NOT EXISTS product_id INTEGER",
    "ALTER TABLE chat_rag_document ADD COLUMN IF NOT EXISTS card JSONB",
)
_schema_lock = threading.Lock()
_schema_ready = False


@dataclass(frozen=True)
class RagDocument:
    """DAO 반환용 — 워커에 그대로 넘길 수 있는 순수 데이터."""

    id: int
    live_id: int
    content: str
    created_at: datetime
    product_id: int | None = None
    card: dict[str, Any] | None = None


def _document(row: ChatRagDocument) -> RagDocument:
    return RagDocument(
        id=row.id,
        live_id=row.live_id,
        content=row.content,
        created_at=row.created_at,
        product_id=row.product_id,
        card=row.card,
    )


def _ensure_schema() -> None:
    """테이블과 더한 열이 없으면 만든다. 프로세스당 한 번만 DB에 확인한다."""
    global _schema_ready
    if _schema_ready:
        return
    with _schema_lock:
        if _schema_ready:
            return
        with get_vector_engine().begin() as conn:
            ChatRagDocument.__table__.create(conn, checkfirst=True)
            for statement in _ADDED_COLUMNS:
                conn.execute(text(statement))
        _schema_ready = True


def init_schema() -> None:
    """`CREATE EXTENSION vector` + 테이블 생성. 이미 있으면 아무 것도 안 한다(멱등).

    앱 기동 시 자동으로 불리지 않는다 — 다른 도메인(품질검수 등)도 DB 마이그레이션을 앱
    시작에 묶어 두지 않는 것과 같은 이유로, 배포/로컬 셋업 스크립트에서 명시적으로 호출한다.
    """
    engine = get_vector_engine()
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        Base.metadata.create_all(conn)
        for statement in _ADDED_COLUMNS:
            conn.execute(text(statement))


def save_document(
    live_id: int,
    source_type: SourceType,
    content: str,
    embedding: list[float] | None = None,
) -> int:
    """문서 한 건을 저장하고 id를 돌려준다."""
    _ensure_schema()
    with Session(get_vector_engine()) as session:
        row = ChatRagDocument(
            live_id=live_id, source_type=source_type, content=content, embedding=embedding
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        return row.id


def delete_for_live(live_id: int) -> int:
    """이 방송의 문서를 전부 지우고 지운 개수를 돌려준다.

    방송이 끝나면 그 라이브로는 더 이상 채팅을 못 쳐서(BE가 `INVALID_LIVE_STATE`로 막음)
    반복질문 자체가 다시 트리거될 일이 없다 — seed 문서가 그 시점부터 영구히 안 쓰이므로
    방송 종료 훅(BE `LiveCleanupHook`)에서 호출해 지운다(CH026 후속). 상품 카드도 seed 문서에 있어
    함께 지워진다.
    """
    _ensure_schema()
    with Session(get_vector_engine()) as session:
        result = session.execute(
            ChatRagDocument.__table__.delete().where(ChatRagDocument.live_id == live_id)
        )
        session.commit()
        return result.rowcount


def fetch_seed_documents(live_id: int, limit: int = 50) -> list[RagDocument]:
    """이 방송의 seed 문서(상품 편성 때 BE가 넣은 상품 정보)만 오래된 순으로 가져온다.

    채팅 에이전트 1층이 상품 카드로 읽는다(`app/chat/agent_card.py`, CH042). 필드 seed면 `card`가
    있다. 편성 순서를 유지하려고 오래된 순이다.
    """
    _ensure_schema()
    with Session(get_vector_engine()) as session:
        rows = session.execute(
            select(ChatRagDocument)
            .where(ChatRagDocument.live_id == live_id, ChatRagDocument.source_type == "seed")
            .order_by(ChatRagDocument.created_at.asc(), ChatRagDocument.id.asc())
            .limit(limit)
        ).scalars()
        return [_document(r) for r in rows]


def fetch_documents(live_id: int, limit: int = 200) -> list[RagDocument]:
    """이 방송(`live_id`)의 문서 후보를 최신순으로 가져온다. 벡터 연산 없음 — 랭킹은 호출부(워커) 몫."""
    _ensure_schema()
    with Session(get_vector_engine()) as session:
        rows = session.execute(
            select(ChatRagDocument)
            .where(ChatRagDocument.live_id == live_id)
            .order_by(ChatRagDocument.created_at.desc())
            .limit(limit)
        ).scalars()
        return [_document(r) for r in rows]


def replace_product_documents(
    live_id: int,
    product_id: int,
    content: str,
    card: dict[str, Any],
    description: str | None = None,
) -> int:
    """한 상품의 문서(seed 문서 + 있으면 설명 문서)를 바꾼다. seed 문서 id를 돌려준다.

    지우고 넣는 일을 한 트랜잭션에서 한다 — 중간에 실패해도 옛 문서와 새 문서가 섞이지 않는다.
    """
    _ensure_schema()
    table = ChatRagDocument.__table__
    with Session(get_vector_engine()) as session:
        session.execute(
            table.delete().where(table.c.live_id == live_id, table.c.product_id == product_id)
        )
        seed = ChatRagDocument(
            live_id=live_id, source_type="seed", content=content, product_id=product_id, card=card
        )
        session.add(seed)
        if description:
            session.add(
                ChatRagDocument(
                    live_id=live_id,
                    source_type="description",
                    content=description,
                    product_id=product_id,
                )
            )
        session.commit()
        session.refresh(seed)
        return seed.id


def delete_product_documents(live_id: int, product_id: int) -> int:
    """한 상품의 문서(카드 포함)를 지우고 지운 개수를 돌려준다. 편성 해제 때 BE가 부른다."""
    _ensure_schema()
    table = ChatRagDocument.__table__
    with Session(get_vector_engine()) as session:
        result = session.execute(
            table.delete().where(table.c.live_id == live_id, table.c.product_id == product_id)
        )
        session.commit()
        return result.rowcount
