"""comps 수집 — 파싱·쿼리 조립·mock 결정성 검증.

**네트워크에 절대 닿지 않는다.** LLM 백엔드도 키가 없을 때 fetch 전에 끊기는 것만 확인한다
(`AI/CLAUDE.md` 하드 룰: GMS 호출은 사람이 직접 실행한다).
"""

import json

import pytest

from app.pricing.comps import (
    CompsUnavailable,
    InternalClipCompsSource,
    InternalCompsSource,
    InternalLedgerCompsSource,
    InternalTextCompsSource,
    LlmWebSearchCompsSource,
    MockCompsSource,
    _extract_json_array,
    _extract_json_array_lenient,
    _rows_to_items,
    _salvage_json_objects,
    build_comps_source,
    build_query,
    parse_comps_response,
)
from app.pricing.schemas import GarmentCategory, ReasonCode

# --- 쿼리 조립 --------------------------------------------------------------


def test_brand_is_prepended_when_missing_from_name():
    assert build_query("501 빅E 데님", brand="리바이스") == "리바이스 501 빅E 데님"


def test_brand_is_not_duplicated():
    """상품명에 이미 브랜드가 들어 있는 경우가 흔하다 — 중복 토큰은 검색을 흐린다."""
    assert build_query("리바이스 501", brand="리바이스") == "리바이스 501"


def test_category_term_is_appended_in_korean():
    """enum 값(BOTTOM_PANTS)을 그대로 넣으면 검색이 안 된다."""
    query = build_query("리바이스 501", category=GarmentCategory.bottom_pants)
    assert query.endswith("팬츠")


def test_query_works_without_brand_or_category():
    assert build_query("  빈티지 니트  ") == "빈티지 니트"


# --- mock 백엔드 ------------------------------------------------------------


def test_mock_is_deterministic_across_calls():
    """`hash()`가 아니라 sha256을 쓰는 이유 — 실행마다 값이 바뀌면 테스트가 무의미해진다."""
    first = MockCompsSource().fetch("리바이스 501")
    second = MockCompsSource().fetch("리바이스 501")

    assert [c.price for c in first.items] == [c.price for c in second.items]


def test_mock_differs_by_query():
    a = MockCompsSource().fetch("리바이스 501")
    b = MockCompsSource().fetch("나이키 후드")

    assert [c.price for c in a.items] != [c.price for c in b.items]


def test_mock_marks_itself_as_not_real():
    """목업 가격이 실시세로 오해되면 안 된다."""
    assert MockCompsSource().fetch("무엇이든").notes


def test_build_comps_source_rejects_unknown_key():
    with pytest.raises(ValueError, match="등록되지 않은"):
        build_comps_source("없는백엔드")


# --- JSON 파싱 --------------------------------------------------------------


def test_extracts_array_wrapped_in_prose():
    """모델이 '설명 문장 금지'를 어겨도 배열만 건져낸다."""
    text = '설명입니다.\n[{"title":"a","price":1000}]\n끝.'
    assert _extract_json_array(text) == [{"title": "a", "price": 1000}]


def test_broken_json_returns_empty():
    assert _extract_json_array('[{"title": "a", price:}]') == []


def test_no_array_returns_empty():
    assert _extract_json_array("검색 결과가 없습니다.") == []


def test_non_dict_rows_are_dropped():
    assert _extract_json_array('["문자열", {"price": 100}]') == [{"price": 100}]


# --- 부분 복구(CH017 B2 — 응답이 잘려 배열이 안 닫힌 경우) --------------------------


def test_salvage_recovers_completed_objects_before_truncation():
    """마지막 객체가 잘려도 그 앞의 완결된 객체들은 살린다."""
    text = '[{"title": "a", "price": 1000}, {"title": "b", "price": 2000}, {"title": "c", "pr'
    assert _salvage_json_objects(text) == [
        {"title": "a", "price": 1000},
        {"title": "b", "price": 2000},
    ]


def test_salvage_returns_empty_when_nothing_completed():
    assert _salvage_json_objects('[{"title": "잘림 시작') == []


def test_lenient_prefers_strict_parse_when_array_is_well_formed():
    """배열이 완결돼 있으면 부분 복구를 타지 않는다 — truncated=False."""
    rows, truncated = _extract_json_array_lenient('[{"title": "a", "price": 1000}]')
    assert rows == [{"title": "a", "price": 1000}]
    assert truncated is False


def test_lenient_falls_back_to_salvage_when_array_is_truncated():
    text = '[{"title": "a", "price": 1000}, {"title": "b", "pr'
    rows, truncated = _extract_json_array_lenient(text)
    assert rows == [{"title": "a", "price": 1000}]
    assert truncated is True


# --- 행 → CompItem ----------------------------------------------------------


def test_comma_separated_price_string_is_parsed():
    items = _rows_to_items([{"title": "a", "price": "45,000원"}], "llm")
    assert items[0].price == 45_000


