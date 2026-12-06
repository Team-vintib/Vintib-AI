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
- 이미 받은 것은 다시 부르지 않는다 — 끊겨도 같은 명령으로 이어 간다. 받은 것의 기준:
  - A·C: 성공(`ok`)한 쿼리. `--retry-empty`를 주면 매물이 0건인 쿼리는 한 번 더 부른다
    (성공 응답이 `MAX_EMPTY_ATTEMPTS`개 쌓이면 그만 부른다).
  - B·D: 성공 + 운영 파서로 파싱됨 + 키워드 1개 이상. 쓸 수 없는 응답은 같은 명령으로 다시 부른다.
- 429는 30초·60초 기다렸다 최대 2번 다시 부른다(재시도도 `--max-calls`에 센다).
- 인증·쿼터 오류(HTTP 401/403/429)로 끝난 호출이 연달아 3번이면 멈춘다(키 만료 신호). 429는 재시도까지
  실패한 호출만 센다. 그 밖의 오류는 기록하고 계속한다.
- 호출마다 파일에 한 줄 쓰고 바로 flush한다. 키(`GMS_API_KEY`)는 파일·로그·출력 어디에도 남기지 않는다.

사용법 (`AI/`에서):
    python scripts/capture_gms_data.py                              # 계획만 출력
    python scripts/capture_gms_data.py --execute --max-calls 20     # 소량 실행
    python scripts/capture_gms_data.py --phase A,B --execute --max-calls 200
    python scripts/capture_gms_data.py --phase A,C --retry-empty --execute --max-calls 31

서버(DB·BE)가 내려가 있을 때 — BE 시드 SQL을 입력 파일로 바꿔서 쓴다(GMS·네트워크 없이 변환):
    python scripts/export_seed_capture_inputs.py
    python scripts/capture_gms_data.py --products-file data/gms_capture/inputs/products.jsonl --brands-file data/gms_capture/inputs/brands.jsonl
    (둘 중 하나만 줘도 된다 — 안 준 쪽은 DB/BE에서 읽는다)

출력(`--out-dir`, 기본 `AI/data/gms_capture/`, 커밋하지 않는다):
    comps_raw.jsonl   — A·C 호출마다 쿼리·출처·시각·모델·HTTP 상태·원본 응답 JSON 전체
    attr_labels.jsonl — B·D 호출마다 이름·출처·시각·모델·응답 텍스트·파싱한 브랜드/키워드·
                        finishReason·원본 응답 JSON 전체
    run_log.jsonl     — 실행마다 묶음별 계획·실제 호출 수, 오류 수, 중단 이유

설계: docs/plans/AI/CH040-gms-data-capture.md
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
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
# 429(속도 제한)는 이만큼 기다렸다 같은 호출을 다시 부른다 — 길이가 최대 재시도 횟수다.
RATE_LIMIT_STATUS = 429
RETRY_DELAYS_SECONDS = (30.0, 60.0)
# --retry-empty: 매물 0건 쿼리는 성공 응답이 이 수에 이르면 더 부르지 않는다(처음 1번 + 재시도 1번).
MAX_EMPTY_ATTEMPTS = 2
# B·D 타임아웃. 운영 추출기(registry, 15초)는 동기 경로라 짧고 정규식 폴백이 있지만, 수집은 출력이
# 길어져 15초를 넘으면 받은 응답을 그냥 버리게 된다. 프롬프트·모델·출력 한도는 운영과 같다.
ATTR_TIMEOUT_SECONDS = 60.0
DEFAULT_SLEEP_SECONDS = 2.0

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
    # 파일 입력(시드 변환)용 — DB 경로에서는 비어 있다.
    brand_name: str | None = None
    category: GarmentCategory | None = None
    origin: str | None = None


@dataclass(frozen=True)
class Task:
    """GMS 호출 1건. `key`는 쿼리(A·C) 또는 상품명(B·D) — 이어 받기·중복 제거의 기준."""

    phase: str
    key: str
    origin: str


@dataclass
class PhaseStats:
    planned: int = 0
    actual: int = 0  # 실제 HTTP 호출 수(429 재시도 포함)
    errors: int = 0  # 재시도까지 실패로 끝난 호출 수
    retries: int = 0  # 429 재시도 수(`actual`에 포함)


