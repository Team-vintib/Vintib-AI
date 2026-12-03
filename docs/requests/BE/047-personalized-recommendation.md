# 047 개인화 상품 추천(REC-001) 배치·캐시·홈 서빙 연동

- **요청자 파트**: AI
- **대상 파트**: BE
- **설계**: `docs/plans/AI/CH035-personalized-rec-clip.md`
- **선행 조건**: AI 엔드포인트 2개가 배포돼 있어야 한다(PR `[REC] 개인화 추천을 의류 임베딩 기반으로 전환`).
- **후속**: FE 요청 `docs/requests/FE/045-home-personalized-recommendation.md`는 이 문서의 3절 응답을 전제로 한다.

> 이 문서는 구현 수준까지 적었다. 리팩토링 기간에는 BE 담당 없이 한 사람이 구현할 수 있어서다.
> BE 규칙(`BE/CLAUDE.md`)대로 착수 전에 `docs/plans/BE/`에 계획을 남겨야 한다. 이 문서를 그 계획의
> 근거로 쓰면 된다. 클래스·테이블 이름은 제안이고 바꿔도 된다. **바꾸면 안 되는 것은 AI 계약(0절)과
> 실행 순서(1절)다.**

## 배경/이유

회원 홈의 추천 영역은 지금 "팔로우한 판매자의 상품"으로 대체돼 있다. AI가 유사 상품(CH034)과 같은
의류 임베딩으로 회원별 추천 후보를 계산하므로, BE가 야간 배치로 결과를 캐시하고 홈에서 서빙한다.
**홈 조회 경로는 AI를 호출하지 않는다**(CH034와 같은 원칙).

## 0. AI 계약 (확정)

둘 다 내부망 전용이다(Caddy에 `/recommend` 라우트 없음). 응답은 BE 봉투 없이 그대로 온다.
JSON 필드는 snake_case다.

### `PUT /recommend/products/candidates` — 후보 동기화

| | 내용 |
| --- | --- |
| 요청 | `{"product_ids": [1, 2, 3]}` — 1~200,000건. 빈 배열은 422 |
| 응답 200 | `{"candidates": 3, "without_embedding": 1}` |
| 의미 | 보낸 id만 추천 후보로 남긴다(전체 교체). 유사 상품 조회에도 같은 필터가 걸린다 |
| 오류 | 503 벡터 DB 장애 |

### `POST /recommend/products/personalized` — 회원 1명의 추천 후보

```jsonc
// 요청
{
  "signals": [   // 0~100건
    {"product_id": 101, "type": "BID", "occurred_at": "2026-12-01T21:00:00+09:00"}
  ],
  "exclude_product_ids": [55, 56],   // 0~500건
  "k": 60                            // 1~200
}
// 응답 200
{
  "strategy": "interaction",          // 또는 "none"(쓸 신호가 없음, items 빈 배열)
  "items": [
    {"product_id": 7, "score": 0.83, "anchor_product_id": 101, "anchor_type": "BID"}
  ],
  "signal_coverage": {"received": 12, "embedded": 9}
}
```

- `type`: `PURCHASE` / `BID` / `TRYON` / `WISH`. 같은 상품에 여러 유형이 있으면 AI가 가장 강한 것 하나만 쓴다.
- **`occurred_at`은 반드시 오프셋을 붙여 보낸다.** 오프셋이 없으면 AI는 UTC로 읽는다. BE 엔티티의
  `LocalDateTime`은 시간대가 없으므로 `atZone(ZoneId.systemDefault()).toOffsetDateTime()`으로 바꿔 보낸다.
- `items` 순서가 추천 순위다. `score`는 참고용이다.
- 신호로 보낸 상품과 `exclude_product_ids`는 결과에 나오지 않는다. 후보 동기화에서 빠진 상품도 나오지 않는다.
- 오류: 422 요청 검증 실패, 503 벡터 DB 장애.

## 1. AiClient 확장

`global/client/AiClient.java`에 메서드를 더한다. 기존 메서드처럼 `RestClientException`은 그대로 던지고,
호출하는 쪽이 잡는다.

