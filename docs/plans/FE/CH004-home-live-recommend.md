# CH004 회원 홈 추천 라이브 섹션 (REC-001)

> 상태: **승인 (2026-12-05) — 구현 완료(커밋·PR 전)**. 실데이터 수동 확인만 남았다
> 에픽 `[REC] 추천`(`S15P11A108-206`), 작업 `S15P11A108-618`.
> 근거: `docs/requests/FE/046-home-live-recommendation.md`, `docs/plans/AI/CH043-live-recommend.md`(둘 다 develop-AI),
> BE 짝 `docs/plans/BE/CH005-live-recommend.md`(develop-BE, #19 `1ac07c1d`).
> 선행: CH003(상품 추천 섹션). 병합됐다(#13, #14).
> 브랜치: `feat/206-live-recommend-fe`(develop-FE `c44f745d` 기준).

## 배경/목표

REC-001은 상품과 라이브를 추천한다. 상품 추천은 CH003으로 회원 홈에 들어갔고, 라이브는 모든 회원에게 같은 순서로
나온다. BE가 회원별 추천 라이브와 추천 근거를 내려 주므로 회원 홈에 **추천 라이브 섹션**을 더한다.
비회원 홈에는 두지 않고, 기존 진행 중·예정 라이브 섹션은 그대로 둔다.

## 확인한 사실 (origin/develop-BE `1ac07c1d` · develop-FE `c44f745d`, 2026-12-05)

| # | 사실 | 위치 | 반영 |
| --- | --- | --- | --- |
| 1 | `GET /api/home/live-recommendations?size=` 인증 필요, `size` 1~20(기본 8). 비로그인 401, 범위 밖 400 | `HomeLiveRecommendationController`, `docs/APIs.md` 219행 | 로그인했을 때만 부른다. `size`는 8 |
| 2 | 응답 `{ items: [{ live: LiveCardResponse, reason }] }`. 0건이면 `items: []` | `HomeLiveRecommendationResponse`·`ItemResponse` | 0건이면 섹션을 숨긴다 |
| 3 | `live`는 홈 `liveNow`·`scheduledLives`와 같은 카드 DTO다 | `LiveCardResponse` | 기존 `toHomeLiveCardItem`과 `LiveCard.vue`를 그대로 쓴다 |
| 4 | `reason.type`: `BID`·`PURCHASE`·`TRYON`·`WISH`(개인화) / `FOLLOWING`·`LIVE_NOW`·`UPCOMING`(폴백) | `LiveRecommendationReasonResponse` | 문구 표 |
| 5 | `reason.matchType`: `EXACT`(근거 상품 그 자체가 편성) / `SIMILAR` / 폴백은 null | 같은 파일 | FE는 id를 비교하지 않고 이 값만 본다 |
| 6 | `anchorProductId`·`anchorProductName`(회원이 행동한 상품), `matchedProductId`·`matchedProductName`(편성 상품). 삭제됐거나 폴백이면 null | 같은 파일 | 문구에는 `anchorProductName`을 쓴다. `matched*`는 받기만 하고 화면에 쓰지 않는다 |
| 7 | 채우는 순서: 개인화 → `FOLLOWING` → `LIVE_NOW`(시청자순) → `UPCOMING`(임박순). 종료·취소·본인 방송 제외 | `HomeLiveRecommendationService` | 신호·팔로우가 없는 회원은 전부 `LIVE_NOW`·`UPCOMING`이다(미결정 2) |
| 8 | 한 응답에 진행 중과 예정 방송이 섞인다 | 같은 파일 | 카드 모양을 `status`로 고른다 |
| 9 | 홈의 예정 라이브 카드는 링크가 없다(`to` 없음). 진행 중 카드만 `/lives/:id`로 간다 | `MemberHome.vue` | 추천 섹션도 같은 규칙을 따른다 |
| 10 | 추천 호출 분리·스켈레톤·요청 순번·가로 선반이 상품 추천에 이미 있다 | `HomePage.vue`, `useHorizontalShelf`, `HomeRecommendationSkeleton` | 같은 방식을 쓴다 |
| 11 | 046은 develop-AI에만 있다 | - | 이 브랜치에서 지우지 않는다. 반영 후 요청자가 지운다 |

필드는 모두 BE 코드와 Swagger(`@Schema`)로 확인했다. `BE 확인 필요`로 남는 필드는 없다.

## 화면

시안: https://claude.ai/artifact/6wegPrwNK5VQoJyyK4CsHN (비공개). 결정 7대로 **추천 라이브 섹션만** 홈의 다른 섹션과
다른 모양을 쓴다. 아래 라이브 목록보다 한 단계 크게 보이는 "주목 선반"이다.

### 위치와 배치

- `MemberHome`에서 "팔로우 중인 판매자" 아래, "지금 진행 중인 라이브" 위.
- 가로 선반 한 줄(최대 8장, 콜드스타트는 4장). 데스크톱은 3장과 조금, 태블릿 1.8장, 모바일 1.15장이 보인다.
  원형 이동 버튼(모바일에서는 숨김), 방향키, 스냅 스크롤. 스크롤 막대는 숨긴다. "전체보기" 링크는 없다.
- 머리말은 큰 제목(30px)과 부제 한 줄이다. eyebrow와 구분선은 없다.
- 카드는 추천 전용 `RecommendedLiveCard`다. 미디어 16:11, 모서리 20px, 테두리 없음, 반투명 유리 배지,
  hover 때 이미지가 천천히 확대된다. `status`가 `LIVE`면 `/lives/:id` 링크, `SCHEDULED`면 링크 없음(결정 6).
- 색·글꼴·간격은 기존 토큰을 쓴다. 토큰에 없는 값(20px 모서리, 유리 배경, 버튼 크기)은 두 컴포넌트 안의
  지역 CSS 변수로만 둔다. 전역 토큰과 다른 섹션은 바꾸지 않는다.

### 제목과 부제

| 상황 | 제목 | 부제 |
| --- | --- | --- |
| 개인화 근거(BID·PURCHASE·TRYON·WISH)가 1건 이상 | 취향에 맞는 라이브 | 관심 보인 옷을 바탕으로 골랐어요 |
| 개인화는 없고 `FOLLOWING`이 있음 | 지금 볼 만한 라이브 | 팔로우한 판매자의 방송을 먼저 모았어요 |
| 콜드스타트(전부 `LIVE_NOW`·`UPCOMING`), 시청자 있는 방송이 1건 이상 | 지금 많이 보는 라이브 | 찜하거나 시착해 보면 취향에 맞는 방송을 골라 드려요 |
| 콜드스타트인데 시청자 있는 방송이 없음 | 섹션 숨김 | 아래 두 섹션과 같은 목록이라 보일 이유가 없다 |

### 카드 근거 문구

미디어 아래쪽 유리 띠에 근거 유형 아이콘과 함께 보인다. 최대 두 줄이고 넘치면 말줄임한다.

| type | matchType | 근거 상품명 있음 | 근거 상품명 없음 |
| --- | --- | --- | --- |
| WISH | EXACT | 찜한 '{이름}'이 나오는 방송이에요 | 찜한 상품이 나오는 방송이에요 |
| WISH | SIMILAR | 찜한 '{이름}'과 비슷한 상품이 나와요 | 찜한 상품과 비슷한 상품이 나와요 |
| TRYON·BID·PURCHASE | 위와 같음 | 앞말만 `시착한`·`입찰한`·`구매한` | 같음 |
| FOLLOWING | - | 팔로우한 판매자의 방송이에요 | |
| LIVE_NOW | - | 지금 N명이 보고 있어요(시청자 1명 이상) / 지금 방송 중이에요 | |
| UPCOMING | - | 방송 예정이에요 | |

- 앞말, 이름 20자 자르기, 따옴표는 상품 추천과 같은 상수·함수를 쓴다(`utils/recommendationText.ts`로 꺼냈다).
- 조사는 자른 이름의 마지막 글자로 고른다. `EXACT`는 "이/가", `SIMILAR`는 "과/와"다. 한글이 아니면 "가"·"와"다.
- 개인화 type인데 `matchType`이 `EXACT`가 아니면(null·모르는 값 포함) `SIMILAR` 문구를 쓴다.
- 모르는 type이면 유리 띠 없이 카드만 보인다.

### 상태

| 상태 | 화면 |
| --- | --- |
| 불러오는 중 | 홈 나머지는 먼저 보인다. 섹션 자리에 스켈레톤(제목 + 카드 자리 4개) |
| 성공, 1건 이상 | 위 규칙대로 |
| 성공, 0건 / 실패(403 포함) | 섹션을 숨긴다. 오류 문구 없음 |
| 비로그인 | 섹션 없음(`GuestHome`은 손대지 않는다). 요청도 보내지 않는다 |

## 작업 내용

- **API (`homeViewApi.ts`)**: BE DTO 이름을 주석으로 단 응답 타입 3종과 `getHomeLiveRecommendations(size = 8)`.
  `item.live`는 `toHomeLiveCardItem`으로 바꾸고 `reason`의 네 필드를 옮긴다. 목업 모드는 목업 배열을 돌려준다.
- **타입 (`homeView.types.ts`)**: `HomeRecommendedLiveItem`(`HomeLiveCardItem` + 근거 필드). 모르는 값도 받는다.
- **문구**: 상수는 `constants/homeRecommendation.ts`. 순수 함수 `utils/liveRecommendationSection.ts`의
  `toLiveRecommendationSection(items)`가 제목·부제·보일 카드·카드별 문구를 만든다(보일 것이 없으면 null).
- **컴포넌트**: `RecommendedLiveCard.vue`(카드), `HomeLiveRecommendation.vue`(머리말·선반·스켈레톤).
  기존 `LiveCard.vue`·`HomeSection.vue`·`HomeRecommendationSkeleton.vue`는 고치지 않는다.
- **`HomePage.vue`**: 추천 라이브 상태(목록 + `idle|loading|ready|hidden`)를 상품 추천과 따로 둔다. 로그인 상태면
  홈 본문·상품 추천과 동시에 호출하고, 기존 요청 순번으로 늦게 온 응답을 거른다. 회원 홈일 때만 prop으로 넘긴다.
- **`MemberHome.vue`**: prop 2개와 섹션 한 줄.
- BE·AI 코드와 `docs/APIs.md`는 고치지 않는다(APIs.md는 BE가 이미 고쳤다).

## 검증

FE에는 테스트 러너가 없다. `npm run type-check`, `npm run lint`, `npm run build`와 수동 확인을 한다.
수동 확인은 CH003 2단계처럼 headless Chrome에서 `/api/*`를 가로채 가짜 세션·응답으로 한다.

- 개인화 섞인 응답: 제목 "취향에 맞는 라이브", 카드마다 문구. `EXACT`·`SIMILAR`, 네 가지 앞말, 이름 없음.
- 이름: 20자 초과, 받침 있음·없음, 영문으로 끝나는 이름에서 조사가 자연스럽다.
- 전부 폴백: 제목·부제가 바뀌고 폴백 문구가 붙는다. 모르는 type은 문구 없이 카드만.
- 진행 중 카드는 `/lives/:id`로 가고 예정 카드는 링크가 없다.
- 0건·500·403: 섹션과 스켈레톤이 없고 홈 나머지는 정상. 늦은 응답: 홈 본문 먼저, 스켈레톤 뒤 선반.
- 비로그인: 섹션 없음, `/home/live-recommendations` 요청 없음.
- 기존 진행 중·예정 라이브 섹션, 상품 추천 섹션, `GuestHome`의 화면 변화 없음.
- 선반: 마우스·키보드 이동, 화면 폭 3단계.
- 실데이터(로컬 develop-BE + 로그인)는 따로 확인한다. AI 엔드포인트가 운영에 나가기 전에는 폴백만 온다.

## 요청 문서 정리

046은 develop-AI에 있어 이 브랜치에서 지울 수 없다. 반영이 끝나면 알리고 요청자가 지운다.

## 구현 중 확인·변경한 것

- 수동 확인은 로컬 가짜 API(127.0.0.1)와 headless Chrome으로 했다(밖으로 나가는 요청 없음).
  - 개인화 섞임: 제목·부제, `EXACT`·`SIMILAR`, 네 앞말, 20자 초과 이름 말줄임, 영문 이름 조사("와"), 이름 없음,
    팔로우·진행 중(시청자 0)·모르는 type(유리 띠 없음). 진행 중 카드는 `/lives/:id` 링크, 예정 카드는 링크 없음.
  - 콜드스타트: "지금 많이 보는 라이브", 4장, 시청자 수 문구. 시청자 있는 방송이 없으면 섹션 없음.
  - 팔로우만 있는 응답: "지금 볼 만한 라이브". 0건·500: 섹션 없음, 홈 나머지 정상, 콘솔 오류 없음.
  - 응답을 4초 늦추면 스켈레톤이 보이다가 선반으로 바뀐다. 비로그인: 섹션 없음, 추천 라이브 요청 없음.
  - `/home/live-recommendations?size=8`은 인증 헤더와 함께 홈 본문과 같은 시점에 나간다.
  - 이동 버튼: 처음에는 이전 비활성, 다음을 누르면 스크롤되고 이전이 켜진다. 화면 폭 1320·768·390 확인.
  - 방향키 이동과 reduced-motion은 상품 추천과 같은 composable·같은 규칙이라 따로 확인하지 않았다.
- 콜드스타트 규칙에 "시청자 있는 방송이 없으면 숨김"을 더했다. 시청자 0명뿐인데 "많이 보는"이라고 하면 틀린 말이
  되고, 예정 방송만 있으면 아래 예약 라이브 섹션과 순서까지 같다.
- 개인화 부제는 시안의 "찜하고 시착한 옷을…" 대신 "관심 보인 옷을 바탕으로 골랐어요"로 했다. 근거가 입찰·구매뿐일
  수도 있어서다.
- 개인화도 콜드스타트도 아닌 경우(팔로우 폴백만 있음)의 제목·부제를 따로 뒀다.

## 구현 목록

- [x] BE #19 병합 확인, Jira 작업 생성(`S15P11A108-618`), 브랜치 생성
- [x] 시안 확인(추천 섹션만 애플 스타일 주목 선반)
- [x] 응답 DTO + `getHomeLiveRecommendations` + 목업 두 벌(근거 섞임 / 콜드스타트)
- [x] view model 타입, 문구 상수, `toLiveRecommendationSection`(이름 자르기·조사 공용화)
- [x] `RecommendedLiveCard.vue`, `HomeLiveRecommendation.vue`(선반·스켈레톤)
- [x] `HomePage.vue` 상태·호출 분리, `MemberHome.vue` 섹션 추가
- [x] type-check / lint / build + 가짜 API 수동 확인
- [ ] 실데이터 수동 확인
- [ ] 046 반영 완료 알림

## 확정한 결정 (2026-12-05)

1. **따옴표.** 상품 추천 섹션과 같은 '상품명'을 쓴다(046의 「」 대신).
3. **위치.** 팔로우 판매자 아래, 진행 중 라이브 위.
4. **배치.** 가로 선반 한 줄(8장).
5. **제목과 폴백 문구.** "화면" 절의 표대로. 콜드스타트 문구는 미결정 2에 따라 바뀔 수 있다.
6. **예정 방송 카드의 링크.** 두지 않는다(기존 예약 라이브 섹션과 같다).

2. **콜드스타트.** 숨기지 않고 "지금 많이 보는 라이브"로 4장까지 보인다. 시청자 수를 근거 문구로 쓴다.
   시청자 있는 방송이 하나도 없을 때만 숨긴다. (시안의 콜드스타트 화면을 보고 구현 지시를 받았다. 따로 답을 받은
   항목은 아니다.)
7. **화면 모양.** 추천 라이브 섹션만 시안의 형태로 둔다. 아래 라이브 섹션과 규격이 다른 것은 의도한 위계다.
   기존 카드와 다른 섹션은 바꾸지 않는다.
