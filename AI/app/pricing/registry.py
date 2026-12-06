"""가격 책정 백엔드 레지스트리 — 구현 교체의 유일한 스왑 지점.

`ACTIVE_*` 키 하나만 바꾸면 comps 수집기와 가격 산정기가 교체된다. `validation/` 코드를
프로덕션에서 import하지 않는 규약에 따라 모델 ID는 여기서 재선언한다(`app/chat/registry.py` 선례).

**임계치를 백엔드별로 묶어 둔 이유**: 백엔드마다 comps 수확량이 다르다. mock은 항상 5건을
만들지만 LLM 웹검색은 실측 평균 1.7건이었다(CH002 V2). 최소 표본을 전역 상수 3으로 잡으면
LLM 백엔드가 **항상** `INSUFFICIENT_COMPS`가 된다. 그래서 `min_comps_for_pricing`은
`COMPS_BACKENDS[key]` 안에 있다 — 백엔드를 갈아끼우면 임계치가 따라온다.

⚠️ **가격 계수·범위 폭·신뢰도 경계는 전부 근거 없는 임의값이다.** 실판매가 정답셋(30~50건)으로
캘리브레이션하기 전까지 이 값들로 산출한 가격의 정확도를 주장할 수 없다. LAB-32가
`condition_score` 가중치에 대해 남긴 것과 같은 성격의 부채다.

설계: .claude/plans/ai/CH003-pricing-service-prototype.md
"""

from pathlib import Path
from typing import TypedDict

from app.core.config import settings
from app.pricing.schemas import ConditionGrade, ConfidenceLevel


class CompsSourceConfig(TypedDict):
    """comps 백엔드 하나의 모델 ID + 그 백엔드 기준으로 잡은 임계치."""

    model_id: str | None
    tool_types: tuple[
        str, ...
    ]  # Anthropic류 날짜 버저닝 웹검색 툴 규격 폴백 목록. Gemini는 불필요(빈 튜플)
    timeout_seconds: float
    max_comps: int  # 이보다 많이 오면 잘라낸다(토큰·응답 크기 방어)
    min_comps_for_pricing: int  # 이 미만이면 가격을 내지 않는다
    max_output_tokens: int  # Gemini generationConfig.maxOutputTokens — 잘린 응답 방지(CH017)


