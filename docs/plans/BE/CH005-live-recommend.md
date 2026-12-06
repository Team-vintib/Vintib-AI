# CH005 개인화 라이브 추천 — 갱신 잡·캐시·홈 조회 API (REC-001)

> 상태: **승인 (2026-12-05) — 구현 완료(PR 전)**
> 에픽 `[REC] 추천`(`S15P11A108-206`), 작업 `S15P11A108-617`.
> 근거: `docs/requests/BE/050-live-recommendation.md`, `docs/plans/AI/CH043-live-recommend.md`,
> `AI/docs/api-reference.md`의 `POST /recommend/lives/personalized`(셋 다 develop-AI, PR #18).
> 선행: CH004(상품 추천 야간 배치·캐시·홈 서빙). 병합됐다.
> 브랜치: `feat/206-live-recommend-be`(develop-BE 기준).

## 배경/목표

REC-001은 상품과 라이브를 추천하는 기능인데 지금은 상품 추천만 있다. AI가 회원별 라이브 점수 API를 만들었으므로,
BE가 주기적으로 불러 회원별 캐시에 넣고 회원 전용 홈 API로 내려준다. **홈 조회 경로는 AI를 부르지 않는다**
(CH004와 같은 원칙). 기존 홈 응답의 `liveNow`·`scheduledLives`는 바꾸지 않는다.

## 확인한 사실 (origin/develop-BE, 2026-12-05)

| 사실 | 위치 | 설계에 주는 영향 |
| --- | --- | --- |
| 신호 수집·대상 회원 조회가 이미 있다 | `RecommendSignalCollector` | 그대로 쓴다. 상품 추천과 신호가 같다 |
| 편성 상품은 `live_product`(`removed_at IS NULL`), 순서는 `sort_order` | `LiveProductRepository` | 라이브당 100개 상한은 `sort_order` 앞에서 자른다 |
| 예약 시각이 지난 `SCHEDULED`는 1분 주기 스케줄러가 자동 시작한다 | `LiveAutoStartScheduler` | 예정 라이브 조건에 하한을 두지 않는다(아래 1절) |
| 라이브 카드 조립은 `LiveCardAssembler.toCards`(시청자 수는 Redis 일괄 조회) | `home/service` | 그대로 쓴다 |
| `@Scheduled` 작업은 스레드 1개를 나눠 쓴다. 경매 마감 스캐너가 1초 주기로 같은 스레드에서 돈다 | `WebSocketConfig` 주석, `AuctionCloseScheduler` | 30분 잡을 그 스레드에서 돌리면 낮 시간에 경매 마감이 밀린다(아래 3절) |
| AI 호출 타임아웃은 연결 2초·읽기 5초 | `application.yml` `ai.*` | AI 장애 시 회원 수 × 최대 7초가 걸릴 수 있다. 연속 실패 시 중단한다 |
| 운영 DB는 `ddl-auto: update`. `BE/docs/db`는 문서다 | CH004 미결정 3 | 엔티티로 테이블을 만들고 문서를 맞춘다 |

## 작업 내용

### 1. 갱신 대상과 AI 호출

- **대상 라이브**: `LIVE` 전부 + `SCHEDULED`이면서 `scheduled_at ≤ 지금 + 7일`. 하한을 두지 않는 이유는 예약 시각이
  막 지나 자동 시작을 기다리는 방송이 한 주기 동안 캐시에서 빠지지 않게 하려는 것이다.
- 200개를 넘으면 진행 중(최근 시작순) → 예정(임박순) 순으로 200개만 보내고 warn 로그를 남긴다.
- 편성 상품이 없는 라이브는 뺀다(AI 계약이 1~100개). 대상 라이브가 0개면 AI를 부르지 않는다.
- **대상 회원·신호**: 상품 추천과 같다(최근 90일 신호가 있는 회원, 신호 100건). 라이브 목록과 편성 상품은 실행당
  한 번만 읽고 회원마다 재사용한다. 요청에서 **본인이 호스트인 라이브는 뺀다**(`k` 자리를 낭비하지 않는다).
- `k = 30`(계약 상한 50). 홈 최대 20건에 종료·취소로 빠질 여유분을 더했다.
- 회원 1명 = 트랜잭션 1개, 통째 교체. AI 실패·빈 응답이면 기존 캐시 유지, `strategy: none`이면 삭제.
- **AI 장애 방어**: 연속 5명 실패하면 그 실행을 중단한다(다음 주기에 다시 시도).
- 실행 끝에 7일 지난 행을 지운다(대상에서 빠진 회원의 캐시가 남지 않게).

### 2. 캐시 테이블 `personalized_live_recommendation`

`personalized_recommendation`과 같은 형태다. FK 없이 id만 둔다.

| 컬럼 | 타입 | 비고 |
| --- | --- | --- |
| `id` | BIGINT IDENTITY PK | |
| `member_id` | BIGINT NOT NULL | |
| `live_id` | BIGINT NOT NULL | |
| `score` | DOUBLE PRECISION NOT NULL | 참고용 |
| `rank` | INTEGER NOT NULL | 0부터, AI 응답 순서 |
| `matched_product_id` | BIGINT | 그 라이브에서 가장 잘 맞는 편성 상품 |
| `anchor_product_id` | BIGINT | 근거가 된 회원 신호 상품 |
| `anchor_type` | VARCHAR(16) | AI 값 그대로(문자열) |
| `computed_at` | TIMESTAMP NOT NULL | |

인덱스 `idx_personalized_live_recommendation_member_rank (member_id, rank)`.

### 3. 실행 주기

- **야간(03:00)**: `RecommendationNightlyJob`의 네 번째 단계로 넣는다. 다른 단계와 순서 관계가 없어 맨 뒤다.
- **30분 주기**: 새 `LiveRecommendationRefreshScheduler`. `fixedDelay` 30분, `initialDelay` 5분(다른 스케줄러와 같은
  방식, 배포 직후에도 5분 뒤 캐시가 찬다). 스케줄러 스레드는 **전용 단일 스레드 실행기에 작업을 넘기기만** 하고 바로
  돌아온다. 경매 마감·라이브 자동 시작이 밀리지 않는다.
- 야간 단계와 30분 실행이 겹치면 나중 것은 건너뛴다(배치 안의 실행 중 플래그).
- 다중 인스턴스 잠금은 없다(backend 1대 전제, CH004와 같음).

### 4. 홈 조회 API — `GET /api/home/live-recommendations?size=8`

회원 전용(비로그인 401, 온보딩 미완료 403 — `/api/home/recommendations`와 같다). `size` 1~20, 기본 8. AI 미호출.

채우는 순서. 모든 단계에서 종료·취소 라이브, 본인 방송, 이미 담은 라이브를 뺀다.

1. 개인화 캐시(순위순). 서빙 시점에 라이브 상태를 다시 읽어 `LIVE`·`SCHEDULED`만 남긴다.
2. `FOLLOWING` — 팔로우한 판매자의 라이브. 진행 중 먼저(최근 시작순), 그다음 예정(임박순).
3. `LIVE_NOW` — 진행 중. 시청자 많은 순(최근 시작 50건 안에서 정렬, 동률은 최근 시작순).
4. `UPCOMING` — 예정(예약 시각이 지나지 않은 것), 임박순.

응답(`ApiResponse` 봉투 안):

```jsonc
{
  "items": [
    {
      "live": { /* 기존 LiveCardResponse 그대로 */ },
      "reason": {
        "type": "WISH",            // BID·TRYON·WISH·PURCHASE(개인화) / FOLLOWING·LIVE_NOW·UPCOMING(폴백)
        "matchType": "EXACT",      // EXACT: 근거 상품 그 자체가 편성됨, SIMILAR: 비슷한 상품이 편성됨, 폴백은 null
        "anchorProductId": 101,    // 근거 상품(회원이 찜·시착·입찰·구매한 상품). 폴백은 null
        "anchorProductName": "리바이스 501 데님",  // 삭제됐으면 null
        "matchedProductId": 101,   // 그 방송에 편성된 맞는 상품. 폴백은 null
        "matchedProductName": "리바이스 501 데님"  // 삭제됐으면 null
      }
    }
  ]
}
```

- `matchType`은 `matched_product_id == anchor_product_id`면 `EXACT`, 아니면 `SIMILAR`다. FE가 id를 직접 비교하지
  않아도 되게 BE가 내려준다.
- 상품 추천의 `RecommendationReasonResponse`와 필드 이름(`type`·`anchorProductId`·`anchorProductName`)을 맞췄다.
  DTO는 따로 둔다(폴백 값과 `matched*`가 다르다).
- 결과가 0건이면 `items: []`다(FE가 섹션을 숨긴다).

### 5. 코드 배치

- `global/client`: `AiClient.getPersonalizedLiveRecommendations` + 요청·응답 DTO 2종(snake_case 매핑).
- `recommend`: 엔티티·리포지토리, `LiveRecommendationCacheService`(회원 1명 교체), `LiveRecommendationBatch`
  (대상 라이브·회원 순회·중단·정리), `LiveRecommendationRefreshScheduler`, 야간 잡에 단계 추가.
- `home`: `HomeLiveRecommendationController`·`Service`, 응답 DTO 3종, 읽기 전용 `HomeLiveQueryRepository`
  (팔로우 판매자 라이브 질의. 라이브·팔로우 담당 파일을 건드리지 않으려고 CH004처럼 따로 둔다).
- 문서: `BE/docs/db`(schema.sql·erd.md 인덱스 표·테이블 수), `BE/README.md` 디렉터리 절, `docs/APIs.md` 홈 표.
- AI·FE 코드는 고치지 않는다. FE 요청 문서(046)는 이미 있으므로 확정된 경로·필드는 구현 후 정리해 전달한다.

### 범위 밖

- 라이브 시작·편성 변경 직후 즉시 갱신(이벤트). 30분 주기로 충분한지 운영에서 본 뒤 정한다.
- 호스트당 노출 상한. 한 판매자가 동시에 여는 라이브는 적다.
- `@Scheduled` 스레드 풀 구성 변경. 이번에는 30분 잡만 전용 실행기로 뺀다.

## 배포 순서

AI 엔드포인트가 운영에 있어야 캐시가 찬다(develop-AI → main). BE가 먼저 나가도 AI 호출 실패는 캐시를 건드리지
않으므로 장애는 없고, 홈은 폴백(팔로우·진행 중·예정)만 내려간다.

## 요청 문서 정리

050은 develop-AI에 있어 이 브랜치에서 지울 수 없다. 반영이 끝나면 알리고 요청자가 지운다.

## 구현 목록

- [x] Jira 작업 생성(에픽 `S15P11A108-206`, 라벨 BE) — `S15P11A108-617`
- [x] `AiClient` 메서드 + DTO 2종 + 직렬화 테스트
- [x] `personalized_live_recommendation` 엔티티·리포지토리
- [x] `HomeLiveQueryRepository`(팔로우 판매자 라이브) + DB 테스트
- [x] `LiveRecommendationCacheService` + 테스트(대상 수집 200·100 상한, 편성 없는 라이브 제외, 교체, none 삭제,
      실패 시 유지, 본인 방송 제외)
- [x] `LiveRecommendationBatch` + 테스트(대상 0개 미호출, 회원별 실패 격리, 연속 실패 중단, 겹침 건너뜀, 7일 정리)
- [x] 야간 잡 단계 추가 + 30분 스케줄러 + 테스트
- [x] `HomeLiveRecommendationController`·`Service`·DTO·Swagger + 테스트(종료·취소·본인 제외, 폴백 순서,
      `EXACT`/`SIMILAR`, 삭제된 상품 이름 null, 401·400·응답 형태)
- [x] 문서(`BE/docs/db`, `BE/README.md`, `docs/APIs.md`)
- [x] `/verify`
- [ ] 050 삭제 — develop-AI에 있는 문서라 요청자가 지운다. 반영은 끝났다

## 확인이 필요한 미결정 사항

> 2026-12-05 1~4 모두 제안대로 승인.

1. **경로·필드·폴백 이름.** 제안: 위 4절(`/api/home/live-recommendations`, `matchType: EXACT|SIMILAR`,
   폴백 `FOLLOWING`·`LIVE_NOW`·`UPCOMING`).
2. **30분 잡 구현.** 제안: 위 3절(`fixedDelay` + 전용 단일 스레드 실행기 + 겹침 건너뜀).
3. **`LIVE_NOW` 폴백 정렬.** 제안: 시청자 많은 순(CH043 그림대로). 기존 `liveNow`의 최근 시작순과 다르게 해
   추천 섹션이 같은 목록의 반복이 되지 않게 한다.
4. **30분마다 전 회원 재계산.** 회원 1명당 DB 질의 약 6회 + AI 1회다. 지금 규모에서는 그대로 두고, 느려지면
   "대상 라이브 집합이 바뀌지 않았으면 건너뛰기"를 더한다. 제안: 지금은 넣지 않는다.

## 구현 중 확인·변경한 것

1. **갱신 대상 라이브 질의는 새로 만들지 않았다.** `LiveRepository`에 이미 있는 두 질의(진행 중 최근 시작순,
   `scheduled_at ≤ 기준 시각` 임박순)로 충분해서 `HomeLiveQueryRepository`에는 팔로우 판매자 라이브 질의만 뒀다.
   대상 수집(`loadLineups`)은 `LiveRecommendationCacheService`에 있다.
2. **추천할 남의 방송이 하나도 없는 회원**(대상 라이브가 전부 본인 방송)은 AI를 부르지 않고 캐시만 비운다.
   AI 계약이 라이브 1개 이상을 요구해서다.
3. **결과 구분값은 상품 추천의 `RefreshOutcome`을 같이 쓴다**(SUCCESS·NONE·FAILED 뜻이 같다).
4. **30분 스케줄러의 전용 실행기**는 스케줄러 클래스가 직접 만들고(`live-recommend-refresh` 데몬 스레드 1개)
   종료 시 닫는다. 테스트는 실행기를 주입하는 패키지 전용 생성자를 쓴다.
5. **팔로우 폴백은 예약 시각이 지난 예정 방송도 담는다**(팔로잉 홈과 같다). `UPCOMING` 폴백은 홈
   `scheduledLives`처럼 지난 예정을 뺀다.
6. `BE/docs/db/README.md`의 테이블 수를 30으로 고치고 `data-dictionary.md`에 새 테이블을 더했다.
7. **로컬 검증**은 CH004 때처럼 `eclipse-temurin:21-jdk-jammy` 컨테이너에서 `be-test` 스크립트를 돌렸다
   (MinIO는 `cgr.dev/chainguard/minio`로 대신).
