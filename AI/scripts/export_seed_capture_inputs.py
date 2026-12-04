"""BE 시드 SQL → GMS 수집 입력 파일(JSONL) 변환(CH040 보강).

운영 서버가 내려가 `product_corpus_item`·`GET /api/brands`를 못 읽을 때, BE 시드 SQL
(`product-seed.sql`, `seed.sql`의 브랜드 INSERT)을 읽어 `capture_gms_data.py`의
`--products-file`·`--brands-file` 입력을 만든다. **GMS·네트워크·DB에 닿지 않는다.** BE 파일은 읽기만 한다.

사용법 (`AI/`에서):
    python scripts/export_seed_capture_inputs.py
    python scripts/export_seed_capture_inputs.py --out-dir data/gms_capture/inputs

출력(`--out-dir`, 기본 `AI/data/gms_capture/inputs/`, 커밋하지 않는다):
    products.jsonl — {product_id, origin, title, brand, category_major, category_leaf, category}
    brands.jsonl   — {brand_id, name, name_en}

6종 카테고리(`category`) 대응은 **시드 변환 전용**이다(운영 `category_for_be_id`와 무관).
대응 없는 소분류는 null — 카테고리 없이 쿼리를 만든다.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_AI_ROOT = os.path.dirname(_SCRIPT_DIR)
_REPO_ROOT = os.path.dirname(_AI_ROOT)
sys.path.insert(0, _AI_ROOT)

from app.quality.schemas import GarmentCategory  # noqa: E402

_SEED_DIR = Path(_REPO_ROOT) / "BE" / "src" / "main" / "resources" / "db"
DEFAULT_PRODUCT_SEED = _SEED_DIR / "product-seed.sql"
DEFAULT_BRAND_SEED = _SEED_DIR / "seed.sql"
DEFAULT_OUT_DIR = Path(_AI_ROOT) / "data" / "gms_capture" / "inputs"

PRODUCTS_FILE = "products.jsonl"
BRANDS_FILE = "brands.jsonl"


class SeedParseError(ValueError):
    """시드 SQL을 읽을 수 없거나 형식이 기대와 다르다."""


# --- SQL 토크나이저 ------------------------------------------------------------

_PUNCT = "(),;="


@dataclass(frozen=True)
class Token:
    kind: str  # "str" | "punct" | "word"
    text: str  # str이면 `''`을 푼 값


def tokenize(sql: str) -> list[Token]:
    """문자열 리터럴(`''` 이스케이프)·`--`/`/* */` 주석·괄호·쉼표·단어로 쪼갠다.
    주석 표식은 문자열 밖에서만 인식한다."""
    tokens: list[Token] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
        elif sql.startswith("--", i):
            end = sql.find("\n", i)
            i = n if end < 0 else end + 1
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            if end < 0:
                raise SeedParseError("닫히지 않은 /* 주석")
            i = end + 2
        elif ch == "'":
            i += 1
            buf: list[str] = []
            while True:
                if i >= n:
                    raise SeedParseError("닫히지 않은 문자열 리터럴")
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        buf.append("'")
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(sql[i])
                i += 1
            tokens.append(Token("str", "".join(buf)))
        elif ch in _PUNCT:
            tokens.append(Token("punct", ch))
            i += 1
        else:
            start = i
            while (
                i < n
                and not sql[i].isspace()
                and sql[i] not in _PUNCT
                and sql[i] != "'"
                and not sql.startswith("--", i)
                and not sql.startswith("/*", i)
            ):
                i += 1
            tokens.append(Token("word", sql[start:i]))
    return tokens


def _is(token: Token, kind: str, text: str) -> bool:
    return token.kind == kind and token.text.upper() == text.upper()


def parse_insert(sql: str, table: str) -> tuple[list[str], list[list[list[Token]]]]:
    """`INSERT INTO <table> (cols) VALUES (...), (...);` 하나를 읽어 (컬럼, 튜플별 필드 토큰)을 준다.
    필드는 튜플 안 최상위 쉼표로만 나눈다(서브쿼리 괄호·문자열 속 쉼표는 나누지 않는다)."""
    tokens = tokenize(sql)
    start = None
    for idx in range(len(tokens) - 2):
        if (
            _is(tokens[idx], "word", "INSERT")
            and _is(tokens[idx + 1], "word", "INTO")
            and tokens[idx + 2].kind == "word"
            and tokens[idx + 2].text.lower() == table.lower()
        ):
            start = idx + 3
            break
    if start is None:
        raise SeedParseError(f"INSERT INTO {table} 문을 찾지 못했다")

    pos = start
    if not _is(tokens[pos], "punct", "("):
        raise SeedParseError(f"{table}: 컬럼 목록이 없다")
    columns: list[str] = []
    pos += 1
    while not _is(tokens[pos], "punct", ")"):
        if tokens[pos].kind == "word":
            columns.append(tokens[pos].text)
        pos += 1
    pos += 1
    if not (pos < len(tokens) and _is(tokens[pos], "word", "VALUES")):
        raise SeedParseError(f"{table}: VALUES가 없다")
    pos += 1

    tuples: list[list[list[Token]]] = []
    while pos < len(tokens):
        if _is(tokens[pos], "punct", ";"):
            break
        if _is(tokens[pos], "punct", ","):
            pos += 1
            continue
        if not _is(tokens[pos], "punct", "("):
            raise SeedParseError(f"{table}: 튜플 시작이 아닌 토큰 {tokens[pos].text!r}")
        depth = 0
        fields: list[list[Token]] = [[]]
        while True:
            if pos >= len(tokens):
                raise SeedParseError(f"{table}: 닫히지 않은 튜플")
            tok = tokens[pos]
            pos += 1
            if tok.kind == "punct" and tok.text == "(":
                depth += 1
                if depth == 1:
                    continue
            elif tok.kind == "punct" and tok.text == ")":
                depth -= 1
                if depth == 0:
                    break
            elif tok.kind == "punct" and tok.text == "," and depth == 1:
                fields.append([])
                continue
            fields[-1].append(tok)
        tuples.append(fields)
    return columns, tuples


def _check_width(table: str, columns: list[str], tuples: list[list[list[Token]]]) -> None:
    if not tuples:
        raise SeedParseError(f"{table}: 파싱된 행이 0건이다")
    for number, fields in enumerate(tuples, start=1):
        if len(fields) != len(columns):
            raise SeedParseError(
                f"{table}: {number}번째 튜플의 필드 수 {len(fields)} != 컬럼 수 {len(columns)}"
            )


def _literal(field: list[Token], what: str, number: int) -> str | None:
    """단일 문자열 리터럴 또는 NULL 필드의 값."""
    if len(field) == 1 and field[0].kind == "str":
        return field[0].text
    if len(field) == 1 and _is(field[0], "word", "NULL"):
        return None
    raise SeedParseError(f"{number}번째 행의 {what}이 문자열/NULL 리터럴이 아니다")


# --- 변환 ----------------------------------------------------------------------


def map_leaf_to_category(leaf: str | None) -> GarmentCategory | None:
    """BE 소분류 `name_en` → 6종. 시드 변환 전용이며 대응 없으면 None."""
    if not leaf:
        return None
    name = leaf.upper()
    if "KNIT" in name or name == "CARDIGAN":
        return GarmentCategory.top_knit
    if name == "SHIRT":
        return GarmentCategory.top_shirt
    if name == "JACKET":
        return GarmentCategory.outer_jacket
    if name == "COAT":
        return GarmentCategory.outer_coat
    if "SKIRT" in name:
        return GarmentCategory.bottom_skirt
    if name in {"DENIM", "CARGO_PANTS", "COTTON_PANTS", "JOGGER_PANTS", "SLACKS"} or name.endswith(
        "PANTS"
    ):
        return GarmentCategory.bottom_pants
    return None


def _category_names(field: list[Token]) -> tuple[str | None, str | None]:
    """카테고리 서브쿼리에서 `name_en = '...'` 값들을 순서대로 모은다.
    첫 값이 소분류(depth 3), 둘째가 대분류(depth 2)다."""
    values = [
        field[i + 2].text
        for i in range(len(field) - 2)
        if _is(field[i], "word", "name_en")
        and _is(field[i + 1], "punct", "=")
        and field[i + 2].kind == "str"
    ]
    leaf = values[0] if values else None
    major = values[1] if len(values) > 1 else None
    return major, leaf


def parse_products(sql: str) -> list[dict]:
    columns, tuples = parse_insert(sql, "product")
    _check_width("product", columns, tuples)
    for needed in ("title", "brand", "category_id"):
        if needed not in columns:
            raise SeedParseError(f"product: {needed} 컬럼이 없다")
    i_title, i_brand, i_cat = (columns.index(c) for c in ("title", "brand", "category_id"))
    records: list[dict] = []
    for number, fields in enumerate(tuples, start=1):
        title = (_literal(fields[i_title], "title", number) or "").strip()
        if not title:
            raise SeedParseError(f"{number}번째 행의 title이 비어 있다")
        brand = _literal(fields[i_brand], "brand", number)
        major, leaf = _category_names(fields[i_cat])
        category = map_leaf_to_category(leaf)
        records.append(
            {
                "product_id": number,
                "origin": f"seed_product:{number}",
                "title": title,
                "brand": brand.strip() if brand and brand.strip() else None,
                "category_major": major,
                "category_leaf": leaf,
                "category": category.value if category else None,
            }
        )
    return records


def parse_brands(sql: str) -> list[dict]:
    columns, tuples = parse_insert(sql, "brand")
    _check_width("brand", columns, tuples)
    if columns[:2] != ["name", "name_en"] or len(columns) != 2:
        raise SeedParseError(f"brand: 예상과 다른 컬럼 {columns}")
    records: list[dict] = []
    for number, fields in enumerate(tuples, start=1):
        name = (_literal(fields[0], "name", number) or "").strip()
        name_en = (_literal(fields[1], "name_en", number) or "").strip()
        if not name and not name_en:
            raise SeedParseError(f"{number}번째 브랜드의 name·name_en이 모두 비어 있다")
        records.append({"brand_id": number, "name": name, "name_en": name_en})
    return records


def write_jsonl(path: Path, records: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--product-seed", default=str(DEFAULT_PRODUCT_SEED))
    parser.add_argument("--brand-seed", default=str(DEFAULT_BRAND_SEED))
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        products = parse_products(Path(args.product_seed).read_text(encoding="utf-8"))
        brands = parse_brands(Path(args.brand_seed).read_text(encoding="utf-8"))
    except (OSError, SeedParseError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_jsonl(out_dir / PRODUCTS_FILE, products)
    write_jsonl(out_dir / BRANDS_FILE, brands)

    per_category = Counter(p["category"] or "(없음)" for p in products)
    print(f"상품 {len(products)}건 -> {out_dir / PRODUCTS_FILE}")
    print(f"브랜드 {len(brands)}건 -> {out_dir / BRANDS_FILE}")
    for name, count in sorted(per_category.items()):
        print(f"  카테고리 {name}: {count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