def test_rows_without_usable_price_are_dropped():
    rows = [
        {"title": "가격없음"},
        {"title": "영원", "price": 0},
        {"title": "음수", "price": -100},
        {"title": "문자만", "price": "가격문의"},
        {"title": "정상", "price": 30_000},
    ]
    items = _rows_to_items(rows, "llm")

    assert len(items) == 1
    assert items[0].price == 30_000


def test_non_boolean_is_used_becomes_none():
    """판별 불가를 False로 뭉개면 신품과 구별이 사라진다."""
    items = _rows_to_items([{"price": 100, "is_used": "yes"}], "llm")
    assert items[0].is_used is None


def test_boolean_is_used_is_preserved():
    items = _rows_to_items([{"price": 100, "is_used": False}], "llm")
    assert items[0].is_used is False


# --- internal_clip 백엔드 (CH020, torch/실제 코퍼스 미접촉 — monkeypatch로 격리) --------


def test_internal_clip_without_image_url_reports_no_image():
    result = InternalClipCompsSource().fetch("아무 쿼리")
    assert result.items == []
    assert result.reason == ReasonCode.no_image_provided


def test_internal_clip_promotes_embed_failure_to_comps_unavailable(monkeypatch):
    from app.pricing import clip_embed

    def _explode(*args, **kwargs):
        raise clip_embed.ClipEmbedNotReady("체크포인트 없음")

    monkeypatch.setattr(clip_embed, "embed_image_from_url", _explode)

    with pytest.raises(CompsUnavailable, match="체크포인트 없음"):
        InternalClipCompsSource().fetch("아무 쿼리", image_url="https://example.com/a.jpg")


def test_internal_clip_promotes_missing_corpus_to_comps_unavailable(monkeypatch):
    from app.pricing import clip_embed, internal_corpus

    monkeypatch.setattr(clip_embed, "embed_image_from_url", lambda *a, **k: [0.1, 0.2])

    def _explode(*args, **kwargs):
        raise internal_corpus.CorpusNotReady("코퍼스 없음")

    monkeypatch.setattr(internal_corpus, "get_corpus", _explode)

    with pytest.raises(CompsUnavailable, match="코퍼스 없음"):
        InternalClipCompsSource().fetch("아무 쿼리", image_url="https://example.com/a.jpg")


def test_internal_clip_reports_insufficient_comps_when_no_matches(monkeypatch):
    from app.pricing import clip_embed, internal_corpus

    monkeypatch.setattr(clip_embed, "embed_image_from_url", lambda *a, **k: [0.1, 0.2])
    monkeypatch.setattr(internal_corpus, "get_corpus", lambda *a, **k: object())
    monkeypatch.setattr(internal_corpus, "query_similar", lambda *a, **k: [])

    result = InternalClipCompsSource().fetch("아무 쿼리", image_url="https://example.com/a.jpg")

    assert result.items == []
    assert result.reason == ReasonCode.insufficient_comps


def test_internal_clip_converts_matches_to_comp_items(monkeypatch):
    from app.pricing import clip_embed, internal_corpus

    monkeypatch.setattr(clip_embed, "embed_image_from_url", lambda *a, **k: [0.1, 0.2])
    monkeypatch.setattr(internal_corpus, "get_corpus", lambda *a, **k: object())
    match_item = internal_corpus.CorpusItem(
        aihub_category="JACKET", synthetic_price=120_000, data_source="synthetic_aihub"
    )
    monkeypatch.setattr(internal_corpus, "query_similar", lambda *a, **k: [(match_item, 0.9)])

    result = InternalClipCompsSource().fetch("아무 쿼리", image_url="https://example.com/a.jpg")

    assert result.reason is None
    assert len(result.items) == 1
    assert result.items[0].price == 120_000
    assert result.items[0].source == "internal_clip"
    assert result.items[0].is_used is None
    assert result.notes  # 합성 데이터라는 경고가 있어야 한다


# --- internal 백엔드 (CH024, 실데이터 — pgvector/BE API 전부 monkeypatch로 격리) ----------


def test_internal_without_product_id_reports_no_image():
    result = InternalCompsSource().fetch("아무 쿼리")
    assert result.items == []
    assert result.reason == ReasonCode.no_image_provided


def test_internal_reports_no_image_when_embedding_missing(monkeypatch):
    from app.recommend.personalize import embedding_store

    monkeypatch.setattr(embedding_store, "fetch_garment_embedding", lambda product_id: None)

    result = InternalCompsSource().fetch("q", product_id=1042)

    assert result.items == []
    assert result.reason == ReasonCode.no_image_provided


def test_internal_reports_insufficient_when_no_matches(monkeypatch):
    from app.recommend.personalize import embedding_store

    monkeypatch.setattr(embedding_store, "fetch_garment_embedding", lambda product_id: object())
    monkeypatch.setattr(embedding_store, "find_similar", lambda *a, **k: [])

    result = InternalCompsSource().fetch("q", product_id=1042)

    assert result.items == []
    assert result.reason == ReasonCode.insufficient_comps