COMPS_BACKENDS: dict[str, CompsSourceConfig] = {
    # 기본 — 상품명 해시 기반 결정적 매물 5건. 네트워크·키 불필요, CI에서 그대로 검증된다.
    "mock": {
        "model_id": None,
        "tool_types": (),
        "timeout_seconds": 0.0,
        "max_comps": 5,
        "min_comps_for_pricing": 3,
        "max_output_tokens": 0,  # 미사용(네트워크 호출 없음)
    },
    # 2026-07-31: 메인 시세 검색 모델을 Claude(haiku)에서 Gemini로 전환. LAB-47(웹검색
    # 테스트) V1에서 GMS가 `google_search` 그라운딩을 통과시키는 것까지만 확인했고(쿼리 1건,
    # grounding 9건), Claude haiku처럼 여러 쿼리로 평균 comps 건수·중고 비율을 잰 적은 없다.
    # 그래서 min_comps_for_pricing은 근거 있는 값이 아니라 haiku 실측치(평균 1.7건)를 그대로
    # 보수적으로 물려받은 것이다 — Gemini 자체의 커버리지 실측이 아직 없다는 걸 잊지 말 것.
    #
    # ⚠️ 상위 모델(gemini-*-pro 등)을 여기 추가하지 말 것. 검색 라운드가 늘어날수록 비용이
    #    급증한다(CH002 V1 실측: haiku 20건 vs sonnet 81건 — 모델 등급이 오르면 검색도 깊어짐).
    #    바꿔야 하면 사용자가 직접 model_id를 교체한다 — AI/CLAUDE.md 하드 룰.
    "llm_web_search": {
        "model_id": "gemini-3.5-flash",
        "tool_types": (),  # Gemini는 `google_search` 선언 하나뿐 — 날짜 버저닝 폴백이 없다
        "timeout_seconds": 90.0,
        "max_comps": 10,
        "min_comps_for_pricing": 1,
        # CH017 B2: 지정하지 않으면 응답이 중간에 잘려도 알 방법이 없다(finishReason만으로
        # 사후 확인). 값은 그라운딩 청크+JSON 배열이 넉넉히 들어가는 크기로 임의 설정한
        # 것이라 근거 있는 값은 아니다 — 실측으로 조정 대상.
        "max_output_tokens": 4096,
    },
    # CH020: 내부 데이터 CLIP 이미지 유사도 검색. 네트워크 호출이 없으니 timeout/tool_types/
    # max_output_tokens은 다른 백엔드와 형태만 맞춘 미사용 값이다. 코퍼스를 직접 통제하므로
    # (`--max-per-category`) llm_web_search의 응급 최저치(1)보다 mock 수준 기준을 쓴다.
    "internal_clip": {
        "model_id": "patrickjohncyh/fashion-clip",
        "tool_types": (),
        "timeout_seconds": 5.0,
        "max_comps": 8,
        "min_comps_for_pricing": 3,
        "max_output_tokens": 0,
    },
    # CH024: 실데이터 CLIP 임베딩 매칭(`app/recommend/similar/`가 쓰는 실 pgvector 코퍼스
    # 재사용) + BE 공개 API 조회. 요청 시점에 임베딩을 새로 계산하지 않는다(이미 저장된
    # 임베딩만 조회) — `model_id`는 그 저장된 임베딩을 만든 모델을 응답에 밝히는 용도일
    # 뿐, 이 백엔드가 직접 호출하지 않는다. `timeout_seconds`는 후보별 BE REST 조회
    # (`be_client.fetch_product`)에 쓴다. 코퍼스가 아직 작아서(백필 대상 60건, 브랜드 있는
    # 것만) internal_clip과 같은 최소 표본 기준을 쓴다.
    "internal": {
        "model_id": "patrickjohncyh/fashion-clip",
        "tool_types": (),
        "timeout_seconds": 5.0,
        "max_comps": 8,
        "min_comps_for_pricing": 3,
        "max_output_tokens": 0,
    },
    # CH030: 이미지 임베딩 없이 상품명+브랜드+카테고리 텍스트만으로 "동일 상품"을 판정한다
    # (`app/pricing/product_match.py` + `app/pricing/product_corpus.py`). `model_id`는 이
    # 백엔드가 직접 호출하는 모델이 없어 None — 순수 텍스트 정규화 로직이다.
    # `timeout_seconds`는 후보 상품별 BE REST 조회(`be_client.fetch_product`)에 쓴다.
    # `min_comps_for_pricing`은 1차(엄격) 키 표본이 이 값 미만이면 2차(완화) 키로 재조회하는
    # 기준이기도 하다(`InternalTextCompsSource.fetch()`) — `internal`과 같은 최소 표본 기준을
    # 재사용한다(둘 다 코퍼스가 아직 작다).
    "internal_text": {
        "model_id": None,
        "tool_types": (),
        "timeout_seconds": 5.0,
        "max_comps": 8,
        "min_comps_for_pricing": 3,
        "max_output_tokens": 0,
    },
    # CH043: 내부 매물(`internal_text`)을 먼저 찾고, 부족하면 관측 원장의 웹 시세를 읽는다.
    # 네트워크 호출이 없다(원장은 이미 받아 둔 GMS 응답이다). `min_comps_for_pricing`이 1인
    # 것은 원장 매물이 `llm_web_search`로 받은 것이라 그 백엔드의 기준을 따르기 때문이다 —
    # 내부 매물의 3건 기준은 `InternalLedgerCompsSource`가 직접 건다.
    "internal_ledger": {
        "model_id": None,
        "tool_types": (),
        "timeout_seconds": 5.0,
        "max_comps": 10,
        "min_comps_for_pricing": 1,
        "max_output_tokens": 0,
    },
}
# CH030: 코드를 커밋해서 스왑하지 않는다 — `PRICING_COMPS_SOURCE` 배포 환경변수로 바꾼다
# (기본값 mock, `app/core/config.py` 참고). llm_web_search는 GMS 하드 룰 대상이라 이
# 방식으로도 절대 켜지 않는다(사용자가 직접 실행). internal/internal_text는 하드 룰
# 대상은 아니지만 실백엔드 전환이라 커밋 기본값은 항상 mock이어야 한다
# (test_pricing_registry.py::test_committed_defaults_are_mock가 강제).
ACTIVE_COMPS_SOURCE = settings.pricing_comps_source
# llm_web_search / mock / internal_clip / internal / internal_text / internal_ledger

