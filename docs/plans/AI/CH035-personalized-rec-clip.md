# CH035 개인화 상품 추천 실데이터 전환 (REC-001)

> 상태: **승인됨 (2026-12-02)** — 1단계 구현 진행. 아래 "미결정 사항" 중 AI 쪽 결정(1~3)은
> 권고안대로 확정했고, BE 동의가 필요한 부분은 `docs/requests/BE/047`로 넘겼다.
> **요청 문서 BE 047·FE 045는 반영이 끝나 삭제했다(2026-12-05).** 구현 기록은 `docs/plans/BE/CH004-home-recommend.md`(develop-BE),
> `docs/plans/FE/CH003-home-recommend.md`(develop-FE)에 있다. 아래 본문의 두 경로는 당시 기록이다.
> 이 문서는 `002-personalized-recommendation-mvp.md`의 일부 결정을 뒤집는다. 뒤집는 항목은
> 아래 "002 대비 변경" 표에 모았다. 002의 나머지(목업 우선으로 파이프라인을 먼저 굴린다는
> 방침)는 이번 라운드로 종료된다.

## 배경/목표

개인화 추천(`app/recommend/personalize/`)은 지금 전부 목업이다. 목업 카탈로그 18건, 32차원
난수 벡터, `MockSignalProvider`로 돌고, BE `AiClient`는 이 API를 호출하지 않으며, 회원 홈의
`recommendedProducts`는 "팔로우한 판매자의 상품"으로 대체돼 있다.

반면 유사 상품(CH034)은 FashionCLIP 512차원 임베딩이 품질검수 때마다 `product_garment_embedding`
(pgvector)에 쌓이는 실데이터 경로다. 이번 작업은 **개인화를 그 임베딩 위로 옮겨** 목업을 걷어내고,
회원 홈에 실제 취향 추천을 낼 수 있는 AI 계약을 만든다.

## 확인한 사실 (설계 근거)

| 사실 | 위치 | 설계에 주는 영향 |
| --- | --- | --- |
| 002가 전제한 kanana 텍스트 임베딩 캐시(`item_vectors.npy`)는 만들어진 적이 없다 | `personalize/catalog.py`는 목업 벡터만 생성 | 텍스트 임베딩 경로를 기다릴 이유가 없다 |
| 실제로 쌓이는 상품 벡터는 `product_garment_embedding`뿐이다 | `personalize/embedding_store.py`, `gateway/router.py::_ingest_quality_embedding_result` | 개인화 벡터 공간을 이것으로 통일 |
| AI는 상품 메타(판매상태·판매자·가격·조회수)를 갖고 있지 않다. 임베딩 테이블에는 `product_id`, `category`(BE categoryId)만 있다 | `embedding_store.ProductGarmentEmbedding` | 메타 기반 필터·폴백은 BE 몫 |
| `product.brand`는 자유 텍스트이고 `member_interest_brand`는 `brand` 마스터 FK다 | `BE/docs/db/schema.sql` | 002의 `brand_id` 필터는 성립하지 않는다 |
| 조회 로그 테이블이 없다. `product.view_count` 누적값만 있다 | 같은 파일 | 조회·클릭 신호는 이번 범위 밖 |
| 쓸 수 있는 행동 신호: `orders`, `bid`→`auction.product_id`, `tryon_result`, `wish` (전부 `created_at` 보유) | 같은 파일 | 가중치·시간 감쇠 설계 가능 |
| CH034가 "서빙 경로는 AI를 호출하지 않는다(배치 + BE 캐시)"를 확정했다 | `CH034-similar-product-recommendation-integration.md` v2 | 홈 추천도 같은 원칙 |
| `/recommend/*`는 Caddy에 라우트가 없어 외부에 노출되지 않는다 | `infra/caddy/Caddyfile` | 상태 변경 엔드포인트를 둬도 내부망 전용 |
| 브랜드 유사도 그래프 아티팩트는 한 번도 생성된 적이 없다(503) | `AI/docs/recommendation-advancement-strategy.md` §2.1 | 브랜드 그래프 연계는 이번 범위 밖 |
| BE·FE에 `GET /recommend/products`(목업) 호출부가 없다 | `BE/src`, `FE/src` grep | 목업 엔드포인트 제거에 파급 없음 |

## 002 대비 변경