def _fake_match(product_id: int):
    from app.recommend.personalize.embedding_store import SimilarGarmentMatch

    return SimilarGarmentMatch(product_id=product_id, score=0.9)


def _fake_be_product(product_id: int, **overrides):
    from app.shared.be_client import BeProduct

    base = {
        "product_id": product_id,
        "title": f"상품{product_id}",
        "brand": "테스트브랜드",
        "category_id": 97,
        "condition_grade": "A",
        "sale_type": "DIRECT_SALE",
        "sale_status": "ON_SALE",
        "price": 50_000,
        "created_at": "2026-08-01T00:00:00",
    }
    base.update(overrides)
    return BeProduct(**base)


def test_internal_converts_matches_using_be_data(monkeypatch):
    from app.recommend.personalize import embedding_store
    from app.shared import be_client

    monkeypatch.setattr(embedding_store, "fetch_garment_embedding", lambda product_id: object())
    monkeypatch.setattr(embedding_store, "find_similar", lambda *a, **k: [_fake_match(2)])
    monkeypatch.setattr(be_client, "fetch_product", lambda product_id, **k: _fake_be_product(2))

    result = InternalCompsSource().fetch("q", product_id=1042)

    assert result.reason is None
    assert len(result.items) == 1
    assert result.items[0].price == 50_000
    assert result.items[0].source == "internal"
    assert result.items[0].is_used is True


def test_internal_excludes_candidates_be_cannot_fetch(monkeypatch):
    """BE 조회 실패(다운·삭제된 상품 등)한 후보는 조용히 빠진다."""
    from app.recommend.personalize import embedding_store
    from app.shared import be_client

    monkeypatch.setattr(embedding_store, "fetch_garment_embedding", lambda product_id: object())
    monkeypatch.setattr(
        embedding_store, "find_similar", lambda *a, **k: [_fake_match(2), _fake_match(3)]
    )
    monkeypatch.setattr(
        be_client,
        "fetch_product",
        lambda product_id, **k: _fake_be_product(3) if product_id == 3 else None,
    )

    result = InternalCompsSource().fetch("q", product_id=1042)

    assert len(result.items) == 1


def test_internal_reports_insufficient_when_all_candidates_fail_hedge(monkeypatch):
    """확정 가격이 없는 진행 중 경매만 후보로 잡히면(CH030 `filter_by_sale_status`) 정제 후
    0건이 된다. 호가(ON_SALE)·완료거래(SOLD)는 CH030부터 sale_type과 무관하게 통과한다 —
    ON_SALE인 AUCTION 매물이 걸러지던 CH024 시절 동작과는 다르다."""
    from app.recommend.personalize import embedding_store
    from app.shared import be_client

    monkeypatch.setattr(embedding_store, "fetch_garment_embedding", lambda product_id: object())
    monkeypatch.setattr(embedding_store, "find_similar", lambda *a, **k: [_fake_match(2)])
    monkeypatch.setattr(
        be_client,
        "fetch_product",
        lambda product_id, **k: _fake_be_product(2, sale_status="AUCTION_IN_PROGRESS"),
    )

    result = InternalCompsSource().fetch("q", product_id=1042)

    assert result.items == []
    assert result.reason == ReasonCode.insufficient_comps
    assert result.notes


def test_internal_keeps_completed_auction_sale(monkeypatch):
    """완료된 경매 낙찰(SOLD+AUCTION)도 CH030부터는 포함된다(사용자 결정 4번)."""
    from app.recommend.personalize import embedding_store
    from app.shared import be_client

    monkeypatch.setattr(embedding_store, "fetch_garment_embedding", lambda product_id: object())
    monkeypatch.setattr(embedding_store, "find_similar", lambda *a, **k: [_fake_match(2)])
    monkeypatch.setattr(
        be_client,
        "fetch_product",
        lambda product_id, **k: _fake_be_product(2, sale_type="AUCTION", sale_status="SOLD"),
    )

    result = InternalCompsSource().fetch("q", product_id=1042)

    assert len(result.items) == 1


# --- LLM 백엔드 (네트워크 미접촉) ---------------------------------------------


def test_llm_source_fails_before_touching_network_without_key(monkeypatch):
    """키가 없으면 fetch 시점에 즉시 끊긴다.

    build 시점이 아니라 fetch 시점인 게 중요하다 — 서비스 조립은 `@lru_cache`라, build에서
    던지면 잘못 설정된 컨테이너가 모든 요청에 500을 뱉는다.
    """
    from app.core import config

    monkeypatch.setattr(config.settings, "gms_api_key", "")

    def _explode(*args, **kwargs):  # pragma: no cover — 불려선 안 된다
        raise AssertionError("키가 없는데 GMS를 호출했다")

    from app.pricing import gms

    monkeypatch.setattr(gms, "generate_content", _explode)

    with pytest.raises(CompsUnavailable, match="GMS_API_KEY"):
        LlmWebSearchCompsSource().fetch("리바이스 501")


