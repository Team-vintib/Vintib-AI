"""`capture_gms_data.py`가 받아 둔 시세 원본 응답을 관측 원장에 적재한다(CH040). GMS 호출 없음.

`comps_raw.jsonl`의 각 줄을 **운영과 같은 파서**(`comps.parse_comps_response`)로 다시 파싱해
`pricing_search_observation`에 넣는다. 출처 키는 `llm_web_search`(원장은 실제 GMS 관측만 담는다는
CH020 원칙), `fetched_at`은 실제 호출 시각(`called_at`)이다. 원본을 남겨 두므로 파서를 고친 뒤 다시
적재할 수도 있다(이미 적재된 `(쿼리, 호출 시각)`은 건너뛰므로, 다시 적재하려면 해당 행을 먼저 지운다).

멱등: 같은 쿼리·같은 `fetched_at`의 행이 이미 있으면 그 줄은 건너뛴다. 시작할 때 `init_schema()`를
부른다. 대상 DB는 `vector_db_*` 설정이 가리키는 곳이다 — 로컬/운영 중 어디로 넣을지는 사용자가 고른다.

사용법 (`AI/`에서):
    python scripts/import_gms_observations.py --dry-run     # 적재 예정 건수만 출력
    python scripts/import_gms_observations.py               # 적재

설계: docs/plans/AI/CH040-gms-data-capture.md
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_AI_ROOT = os.path.dirname(_SCRIPT_DIR)
sys.path.insert(0, _AI_ROOT)

from sqlalchemy import inspect, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.db import get_vector_engine  # noqa: E402
from app.pricing import comps, registry, store  # noqa: E402
from scripts.capture_gms_data import COMPS_FILE, DEFAULT_OUT_DIR, read_jsonl  # noqa: E402

SOURCE_KEY = "llm_web_search"


def parse_called_at(value: object) -> datetime | None:
    """ISO 문자열 → tz-aware datetime. 읽을 수 없으면 None."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _already_imported(session: Session, query: str, fetched_at: datetime) -> bool:
    row = session.execute(
        select(store.PricingSearchObservation.id)
        .where(store.PricingSearchObservation.query == query[:300])
        .where(store.PricingSearchObservation.fetched_at == fetched_at)
        .limit(1)
    ).first()
    return row is not None


def import_observations(
    out_dir: Path,
    *,
    dry_run: bool = False,
    init_schema: Callable[[], None] = store.init_schema,
    engine_factory: Callable = get_vector_engine,
) -> dict[str, int]:
    """적재하고 `{records, skipped_existing, skipped_unusable, inserted_rows}`를 돌려준다.

    `engine_factory`/`init_schema`는 테스트에서 SQLite로 갈아끼우는 주입 지점이다 — 호출부가
    `store.save_observations`(내부에서 `store.get_vector_engine`을 부름)도 같은 엔진을 보게 하려면
    테스트에서 `store.get_vector_engine`도 함께 바꿔야 한다.
    """
    max_comps = registry.comps_config(SOURCE_KEY)["max_comps"]
    counts = {"records": 0, "skipped_existing": 0, "skipped_unusable": 0, "inserted_rows": 0}
    if not dry_run:
        init_schema()

    engine = engine_factory()
    # dry-run은 스키마를 만들지 않으므로 테이블이 아직 없을 수 있다 — 그땐 이미 적재된 행도 없다.
    table_exists = not dry_run or inspect(engine).has_table(
        store.PricingSearchObservation.__tablename__
    )
    for record in read_jsonl(out_dir / COMPS_FILE):
        counts["records"] += 1
        query = record.get("query")
        fetched_at = parse_called_at(record.get("called_at"))
        response = record.get("response")
        if (
            not record.get("ok")
            or not isinstance(query, str)
            or fetched_at is None
            or not isinstance(response, dict)
        ):
            counts["skipped_unusable"] += 1
            continue

        fetch = comps.parse_comps_response(response, source=SOURCE_KEY, max_comps=max_comps)
        if not fetch.items:
            counts["skipped_unusable"] += 1
            continue

        if table_exists:
            with Session(engine) as session:
                if _already_imported(session, query, fetched_at):
                    counts["skipped_existing"] += 1
                    continue
        if dry_run:
            counts["inserted_rows"] += len(fetch.items)
            continue
        counts["inserted_rows"] += store.save_observations(
            query, SOURCE_KEY, fetch.items, fetched_at=fetched_at
        )
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="comps_raw.jsonl 위치")
    parser.add_argument(
        "--dry-run", action="store_true", help="적재하지 않고 넣을 건수만 센다(스키마도 안 만든다)"
    )
    args = parser.parse_args(argv)

    counts = import_observations(Path(args.out_dir), dry_run=args.dry_run)
    label = "적재 예정" if args.dry_run else "적재"
    print(
        f"원본 {counts['records']}건 / 이미 적재 {counts['skipped_existing']}건 건너뜀 /"
        f" 매물 없음·실패 {counts['skipped_unusable']}건 건너뜀 / {label} 행 {counts['inserted_rows']}건"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