| 메서드 | 호출 |
| --- | --- |
| `syncRecommendCandidates(List<Long> productIds)` → `RecommendCandidateSyncResponse` | `PUT /recommend/products/candidates` |
| `getPersonalizedRecommendations(PersonalizedRecommendRequest)` → `PersonalizedRecommendResponse` | `POST /recommend/products/personalized` |

DTO는 `global/client/dto/`에 record로 둔다. `SimilarProductAiResponse`처럼
`@JsonIgnoreProperties(ignoreUnknown = true)`와 `@JsonProperty("snake_case")`를 쓴다.

- `RecommendCandidateSyncRequest(List<Long> productIds)` / `RecommendCandidateSyncResponse(int candidates, int withoutEmbedding)`
- `PersonalizedRecommendRequest(List<Signal> signals, List<Long> excludeProductIds, int k)`
  - 중첩 `Signal(Long productId, String type, OffsetDateTime occurredAt)`
- `PersonalizedRecommendResponse(String strategy, List<Item> items, SignalCoverage signalCoverage)`
  - 중첩 `Item(Long productId, Double score, Long anchorProductId, String anchorType)`
  - 중첩 `SignalCoverage(int received, int embedded)`

읽기 타임아웃은 공용 5초(`ai.read-timeout`)로 충분하다. 개인화 호출 한 번은 최대 4번의 벡터 검색이다.

## 2. 야간 배치

### 2.1 실행 순서 — 한 스케줄러로 묶는다

지금 `SimilarProductCacheScheduler`가 03:00에 혼자 돈다. 순서를 보장하려면 cron을 하나로 모은다.

1. 새 `RecommendationNightlyJob`(`@Component`, `@Scheduled(cron = "0 0 3 * * *")`)을 만든다.
2. 기존 `SimilarProductCacheScheduler`의 `@Scheduled`를 떼고 public 메서드(예: `refreshAll()`)로 남긴다.
3. 새 잡이 다음 순서로 부른다. 앞 단계가 실패해도 다음 단계는 진행한다(각 단계를 try/catch로 감싸 로그만 남김).
   1. 후보 동기화(2.2)
   2. 유사 상품 캐시 — 기존 `refreshAll()`
   3. 개인화 캐시(2.3)

다중 인스턴스 방지(ShedLock)는 없다. 지금처럼 backend 1대를 전제로 한다.

### 2.2 후보 동기화

- 대상 id: 기존 `ProductRepository.findIdsBySaleStatusIn(ELIGIBLE_STATUSES)`
  (ON_SALE, AUCTION_SCHEDULED, AUCTION_IN_PROGRESS, 삭제 제외 — 유사 상품 배치와 같다).
- 0건이면 호출하지 않는다(AI가 422를 준다).
- 응답의 `candidates`, `without_embedding`을 info 로그로 남긴다. `without_embedding`이 크면 임베딩 백필
  (`AI/scripts/backfill_garment_embeddings.py`)이 필요하다는 신호다.

### 2.3 개인화 캐시

새 패키지 `com.ssafy.backend.recommend`(entity / repository / service)에 둔다. 신호가 주문·입찰·시착·찜
네 도메인에 걸쳐 있어서 `product`보다 별도 도메인이 맞다. 패키지를 추가하면 `BE/README.md` 디렉터리 절도
고친다.

**대상 회원**: 최근 90일 안에 아래 신호가 하나라도 있는 회원의 합집합(`Set<Long>`).

**회원별 신호 수집** — 유형별로 최근 100건씩 가져와 합치고, `occurred_at` 내림차순으로 100건을 자른다.

| `type` | 원천 | 조건 | `occurred_at` |
| --- | --- | --- | --- |
| `PURCHASE` | `orders.buyer_id = 회원` → `product_id` | `status NOT IN (CANCELED, REFUNDED)` | `orders.created_at` |
| `BID` | `bid.bidder_id = 회원` → `auction.product_id` | `auction.winner_id IS NULL OR auction.winner_id <> 회원`. 상품별 최신 입찰 1건 | 그 입찰의 `created_at` |
| `TRYON` | `tryon_result.member_id = 회원` → `product_id` | `deleted_at IS NULL AND status = SUCCESS`. 상품별 최신 1건 | `created_at` |
| `WISH` | `wish.member_id = 회원` → `product_id` | - | `created_at` |

