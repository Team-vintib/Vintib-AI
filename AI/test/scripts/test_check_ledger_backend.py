"""원장 점검 스크립트(`scripts/check_ledger_backend.py`) 테스트(CH046) — 인메모리 SQLite와 합성 수집물.

GMS·BE를 부르지 않는다.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app.pricing import ledger, registry, store
from app.pricing.schemas import CompItem
from scripts import check_ledger_backend as checker
from scripts import import_gms_observations as importer

NOW = datetime(2026, 12, 6, tzinfo=UTC)
CALLED_AT = "2026-12-04T05:00:00+00:00"


@pytest.fixture
def engine(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    monkeypatch.setattr(store, "get_vector_engine", lambda: engine)
    ledger.reset_index_cache()
    yield engine
    ledger.reset_index_cache()


def _grounded(rows: list[dict]) -> dict:
    return {
        "candidates": [
            {
                "content": {"parts": [{"text": json.dumps(rows, ensure_ascii=False)}]},
                "groundingMetadata": {"webSearchQueries": ["q"]},
            }
        ]
    }


def _record(query: str, prices: tuple[int, ...], called_at: str = CALLED_AT) -> dict:
    rows = [{"title": f"합성 매물 {i}", "price": p, "is_used": True} for i, p in enumerate(prices)]
    return {"query": query, "called_at": called_at, "ok": True, "response": _grounded(rows)}


def _capture(tmp_path, records: list[dict]):
    """합성 수집물 폴더. 시드 상품 2개 중 `alpha`만 원장에 시세가 있다."""
    (tmp_path / "inputs").mkdir()
    (tmp_path / "comps_raw.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", "utf-8"
    )
    products = [
        {"product_id": 1, "origin": "seed:1", "title": "테스트브랜드 alpha", "brand": None},
        {"product_id": 2, "origin": "seed:2", "title": "테스트브랜드 gamma", "brand": None},
    ]
    (tmp_path / "inputs" / "products.jsonl").write_text(
        "\n".join(json.dumps(p, ensure_ascii=False) for p in products) + "\n", "utf-8"
    )
    (tmp_path / "inputs" / "brands.jsonl").write_text(
        json.dumps({"brand_id": 7, "name": "테스트브랜드", "name_en": "Test Brand"}) + "\n", "utf-8"
    )
    return tmp_path


def _load(tmp_path, engine) -> None:
    importer.import_observations(
        tmp_path,
        init_schema=lambda: store.Base.metadata.create_all(engine),
        engine_factory=lambda: engine,
    )


def _by_name(checks: list[checker.Check]) -> dict[str, checker.Check]:
    return {check.name: check for check in checks}


_RECORDS = [_record("테스트브랜드 alpha", (30_000, 40_000)), _record("다른 상품 beta", (10_000,))]


def test_missing_table_fails(engine):
    checks, observations = checker.check_database(now=NOW)

    assert _by_name(checks)["테이블"].ok is False
    assert observations == []


def test_connection_failure_fails(monkeypatch):
    def _broken():
        raise RuntimeError("접속 실패")

    monkeypatch.setattr(store, "get_vector_engine", _broken)

    checks, _ = checker.check_database(now=NOW)

    assert _by_name(checks)["접속"].ok is False


def test_empty_ledger_fails(engine):
    store.Base.metadata.create_all(engine)

    checks, _ = checker.check_database(now=NOW)

    assert _by_name(checks)["원장 행"].ok is False


def test_only_other_sources_fails(engine):
    """원장에 GMS 웹검색이 아닌 행만 있으면 읽을 것이 없다."""
    store.Base.metadata.create_all(engine)
    item = CompItem(title="내부 매물", price=10_000, source="internal_text", is_used=True)
    store.save_observations("q1 alpha", "internal_text", [item])

    checks, _ = checker.check_database(now=NOW)

    assert _by_name(checks)["원장 행"].ok is False
    assert "internal_text 1" in _by_name(checks)["원장 행"].detail


def test_all_rows_expired_fails(tmp_path, engine):
    _load(_capture(tmp_path, _RECORDS), engine)
    later = NOW + timedelta(days=registry.LEDGER_MAX_AGE_DAYS + 30)

    checks, _ = checker.check_database(now=later)

    assert _by_name(checks)["유효 행"].ok is False


def test_loaded_ledger_passes_database_checks(tmp_path, engine):
    _load(_capture(tmp_path, _RECORDS), engine)

    checks, observations = checker.check_database(now=NOW)
    by_name = _by_name(checks)

    assert all(check.ok is not False for check in checks)
    assert len(observations) == 3
    assert "2027-06-02" in by_name["유효 행"].detail
    assert "색인 3행" in by_name["색인"].detail
    assert by_name["활성 백엔드"].ok is None


def test_capture_checks_pass_when_everything_is_loaded(tmp_path, engine):
    capture = _capture(tmp_path, _RECORDS)
    _load(capture, engine)
    _, observations = checker.check_database(now=NOW)

    checks, missing = checker.check_against_capture(capture, observations)
    by_name = _by_name(checks)

    assert by_name["적재 누락"].ok is True
    assert by_name["가격 산정"].ok is True
    assert "수집물 기준 1건 / DB 기준 1건" in by_name["가격 산정"].detail
    assert missing == []


def test_capture_checks_report_partial_load(tmp_path, engine):
    """수집물 일부만 적재됐으면 누락과 가격 산정 차이를 둘 다 잡는다."""
    capture = _capture(tmp_path, _RECORDS)
    store.Base.metadata.create_all(engine)
    item = CompItem(title="합성 매물 0", price=10_000, source="llm_web_search", is_used=True)
    store.save_observations(
        "다른 상품 beta", "llm_web_search", [item], fetched_at=datetime(2026, 12, 4, 5, tzinfo=UTC)
    )
    _, observations = checker.check_database(now=NOW)

    checks, missing = checker.check_against_capture(capture, observations)
    by_name = _by_name(checks)

    assert by_name["적재 누락"].ok is False
    assert "DB에 없는 행 2건" in by_name["적재 누락"].detail
    assert by_name["가격 산정"].ok is False
    assert missing == ["테스트브랜드 alpha"]


def test_extra_rows_in_database_do_not_fail(tmp_path, engine):
    """운영 DB에는 수집물에 없는 실제 관측이 더 있을 수 있다 — 누락이 아니다."""
    capture = _capture(tmp_path, _RECORDS)
    _load(capture, engine)
    item = CompItem(title="운영 관측", price=20_000, source="llm_web_search", is_used=True)
    store.save_observations("운영에서 검색한 상품", "llm_web_search", [item])
    _, observations = checker.check_database(now=NOW)

    checks, _ = checker.check_against_capture(capture, observations)

    assert all(check.ok is True for check in checks)


def test_main_exit_code(tmp_path, engine, capsys):
    capture = _capture(tmp_path, _RECORDS)

    assert checker.main(["--capture-dir", str(capture)]) == 1
    assert "[실패] 테이블" in capsys.readouterr().out

    _load(capture, engine)

    assert checker.main(["--capture-dir", str(capture)]) == 0
    assert "모두 통과" in capsys.readouterr().out