| 항목 | 002 | CH035 | 이유 |
| --- | --- | --- | --- |
| 아이템 벡터 | kanana 텍스트 임베딩 캐시 | **의류 CLIP 임베딩(pgvector)** | 실데이터가 이미 있다. 빈티지는 제목보다 생김새가 취향을 좌우한다 |
| 신호 조달 | 옵션 A (AI가 BE에 조회) | **옵션 B (BE가 요청 바디로 push)** | AI 무상태. 배치 호출과 맞고 `user_id`를 AI가 알 필요가 없다 |
| 호출 시점 | 요청 시점 온라인 | **BE 배치 + BE 캐시** | CH034 v2 원칙. AI 장애가 홈에 영향 없음 |
| 응답 | 카드 메타 포함 | **`product_id` + 점수 + 추천 근거 앵커** | AI에 메타 소스가 없다. 유사 상품과 같은 계약 |
| T0 인기순 / T1 온보딩 | AI가 계산 | **BE SQL 폴백** | 둘 다 메타데이터 질의다. AI가 더할 것이 없다 |
| 취향 표현 | 상호작용 평균 벡터 1개 | **가중·감쇠를 건 다중 관심사 앵커** | 아래 "랭킹 설계" |

## 책임 분리

```
BE 배치(야간)                              AI (무상태, 벡터 연산만)
 1) 노출 가능 상품 id 전체 ─────PUT────▶  후보 플래그 동기화
 2) 회원별 신호 수집
    (구매·입찰·시착·찜, 최근 N건) ──POST──▶  임베딩 조회 → 관심사 앵커 → 앵커별 최근접 → 병합
                                  ◀──────  [{product_id, score, anchor_product_id, anchor_type}]
 3) 회원별 캐시 테이블 upsert

BE 서빙(홈)  ※ AI 호출 없음
 캐시 읽기 → 실시간 판매상태·본인상품 필터 → 판매자당 상한
   → 부족하면 폴백: 온보딩 관심(카테고리·브랜드) SQL → 최근 인기
```

- AI는 "이 신호를 가진 사람과 벡터 공간에서 가까운 상품"만 답한다.
- 판매상태, 본인 상품 제외, 판매자 다양성, 폴백, 카드 메타는 BE가 맡는다.

## AI API 계약 (안)

### 1) `POST /recommend/products/personalized`

요청

```jsonc
{
  "signals": [                       // 0~100건. BE가 최근순으로 잘라 보낸다
    {"product_id": 101, "type": "BID", "occurred_at": "2026-12-01T12:00:00Z"}
  ],
  "exclude_product_ids": [55, 56],   // 0~500건. 본인 상품·구매·찜 등 (신호 상품은 AI가 자동 제외)
  "k": 60                            // 1~200. 서빙 시 필터로 줄어들 것을 감안한 여유분
}
```

- `type`: `PURCHASE`(구매·낙찰) / `BID`(입찰했으나 낙찰받지 못함) / `TRYON` / `WISH`
- 회원 식별자는 받지 않는다.

응답 (항상 200, 벡터 DB 장애만 503)

```jsonc
{
  "strategy": "interaction",         // 신호 중 임베딩이 하나도 없으면 "none" + items: []
  "items": [
    {"product_id": 7, "score": 0.83, "anchor_product_id": 101, "anchor_type": "BID"}
  ],
  "signal_coverage": {"received": 12, "embedded": 9}
}
```

- `items` 순서가 곧 추천 순위다. `score`는 코사인 유사도이고 참고용이다(순위는 관심사 간 배분으로 정해진다).
- `anchor_*`는 "입찰했던 ○○와 비슷한 상품" 같은 추천 근거 문구용이다.
- `strategy: "none"`은 에러가 아니다. BE가 폴백으로 처리한다.

### 2) `PUT /recommend/products/candidates`

요청 `{"product_ids": [...]}` (노출 가능 상품 전체, 빈 배열은 422) → 응답 `{"candidates": n, "without_embedding": m}`

- 보낸 id는 후보로, 나머지는 비후보로 표시한다(전체 교체).
- `without_embedding`은 노출 상품 중 임베딩이 없는 건수다. 백필 필요량을 운영에서 볼 수 있다.

**이 엔드포인트가 필요한 이유.** 재고가 1점뿐인 거래라 팔린 상품은 계속 늘기만 한다. 임베딩
테이블에는 판매상태가 없으므로, 그대로 두면 시간이 갈수록 최근접 결과 대부분이 팔린 상품이 되고
`k`를 아무리 늘려도 서빙 필터 뒤에 남는 것이 없다. 벡터 검색 단계에서 걸러야 한다.