# --- Gemini 응답 파싱 (네트워크 미접촉, dict를 직접 조립) ----------------------------


def test_parse_drops_response_without_candidates():
    result = LlmWebSearchCompsSource()._parse({})
    assert result.items == []
    assert result.reason == ReasonCode.no_search_performed


def test_parse_drops_response_without_grounding():
    """그라운딩(웹검색) 흔적이 없으면 검색 없이 지어낸 답일 수 있으므로 버린다."""
    response = {"candidates": [{"content": {"parts": [{"text": "[]"}]}}]}
    result = LlmWebSearchCompsSource()._parse(response)
    assert result.items == []
    assert result.reason == ReasonCode.no_search_performed


def test_parse_extracts_items_from_grounded_response():
    response = {
        "candidates": [
            {
                "groundingMetadata": {"webSearchQueries": ["리바이스 501"]},
                "content": {"parts": [{"text": '[{"title": "리바이스 501", "price": 45000}]'}]},
            }
        ]
    }
    result = LlmWebSearchCompsSource()._parse(response)
    assert result.reason is None
    assert result.items[0].price == 45_000
    assert result.items[0].source == "llm_web_search"


def test_parse_reports_parse_failed_when_grounded_but_unstructured():
    response = {
        "candidates": [
            {
                "groundingMetadata": {"groundingChunks": [{}]},
                "content": {"parts": [{"text": "검색은 했지만 표로 못 만들었습니다."}]},
            }
        ]
    }
    result = LlmWebSearchCompsSource()._parse(response)
    assert result.items == []
    assert result.reason == ReasonCode.parse_failed


def test_parse_captures_finish_reason():
    """CH017 진단 필드 — BE 계약이 아니라 서비스 내부 로깅용이다."""
    response = {
        "candidates": [
            {
                "finishReason": "STOP",
                "groundingMetadata": {"webSearchQueries": ["q"]},
                "content": {"parts": [{"text": '[{"title": "a", "price": 1000}]'}]},
            }
        ]
    }
    result = LlmWebSearchCompsSource()._parse(response)
    assert result.finish_reason == "STOP"
    assert result.truncated is False


def test_parse_salvages_items_when_response_is_truncated():
    """회귀 방지(CH017 B2) — 예전엔 배열이 안 닫히면 검색·과금이 됐어도 0건으로 버렸다."""
    truncated_text = '[{"title": "a", "price": 1000}, {"title": "b", "pr'
    response = {
        "candidates": [
            {
                "finishReason": "MAX_TOKENS",
                "groundingMetadata": {"webSearchQueries": ["q"]},
                "content": {"parts": [{"text": truncated_text}]},
            }
        ]
    }
    result = LlmWebSearchCompsSource()._parse(response)
    assert result.items[0].price == 1000
    assert result.truncated is True
    assert result.finish_reason == "MAX_TOKENS"
    assert result.notes  # 잘렸다는 사실을 밝힌다


# --- 그라운딩 메타데이터 없는 응답의 URL 근거 인정 (CH041, 합성 픽스처만) ----------------
# 실제 수집 원본(실상품명·실 URL)은 저장소에 넣지 않는다. 도메인만 실제이고 경로·토큰은 지어냈다.

_REDIRECT_URL = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/FAKE-TOKEN-1"


def _gemini_response(rows: list[dict], *, grounding: dict | None = None, finish="STOP") -> dict:
    candidate = {"finishReason": finish, "content": {"parts": [{"text": json.dumps(rows)}]}}
    if grounding is not None:
        candidate["groundingMetadata"] = grounding
    return {"candidates": [candidate]}


def _row(url: str, price: int = 50_000, title: str = "테스트브랜드 니트") -> dict:
    return {"title": title, "price": price, "url": url, "listed_at": "", "is_used": True}


def test_parse_with_grounding_keeps_items_regardless_of_url():
    """메타데이터가 있으면 지금 동작 그대로 — URL을 보지 않는다."""
    response = _gemini_response(
        [_row("https://example.com/anything"), _row("")],
        grounding={"webSearchQueries": ["q"]},
    )
    result = LlmWebSearchCompsSource()._parse(response)
    assert len(result.items) == 2
    assert result.reason is None
    assert result.notes == []
    assert result.grounding_basis == "metadata"


def test_parse_without_grounding_accepts_allowed_listing_url():
    response = _gemini_response(
        [
            _row("https://fruitsfamily.com/product/test-1"),
            _row("https://web.joongna.com/product/123", price=60_000),
            _row("https://m.bunjang.co.kr/products/456", price=70_000),
        ]
    )
    result = LlmWebSearchCompsSource()._parse(response)
    assert [item.price for item in result.items] == [50_000, 60_000, 70_000]
    assert result.reason is None
    assert result.grounding_basis == "url"
    assert result.notes == [
        "검색 메타데이터가 없어 매물 URL을 근거로 3건을 인정했습니다(0건 제외)."
    ]


