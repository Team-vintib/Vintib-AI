# CH003 회원 홈 추천 영역을 개인화 추천으로 교체 (REC-001)

> 상태: 1단계 **완료**(#13). 2단계는 BE 실제 코드에 맞춰 고쳐 **승인됨 (2026-12-04)**("2단계 착수 전 확인한 사실"·결정 8·9).
> 에픽 `[REC] 추천`(`S15P11A108-206`). Jira 작업: 1단계 `S15P11A108-611`, 2단계 `S15P11A108-613`.
> 근거 명세: `docs/requests/FE/045-home-personalized-recommendation.md`(구현 수준).
> BE 짝: `docs/plans/BE/CH004-home-recommend.md` 2단계(`GET /api/home/recommendations`).
> 리팩토링 기간에는 FE 담당 없이 한 사람이 구현한다(045 머리말). 구현은 `FE/` 폴더에서 연 세션에서 한다
> (루트 세션은 훅이 `FE/` 수정을 막는다). `FE/CLAUDE.md` 규칙을 따른다.
> 번호: develop-FE에는 `CH002`가 없지만 main에 `CH002-worker-off-banner.md`가 있어 `CH003`을 쓴다.

## 배경/목표

`MemberHome`의 추천 영역은 "팔로우한 판매자의 상품"을 대신 보여 주고 있다. BE가 회원별 추천(의류 임베딩 기반
+ 관심사·인기·최신 폴백)과 추천 근거를 내려 주면 그것으로 바꾼다. 추천 근거는 섹션 머리말에 한 번 보여 주고,
카드에는 머리말과 다른 구체적인 근거만 붙인다("UX 결정" 절).

## 확인한 사실 (origin/develop-FE, 2026-12-04)

| # | 045의 가정 | 실제 | 반영 |
| --- | --- | --- | --- |
| 1 | 홈 관련 파일·함수(`homeViewApi.ts`의 `getHomeViewData`·`toHomeViewData`·`toHomeProductCardItem`·`FOLLOWING_RECOMMENDATION_REASON`, `MemberHome.vue`, `ProductCard.vue`, `homeView.types.ts`, `homeMockData.ts`) | 모두 있음. 줄 번호만 조금 다름 | - |
| 2 | `/home`과 `/home/following`을 `Promise.all`로 병렬 호출 | 지금은 **순차** 호출(`await` 두 번) | 병렬화는 이번 변경으로 새로 하는 일이다 |
| 3 | `/home/following` 호출을 지울 수도 있음 | `followedSellers`(팔로우 판매자 목록)가 그 응답을 쓴다 | **호출은 유지**하고 상품→추천 매핑만 지운다 |
| 4 | `ProductCard.vue`에 근거 표시 자리 없음 | 맞음. prop에 `caption` 없음 | 선택 prop 추가 |
| 5 | 구현 여부 | `getHomeRecommendations`·`/home/recommendations` 없음 | - |
| 6 | 기준 브랜치 | **main에만 있는 FE 커밋이 31개**(예: `AppWorkerOffNotice.vue`, `DefaultLayout` 변경). develop-FE에만 있는 커밋은 0 | 착수 전에 `[SYNC] main → develop-FE` PR로 맞춘다 |
| 7 | 섹션 머리말과 배치 | `HomeSection.vue`는 eyebrow·제목만 받고 부제 자리가 없다. 추천 섹션은 다른 섹션과 같은 4열 격자(`.product-grid`)를 쓴다 | `HomeSection`에 선택 prop `subtitle` 추가, 추천 섹션만 가로 선반으로 바꾼다 |
| 8 | 추천 view model | `HomeRecommendedProductItem`은 `recommendationReason: string`만 가진다 | 대표 근거를 고르려면 근거 유형과 앵커가 필요하다. 필드를 추가한다 |

## 2단계 착수 전 확인한 사실 (origin/develop-BE·develop-FE, 2026-12-04)

BE CH004 2단계는 #11(`7afaaf2c`)로 develop-BE에 병합됐다. 1단계는 #13(`fb988c78`)으로 develop-FE에 병합됐고,
작업 브랜치는 그 커밋까지 fast-forward했다.

| # | 계획(2단계)의 가정 | 실제 | 반영 |
| --- | --- | --- | --- |
| 1 | 응답 항목에 근거 필드가 평평하게 있음(`item.reasonType` 등) | `{ items: [{ product: ProductCardResponse, reason: { type, anchorProductId, anchorProductName } }] }`. 근거는 `reason` 안에 있고 필드명은 `type` | DTO를 이 모양으로 두고, view model로 바꿀 때 `reason.type` → `reasonType`으로 옮긴다 |
| 2 | 카드 DTO | BE `ProductCardResponse`는 FE의 `HomeProductCardResponse`와 필드가 같다(`isWished`는 회원이면 값이 있음) | `toHomeProductCardItem(item.product)`를 그대로 쓴다 |
| 3 | 요청 | `GET /api/home/recommendations?size=` 인증 필요, `size` 1~20(기본 8). 비로그인 401, 범위 밖 400 | 로그인했을 때만 부른다. `size`는 8로 고정한다 |
| 4 | 필드 확정(3단계) | BE에 Swagger(`@Schema`)가 있고 develop-BE의 `docs/APIs.md`에 `GET /home/recommendations` 행이 들어갔다 | 3단계를 2단계에 합친다(결정 8). `docs/APIs.md`는 BE가 이미 고쳤으므로 FE는 손대지 않는다(main 배포·SYNC로 들어온다) |
| 5 | 찜한 상품 | BE는 찜한 상품·본인 상품·팔린 상품을 빼고, 한 판매자 상품은 2건까지 담는다 | 추천 카드에서 찜하면 다음 조회부터 빠진다. 화면 처리는 결정 9 |
| 6 | 홈 로딩 | `HomePage.vue`는 `getHomeViewData`가 끝날 때까지 페이지 전체를 막고, 그 뒤 찜 상태(`wishStore.hydrateProducts`)와 등급 라벨(`loadProductGradeLabels`)을 홈 상품 목록으로 채운다 | 추천은 별도 상태로 두고, 결과가 오면 찜 상태·등급 라벨을 추천 상품에 대해 따로 채운다 |
| 7 | 045 위치 | develop-AI에만 있다(main·develop-FE·develop-BE에는 없음) | 이 브랜치에서 지우지 않는다. "요청 문서 정리" 참고 |

## UX 결정 (2026-12-04, 045의 화면 부분을 대체)

045는 카드 8장 모두에 근거 문구를 붙인다. 이렇게 하면 신규 회원에게는 "인기 상품"이 8번 반복되고, 제목
"취향 저격 추천"과도 맞지 않는다. 근거는 구체적일 때만 클릭할 이유가 되므로 아래처럼 바꾼다.
BE 응답(047 3.2)은 그대로 쓴다. 대표 근거는 FE가 응답으로 계산한다.

### 근거를 보여 주는 자리

- 근거 유형을 둘로 나눈다. **앵커 근거**는 BID·PURCHASE·TRYON·WISH, **폴백 근거**는 INTEREST·POPULAR·LATEST다.
- **대표 근거**: 화면에 보이는 추천(최대 8건)의 앵커 근거를 `(type, anchorProductId)`로 묶어 건수가 가장 많은 묶음을
  고른다. 건수가 같으면 응답에서 먼저 나온 묶음이다. 앵커 근거가 하나도 없으면 대표 근거는 없다.
- **섹션 부제**: 대표 근거를 문장으로 한 번 쓴다(문구 표 참고).
- **카드 한 줄(`caption`)**: 앵커 근거이면서 대표 근거와 다른 묶음일 때만 붙인다. 대표 근거와 같은 카드, 폴백 근거
  카드, 모르는 type의 카드에는 붙이지 않는다.

### 제목과 문구

| 상황 | 제목 | 부제 |
| --- | --- | --- |
| 앵커 근거가 1건 이상 | 취향 저격 추천 | 대표 근거 문장 |
| 전부 폴백 근거 | 지금 인기 있는 옷 | 찜하거나 시착해 보면 취향에 맞춰 드려요 |

eyebrow는 두 경우 모두 `Taste pick`을 유지한다.

| type | 부제(앵커 이름 있음) | 부제(앵커 이름 없음) | 카드 한 줄 |
| --- | --- | --- | --- |
| BID | 입찰한 '{이름}'과 닮은 옷 | 입찰한 상품과 닮은 옷 | 입찰한 상품과 비슷해요 |
| PURCHASE | 구매한 '{이름}'과 닮은 옷 | 구매한 상품과 닮은 옷 | 구매한 상품과 비슷해요 |
| TRYON | 시착한 '{이름}'과 닮은 옷 | 시착한 상품과 닮은 옷 | 시착한 상품과 비슷해요 |
| WISH | 찜한 '{이름}'과 닮은 옷 | 찜한 상품과 닮은 옷 | 찜한 상품과 비슷해요 |

- 앵커 이름은 20자에서 자르고 말줄임표를 붙인다.
- 조사는 (자른 뒤) 이름의 마지막 글자에 받침이 있으면 "과", 없으면 "와"를 쓴다. 마지막 글자가 한글이 아니면 "와"다.
  표의 "과"는 예시다.
- 카드 한 줄에는 앵커 이름을 넣지 않는다. 좁은 카드에서 잘리기 때문이다.
- 추천은 야간 배치로 만든다. "방금", "실시간"처럼 즉시 반영을 암시하는 말은 쓰지 않는다.

### 상태

| 상태 | 화면 |
| --- | --- |
| 불러오는 중 | 홈 나머지는 먼저 보인다. 추천 섹션은 제목과 카드 자리 4개(스켈레톤)를 보인다 |
| 성공, 1건 이상 | 위 규칙대로 보인다 |
| 성공, 0건 | 섹션을 숨긴다 |
| 실패 | 섹션을 숨긴다. 오류 문구를 띄우지 않는다. 홈 나머지는 정상이다 |
| 비로그인 | 추천 섹션 없음(`GuestHome`, 지금과 같음) |

지금은 0건이면 "추천할 상품이 없습니다."를 보이는데, 이 빈 상태 문구는 없앤다.
스켈레톤은 2단계에서 추천 호출을 홈 본문과 분리해야 의미가 있다. 1단계에서는 컴포넌트와 목업 확인까지만 한다.

### 배치와 모양 (추천 섹션만)

- 4열 격자 대신 **가로 선반**으로 바꾼다. 한 줄에 8장을 놓고 가로로 넘긴다(`scroll-snap`). 화면 끝에 다음 카드가
  조금 걸쳐 보이게 해서 넘길 수 있음을 알린다. 데스크톱은 4장과 조금, 태블릿은 2장과 조금, 모바일은 1장과 조금이다.
- 키보드로도 넘길 수 있어야 한다(선반에 포커스가 가고 좌우 방향키로 스크롤). 스크롤 막대는 숨기지 않는다.
- 섹션 머리말은 기존 `HomeSection` 모양(eyebrow, 제목, 아래 구분선)을 그대로 두고 부제만 더한다.
  부제는 제목 아래 한 줄, 흐린 글자색(`--color-text-muted`)이다. 배지·칩·아이콘은 쓰지 않는다.
- 선반 좌우 이동 버튼(이전·다음)을 머리말 오른쪽에 둔다. 끝에 닿으면 그쪽 버튼을 비활성으로 보인다.
  기존 "전체보기" 링크는 추천 섹션에서 뺀다(추천 전용 목록 화면이 없다).
- 모서리는 기존 토큰(`--radius-card`·`--radius-media`, 5px)을 그대로 쓴다. 16px 안은 서비스의 다른 화면과
  어긋나 채택하지 않았다.
- 카드 한 줄도 같은 흐린 색의 작은 글씨 한 줄이고 넘치면 말줄임한다.
- 색·글자 크기·간격은 기존 CSS 변수만 쓴다. 다른 섹션의 격자와 `ProductCard`의 기존 모양은 바꾸지 않는다.
- `prefers-reduced-motion`이면 스냅 스크롤의 부드러운 이동을 끈다.

## 작업 내용

### 1단계 — 화면과 목업 (BE 없이 가능)

- `HomeSection.vue`에 선택 prop `subtitle`과 머리말 오른쪽 슬롯(`actions`, 선반 이동 버튼 자리)을 추가한다.
  둘 다 쓰지 않으면 지금과 똑같이 보인다.
- `ProductCard.vue`에 선택 prop `caption`을 추가한다. 값이 있으면 본문 맨 위에 한 줄(작은 글씨, 말줄임)로 보인다.
  다른 사용처는 그대로 보인다.
- `HomeRecommendedProductItem`에 근거 유형과 앵커(`reasonType`, `anchorProductId`, `anchorProductName`)를 추가하고
  `recommendationReason` 문자열은 지운다.
- 순수 함수 `toRecommendationHeader(items)`를 만든다. 입력은 보이는 추천 목록이고, 출력은 제목·부제·카드별 `caption`이다.
  대표 근거 선택, 문구 표, 20자 자르기, 조사 선택이 여기에 들어간다.
- `MemberHome.vue` 추천 섹션: 제목·부제를 위 함수 결과로 바꾸고, 가로 선반 배치와 0건일 때 섹션 숨김을 적용한다.
- 추천 섹션 스켈레톤 컴포넌트를 만든다(카드 자리 4개).
- 목업을 두 벌 준비해 화면을 확인한다: 앵커 근거가 섞인 8건, 전부 폴백인 8건.

### 2단계 — API 연결 (BE CH004 2단계 병합 후, 3단계 합침)

- **API (`homeViewApi.ts`)**
  - 응답 DTO: `HomeRecommendationResponse { items: HomeRecommendationItemResponse[] }`,
    `HomeRecommendationItemResponse { product: HomeProductCardResponse; reason: RecommendationReasonResponse }`,
    `RecommendationReasonResponse { type: string; anchorProductId: number | null; anchorProductName: string | null }`.
    주석은 BE DTO 이름(`HomeRecommendationResponse` 등)을 근거로 단다.
  - `getHomeRecommendations(size = 8): Promise<HomeRecommendedProductItem[]>`. 인증 필요(`skipAuth` 없음),
    `unwrapApiData`로 꺼낸다. 항목은 `{ ...toHomeProductCardItem(item.product), reasonType: item.reason.type,
    anchorProductId: item.reason.anchorProductId, anchorProductName: item.reason.anchorProductName }`로 바꾼다.
  - 목업 모드(`VITE_HOME_API_ENABLED=false`)에서는 `homeMockRecommendedProductsMixed`를 돌려준다.
  - `getHomeViewData`: 로그인 시 `/home`·`/home/following`을 `Promise.all`로 병렬 호출한다. following은 지금처럼
    실패해도 `null`(best-effort)이다.
  - `HomeViewData.recommendedProducts`를 지운다. 추천은 홈 본문 데이터가 아니라 따로 불러온 상태다.
    목업의 `homeMockData.recommendedProducts`도 같이 지운다.
- **타입 (`homeView.types.ts`)**
  - `HomeRecommendationReasonType`은 BE `allowableValues`와 같다. 모르는 값이 와도 깨지지 않도록 view model의
    `reasonType`은 `HomeRecommendationReasonType | string`으로 받는다(`toRecommendationHeader`는 이미 모르는 type을 건너뛴다).
  - `임시 view model / BE 확인 필요 (BE 047 3.2)` 주석을 "BE `RecommendationReasonResponse` 기준" 주석으로 바꾼다(결정 8).
- **화면 (`HomePage.vue`, `MemberHome.vue`)**
  - `HomePage`에 추천 상태를 둔다: `'idle' | 'loading' | 'ready' | 'hidden'`과 추천 목록.
  - 로그인 상태면 홈 본문과 **동시에** 추천 호출을 시작한다. 홈 본문이 오면 페이지를 그리고, 추천이 아직이면
    추천 자리에 스켈레톤을 보인다. 성공·1건 이상이면 `ready`, 실패·0건이면 `hidden`이다.
  - 로그인 상태가 바뀌어 다시 불러올 때 이전 요청 결과가 늦게 와서 덮어쓰지 않게 요청 순번으로 거른다.
  - 추천 결과가 오면 `wishStore.hydrateProducts`와 등급 라벨 조회를 추천 상품에 대해서도 한다(기존 홈 상품 조회와 합친 Map).
  - `MemberHome`은 `recommendedProducts`·`recommendationStatus`를 prop으로 받는다. `loading`이면
    `HomeRecommendationSkeleton`, `ready`면 지금의 선반, 그 외는 아무것도 그리지 않는다.
  - 홈 본문(`/home`)이 실패하면 지금처럼 오류 화면이다. 추천 실패는 오류 화면을 띄우지 않는다.
- **찜 토글(결정 9)**: 추천 카드에서 찜해도 카드를 바로 빼지 않는다. 하트만 바뀌고, 다음 조회 때 BE가 뺀다.

## 검증

FE에는 테스트 러너가 없다. 단계마다 `npm run type-check`, `npm run lint`, `npm run build`와 수동 확인을 한다.

- 로그인 홈: 8건이 가로 선반으로 보이고, 부제에 대표 근거가 한 번 나온다. 대표 근거와 같은 카드에는 한 줄이 없다.
- 전부 폴백인 응답: 제목이 "지금 인기 있는 옷"으로 바뀌고 카드 한 줄이 하나도 없다.
- 추천 API 실패(네트워크 차단)·0건: 홈 나머지 정상, 추천 섹션이 보이지 않는다.
- 추천 응답이 늦을 때(네트워크 속도 제한): 홈 본문이 먼저 보이고 추천 자리에 스켈레톤이 보인다.
- 비로그인 홈: 추천 섹션 없음(`GuestHome`).
- 선반: 마우스·터치·키보드로 넘겨진다. 화면 폭 3단계(데스크톱·태블릿·모바일)에서 다음 카드가 걸쳐 보인다.
- 추천 카드에서 찜 토글 동작(하트만 바뀌고 카드는 남음), `subtitle`·`caption`이 없는 다른 섹션·카드의 화면 변화 없음.
- (2단계) 실데이터는 로컬에서 develop-BE를 띄우고 로그인해서 본다. 비밀번호 입력은 사용자가 하거나 seed 테스트 계정을 쓴다.
  야간 배치 결과가 없는 회원은 폴백만 오므로 "지금 인기 있는 옷" 화면이 정상이다.
- (2단계) 네트워크 패널에서 `/home`·`/home/following`이 동시에 나가고, `/home/recommendations?size=8`이 따로 나가는지 본다.
- 앵커 이름: 20자 초과, 받침 있음·없음, 영문으로 끝나는 이름에서 부제가 자연스럽다.

## 요청 문서 정리

- 045: 2단계까지 반영하면 모두 처리된 것이다. 다만 045는 develop-AI에만 있어 FE 브랜치에서 지울 수 없다.
  2단계 PR에는 처리 완료를 적고, 실제 삭제는 main 배포·SYNC 뒤 045가 있는 브랜치에서 한다(BE CH004의 047과 같은 방식).
- 045는 develop-FE에 없고 develop-AI에만 있다. 이 브랜치에서는 삭제·수정하지 않고, 처리 상태는 아래 구현 목록으로 남긴다.
  - 1단계: 045 4절(화면) 중 `caption` prop은 반영, 카드마다 근거 문구·빈 상태 문구 유지는 "UX 결정"으로 대체.
    1·2·3절(API·문구·데이터 흐름)은 2단계.

## 구현 중 확인·변경한 것

- (1단계) `homeViewApi.ts`: `recommendationReason`을 지우면 `toHomeRecommendedProductItem`이 컴파일되지 않는다.
  following 상품에 근거 유형을 임의로 붙이면 잘못된 근거를 보이게 되므로, 1단계에서 following 상품 → 추천 매핑과
  `FOLLOWING_RECOMMENDATION_REASON`을 지우고 `recommendedProducts: []`로 둔다(2단계 항목 일부를 당김).
  `/home/following` 호출·`followedSellers`는 유지한다. 실 API 모드에서는 2단계 전까지 추천 섹션이 숨겨진다.
  순차 호출·DTO·`getHomeRecommendations`는 2단계 그대로다.
- (1단계) 목업 모드(`VITE_HOME_API_ENABLED=false`)는 `homeMockData`를 통째로 돌려주고, 두 벌을 바꿀 스위치가 없다.
  `homeMockData.ts`에서 두 배열(앵커 섞임·전부 폴백)을 export하고 `recommendedProducts`는 앵커 섞임을 쓴다.
  폴백 화면은 수동 확인 때 임시로 바꿔 끼워 본다(env 추가 없음).
- (1단계) `HomePage.vue`는 `getHomeViewData`가 끝날 때까지 페이지 전체를 "홈 페이지 연결 중입니다."로 막는다.
  스켈레톤을 띄울 자리는 2단계에서 추천 호출을 분리할 때 생긴다. 1단계에서는 컴포넌트만 만들고 임시 렌더로 확인한다.
- (1단계) 앵커 이름을 20자에서 자른 자리가 공백이면 "니트 …"처럼 보이므로, 자른 뒤 끝 공백을 지우고 말줄임표를 붙인다.
  조사는 공백을 지운 뒤의 마지막 글자로 고른다.
- (1단계) 파일 배치: 문구 상수 `home/constants/homeRecommendation.ts`, 순수 함수 `home/utils/recommendationHeader.ts`,
  선반 동작 `home/composables/useHorizontalShelf.ts`, 스켈레톤 `home/components/HomeRecommendationSkeleton.vue`.
- (1단계) 수동 확인은 목업 모드에서 임시로 `HomePage`가 항상 `MemberHome`과 스켈레톤을 그리게 바꿔서 했다(커밋하지 않음).
  목업 모드에서도 라우터가 실 API로 세션을 검증해 로그인 상태를 만들 수 없기 때문이다.
  - 확인한 것: 부제 대표 근거 1회, 대표 근거 카드에는 한 줄 없음, 폴백 목업은 제목 변경·한 줄 0개, 0건이면 섹션 숨김,
    데스크톱 1280(4장+걸침)·태블릿 768(2장+걸침)·모바일 390(1장+걸침), 이동 버튼 끝에서 비활성, 방향키 이동,
    reduced-motion에서 `scroll-behavior: auto`, 다른 섹션의 부제·슬롯·한 줄 없음과 경매 섹션 4열 격자 유지, 콘솔 오류 없음.
  - 2단계에 남은 것: 실데이터, 네트워크 실패·지연(스켈레톤 연결), 비로그인 홈, 실제 찜 토글.
  - macOS에서는 스크롤 막대가 오버레이 방식이라 평소에는 보이지 않는다. CSS로 숨기지는 않았다.
- (1단계) 관찰: 카드 한 줄이 붙은 카드는 본문이 한 줄 아래로 내려가 같은 줄 카드끼리 가격 높이가 어긋난다.
  "UX 결정"대로 두었다. 줄을 맞추려면 선반의 모든 카드에 빈 한 줄 자리를 두는 방법이 있다(미결정).

- (2단계) `GuestHome`에는 추천 prop이 없다. 동적 컴포넌트에 그대로 넘기면 root 속성으로 새므로, `HomePage`의
  `homeComponentProps`가 로그인했을 때만 `recommendedProducts`·`recommendationStatus`를 넘긴다.
- (2단계) 요청 순번은 추천뿐 아니라 홈 본문 결과·오류 문구·`isLoading`·등급 라벨에도 걸었다. 이전 로드가 늦게 끝나도
  새 로드 화면을 바꾸지 않는다.
- (2단계) 회원 홈(`MemberHome`)은 원래 즉시 구매 상품 섹션을 그리지 않는다(develop-FE 그대로). 등급 라벨 합치기 확인은
  경매 예정 상품으로 했다.
- (2단계) 수동 확인은 로컬 BE 없이 headless Chrome에서 `/api/*`를 CDP로 가로채 가짜 세션·응답으로 했다(밖으로 나가는 요청 없음).
  - 로그인: `/home`·`/home/following`·`/home/recommendations?size=8`이 같은 시각에 나가고, 뒤의 둘만 인증 헤더가 붙는다.
  - 추천 응답을 2.5초 늦추면 홈 본문이 먼저 그려지고 추천 자리에 스켈레톤이 있다가 8장 선반으로 바뀐다
    (화면 캡처는 앱 첫 진입 스플래시에 가려 DOM으로 확인).
  - 부제 "찜한 '리바이스 501 워시드 데님'과 닮은 옷", 다른 묶음 카드만 한 줄, 모르는 type(`SOMETHING_NEW`)은 한 줄 없음.
  - 전부 폴백: "지금 인기 있는 옷". 0건·500: 섹션·스켈레톤 없음, 홈 오류 문구 없음. 비로그인: 추천·following 요청 없음.
  - 추천 카드 찜: `POST /users/1/wishes` 후 하트가 켜지고 카드 8장 그대로(결정 9).
  - 추천 카드 8장 모두 등급 라벨, 홈 본문 경매 상품의 등급 라벨도 유지(서로 덮어쓰지 않음). 콘솔 오류 없음.

## 구현 목록

### 1단계
- [x] `[SYNC] main → develop-FE` PR 병합 확인(#10, `d2b1f66b`)
- [x] Jira 작업 생성(에픽 `S15P11A108-206`, 라벨 FE): `S15P11A108-611`
- [x] `HomeSection.vue` `subtitle` prop·`actions` 슬롯, `ProductCard.vue` `caption` prop
- [x] view model에 근거 유형·앵커 추가, `toRecommendationHeader`(대표 근거·문구·조사)
- [x] `MemberHome.vue` 제목·부제 연결, 가로 선반(이동 버튼·방향키), 0건 숨김
- [x] 추천 섹션 스켈레톤
- [x] 목업 두 벌(앵커 섞임 / 전부 폴백)
- [x] type-check / lint / build + 목업 모드 수동 확인

### 2단계 (3단계 합침)
- [x] Jira 작업 생성(에픽 `S15P11A108-206`, 라벨 FE): `S15P11A108-613`
- [x] BE #11 병합 확인, 작업 브랜치를 develop-FE(`fb988c78`)까지 fast-forward
- [x] DTO(BE 기준 주석) + `getHomeRecommendations`(목업 모드 포함)
- [x] `/home`·`/home/following` 병렬 호출, `HomeViewData.recommendedProducts` 제거(following 상품 매핑은 1단계에서 제거됨)
- [x] 추천 호출 분리(스켈레톤 → 결과, 실패·0건 숨김, 늦게 온 이전 응답 무시)
- [x] 추천 상품의 찜 상태·등급 라벨 연결
- [x] 임시 view model 표시 정리(결정 8)
- [x] type-check / lint / build + API 가로채기 수동 확인
- [ ] 실데이터 수동 확인(로컬 develop-BE + 로그인)
- [ ] 045 처리 완료를 PR에 기록(삭제는 main 배포·SYNC 뒤)

## 확정한 결정 (2026-12-04)

화면 결정은 목업(https://claude.ai/artifact/8F8arXGi7LheUJyR3b5gX8, 비공개)으로 비교해 정했다.

1. **팔로우한 판매자의 상품.** 홈에서 상품 목록은 내린다. 팔로우 판매자 목록(`followedSellers`)은 그대로 보인다.
2. **브랜치.** SYNC 뒤 `feat/206-home-recommend-fe`(develop-FE 기준). 1단계와 2단계는 BE 진행에 맞춰 PR을 나눈다.
3. **근거 위치.** 섹션 부제에 한 번. 카드에는 대표 근거와 다른 앵커 근거만 붙인다(045의 "카드마다"는 채택하지 않음).
4. **제목과 문구.** "UX 결정" 절의 제목 두 가지와 문구 표대로 한다.
5. **배치.** 추천 섹션만 가로 선반으로 바꾼다. 다른 섹션의 격자는 이번 범위에 넣지 않는다.
6. **모서리.** 기존 5px 토큰을 유지한다.
7. **머리말 모양.** 기존 `HomeSection` 모양을 유지하고 부제만 더한다.

## 확정한 결정 (2026-12-04, 2단계)

8. **3단계 합침.** BE Swagger와 develop-BE의 `docs/APIs.md`로 필드가 확인됐으므로 2단계에서 임시 view model 표시를
   걷는다. `docs/APIs.md`는 BE가 이미 고쳤으니 FE는 고치지 않는다.
9. **추천 카드에서 찜.** 카드를 바로 빼지 않고 하트만 바꾼다. BE가 다음 조회에서 뺀다. 바로 빼면 선반이 줄어들고
   대표 근거·부제가 바뀌어 화면이 흔들린다.
