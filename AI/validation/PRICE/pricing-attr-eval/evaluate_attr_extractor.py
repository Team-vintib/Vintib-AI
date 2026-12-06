"""정규식 속성 추출기를 받아 둔 수집물로 평가한다(CH044). **GMS를 호출하지 않는다.**

`scripts/capture_gms_data.py`가 받아 둔 파일만 읽는다.

- `comps_raw.jsonl`의 A 묶음: 등록 상품명으로 검색해 모델이 "같은 상품"이라고 돌려준 웹 매물.
  한 검색어의 등록 상품명과 매물 제목들을 **같은 상품 묶음**으로 본다.
- `attr_labels.jsonl`: 상품명·매물 제목의 LLM 속성 라벨(B·D 묶음). 보조 지표에만 쓴다.

지표는 사용자가 화면에서 겪는 일을 기준으로 잡았다(설계 문서 4절).

- 목록 채움률: 같은 키를 가진 다른 제목이 같은 묶음 안에 1개 이상 있는 제목의 비율.
  구매자 화면의 "동일 상품 시세" 목록이 비어 있지 않을 비율에 해당한다.
- 잘못 섞임률: 다른 묶음의 제목과 키가 같고 LLM 라벨(브랜드+키워드)까지 다른 제목의 비율.
  목록에 다른 상품이 섞이는 비율이다. 시드에는 색상·사이즈만 다른 같은 모델이 여럿 있어서,
  다른 검색어와 키가 같다는 것만으로는 잘못 묶였다고 볼 수 없다.
- 가격 제안 묶음 중 잘못 섞인 묶음: 키가 같은 제목이 3개 이상인 묶음(내부 시세로 가격이
  제안되는 조건) 중 위 기준으로 잘못 섞인 묶음의 비율.
- 쌍 재현율·오병합률: 같은 묶음 쌍 / 다른 묶음 쌍에서 키가 같은 비율.

묶음의 "같은 상품" 판정은 검색 모델이 한 것이라 틀린 쌍이 섞여 있다. 수치는 정답이 아니라
추출기 버전끼리 비교하는 용도다.

규칙을 라벨을 보고 만들기 때문에 개발용/확인용으로 나눈다. **검색어 단위로 먼저 나누고** 쌍은 그 안에서
만든다. 수집물은 실상품명이라 저장소에 넣지 않는다 — 이 스크립트는 건수와 비율만 출력한다
(`--show-residual`은 개발용 토큰을 그대로 출력하므로 로컬 확인에만 쓴다).

사용법 (`AI/`에서):
    python validation/PRICE/pricing-attr-eval/evaluate_attr_extractor.py
    python validation/PRICE/pricing-attr-eval/evaluate_attr_extractor.py --extractor legacy

설계: docs/plans/AI/CH044-regex-extractor-eval.md
"""

from __future__ import annotations

import argparse
import itertools
import os
import random
import sys
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

_AI_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)
sys.path.insert(0, _AI_ROOT)

from app.pricing import comps
from app.pricing.attribute_extraction import RegexAttributeExtractor
from app.pricing.product_match import normalize_title, resolve_brand_id
from scripts.capture_gms_data import (
    ATTR_FILE,
    COMPS_FILE,
    DEFAULT_OUT_DIR,
    attr_record_usable,
    load_brands_file,
    read_jsonl,
)

SEED = 20261206
HOLDOUT_RATIO = 0.3
PRICED_GROUP_MIN = 3  # 내부 시세로 가격이 제안되는 최소 매물 수(`internal_text`의 기준)

Key = tuple[int | None, frozenset[str]]
KeyFn = Callable[[str], Key]


@dataclass(frozen=True)
class Group:
    """한 검색어의 같은 상품 묶음. `titles[0]`이 등록 상품명이고 나머지가 웹 매물 제목이다."""

    origin: str
    titles: tuple[str, ...]


def legacy_key_fn(alias_map: dict[str, int]) -> KeyFn:
    """CH044 이전의 정규식 추출(토큰화 + 노이즈 18개 제거). 기준선 비교용으로 고정해 둔다."""

    def key(title: str) -> Key:
        brand_id = resolve_brand_id(brand_name=None, product_name=title, brand_alias_map=alias_map)
        return brand_id, frozenset(normalize_title(title))

    return key


def current_key_fn(alias_map: dict[str, int]) -> KeyFn:
    """지금 코드의 `RegexAttributeExtractor`."""
    extractor = RegexAttributeExtractor()

    def key(title: str) -> Key:
        extracted = extractor.extract(
            product_name=title, brand_name=None, brand_alias_map=alias_map
        )
        return extracted.brand_id, frozenset(extracted.tokens)

    return key