def test_parse_without_grounding_accepts_grounding_redirect_url():
    result = LlmWebSearchCompsSource()._parse(_gemini_response([_row(_REDIRECT_URL)]))
    assert len(result.items) == 1
    assert result.grounding_basis == "url"


def test_parse_without_grounding_rejects_disallowed_domain():
    response = _gemini_response(
        [
            _row("https://example.com/product/1"),
            _row("https://fruitsfamily.com.evil.test/product/1"),
        ]
    )
    result = LlmWebSearchCompsSource()._parse(response)
    assert result.items == []
    assert result.reason == ReasonCode.no_search_performed
    assert result.grounding_basis is None
    assert "매물 URL도 확인할 수 없어" in result.notes[0]


@pytest.mark.parametrize(
    "url",
    [
        "https://fruitsfamily.com",  # 사이트 루트
        "https://fruitsfamily.com/brand/TestBrand",  # 브랜드 목록
        "https://kream.co.kr/",
        "https://web.joongna.com/product/abc",  # 숫자 ID가 아님
        "http://fruitsfamily.com/product/test-1",  # https가 아님
        "https://vertexaisearch.cloud.google.com/grounding-api-redirect/",  # 토큰 없음
        "https://vertexaisearch.cloud.google.com/other/FAKE",
        "",
    ],
)
def test_parse_without_grounding_rejects_untraceable_url(url):
    """어느 매물인지 특정할 수 없는 URL은 가격 출처를 댈 수 없다."""
    result = LlmWebSearchCompsSource()._parse(_gemini_response([_row(url)]))
    assert result.items == []
    assert result.reason == ReasonCode.no_search_performed


def test_parse_without_grounding_keeps_first_of_duplicate_urls():
    """가격이 다른 두 매물이 한 URL을 가리키면 적어도 하나는 근거가 없다."""
    url = "https://fruitsfamily.com/product/test-1"
    response = _gemini_response(
        [_row(url), _row(url, price=99_000), _row("https://fruitsfamily.com/brand/TestBrand")]
    )
    result = LlmWebSearchCompsSource()._parse(response)
    assert [item.price for item in result.items] == [50_000]
    assert result.notes == [
        "검색 메타데이터가 없어 매물 URL을 근거로 1건을 인정했습니다(2건 제외)."
    ]


def test_parse_without_grounding_empty_array_is_dropped():
    result = LlmWebSearchCompsSource()._parse(_gemini_response([]))
    assert result.items == []
    assert result.reason == ReasonCode.no_search_performed
    assert result.grounding_basis is None


def test_parse_without_grounding_applies_max_comps_after_filtering():
    response = _gemini_response(
        [_row("https://example.com/x")]
        + [_row(f"https://fruitsfamily.com/product/t{i}") for i in range(4)]
    )
    result = parse_comps_response(response, max_comps=2)
    assert len(result.items) == 2
    assert all("fruitsfamily.com" in item.url for item in result.items)


def test_parse_without_grounding_salvages_truncated_response():
    text = '[{"title": "a", "price": 1000, "url": "https://fruitsfamily.com/product/t1"}, {"ti'
    response = {
        "candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": text}]}}]
    }
    result = LlmWebSearchCompsSource()._parse(response)
    assert [item.price for item in result.items] == [1000]
    assert result.truncated is True
    assert len(result.notes) == 2


# --- internal_text 백엔드 (CH030, 텍스트 매칭) ---------------------------------


def _fake_corpus_candidate(product_id: int, **overrides):
    from app.pricing.product_corpus import CorpusCandidate

    base = {
        "product_id": product_id,
        "title": f"상품{product_id}",
        "price": 45_000,
        "sale_type": "DIRECT_SALE",
        "sale_status": "ON_SALE",
        "created_at": "2026-08-01T00:00:00",
    }
    base.update(overrides)
    return CorpusCandidate(**base)


_TEXT_QUERY_KWARGS = {"product_name": "상품1042", "brand": "테스트브랜드", "category_id": 97}


def test_internal_text_without_product_info_reports_no_image():
    """product_name/category_id가 없으면(예: 상품명 자체를 못 받음) 매칭을 시도하지 않는다.

    CH0xx: 예전엔 product_id로 BE를 재조회해서 title/brand/category_id를 얻었는데, DRAFT
    상품은 그 조회가 항상 404였다(가격 산정이 필요한 바로 그 시점에 실패). 이제 요청에
    실려온 값을 직접 쓰므로 BE 재조회 자체가 없다 — product_id는 자기 자신 제외 용도로만
    남는다.
    """
    result = InternalTextCompsSource().fetch("아무 쿼리")
    assert result.reason == ReasonCode.no_image_provided