@dataclass
class Captured:
    """출력 파일 기준으로 이미 받은 쿼리·상품명(이어 받기 때 건너뛴다)과 계획 출력용 집계."""

    queries: set[str] = field(default_factory=set)
    names: set[str] = field(default_factory=set)
    # 성공했지만 매물이 0건인 쿼리 → 묶음(A·C). `queries`에 들어 있을 수도 있다(재시도 안 할 때).
    empty_queries: dict[str, str] = field(default_factory=dict)
    # 성공했지만 쓸 수 없는 응답만 있는 이름 → 묶음(B·D). `names`에는 없다(다시 부른다).
    unusable_names: dict[str, str] = field(default_factory=dict)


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


def load_corpus_file(path: Path) -> list[CorpusRow]:
    """`export_seed_capture_inputs.py`가 만든 products.jsonl을 읽는다(DB 대신). 형식이 틀리면 ValueError."""
    rows: list[CorpusRow] = []
    for number, record in enumerate(read_jsonl(path), start=1):
        title = record.get("title")
        if not isinstance(title, str) or not isinstance(record.get("product_id"), int):
            raise ValueError(f"{path}: {number}번째 줄에 product_id(정수)·title(문자열)이 필요하다")
        category_value = record.get("category")
        try:
            category = GarmentCategory(category_value) if category_value else None
        except ValueError:
            raise ValueError(
                f"{path}: {number}번째 줄의 category {category_value!r}는 6종이 아니다"
            )
        brand = record.get("brand")
        origin = record.get("origin")
        rows.append(
            CorpusRow(
                product_id=record["product_id"],
                title=title,
                brand_id=None,
                brand_name=brand if isinstance(brand, str) and brand.strip() else None,
                category=category,
                origin=origin if isinstance(origin, str) and origin else None,
            )
        )
    if not rows:
        raise ValueError(f"{path}: 읽을 상품이 없다(파일이 비었거나 형식이 다르다)")
    return rows


def load_brands_file(path: Path) -> tuple[dict[int, str], dict[int, tuple[str, ...]]]:
    """brands.jsonl → (`{brand_id: 표시·쿼리용 이름}`, `{brand_id: (이름, 영문명)}`). 이름은 한글 우선."""
    names: dict[int, str] = {}
    aliases: dict[int, tuple[str, ...]] = {}
    for number, record in enumerate(read_jsonl(path), start=1):
        brand_id = record.get("brand_id")
        if not isinstance(brand_id, int):
            raise ValueError(f"{path}: {number}번째 줄에 brand_id(정수)가 필요하다")
        name = str(record.get("name") or "").strip()
        name_en = str(record.get("name_en") or "").strip()
        display = name or name_en
        if not display:
            continue
        names[brand_id] = display
        aliases[brand_id] = tuple(dict.fromkeys(n for n in (name, name_en) if n))
    if not names:
        raise ValueError(f"{path}: 읽을 브랜드가 없다(파일이 비었거나 형식이 다르다)")
    return names, aliases


def _origin(row: CorpusRow) -> str:
    return row.origin or f"product:{row.product_id}"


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
        brand = row.brand_name or (
            brand_names.get(row.brand_id) if row.brand_id is not None else None
        )
        category = row.category or category_for_be_id(row.category_id)
        query = comps.build_query(title, brand, category)
        if query in seen:
            continue
        seen.add(query)
        tasks.append(Task("A", query, _origin(row)))
    return tasks


def build_phase_b(rows: Iterable[CorpusRow]) -> list[Task]:
    tasks: list[Task] = []
    seen: set[str] = set()
    for row in rows:
        name = normalize_name(row.title)
        if not name or name in seen:
            continue
        seen.add(name)
        tasks.append(Task("B", name, _origin(row)))
    return tasks


