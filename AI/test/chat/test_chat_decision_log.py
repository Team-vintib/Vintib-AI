"""판정 기록기(`app/chat/decision_log.py`, CH042 2.18.1).

판정 경로를 막지 않아야 한다: 큐가 차면 버리고, 쓰기·삭제 실패는 삼킨다. DB에는 붙지 않는다.
"""

import threading
from datetime import UTC, datetime, timedelta

from app.chat.decision_log import ChatAgentDecision, DecisionLog, DecisionRecord

NOW = datetime(2026, 12, 7, 20, 0, tzinfo=UTC)


def _record(message_id: int = 1) -> DecisionRecord:
    return DecisionRecord(
        live_id=3,
        message_id=message_id,
        content="사이즈 뭐예요?",
        slot="size_label",
        detail=None,
        current_product_id=5,
        product_count=2,
        seconds_since_switch=12.0,
        named_product_id=None,
        outcome="ABSTAINED",
    )


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Store:
    def __init__(self, *, fail_write: bool = False, fail_purge: bool = False) -> None:
        self.batches: list[list[DecisionRecord]] = []
        self.purged: list[datetime] = []
        self.fail_write = fail_write
        self.fail_purge = fail_purge

    def write(self, records) -> None:
        if self.fail_write:
            raise ConnectionError("db down")
        self.batches.append(list(records))

    def purge(self, before: datetime) -> int:
        if self.fail_purge:
            raise ConnectionError("db down")
        self.purged.append(before)
        return 0


def _log(store: _Store, **kwargs) -> DecisionLog:
    return DecisionLog(store.write, store.purge, now=lambda: NOW, **kwargs)


def test_records_are_written_in_one_batch():
    store = _Store()
    log = _log(store)
    log.record(_record(1))
    log.record(_record(2))

    assert log.process_pending() == 2
    assert [[r.message_id for r in batch] for batch in store.batches] == [[1, 2]]


def test_full_queue_drops_instead_of_blocking():
    store = _Store()
    log = _log(store, queue_size=1)
    log.record(_record(1))
    log.record(_record(2))  # 막히지 않고 버린다

    assert log.dropped == 1
    log.process_pending()
    assert [r.message_id for r in store.batches[0]] == [1]


def test_write_failure_is_swallowed_and_the_batch_dropped():
    store = _Store(fail_write=True)
    log = _log(store)
    log.record(_record())

    assert log.process_pending() == 1  # 예외가 밖으로 나오지 않는다
    store.fail_write = False
    assert log.process_pending() == 0
    assert store.batches == []


def test_old_records_are_purged_once_a_day():
    store, clock = _Store(), _Clock()
    log = _log(store, retention_days=30, clock=clock)

    log.process_pending()
    log.process_pending()
    assert store.purged == [NOW - timedelta(days=30)]

    clock.now += 24 * 60 * 60
    log.process_pending()
    assert len(store.purged) == 2


def test_purge_failure_is_swallowed():
    store = _Store(fail_purge=True)
    log = _log(store)
    log.record(_record())
    log.process_pending()
    assert len(store.batches) == 1


def test_background_thread_writes_records():
    written = threading.Event()
    batches = []

    def write(records):
        batches.append(list(records))
        written.set()

    log = DecisionLog(write, lambda before: 0, now=lambda: NOW)
    log.start()
    log.start()  # 두 번 불러도 스레드는 하나
    log.record(_record(9))

    assert written.wait(timeout=5)
    assert batches[0][0].message_id == 9


def test_record_fields_match_the_table_columns():
    columns = {c.name for c in ChatAgentDecision.__table__.columns} - {"id"}
    assert columns == set(DecisionRecord.__dataclass_fields__)