def test_internal_text_uses_strict_key_first(monkeypatch):
    from app.pricing import product_corpus

    monkeypatch.setattr(product_corpus, "get_brand_alias_map", lambda: {})
    seen_keys = []

    def _fake_find(match_key, *, exclude_product_id, limit):
        seen_keys.append(match_key)
        return [_fake_corpus_candidate(2), _fake_corpus_candidate(3), _fake_corpus_candidate(4)]

    monkeypatch.setattr(product_corpus, "find_by_match_key", _fake_find)

    result = InternalTextCompsSource().fetch("q", product_id=1042, **_TEXT_QUERY_KWARGS)

    assert len(seen_keys) == 1  # 1차 키만으로 min_comps_for_pricing(3)를 채웠다 — 2차 조회 없음
    assert result.match_level == "strict"
    assert len(result.items) == 3
    assert result.product_match_key == seen_keys[0]


def test_internal_text_falls_back_to_relaxed_key_when_strict_insufficient(monkeypatch):
    from app.pricing import product_corpus

    monkeypatch.setattr(product_corpus, "get_brand_alias_map", lambda: {})
    calls = []

    def _fake_find(match_key, *, exclude_product_id, limit):
        calls.append(match_key)
        if len(calls) == 1:
            return [_fake_corpus_candidate(2)]  # min_comps_for_pricing(3) 미달
        return [_fake_corpus_candidate(2), _fake_corpus_candidate(3), _fake_corpus_candidate(4)]

    monkeypatch.setattr(product_corpus, "find_by_match_key", _fake_find)

    result = InternalTextCompsSource().fetch("q", product_id=1042, **_TEXT_QUERY_KWARGS)

    assert len(calls) == 2  # 1차 부족 → 2차(완화)로 재조회
    assert result.match_level == "relaxed"
    assert len(result.items) == 3
    assert result.product_match_key == calls[0]  # 응답 키는 항상 1차(엄격)


def test_internal_text_reports_insufficient_when_no_candidates(monkeypatch):
    from app.pricing import product_corpus

    monkeypatch.setattr(product_corpus, "get_brand_alias_map", lambda: {})
    monkeypatch.setattr(product_corpus, "find_by_match_key", lambda *a, **k: [])

    result = InternalTextCompsSource().fetch("q", product_id=1042, **_TEXT_QUERY_KWARGS)

    assert result.items == []
    assert result.reason == ReasonCode.insufficient_comps
    assert result.product_match_key  # 빈 결과여도 키는 돌려준다 — BE가 match_key를 저장해야 하므로


def test_internal_text_converts_candidates_with_price_kind(monkeypatch):
    from app.pricing import product_corpus

    monkeypatch.setattr(product_corpus, "get_brand_alias_map", lambda: {})
    monkeypatch.setattr(
        product_corpus,
        "find_by_match_key",
        lambda *a, **k: [
            _fake_corpus_candidate(2, sale_status="ON_SALE"),
            _fake_corpus_candidate(3, sale_status="SOLD", sale_type="DIRECT_SALE"),
            _fake_corpus_candidate(4, sale_status="SOLD", sale_type="AUCTION"),
        ],
    )

    result = InternalTextCompsSource().fetch("q", product_id=1042, **_TEXT_QUERY_KWARGS)

    price_kinds = {item.price_kind for item in result.items}
    assert price_kinds == {"ASKING", "SOLD_DIRECT", "SOLD_AUCTION"}
    assert all(item.source == "internal_text" for item in result.items)


def test_internal_text_excludes_candidates_failing_hedge(monkeypatch):
    from app.pricing import product_corpus

    monkeypatch.setattr(product_corpus, "get_brand_alias_map", lambda: {})
    monkeypatch.setattr(
        product_corpus,
        "find_by_match_key",
        lambda *a, **k: [_fake_corpus_candidate(2, sale_status="AUCTION_IN_PROGRESS")],
    )

    result = InternalTextCompsSource().fetch("q", product_id=1042, **_TEXT_QUERY_KWARGS)

    assert result.items == []
    assert result.reason == ReasonCode.insufficient_comps


# --- internal_ledger 백엔드 (CH043, 내부 우선 + 관측 원장 보충) --------------------


class _FixedInternal:
    """`InternalTextCompsSource` 자리에 끼우는 가짜. 정해 둔 결과를 그대로 돌려준다."""

    key = "internal_text"

    def __init__(self, result):
        self._result = result

    def fetch(self, query, **kwargs):
        return self._result


def _internal_fetch(count: int, *, key: str | None = "7:alpha:97", match_level: str | None = None):
    from app.pricing.comps import CompsFetch
    from app.pricing.schemas import CompItem

    return CompsFetch(
        items=[
            CompItem(title=f"내부{i}", price=40_000 + i, source="internal_text", is_used=True)
            for i in range(count)
        ],
        reason=None if count else ReasonCode.insufficient_comps,
        product_match_key=key,
        match_level=match_level,
    )


