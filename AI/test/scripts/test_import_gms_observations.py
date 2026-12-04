"""원장 적재 스크립트(`scripts/import_gms_observations.py`) 테스트(CH040) — 인메모리 SQLite, GMS 호출 없음."""

import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.pricing import store
from scripts import import_gms_observations as importer

CALLED_AT = "2026-12-01T03:04:05+00:00"


def _grounded(text: str) -> dict:
    return {
        "candidates": [
            {
                "content": {"parts": [{"text": text}]},
                "groundingMetadata": {"webSearchQueries": ["q"]},
            }
        ]
    }


@pytest.fixture
def engine(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    monkeypatch.setattr(store, "get_vector_engine", lambda: engine)
    return engine


def _write(tmp_path, records):
    path = tmp_path / "comps_raw.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", "utf-8")


def _record(query="리바이스 501", called_at=CALLED_AT, **overrides):
    record = {
        "query": query,
        "called_at": called_at,
        "ok": True,
        "response": _grounded(
            '[{"title": "리바이스 501 청바지", "price": 45000, "is_used": true},'
            ' {"title": "501 빈티지", "price": "60,000원"}]'
        ),
    }
    record.update(overrides)
    return record


def _run(tmp_path, engine, **kwargs):
    return importer.import_observations(
        tmp_path,
        init_schema=lambda: store.Base.metadata.create_all(engine),
        engine_factory=lambda: engine,
        **kwargs,
    )


def _count(engine) -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(store.PricingSearchObservation))


def test_inserts_rows_with_source_and_called_at(tmp_path, engine):
    _write(tmp_path, [_record()])
    counts = _run(tmp_path, engine)

    assert counts["inserted_rows"] == 2
    with Session(engine) as session:
        rows = session.execute(select(store.PricingSearchObservation)).scalars().all()
    assert {r.source for r in rows} == {"llm_web_search"}
    assert {r.price for r in rows} == {45_000, 60_000}
    expected = datetime(2026, 12, 1, 3, 4, 5, tzinfo=UTC)
    assert all(r.fetched_at.replace(tzinfo=UTC) == expected for r in rows)


def test_running_twice_keeps_row_count(tmp_path, engine):
    _write(tmp_path, [_record()])
    _run(tmp_path, engine)
    second = _run(tmp_path, engine)

    assert _count(engine) == 2
    assert second["skipped_existing"] == 1
    assert second["inserted_rows"] == 0


def test_same_query_different_call_time_is_a_new_observation(tmp_path, engine):
    _write(tmp_path, [_record(), _record(called_at="2026-12-02T00:00:00+00:00")])
    _run(tmp_path, engine)
    assert _count(engine) == 4


def test_unusable_records_skipped(tmp_path, engine):
    _write(
        tmp_path,
        [
            _record(ok=False, response=None),
            _record(query="no grounding", response={"candidates": [{"content": {"parts": []}}]}),
            _record(query="bad time", called_at="not-a-date"),
        ],
    )
    counts = _run(tmp_path, engine)
    assert counts["skipped_unusable"] == 3
    assert _count(engine) == 0


def test_dry_run_inserts_nothing(tmp_path, engine):
    _write(tmp_path, [_record()])
    counts = _run(tmp_path, engine, dry_run=True)
    assert counts["inserted_rows"] == 2
    assert not engine.dialect.has_table(engine.connect(), "pricing_search_observation")


def test_save_observations_default_fetched_at_unchanged(engine):
    from app.pricing.schemas import CompItem

    store.Base.metadata.create_all(engine)
    store.save_observations("q", "llm_web_search", [CompItem(title="t", price=1, source="x")])
    assert store.fetch_recent("q")[0].fetched_at is not None
