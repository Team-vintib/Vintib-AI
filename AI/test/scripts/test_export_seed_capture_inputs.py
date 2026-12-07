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


# --- 채팅 에이전트용 상품 카드(CH042) -----------------------------------------------


def _real_cards():
    product = export.DEFAULT_PRODUCT_SEED
    if not product.exists():
        pytest.skip("BE 시드 파일 없음")
    return export.parse_product_cards(product.read_text(encoding="utf-8"))


class TestProductCards:
    def test_count_matches_products_and_no_title_dedup(self):
        cards = _real_cards()
        text = export.DEFAULT_PRODUCT_SEED.read_text(encoding="utf-8")
        assert len(cards) == text.count("(SELECT id FROM member WHERE email") >= 100
        assert [c["product_id"] for c in cards] == list(range(1, len(cards) + 1))
        assert cards[0]["origin"] == "seed_product:1"
        assert len(export.parse_products(text)) == len(cards)

    def test_measurements_only_for_clothing_and_deterministic(self):
        first, second = _real_cards(), _real_cards()
        assert first == second  # 두 번 돌려도 같은 값
        clothing = {"TOP", "OUTER", "BOTTOM", "DRESS_JUMPSUIT"}
        for card in first:
            if card["category_major"] in clothing:
                assert card["measurements"]
                if card["synthetic_measurements"]:
                    assert "총장" in card["measurements"]
            else:
                assert card["synthetic_measurements"] is False
                assert card["measurements"] is None
        assert any(c["category_major"] == "BAG" for c in first)
        assert any(c["category_major"] == "SHOES" for c in first)

    def test_real_seed_description_measurements(self):
        """계획 "재시험 뒤 보강" 3: 의류 중 설명에 실측이 있는 26건 = 2개 이상 읽힘 23 + 1개 3."""
        cards = _real_cards()
        read = [c for c in cards if c["measurements"] and not c["synthetic_measurements"]]
        under = [c["product_id"] for c in cards if c["description_measurement_count"] == 1]
        assert len(read) == 23 and under == [67, 88, 91]
        by_id = {c["product_id"]: c for c in cards}
        assert by_id[3]["measurements"] == {"총장": 64, "어깨너비": 40, "가슴단면": 44}
        assert by_id[3]["seed_sentence"].count("총장 64cm, 어깨너비 40cm, 가슴단면 44cm입니다") == 1
        assert by_id[67]["synthetic_measurements"] is True  # 1개만 읽히면 가상 치수


class TestDescriptionMeasurements:
    read = staticmethod(export.description_measurements)

    @pytest.mark.parametrize(
        "text, expected",
        [
            (
                "실측: 어깨 40 / 가슴 44 / 총기장 64 (cm).",
                {"총장": 64, "어깨너비": 40, "가슴단면": 44},
            ),
            ("허리단면48.5 엉덩이단면64 밑위32", {"허리단면": 48.5, "밑위": 32}),
            (
                "총장:75 어깨단면:40 소매길이:26 암홀단면:20",
                {"총장": 75, "어깨너비": 40, "소매길이": 26},
            ),
            ("허벅지 단면 30 / 총장 110.", {"총장": 110, "허벅지단면": 30}),
            ("허리 단면 43 기장 109.", {"총장": 109, "허리단면": 43}),
            (
                "총장 / 허리단면 / 밑위 : 100 / 41 / 34. 택배비 4,000원",
                {"총장": 100, "허리단면": 41, "밑위": 34},
            ),
        ],
    )
    def test_reads_part_and_number(self, text, expected):
        assert self.read(text) == expected

    def test_skips_inch_range_and_unmapped_parts(self):
        assert self.read("허리 단면 38인치입니다. 허리단면48") == {"허리단면": 48}
        assert self.read("가슴단면42~52(신축성) 총장94.") == {"총장": 94}
        assert self.read("어깨48 품57 가단 42 너비 66") == {"어깨너비": 48}
        assert self.read("어깨끈 제외 총장 91cm") == {"총장": 91}
        assert self.read("밑단 수선(자연스럽게 작업됨). 기장 미수선") == {}
        assert self.read(None) == {}

    def test_first_value_per_part_wins(self):
        assert self.read("허리44.5, 총장102 어드저스트하면 허리 1인치") == {
            "총장": 102,
            "허리단면": 44.5,
        }

    def test_order_follows_be_vocabulary(self):
        assert list(self.read("밑단 20 총장 100 허리 40")) == ["총장", "허리단면", "밑단"]


class TestProductCardsSentence:
    def test_seed_sentence_fixed_price_and_auction(self):
        cards = _real_cards()
        fixed = next(c for c in cards if c["price"] is not None)
        assert fixed["seed_sentence"].startswith(fixed["title"])
        assert fixed["seed_sentence"].endswith(f". 가격은 {fixed['price']}원입니다.")
        assert f", 상태등급 {fixed['condition_grade']}" in fixed["seed_sentence"]
        assert ", 실측치수는 총장 " in fixed["seed_sentence"]
        assert (
            fixed["seed_sentence"].count("입니다") == 2
        )  # 실측치수는 ...입니다 / 가격은 ...입니다
        auction = next(c for c in cards if c["sale_type"] == "AUCTION")
        assert auction["price"] is None
        assert auction["seed_sentence"].endswith(". 가격은 경매로 진행됩니다.")
        # 설명·사이즈 표기·색상은 seed 문장에 없다
        assert auction["description"] not in auction["seed_sentence"]

    def test_build_seed_sentence_mirrors_be(self):
        sentence = export.build_seed_sentence(
            title="제목",
            brand="Nike",
            condition_grade="A",
            material="면",
            measurements={"총장": 70, "어깨너비": 45},
            price=None,
        )
        assert sentence == (
            "제목 (Nike), 상태등급 A, 소재 면, 실측치수는 총장 70cm, 어깨너비 45cm입니다."
            " 가격은 경매로 진행됩니다."
        )
        assert (
            export.build_seed_sentence(
                title="t",
                brand=None,
                condition_grade=None,
                material=None,
                measurements=None,
                price=500,
            )
            == "t. 가격은 500원입니다."
        )

    def test_main_writes_cards_and_fails_on_empty(self, tmp_path):
        product = tmp_path / "p.sql"
        product.write_text(PRODUCT_SQL, encoding="utf-8")
        brand = tmp_path / "b.sql"
        brand.write_text(TestParseBrands.SQL, encoding="utf-8")
        out = tmp_path / "out"
        args = ["--product-seed", str(product), "--brand-seed", str(brand), "--out-dir", str(out)]
        assert export.main(args) == 0
        cards = [
            json.loads(line)
            for line in (out / "chat_cards.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        assert len(cards) == 3 and cards[0]["price"] is None
        assert cards[0]["measurements"]["총장"] > 0  # TOP/SHIRT

    def test_field_count_mismatch_fails(self):
        bad = "INSERT INTO product (title, brand, category_id) VALUES ('a', NULL);"
        with pytest.raises(export.SeedParseError):
            export.parse_product_cards(bad)