def _ledger_index(*queries_and_prices):
    from datetime import UTC, datetime

    from app.pricing import ledger
    from app.pricing.schemas import CompItem
    from app.pricing.store import Observation

    return ledger.LedgerIndex(
        Observation(
            item=CompItem(title="웹 매물", price=price, source="llm_web_search", is_used=True),
            fetched_at=datetime.now(UTC),
            query=query,
        )
        for query, price in queries_and_prices
    )


def _use_ledger(monkeypatch, index):
    from app.pricing import ledger, product_corpus

    monkeypatch.setattr(ledger, "get_index", lambda: index)
    monkeypatch.setattr(product_corpus, "get_brand_alias_map", lambda: {"테스트브랜드": 7})


def test_internal_ledger_returns_internal_when_enough(monkeypatch):
    """내부 매물이 3건 이상이면 원장을 보지 않는다 — `internal_text`와 같은 결과다."""
    from app.pricing import ledger

    def _must_not_read():
        raise AssertionError("원장을 읽으면 안 된다")

    monkeypatch.setattr(ledger, "get_index", _must_not_read)
    internal = _internal_fetch(3)

    result = InternalLedgerCompsSource(internal=_FixedInternal(internal)).fetch(
        "테스트브랜드 alpha", product_name="alpha", brand="테스트브랜드"
    )

    assert result is internal


def test_internal_ledger_uses_ledger_only_when_internal_insufficient(monkeypatch):
    """내부 호가와 웹 매물을 한 표본에 섞지 않는다."""
    _use_ledger(monkeypatch, _ledger_index(("테스트브랜드 alpha 니트", 30_000)))

    result = InternalLedgerCompsSource(internal=_FixedInternal(_internal_fetch(2))).fetch(
        "테스트브랜드 alpha 니트",
        product_name="alpha",
        brand="테스트브랜드",
        category=GarmentCategory.top_knit,
    )

    assert [item.source for item in result.items] == ["llm_web_search"]
    assert result.reason is None
    assert result.product_match_key == "7:alpha:97"
    assert "웹 중고 시세 1건" in result.notes[0]


def test_internal_ledger_finds_query_without_category(monkeypatch):
    """수집 때 카테고리 없이 검색한 상품도 찾는다."""
    _use_ledger(monkeypatch, _ledger_index(("테스트브랜드 alpha", 30_000)))

    result = InternalLedgerCompsSource(internal=_FixedInternal(_internal_fetch(0))).fetch(
        "테스트브랜드 alpha 자켓",
        product_name="alpha",
        brand="테스트브랜드",
        category=GarmentCategory.outer_jacket,
    )

    assert len(result.items) == 1


def test_internal_ledger_falls_back_to_brand_category(monkeypatch):
    rows = [("테스트브랜드 니트", price) for price in (20_000, 30_000, 40_000)]
    _use_ledger(monkeypatch, _ledger_index(*rows))

    result = InternalLedgerCompsSource(internal=_FixedInternal(_internal_fetch(0))).fetch(
        "테스트브랜드 beta 니트",
        product_name="beta",
        brand="테스트브랜드",
        category=GarmentCategory.top_knit,
    )

    assert len(result.items) == 3
    assert "같은 브랜드·카테고리" in result.notes[0]


def test_internal_ledger_skips_brand_category_without_resolved_brand(monkeypatch):
    rows = [("테스트브랜드 니트", price) for price in (20_000, 30_000, 40_000)]
    _use_ledger(monkeypatch, _ledger_index(*rows))

    result = InternalLedgerCompsSource(internal=_FixedInternal(_internal_fetch(0))).fetch(
        "모르는브랜드 beta 니트",
        product_name="beta",
        brand="모르는브랜드",
        category=GarmentCategory.top_knit,
    )

    assert result.items == []


def test_internal_ledger_reports_insufficient_and_drops_thin_internal(monkeypatch):
    """원장에도 없으면 3건 미만인 내부 매물로 가격을 내지 않는다(이 백엔드의 최소 표본은 1이다)."""
    _use_ledger(monkeypatch, _ledger_index())

    result = InternalLedgerCompsSource(internal=_FixedInternal(_internal_fetch(2))).fetch(
        "테스트브랜드 alpha", product_name="alpha", brand="테스트브랜드"
    )

    assert result.items == []
    assert result.reason == ReasonCode.insufficient_comps
    assert result.product_match_key == "7:alpha:97"


def test_internal_ledger_treats_ledger_failure_as_no_evidence(monkeypatch):
    from app.pricing import ledger

    def _explode(**kwargs):
        raise RuntimeError("DB 연결 실패")

    monkeypatch.setattr(ledger, "lookup", _explode)

    result = InternalLedgerCompsSource(internal=_FixedInternal(_internal_fetch(0))).fetch(
        "테스트브랜드 alpha", product_name="alpha", brand="테스트브랜드"
    )

    assert result.items == []
    assert result.reason == ReasonCode.insufficient_comps


