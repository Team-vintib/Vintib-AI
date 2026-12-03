# 045 회원 홈 추천 상품을 개인화 추천 API로 교체

- **요청자 파트**: AI
- **대상 파트**: FE
- **설계**: `docs/plans/AI/CH035-personalized-rec-clip.md`
- **선행 조건**: BE 요청 `docs/requests/BE/047-personalized-recommendation.md` 3절의
  `GET /api/home/recommendations`가 구현돼야 실데이터가 나온다. 그 전에는 목업으로 화면만 먼저 만든다.

> 이 문서는 구현 수준까지 적었다. 리팩토링 기간에는 FE 담당 없이 한 사람이 구현할 수 있어서다.
> FE 규칙(`FE/CLAUDE.md`)대로 착수 전에 `docs/plans/FE/`에 계획을 남겨야 한다. 이 문서를 그 계획의
> 근거로 쓰면 된다.
>
> **응답 필드는 BE 047 3.2의 제안이다.** BE 구현 후 Swagger로 확정되기 전까지 코드에서
> `임시 view model / BE 확인 필요`로 표시한다(루트 `CLAUDE.md` 규칙).

## 배경/이유

`MemberHome`의 추천 영역은 "팔로우한 판매자의 상품"(`GET /home/following`의 `products`)을 대신
보여 주고 있다. 추천 근거 문구는 `'팔로우한 판매자의 상품'`으로 고정돼 있고, 화면에는 그 문구도 나오지
않는다. BE가 회원별 추천(의류 임베딩 기반 + 폴백)을 내려 주므로 그것으로 바꾸고 추천 근거를 카드에 보여 준다.

## 현재 코드 (main 기준)

| 위치 | 내용 |
| --- | --- |
| `src/domains/home/api/homeViewApi.ts:145-176` | `getHomeViewData`가 `/home`과 (로그인 시) `/home/following`을 부른다. following 실패는 `null`로 삼킨다 |
| `homeViewApi.ts:186-212` | `toHomeViewData`가 `followingContent.products`를 `recommendedProducts`로 매핑한다 |
| `homeViewApi.ts:94`, `323-328` | `FOLLOWING_RECOMMENDATION_REASON` 고정 문구 |
| `homeViewApi.ts:229-246` | `toHomeProductCardItem` — 카드 DTO → view model 변환(재사용 대상) |
| `src/domains/home/components/MemberHome.vue:135-153` | 추천 섹션. 제목 "팔로우한 판매자의 상품", 8건 |
| `src/domains/home/components/ProductCard.vue:82-96` | 카드 본문. 추천 근거를 표시할 자리가 없다 |
| `src/domains/home/types/homeView.types.ts:55-57` | `HomeRecommendedProductItem { recommendationReason: string }` |
| `src/domains/home/constants/homeMockData.ts:210-257` | 목업 추천 3건(근거 문구 포함) |

## 요청 내용

### 1. API 함수 — `homeViewApi.ts`

- DTO를 api 파일 안에 선언한다(기존 관례). 주석에 `임시 view model / BE 확인 필요 (BE 047 3.2)`라고 적는다.

  ```ts
  type HomeRecommendationReasonType =
    'BID' | 'PURCHASE' | 'TRYON' | 'WISH' | 'INTEREST' | 'POPULAR' | 'LATEST'

  interface HomeRecommendationItemDto {
    product: HomeProductCardResponse   // 기존 카드 DTO 그대로
    reason: {
      type: HomeRecommendationReasonType
      anchorProductId: number | null
      anchorProductName: string | null
    }
  }
  interface HomeRecommendationResponseDto { items: HomeRecommendationItemDto[] }
  ```

- `getHomeRecommendations(size = 8)`: `http.get<ApiResponse<HomeRecommendationResponseDto>>('/home/recommendations', { params: { size } })`
  - 인증이 필요하므로 `skipAuth`를 주지 않는다.
  - 결과는 기존 `unwrapApiData`로 꺼낸다.
- 각 항목은 `{ ...toHomeProductCardItem(item.product), recommendationReason: toRecommendationReason(item.reason) }`로 바꾼다.

### 2. 추천 근거 문구 — `toRecommendationReason`

