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
    chat_cards.jsonl — 채팅 에이전트 수집(CH042)용 상품 카드. 시드 101건 전부(제목 중복 제거 없음)

6종 카테고리(`category`) 대응은 **시드 변환 전용**이다(운영 `category_for_be_id`와 무관).
대응 없는 소분류는 null — 카테고리 없이 쿼리를 만든다.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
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
CARDS_FILE = "chat_cards.jsonl"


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


# --- 상품 카드(CH042) ----------------------------------------------------------

# 가상 실측치수를 붙이는 대분류와 항목별 cm 범위. 키는 BE가 쓰는 어휘(`ProductCreateRequest`
# 예시 `총장`·`어깨너비`, 시드 설명의 `가슴단면`·`소매길이`·`허리단면` 등)를 따른다.
# 항목 순서가 곧 문장 순서다. 가방·신발·잡화는 대상이 아니다.
_SYNTHETIC_MEASUREMENT_RANGES: dict[str, tuple[tuple[str, int, int], ...]] = {
    "TOP": (("총장", 58, 76), ("어깨너비", 38, 52), ("가슴단면", 46, 62), ("소매길이", 20, 62)),
    "OUTER": (("총장", 62, 92), ("어깨너비", 42, 54), ("가슴단면", 52, 66), ("소매길이", 56, 67)),
    "BOTTOM": (
        ("총장", 90, 112),
        ("허리단면", 34, 46),
        ("허벅지단면", 25, 34),
        ("밑위", 25, 34),
        ("밑단", 18, 27),
    ),
    "DRESS_JUMPSUIT": (
        ("총장", 85, 125),
        ("어깨너비", 34, 44),
        ("가슴단면", 42, 54),
        ("허리단면", 34, 46),
    ),
}


# 설명에 적힌 판매자 실측(CH042 "재시험 뒤 보강" 3). 부위 이름 → BE 치수 키. 긴 이름을 먼저 맞춘다.
_DESCRIPTION_PART_KEYS: dict[str, str] = {
    "총기장": "총장",
    "총장": "총장",
    "기장": "총장",
    "어깨": "어깨너비",
    "가슴": "가슴단면",
    "소매": "소매길이",
    "허리": "허리단면",
    "허벅지": "허벅지단면",
    "밑위": "밑위",
    "밑단": "밑단",
}
_PART = "|".join(_DESCRIPTION_PART_KEYS)
_NUM = r"\d+(?:\.\d+)?"
# 숫자 뒤가 숫자·소수부·범위(~, -숫자)·인치이면 치수로 읽지 않는다(문장 끝 마침표는 괜찮다).
_NUM_END = r"(?!\d|\.\d|\s*(?:~|-\s*\d|인치))"
# "허리 40", "허리단면48.5", "어깨단면:40", "허벅지 단면 30", "소매길이:26"
_PART_VALUE = re.compile(rf"({_PART})(?:\s*(?:단면|길이|너비))?\s*:?\s*({_NUM}){_NUM_END}")
# "총장 / 허리단면 / 밑위 : 100 / 41 / 34" (이름 목록 : 값 목록)
_PART_TABLE = re.compile(
    rf"((?:(?:{_PART})(?:단면|길이|너비)?\s*/\s*)+(?:{_PART})(?:단면|길이|너비)?)"
    rf"\s*:\s*({_NUM}(?:\s*/\s*{_NUM})+)"
)
_MEASUREMENT_ORDER = (
    "총장",
    "어깨너비",
    "가슴단면",
    "소매길이",
    "허리단면",
    "허벅지단면",
    "밑위",
    "밑단",
)
MIN_DESCRIPTION_MEASUREMENTS = 2


def _number(text: str) -> int | float:
    value = float(text)
    return int(value) if value.is_integer() else value


def _part_key(name: str) -> str:
    for part, key in _DESCRIPTION_PART_KEYS.items():
        if name.startswith(part):
            return key
    raise KeyError(name)


def description_measurements(description: str | None) -> dict[str, int | float]:
    """설명에서 "부위 이름 + 숫자"를 읽은 치수(cm). 부위마다 처음 읽힌 값을 쓴다. 대응표에 없는
    부위(엉덩이·품·너비·가단 등)와 범위값(42~52)·인치는 읽지 않는다."""
    if not description:
        return {}
    found: dict[str, int | float] = {}
    for table in _PART_TABLE.finditer(description):
        names = [n.strip() for n in table.group(1).split("/")]
        values = [v.strip() for v in table.group(2).split("/")]
        if len(names) == len(values):
            for name, value in zip(names, values, strict=True):
                found.setdefault(_part_key(name), _number(value))
    for match in _PART_VALUE.finditer(description):
        found.setdefault(_DESCRIPTION_PART_KEYS[match.group(1)], _number(match.group(2)))
    return {key: found[key] for key in _MEASUREMENT_ORDER if key in found}


def synthetic_measurements(product_id: int, major: str | None) -> dict[str, int] | None:
    """의류 대분류에만 상품 번호 고정 난수로 만든 가상 실측치수(cm). 같은 입력이면 늘 같은 값."""
    ranges = _SYNTHETIC_MEASUREMENT_RANGES.get(major or "")
    if ranges is None:
        return None
    rng = random.Random(product_id)
    return {key: rng.randint(low, high) for key, low, high in ranges}