def _brand_counts(
    rows: list[CorpusRow],
    brand_names: dict[int, str],
    brand_aliases: dict[int, tuple[str, ...]] | None,
) -> dict[int, int]:
    """브랜드별 상품 수: brand_id가 같은 행 + 제목(casefold)에 이름·영문명이 들어간 행.
    한 행은 브랜드당 최대 1번만 센다."""
    aliases = brand_aliases or {}
    titles = [row.title.casefold() for row in rows]
    counts: dict[int, int] = {}
    for brand_id, name in brand_names.items():
        needles = [n.casefold() for n in (aliases.get(brand_id) or (name,)) if n.strip()]
        counts[brand_id] = sum(
            1
            for row, title in zip(rows, titles, strict=True)
            if row.brand_id == brand_id or any(needle in title for needle in needles)
        )
    return counts


def build_phase_c(
    rows: Iterable[CorpusRow],
    brand_names: dict[int, str],
    brand_aliases: dict[int, tuple[str, ...]] | None = None,
) -> list[Task]:
    """브랜드 × 6종. 등록 상품이 많은 브랜드부터(동수면 brand_id 순) — 상한에 걸려도 값어치 큰
    칸이 먼저 채워진다. 상품 수는 brand_id 일치 + 제목에 이름·영문명이 들어간 행(행당 1회)."""
    counts = _brand_counts(list(rows), brand_names, brand_aliases)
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


def comps_item_count(record: dict) -> int | None:
    """A·C 한 줄을 운영 파서로 다시 파싱한 매물 수. 실패 줄·원본 없는 줄은 None."""
    if not record.get("ok") or not isinstance(record.get("response"), dict):
        return None
    return len(comps.parse_comps_response(record["response"], source=_COMPS_BACKEND).items)


def attr_record_usable(record: dict) -> bool:
    """B·D 한 줄이 쓸 수 있는 라벨인가 — 성공 + 운영 파서로 파싱됨 + 키워드 1개 이상.

    원본(`response`)이 있으면 지금 파서로 다시 판정한다(파서를 고치면 판정도 따라간다). 원본이 없는
    1차 수집 줄은 저장해 둔 `parsed_keywords`로 본다."""
    if not record.get("ok"):
        return False
    response = record.get("response")
    if isinstance(response, dict):
        keywords = (attribute_extraction.parse_extraction_response(response) or {}).get("keywords")
    else:
        keywords = record.get("parsed_keywords")
    return isinstance(keywords, list) and any(str(k).strip() for k in keywords)


def load_captured(out_dir: Path, *, retry_empty: bool = False) -> Captured:
    """`retry_empty`면 매물 0건 쿼리 중 성공 응답이 `MAX_EMPTY_ATTEMPTS`개 미만인 것을 받은 것으로 치지 않는다."""
    captured = Captured()
    ok_attempts: dict[str, int] = {}
    nonempty: set[str] = set()
    for record in read_jsonl(out_dir / COMPS_FILE):
        query = record.get("query")
        if not record.get("ok") or not isinstance(query, str):
            continue
        ok_attempts[query] = ok_attempts.get(query, 0) + 1
        if comps_item_count(record):
            nonempty.add(query)
        else:
            captured.empty_queries[query] = str(record.get("phase") or "")
    for query, attempts in ok_attempts.items():
        if query in nonempty:
            captured.empty_queries.pop(query, None)
        if not retry_empty or query in nonempty or attempts >= MAX_EMPTY_ATTEMPTS:
            captured.queries.add(query)

    for record in read_jsonl(out_dir / ATTR_FILE):
        name = record.get("name")
        if not isinstance(name, str):
            continue
        if attr_record_usable(record):
            captured.names.add(name)
        elif record.get("ok"):
            captured.unusable_names[name] = str(record.get("phase") or "")
    for name in captured.names:
        captured.unusable_names.pop(name, None)
    return captured


def retryable_empty_queries(out_dir: Path) -> set[str]:
    """`--retry-empty`로 다시 부를 수 있는 0건 쿼리(성공 응답이 `MAX_EMPTY_ATTEMPTS`개 미만)."""
    every = load_captured(out_dir)
    limited = load_captured(out_dir, retry_empty=True)
    return every.queries - limited.queries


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
    brand_aliases: dict[int, tuple[str, ...]] | None = None,
) -> dict[str, list[Task]]:
    """선택한 묶음의 **아직 안 받은** 호출 목록. D는 파일에 이미 있는 응답 기준이다."""
    tasks: dict[str, list[Task]] = {}
    for phase in phases:
        if phase == "A":
            built = build_phase_a(rows, brand_names)
        elif phase == "B":
            built = build_phase_b(rows)
        elif phase == "C":
            built = build_phase_c(rows, brand_names, brand_aliases)
        else:
            built = build_phase_d(out_dir, captured.names | _phase_b_names(phases, rows))
        done = captured.queries if phase in SEARCH_PHASES else captured.names
        tasks[phase] = [t for t in built if t.key not in done]
    return tasks


