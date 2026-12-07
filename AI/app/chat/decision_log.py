"""채팅 에이전트 1층 판정 기록(CH042 2.18.1).

1층 분류기가 항목을 잡은 질문마다 그때의 소개 중 상품, 상품 전환 뒤 지난 시간, 질문에서 이름으로 가린 상품,
판정 결과를 RAG DB(`chat_agent_decision`)에 남긴다. 여러 상품 방송에서 "상품 이름 없이 다른 상품을 묻는 질문"이
얼마나 오는지 재서(`scripts/report_chat_agent_decisions.py`), 이름 요구 설정(2.17)을 끌지 정하는 데 쓴다.

- 컨테이너 로그가 아니라 DB에 둔다. 배포 때 컨테이너가 다시 만들어지면 로그가 사라진다.
- **판정을 느리게 하거나 막지 않는다.** `record()`는 크기 제한이 있는 메모리 큐에 넣기만 한다. 한 스레드가 모아서
  쓴다. 큐가 차거나 DB가 실패하면 그 기록은 버리고 경고 로그만 남긴다.
- 방송 종료 때 지우지 않는다(측정은 방송이 끝난 뒤에 한다). 대신 보관 기간이 지난 행을 하루 한 번 지운다.
  질문 문장은 BE `chat_message`에 이미 있는 값이지만 한 벌 더 두는 것이라 기간을 정해 둔다.
- 테이블은 첫 쓰기 때 만든다(`CREATE TABLE IF NOT EXISTS`). 운영 DB에서 마이그레이션을 따로 돌리지 않는다.

설계: docs/plans/AI/CH042-chat-agent.md (2.18.1)
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import DateTime, Float, Integer, String, Text, delete, func, insert
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.db import get_vector_engine

logger = logging.getLogger(__name__)

_DAY_SECONDS = 24 * 60 * 60


class _Base(DeclarativeBase):
    pass


class ChatAgentDecision(_Base):
    __tablename__ = "chat_agent_decision"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )
    live_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    slot: Mapped[str] = mapped_column(String(32), nullable=False)
    detail: Mapped[str | None] = mapped_column(String(32), nullable=True)
    current_product_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    product_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 소개 중 상품이 바뀐 뒤 지난 초. 게이트웨이가 다시 뜬 뒤 처음 보는 방송이면 모른다(None).
    seconds_since_switch: Mapped[float | None] = mapped_column(Float, nullable=True)
    named_product_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 그때 편성된 상품 {상품 id: 제목}. 방송이 끝나면 RAG 문서가 지워지므로 사람 확인용으로 함께 남긴다.
    products: Mapped[dict[str, str] | None] = mapped_column(JSONB, nullable=True)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    answered_product_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


@dataclass(frozen=True)
class DecisionRecord:
    """판정 1건. 열 이름과 같다."""

    live_id: int
    message_id: int | None
    content: str
    slot: str
    detail: str | None
    current_product_id: int | None
    product_count: int | None
    seconds_since_switch: float | None
    named_product_id: int | None
    outcome: str
    answered_product_id: int | None = None
    source_id: str | None = None
    products: dict[str, str] | None = None
    created_at: datetime | None = None


_table_lock = threading.Lock()
_table_ready = False


def _ensure_table() -> None:
    global _table_ready
    if _table_ready:
        return
    with _table_lock:
        if _table_ready:
            return
        with get_vector_engine().begin() as conn:
            ChatAgentDecision.__table__.create(conn, checkfirst=True)
        _table_ready = True


def write_decisions(records: Sequence[DecisionRecord]) -> None:
    """판정 여러 건을 한 트랜잭션으로 넣는다."""
    if not records:
        return
    _ensure_table()
    rows = []
    for record in records:
        row = asdict(record)
        if row["created_at"] is None:
            del row["created_at"]  # DB 시각(server_default)을 쓴다
        rows.append(row)
    with get_vector_engine().begin() as conn:
        conn.execute(insert(ChatAgentDecision), rows)


def purge_decisions(before: datetime) -> int:
    """`before`보다 오래된 판정을 지우고 지운 수를 돌려준다."""
    _ensure_table()
    with get_vector_engine().begin() as conn:
        result = conn.execute(
            delete(ChatAgentDecision).where(ChatAgentDecision.created_at < before)
        )
    return result.rowcount or 0


class DecisionLog:
    """판정 기록기. `record()`는 막히지 않는다. 쓰기는 `start()`가 띄운 스레드가 한다."""

    def __init__(
        self,
        writer: Callable[[Sequence[DecisionRecord]], None] = write_decisions,
        purger: Callable[[datetime], int] = purge_decisions,
        *,
        queue_size: int = 1000,
        retention_days: int = 30,
        batch_size: int = 100,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._writer = writer
        self._purger = purger
        self._queue: queue.Queue[DecisionRecord] = queue.Queue(maxsize=queue_size)
        self._retention = timedelta(days=retention_days)
        self._batch_size = batch_size
        self._clock = clock
        self._now = now
        self._purged_at: float | None = None
        self._thread: threading.Thread | None = None
        self._thread_lock = threading.Lock()
        self.dropped = 0

    def record(self, record: DecisionRecord) -> None:
        """큐에 넣는다. 차 있으면 버린다."""
        try:
            self._queue.put_nowait(record)
        except queue.Full:
            self.dropped += 1
            if self.dropped == 1 or self.dropped % 100 == 0:
                logger.warning("판정 기록 큐가 차서 버림(누적 %s건)", self.dropped)

    def start(self) -> None:
        """쓰는 스레드를 띄운다(한 번만). 데몬 스레드라 프로세스 종료를 막지 않는다."""
        with self._thread_lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(
                target=self._run, name="chat-agent-decision-log", daemon=True
            )
            self._thread.start()

    def _run(self) -> None:
        while True:
            try:
                first = self._queue.get(timeout=60.0)
            except queue.Empty:
                self._purge_if_due()
                continue
            self._flush([first])

    def process_pending(self) -> int:
        """큐에 쌓인 것을 지금 쓴다(테스트·종료 때). 쓴 건수를 돌려준다."""
        batch: list[DecisionRecord] = []
        while True:
            try:
                batch.append(self._queue.get_nowait())
            except queue.Empty:
                break
        if batch:
            self._flush(batch)
        else:
            self._purge_if_due()
        return len(batch)

    def _flush(self, batch: list[DecisionRecord]) -> None:
        while len(batch) < self._batch_size:
            try:
                batch.append(self._queue.get_nowait())
            except queue.Empty:
                break
        try:
            self._writer(batch)
        except Exception:  # noqa: BLE001 — 기록 실패가 판정에 번지면 안 된다
            logger.warning("판정 기록 %s건 쓰기 실패 — 버림", len(batch), exc_info=True)
        self._purge_if_due()

    def _purge_if_due(self) -> None:
        moment = self._clock()
        if self._purged_at is not None and moment - self._purged_at < _DAY_SECONDS:
            return
        self._purged_at = moment
        try:
            removed = self._purger(self._now() - self._retention)
        except Exception:  # noqa: BLE001
            logger.warning("보관 기간 지난 판정 기록 삭제 실패", exc_info=True)
            return
        if removed:
            logger.info("보관 기간 지난 판정 기록 %s건 삭제", removed)