- 낙찰받은 경매는 주문이 생기므로 `PURCHASE`로 잡힌다. `BID`는 "원했지만 못 가진 것"만 남긴다.
- `TryOnResult`에는 `@SQLRestriction`이 없으므로 `deleted_at` 조건을 직접 건다.
- JPQL 예(입찰):
  `select a.productId, max(b.createdAt) from Bid b join b.auction a where b.bidder.id = :memberId
  and (a.winnerId is null or a.winnerId <> :memberId) group by a.productId order by max(b.createdAt) desc`

**제외 목록** (`exclude_product_ids`, 최대 500건)

1. 본인이 판매자인 노출 상품 id(`seller.id = 회원 AND sale_status IN ELIGIBLE_STATUSES`)
2. 신호 100건에 들지 못한 찜 상품 id(찜한 상품은 다시 추천하지 않기로 했다)
3. 합쳐서 500건을 넘으면 1을 먼저 채우고 2를 자른다.

**호출과 저장** — 회원 1명 = 트랜잭션 1개(유사 상품 캐시와 같은 방식).

1. `k = 60`으로 호출한다.
2. 호출이 예외로 끝나면 그 회원의 기존 캐시를 그대로 두고 warn 로그만 남긴다. 다음 배치에서 다시 계산한다.
3. 성공하면 `deleteByMemberId` 후 `items`를 순위대로 `saveAll`한다. `strategy = "none"`이면 지우기만 한다
   (홈은 폴백으로 채운다).
4. 배치 끝에 `computed_at`이 7일보다 오래된 행을 지운다. 신호가 90일 밖으로 밀려나 대상에서 빠진 회원의
   캐시가 영원히 남지 않게 하려는 것이다.
5. 시작·종료 로그에 대상 수·성공 수·`none` 수·실패 수를 남긴다.

### 2.4 캐시 테이블 `personalized_recommendation`

`SimilarProductCandidate`와 같은 형태(관계 없이 `Long` 컬럼, `@Builder` 생성자, setter 없음).

| 컬럼 | 타입 | 비고 |
| --- | --- | --- |
| `id` | BIGINT IDENTITY | PK |
| `member_id` | BIGINT NOT NULL | |
| `product_id` | BIGINT NOT NULL | 추천 상품 |
| `score` | DOUBLE PRECISION NOT NULL | |
| `rank` | INTEGER NOT NULL | 0부터 |
| `anchor_product_id` | BIGINT NULL | 추천 근거 상품 |
| `anchor_type` | VARCHAR(16) NULL | `PURCHASE`/`BID`/`TRYON`/`WISH` |
| `computed_at` | TIMESTAMP NOT NULL | |

- 인덱스: `(member_id, rank)`
- 운영은 `ddl-auto: update`라 테이블이 자동으로 생긴다. 문서 기준인 `BE/docs/db/schema.sql`과
  `data-dictionary.md`·`erd.md`·`comments.sql`에도 추가한다(`BE/docs/db/README.md` 절차).
- 리포지토리: `findByMemberIdOrderByRankAsc`, `@Modifying deleteByMemberId`, `@Modifying deleteByComputedAtBefore`.

## 3. 홈 서빙 API

### 3.1 엔드포인트

`GET /api/home/recommendations?size=8`

- 회원 전용이다. 비로그인은 401(`FollowingController`와 같은 방식, Swagger `@SecurityRequirement(bearerAuth)`).
- `size` 기본 8, 1~20. 범위 밖은 400.
- 새 `HomeRecommendationController` / `HomeRecommendationService`(`home` 패키지,
  `@Transactional(readOnly = true)`). **AI를 호출하지 않는다.**

### 3.2 응답

```jsonc
// ApiResponse<HomeRecommendationResponse>
{
  "success": true,
  "data": {
    "items": [
      {
        "product": { /* 기존 ProductCardResponse 그대로 */ },
        "reason": {
          "type": "BID",                 // BID | PURCHASE | TRYON | WISH | INTEREST | POPULAR | LATEST
          "anchorProductId": 101,        // 개인화 근거일 때만. 그 외 null
          "anchorProductName": "리바이스 501 데님"   // 앵커 상품 제목. 삭제됐으면 null
        }
      }
    ]
  }
}
```