# --- 관측 원장 읽기 (CH043) ---------------------------------------------------
# 원장에서 시세 근거로 읽을 출처. 원장에는 실제 GMS 웹검색 관측만 쓴다.
LEDGER_SOURCE_KEY = "llm_web_search"
# 수집한 지 이 일수를 넘은 관측은 쓰지 않는다. `hedge.MAX_LISTING_AGE_DAYS`와 같은 값으로
# 맞춘 임의값이다(실측 근거 없음).
LEDGER_MAX_AGE_DAYS = 180
# 같은 상품의 시세가 없어 브랜드×카테고리 시세로 넓힐 때 필요한 최소 건수. 같은 상품이 아니라
# 근거가 약하므로 내부 매물과 같은 기준(3)을 건다.
LEDGER_GRID_MIN_COMPS = 3
# 색인을 다시 읽는 주기(초). 원장은 작고(수백 행) 거의 바뀌지 않지만, 컨테이너가 뜬 뒤에
# 적재한 행도 재시작 없이 보이게 한다.
LEDGER_INDEX_TTL_SECONDS = 600.0


class AttributeExtractorConfig(TypedDict):
    """동일 상품 매칭 1단계(속성 추출, CH031) 백엔드 하나의 모델 ID + 호출 파라미터."""

    model_id: str | None
    timeout_seconds: float
    max_output_tokens: int


# CH031: 당근마켓 사례 참고 — 자유텍스트 상품명을 "브랜드+핵심 모델/식별 키워드"로 뽑는
# 1단계만 다룬다(2단계 정확 키 집계·3단계 키워드 매칭은 CH030에 이미 있음, 임베딩 아님).
ATTRIBUTE_EXTRACTOR_BACKENDS: dict[str, AttributeExtractorConfig] = {
    # 기본 — 정규식 토큰화 + 브랜드 별칭 부분일치(CH030). 네트워크 없음, 항상 성공한다.
    "regex": {
        "model_id": None,
        "timeout_seconds": 0.0,
        "max_output_tokens": 0,
    },
    # llm_web_search와 같은 모델을 재사용한다 — 새 모델을 추가하지 않는다(하드 룰).
    # 웹검색 그라운딩이 필요 없어(`gms.generate_content(use_search=False)`) 응답이 훨씬
    # 짧다 — timeout·max_output_tokens을 comps 웹검색보다 낮게 잡는다.
    "llm": {
        "model_id": "gemini-3.5-flash",
        "timeout_seconds": 15.0,
        # CH040 보강 2: 256이면 모델의 추론 토큰이 한도를 다 써서 답이 잘렸다(1차 수집 B 33건 전부
        # 파싱 실패). JSON 답 자체는 짧지만 추론 토큰 몫을 넉넉히 둔다 — 근거 있는 값은 아니고
        # B 시험 5건의 thoughtsTokenCount로 다시 본다.
        "max_output_tokens": 2048,
    },
}
# 코드를 커밋해서 스왑하지 않는다 — `PRICING_ATTRIBUTE_EXTRACTOR` 배포 환경변수로 바꾼다
# (기본값 regex). llm은 GMS 하드 룰 대상이라 이 방식으로도 절대 켜지 않는다(사용자가 직접
# 실행). 커밋 기본값은 항상 regex여야 한다
# (test_pricing_registry.py::test_committed_defaults_are_regex가 강제).
ACTIVE_ATTRIBUTE_EXTRACTOR = settings.pricing_attribute_extractor
# regex / llm


def attribute_extractor_config(key: str | None = None) -> AttributeExtractorConfig:
    """활성 속성 추출기 백엔드의 설정(모델 ID + 호출 파라미터)을 돌려준다."""
    resolved = key or ACTIVE_ATTRIBUTE_EXTRACTOR
    try:
        return ATTRIBUTE_EXTRACTOR_BACKENDS[resolved]
    except KeyError as exc:
        raise ValueError(f"등록되지 않은 속성 추출기입니다: {resolved!r}") from exc


