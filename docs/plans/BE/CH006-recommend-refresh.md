# CH006 추천 신호 행동 직후 회원 추천 캐시 갱신 (REC-001)

> 상태: **승인 (2026-12-05) — 구현 완료(PR 전)**
> 에픽 `[REC] 추천`(`S15P11A108-206`), 작업 `S15P11A108-620`.
> 근거: `docs/requests/BE/047-personalized-recommendation.md` 5절(main에 있음, develop-BE에는 없음).
> 선행: CH004(상품 추천 배치·캐시), CH005(라이브 추천 캐시·30분 잡). 둘 다 병합됐다.
> 브랜치: `feat/206-recommend-refresh-be`(develop-BE 기준).

## 배경/목표

상품 추천 캐시는 야간(03:00)에만, 라이브 추천 캐시는 야간 + 30분 주기로만 다시 계산된다. 그래서 회원이
찜·입찰을 해도 홈 추천은 다음 주기까지 그대로다. 추천 신호가 바뀌는 행동이 커밋되면 **그 회원 한 명**의
두 캐시를 비동기로 다시 계산한다. 계산은 배치가 쓰는 회원 단위 갱신을 그대로 쓰고, AI 계약·코드와 홈 조회
경로·응답은 바꾸지 않는다.

## 확인한 사실 (origin/develop-BE, 2026-12-05)

| 사실 | 위치 | 설계에 주는 영향 |
| --- | --- | --- |
| 회원 1명 갱신이 이미 있다. 둘 다 `@Transactional` 안에서 AI를 부른다(호출 동안 DB 커넥션을 쥔다) | `PersonalizedRecommendationCacheService.refresh(memberId, computedAt)`, `LiveRecommendationCacheService.refresh(memberId, lineups, computedAt)` | 그대로 부른다. 동시 실행 수 = 쥐는 커넥션 수라 스레드 수를 작게 둔다(Hikari 기본 10) |
| 두 갱신은 "회원 행 전부 삭제 → 새 행 저장"이다. `(member_id, rank)` 유일 제약이 없다 | 두 캐시 엔티티 | 같은 회원을 두 곳에서 동시에 교체하면 행이 두 벌 남을 수 있다. 회원 단위 잠금이 필요하다(4절) |
| 30분 잡과 야간 라이브 단계는 서로 겹침을 건너뛴다. 상품 배치에는 겹침 방지가 없다 | `LiveRecommendationBatch.running` | 회원 단위 잠금을 두 배치 루프에도 건다 |
| 라이브 대상이 없으면 배치는 회원 갱신을 부르지 않고, 기존 캐시는 서빙에서 걸러진다 | `LiveRecommendationBatch.doRefreshAll` | 행동 갱신도 대상 라이브가 0개면 라이브 쪽을 건너뛴다(AI 미호출, 캐시 유지) |
| `@Scheduled`는 스레드 1개를 나눠 쓰고 경매 마감 스캐너가 1초마다 돈다 | `LiveRecommendationRefreshScheduler` 주석, `WebSocketConfig` | AI 호출은 전용 스레드에서만 한다. `@Scheduled`로 대기열을 훑지도 않는다 |
| `@EnableAsync`와 공용 `async-` 풀(2~4, 큐 100)이 있으나 지금 쓰는 곳이 없다 | `AsyncConfig` | 공용 풀을 쓰지 않고 전용 실행기를 둔다(3절) |
| 커밋 후 처리는 `@TransactionalEventListener(AFTER_COMMIT, fallbackExecution = true)` 패턴이 이미 있다 | `ProductEmbeddingCleanupHook`, `ChatRagDocumentCleanupHook` | 같은 패턴을 쓴다 |

### 신호가 바뀌는 지점 (`RecommendSignalQueryRepository` 기준)