def load_groups(capture_dir: Path, product_titles: dict[str, str]) -> list[Group]:
    listings: dict[str, list[str]] = defaultdict(list)
    for record in read_jsonl(capture_dir / COMPS_FILE):
        if record.get("phase") != "A" or not record.get("ok"):
            continue
        response = record.get("response")
        origin = record.get("origin")
        if not isinstance(response, dict) or origin not in product_titles:
            continue
        fetched = comps.parse_comps_response(response, source="llm_web_search", max_comps=10)
        for item in fetched.items:
            if item.title not in listings[origin]:
                listings[origin].append(item.title)
    return [
        Group(origin=origin, titles=(product_titles[origin], *titles))
        for origin, titles in sorted(listings.items())
        if titles
    ]


def load_product_titles(capture_dir: Path) -> dict[str, str]:
    rows = read_jsonl(capture_dir / "inputs" / "products.jsonl")
    return {str(row["origin"]): str(row["title"]).strip() for row in rows if row.get("title")}


def load_labels(capture_dir: Path) -> dict[str, dict]:
    labels: dict[str, dict] = {}
    for record in read_jsonl(capture_dir / ATTR_FILE):
        if attr_record_usable(record) and isinstance(record.get("name"), str):
            labels[record["name"]] = record
    return labels


def split_groups(groups: list[Group]) -> tuple[list[Group], list[Group]]:
    """검색어 단위로 개발용/확인용을 나눈다. 같은 검색어의 제목이 양쪽에 걸치지 않는다."""
    shuffled = sorted(groups, key=lambda g: g.origin)
    random.Random(SEED).shuffle(shuffled)
    holdout_size = round(len(shuffled) * HOLDOUT_RATIO)
    return shuffled[holdout_size:], shuffled[:holdout_size]


def _ratio(numerator: int, denominator: int) -> str:
    if denominator == 0:
        return "0/0"
    return f"{numerator}/{denominator} ({numerator / denominator:.1%})"


def _label_key(record: dict | None, alias_map: dict[str, int]) -> tuple[str, frozenset[str]] | None:
    """LLM 라벨의 (브랜드, 키워드 토큰 집합). 라벨이 없으면 None.

    브랜드는 마스터로 해석되면 id로 통일한다 — 같은 브랜드의 한글·영문 표기를 다른 브랜드로 세지 않는다.
    """
    if record is None:
        return None
    brand = str(record.get("parsed_brand") or "")
    brand_id = (
        resolve_brand_id(brand_name=brand, product_name="", brand_alias_map=alias_map)
        if brand
        else None
    )
    brand_key = f"id:{brand_id}" if brand_id is not None else "".join(normalize_title(brand))
    return brand_key, _label_tokens(record)


def evaluate_pairs(
    groups: list[Group], key_fn: KeyFn, labels: dict[str, dict], alias_map: dict[str, int]
) -> dict[str, str]:
    """사용자 화면 기준 지표 + 쌍 지표.

    시드 상품에는 색상·사이즈만 다른 같은 모델이 여럿 있어서, 다른 검색어와 키가 같다고 모두
    잘못 묶인 것은 아니다. 그래서 "잘못 섞임"은 LLM 라벨(브랜드+키워드)까지 다른 경우만 센다.
    라벨이 없는 제목은 잘못 섞인 것으로 본다(보수적으로).
    """
    keyed: list[tuple[int, Key, tuple[str, frozenset[str]] | None]] = []
    for index, group in enumerate(groups):
        keyed += [
            (index, key_fn(title), _label_key(labels.get(title), alias_map))
            for title in group.titles
        ]

    by_key: dict[Key, list[int]] = defaultdict(list)
    for position, (_, key, _) in enumerate(keyed):
        by_key[key].append(position)

    def differs(a: int, b: int) -> bool:
        """서로 다른 묶음이고 LLM 라벨까지 다른가(라벨이 없으면 다르다고 본다)."""
        if keyed[a][0] == keyed[b][0]:
            return False
        return keyed[a][2] is None or keyed[a][2] != keyed[b][2]

    def wrongly_mixed(members: list[int]) -> bool:
        return any(differs(a, b) for a, b in itertools.combinations(members, 2))

    filled = mixed = wrong = 0
    for position, (index, key, _) in enumerate(keyed):
        members = by_key[key]
        filled += sum(1 for other in members if keyed[other][0] == index) >= 2
        mixed += any(keyed[other][0] != index for other in members)
        wrong += any(differs(position, other) for other in members)

    priced_groups = [members for members in by_key.values() if len(members) >= PRICED_GROUP_MIN]
    priced_wrong = sum(1 for members in priced_groups if wrongly_mixed(members))

    same = same_hit = cross = cross_hit = registered = registered_hit = 0
    for (index_a, key_a, _), (index_b, key_b, _) in itertools.combinations(keyed, 2):
        if index_a == index_b:
            same += 1
            same_hit += key_a == key_b
        else:
            cross += 1
            cross_hit += key_a == key_b
    for group in groups:
        product_key = key_fn(group.titles[0])
        for title in group.titles[1:]:
            registered += 1
            registered_hit += key_fn(title) == product_key

    return {
        "검색어(묶음) 수": str(len(groups)),
        "제목 수": str(len(keyed)),
        "목록 채움률": _ratio(filled, len(keyed)),
        "다른 검색어와 키가 같은 제목": _ratio(mixed, len(keyed)),
        "잘못 섞임률(라벨까지 다름)": _ratio(wrong, len(keyed)),
        "가격 제안 묶음 중 잘못 섞인 묶음": _ratio(priced_wrong, len(priced_groups)),
        "쌍 재현율(등록 상품명↔매물)": _ratio(registered_hit, registered),
        "쌍 재현율(같은 묶음 전체)": _ratio(same_hit, same),
        "오병합률(다른 묶음 쌍)": _ratio(cross_hit, cross),
    }