def build_seed_sentence(
    *,
    title: str,
    brand: str | None,
    condition_grade: str | None,
    material: str | None,
    measurements: dict[str, int] | None,
    price: int | None,
) -> str:
    """BE `LiveProductService.buildSeedContent`의 파이썬 이식 — 운영 워커가 받는 seed 문장과 같다.
    경매 여부는 판매 방식이 아니라 `price`가 null이냐로 가른다(BE도 `card.price() != null`)."""
    content = title
    if brand is not None:
        content += f" ({brand})"
    if condition_grade is not None:
        content += f", 상태등급 {condition_grade}"
    if material is not None:
        content += f", 소재 {material}"
    if measurements:
        # BE는 `key + " " + value + "cm"`을 ", "로 잇고 뒤에 "입니다"를 바로 붙인다.
        joined = ", ".join(f"{key} {value}cm" for key, value in measurements.items())
        content += f", 실측치수는 {joined}입니다"
    if price is not None:
        content += f". 가격은 {price}원입니다."
    else:
        content += ". 가격은 경매로 진행됩니다."
    return content


def _optional_text(field: list[Token], what: str, number: int) -> str | None:
    value = _literal(field, what, number)
    return value.strip() if value and value.strip() else None


def _price(field: list[Token], number: int) -> int | None:
    if len(field) == 1 and _is(field[0], "word", "NULL"):
        return None
    if len(field) == 1 and field[0].kind == "word" and field[0].text.isdigit():
        return int(field[0].text)
    raise SeedParseError(f"{number}번째 행의 price가 정수/NULL 리터럴이 아니다")


def parse_product_cards(sql: str) -> list[dict]:
    """시드 상품 전체(제목 중복 제거 없이)를 채팅 에이전트 수집용 카드로 바꾼다.
    번호는 `parse_products`와 같다. 시드에 없는 컬럼은 null로 둔다."""
    columns, tuples = parse_insert(sql, "product")
    _check_width("product", columns, tuples)
    for needed in ("title", "brand", "category_id"):
        if needed not in columns:
            raise SeedParseError(f"product: {needed} 컬럼이 없다")

    def col(fields: list[list[Token]], name: str) -> list[Token] | None:
        return fields[columns.index(name)] if name in columns else None

    cards: list[dict] = []
    for number, fields in enumerate(tuples, start=1):

        def text(name: str, fields: list[list[Token]] = fields, number: int = number) -> str | None:
            field = col(fields, name)
            return None if field is None else _optional_text(field, name, number)

        title = text("title")
        if not title:
            raise SeedParseError(f"{number}번째 행의 title이 비어 있다")
        major, leaf = _category_names(fields[columns.index("category_id")])
        price_field = col(fields, "price")
        price = None if price_field is None else _price(price_field, number)
        brand, grade, material = text("brand"), text("condition_grade"), text("material")
        description = text("description")
        measurements = synthetic_measurements(number, major)
        synthetic = measurements is not None
        read = description_measurements(description) if synthetic else {}
        if len(read) >= MIN_DESCRIPTION_MEASUREMENTS:
            measurements, synthetic = read, False
        cards.append(
            {
                "product_id": number,
                "origin": f"seed_product:{number}",
                "title": title,
                "brand": brand,
                "description": description,
                "condition_grade": grade,
                "size_label": text("size_label"),
                "color": text("color"),
                "material": material,
                "sale_type": text("sale_type"),
                "price": price,
                "category_major": major,
                "category_leaf": leaf,
                "measurements": measurements,
                "synthetic_measurements": synthetic,
                "description_measurement_count": len(read),
                "seed_sentence": build_seed_sentence(
                    title=title,
                    brand=brand,
                    condition_grade=grade,
                    material=material,
                    measurements=measurements,
                    price=price,
                ),
            }
        )
    return cards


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
        cards = parse_product_cards(Path(args.product_seed).read_text(encoding="utf-8"))
    except (OSError, SeedParseError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_jsonl(out_dir / PRODUCTS_FILE, products)
    write_jsonl(out_dir / BRANDS_FILE, brands)
    write_jsonl(out_dir / CARDS_FILE, cards)

    per_category = Counter(p["category"] or "(없음)" for p in products)
    print(f"상품 {len(products)}건 -> {out_dir / PRODUCTS_FILE}")
    print(f"브랜드 {len(brands)}건 -> {out_dir / BRANDS_FILE}")
    synthetic = sum(1 for c in cards if c["synthetic_measurements"])
    from_description = [c for c in cards if c["measurements"] and not c["synthetic_measurements"]]
    print(
        f"상품 카드 {len(cards)}건(가상 실측치수 {synthetic}건, 설명 실측 {len(from_description)}건)"
        f" -> {out_dir / CARDS_FILE}"
    )
    under = [c["product_id"] for c in cards if c["description_measurement_count"] == 1]
    if under:
        print(
            f"  설명에 치수가 있으나 {MIN_DESCRIPTION_MEASUREMENTS}개 미만으로 읽힘 {len(under)}건: {under}"
        )
    for name, count in sorted(per_category.items()):
        print(f"  카테고리 {name}: {count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