| 신호 | 바뀌는 곳 | 대상 회원 | 스레드 |
| --- | --- | --- | --- |
| WISH 추가 | `WishService.wish` | 찜한 회원 | 요청 |
| WISH 해제 | `WishService.unwish`(행 삭제 → 신호·제외 목록에서 빠짐) | 찜한 회원 | 요청 |
| BID | `AuctionService.placeBid` | 입찰자 | 요청(경매 행 잠금 안) |
| TRYON(`SUCCESS`) | `TryOnResultService.saveResult`, `refreshStatus`에서 `complete()`가 불릴 때(조회 시 폴링으로 확정) | 시착한 회원 | 요청 |
| TRYON 삭제 | `TryOnResultService.deleteResult`(soft delete → 신호에서 빠짐) | 시착한 회원 | 요청 |
| PURCHASE(즉시 구매) | `OrderService.createOrder` | 구매자 | 요청 |
| PURCHASE(낙찰) | `AuctionCloseService.close`의 낙찰 분기(BID → PURCHASE로 바뀜) | 낙찰자 | 경매 마감 스캐너(`@Scheduled`) 또는 방송 종료 |
| PURCHASE 무효(환불) | `RefundService.reviewRefund` 승인(`markRefunded`) | 구매자 | 요청 |
| PURCHASE 무효(주문 취소) | **전이 코드가 없다**(`OrderStatus.CANCELED`로 바꾸는 곳 없음) | - | - |

## 작업 내용

### 1. 행동을 받는 방식 — 도메인 이벤트 하나

- `recommend/event/RecommendSignalChangedEvent(Long memberId)` 레코드 하나를 둔다. 위 표의 서비스가 트랜잭션
  안에서 `ApplicationEventPublisher.publishEvent`로 한 줄 발행한다(`ProductCommandService`의 삭제 이벤트와 같은 방식).
- 서비스에 추천 갱신기를 직접 넣지 않는 이유: 롤백된 행동이 갱신을 부르지 않게 하려면 어차피 커밋 후
  훅이 필요하고, 다섯 도메인이 `recommend` 서비스에 의존하지 않게 된다(이벤트 레코드만 안다).
- 받는 쪽 `RecommendRefreshListener`는 `@TransactionalEventListener(AFTER_COMMIT, fallbackExecution = true)`로
  **대기열에 회원 id를 넣기만** 한다(맵 연산 하나, AI·DB 없음). 입찰 요청과 경매 마감 스캐너 스레드에서도
  밀리는 시간이 거의 없다. 예외는 삼키고 warn 로그만 남긴다 — 행동은 이미 커밋됐다.
- 낙찰은 마감 트랜잭션 안에서 발행하므로 커밋 후 스캐너 스레드에서 대기열에 넣는다. AI는 부르지 않는다.

### 2. 묶는 방식 — 회원별 고정 창 30초

- 회원의 첫 행동이 오면 30초 뒤 실행을 하나 예약한다. 예약이 있는 동안 같은 회원의 행동은 **흡수**된다
  (예약을 미루지 않는다). 실행 시점에 DB를 다시 읽으므로 창 안의 행동이 모두 반영된다.
- 실행이 시작되면 예약을 지운다. 실행 중에 온 행동은 새 30초 예약을 만든다(실행이 이미 읽은 뒤일 수 있다).
- 효과: 행동 후 최대 약 30초 + 계산 시간 안에 반영되고, 회원당 갱신은 30초에 최대 1번이다. 경매 막판에
  입찰을 몰아 해도 AI 호출은 회원당 30초에 상품 1 + 라이브 1번을 넘지 않는다.
- 미루는 방식(행동마다 타이머 재시작)은 계속 입찰하는 회원이 끝없이 밀려서 쓰지 않는다. 047의 60초 대신 30초를
  제안하는 이유는 "찜 → 홈으로 돌아감"에서 바로 보이게 하려는 것이다(아래 미결정 2).

### 3. 비동기 실행 — 전용 실행기 2스레드, 대기 상한 1,000명

- `RecommendRefreshScheduler`(가칭)가 `ScheduledThreadPoolExecutor`(스레드 2개, 데몬, 이름 `recommend-refresh-`)를
  직접 만들고 `@PreDestroy`에서 닫는다(`LiveRecommendationRefreshScheduler`와 같은 방식). 지연 실행과 계산을 같은
  실행기가 맡는다. 테스트는 실행기·지연을 주입하는 패키지 전용 생성자를 쓴다.