- 후보 목록은 임베딩 테이블의 컬럼이 아니라 **별도 테이블**(`product_recommend_candidate`)에 둔다.
  기존 테이블을 바꾸면 운영 DB에 마이그레이션을 돌리기 전까지 가격 책정·백필의 기존 조회까지 깨진다.
  별도 테이블이면 기존 경로는 그대로이고, 새 경로만 첫 사용 시 테이블을 만든다(`IF NOT EXISTS`).
- 한 번도 동기화되지 않았으면(테이블이 비어 있으면) 전체를 후보로 취급한다. 동기화 전에는 지금과 동작이 같다.
- 동기화 이후에는 목록에 있는 상품만 후보다. 품질검수 직후의 `DRAFT` 상품이 다음 동기화 전에 새어 나가지 않는다.
- BE의 실시간 필터가 여전히 기준이다. 이 플래그는 수율을 높이는 힌트일 뿐이다.
- 유사 상품 조회(`similar/service.py`)에도 같은 필터를 켠다. 유사 상품 배치도 같은 문제를 갖고 있다.
- 단, `find_similar()` 자체의 기본 동작은 바꾸지 않는다(필터는 선택 인자). 가격 책정의 내부 시세
  비교(`app/pricing/comps.py`)가 같은 함수로 **팔린 상품**을 찾기 때문이다.

## 랭킹 설계

1. **신호 가중치** `w = 유형 가중치 × 0.5^(경과일 / 30)`

   | 유형 | 초기값 | 근거 |
   | --- | --- | --- |
   | `BID` | 1.0 | 돈을 걸 만큼 원했지만 얻지 못한 수요. 비슷한 상품이 가장 직접적인 답이다 |
   | `PURCHASE` | 0.8 | 취향은 확실하지만 이미 충족됐다 |
   | `TRYON` | 0.6 | 탐색 의도가 뚜렷하다 |
   | `WISH` | 0.5 | 가장 흔하고 가벼운 신호 |

   같은 상품에 신호가 여러 개면 가장 큰 값 하나만 쓴다.

2. **다중 관심사.** 데님과 원피스를 함께 좋아하는 사람의 평균 벡터는 어느 쪽도 가리키지 않는다.
   가중치 큰 신호부터 차례로, 기존 묶음의 중심과 코사인이 임계값(초기 0.70) 이상이면 합치고 아니면
   새 묶음을 만든다. 가중치 합이 큰 묶음 최대 4개만 남긴다. 묶음 벡터는 가중 평균 후 L2 정규화.

3. **검색.** 묶음마다 pgvector 최근접 `k`건. 후보 플래그가 꺼진 상품, 신호 상품, `exclude_product_ids` 제외.
   코사인이 하한(초기 0.55) 미만인 결과는 버린다. 재고가 적을 때 억지로 `k`개를 채우지 않기 위해서다.

4. **병합.** 묶음 가중치 비율대로 자리를 배분하고(묶음당 최소 1), 상위부터 관심사가 섞이도록
   번갈아 배치한다. 여러 묶음에 걸린 상품은 코사인이 가장 높은 묶음에 넣는다.

5. **앵커.** 각 추천 상품에, 속한 묶음 안에서 가장 가까운 신호 상품을 `anchor_product_id`로 단다.

가중치·반감기·임계값·하한은 전부 한 파일의 상수로 두고, 2단계 평가로 조정한다. 지금 값은 근거가
정성적인 초기값이다.

## 작업 내용 (AI)

- `personalize/schemas.py`: 위 요청/응답 모델로 교체.
- `personalize/profile.py`(신규): 가중치·감쇠·묶음·병합. numpy만 쓰는 순수 로직.
- `personalize/service.py`: 임베딩 조회 → `profile` → 묶음별 검색 → 병합을 잇는 조율만 담당.
- `personalize/embedding_store.py`: 후보 테이블(`product_recommend_candidate`), 다건 임베딩 조회,
  벡터 기준 최근접 조회, 후보 동기화 추가. 기존 함수(`save_garment_embedding`, `fetch_garment_embedding`,
  `find_similar` 기본 동작)는 바꾸지 않는다.
