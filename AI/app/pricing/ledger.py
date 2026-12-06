"""관측 원장(`pricing_search_observation`)을 시세 근거로 읽는다(CH043). GMS 호출 없음.

원장에는 과거에 GMS 웹검색으로 받은 매물이 검색어와 함께 쌓여 있다. 이 모듈은 그 행을 한 번에
읽어 **검색어의 토큰 집합**으로 색인하고, 요청으로 만들 수 있는 검색어 후보가 같은 토큰 집합을
가진 묶음을 찾는다. 토큰 집합으로 맞추는 이유는 대소문자·공백·토큰 순서 차이를 흡수하기 위해서다.

조회는 두 단계다.

1. 같은 상품 수준 — 상품명으로 만든 검색어 후보. 1건만 있어도 쓴다.
2. 브랜드×카테고리 수준 — 같은 상품이 아니라 같은 브랜드·카테고리의 시세다. 근거가 약하므로
   `registry.LEDGER_GRID_MIN_COMPS`건 이상일 때만 쓴다.

수집한 지 `registry.LEDGER_MAX_AGE_DAYS`일을 넘은 행과 신품으로 확인된 행은 쓰지 않는다.

색인은 프로세스 안에 캐시하고 `registry.LEDGER_INDEX_TTL_SECONDS`마다 다시 읽는다.

설계: docs/plans/AI/CH043-pricing-ledger-comps.md
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from app.pricing import registry, store
from app.pricing.product_match import normalize_title
from app.pricing.schemas import CompItem
from app.pricing.store import Observation

__all__ = [
    "LedgerIndex",
    "LedgerLookup",
    "get_index",
    "lookup",
    "query_key",
    "reset_index_cache",
]

LedgerStage = Literal["product", "brand_category"]


@dataclass(frozen=True)
class LedgerLookup:
    """원장 조회 결과. `stage`는 어느 단계에서 찾았는지, `collected_on`은 가장 최근 수집일이다."""

    items: list[CompItem]
    stage: LedgerStage
    collected_on: date


def query_key(query: str) -> frozenset[str]:
    """검색어를 색인 키(토큰 집합)로 바꾼다. 토큰이 하나도 없으면 빈 집합이다."""
    return frozenset(normalize_title(query))


def _as_utc(value: datetime) -> datetime:
    # SQLite는 tz 정보 없이 돌려준다. 적재는 항상 UTC 기준이라 UTC로 본다.
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class LedgerIndex:
    """검색어 토큰 집합 → 관측 목록(최신순)."""

    def __init__(self, observations: Iterable[Observation]) -> None:
        buckets: dict[frozenset[str], list[Observation]] = {}
        for observation in observations:
            key = query_key(observation.query)
            if not key:
                continue
            buckets.setdefault(key, []).append(observation)
        for bucket in buckets.values():
            bucket.sort(key=lambda obs: _as_utc(obs.fetched_at), reverse=True)
        self._buckets = buckets

    def __len__(self) -> int:
        return sum(len(bucket) for bucket in self._buckets.values())

    def find(
        self, query: str, *, now: datetime, max_age_days: int, limit: int
    ) -> list[Observation]:
        """이 검색어와 토큰 집합이 같은 관측을 최신순으로 돌려준다.

        오래된 행, 신품으로 확인된 행, 가격이 없는 행은 뺀다. URL이 같은 행은 한 번만 쓴다
        (같은 검색을 두 번 받아 적재한 경우). URL이 빈 행은 서로 다른 매물로 본다.
        """
        key = query_key(query)
        if not key:
            return []
        cutoff = now - timedelta(days=max_age_days)
        found: list[Observation] = []
        seen_urls: set[str] = set()
        for observation in self._buckets.get(key, []):
            if _as_utc(observation.fetched_at) < cutoff:
                continue
            item = observation.item
            if item.price <= 0 or item.is_used is False:
                continue
            if item.url:
                if item.url in seen_urls:
                    continue
                seen_urls.add(item.url)
            found.append(observation)
            if len(found) >= limit:
                break
        return found


_cache_lock = threading.Lock()
_cached_index: LedgerIndex | None = None
_cached_at: float = 0.0


def get_index() -> LedgerIndex:
    """캐시된 색인을 돌려준다. 없거나 오래됐으면 원장을 다시 읽는다."""
    global _cached_index, _cached_at
    with _cache_lock:
        fresh = time.monotonic() - _cached_at < registry.LEDGER_INDEX_TTL_SECONDS
        if _cached_index is None or not fresh:
            _cached_index = LedgerIndex(store.fetch_by_source(registry.LEDGER_SOURCE_KEY))
            _cached_at = time.monotonic()
        return _cached_index


def reset_index_cache() -> None:
    """캐시를 비운다. 테스트와 수동 갱신용."""
    global _cached_index, _cached_at
    with _cache_lock:
        _cached_index = None
        _cached_at = 0.0


def lookup(
    *,
    product_queries: Sequence[str],
    grid_queries: Sequence[str],
    limit: int,
    broad_queries: Sequence[str] = (),
    now: datetime | None = None,
    index: LedgerIndex | None = None,
) -> LedgerLookup | None:
    """검색어 후보로 원장을 찾는다. 근거가 없으면 None.

    `product_queries`는 같은 상품 수준의 후보(앞에 있을수록 구체적), `grid_queries`는
    브랜드×카테고리 수준의 후보다. 먼저 맞은 후보 하나의 묶음만 쓴다 — 여러 묶음을 합치지 않는다.

    `broad_queries`는 이 브랜드로 만들 수 있는 모든 브랜드×카테고리 검색어다. 상품명이 브랜드와
    품목 단어뿐이면 상품 후보의 토큰 집합이 이 중 하나와 같아진다. 그 묶음은 같은 상품의 시세가
    아니라 브랜드·카테고리 시세이므로, 같은 상품 단계(1건 기준)에서 쓰지 않고 브랜드×카테고리
    단계의 기준으로 본다.
    """
    resolved_index = index if index is not None else get_index()
    resolved_now = now or datetime.now(UTC)
    max_age_days = registry.LEDGER_MAX_AGE_DAYS
    broad_keys = {query_key(query) for query in (*grid_queries, *broad_queries)}

    deferred: list[str] = []
    for query in product_queries:
        if query_key(query) in broad_keys:
            deferred.append(query)
            continue
        found = resolved_index.find(query, now=resolved_now, max_age_days=max_age_days, limit=limit)
        if found:
            return _to_lookup(found, "product")

    for query in (*grid_queries, *deferred):
        found = resolved_index.find(query, now=resolved_now, max_age_days=max_age_days, limit=limit)
        if len(found) >= registry.LEDGER_GRID_MIN_COMPS:
            return _to_lookup(found, "brand_category")

    return None


def _to_lookup(found: list[Observation], stage: LedgerStage) -> LedgerLookup:
    return LedgerLookup(
        items=[observation.item for observation in found],
        stage=stage,
        collected_on=_as_utc(found[0].fetched_at).date(),
    )