- 스레드 2개인 이유: 갱신 하나가 AI를 기다리는 동안 DB 커넥션을 쥔다. 2개면 커넥션 풀(10)을 많아야 2개 쓰고,
  AI 서버에도 동시 2건까지만 간다. 갱신 1건이 보통 1초 안팎이라 분당 100명 이상을 처리한다.
- **대기 상한**: 예약된 회원이 1,000명이면 새 회원은 넣지 않고 버린다(이미 예약된 회원의 행동은 원래 흡수되므로
  영향 없음). 버린 수는 1분에 한 번만 warn 로그로 남긴다. 버린 회원은 다음 30분 잡(라이브)·야간 배치(상품)가
  계산한다. 실행기 내부 큐는 예약 수 = 회원 수로 묶이므로 따로 상한을 두지 않는다.
- 회원 1명 실행 순서:
  1. 회원 잠금을 얻는다(4절). 못 얻으면 30초 뒤로 다시 예약하고 끝낸다.
  2. 상품 추천 `refresh(memberId, now)`.
  3. 대상 라이브 `loadLineups(now)` — 0개면 라이브 쪽은 건너뛴다(AI 미호출, 기존 캐시 유지).
     아니면 `refresh(memberId, lineups, now)`.
  4. 잠금을 푼다. 2·3은 각각 예외를 잡아 서로 막지 않는다. 실패하면 기존 캐시가 남고 다음 주기가 다시 계산한다
     (두 `refresh`가 이미 그렇게 동작한다). 재시도하지 않는다.
- AI 장애 방어: 연속 실패 시 일정 시간 건너뛰는 회로 차단기는 두지 않는다. 회원당 30초에 1번, 동시 2건이 상한이라
  장애 중에도 부하가 묶인다(미결정 5).

### 4. 배치와 같은 회원을 동시에 교체하지 않기 — 회원 단위 잠금

- `RecommendMemberLock`(가칭, 메모리 `ConcurrentHashMap` 키 집합)에 `tryLock(memberId)`/`unlock(memberId)`을 둔다.
  한 회원의 두 캐시를 하나의 잠금으로 묶는다.
- 쓰는 곳 세 군데:
  - 행동 갱신(3절): 못 얻으면 30초 뒤 다시 예약 — 배치가 행동 커밋 전 신호로 계산했을 수 있어서다.
  - `PersonalizedRecommendationBatch` 회원 루프: 못 얻으면 그 회원을 건너뛴다(지금 행동 갱신이 최신 신호로
    계산 중이다). 로그 집계에 `skipped`를 더한다.
  - `LiveRecommendationBatch` 회원 루프: 같다. 건너뜀은 연속 실패 수에 넣지 않는다.
- 잠금은 트랜잭션 바깥(루프·실행기)에서 잡는다. 메모리 잠금이라 backend 1대 전제다(CH004·CH005와 같음).

### 5. 바꾸지 않는 것

- 홈 조회(`HomeRecommendationService`, `HomeLiveRecommendationService`)와 응답 DTO.
- AI 계약·코드, FE 코드. 요청 문서는 필요 없다.
- 30분 잡·야간 배치의 주기와 순서.

### 범위 밖

- 다중 인스턴스 대응(공유 잠금·공유 대기열).
- 라이브 시작·편성 변경 직후 갱신(CH005 범위 밖 그대로).
- 대기열을 재시작 후에도 남기는 것 — 재시작 때 대기 중이던 회원은 다음 배치가 계산한다.

## 구현 목록

- [x] Jira 작업 생성(에픽 `S15P11A108-206`, 라벨 BE) — `S15P11A108-620`
- [x] `RecommendSignalChangedEvent` + 발행 지점(승인된 목록대로) + 각 서비스 테스트에 발행 검증
      (생성자에 `ApplicationEventPublisher`가 늘어 수동 생성 테스트 6개를 고쳤다)