- `personalize/router.py`: 엔드포인트 2개. 기존 `GET /recommend/products`는 제거.
- 삭제: `personalize/catalog.py`, `personalize/signals.py`, `personalize/data/mock_catalog.json`.
- 유지: `pipeline/embed_catalog.py`. `recommendation-advancement-strategy.md` §5.5가 `embed_texts()`를
  브랜드 그래프에서 재사용할 계획이다.
- 서빙 의존성 추가 없음(numpy, SQLAlchemy, pgvector는 이미 `requirements.txt`에 있다).
- 테스트: `profile.py`는 합성 벡터로 CI에서 그대로 검증한다(가중치 순서, 감쇠, 묶음 분리, 배분,
  하한, 제외, 앵커). 서비스·라우터는 저장소를 가짜로 갈아끼운다. pgvector 질의는 SQLite로 검증할 수
  없으므로 로컬 `postgres-vector`가 떠 있을 때만 도는 테스트로 분리한다(없으면 skip).
- 문서: `AI/docs/api-reference.md`, `AI/README.md`의 추천 절 갱신. 소스 docstring의 `설계:` 줄은 이 문서를 가리키게 한다.

## 구현 세부 (규칙 수준 — AI 세션에서 그대로 따라 만들 것)

루트 세션은 훅(`.claude/settings.json`)이 `AI/` 수정을 막는다. 구현은 `AI/`에서 연 세션에서 한다.

- **로컬 테스트 실행**: `RESULTS_DIR=<쓰기 가능한 경로> pytest -q`. 기본값 `/app/results`는 로컬에서
  만들 수 없어 `app.main` import가 실패한다. 변경 전 기준선(2026-12-02)은 1272 passed, 20 skipped.
- **`embedding_store.py`**
  - 후보 테이블 모델은 기존 `Base`에 추가한다(`product_id` PK, 동기화 시각).
  - 새 경로는 첫 사용 시 프로세스당 한 번 후보 테이블 존재를 보장한다. `init_schema()`에도 포함.
  - 후보 동기화: 한 트랜잭션에서 전체 교체, 중복 id 제거. 결과로 후보 수와 "임베딩 없는 후보 수"를 돌려준다.
  - 다건 임베딩 조회: `product_id → 벡터` 매핑. 없는 id는 빠진다.
  - 벡터 최근접 조회: 입력 벡터, `k`, 제외 id, 코사인 하한을 받는다. 후보 필터는 항상 적용.
    앵커 계산에 쓰도록 결과 행의 벡터도 함께 돌려준다.
  - 후보 필터의 의미: "후보 테이블이 비어 있거나, 그 상품이 후보 테이블에 있다".
  - `find_similar()`에는 후보 필터를 켜는 선택 인자만 추가한다(기본 꺼짐).
  - id 목록이 수만 건일 수 있는 곳은 바인드 파라미터 한도(65,535개)를 넘지 않게 처리한다.
- **`profile.py`**
  - 상수: 유형 가중치, 반감기 30일, 묶음 임계값 0.70, 묶음 최대 4개, 코사인 하한 0.55.
  - 기준 시각은 주입할 수 있게 한다(테스트 재현성). 미래 시각 신호는 경과 0일로 본다.
  - 자리 배분은 최대 잔여 방식, 묶음당 최소 1. 동점은 `product_id` 오름차순으로 결정적으로 정렬.
- **`service.py`**: 저장소 함수를 주입받는다(테스트에서 가짜로 교체). 벡터 DB 예외는 라우터가 503으로 바꾼다.
- **`schemas.py`**: `signals` ≤ 100, `exclude_product_ids` ≤ 500, `k` 1~200, 후보 동기화 1~200,000건.
  `occurred_at`에 시간대가 없으면 UTC로 본다.
- **`similar/service.py`**: 후보 필터를 켠다. `similar/schemas.py` docstring의 "catalog.py가 아직 목업" 문구도 고친다.
- **테스트 파일 이름**(리포 전체에서 유일해야 한다): `test_personalize_profile.py`,
  `test_personalize_service.py`(재작성), `test_personalize_router.py`, `test_embedding_store_candidates.py`.
  후보 동기화·다건 조회는 인메모리 SQLite로 검증할 수 있는지 먼저 확인한다(`Vector` 컬럼이 SQLite에서
  생성·왕복되는지). 코사인 연산자(`<=>`)를 쓰는 최근접 조회는 SQLite로 불가능하므로 로컬
  `postgres-vector` 전용 테스트로 분리하고 접속 실패 시 skip한다.