def _label_tokens(record: dict) -> frozenset[str]:
    tokens: set[str] = set()
    for keyword in record.get("parsed_keywords") or []:
        tokens.update(normalize_title(str(keyword)))
    return frozenset(tokens)


def evaluate_labels(
    groups: list[Group], labels: dict[str, dict], key_fn: KeyFn, alias_map: dict[str, int]
) -> dict[str, str]:
    """LLM 라벨과의 일치(보조 지표)."""
    total = exact = contained = brand_agree = extra = 0
    for title in {title for group in groups for title in group.titles}:
        record = labels.get(title)
        if record is None:
            continue
        brand_id, tokens = key_fn(title)
        label_tokens = _label_tokens(record)
        label_brand = str(record.get("parsed_brand") or "")
        label_brand_id = (
            resolve_brand_id(brand_name=label_brand, product_name="", brand_alias_map=alias_map)
            if label_brand
            else None
        )
        total += 1
        exact += tokens == label_tokens
        contained += label_tokens <= tokens
        brand_agree += brand_id == label_brand_id
        extra += len(tokens - label_tokens)
    return {
        "라벨이 있는 제목": str(total),
        "토큰 집합 완전 일치": _ratio(exact, total),
        "LLM 키워드가 모두 남음": _ratio(contained, total),
        "브랜드 판정 일치": _ratio(brand_agree, total),
        "추출기에만 남는 토큰(평균)": f"{extra / total:.2f}" if total else "0",
    }


def residual_tokens(groups: list[Group], labels: dict[str, dict], key_fn: KeyFn) -> Counter:
    """추출기에는 남고 LLM은 뺀 토큰 → (뺀 횟수, 남긴 횟수). 개발용 묶음에만 쓴다."""
    dropped: Counter = Counter()
    kept: Counter = Counter()
    for title in {title for group in groups for title in group.titles}:
        record = labels.get(title)
        if record is None:
            continue
        _, tokens = key_fn(title)
        label_tokens = _label_tokens(record)
        dropped.update(tokens - label_tokens)
        kept.update(tokens & label_tokens)
    return Counter({token: (count, kept[token]) for token, count in dropped.items()})


def _print_block(title: str, rows: dict[str, str]) -> None:
    print(f"\n[{title}]")
    for name, value in rows.items():
        print(f"  {name}: {value}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--capture-dir", default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--extractor", choices=["current", "legacy"], default="current")
    parser.add_argument("--split", choices=["dev", "holdout", "both"], default="both")
    parser.add_argument(
        "--show-residual",
        type=int,
        default=0,
        metavar="N",
        help="개발용 묶음에서 추출기에만 남는 토큰 상위 N개를 출력한다(실제 토큰이 나오므로 로컬 전용)",
    )
    args = parser.parse_args()

    capture_dir = Path(args.capture_dir).expanduser()
    _, aliases = load_brands_file(capture_dir / "inputs" / "brands.jsonl")
    alias_map = {
        alias.strip().lower(): brand_id for brand_id, names in aliases.items() for alias in names
    }
    key_fn = (legacy_key_fn if args.extractor == "legacy" else current_key_fn)(alias_map)
    groups = load_groups(capture_dir, load_product_titles(capture_dir))
    labels = load_labels(capture_dir)
    dev, holdout = split_groups(groups)

    print(f"추출기: {args.extractor} / 시드 {SEED} / 확인용 비율 {HOLDOUT_RATIO}")
    for name, part in (("dev", dev), ("holdout", holdout)):
        if args.split not in (name, "both"):
            continue
        label = "개발용" if name == "dev" else "확인용"
        _print_block(
            f"{label} — 화면 기준·쌍 지표", evaluate_pairs(part, key_fn, labels, alias_map)
        )
        _print_block(f"{label} — LLM 라벨 대조", evaluate_labels(part, labels, key_fn, alias_map))

    if args.show_residual:
        print("\n[개발용 — 추출기에만 남는 토큰: 토큰 (LLM이 뺀 횟수, 남긴 횟수)]")
        ranked = sorted(residual_tokens(dev, labels, key_fn).items(), key=lambda kv: -kv[1][0])
        for token, (dropped, kept) in ranked[: args.show_residual]:
            print(f"  {token} ({dropped}, {kept})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