class RetailSourceConfig(TypedDict):
    """신상품(정가) 백엔드 하나의 표시 정보 + 수확 상한."""

    display_name: str
    max_items: int  # "몇 가지"만 받으면 되므로 comps보다 작게 잡는다
    timeout_seconds: float


# CH002 V2 실측: 네이버 쇼핑 API는 comps 평균 18건·지연 177ms로 빠르지만 중고 비율이 5%뿐이라
# 중고 시세로는 못 쓴다 — 대신 신상품(정가) 조회용으로 재배치한다. `RetailSource`는 실패해도
# 절대 예외를 던지지 않는다(comps.py의 `CompsUnavailable`과 계약이 다르다) — 부가 정보일 뿐
# 가격 산정의 필수 입력이 아니기 때문이다.
RETAIL_BACKENDS: dict[str, RetailSourceConfig] = {
    "mock": {
        "display_name": "mock",
        "max_items": 3,
        "timeout_seconds": 0.0,
    },
    "naver": {
        "display_name": "네이버 쇼핑",
        "max_items": 5,
        "timeout_seconds": 5.0,
    },
}
ACTIVE_RETAIL_SOURCE = "mock"  # <- 여기 키만 바꾸면 스왑. naver 전환은 사용자만(하드 룰)
# naver / mock

PRICER_BACKENDS: dict[str, str | None] = {
    "rule_baseline": None,  # 기본 — 중앙값 × 상태계수. 의존성 없음
    "llm": None,  # 미구현 스텁. 규칙 baseline을 이기는지 먼저 증명해야 한다(CH002 V4)
}
ACTIVE_PRICER = "rule_baseline"  # <- 여기 키만 바꾸면 스왑

# --- 상태 계수 -------------------------------------------------------------
# comps 자체가 **상태 불명의 중고**라 중앙값은 이미 "평균적 중고"의 가격이다. 그래서
# score/100을 그대로 곱하면 안 된다 — 70점짜리 평범한 물건이 30% 할인돼 버린다.
# 기준점(REFERENCE)에서 얼마나 벗어났는지로 보정한다.
REFERENCE_CONDITION_SCORE = 70.0
CONDITION_SENSITIVITY = 0.008  # 1점당 0.8%
CONDITION_COEF_MIN = 0.60
CONDITION_COEF_MAX = 1.25

# score가 결측이거나 범위를 벗어났을 때의 폴백. 등급만으로 계수를 정한다.
GRADE_COEFFICIENTS: dict[ConditionGrade, float] = {
    ConditionGrade.s: 1.15,
    ConditionGrade.a: 1.05,
    ConditionGrade.b: 0.92,
    ConditionGrade.c: 0.75,
}

# 등급별 가격표(`PricingResult.grade_prices`)를 산정할 때 쓰는 등급별 대표 점수 — 단일 출처.
# ⚠️ 잠정값이다. AI가 확인한 실제 예시는 "82점 → A등급" 하나뿐이고 나머지는 임의로 정했다
# (FE `AI_PRICE_GRADE_SCORES`에서 옮겨 옴 — 화면 숫자가 바뀌지 않도록 같은 값). 품질검수
# 점수→등급 경계가 확정되면 그 경계 안의 값으로 다시 잡는다. 순서는 S/A/B/C 고정.
GRADE_REPRESENTATIVE_SCORES: dict[ConditionGrade, float] = {
    ConditionGrade.s: 95.0,
    ConditionGrade.a: 82.0,
    ConditionGrade.b: 68.0,
    ConditionGrade.c: 50.0,
}

# --- 범위·신뢰도 -----------------------------------------------------------
# range 폭은 신뢰도가 낮을수록 넓어진다. 상한을 두는 이유: 폭을 무한정 넓히면 "실제가가
# 범위 안에 들어갔는가(hit rate)"는 100%가 되지만 아무 쓸모가 없다(CH002 §V4).
BASE_RANGE_WIDTH = 0.12  # 신뢰도 1.0일 때 ±12%
MAX_RANGE_WIDTH = 0.35  # 신뢰도 0.0일 때 ±35%
PRICE_ROUNDING_UNIT = 1000  # 원 단위 반올림

