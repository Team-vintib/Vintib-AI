"""시드 SQL → 수집 입력 변환(`scripts/export_seed_capture_inputs.py`) 테스트(CH040 보강). 네트워크 없음."""

import json

import pytest

from app.quality.schemas import GarmentCategory
from scripts import export_seed_capture_inputs as export

HEAD = "INSERT INTO product (seller_id, category_id, brand, title, description) VALUES\n"


def _cat(leaf: str, major: str) -> str:
    return (
        f"(SELECT id FROM category WHERE name_en = '{leaf}' AND depth = 3 AND parent_id = "
        f"(SELECT id FROM category WHERE name_en = '{major}' AND depth = 2 "
        "AND parent_id = (SELECT id FROM category WHERE name_en = 'UNISEX' AND depth = 1)))"
    )


def _tuple(leaf: str, major: str, brand: str, title: str, desc: str = "'d'") -> str:
    return f"(\n (SELECT id FROM member WHERE email = 'a@b.c'),\n {_cat(leaf, major)},\n {brand},\n {title}, {desc}\n)"


PRODUCT_SQL = (
    "-- 헤더 주석 ('따옴표', (괄호)) 무시\n"
    + HEAD
    + "  -- 첫 상품\n  "
    + _tuple("SHIRT", "TOP", "NULL", "'Levi''s 501 (빈티지), 데님 -- 한정'", "'설명, (괄호)'")
    + ",\n  -- 두 번째\n  "
    + _tuple("TSHIRT", "TOP", "'Nike'", "'나이키 티셔츠'")
    + ",\n  "
    + _tuple("PLEATED_SKIRT", "BOTTOM", "NULL", "'스커트'")
    + ";\n"
)


class TestTokenizer:
    def test_escaped_quote_and_comment_marker_inside_string(self):
        tokens = export.tokenize("'a''b -- c', -- real comment\n'x'")
        assert [t.text for t in tokens if t.kind == "str"] == ["a'b -- c", "x"]

    def test_unterminated_string_fails(self):
        with pytest.raises(export.SeedParseError):
            export.tokenize("'abc")


class TestParseProducts:
    def test_titles_brand_and_categories(self):
        records = export.parse_products(PRODUCT_SQL)
        assert [r["product_id"] for r in records] == [1, 2, 3]
        assert records[0]["title"] == "Levi's 501 (빈티지), 데님 -- 한정"
        assert records[0]["brand"] is None
        assert records[0]["origin"] == "seed_product:1"
        assert (records[0]["category_major"], records[0]["category_leaf"]) == ("TOP", "SHIRT")
        assert records[0]["category"] == "TOP_SHIRT"
        assert records[1]["brand"] == "Nike"
        assert records[1]["category"] is None  # TSHIRT는 대응 없음
        assert records[2]["category"] == "BOTTOM_SKIRT"

    def test_zero_products_fails(self):
        with pytest.raises(export.SeedParseError):
            export.parse_products("SELECT 1;")

    def test_wrong_field_count_fails(self):
        bad = HEAD + "(1, 2, NULL, 'only four');"
        with pytest.raises(export.SeedParseError, match="필드 수"):
            export.parse_products(bad)


@pytest.mark.parametrize(
    ("leaf", "expected"),
    [
        ("SHIRT", GarmentCategory.top_shirt),
        ("JACKET", GarmentCategory.outer_jacket),
        ("COAT", GarmentCategory.outer_coat),
        ("CARDIGAN", GarmentCategory.top_knit),
        ("KNIT_VEST", GarmentCategory.top_knit),
        ("DENIM", GarmentCategory.bottom_pants),
        ("CARGO_PANTS", GarmentCategory.bottom_pants),
        ("SLACKS", GarmentCategory.bottom_pants),
        ("WIDE_PANTS", GarmentCategory.bottom_pants),
        ("MINI_SKIRT", GarmentCategory.bottom_skirt),
        ("TSHIRT", None),
        ("SNEAKERS", None),
        (None, None),
    ],
)
def test_leaf_mapping(leaf, expected):
    assert export.map_leaf_to_category(leaf) == expected


class TestParseBrands:
    SQL = (
        "INSERT INTO category (name, name_en, depth) VALUES ('x', 'X', 1);\n"
        "INSERT INTO brand (name, name_en) VALUES\n"
        "    -- 그룹\n"
        "    ('꼼데가르송', 'Comme des Garçons'),\n"
        "    ('리바이스', 'Levi''s'),\n"
        "    ('아크테릭스', 'Arc''teryx');\n"
    )

    def test_brands(self):
        brands = export.parse_brands(self.SQL)
        assert brands[1] == {"brand_id": 2, "name": "리바이스", "name_en": "Levi's"}
        assert brands[2]["name_en"] == "Arc'teryx"
        assert len(brands) == 3


def test_main_writes_files(tmp_path, capsys):
    product = tmp_path / "p.sql"
    brand = tmp_path / "b.sql"
    product.write_text(PRODUCT_SQL, encoding="utf-8")
    brand.write_text(TestParseBrands.SQL, encoding="utf-8")
    out = tmp_path / "out"
    code = export.main(
        ["--product-seed", str(product), "--brand-seed", str(brand), "--out-dir", str(out)]
    )
    assert code == 0
    lines = (out / "products.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["origin"] == "seed_product:1"
    assert len((out / "brands.jsonl").read_text(encoding="utf-8").splitlines()) == 3
    assert "상품 3건" in capsys.readouterr().out


def test_main_fails_loudly_on_empty(tmp_path, capsys):
    product = tmp_path / "p.sql"
    product.write_text("-- nothing", encoding="utf-8")
    code = export.main(["--product-seed", str(product), "--out-dir", str(tmp_path / "o")])
    assert code == 1
    assert "오류" in capsys.readouterr().err


def test_real_be_seed_files():
    product = export.DEFAULT_PRODUCT_SEED
    brand = export.DEFAULT_BRAND_SEED
    if not (product.exists() and brand.exists()):
        pytest.skip("BE 시드 파일 없음")
    text = product.read_text(encoding="utf-8")
    products = export.parse_products(text)
    expected = text.count("(SELECT id FROM member WHERE email")
    assert len(products) == expected >= 100
    assert all(p["title"] for p in products)
    assert len(export.parse_brands(brand.read_text(encoding="utf-8"))) >= 15
