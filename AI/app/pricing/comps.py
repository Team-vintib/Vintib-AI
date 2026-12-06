"""슬롯 B — 비교 매물(comps) 수집.

`validation/PRICE/pricing-model-check/comps_sources.py`의 프로덕션판. 백엔드가 달라도 결과가 같은
`CompItem` 목록으로 정규화되므로, 가격 산정기는 출처를 몰라도 된다.

**"시세를 못 찾았다"는 예외가 아니다.** comps 0건·파싱 실패·검색 미호출은 전부 빈 목록 +
`reason`으로 돌려준다. 예외(`CompsUnavailable`)는 키 부재·인증 실패·타임아웃 같은 **인프라
오류**에만 쓴다. 이 구분이 job 상태(success / failed)를 가르고, BE의 재시도 여부를 가른다 —
근거 부족을 실패로 만들면 BE가 재시도 루프를 돌고 그대로 과금된다.

설계: .claude/plans/ai/CH003-pricing-service-prototype.md
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from app.core.config import settings
from app.pricing import registry
from app.pricing.schemas import CompItem, GarmentCategory, ReasonCode

if TYPE_CHECKING:
    from app.pricing.ledger import LedgerIndex, LedgerLookup

logger = logging.getLogger(__name__)

__all__ = [
    "CompsFetch",
    "CompsSource",
    "CompsUnavailable",
    "InternalClipCompsSource",
    "InternalCompsSource",
    "InternalLedgerCompsSource",
    "InternalTextCompsSource",
    "LlmWebSearchCompsSource",
    "MockCompsSource",
    "build_comps_prompt",
    "build_comps_source",
    "build_query",
    "parse_comps_response",
]

# 카테고리를 쿼리에 붙일 때 쓰는 한국어 표기. enum 값을 그대로 넣으면 검색이 안 된다.
_CATEGORY_TERMS: dict[GarmentCategory, str] = {
    GarmentCategory.top_knit: "니트",
    GarmentCategory.top_shirt: "셔츠",
    GarmentCategory.outer_jacket: "자켓",
    GarmentCategory.outer_coat: "코트",
    GarmentCategory.bottom_pants: "팬츠",
    GarmentCategory.bottom_skirt: "스커트",
}

_MOCK_PRICE_RATIOS = (0.82, 0.95, 1.0, 1.12, 1.31)


class CompsUnavailable(RuntimeError):
    """comps를 **수집할 수 없는** 상태. 키 부재·인증 실패·타임아웃 등 인프라 오류 전용.

    근거 부족(0건)은 여기 해당하지 않는다 — 그건 정상 결과이고 `CompsFetch.reason`으로 표현한다.
    """


@dataclass(frozen=True)
class CompsFetch:
    """수집 결과 + 왜 비었는지."""

    items: list[CompItem]
    notes: list[str] = field(default_factory=list)
    reason: ReasonCode | None = None  # 비어 있을 때의 사유. 채워졌으면 None
    # CH017 진단 필드. BE 계약(`PricingResult`)이 아니라 서비스 내부 로깅·관측 로그용이다 —
    # 응답 스키마에 노출하려면 별도 승인이 필요하다.
    finish_reason: str | None = None  # Gemini candidates[0].finishReason. 네트워크 미접촉이면 None
    truncated: bool = False  # finish_reason이 MAX_TOKENS라 부분 복구했으면 True
    # CH041 진단 필드(BE 미노출). 웹검색 매물을 무엇을 근거로 인정했는지 —
    # "metadata"(groundingMetadata 있음) / "url"(메타데이터 없이 매물 URL로 인정) / None(그 외)
    grounding_basis: str | None = None
    # CH030: `internal_text`가 계산한 "동일 상품" 1차(엄격) 매칭 키. `PricingResult.
    # product_match_key`로 그대로 노출된다 — BE 계약 필드라 다른 백엔드는 None으로 둔다.
    product_match_key: str | None = None
    # CH045 진단 필드(BE 미노출). `internal_text`가 내부 매물을 어느 키로 찾았는지 —
    # "strict"(같은 상품) / "relaxed"(같은 브랜드·카테고리) / None(그 외 백엔드, 매물 없음)
    match_level: str | None = None


def build_query(
    product_name: str, brand: str | None = None, category: GarmentCategory | None = None
) -> str:
    """상품명 + 브랜드 + 카테고리를 검색 쿼리 한 줄로 합친다.

    중복 토큰은 넣지 않는다 — 상품명에 이미 브랜드가 들어 있는 경우가 흔하다.
    """
    parts = [product_name.strip()]
    lowered = product_name.lower()
    if brand and brand.strip() and brand.strip().lower() not in lowered:
        parts.insert(0, brand.strip())
    if category is not None:
        term = _CATEGORY_TERMS.get(category, "")
        if term and term not in product_name:
            parts.append(term)
    return " ".join(p for p in parts if p)


class CompsSource(ABC):
    """comps 수집기 인터페이스. **모델 교체는 이 구현체를 갈아끼우는 것으로 끝난다.**

    `image_url`은 `internal_clip`(CH020, CLIP 이미지 유사도 검색)만 쓴다 — 텍스트 쿼리
    기반 백엔드(mock/llm_web_search)는 키워드를 받아도 무시한다. `product_id`는
    `internal`(CH024, 실데이터 CLIP 임베딩 매칭)이 이미 저장된 자기 임베딩을 조회하는 키로
    쓰고, `internal_text`는 후보에서 자기 자신을 빼는 데만 쓴다(매칭 자체엔 안 씀).
    `product_name`/`brand`/`category_id`는 `internal_text`(CH030) 전용이다 — BE 요청에
    이미 있는 값을 그대로 받아써서, 등록 중(DRAFT) 상품처럼 BE 공개 API로 조회 안 되는
    상품도 매칭할 수 있게 한다(원래는 `product_id`로 BE를 재조회했는데, DRAFT 상품은
    본인 외엔 404라 가격 산정이 있어야 할 바로 그 시점에 항상 실패했다). 백엔드마다 필요한
    입력이 다르다고 호출부(`service.py`)가 분기하게 만들지 않으려고 시그니처에 다 얹는다.
    `category`(AI 6종)는 `internal_ledger`(CH043)가 브랜드×카테고리 검색어를 만드는 데만 쓴다.
    """

    key: str

    @abstractmethod
    def fetch(
        self,
        query: str,
        *,
        image_url: str | None = None,
        product_id: int | None = None,
        product_name: str | None = None,
        brand: str | None = None,
        category_id: int | None = None,
        category: GarmentCategory | None = None,
    ) -> CompsFetch:
        """쿼리(+선택적 이미지/product_id/원본 상품 필드)로 비교 매물을 모은다. 인프라
        오류면 `CompsUnavailable`."""
        raise NotImplementedError


class MockCompsSource(CompsSource):
    """키 없이 전 경로를 돌리기 위한 결정적 매물 생성기.

    `hash()`가 아니라 sha256을 쓴다 — 파이썬의 문자열 해시는 프로세스마다 시드가 달라
    `hash()` 기반이면 실행할 때마다 값이 바뀐다(`validation/` 쪽 구현의 알려진 결함).
    """

    key = "mock"

    def fetch(
        self,
        query: str,
        *,
        image_url: str | None = None,
        product_id: int | None = None,
        product_name: str | None = None,
        brand: str | None = None,
        category_id: int | None = None,
        category: GarmentCategory | None = None,
    ) -> CompsFetch:
        digest = hashlib.sha256(query.encode("utf-8")).digest()
        base = 40_000 + int.from_bytes(digest[:4], "big") % 60_000
        items = [
            CompItem(
                title=f"{query} 중고 매물 {index + 1}",
                price=int(base * ratio),
                source=self.key,
                is_used=True,
            )
            for index, ratio in enumerate(_MOCK_PRICE_RATIOS)
        ]
        return CompsFetch(items=items, notes=["목업 매물입니다 — 실제 시세가 아닙니다."])


class LlmWebSearchCompsSource(CompsSource):
    """LLM 웹검색(Gemini `google_search` 그라운딩)으로 중고 매물을 모은다.

    2026-07-31부로 Claude(Anthropic Messages API)에서 Gemini(`generateContent`)로
    전환했다 — GMS가 그라운딩을 통과시키는 것은 LAB-47(웹검색 테스트) V1에서 확인됐다.
    Anthropic 쪽처럼 날짜 버저닝된 툴 규격 폴백이 없다 — `google_search` 선언 하나로
    끝이라 규격 폴백 루프가 필요 없다.

    ⚠️ **호출마다 과금된다.** 검색 라운드당 비용 + 결과 본문이 입력 토큰으로 들어온다.
    """

    key = "llm_web_search"

    def __init__(self, config: registry.CompsSourceConfig | None = None) -> None:
        self._config = config or registry.comps_config(self.key)

    def fetch(
        self,
        query: str,
        *,
        image_url: str | None = None,
        product_id: int | None = None,
        product_name: str | None = None,
        brand: str | None = None,
        category_id: int | None = None,
        category: GarmentCategory | None = None,
    ) -> CompsFetch:
        # 키 확인을 build가 아니라 fetch에서 하는 이유: 서비스 조립은 @lru_cache라
        # build 시점에 던지면 잘못 설정된 컨테이너가 모든 요청에 500을 뱉는다.
        # 여기서 던지면 job result의 error로 내려가 BE가 원인을 본다.
        api_key = settings.gms_api_key.strip()
        if not api_key:
            raise CompsUnavailable("GMS_API_KEY가 설정되지 않았습니다")

        from app.pricing import gms

        model = self._config["model_id"] or ""
        try:
            response = gms.generate_content(
                api_key=api_key,
                model=model,
                prompt=build_comps_prompt(query),
                timeout=self._config["timeout_seconds"],
                max_output_tokens=self._config["max_output_tokens"],
            )
        except gms.GmsError as exc:
            raise CompsUnavailable(str(exc)) from exc
        return self._parse(response)

    def _parse(self, response: dict) -> CompsFetch:
        return parse_comps_response(response, source=self.key, max_comps=self._config["max_comps"])


class InternalClipCompsSource(CompsSource):
    """내부 데이터 CLIP 이미지 유사도 검색(CH020). 텍스트 쿼리는 안 쓰고 `image_url`만 본다.

    ⚠️ 이번 라운드의 코퍼스는 **전부 합성 데이터**다(AI-Hub 학습 이미지 + 가상 가격) —
    실제 시세가 아니다. `internal_corpus.CorpusItem.data_source`에 그 표식이 남는다.
    """

    key = "internal_clip"

    def __init__(self, config: registry.CompsSourceConfig | None = None) -> None:
        self._config = config or registry.comps_config(self.key)
        self._clip_config = registry.INTERNAL_CLIP_CONFIG

    def fetch(
        self,
        query: str,
        *,
        image_url: str | None = None,
        product_id: int | None = None,
        product_name: str | None = None,
        brand: str | None = None,
        category_id: int | None = None,
        category: GarmentCategory | None = None,
    ) -> CompsFetch:
        if not image_url:
            return CompsFetch(
                items=[],
                notes=["이미지가 없어 내부 CLIP 유사도 검색을 할 수 없습니다."],
                reason=ReasonCode.no_image_provided,
            )

        from app.pricing import clip_embed, internal_corpus

        try:
            embedding = clip_embed.embed_image_from_url(
                image_url,
                checkpoint_path=self._clip_config["checkpoint_path"],
                model_id=self._config["model_id"] or "",
            )
        except clip_embed.ClipEmbedNotReady as exc:
            raise CompsUnavailable(str(exc)) from exc

        try:
            corpus = internal_corpus.get_corpus(self._clip_config["corpus_dir"])
        except internal_corpus.CorpusNotReady as exc:
            raise CompsUnavailable(str(exc)) from exc

        matches = internal_corpus.query_similar(
            embedding,
            corpus,
            top_k=self._config["max_comps"],
            min_similarity=self._clip_config["similarity_floor"],
        )
        if not matches:
            return CompsFetch(
                items=[],
                notes=["유사도 기준을 넘는 내부 매물이 없습니다."],
                reason=ReasonCode.insufficient_comps,
            )

        items = [
            CompItem(
                title=f"{item.aihub_category} 유사 상품(내부 CLIP 유사도 검색)",
                price=item.synthetic_price,
                source=self.key,
                is_used=None,  # AI-Hub 학습 이미지 출처라 중고 여부를 판별할 수 없다
            )
            for item, _score in matches
        ]
        return CompsFetch(
            items=items,
            notes=["⚠️ 합성 코퍼스(AI-Hub 학습 이미지 기반) 결과입니다 — 실거래 시세가 아닙니다."],
        )


class InternalCompsSource(CompsSource):
    """실데이터 CLIP 임베딩 매칭(CH024).

    `app/recommend/similar/`가 쓰는 실제 pgvector 코퍼스(`product_garment_embedding`,
    `app.recommend.personalize.embedding_store`)를 그대로 재사용한다 — 품질검수가 끝난
    상품마다 자동으로 쌓이는 실데이터다(CH020의 AI-Hub 합성 코퍼스와 다르다). 후보
    product_id의 가격·브랜드·판매방식·판매상태는 BE 공개 API(`app.shared.be_client`)로
    조회한다 — CH016이 요청했던 DB 뷰·읽기 전용 계정이 필요 없다, BE가 그 필드를 이미
    공개로 낸다.

    **쿼리 임베딩을 요청 시점에 새로 계산하지 않는다** — `product_id`로 **이미 저장된**
    자기 임베딩만 조회한다. 대상 상품이 아직 품질검수를 거치지 않았으면(임베딩 없음)
    `NO_IMAGE_PROVIDED`로 정상 처리한다(`app/recommend/similar/service.py`가 "임베딩
    없으면 빈 결과, 에러 아님"으로 다루는 것과 같은 원칙). 이 컨테이너엔 torch/SAM3가
    없어(`docs/infra-architecture.md` §6) 요청 시점 임베딩 계산 자체가 불가능하다 —
    `internal_clip`(CH020)과 다른 점이다.
    """

    key = "internal"

    def __init__(self, config: registry.CompsSourceConfig | None = None) -> None:
        self._config = config or registry.comps_config(self.key)

    def fetch(
        self,
        query: str,
        *,
        image_url: str | None = None,
        product_id: int | None = None,
        product_name: str | None = None,
        brand: str | None = None,
        category_id: int | None = None,
        category: GarmentCategory | None = None,
    ) -> CompsFetch:
        if product_id is None:
            return CompsFetch(
                items=[],
                notes=["상품 id가 없어 내부 시세 비교를 할 수 없습니다."],
                reason=ReasonCode.no_image_provided,
            )

        from datetime import UTC, datetime

        from app.pricing import hedge
        from app.recommend.personalize import embedding_store
        from app.shared import be_client

        if embedding_store.fetch_garment_embedding(product_id) is None:
            return CompsFetch(
                items=[],
                notes=["아직 이 상품의 의류 임베딩이 없습니다(품질검수 완료 전일 수 있습니다)."],
                reason=ReasonCode.no_image_provided,
            )

        matches = embedding_store.find_similar(product_id, self._config["max_comps"])
        if not matches:
            return CompsFetch(
                items=[],
                notes=["유사도 기준을 넘는 내부 매물이 없습니다."],
                reason=ReasonCode.insufficient_comps,
            )

        candidates = []
        for match in matches:
            product = be_client.fetch_product(
                match.product_id, timeout=self._config["timeout_seconds"]
            )
            if product is None:
                continue
            candidates.append(
                hedge.InternalCandidate(
                    product_id=product.product_id,
                    title=product.title,
                    price=product.price,
                    sale_type=product.sale_type,
                    sale_status=product.sale_status,
                    created_at=product.created_at,
                )
            )

        kept, notes = hedge.apply_hedge_filters(candidates, now=datetime.now(UTC))
        if not kept:
            return CompsFetch(
                items=[],
                notes=[*notes, "정제 후 남은 내부 매물이 없습니다."],
                reason=ReasonCode.insufficient_comps,
            )

        items = [
            CompItem(
                title=c.title,
                price=c.price,
                source=self.key,
                is_used=True,  # 세컨핸드 플랫폼 등록 매물이라 기본적으로 중고다
                price_kind=c.price_kind,
            )
            for c in kept
            if c.price is not None
        ]
        return CompsFetch(items=items, notes=notes)


class InternalTextCompsSource(CompsSource):
    """이미지 임베딩 없이 텍스트(상품명+브랜드+카테고리)만으로 "동일 상품"을 판정하는 내부
    조회(CH030).

    `InternalCompsSource`(CH024)와 하단 파이프라인(hedge 필터·BE 조회·CompItem 조립)은
    같다 — 다른 건 후보를 찾는 방식뿐이다. CLIP 임베딩 유사도 대신 `app/pricing/
    product_match.py`의 정규화 매칭 키로 `app/pricing/product_corpus.py` 코퍼스(BE 목록
    API를 pull해 만든 자체 캐시)를 조회한다.

    1차(엄격) 키로 먼저 찾고, 표본이 `min_comps_for_pricing` 미만이면 2차(완화, 브랜드+
    카테고리만)로 재조회한다 — 사용자가 지정한 폴백 순서. 1차 키는 `CompsFetch.
    product_match_key`로 돌려준다 — BE가 상품 저장 시 `product.match_key`에 그대로
    반영하면, 구매자 화면은 이 값으로 DB 조회만 해서 동일 상품 시세를 보여줄 수 있다
    (RAG/AI 호출 없음, CH030 §5).

    자유텍스트(상품명) → 브랜드+핵심 토큰 추출(당근마켓 1단계, CH031)은
    `attribute_extraction.build_attribute_extractor()`가 만드는 구현체(regex 기본값/llm
    옵트인)에 위임한다 — 이 클래스는 그 결과로 매칭 키만 조합한다.

    ⚠️ **자기 상품 정보는 BE를 재조회하지 않고 요청에 실려온 `product_name`/`brand`/
    `category_id`를 그대로 쓴다.** 예전엔 `product_id`로 `GET /api/products/{id}`를 다시
    불렀는데, 그 엔드포인트는 DRAFT 상품을 본인 외엔 404로 막는다 — 가격 산정은 정확히
    상품이 DRAFT인 등록 중 시점에 일어나므로, 그 방식은 실사용 시나리오에서 항상 실패했다
    (실측 확인). `product_id`는 이제 코퍼스에서 자기 자신을 제외하는 용도로만 쓴다.
    """

    key = "internal_text"

    def __init__(self, config: registry.CompsSourceConfig | None = None) -> None:
        self._config = config or registry.comps_config(self.key)

    def fetch(
        self,
        query: str,
        *,
        image_url: str | None = None,
        product_id: int | None = None,
        product_name: str | None = None,
        brand: str | None = None,
        category_id: int | None = None,
        category: GarmentCategory | None = None,
    ) -> CompsFetch:
        if not product_name or category_id is None:
            return CompsFetch(
                items=[],
                notes=["상품명 또는 카테고리 정보가 없어 내부 시세 비교를 할 수 없습니다."],
                reason=ReasonCode.no_image_provided,
            )

        from datetime import UTC, datetime

        from app.pricing import attribute_extraction, hedge, product_corpus
        from app.pricing.product_match import build_match_keys

        extractor = attribute_extraction.build_attribute_extractor()
        extracted = extractor.extract(
            product_name=product_name,
            brand_name=brand,
            brand_alias_map=product_corpus.get_brand_alias_map(),
        )
        keys = build_match_keys(
            tokens=extracted.tokens,
            brand_id=extracted.brand_id,
            category=str(category_id),
        )

        candidates = product_corpus.find_by_match_key(
            keys.strict, exclude_product_id=product_id, limit=self._config["max_comps"]
        )
        match_level = "strict"
        if len(candidates) < self._config["min_comps_for_pricing"]:
            match_level = "relaxed"
            candidates = product_corpus.find_by_match_key(
                keys.relaxed, exclude_product_id=product_id, limit=self._config["max_comps"]
            )
        if not candidates:
            return CompsFetch(
                items=[],
                notes=["동일 상품으로 판정되는 다른 매물이 없습니다."],
                reason=ReasonCode.insufficient_comps,
                product_match_key=keys.strict,
            )

        internal_candidates = [
            hedge.InternalCandidate(
                product_id=c.product_id,
                title=c.title,
                price=c.price,
                sale_type=c.sale_type,
                sale_status=c.sale_status,
                created_at=c.created_at,
            )
            for c in candidates
        ]
        kept, notes = hedge.apply_hedge_filters(internal_candidates, now=datetime.now(UTC))
        if not kept:
            return CompsFetch(
                items=[],
                notes=[*notes, "정제 후 남은 내부 매물이 없습니다."],
                reason=ReasonCode.insufficient_comps,
                product_match_key=keys.strict,
            )

        items = [
            CompItem(
                title=c.title,
                price=c.price,
                source=self.key,
                is_used=True,  # 세컨핸드 플랫폼 등록 매물이라 기본적으로 중고다
                price_kind=c.price_kind,
            )
            for c in kept
            if c.price is not None
        ]
        return CompsFetch(
            items=items, notes=notes, product_match_key=keys.strict, match_level=match_level
        )


class InternalLedgerCompsSource(CompsSource):
    """내부 매물을 먼저 찾고, 부족하면 관측 원장의 웹 시세를 읽는다(CH043). GMS 호출 없음.

    근거가 가까운 순서로 쓴다(CH045).

    1. 같은 상품으로 찾은 내부 매물이 `internal_text`의 최소 표본(3건) 이상이면 그대로 돌려준다.
    2. 원장(`ledger.py`)에 같은 상품의 웹 시세가 있으면 **원장 매물만** 돌려준다 — 내부 호가와
       웹 매물을 한 표본에 섞지 않는다.
    3. 같은 브랜드·카테고리로 찾은 내부 매물이 3건 이상이면 그것을 쓴다.
    4. 원장의 같은 브랜드·카테고리 웹 시세(3건 이상)를 쓴다.
    5. 어디에도 없으면 근거 부족이다. 이 백엔드의 `min_comps_for_pricing`은 1이라, 3건 미만인
       내부 매물을 그대로 넘기면 가격이 나와 버린다. 그래서 빈 목록으로 돌려준다.

    `product_match_key`는 어느 단계에서 끝나든 1단계에서 계산한 값을 그대로 싣는다 — FE가
    이 값을 BE 상품의 `matchKey`로 저장한다.

    원장 조회가 실패하면(DB 오류 등) 원장에 근거가 없는 것과 같게 처리한다. 가격 산정 자체를
    실패로 만들면 BE가 재시도한다. 내부 매물 조회가 실패해도 같은 이유로 원장 조회로 넘어간다 —
    이때 `product_match_key`는 비어 나간다.
    """

    key = "internal_ledger"

    def __init__(
        self,
        config: registry.CompsSourceConfig | None = None,
        internal: CompsSource | None = None,
        *,
        index: LedgerIndex | None = None,
        brand_alias_map: dict[str, int] | None = None,
    ) -> None:
        self._config = config or registry.comps_config(self.key)
        self._internal = internal or InternalTextCompsSource()
        # 점검 스크립트(CH046)와 테스트가 색인·브랜드 사전을 직접 넣는 자리. 운영에서는 둘 다
        # None이라 원장 캐시(`ledger.get_index`)와 BE 브랜드 목록을 쓴다.
        self._index = index
        self._brand_alias_map = brand_alias_map
        self._internal_min_comps = registry.comps_config("internal_text")["min_comps_for_pricing"]

    def fetch(
        self,
        query: str,
        *,
        image_url: str | None = None,
        product_id: int | None = None,
        product_name: str | None = None,
        brand: str | None = None,
        category_id: int | None = None,
        category: GarmentCategory | None = None,
    ) -> CompsFetch:
        internal_failed = False
        try:
            internal = self._internal.fetch(
                query,
                image_url=image_url,
                product_id=product_id,
                product_name=product_name,
                brand=brand,
                category_id=category_id,
                category=category,
            )
        except Exception:  # noqa: BLE001 — 내부 조회가 실패해도 원장 근거로 가격을 낼 수 있다
            logger.exception("내부 매물 조회 실패, 원장만 조회한다 (query=%s)", query)
            internal = CompsFetch(items=[])
            internal_failed = True
        enough_internal = len(internal.items) >= self._internal_min_comps
        # 같은 상품으로 찾은 내부 매물이 충분하면 원장을 보지 않는다.
        if enough_internal and internal.match_level != "relaxed":
            return internal

        found = self._lookup_ledger(
            query, product_name=product_name, brand=brand, category=category
        )
        if enough_internal:
            # 내부 매물이 같은 브랜드·카테고리 수준뿐이다. 원장에 같은 상품의 시세가 있으면
            # 그쪽이 더 가까운 근거다(CH045). 없으면 내부 매물을 쓴다.
            if found is None or found.stage != "product":
                return replace(
                    internal,
                    notes=[
                        *internal.notes,
                        "같은 상품의 시세가 없어 같은 브랜드·카테고리의 내부 매물을 사용했습니다.",
                    ],
                )
        if found is None:
            return CompsFetch(
                items=[],
                notes=[
                    (
                        "내부 매물을 조회하지 못했고, 저장해 둔 웹 중고 시세에도 해당 상품이 없습니다."
                        if internal_failed
                        else "내부 매물이 부족하고, 저장해 둔 웹 중고 시세에도 해당 상품이 없습니다."
                    )
                ],
                reason=ReasonCode.insufficient_comps,
                product_match_key=internal.product_match_key,
            )

        count = len(found.items)
        collected = found.collected_on.isoformat()
        if found.stage == "product":
            note = f"{collected}에 수집한 웹 중고 시세 {count}건을 사용했습니다."
        else:
            note = (
                "같은 상품의 시세가 없어 같은 브랜드·카테고리의 웹 시세 "
                f"{count}건을 사용했습니다({collected} 수집)."
            )
        return CompsFetch(
            items=found.items, notes=[note], product_match_key=internal.product_match_key
        )

    def _lookup_ledger(
        self,
        query: str,
        *,
        product_name: str | None,
        brand: str | None,
        category: GarmentCategory | None,
    ) -> LedgerLookup | None:
        from app.pricing import ledger

        # 수집 때의 카테고리와 요청의 카테고리가 다를 수 있어 후보를 여럿 둔다(구체적인 것부터).
        product_queries = [query]
        if product_name:
            product_queries += [build_query(product_name, brand), product_name]
        aliases = self._brand_aliases(product_name, brand)
        grid_queries = (
            [build_query(alias, None, category) for alias in aliases]
            if category in _CATEGORY_TERMS
            else []
        )
        # 이 브랜드의 브랜드×카테고리 검색어 전부. 상품명이 "브랜드 + 품목 단어"뿐이라 이 중
        # 하나와 겹치면 같은 상품 시세로 쓰지 않는다(`ledger.lookup` 참고).
        broad_queries = [
            build_query(alias, None, each) for alias in aliases for each in _CATEGORY_TERMS
        ]
        try:
            return ledger.lookup(
                product_queries=list(dict.fromkeys(product_queries)),
                grid_queries=grid_queries,
                broad_queries=broad_queries,
                limit=self._config["max_comps"],
                index=self._index,
            )
        except Exception:  # noqa: BLE001 — 원장 조회 실패가 job을 죽이면 안 된다
            logger.exception("관측 원장 조회 실패 (query=%s)", query)
            return None

    def _brand_aliases(self, product_name: str | None, brand: str | None) -> list[str]:
        """요청의 브랜드가 마스터로 해석되면 그 브랜드의 별칭(한글명·영문명)을 돌려준다.

        수집 때 둘 중 무엇으로 검색했는지 모르므로 브랜드×카테고리 검색어는 별칭마다 만든다.
        """
        from app.pricing import product_corpus
        from app.pricing.product_match import resolve_brand_id

        alias_map = (
            self._brand_alias_map
            if self._brand_alias_map is not None
            else product_corpus.get_brand_alias_map()
        )
        brand_id = resolve_brand_id(
            brand_name=brand, product_name=product_name or "", brand_alias_map=alias_map
        )
        if brand_id is None:
            return []
        return sorted(alias for alias, mapped in alias_map.items() if mapped == brand_id)


def build_comps_source(key: str | None = None) -> CompsSource:
    """활성 comps 백엔드 구현체를 만든다."""
    resolved = key or registry.ACTIVE_COMPS_SOURCE
    if resolved == "mock":
        return MockCompsSource()
    if resolved == "llm_web_search":
        return LlmWebSearchCompsSource()
    if resolved == "internal_clip":
        return InternalClipCompsSource()
    if resolved == "internal":
        return InternalCompsSource()
    if resolved == "internal_text":
        return InternalTextCompsSource()
    if resolved == "internal_ledger":
        return InternalLedgerCompsSource()
    raise ValueError(f"등록되지 않은 comps 백엔드입니다: {resolved!r}")


# --- 파싱 (네트워크 없이 테스트되는 순수 함수들) ------------------------------


def parse_comps_response(
    response: dict, *, source: str = "llm_web_search", max_comps: int | None = None
) -> CompsFetch:
    """Gemini `generateContent` 원본 응답을 `CompsFetch`로 파싱한다(네트워크 없음).

    `LlmWebSearchCompsSource`가 쓰는 파서 그대로다.
    `scripts/capture_gms_data.py`·`import_gms_observations.py`가 같은 함수를 재사용한다.
    `max_comps`가 None이면 자르지 않는다.

    그라운딩 메타데이터(`groundingChunks`/`webSearchQueries`)가 있으면 매물을 그대로 쓴다.
    없으면 응답을 바로 버리지 않고, 매물 URL이 검색 결과에서 왔다고 볼 수 있는 것만 남긴다
    (CH041 — `_parse_without_grounding()` 참고).
    """
    candidates = response.get("candidates") or []
    if not candidates:
        return CompsFetch(
            items=[],
            notes=["응답에 candidates가 없습니다."],
            reason=ReasonCode.no_search_performed,
        )

    finish_reason = candidates[0].get("finishReason") or None
    parts = candidates[0].get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts)

    grounding = candidates[0].get("groundingMetadata") or {}
    searched = bool(grounding.get("groundingChunks") or grounding.get("webSearchQueries"))
    if not searched:
        return _parse_without_grounding(
            text, source=source, max_comps=max_comps, finish_reason=finish_reason
        )

    rows, truncated = _extract_json_array_lenient(text)
    if not rows:
        return CompsFetch(
            items=[],
            notes=["검색 결과를 구조화하지 못했습니다."],
            reason=ReasonCode.parse_failed,
            finish_reason=finish_reason,
            grounding_basis="metadata",
        )

    items = _rows_to_items(rows, source)[:max_comps]
    if not items:
        return CompsFetch(
            items=[],
            notes=["가격을 확인할 수 있는 매물이 없었습니다."],
            reason=ReasonCode.insufficient_comps,
            finish_reason=finish_reason,
            grounding_basis="metadata",
        )
    notes = [_TRUNCATED_NOTE] if truncated else []
    return CompsFetch(
        items=items,
        notes=notes,
        finish_reason=finish_reason,
        truncated=truncated,
        grounding_basis="metadata",
    )


_TRUNCATED_NOTE = "응답이 도중에 잘려 완결된 매물만 사용했습니다."

# CH041: 그라운딩 메타데이터가 빠진 응답에서 매물을 인정하는 URL 규칙.
# 2026-12-04 GMS 시험 수집에서 응답 19건 모두 groundingMetadata가 없었지만, 매물 URL은 실제
# 중고거래 상세 주소이거나 구글 그라운딩 리다이렉트였다. 사이트 루트·브랜드 목록 페이지처럼
# 어느 매물인지 특정할 수 없는 URL은 가격의 출처를 댈 수 없으므로 받지 않는다.
_GROUNDING_REDIRECT_HOST = "vertexaisearch.cloud.google.com"
_GROUNDING_REDIRECT_PREFIX = "/grounding-api-redirect/"
# 허용 도메인(그 도메인 또는 하위 도메인) → 매물 상세 경로. 표본에 나온 것은 fruitsfamily·
# joongna·kream(루트만)뿐이고, 나머지 경로는 공개 URL 형식을 보고 정했다(실측 근거 없음).
_LISTING_PATHS: dict[str, re.Pattern[str]] = {
    "fruitsfamily.com": re.compile(r"/product/[^/]+(?:/[^/]+)*/?"),
    "joongna.com": re.compile(r"/product/\d+/?"),
    "bunjang.co.kr": re.compile(r"/products/\d+/?"),
    "daangn.com": re.compile(r"/(?:kr/buy-sell/[^/]+|articles/\d+)/?"),
    "kream.co.kr": re.compile(r"/products/\d+/?"),
    "musinsa.com": re.compile(r"/products/\d+/?"),
}


def _parse_without_grounding(
    text: str, *, source: str, max_comps: int | None, finish_reason: str | None
) -> CompsFetch:
    """그라운딩 메타데이터가 없는 응답. URL로 출처를 확인할 수 있는 매물만 받는다(CH041).

    메타데이터가 없으면 검색을 했는지 알 수 없다. 그래서 매물 하나하나의 URL이 그라운딩
    리다이렉트이거나 허용 중고거래 도메인의 매물 상세 페이지일 때만 인정한다. 한 응답 안에서
    같은 URL을 쓴 매물은 처음 것만 받는다 — 가격이 다른 두 매물이 한 URL을 가리키면 적어도
    하나는 근거가 없다. 남는 매물이 없으면 지금까지처럼 `NO_SEARCH_PERFORMED`로 버린다.
    """
    rows, truncated = _extract_json_array_lenient(text)
    candidates = _rows_to_items(rows, source)
    accepted: list[CompItem] = []
    seen_urls: set[str] = set()
    for item in candidates:
        if item.url in seen_urls or not _is_traceable_listing_url(item.url):
            continue
        seen_urls.add(item.url)
        accepted.append(item)

    if not accepted:
        note = (
            "검색 메타데이터가 없고 매물 URL도 확인할 수 없어 응답을 사용하지 않았습니다."
            if candidates
            else "검색 메타데이터가 없고 가격을 확인할 수 있는 매물도 없어 응답을 사용하지 않았습니다."
        )
        return CompsFetch(
            items=[],
            notes=[note],
            reason=ReasonCode.no_search_performed,
            finish_reason=finish_reason,
        )

    items = accepted[:max_comps]
    excluded = len(candidates) - len(accepted)
    notes = [
        f"검색 메타데이터가 없어 매물 URL을 근거로 {len(items)}건을 인정했습니다"
        f"({excluded}건 제외)."
    ]
    if truncated:
        notes.append(_TRUNCATED_NOTE)
    return CompsFetch(
        items=items,
        notes=notes,
        finish_reason=finish_reason,
        truncated=truncated,
        grounding_basis="url",
    )


def _is_traceable_listing_url(url: str) -> bool:
    """매물 URL이 그라운딩 리다이렉트이거나 허용 도메인의 매물 상세 경로인가."""
    try:
        parsed = urlparse(url.strip())
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    if host == _GROUNDING_REDIRECT_HOST:
        token = parsed.path.removeprefix(_GROUNDING_REDIRECT_PREFIX)
        return parsed.path.startswith(_GROUNDING_REDIRECT_PREFIX) and bool(token.strip("/"))
    for domain, listing_path in _LISTING_PATHS.items():
        if host == domain or host.endswith("." + domain):
            return listing_path.fullmatch(parsed.path) is not None
    return False


# 프롬프트 안 예시 하나(few-shot) — quality_vlm/prompts.py(CH019)가 실측으로 확인한 것과
# 같은 문제(지시문만 있으면 모델이 경계 판단을 지어냄)에 대한 같은 처방이다. 브랜드가 한글로만
# 주어져도 모델이 영문 표기까지 스스로 고려하게 만드는 것도 이 예시가 보여준다 — 국내 중고
# 플랫폼(번개장터 등)은 명품·편집샵 브랜드를 영문 그대로 쓰는 매물이 흔해서, 한글 쿼리만
# 그대로 검색하면 그런 매물을 놓친다.
_COMPS_FEW_SHOT_QUERY = "메종키츠네 폭스헤드 니트 그레이"
_COMPS_FEW_SHOT_ANSWER = (
    '[{"title": "Maison Kitsune 폭스헤드 니트 그레이 M", "price": 95000, '
    '"url": "https://web.joongna.com/product/123456", "listed_at": "2026-07-02", '
    '"is_used": true}]'
)


def build_comps_prompt(query: str) -> str:
    """검색 쿼리 → 웹검색 프롬프트. `LlmWebSearchCompsSource`가 쓰는 것 그대로(공개)."""
    return (
        "너는 중고거래 시세 조사원이다. **목적은 이 상품과 동일한 상품(같은 브랜드 + 같은 "
        "모델/디자인)의 실제 거래가를 찾는 것**이다 — 브랜드나 모델이 다르면 카테고리가 같아도"
        " 시세 산정에 쓸모가 없으니 제외한다.\n\n"
        f"검색 대상: '{query}'\n"
        "후르츠패밀리·번개장터·중고나라 등 중고 거래 매물을 우선한다. 브랜드명이 한글로만"
        " 주어졌으면 영어/원어 표기도 함께 고려해서 검색하고(국내 중고 플랫폼은 브랜드를 영문"
        " 그대로 쓰는 매물이 많다), 반대로 영문이면 한글 표기도 같이 찾아본다.\n\n"
        "아래는 좋은 답변 예시다.\n"
        f"검색 대상: '{_COMPS_FEW_SHOT_QUERY}'\n"
        f"답변: {_COMPS_FEW_SHOT_ANSWER}\n\n"
        "찾은 매물을 JSON 배열로만 답해라. 설명 문장은 쓰지 마라.\n"
        '형식: [{"title": "상품명", "price": 숫자(원, 쉼표 없이), "url": "링크", '
        '"listed_at": "YYYY-MM-DD 또는 빈 문자열", "is_used": true/false}]\n'
        "가격을 확인할 수 없는 매물은 넣지 마라. 추측한 가격도 넣지 마라. 브랜드나 모델이"
        " 다른(동일 상품이 아닌) 매물도 넣지 마라."
    )


def _extract_json_array(text: str) -> list[dict]:
    """응답에서 첫 JSON 배열을 관대하게 건져낸다.

    structured output(`output_config.format`)을 쓰지 않는 이유: GMS 프록시가 그 파라미터를
    통과시키는지 미확인이고, 거기서 400이 나면 원인 파악이 어려워진다. 파싱 실패는 그 자체를
    `PARSE_FAILED`로 노출한다.
    """
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end <= start:
        return []
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [row for row in parsed if isinstance(row, dict)]


def _extract_json_array_lenient(text: str) -> tuple[list[dict], bool]:
    """`_extract_json_array()`가 실패하면 완결된 객체만이라도 건진다(CH017 B2).

    응답이 `maxOutputTokens`에 걸려 잘리면 배열이 `]`로 안 끝나 `_extract_json_array()`가
    통째로 빈 리스트를 돌려준다. 그런데 잘린 건 보통 마지막 객체뿐이고 앞쪽은 완결돼 있다 —
    중괄호 짝이 맞는 조각만 하나씩 파싱해서 살린다. 둘째 반환값은 이 부분 복구 경로를
    탔는지(=응답이 잘렸다고 볼 수 있는지)다.
    """
    strict = _extract_json_array(text)
    if strict:
        return strict, False
    return _salvage_json_objects(text), True


def _salvage_json_objects(text: str) -> list[dict]:
    """중괄호 짝이 맞는 `{...}` 조각만 개별적으로 파싱한다. 짝이 안 맞는 마지막 조각(잘린
    부분)은 짝이 끝까지 맞지 않으므로 자연히 버려진다."""
    rows: list[dict] = []
    depth = 0
    start: int | None = None
    for index, char in enumerate(text):
        if char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}":
            if depth == 0:
                continue
            depth -= 1
            if depth == 0 and start is not None:
                chunk = text[start : index + 1]
                start = None
                try:
                    parsed = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    rows.append(parsed)
    return rows


def _rows_to_items(rows: list[dict], source: str) -> list[CompItem]:
    """LLM이 준 dict 목록을 `CompItem`으로. 가격을 못 읽는 행은 버린다."""
    items: list[CompItem] = []
    for row in rows:
        price = _coerce_price(row.get("price"))
        if price is None or price <= 0:
            continue
        raw_used = row.get("is_used")
        items.append(
            CompItem(
                title=str(row.get("title", ""))[:200],
                price=price,
                source=source,
                url=str(row.get("url", "") or ""),
                listed_at=str(row.get("listed_at", "") or ""),
                # bool이 아니면 None — 판별 불가를 False로 뭉개면 신품과 구별이 사라진다.
                is_used=raw_used if isinstance(raw_used, bool) else None,
            )
        )
    return items


def _coerce_price(value: object) -> int | None:
    """`45000` / `"45,000원"` / `45000.0` 을 정수 원 단위로."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        digits = re.sub(r"[^0-9]", "", value)
        return int(digits) if digits else None
    return None
