"""관측 원장 읽기 — 색인·조회 규칙 검증(CH043). 합성 행만 쓴다. DB·네트워크에 닿지 않는다."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app.pricing import ledger, registry, store
from app.pricing.schemas import CompItem
from app.pricing.store import Observation

_NOW = datetime(2026, 12, 6, tzinfo=UTC)
_COLLECTED = datetime(2026, 12, 4, 5, 0, tzinfo=UTC)


def _obs(
    query: str,
    price: int = 30_000,
    *,
    url: str = "",
    is_used: bool | None = True,
    fetched_at: datetime = _COLLECTED,
) -> Observation:
    return Observation(
        item=CompItem(
            title="합성 매물", price=price, source="llm_web_search", url=url, is_used=is_used
        ),
        fetched_at=fetched_at,
        query=query,
    )


def _find(index: ledger.LedgerIndex, query: str, *, limit: int = 10) -> list[Observation]:
    return index.find(query, now=_NOW, max_age_days=registry.LEDGER_MAX_AGE_DAYS, limit=limit)


def test_query_key_ignores_case_spacing_and_order():
    assert ledger.query_key("테스트브랜드  Alpha 니트") == ledger.query_key(
        "니트 alpha 테스트브랜드"
    )


def test_find_matches_same_token_set():
    index = ledger.LedgerIndex([_obs("테스트브랜드 Alpha 니트")])

    assert len(_find(index, "alpha 니트 테스트브랜드")) == 1


def test_find_does_not_match_subset_or_superset():
    """토큰 집합이 같아야 한다. 일부만 겹치는 검색어는 다른 상품일 수 있다."""
    index = ledger.LedgerIndex([_obs("테스트브랜드 alpha 니트")])

    assert _find(index, "테스트브랜드 alpha") == []
    assert _find(index, "테스트브랜드 alpha 니트 블루") == []


def test_find_skips_rows_older_than_max_age():
    old = _NOW - timedelta(days=registry.LEDGER_MAX_AGE_DAYS + 1)
    index = ledger.LedgerIndex([_obs("q1 alpha", fetched_at=old), _obs("q1 alpha", price=50_000)])

    found = _find(index, "q1 alpha")

    assert [obs.item.price for obs in found] == [50_000]


def test_find_treats_naive_timestamps_as_utc():
    """SQLite는 tz 정보 없이 돌려준다."""
    index = ledger.LedgerIndex([_obs("q1 alpha", fetched_at=_COLLECTED.replace(tzinfo=None))])

    assert len(_find(index, "q1 alpha")) == 1


def test_find_drops_confirmed_new_items_but_keeps_unknown():
    index = ledger.LedgerIndex(
        [
            _obs("q1 alpha", price=10_000, is_used=False),
            _obs("q1 alpha", price=20_000, is_used=None),
            _obs("q1 alpha", price=30_000, is_used=True),
        ]
    )

    assert sorted(obs.item.price for obs in _find(index, "q1 alpha")) == [20_000, 30_000]


def test_find_uses_same_url_once_and_keeps_newest():
    older = _COLLECTED - timedelta(days=1)
    index = ledger.LedgerIndex(
        [
            _obs("q1 alpha", price=10_000, url="https://example.com/1", fetched_at=older),
            _obs("q1 alpha", price=12_000, url="https://example.com/1"),
            _obs("q1 alpha", price=20_000, url="https://example.com/2"),
        ]
    )

    assert sorted(obs.item.price for obs in _find(index, "q1 alpha")) == [12_000, 20_000]


def test_find_keeps_rows_without_url_as_distinct():
    index = ledger.LedgerIndex([_obs("q1 alpha", price=10_000), _obs("q1 alpha", price=11_000)])

    assert len(_find(index, "q1 alpha")) == 2


def test_find_respects_limit():
    index = ledger.LedgerIndex([_obs("q1 alpha", price=1_000 * i) for i in range(1, 8)])

    assert len(_find(index, "q1 alpha", limit=3)) == 3


def test_lookup_prefers_first_product_candidate():
    index = ledger.LedgerIndex(
        [_obs("테스트브랜드 alpha 니트", price=40_000), _obs("테스트브랜드 alpha", price=10_000)]
    )

    found = ledger.lookup(
        product_queries=["테스트브랜드 alpha 니트", "테스트브랜드 alpha"],
        grid_queries=[],
        limit=10,
        now=_NOW,
        index=index,
    )

    assert found is not None
    assert found.stage == "product"
    assert [item.price for item in found.items] == [40_000]
    assert found.collected_on == _COLLECTED.date()


def test_lookup_falls_through_product_candidates():
    """수집 때의 카테고리와 요청의 카테고리가 달라도 카테고리를 뺀 후보로 찾는다."""
    index = ledger.LedgerIndex([_obs("테스트브랜드 alpha", price=10_000)])

    found = ledger.lookup(
        product_queries=["테스트브랜드 alpha 자켓", "테스트브랜드 alpha"],
        grid_queries=[],
        limit=10,
        now=_NOW,
        index=index,
    )

    assert found is not None
    assert found.stage == "product"


def test_lookup_uses_grid_only_with_enough_rows():
    two = ledger.LedgerIndex([_obs("테스트브랜드 니트", price=p) for p in (10_000, 20_000)])
    three = ledger.LedgerIndex(
        [_obs("테스트브랜드 니트", price=p) for p in (10_000, 20_000, 30_000)]
    )
    kwargs = {
        "product_queries": ["테스트브랜드 alpha 니트"],
        "grid_queries": ["testbrand 니트", "테스트브랜드 니트"],
        "limit": 10,
        "now": _NOW,
    }

    assert ledger.lookup(index=two, **kwargs) is None
    found = ledger.lookup(index=three, **kwargs)
    assert found is not None
    assert found.stage == "brand_category"
    assert len(found.items) == 3


def test_lookup_treats_broad_match_as_brand_category():
    """상품 후보의 토큰 집합이 브랜드×카테고리 검색어와 같으면 같은 상품 단계에서 쓰지 않는다."""
    thin = ledger.LedgerIndex([_obs("테스트브랜드 니트", price=10_000)])
    enough = ledger.LedgerIndex(
        [_obs("테스트브랜드 니트", price=p) for p in (10_000, 20_000, 30_000)]
    )
    kwargs = {
        "product_queries": ["니트 테스트브랜드"],
        "grid_queries": [],
        "broad_queries": ["테스트브랜드 니트", "테스트브랜드 자켓"],
        "limit": 10,
        "now": _NOW,
    }

    assert ledger.lookup(index=thin, **kwargs) is None
    found = ledger.lookup(index=enough, **kwargs)
    assert found is not None
    assert found.stage == "brand_category"


def test_lookup_returns_none_when_nothing_matches():
    index = ledger.LedgerIndex([_obs("다른 상품")])

    found = ledger.lookup(
        product_queries=["테스트브랜드 alpha"], grid_queries=[], limit=10, now=_NOW, index=index
    )

    assert found is None


# --- 원장에서 색인 만들기 (인메모리 SQLite) -------------------------------------


@pytest.fixture
def sqlite_ledger(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    store.Base.metadata.create_all(engine)
    monkeypatch.setattr(store, "get_vector_engine", lambda: engine)
    ledger.reset_index_cache()
    yield
    ledger.reset_index_cache()


def _comp(price: int, source: str = "llm_web_search") -> CompItem:
    return CompItem(title="합성 매물", price=price, source=source, is_used=True)


def test_get_index_reads_only_ledger_source(sqlite_ledger):
    """원장에 GMS 웹검색이 아닌 행이 섞여 있어도 읽지 않는다."""
    store.save_observations("q1 alpha", "llm_web_search", [_comp(10_000)], fetched_at=_COLLECTED)
    store.save_observations("q1 alpha", "internal_text", [_comp(99_000)], fetched_at=_COLLECTED)

    found = _find(ledger.get_index(), "q1 alpha")

    assert [obs.item.price for obs in found] == [10_000]


def test_get_index_is_cached_until_reset(sqlite_ledger):
    store.save_observations("q1 alpha", "llm_web_search", [_comp(10_000)], fetched_at=_COLLECTED)
    first = ledger.get_index()
    store.save_observations("q1 alpha", "llm_web_search", [_comp(20_000)], fetched_at=_COLLECTED)

    assert ledger.get_index() is first
    ledger.reset_index_cache()
    assert len(ledger.get_index()) == 2


def test_get_index_reloads_after_ttl(sqlite_ledger, monkeypatch):
    store.save_observations("q1 alpha", "llm_web_search", [_comp(10_000)], fetched_at=_COLLECTED)
    ledger.get_index()
    store.save_observations("q1 alpha", "llm_web_search", [_comp(20_000)], fetched_at=_COLLECTED)

    monkeypatch.setattr(registry, "LEDGER_INDEX_TTL_SECONDS", 0.0)

    assert len(ledger.get_index()) == 2