- **건드리지 않는 것**: `test_embed_catalog.py`(목업 카탈로그에 의존하지 않음), `app/pricing/comps.py`,
  `scripts/backfill_garment_embeddings.py`, `scripts/export_similar_product_samples.py`.

## 다른 파트에 요청할 내용 (승인 후 요청 문서로 작성)

**BE** → `docs/requests/BE/047-personalized-recommendation.md`

- 야간 배치: 후보 동기화 → (기존) 유사 상품 캐시 → 회원별 개인화 캐시 순서. 대상은 최근 90일 내 신호가 있는 회원.
- 신호 수집 규칙: `orders`(취소·환불 제외) → `PURCHASE`, 낙찰받지 못한 `bid` → `BID`,
  `tryon_result`(삭제 제외) → `TRYON`, `wish` → `WISH`. 최근 100건.
- 캐시 테이블(회원·상품·점수·순위·앵커·계산시각)과 서빙 API(가칭 `GET /api/home/recommendations`, 인증 필요).
- 서빙 규칙: 실시간 판매상태·본인 상품 필터, 판매자당 상한, 폴백(온보딩 관심 → 최근 인기), 추천 근거 필드.
- 선택: 찜·입찰·구매 직후 해당 회원만 비동기로 다시 계산(야간 배치만으로는 당일 행동이 반영되지 않는다).

**FE** → `docs/requests/FE/045-home-personalized-recommendation.md`

- `MemberHome`의 `recommendedProducts`를 새 API로 교체하고 `recommendationReason`을 응답의 근거 필드로 채운다.

> **2026-12-03 상세화.** 리팩토링 기간에는 BE·FE 담당 없이 한 사람이 구현할 수 있다. 그래서 047(BE)과
> 045(FE)를 구현 수준으로 다시 썼다. main 코드를 조사해 클래스·쿼리·테이블·화면 위치까지 적었다.
> 047 3.2의 홈 응답 형태는 BE 재량에서 **제안**으로 바뀌었고, FE 045는 그 형태를 전제로 `임시 view model`로 표시한다.

## 구현 목록

### 1단계 — 실데이터 전환 (이번 승인 대상)

- [x] `docs/requests/BE/047-personalized-recommendation.md` 작성
- [x] `embedding_store.py`: 후보 테이블, 다건 조회, 벡터 최근접, 후보 동기화
- [x] `find_similar()`에 후보 필터 선택 인자 추가, 유사 상품 서비스만 켬(가격 책정 호출부는 그대로) + 테스트 갱신
- [x] `profile.py`: 가중치·감쇠·묶음·병합·앵커
- [x] `schemas.py` / `service.py` / `router.py` 교체, `GET /recommend/products` 제거
- [x] 목업 삭제(`catalog.py`, `signals.py`, `mock_catalog.json`) + `test_personalize_service.py` 재작성
- [x] 테스트: `test_personalize_profile.py`(순수 로직), 서비스·라우터(가짜 저장소), pgvector 질의(로컬 전용, skip 가드)
- [x] `api-reference.md` / `README.md` 갱신
- [x] `ruff check .` / `black --check .` / `pytest -q` 통과 (2026-12-02: 1313 passed, 23 skipped)
- [x] pgvector 질의 테스트(`test_pg_*` 3건) 로컬 `postgres-vector`에서 실행 — 2026-12-05 3 passed
      (pgvector/pgvector:pg18, develop-AI `ee456512`). 구현 세션에서는 DB가 없어 skip됐었다

**구현 중 계획과 달라진 점 (2026-12-02)**

- `scripts/backfill_garment_embeddings.py`는 "건드리지 않는 것"이었지만 import 한 줄을 바꿨다.
  삭제하는 `catalog.py`의 `VISIBLE_SALE_STATUS`를 쓰고 있었다. 상수는 `embedding_store.py`로 옮겼다
  (후보 동기화 대상 상태와 같은 값이라 그쪽이 맞다). 동작 변화는 없다.
- `pipeline/embed_catalog.py`는 유지하되 docstring의 목업 카탈로그 경로·`catalog.py` 언급을 고쳤다.
- 자리 배분은 "묶음마다 1자리 + 남은 자리를 가중치 비율로(최대 잔여)"로 구현했다. 한 묶음이 하한
  때문에 몫을 못 채우면 남는 자리를 다른 묶음의 다음 결과로 번갈아 채운다(하한 미만으로 채우지는 않는다).