| `type` | 앵커 이름 있음 | 앵커 이름 없음 |
| --- | --- | --- |
| `BID` | `입찰했던 「{이름}」와 비슷해요` | `입찰했던 상품과 비슷해요` |
| `PURCHASE` | `구매한 「{이름}」와 비슷해요` | `구매한 상품과 비슷해요` |
| `TRYON` | `시착해 본 「{이름}」와 비슷해요` | `시착해 본 상품과 비슷해요` |
| `WISH` | `찜한 「{이름}」와 비슷해요` | `찜한 상품과 비슷해요` |
| `INTEREST` | - | `관심 카테고리·브랜드 상품이에요` |
| `POPULAR` | - | `요즘 찜이 많은 상품이에요` |
| `LATEST` | - | `새로 올라온 상품이에요` |

- 앵커 이름은 20자에서 자르고 `…`을 붙인다. 넘치는 부분은 CSS 말줄임으로도 처리한다.
- 알 수 없는 `type`이 오면 빈 문자열을 반환한다. 이때 문구 줄을 숨긴다.
- 문구 상수는 `src/domains/home/constants/`에 둔다.

### 3. 데이터 흐름 — `getHomeViewData`

- 로그인 시 `recommendedProducts`를 `getHomeRecommendations()` 결과로 채운다.
  - following 호출과 같은 **best-effort**로 처리한다. 실패하면 빈 배열이고, 홈 전체는 깨지지 않는다.
  - `Promise.all`로 `/home`과 병렬 호출한다.
- `toHomeViewData`에서 `followingContent.products → recommendedProducts` 매핑을 지운다.
  `FOLLOWING_RECOMMENDATION_REASON`도 더 쓰지 않으면 지운다.
- `/home/following`의 다른 데이터(팔로우 라이브 등)를 쓰는 곳이 있으면 호출은 유지한다. 없으면 호출도 지운다.
  지우기 전에 사용처를 grep으로 확인한다.
- `VITE_HOME_API_ENABLED === 'false'`(목업)일 때는 기존 `homeMockData.recommendedProducts`를 그대로 쓴다.
  목업 근거 문구를 2절 문구 형식으로 맞춰 둔다.
- `HomePage.vue:46-57`의 `getHomeProducts`(찜 상태·등급 라벨 조회)는 `recommendedProducts`를 이미 포함하므로
  바꿀 필요가 없다. 동작만 확인한다.

### 4. 화면

- `MemberHome.vue` 추천 섹션
  - 제목: "팔로우한 판매자의 상품" → **"취향 저격 추천"**(eyebrow `Taste pick`은 유지)
  - 빈 상태 문구 "추천할 상품이 없습니다."는 유지한다. BE 폴백이 있어 정상이면 비지 않는다.
  - 카드에 `:caption="product.recommendationReason"`을 넘긴다.
- `home/components/ProductCard.vue`
  - 선택 prop `caption?: string`을 추가한다. 값이 있으면 `product-card__body` 맨 위에 한 줄로 표시한다
    (`product-card__caption`, 작은 글씨, 한 줄 말줄임).
  - 색은 기존 CSS 변수를 쓴다. HEX를 직접 쓰지 않는다(`FE/README.md`).
  - prop이 없는 다른 사용처는 지금과 똑같이 보여야 한다.

### 5. 검증

FE에는 테스트 러너가 없다. 아래로 확인한다.

- `npm run type-check`, `npm run lint`, `npm run build`
- 수동 확인
  - 로그인 홈: 8건과 근거 문구가 보인다.
  - 비로그인 홈: 추천 섹션이 없다(`GuestHome`).
  - 추천 API를 실패시키면(네트워크 차단) 홈 나머지는 정상이고 추천은 빈 상태다.
  - 목업 모드: 목업 3건이 근거 문구와 함께 보인다.
  - 찜 토글이 추천 카드에서도 동작한다.
- BE Swagger로 응답 필드가 확정되면 `임시 view model / BE 확인 필요` 주석을 걷고 `docs/APIs.md` 홈 절에
  `GET /home/recommendations`를 추가한다.

## 결정이 필요하면

- 팔로우한 판매자의 상품을 홈에서 계속 보여 줄지는 이 요청의 범위 밖이다. 원래 추천 자리를 임시로
  채운 것이라 교체로 정리했다. 별도 섹션으로 유지하려면 FE 계획에서 따로 정한다.