- 카드는 기존 `ProductCardResponse`를 감싸기만 한다. FE가 기존 카드 변환 코드를 그대로 쓴다.
- 카드 조립은 기존 `ProductCardAssembler.toCards(products, memberId)`를 쓴다. 넘긴 순서가 유지되어야 한다.

### 3.3 채우는 순서

1. **개인화 캐시**: `findByMemberIdOrderByRankAsc`로 읽는다(최대 60건).
   - 상품을 한 번에 로드한다(`@SQLRestriction` 때문에 삭제 상품은 자동으로 빠진다).
   - 판매상태가 `ELIGIBLE_STATUSES`가 아니면 버린다. 배치 이후 팔린 상품을 거르기 위해서다.
   - 본인 상품과 찜한 상품을 버린다.
   - **판매자당 2건**까지만 담는다.
   - `reason.type`은 캐시의 `anchor_type`이다. `anchorProductName`은 앵커 상품 제목을 한 번에 로드해 채운다.
2. **관심사(INTEREST)**: 모자라면 온보딩 관심사로 채운다.
   - 관심 카테고리(`member_interest_category`)와 그 하위 카테고리 전체(`HomeService.collectDescendantIds`와
     같은 방식)에 속한 상품
   - 또는 관심 브랜드(`member_interest_brand → brand.name`)와 `product.brand`가 대소문자 무시 완전 일치하는 상품
   - 둘 다 `ON_SALE`만, 최신순이다.
3. **인기(POPULAR)**: 최근 30일 찜 수가 많은 `ON_SALE` 상품이다. 새 쿼리가 필요하다.
   - 예: `select w.product.id, count(w) from Wish w where w.createdAt >= :since and w.product.saleStatus = 'ON_SALE'
     group by w.product.id order by count(w) desc`
   - `view_count`는 엔티티에 없어 쓸 수 없다.
4. **최신(LATEST)**: 그래도 모자라면 최신 `ON_SALE`(기존 `findBySaleStatusOrderByCreatedAtDesc`)으로 채운다.

2~4단계에서도 본인 상품·찜한 상품·이미 담은 상품을 빼고, 판매자당 2건 상한을 지킨다. 정상이면 빈 목록이
나가지 않는다.

## 4. 테스트 (BE 관례: Mockito 단위 테스트, 한글 메서드명)

- 배치
  - 유형별 신호가 합쳐지고 100건으로 잘린다.
  - `occurred_at`에 오프셋이 붙는다.
  - 낙찰받은 경매는 `BID`가 되지 않는다.
  - 제외 목록이 500건을 넘지 않는다.
  - AI 예외 시 기존 캐시가 유지된다.
  - `none`이면 캐시가 지워진다.
  - 실행 순서: 후보 동기화가 실패해도 유사 상품·개인화가 돈다.
- 서빙
  - 팔린·삭제된·본인·찜한 상품이 빠진다.
  - 판매자당 2건 상한이 지켜진다.
  - 폴백이 INTEREST → POPULAR → LATEST 순으로 채운다.
  - 앵커가 삭제되면 `anchorProductName`이 null이다.
- 컨트롤러(`@WebMvcTest`): 비로그인 401, `size` 검증 400, 응답 형태
- 검증: `/verify`(CI `be-test`와 같은 절차)

## 5. (선택, 후순위) 행동 직후 갱신

야간 배치만으로는 당일 찜·입찰·구매가 다음 날에야 반영된다. 1~4절이 안정된 뒤에 검토한다.

- 찜·입찰·주문·시착 성공 커밋 후 `RecommendationRefreshRequested(memberId)` 이벤트를 발행한다.
- `@Async` 리스너가 회원별 60초 디바운스 뒤 2.3의 회원 1명 계산을 다시 돈다.
- 홈 조회 경로는 여전히 캐시만 읽는다.

## 관련 요청

- 상품 삭제 시 AI 임베딩 삭제 호출(`DELETE /recommend/products/{id}/embedding`)은 별도 요청
  `docs/requests/BE/049`의 5번이다. AI 쪽 엔드포인트는 `docs/plans/AI/CH038`에서 만든다.
  이 문서의 서빙은 삭제 상품을 이미 거르므로 그 작업과 무관하게 먼저 진행할 수 있다.