- `k`는 기본값 60을 둔다(BE 권장값과 같다). `signal_coverage.received`는 서로 다른 상품 수로 센다.

### 2단계 — 평가와 조정

> **세부 설계는 `docs/plans/AI/CH038-rec-eval-cleanup.md`로 옮겼다(2026-12-03).** CH038이 데이터(합성
> 페르소나 + 실신호), 지표(SimHit@k 등), 스윕, 채택 규칙을 정한다. 아래 체크리스트는 CH038 완료 시 함께 닫는다.

> **CH038 완료로 닫는다(2026-12-05).** 운영 임베딩을 구할 수 없어 대리 데이터(DeepFashion In-shop)로 쟀다. 결과는 CH038 "평가 결과".

- [x] `validation/REC/personalize-eval/`: 신호 로그에서 하나를 가리고 맞히는 방식으로 hit@k, 커버리지,
      목록 내 다양성 측정. 단일 평균 벡터를 기준선으로 비교(모듈 이름은 다른 스파이크 폴더와 겹치지 않게)
- [x] 측정 결과로 가중치·반감기·묶음 임계값·코사인 하한 조정 — **조정 없음.** 채택 규칙을 통과한 조합이 없어 상수를 유지한다.
      반감기·유형 가중치는 실데이터 신호가, 코사인 하한은 운영 임베딩이 있어야 판정할 수 있다(CH038 2.10)
- [x] 한 목록 안에 거의 같은 상품이 몰리면 MMR 재정렬 추가 — **넣지 않는다.** 근접중복률이 최대 0.07%다(기준 10%)

### 3단계 — 후속 (각각 별도 승인 후 이 문서에 추가)

- [ ] 라이브 추천: 편성 상품 임베딩과 관심사 앵커로 방송 점수 산정(REC-001의 "라이브 추천")
- [ ] 온보딩 관심 카테고리의 임베딩 중심점을 낮은 가중치 앵커로 추가(신호가 적은 회원 보강)
- [ ] 패찰·찜 상품 판매 시 대체 상품 알림(BE, 기존 유사 상품 캐시 재사용)
- [ ] 사이즈 적합도(`member_body_profile` × `product.measurements`)
- [ ] 행동 직후 갱신(BE): 찜·입찰·주문·시착 성공 뒤 회원 1명의 추천 캐시를 다시 계산한다(회원별 60초 디바운스).
      지금은 야간 배치라 당일 행동이 다음 날 반영된다. 홈 조회는 계속 캐시만 읽는다(삭제한 BE 요청 047의 5절)
- [ ] 운영 임베딩·실데이터 신호 확보 후 평가 재실행(CH038 3단계 범위)

## 범위 밖

- 브랜드 유사도 그래프와의 연계. 아티팩트가 생성된 적이 없어 연결할 대상이 없다.
- 조회·클릭 신호. 로그 테이블이 없다.
- 협업 필터링. 상품이 팔리면 사라져 상품 간 공동 구매 데이터가 쌓이지 않는다.
- BE·FE 코드 수정. 요청 문서로만 전달한다.

## 확인이 필요한 미결정 사항

1. ~~신호 push + 배치 캐시 방식~~ → **확정**(2026-12-02 사용자 승인). BE 동의는 `docs/requests/BE/047`에서 확인.
2. ~~후보 동기화 엔드포인트~~ → **둔다**(확정). BE가 호출하지 않아도 지금과 동작이 같으므로 AI 쪽은 선반영한다.
3. ~~찜한 상품을 추천에서 뺄지~~ → **뺀다**(확정).
4. **평가용 데이터.** 운영 DB의 신호 로그가 평가할 만큼 있는지 모른다. 부족하면 2단계는 합성
   페르소나 기반 정성 점검으로 대체한다.
5. **임베딩 커버리지.** 워커가 꺼져 있던 시점에 등록된 상품은 임베딩이 없어 신호로도 후보로도 쓰이지
   않는다. `backfill_garment_embeddings.py` 주기 실행이 전제다(CH034와 동일).
6. **Jira 티켓.** `S15P11A108-199`(추천 알고리즘 고도화) 후속으로 볼지 새 티켓을 팔지.
