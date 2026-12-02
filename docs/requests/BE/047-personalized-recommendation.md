# 047 개인화 상품 추천(REC-001) 배치·캐시·홈 서빙 연동

- **요청자 파트**: AI
- **대상 파트**: BE
- **설계**: `docs/plans/AI/CH035-personalized-rec-clip.md`
- **선행 조건**: AI 쪽 엔드포인트 2개가 `develop-AI`에 반영된 뒤 연동한다(아래 "AI가 제공하는 것").

## 배경/이유

회원 홈의 추천 상품 영역은 지금 "팔로우한 판매자의 상품"으로 대체돼 있고, AI 개인화 추천은 목업이라
BE가 호출하지 않는다. AI가 유사 상품(CH034)과 같은 의류 임베딩으로 개인화 후보를 계산하도록 바꾸므로,
BE가 회원별 행동 신호를 넘겨 결과를 캐시하고 홈에서 서빙해 주길 요청한다.

유사 상품과 같은 원칙을 따른다. **홈 조회 경로는 AI를 호출하지 않고**, 야간 배치가 채운 BE 캐시만 읽는다.

## AI가 제공하는 것

둘 다 내부망 전용이다(Caddy에 `/recommend` 라우트 없음). 응답은 BE 봉투 없이 그대로 내려간다(기존
`/recommend/products/{id}/similar`와 동일).

### `PUT /recommend/products/candidates` — 후보 동기화

```jsonc
// 요청: 지금 노출 가능한 상품 id 전체. 빈 배열은 422
{"product_ids": [1, 2, 3]}
// 응답
{"candidates": 3, "without_embedding": 1}
```

보낸 id만 추천 후보로 남기고 나머지는 후보에서 뺀다. 팔린 상품이 계속 쌓여 최근접 결과를 채우는 것을
막기 위한 것이다. 유사 상품 조회에도 같은 필터가 적용되므로, **유사 상품 캐시 배치보다 먼저** 호출해야
그 배치도 혜택을 본다. `without_embedding`은 노출 상품 중 임베딩이 없는 건수다(로그로 남겨 주면
백필 필요량을 볼 수 있다).

### `POST /recommend/products/personalized` — 회원 1명의 추천 후보

```jsonc
// 요청
{
  "signals": [
    {"product_id": 101, "type": "BID", "occurred_at": "2026-12-01T12:00:00+09:00"}
  ],
  "exclude_product_ids": [55, 56],
  "k": 60
}
// 응답
{
  "strategy": "interaction",
  "items": [
    {"product_id": 7, "score": 0.83, "anchor_product_id": 101, "anchor_type": "BID"}
  ],
  "signal_coverage": {"received": 12, "embedded": 9}
}
```

- 회원 식별자는 보내지 않는다.
- `items` 순서가 추천 순위다. `score`는 참고용이다.
- `anchor_product_id`/`anchor_type`은 "입찰했던 ○○와 비슷한 상품" 같은 추천 근거를 만들 때 쓴다.
- 쓸 수 있는 신호가 없으면 `strategy: "none"`, `items: []`로 200을 준다. 에러가 아니다.
- 제한: `signals` 최대 100건, `exclude_product_ids` 최대 500건, `k` 1~200.

## 요청 내용

### 1. 야간 배치

순서: **후보 동기화 → (기존) 유사 상품 캐시 → 회원별 개인화 캐시.**

- 후보 동기화 대상은 유사 상품 배치의 대상과 같다(`ON_SALE`, `AUCTION_SCHEDULED`,
  `AUCTION_IN_PROGRESS`, 삭제되지 않은 상품).
- 개인화 대상 회원: 최근 90일 안에 아래 신호가 하나라도 있는 회원.
- 회원별 신호 수집 (상품당 1건, 최근순 100건):

  | `type` | 원천 | 조건 |
  | --- | --- | --- |
  | `PURCHASE` | `orders` (`buyer_id`) | `CANCELED`, `REFUNDED` 제외. 낙찰 주문 포함 |
  | `BID` | `bid` → `auction.product_id` | 그 경매의 낙찰자가 본인이 아닌 것(진행 중 포함) |
  | `TRYON` | `tryon_result` | `deleted_at IS NULL` |
  | `WISH` | `wish` | - |

  한 상품에 여러 유형이 걸리면 전부 보내도 된다(AI가 가장 강한 것 하나만 쓴다).
- `exclude_product_ids`: 본인이 판매자인 상품. 신호 100건에 들지 못한 찜·구매 상품도 여유가 되면 넣는다.
  (신호로 보낸 상품은 AI가 알아서 결과에서 뺀다. 찜한 상품은 추천에 다시 내지 않기로 했다.)
- `k`는 60을 권한다. 서빙 시 필터로 줄어들 것을 감안한 값이다.
- 실패 처리: AI 호출이 실패하면 그 회원의 기존 캐시를 그대로 두고 다음 배치에 재시도한다.
  `strategy: "none"`이면 그 회원의 캐시를 비운다(폴백이 서빙한다).

### 2. 캐시 테이블

회원별 후보를 순위와 함께 보관한다. 필요한 값: 회원, 상품, 점수, 순위, 앵커 상품, 앵커 유형, 계산 시각.
스키마와 이름은 BE 재량이다(유사 상품의 `SimilarProductCandidate`와 같은 형태면 충분하다).

### 3. 홈 서빙 API

회원 전용 추천 상품 조회(가칭 `GET /api/home/recommendations`, 경로·응답 형태는 BE 재량).

1. 캐시를 순위대로 읽는다.
2. 그 자리에서 판매상태·삭제 여부·본인 상품을 다시 거른다(배치 이후 팔린 상품 배제).
3. 같은 판매자의 상품이 몰리지 않게 판매자당 상한을 둔다(2건 권장).
4. 모자라면 폴백으로 채운다: 온보딩 관심(관심 카테고리의 하위 카테고리 포함, 관심 브랜드명과
   `product.brand` 텍스트 일치) → 최근 인기 상품.
5. 기존 `ProductCardResponse`에 추천 근거를 더해 내려 준다. 예: 근거 유형(`BID`/`PURCHASE`/`TRYON`/
   `WISH`/`INTEREST`/`POPULAR`)과 앵커 상품명. FE의 `recommendationReason` 문구에 쓴다.

FE `MemberHome`은 지금 8건을 보여 준다.

### 4. (선택) 행동 직후 갱신

야간 배치만으로는 당일 찜·입찰·구매가 다음 날에야 반영된다. 여유가 되면 신호 발생 직후 해당 회원만
비동기로 다시 계산한다(짧은 디바운스 권장). 홈 조회 경로는 여전히 캐시만 읽는다.

## 확인 부탁

- 후보 동기화·개인화 호출을 배치에 넣는 방식에 문제가 없는지.
- 추천 근거 필드의 형태(유형 enum + 앵커 상품명)를 BE가 정해 주면 FE 요청 문서를 이어서 작성한다.
