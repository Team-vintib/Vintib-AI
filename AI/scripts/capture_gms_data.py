"""GMS 키 만료 전 데이터 확보 — 웹 시세 원본 응답·속성 라벨을 파일로 모은다(CH040).

⛔ `AI/CLAUDE.md` 하드 룰: 이 스크립트의 `--execute` 실행은 **사용자만 한다.** Claude는 실행하지
않는다(테스트는 `generate`를 가짜로 바꿔 끼워 네트워크 없이 돈다).

묶음(`--phase`, 기본 A,B,C,D — 실행 순서는 항상 A → B → C → D):

- A: 실등록 상품(`product_corpus_item`) 시세 — 상품당 1건, 웹검색 포함
- B: 실등록 상품명 속성 라벨 — 상품명당 1건, 검색 없음
- C: 브랜드 × 6종 카테고리 시세 격자 — 칸당 1건, 웹검색 포함
- D: A·C 응답에서 모은 웹 매물 제목 속성 라벨 — 제목당 1건, 검색 없음

운영 코드와 같은 프롬프트·파서·모델 설정(`registry`)을 그대로 쓴다. **모델을 바꾸는 옵션은 없다.**

안전장치:

- 기본은 **계획만 출력**하고 GMS 호출 0건으로 끝난다.
- 실제 호출은 `--execute`와 `--max-calls N`을 **둘 다** 줘야 한다(N은 전 묶음 합산 상한).
- 이미 받은 쿼리·상품명(출력 파일에 `ok`로 남은 것)은 다시 부르지 않는다 — 끊겨도 같은 명령으로 이어 간다.
- 인증·쿼터 오류(HTTP 401/403/429)가 연달아 3번 나면 멈춘다(키 만료 신호). 그 밖의 오류는 기록하고 계속한다.
- 호출마다 파일에 한 줄 쓰고 바로 flush한다. 키(`GMS_API_KEY`)는 파일·로그·출력 어디에도 남기지 않는다.

사용법 (`AI/`에서):
    python scripts/capture_gms_data.py                              # 계획만 출력
    python scripts/capture_gms_data.py --execute --max-calls 20     # 소량 실행
    python scripts/capture_gms_data.py --phase A,B --execute --max-calls 200

출력(`--out-dir`, 기본 `AI/data/gms_capture/`, 커밋하지 않는다):
    comps_raw.jsonl   — A·C 호출마다 쿼리·출처·시각·모델·HTTP 상태·원본 응답 JSON 전체
    attr_labels.jsonl — B·D 호출마다 이름·출처·시각·모델·응답 텍스트·파싱한 브랜드/키워드
    run_log.jsonl     — 실행마다 묶음별 계획·실제 호출 수, 오류 수, 중단 이유

설계: docs/plans/AI/CH040-gms-data-capture.md
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_AI_ROOT = os.path.dirname(_SCRIPT_DIR)
# `app.*` — cwd가 AI/든 repo root든 상관없이 늘 잡히게 직접 넣는다(refresh_product_corpus.py와 동일).
sys.path.insert(0, _AI_ROOT)

from app.pricing import attribute_extraction, comps, gms, registry  # noqa: E402
from app.pricing.schemas import GarmentCategory  # noqa: E402

DEFAULT_OUT_DIR = Path(_AI_ROOT) / "data" / "gms_capture"
COMPS_FILE = "comps_raw.jsonl"
ATTR_FILE = "attr_labels.jsonl"
RUN_LOG_FILE = "run_log.jsonl"

PHASE_ORDER = ("A", "B", "C", "D")
# 검색 포함 묶음(비싼 호출). 나머지는 검색 없는 속성 추출.
SEARCH_PHASES = frozenset({"A", "C"})
# 키 만료·쿼터 소진 신호로 보는 HTTP 상태.
AUTH_QUOTA_STATUSES = frozenset({401, 403, 429})
MAX_CONSECUTIVE_AUTH_ERRORS = 3

# 6종 카테고리 격자(C). 운영 쿼리 조립(`build_query`)이 쓰는 같은 enum.
GRID_CATEGORIES = tuple(GarmentCategory)

_COMPS_BACKEND = "llm_web_search"
_ATTR_BACKEND = "llm"


@dataclass(frozen=True)
class CorpusRow:
    """`product_corpus_item`에서 수집에 쓰는 필드만."""

    product_id: int
    title: str
    brand_id: int | None
    category_id: int | None = None


@dataclass(frozen=True)
class Task:
    """GMS 호출 1건. `key`는 쿼리(A·C) 또는 상품명(B·D) — 이어 받기·중복 제거의 기준."""

    phase: str
    key: str
    origin: str


@dataclass
class PhaseStats:
    planned: int = 0
    actual: int = 0
    errors: int = 0


@dataclass
class Captured:
    """출력 파일에 이미 `ok`로 남은 쿼리·상품명."""

    queries: set[str] = field(default_factory=set)
    names: set[str] = field(default_factory=set)


# --- 입력 만들기 ---------------------------------------------------------------


def normalize_name(text: str) -> str:
    """앞뒤·중복 공백만 정리한다(대소문자·내용은 그대로 — 라벨 원본을 보존)."""
    return " ".join(text.split())


def load_corpus_rows() -> list[CorpusRow]:
    """`product_corpus_item` 전체를 읽는다(기본 입력 소스, 테스트에서는 주입으로 대체)."""
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from app.core.db import get_vector_engine
    from app.pricing.product_corpus import ProductCorpusItem

    with Session(get_vector_engine()) as session:
        rows = session.execute(
            select(ProductCorpusItem).order_by(ProductCorpusItem.product_id)
        ).scalars()
        return [
            CorpusRow(
                product_id=row.product_id,
                title=row.title,
                brand_id=row.brand_id,
                category_id=row.category_id,
            )
            for row in rows
        ]


def load_brand_names() -> dict[int, str]:
    """`{brand_id: 브랜드 이름}`. 별칭 사전(`get_brand_alias_map`)은 소문자 키라 이름/영문명
    구분이 사라지므로, 그 사전을 만드는 원본(`GET /api/brands`)을 직접 읽는다. 한글 이름을
    우선하고 없으면 영문명."""
    from app.shared import be_client

    brands = be_client.fetch_brands()
    if not brands:
        return {}
    names: dict[int, str] = {}
    for brand in brands:
        name = (brand.name or brand.name_en or "").strip()
        if name:
            names[brand.brand_id] = name
    return names


def category_for_be_id(category_id: int | None) -> GarmentCategory | None:
    """BE `category_id` → 6종 카테고리. **코드에 이 매핑이 없다**(`docs/category-taxonomy.md`의
    소분류 24~126은 있으나 6종과의 대응표가 없음) — 임의로 만들지 않고 None(카테고리 없이 쿼리
    조립)으로 둔다."""
    return None


def build_phase_a(rows: Iterable[CorpusRow], brand_names: dict[int, str]) -> list[Task]:
    tasks: list[Task] = []
    seen: set[str] = set()
    for row in rows:
        title = normalize_name(row.title)
        if not title:
            continue
        brand = brand_names.get(row.brand_id) if row.brand_id is not None else None
        query = comps.build_query(title, brand, category_for_be_id(row.category_id))
        if query in seen:
            continue
        seen.add(query)
        tasks.append(Task("A", query, f"product:{row.product_id}"))
    return tasks


def build_phase_b(rows: Iterable[CorpusRow]) -> list[Task]:
    tasks: list[Task] = []
    seen: set[str] = set()
    for row in rows:
        name = normalize_name(row.title)
        if not name or name in seen:
            continue
        seen.add(name)
        tasks.append(Task("B", name, f"product:{row.product_id}"))
    return tasks


def build_phase_c(rows: Iterable[CorpusRow], brand_names: dict[int, str]) -> list[Task]:
    """브랜드 × 6종. 등록 상품이 많은 브랜드부터(동수면 brand_id 순) — 상한에 걸려도 값어치 큰
    칸이 먼저 채워진다."""
    counts = Counter(row.brand_id for row in rows if row.brand_id is not None)
    ordered = sorted(brand_names, key=lambda brand_id: (-counts.get(brand_id, 0), brand_id))
    tasks: list[Task] = []
    seen: set[str] = set()
    for brand_id in ordered:
        brand = normalize_name(brand_names[brand_id])
        for category in GRID_CATEGORIES:
            query = comps.build_query(brand, None, category)
            if query in seen:
                continue
            seen.add(query)
            tasks.append(Task("C", query, f"grid:{brand}|{category.value}"))
    return tasks


def build_phase_d(out_dir: Path, known_names: set[str]) -> list[Task]:
    """A·C 응답 파일의 매물 제목을 운영 파서로 다시 뽑아 정규화·중복 제거한다. 이미 라벨을 받았거나
    B에서 부른 상품명과 같은 제목은 뺀다(같은 이름은 한 번만)."""
    tasks: list[Task] = []
    seen = set(known_names)
    for record in read_jsonl(out_dir / COMPS_FILE):
        if not record.get("ok") or not isinstance(record.get("response"), dict):
            continue
        fetch = comps.parse_comps_response(record["response"], source=_COMPS_BACKEND)
        for item in fetch.items:
            title = normalize_name(item.title)
            if not title or title in seen:
                continue
            seen.add(title)
            tasks.append(Task("D", title, f"listing:{record.get('query', '')}"))
    return tasks


# --- 파일 입출력 ---------------------------------------------------------------


def read_jsonl(path: Path) -> list[dict]:
    """JSONL을 읽는다. 없으면 빈 목록, 깨진 줄(중간에 끊긴 마지막 줄 등)은 건너뛴다."""
    if not path.exists():
        return []
    records: list[dict] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                records.append(parsed)
    return records


def append_jsonl(path: Path, record: dict) -> None:
    """한 줄 쓰고 즉시 flush+fsync — 중간에 끊겨도 받은 응답은 남는다."""
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def load_captured(out_dir: Path) -> Captured:
    captured = Captured()
    for record in read_jsonl(out_dir / COMPS_FILE):
        if record.get("ok") and isinstance(record.get("query"), str):
            captured.queries.add(record["query"])
    for record in read_jsonl(out_dir / ATTR_FILE):
        if record.get("ok") and isinstance(record.get("name"), str):
            captured.names.add(record["name"])
    return captured


# --- 계획 ----------------------------------------------------------------------


def _phase_b_names(phases: list[str], rows: list[CorpusRow]) -> set[str]:
    """B를 같이 돌리면 B가 부를 상품명 — D가 같은 이름을 또 부르지 않게 뺀다."""
    return {t.key for t in build_phase_b(rows)} if "B" in phases else set()


def build_tasks(
    phases: list[str],
    *,
    rows: list[CorpusRow],
    brand_names: dict[int, str],
    out_dir: Path,
    captured: Captured,
) -> dict[str, list[Task]]:
    """선택한 묶음의 **아직 안 받은** 호출 목록. D는 파일에 이미 있는 응답 기준이다."""
    tasks: dict[str, list[Task]] = {}
    for phase in phases:
        if phase == "A":
            built = build_phase_a(rows, brand_names)
        elif phase == "B":
            built = build_phase_b(rows)
        elif phase == "C":
            built = build_phase_c(rows, brand_names)
        else:
            built = build_phase_d(out_dir, captured.names | _phase_b_names(phases, rows))
        done = captured.queries if phase in SEARCH_PHASES else captured.names
        tasks[phase] = [t for t in built if t.key not in done]
    return tasks


def _input_counts(
    phases: list[str], rows: list[CorpusRow], brand_names: dict[int, str], out_dir: Path
) -> dict[str, int]:
    """묶음별 전체 입력 수(이미 받은 것 포함)."""
    counts: dict[str, int] = {}
    for phase in phases:
        if phase == "A":
            counts[phase] = len(build_phase_a(rows, brand_names))
        elif phase == "B":
            counts[phase] = len(build_phase_b(rows))
        elif phase == "C":
            counts[phase] = len(build_phase_c(rows, brand_names))
        else:
            counts[phase] = len(build_phase_d(out_dir, _phase_b_names(phases, rows)))
    return counts


def format_plan(
    phases: list[str],
    *,
    inputs: dict[str, int],
    tasks: dict[str, list[Task]],
    captured_counts: dict[str, int],
    out_dir: Path,
) -> str:
    comps_model = registry.comps_config(_COMPS_BACKEND)["model_id"]
    attr_model = registry.attribute_extractor_config(_ATTR_BACKEND)["model_id"]
    lines = [
        "[GMS 데이터 수집 계획]",
        f"출력 폴더: {out_dir}",
        f"모델: 시세 검색(A·C) {comps_model} / 속성 추출(B·D) {attr_model}",
        "",
        "묶음  입력   이미 받음  이번 호출  종류",
    ]
    search_total = 0
    plain_total = 0
    for phase in phases:
        planned = len(tasks[phase])
        kind = "검색 포함" if phase in SEARCH_PHASES else "검색 없음"
        lines.append(
            f"{phase:<5} {inputs[phase]:>5}  {captured_counts[phase]:>8}  {planned:>8}  {kind}"
        )
        if phase in SEARCH_PHASES:
            search_total += planned
        else:
            plain_total += planned
    lines += [
        "",
        f"이번 호출 합계: 검색 포함 {search_total}건 + 검색 없음 {plain_total}건"
        f" = {search_total + plain_total}건",
    ]
    if "D" in phases:
        lines.append(
            "※ D는 이미 파일에 있는 A·C 응답의 매물 제목 기준이다 — A·C를 새로 받으면 늘어난다."
        )
    return "\n".join(lines)


# --- 실행 ----------------------------------------------------------------------


@dataclass
class RunContext:
    out_dir: Path
    api_key: str
    generate: Callable[..., dict]
    sleep: Callable[[float], None]
    sleep_seconds: float
    max_calls: int
    captured: Captured
    stats: dict[str, PhaseStats]
    total_calls: int = 0
    consecutive_auth_errors: int = 0
    stop_reason: str | None = None


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _execute_call(ctx: RunContext, task: Task) -> None:
    """호출 1건 + 결과 기록. 호출 직전에 상한·직전 대기를 처리한다."""
    if ctx.total_calls > 0 and ctx.sleep_seconds > 0:
        ctx.sleep(ctx.sleep_seconds)

    search = task.phase in SEARCH_PHASES
    config = (
        registry.comps_config(_COMPS_BACKEND)
        if search
        else registry.attribute_extractor_config(_ATTR_BACKEND)
    )
    model = config["model_id"] or ""
    prompt = (
        comps.build_comps_prompt(task.key)
        if search
        else attribute_extraction.build_extraction_prompt(task.key)
    )

    called_at = _now_iso()
    response: dict | None = None
    status: int | None = None
    error: str | None = None
    ctx.total_calls += 1
    ctx.stats[task.phase].actual += 1
    try:
        response = ctx.generate(
            api_key=ctx.api_key,
            model=model,
            prompt=prompt,
            timeout=config["timeout_seconds"],
            max_output_tokens=config["max_output_tokens"],
            use_search=search,
        )
        status = 200
    except gms.GmsError as exc:
        status = exc.status
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 — 한 건의 이상이 전체 수집을 멈추면 안 된다
        error = f"{type(exc).__name__}: {exc}"
    ok = error is None

    if ok:
        ctx.consecutive_auth_errors = 0
    else:
        ctx.stats[task.phase].errors += 1
        if status in AUTH_QUOTA_STATUSES:
            ctx.consecutive_auth_errors += 1
        else:
            ctx.consecutive_auth_errors = 0

    if search:
        append_jsonl(
            ctx.out_dir / COMPS_FILE,
            {
                "query": task.key,
                "origin": task.origin,
                "phase": task.phase,
                "called_at": called_at,
                "model": model,
                "ok": ok,
                "status": status,
                "error": error,
                "response": response,
            },
        )
        if ok:
            ctx.captured.queries.add(task.key)
    else:
        text = attribute_extraction.extraction_response_text(response) if response else ""
        parsed = attribute_extraction.parse_extraction_response(response) if response else None
        append_jsonl(
            ctx.out_dir / ATTR_FILE,
            {
                "name": task.key,
                "origin": task.origin,
                "phase": task.phase,
                "called_at": called_at,
                "model": model,
                "ok": ok,
                "status": status,
                "error": error,
                "response_text": text,
                "parsed_brand": (parsed or {}).get("brand"),
                "parsed_keywords": (parsed or {}).get("keywords"),
            },
        )
        if ok:
            ctx.captured.names.add(task.key)


def _run_phase(ctx: RunContext, phase: str, tasks: list[Task]) -> None:
    for task in tasks:
        if ctx.total_calls >= ctx.max_calls:
            ctx.stop_reason = "max_calls"
            return
        _execute_call(ctx, task)
        if ctx.consecutive_auth_errors >= MAX_CONSECUTIVE_AUTH_ERRORS:
            ctx.stop_reason = "auth_quota_errors"
            return


def _write_run_log(ctx: RunContext, *, started_at: str, phases: list[str]) -> None:
    append_jsonl(
        ctx.out_dir / RUN_LOG_FILE,
        {
            "started_at": started_at,
            "finished_at": _now_iso(),
            "phases": phases,
            "max_calls": ctx.max_calls,
            "total_calls": ctx.total_calls,
            "models": {
                "comps": registry.comps_config(_COMPS_BACKEND)["model_id"],
                "attribute_extraction": registry.attribute_extractor_config(_ATTR_BACKEND)[
                    "model_id"
                ],
            },
            "per_phase": {
                phase: {
                    "planned": ctx.stats[phase].planned,
                    "actual": ctx.stats[phase].actual,
                    "errors": ctx.stats[phase].errors,
                }
                for phase in phases
            },
            "stop_reason": ctx.stop_reason or "completed",
        },
    )


# --- 진입점 --------------------------------------------------------------------


def parse_phases(value: str) -> list[str]:
    selected = {part.strip().upper() for part in value.split(",") if part.strip()}
    unknown = selected - set(PHASE_ORDER)
    if unknown or not selected:
        raise argparse.ArgumentTypeError(f"--phase는 A,B,C,D 중에서 고른다: {value!r}")
    return [phase for phase in PHASE_ORDER if phase in selected]  # 실행 순서는 항상 A→B→C→D


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--phase", type=parse_phases, default=list(PHASE_ORDER), help="예: A,B (기본 A,B,C,D)"
    )
    parser.add_argument(
        "--execute", action="store_true", help="실제 GMS 호출(--max-calls 필수). 없으면 계획만"
    )
    parser.add_argument("--max-calls", type=int, default=None, help="전 묶음 합산 호출 상한")
    parser.add_argument("--sleep", type=float, default=1.0, help="호출 사이 대기(초), 기본 1.0")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="출력 폴더")
    return parser


def main(
    argv: list[str] | None = None,
    *,
    generate: Callable[..., dict] | None = None,
    corpus_loader: Callable[[], list[CorpusRow]] = load_corpus_rows,
    brand_loader: Callable[[], dict[int, str]] = load_brand_names,
    api_key: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """종료 코드를 돌려준다. `generate`·로더·`api_key`·`sleep`은 테스트용 주입 지점이다."""
    parser = build_parser()
    args = parser.parse_args(argv)
    phases: list[str] = args.phase
    out_dir = Path(args.out_dir)

    if args.execute and (args.max_calls is None or args.max_calls <= 0):
        parser.error("--execute에는 --max-calls N(1 이상)이 반드시 필요하다")

    if args.execute:
        if api_key is None:
            from app.core.config import settings

            api_key = settings.gms_api_key
        api_key = api_key.strip()
        if not api_key:
            parser.error("GMS_API_KEY가 비어 있다(환경변수 또는 AI/.env) — 실행할 수 없다")

    rows = corpus_loader() if {"A", "B", "C"} & set(phases) else []
    brand_names = brand_loader() if {"A", "C"} & set(phases) else {}

    captured = load_captured(out_dir)
    tasks = build_tasks(
        phases, rows=rows, brand_names=brand_names, out_dir=out_dir, captured=captured
    )
    inputs = _input_counts(phases, rows, brand_names, out_dir)
    captured_counts = {phase: inputs[phase] - len(tasks[phase]) for phase in phases}

    print(
        format_plan(
            phases,
            inputs=inputs,
            tasks=tasks,
            captured_counts=captured_counts,
            out_dir=out_dir,
        )
    )
    if not args.execute:
        print("\n계획만 출력했다(GMS 호출 0건). 실제 실행: --execute --max-calls N")
        return 0

    if generate is None:
        generate = gms.generate_content
    out_dir.mkdir(parents=True, exist_ok=True)
    stats = {phase: PhaseStats(planned=len(tasks[phase])) for phase in phases}
    ctx = RunContext(
        out_dir=out_dir,
        api_key=api_key or "",
        generate=generate,
        sleep=sleep,
        sleep_seconds=args.sleep,
        max_calls=args.max_calls,
        captured=captured,
        stats=stats,
    )
    started_at = _now_iso()
    try:
        for phase in phases:
            if ctx.stop_reason:
                break
            phase_tasks = tasks[phase]
            if phase == "D":
                # A·C에서 방금 받은 응답까지 반영해 D 입력을 다시 만든다.
                phase_tasks = build_phase_d(
                    out_dir, ctx.captured.names | _phase_b_names(phases, rows)
                )
                stats[phase].planned = len(phase_tasks)
            _run_phase(ctx, phase, phase_tasks)
    except KeyboardInterrupt:
        ctx.stop_reason = "interrupted"
    finally:
        _write_run_log(ctx, started_at=started_at, phases=phases)

    print(
        f"\n실행 종료: 호출 {ctx.total_calls}건, 중단 이유 {ctx.stop_reason or 'completed'}"
        f" (기록: {out_dir})"
    )
    return 1 if ctx.stop_reason == "auth_quota_errors" else 0


if __name__ == "__main__":
    sys.exit(main())
