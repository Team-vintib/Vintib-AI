"""관측 원장이 `internal_ledger` 백엔드로 쓸 수 있는 상태인지 점검한다(CH046). **GMS 호출 없음, DB는 읽기만.**

`internal_ledger`는 원장 조회가 실패해도 예외를 올리지 않고 "근거 없음"으로 처리한다. 그래서 적재가
빠졌거나 DB 설정이 틀려도 오류 없이 "가격이 안 나온다"로만 보인다. 전환 전에 이 스크립트로 확인한다.

두 단계다.

- DB만 보는 점검(기본): 접속, 테이블, 원장 행, 유효기간 안의 행, 색인. 수집물이 없는 운영 컨테이너에서도 돈다.
- 수집물과 맞춰 보는 점검(`--capture-dir`): 적재 누락, 시드 상품에 가격이 나오는 수.

대상 DB는 `vector_db_*` 설정이 가리키는 곳이다. 실패한 항목이 있으면 종료 코드 1.

사용법 (`AI/`에서):
    python scripts/check_ledger_backend.py
    python scripts/check_ledger_backend.py --capture-dir ~/gms_capture

설계: docs/plans/AI/CH046-ledger-rollout-check.md
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_AI_ROOT = os.path.dirname(_SCRIPT_DIR)
sys.path.insert(0, _AI_ROOT)

from sqlalchemy import func, inspect, select, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.pricing import comps, ledger, registry, store  # noqa: E402
from app.pricing.comps import CompsFetch, CompsSource, InternalLedgerCompsSource  # noqa: E402
from app.pricing.pricer import build_pricer  # noqa: E402
from app.pricing.schemas import ConditionGrade, ReasonCode  # noqa: E402
from app.pricing.store import Observation  # noqa: E402
from scripts.capture_gms_data import (  # noqa: E402
    COMPS_FILE,
    category_for_be_id,
    load_brands_file,
    load_corpus_file,
    normalize_name,
    read_jsonl,
)
from scripts.import_gms_observations import SOURCE_KEY, parse_called_at  # noqa: E402

_TABLE = store.PricingSearchObservation.__tablename__


@dataclass(frozen=True)
class Check:
    """점검 항목 하나. `ok`가 None이면 통과/실패가 없는 참고 정보다."""

    name: str
    ok: bool | None
    detail: str


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def check_database(*, now: datetime | None = None) -> tuple[list[Check], list[Observation]]:
    """DB만 보는 점검. 뒤 단계가 쓸 원장 관측 목록도 함께 돌려준다(앞에서 실패하면 빈 목록)."""
    resolved_now = now or datetime.now(UTC)
    checks: list[Check] = []

    try:
        engine = store.get_vector_engine()
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 — 어떤 접속 오류든 "실패"로 보여 준다
        return [Check("접속", False, f"벡터 DB에 접속하지 못했다({type(exc).__name__})")], []
    checks.append(Check("접속", True, "벡터 DB에 접속했다"))

    if not inspect(engine).has_table(_TABLE):
        checks.append(Check("테이블", False, f"`{_TABLE}` 테이블이 없다(적재한 적이 없다)"))
        return checks, []
    checks.append(Check("테이블", True, f"`{_TABLE}` 테이블이 있다"))

    with Session(engine) as session:
        by_source = dict(
            session.execute(
                select(store.PricingSearchObservation.source, func.count()).group_by(
                    store.PricingSearchObservation.source
                )
            ).all()
        )
    ledger_rows = by_source.get(registry.LEDGER_SOURCE_KEY, 0)
    summary = ", ".join(f"{source} {count}" for source, count in sorted(by_source.items()))
    checks.append(
        Check(
            "원장 행",
            ledger_rows > 0,
            f"출처별 행 수: {summary or '없음'}"
            + ("" if ledger_rows else f" — `{registry.LEDGER_SOURCE_KEY}` 행이 없다"),
        )
    )
    if not ledger_rows:
        return checks, []

    observations = store.fetch_by_source(registry.LEDGER_SOURCE_KEY)
    cutoff = resolved_now - timedelta(days=registry.LEDGER_MAX_AGE_DAYS)
    fresh = [obs for obs in observations if _as_utc(obs.fetched_at) >= cutoff]
    newest = max(_as_utc(obs.fetched_at) for obs in observations)
    expires = (newest + timedelta(days=registry.LEDGER_MAX_AGE_DAYS)).date()
    checks.append(
        Check(
            "유효 행",
            bool(fresh),
            f"수집 후 {registry.LEDGER_MAX_AGE_DAYS}일 이내 {len(fresh)}행 / 전체 {len(observations)}행,"
            f" 가장 최근 수집일 {newest.date()}, 근거가 사라지는 날 {expires}",
        )
    )

    try:
        ledger.reset_index_cache()
        index = ledger.get_index()
        indexed = len(index)
    except Exception as exc:  # noqa: BLE001 — 운영 경로가 삼키는 오류를 여기서 드러낸다
        checks.append(Check("색인", False, f"색인을 만들지 못했다({type(exc).__name__}: {exc})"))
        return checks, observations
    checks.append(
        Check(
            "색인",
            indexed == len(observations),
            f"색인 {indexed}행 / 원장 {len(observations)}행"
            + ("" if indexed == len(observations) else " — 검색어를 토큰으로 못 바꾼 행이 있다"),
        )
    )
    checks.append(
        Check("활성 백엔드", None, f"PRICING_COMPS_SOURCE = {registry.ACTIVE_COMPS_SOURCE}")
    )
    return checks, observations


def expected_observations(capture_dir: Path) -> list[Observation]:
    """수집물을 적재 스크립트와 같은 규칙으로 다시 파싱한다(운영 파서, 같은 건너뛰기 조건)."""
    max_comps = registry.comps_config(SOURCE_KEY)["max_comps"]
    expected: list[Observation] = []
    seen: set[tuple[str, datetime]] = set()
    for record in read_jsonl(capture_dir / COMPS_FILE):
        query = record.get("query")
        fetched_at = parse_called_at(record.get("called_at"))
        response = record.get("response")
        if (
            not record.get("ok")
            or not isinstance(query, str)
            or fetched_at is None
            or not isinstance(response, dict)
            or (query[:300], fetched_at) in seen
        ):
            continue
        fetched = comps.parse_comps_response(response, source=SOURCE_KEY, max_comps=max_comps)
        if not fetched.items:
            continue
        seen.add((query[:300], fetched_at))
        expected += [
            Observation(item=item, fetched_at=fetched_at, query=query[:300])
            for item in fetched.items
        ]
    return expected


class _NoInternal(CompsSource):
    """내부 매물이 없다고 가정한다 — 원장 경로만 보려는 것이라 BE·코퍼스를 부르지 않는다."""

    key = "internal_text"

    def fetch(self, query: str, **kwargs: object) -> CompsFetch:
        return CompsFetch(items=[], reason=ReasonCode.insufficient_comps)


def priced_count(capture_dir: Path, observations: list[Observation]) -> tuple[int, int]:
    """시드 상품 중 이 관측들만으로 가격이 나오는 수와 전체 수. 내부 매물은 없다고 가정한다."""
    names, aliases = load_brands_file(capture_dir / "inputs" / "brands.jsonl")
    alias_map = {
        alias.strip().lower(): brand_id for brand_id, values in aliases.items() for alias in values
    }
    source = InternalLedgerCompsSource(
        internal=_NoInternal(), index=ledger.LedgerIndex(observations), brand_alias_map=alias_map
    )
    pricer = build_pricer(min_comps=registry.comps_config(source.key)["min_comps_for_pricing"])
    rows = load_corpus_file(capture_dir / "inputs" / "products.jsonl")
    priced = 0
    for row in rows:
        title = normalize_name(row.title)
        if not title:
            continue
        brand = row.brand_name or (names.get(row.brand_id) if row.brand_id is not None else None)
        category = row.category or category_for_be_id(row.category_id)
        fetched = source.fetch(
            comps.build_query(title, brand, category),
            product_name=title,
            brand=brand,
            category=category,
        )
        outcome = pricer.price(
            fetched.items,
            condition_score=registry.REFERENCE_CONDITION_SCORE,
            condition_grade=ConditionGrade.b,
        )
        priced += outcome.priced
    return priced, len(rows)


def check_against_capture(
    capture_dir: Path, observations: list[Observation]
) -> tuple[list[Check], list[str]]:
    """수집물과 맞춰 보는 점검. DB에 없는 검색어 목록도 함께 돌려준다."""
    expected = expected_observations(capture_dir)
    want = Counter((obs.query, _as_utc(obs.fetched_at)) for obs in expected)
    have = Counter((obs.query, _as_utc(obs.fetched_at)) for obs in observations)
    missing = sorted({query for (query, at), count in want.items() if have[(query, at)] < count})
    missing_rows = sum(max(0, count - have[key]) for key, count in want.items())
    checks = [
        Check(
            "적재 누락",
            not missing_rows,
            f"수집물 {len(expected)}행(검색 {len(want)}건) 중 DB에 없는 행 {missing_rows}건"
            f"(검색어 {len(missing)}개) / DB 원장 {len(observations)}행",
        )
    ]

    from_file, total = priced_count(capture_dir, expected)
    from_db, _ = priced_count(capture_dir, observations)
    checks.append(
        Check(
            "가격 산정",
            from_db >= from_file,
            f"시드 상품 {total}건 중 가격이 나오는 수: 수집물 기준 {from_file}건 / DB 기준 {from_db}건"
            " (내부 매물 0건 가정)",
        )
    )
    return checks, missing


def _print(checks: list[Check]) -> None:
    labels = {True: "통과", False: "실패", None: "정보"}
    for check in checks:
        print(f"[{labels[check.ok]}] {check.name}: {check.detail}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--capture-dir", default=None, help="수집물 폴더. 주면 적재 누락·가격 산정까지 점검한다"
    )
    parser.add_argument(
        "--show-missing",
        action="store_true",
        help="DB에 없는 검색어를 출력한다(실제 검색어가 나오므로 로컬 확인용)",
    )
    args = parser.parse_args(argv)

    checks, observations = check_database()
    missing: list[str] = []
    if args.capture_dir:
        if all(check.ok is not False for check in checks):
            more, missing = check_against_capture(Path(args.capture_dir).expanduser(), observations)
            checks += more
        else:
            checks.append(Check("수집물 대조", False, "앞 단계가 실패해 건너뛰었다"))
    _print(checks)
    if args.show_missing:
        for query in missing:
            print(f"  없음: {query}")

    failed = [check for check in checks if check.ok is False]
    print(
        f"결과: 실패 {len(failed)}건" if failed else "결과: 모두 통과 — 원장을 읽을 수 있는 상태다"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