- [x] `RecommendMemberLock`
- [x] 묶기·실행기(`RecommendRefreshScheduler`) + 테스트: 창 안 행동 1번으로 묶임, 실행 중 행동은 재예약,
      대상 라이브 0개면 라이브 AI 미호출, 한쪽 실패가 다른 쪽을 막지 않음, 잠금 실패 시 재예약, 상한 초과 시 버림,
      실행기 종료 시 예외 없음, 실제 스레드에서 요청이 계산을 기다리지 않고 같은 회원이 겹쳐 계산되지 않음
- [x] `RecommendRefreshListener` + 통합 테스트(커밋 후 예약, 커밋 전·롤백 시 미예약, 예약 예외가 행동을
      실패시키지 않음, 트랜잭션 밖 발행, 실제 찜·중복 찜·찜 해제 흐름)
- [x] 두 배치 루프에 잠금 적용 + 테스트(잠긴 회원 건너뜀, 연속 실패에 안 셈, 예외 후에도 잠금 해제)
- [x] `BE/README.md` 디렉터리 절(`recommend/event`), CH004 범위 밖의 "047 5절" 항목에 이 계획 링크
- [x] `/verify`

## 확인이 필요한 미결정 사항

> 2026-12-05 1~5 모두 제안대로 승인(시착 결과 삭제·낙찰 포함).

1. **받는 방식.** 제안: 1절(이벤트 레코드 하나 + 커밋 후 리스너는 대기열에 넣기만). 발행 지점은 위 표.
2. **묶는 간격.** 제안: 회원별 고정 창 **30초**(047은 60초). 60초로 하면 AI 호출은 절반이 되지만 "찜하고 홈으로
   돌아가면 바뀌어 있음"이 덜 보인다.
3. **실행기.** 제안: 전용 2스레드, 대기 상한 1,000명, 넘치면 버리고 다음 배치에 맡김.
4. **갱신 대상에 넣을지.**
   - 찜 해제: **넣는다**(신호와 제외 목록이 바뀐다. 안 넣으면 해제한 상품이 근거인 추천이 다음 날까지 남는다).
   - 환불 승인: **넣는다**(구매 신호가 빠진다. 드물어 부하 영향 없음).
   - 주문 취소: **해당 코드가 없다**(`CANCELED`로 바꾸는 곳이 없음). 취소 기능이 생기면 그때 한 줄 발행을 더한다.
   - 시착 결과 삭제: **넣는다**(신호가 빠진다. 요청 범위 밖이라 따로 확인받는다).
   - 낙찰: **넣는다**(입찰 → 구매로 근거가 바뀐다. 스캐너 스레드에서는 대기열에 넣기만 한다).
5. **AI 장애 시 회로 차단기.** 제안: 넣지 않는다(3절의 상한으로 충분). 장애가 길어 warn 로그가 많아지면 그때 더한다.

## 구현 중 확인·변경한 것

1. **수동 생성 테스트는 6개**였다(`RefundServiceTest` 포함). 각 서비스 테스트에 성공 시 발행, 실패·거절·유찰 시
   미발행 검증을 더했다.
2. **시착 결과 삭제는 `SUCCESS`였던 결과만 발행한다.** 대기·실패 결과는 처음부터 신호가 아니다.
3. **낙찰 이벤트의 회원은 `auction.getWinnerId()`**다(마감 트랜잭션 안에서 발행, 커밋 후 스캐너 스레드는
   대기열에 넣기만 한다).
4. **리스너가 예외를 삼키는 것은 필수다.** AFTER_COMMIT 리스너의 예외는 커밋한 호출자에게 전파되므로, 통합
   테스트로 "예약이 실패해도 트랜잭션이 예외 없이 끝난다"를 확인했다.
5. **잠금 테스트의 유효성**은 잠금을 끈 변형으로 확인했다 — 잠금 충돌·실제 스레드 겹침 테스트 2개가 실패한다.
6. **로컬 검증**은 CH004·CH005처럼 `eclipse-temurin:21-jdk-jammy` 컨테이너에서 `be-test` 스크립트를 돌렸다
   (MinIO는 `cgr.dev/chainguard/minio`). 733개 테스트, 실패 0(스킵 3은 기존).