def test_internal_ledger_prefers_same_product_ledger_over_relaxed_internal(monkeypatch):
    """내부 매물이 같은 브랜드·카테고리 수준뿐이면, 원장의 같은 상품 시세가 더 가까운 근거다."""
    _use_ledger(monkeypatch, _ledger_index(("테스트브랜드 alpha", 30_000)))
    internal = _internal_fetch(3, match_level="relaxed")

    result = InternalLedgerCompsSource(internal=_FixedInternal(internal)).fetch(
        "테스트브랜드 alpha", product_name="alpha", brand="테스트브랜드"
    )

    assert [item.source for item in result.items] == ["llm_web_search"]
    assert result.product_match_key == "7:alpha:97"


def test_internal_ledger_keeps_relaxed_internal_when_ledger_has_no_same_product(monkeypatch):
    """원장에 브랜드·카테고리 시세만 있으면 같은 수준이다 — 내부 매물을 쓰고 그 사실을 알린다."""
    rows = [("테스트브랜드 니트", price) for price in (20_000, 30_000, 40_000)]
    _use_ledger(monkeypatch, _ledger_index(*rows))
    internal = _internal_fetch(3, match_level="relaxed")

    result = InternalLedgerCompsSource(internal=_FixedInternal(internal)).fetch(
        "테스트브랜드 beta 니트",
        product_name="beta",
        brand="테스트브랜드",
        category=GarmentCategory.top_knit,
    )

    assert [item.source for item in result.items] == ["internal_text"] * 3
    assert "같은 브랜드·카테고리의 내부 매물" in result.notes[-1]


def test_internal_ledger_skips_ledger_for_strict_internal(monkeypatch):
    from app.pricing import ledger

    def _must_not_read():
        raise AssertionError("원장을 읽으면 안 된다")

    monkeypatch.setattr(ledger, "get_index", _must_not_read)
    internal = _internal_fetch(3, match_level="strict")

    result = InternalLedgerCompsSource(internal=_FixedInternal(internal)).fetch(
        "테스트브랜드 alpha", product_name="alpha", brand="테스트브랜드"
    )

    assert result is internal


class _BrokenInternal:
    key = "internal_text"

    def fetch(self, query, **kwargs):
        raise RuntimeError("코퍼스 DB 연결 실패")


def test_internal_ledger_uses_ledger_when_internal_lookup_fails(monkeypatch):
    """내부 조회가 실패해도 원장에 근거가 있으면 가격을 낸다."""
    _use_ledger(monkeypatch, _ledger_index(("테스트브랜드 alpha", 30_000)))

    result = InternalLedgerCompsSource(internal=_BrokenInternal()).fetch(
        "테스트브랜드 alpha", product_name="alpha", brand="테스트브랜드"
    )

    assert len(result.items) == 1
    assert result.product_match_key is None


def test_internal_ledger_reports_insufficient_when_both_lookups_fail(monkeypatch):
    """둘 다 실패해도 예외를 올리지 않는다 — 실패로 만들면 BE가 재시도한다."""
    _use_ledger(monkeypatch, _ledger_index())

    result = InternalLedgerCompsSource(internal=_BrokenInternal()).fetch(
        "테스트브랜드 alpha", product_name="alpha", brand="테스트브랜드"
    )

    assert result.items == []
    assert result.reason == ReasonCode.insufficient_comps
    assert "조회하지 못했고" in result.notes[0]


def test_internal_ledger_does_not_price_generic_name_from_thin_grid(monkeypatch):
    """상품명이 "브랜드 + 품목 단어"뿐이면 브랜드·카테고리 시세와 구분되지 않는다. 그 묶음은
    1건 기준이 아니라 3건 기준으로 본다 — 요청에 카테고리가 없어도 마찬가지다."""
    rows = [("테스트브랜드 니트", price) for price in (20_000, 30_000)]
    _use_ledger(monkeypatch, _ledger_index(*rows))

    result = InternalLedgerCompsSource(internal=_FixedInternal(_internal_fetch(0))).fetch(
        "테스트브랜드 니트", product_name="테스트브랜드 니트", brand="테스트브랜드"
    )

    assert result.items == []


def test_internal_ledger_labels_generic_name_match_as_brand_category(monkeypatch):
    rows = [("테스트브랜드 니트", price) for price in (20_000, 30_000, 40_000)]
    _use_ledger(monkeypatch, _ledger_index(*rows))

    result = InternalLedgerCompsSource(internal=_FixedInternal(_internal_fetch(0))).fetch(
        "테스트브랜드 니트", product_name="테스트브랜드 니트", brand="테스트브랜드"
    )

    assert len(result.items) == 3
    assert "같은 브랜드·카테고리" in result.notes[0]


def test_build_comps_source_knows_internal_ledger():
    assert isinstance(build_comps_source("internal_ledger"), InternalLedgerCompsSource)