CONFIDENCE_SATURATION_COMPS = 5  # 이 개수면 표본 항목 만점
CONFIDENCE_LEVEL_BOUNDS: dict[ConfidenceLevel, float] = {
    ConfidenceLevel.high: 0.70,
    ConfidenceLevel.medium: 0.40,
}

# CH017 B1: comps가 이 개수 미만이면 분산 항(dispersion)을 신뢰도 계산에서 빼고 0으로 둔다.
# comps 1건은 p25==p75라 분산 항이 만점이 되어 "표본 부족"이 오히려 신뢰도를 올리는 결함이
# 있었다 — 이 값 이상일 때만 분산 항이 실제로 의미를 갖는다고 본다. 다른 계수들과 같은
# 성격의 임의값이다.
CONFIDENCE_DISPERSION_MIN_COMPS = 3

# --- comps 후처리 필터 (CH017) -----------------------------------------------
# "none"이면 아무 필터도 적용하지 않는다(지금까지와 동작 동일). "keyword_mad"는
# 브랜드 키워드 미포함 제거 + 가격 MAD 이상치 제거를 켠다(app/pricing/filters.py).
# 기본을 off로 두는 이유: 표본이 평균 1.7건뿐인 백엔드에서 필터가 표본을 0건으로 만들
# 위험이 실재하고, 켜는 게 정확도를 올리는지 내리는지 아직 실측하지 않았다.
ACTIVE_COMPS_FILTER = "none"  # none / keyword_mad
COMPS_FILTER_MAD_THRESHOLD = 3.5  # 이 값보다 큰 표준화 편차는 이상치로 본다(임의값)

# --- 실행 제어 -------------------------------------------------------------
# 컨테이너 안에서 백그라운드 스레드로 도는데, 그 스레드풀을 게이트웨이 엔드포인트
# (`GET /ai/jobs/{id}` 폴링 포함)와 공유한다. 상한이 없으면 가격 job이 풀을 채워서
# 폴링 자체가 굶는다. 초과 요청은 대기시키지 않고 접수 단계에서 503으로 끊는다.
MAX_CONCURRENT_JOBS = 2

WORKER_ID = "ai-inprocess"  # 노트북 워커가 아니라 컨테이너가 처리했음을 결과에 남긴다


# --- internal_clip 전용 설정 (CH020) ----------------------------------------
# `CompsSourceConfig`에 없는 필드(체크포인트 경로·코퍼스 경로·유사도 하한)라 별도 TypedDict로
# 뺐다 — 이 백엔드만 쓰는 필드로 공유 TypedDict를 어지럽히지 않는다.


class InternalClipConfig(TypedDict):
    checkpoint_path: str
    corpus_dir: str
    similarity_floor: float


INTERNAL_CLIP_CONFIG: InternalClipConfig = {
    # 커밋된 기본값은 빈 문자열(미구성 상태) — 로컬/개발 환경에서 실제 체크포인트 경로로
    # 채운다. `ClipEmbedNotReady`가 이 상태를 감지해 `CompsUnavailable`로 승격한다.
    "checkpoint_path": "",
    "corpus_dir": str(Path(__file__).resolve().parent / "data"),
    # 임의값 — MAD/키워드 필터(CH017)처럼 실측 전까지 근거 없는 계수다.
    "similarity_floor": 0.55,
}


def comps_config(key: str | None = None) -> CompsSourceConfig:
    """활성 comps 백엔드의 설정(모델 ID + 임계치)을 돌려준다."""
    resolved = key or ACTIVE_COMPS_SOURCE
    try:
        return COMPS_BACKENDS[resolved]
    except KeyError as exc:
        raise ValueError(f"등록되지 않은 comps 백엔드입니다: {resolved!r}") from exc


def retail_config(key: str | None = None) -> RetailSourceConfig:
    """활성 신상품가 백엔드의 설정(표시 정보 + 수확 상한)을 돌려준다."""
    resolved = key or ACTIVE_RETAIL_SOURCE
    try:
        return RETAIL_BACKENDS[resolved]
    except KeyError as exc:
        raise ValueError(f"등록되지 않은 신상품가 백엔드입니다: {resolved!r}") from exc