def _input_counts(
    phases: list[str],
    rows: list[CorpusRow],
    brand_names: dict[int, str],
    out_dir: Path,
    brand_aliases: dict[int, tuple[str, ...]] | None = None,
) -> dict[str, int]:
    """묶음별 전체 입력 수(이미 받은 것 포함)."""
    counts: dict[str, int] = {}
    for phase in phases:
        if phase == "A":
            counts[phase] = len(build_phase_a(rows, brand_names))
        elif phase == "B":
            counts[phase] = len(build_phase_b(rows))
        elif phase == "C":
            counts[phase] = len(build_phase_c(rows, brand_names, brand_aliases))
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
    source: str | None = None,
    notes: list[str] | None = None,
) -> str:
    comps_model = registry.comps_config(_COMPS_BACKEND)["model_id"]
    attr_model = registry.attribute_extractor_config(_ATTR_BACKEND)["model_id"]
    lines = [
        "[GMS 데이터 수집 계획]",
        f"출력 폴더: {out_dir}",
        f"입력: {source or '상품 DB / 브랜드 BE'}",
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
    lines += notes or []
    if "D" in phases:
        lines.append(
            "※ D는 이미 파일에 있는 A·C 응답의 매물 제목 기준이다 — A·C를 새로 받으면 늘어난다."
        )
    return "\n".join(lines)


def plan_notes(
    phases: list[str], captured: Captured, *, retryable_empty: set[str], retry_empty: bool
) -> list[str]:
    """계획 표 아래에 붙는 품질 집계: A·C 매물 0건 쿼리 수, B·D 쓸 수 없는 응답 수."""

    def per_phase(mapping: dict[str, str], selected: list[str]) -> str:
        return ", ".join(f"{p} {sum(1 for v in mapping.values() if v == p)}개" for p in selected)

    notes: list[str] = []
    search = [p for p in phases if p in SEARCH_PHASES]
    plain = [p for p in phases if p not in SEARCH_PHASES]
    if search:
        state = "이번 호출에 포함" if retry_empty else "--retry-empty를 주면 다시 부름"
        retryable = sum(1 for q in retryable_empty if captured.empty_queries.get(q) in search)
        notes.append(
            f"매물 0건 쿼리: {per_phase(captured.empty_queries, search)}"
            f" (다시 부를 수 있는 것 {retryable}개 — {state})"
        )
    if plain:
        notes.append(
            f"쓸 수 없는 응답(파싱 실패·키워드 없음): {per_phase(captured.unusable_names, plain)}"
            " (이번 호출에 포함)"
        )
    return notes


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
    retry_empty: bool = False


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

    timeout = config["timeout_seconds"] if search else ATTR_TIMEOUT_SECONDS

    attempts = 0
    while True:
        called_at = _now_iso()
        response: dict | None = None
        status: int | None = None
        error: str | None = None
        ctx.total_calls += 1
        ctx.stats[task.phase].actual += 1
        attempts += 1
        try:
            response = ctx.generate(
                api_key=ctx.api_key,
                model=model,
                prompt=prompt,
                timeout=timeout,
                max_output_tokens=config["max_output_tokens"],
                use_search=search,
            )
            status = 200
        except gms.GmsError as exc:
            status = exc.status
            error = str(exc)
        except Exception as exc:  # noqa: BLE001 — 한 건의 이상이 전체 수집을 멈추면 안 된다
            error = f"{type(exc).__name__}: {exc}"
        # 429만 기다렸다 같은 호출을 다시 부른다. 재시도도 상한에 세므로 상한에 닿으면 그만둔다.
        if (
            status == RATE_LIMIT_STATUS
            and attempts <= len(RETRY_DELAYS_SECONDS)
            and ctx.total_calls < ctx.max_calls
        ):
            ctx.stats[task.phase].retries += 1
            ctx.sleep(RETRY_DELAYS_SECONDS[attempts - 1])
            continue
        break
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
                "attempts": attempts,
                "response": response,
            },
        )
        if ok:
            ctx.captured.queries.add(task.key)
    else:
        text = attribute_extraction.extraction_response_text(response) if response else ""
        parsed = attribute_extraction.parse_extraction_response(response) if response else None
        record = {
            "name": task.key,
            "origin": task.origin,
            "phase": task.phase,
            "called_at": called_at,
            "model": model,
            "ok": ok,
            "status": status,
            "error": error,
            "attempts": attempts,
            "finish_reason": (
                attribute_extraction.extraction_finish_reason(response) if response else None
            ),
            "response_text": text,
            "parsed_brand": (parsed or {}).get("brand"),
            "parsed_keywords": (parsed or {}).get("keywords"),
            "response": response,
        }
        append_jsonl(ctx.out_dir / ATTR_FILE, record)
        # 쓸 수 없는 응답은 받은 것으로 치지 않는다 — 다음 실행에서 다시 부른다.
        if attr_record_usable(record):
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
                    "retries": ctx.stats[phase].retries,
                }
                for phase in phases
            },
            "retry_empty": ctx.retry_empty,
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
    parser.add_argument(
        "--sleep",
        type=float,
        default=DEFAULT_SLEEP_SECONDS,
        help=f"호출 사이 대기(초), 기본 {DEFAULT_SLEEP_SECONDS}",
    )
    parser.add_argument(
        "--retry-empty",
        action="store_true",
        help=f"A·C에서 매물 0건인 쿼리를 다시 부른다(쿼리당 성공 응답 {MAX_EMPTY_ATTEMPTS}개까지)",
    )
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="출력 폴더")
    parser.add_argument(
        "--products-file",
        default=None,
        help="상품 JSONL(export_seed_capture_inputs.py 출력). 주면 DB 대신 이 파일을 읽는다",
    )
    parser.add_argument(
        "--brands-file",
        default=None,
        help="브랜드 JSONL(export_seed_capture_inputs.py 출력). 주면 BE 대신 이 파일을 읽는다",
    )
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

    for option, value in (
        ("--products-file", args.products_file),
        ("--brands-file", args.brands_file),
    ):
        if value is not None and not Path(value).is_file():
            parser.error(f"{option} 파일을 찾을 수 없다: {value}")

    rows: list[CorpusRow] = []
    brand_names: dict[int, str] = {}
    brand_aliases: dict[int, tuple[str, ...]] | None = None
    try:
        if {"A", "B", "C"} & set(phases):
            if args.products_file:
                rows = load_corpus_file(Path(args.products_file))
            else:
                rows = corpus_loader()
        if {"A", "C"} & set(phases):
            if args.brands_file:
                brand_names, brand_aliases = load_brands_file(Path(args.brands_file))
            else:
                brand_names = brand_loader()
    except ValueError as exc:
        parser.error(str(exc))
    source = (
        f"상품 {'파일(' + args.products_file + ')' if args.products_file else 'DB'}"
        f" / 브랜드 {'파일(' + args.brands_file + ')' if args.brands_file else 'BE'}"
    )

    captured = load_captured(out_dir, retry_empty=args.retry_empty)
    tasks = build_tasks(
        phases,
        rows=rows,
        brand_names=brand_names,
        out_dir=out_dir,
        captured=captured,
        brand_aliases=brand_aliases,
    )
    inputs = _input_counts(phases, rows, brand_names, out_dir, brand_aliases)
    captured_counts = {phase: inputs[phase] - len(tasks[phase]) for phase in phases}

    print(
        format_plan(
            phases,
            inputs=inputs,
            tasks=tasks,
            captured_counts=captured_counts,
            out_dir=out_dir,
            source=source,
            notes=plan_notes(
                phases,
                captured,
                retryable_empty=retryable_empty_queries(out_dir),
                retry_empty=args.retry_empty,
            ),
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
        retry_empty=args.retry_empty,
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
