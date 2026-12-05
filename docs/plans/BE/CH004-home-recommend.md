# CH004 회원 홈 개인화 추천 — 야간 배치·캐시·홈 서빙·임베딩 삭제 호출 (REC-001)

> 상태: **승인 (2026-12-04) — 1단계 병합(#9), 2단계 병합(#11), 3단계 구현 완료(PR 전)**
> 에픽 `[REC] 추천`(`S15P11A108-206`). Jira 작업은 승인 후 단계별로 만든다.
> 근거 명세: `docs/requests/BE/047-personalized-recommendation.md`(구현 수준), `docs/requests/BE/049-quality-inspection-recovery.md` 5번.
> AI 쪽 설계: `docs/plans/AI/CH035-personalized-rec-clip.md`, `docs/plans/AI/CH038-rec-eval-cleanup.md`.
> 리팩토링 기간에는 BE 담당 없이 한 사람이 구현한다(047 머리말). 구현은 `BE/` 폴더에서 연 세션에서 한다
> (루트 세션은 훅이 `BE/` 수정을 막는다). `BE/CLAUDE.md` 규칙을 따른다.

## 배경/목표

회원 홈의 추천 영역은 지금 "팔로우한 판매자의 상품"으로 대신 채워져 있다. AI가 의류 임베딩으로 회원별
추천 후보를 계산하는 API를 이미 갖췄으므로(develop-AI 병합), BE가 야간 배치로 결과를 캐시하고 홈에서
서빙한다. **홈 조회 경로는 AI를 부르지 않는다**(유사 상품 CH034와 같은 원칙). 상품 삭제 시 AI 임베딩도 지운다.

## 확인한 사실 (origin/develop-BE, 2026-12-04)

047은 develop-AI에 있는 BE 사본을 보고 썼다. develop-BE와 대조한 결과, 047의 계약과 순서는 그대로 쓰고
아래 차이만 반영한다. develop-BE와 main의 `BE/`는 같다(어느 쪽에도 없는 커밋 0).

| # | 047의 가정 | 실제 | 반영 |
| --- | --- | --- | --- |
| 1 | `ELIGIBLE_STATUSES` 공용 상수 | `SimilarProductCacheScheduler`·`SimilarProductQueryService`에 각각 `private static final`로 중복 | 공용 상수로 한 번 뽑는다(미결정 1) |
| 2 | `findBySaleStatusOrderByCreatedAtDesc`는 `ProductRepository` | `home/repository/HomeProductQueryRepository`에 있음(`Pageable` 인자) | 그것을 쓴다 |
| 3 | `HomeService.collectDescendantIds` 재사용 | `private` 메서드 | 카테고리 하위 id 계산을 `home` 패키지의 작은 컴포넌트로 뽑아 둘이 같이 쓴다 |
| 4 | 상품 삭제 흐름 | `ProductCommandService.deleteProduct` → `product.softDelete()`(유일한 호출처). AI 호출 없음, `AiClient` 의존 없음 | 이벤트로 분리(3단계) — 서비스에 `AiClient`를 직접 넣지 않는다 |
| 5 | 입찰 신호 | `Bid.status`(ACTIVE/OUTBID/WON/LOST)가 있으나 전부 "원했다"는 신호 | 상태로 거르지 않는다. 낙찰은 047대로 `winner_id`로 뺀다 |
| 6 | 나머지(AiClient 형태, `ai.read-timeout` 5s, DTO 관례, `SimilarProductCandidate` 형태, 주문·시착·찜 엔티티, 관심사 엔티티, `ProductCardAssembler.toCards` 순서 유지, `FollowingController` 인증 방식, 비로그인 401, `ChatRagDocumentCleanupHook` 패턴) | 047과 같음 | - |

047의 어느 항목도 develop-BE에 아직 구현돼 있지 않다.

## 작업 내용

세 단계로 나눠 각각 PR 하나로 반영한다. 단계마다 `/verify`(CI `be-test`)를 통과시킨다.

### 1단계 — AI 호출과 야간 배치 (047 0·1·2절)

- `AiClient`에 후보 동기화·개인화 조회 메서드 2개와 DTO record를 더한다. 예외는 지금처럼 호출 쪽이 잡는다.
- 노출 판매상태 목록을 공용 상수로 뽑고 기존 두 곳이 그것을 쓰게 한다(값은 그대로).
- 새 `recommend` 패키지에 야간 잡 하나를 두고 03:00 cron을 여기로 모은다. 순서는 후보 동기화 → 유사 상품 캐시
  (기존 스케줄러의 `@Scheduled`만 떼고 `refreshAll()` 호출) → 개인화 캐시. 단계 실패는 로그만 남기고 다음 단계로 간다.
- 개인화 캐시: 최근 90일 신호가 있는 회원마다 신호 4종(구매·입찰·시착·찜)을 모아 100건, 제외 목록 500건 이내로
  AI를 부르고, 회원 1명 = 트랜잭션 1개로 `personalized_recommendation`을 교체한다. AI 실패 시 기존 캐시 유지,
  `none`이면 삭제, 끝에 7일 지난 행 정리. 시각은 오프셋을 붙여 보낸다.
- 캐시 테이블 엔티티·리포지토리와 `BE/docs/db` 문서(README 절차대로), `BE/README.md` 디렉터리 절 갱신.

### 2단계 — 홈 서빙 API (047 3절)

- `GET /api/home/recommendations?size=8`(회원 전용, 1~20). `home` 패키지의 컨트롤러·서비스, 읽기 전용, AI 미호출.
- 개인화 캐시 → 관심사(INTEREST) → 인기(POPULAR, 최근 30일 찜 수) → 최신(LATEST) 순으로 채운다. 단계마다
  팔린·삭제된·본인·찜한·중복 상품을 빼고 판매자당 2건까지만 담는다.
- 응답은 기존 카드 DTO를 감싸고 추천 근거(`type`, 앵커 상품 id·이름)를 붙인다. Swagger 문서화(`swagger` 스킬).
- 인기 쿼리 하나를 새로 만든다.

### 3단계 — 상품 삭제 시 AI 임베딩 삭제 (049 5번)

- `deleteProduct`가 삭제 이벤트를 발행하고, 커밋 후(`@TransactionalEventListener(AFTER_COMMIT)`) 훅이
  `DELETE /recommend/products/{id}/embedding`을 부른다. 실패는 warn 로그만 남긴다(멱등이라 재시도 없이도 다음
  배치의 후보 동기화가 추천에서 빼 준다). `ChatRagDocumentCleanupHook`과 같은 형태다.

### 범위 밖

- 047 5절(행동 직후 갱신 이벤트) — 1~3단계가 안정된 뒤 따로 계획한다. → `CH006-recommend-refresh.md`
- 다중 인스턴스 잠금(ShedLock). backend 1대 전제는 그대로다.

## 배포 순서

1. AI 엔드포인트 3개가 운영에 있어야 한다: develop-AI → main(`[DEPLOY] develop-AI → main`)이 먼저다.
   BE 배치는 AI 실패 시 캐시를 건드리지 않으므로, 순서가 바뀌어도 장애는 없고 추천이 비어 폴백만 나간다.
2. BE 1·2단계 병합 → FE 연결(`docs/plans/FE/CH003-home-recommend.md`).
3. 3단계는 AI 삭제 API가 운영에 있으면 언제든 된다.

## 요청 문서 정리

- 047: 1·2단계 반영 후 삭제한다(5절은 범위 밖으로 이 계획에 남겼으므로 문서에 남기지 않는다).
- 049: 5번만 덜어낸다. 1~4번(품질검수 유실 복구 등)은 남긴다.

## 구현 목록

### 1단계
- [x] Jira 작업 생성(에픽 `S15P11A108-206`, 라벨 BE) — `S15P11A108-608`
- [x] `AiClient` 메서드 2개 + DTO 4종(snake_case 매핑) + 단위 테스트
- [x] 노출 판매상태 공용 상수 추출, 기존 두 클래스 교체(기존 테스트 통과 유지)
- [x] `recommend` 패키지: 야간 잡(실행 순서·단계별 실패 격리), 신호 수집(4종·100건·오프셋), 제외 목록(500건), 회원별 저장
- [x] `personalized_recommendation` 엔티티·리포지토리, `BE/docs/db` 문서, `BE/README.md`
- [x] 047 4절의 배치 테스트 7종
- [x] `/verify`

### 2단계
- [x] Jira 작업 생성 — `S15P11A108-610`
- [x] 카테고리 하위 id 계산 공용화(`HomeService`와 공유) — `home/service/CategoryTree`
- [x] 인기 상품 쿼리
- [x] `HomeRecommendationController`·`Service`, 응답 DTO, Swagger
- [x] 047 4절의 서빙 테스트 4종 + 컨트롤러 테스트(401, 400, 응답 형태)
- [x] `/verify`
- [ ] 047 삭제 — 이 브랜치(develop-BE)에 없는 문서라 main 배포·SYNC 뒤 정리한다. 1·2단계 반영은 끝났다

### 3단계
- [x] Jira 작업 생성 — `S15P11A108-612`
- [x] 상품 삭제 이벤트 + 커밋 후 훅 + `AiClient.deleteProductEmbedding` + 테스트(커밋 후 호출, 예외 삼킴)
- [x] `/verify`
- [ ] 049에서 5번 덜어내기 — 이 브랜치(develop-BE)에 없는 문서라 main 배포·SYNC 뒤 정리한다. 반영은 끝났다

## 확인이 필요한 미결정 사항

> 2026-12-04 1~4 모두 제안대로 승인.

1. **노출 판매상태 상수 위치.** 제안: `SaleStatus` enum에 `public static final Set<SaleStatus> LISTED`로 둔다.
   enum 옆이라 찾기 쉽고 새 클래스가 필요 없다. 기존 스케줄러 테스트가 목록 값을 직접 확인하므로 값과 순서는
   그대로 둔다.
2. **브랜치.** 제안: `feat/206-home-recommend-be`(develop-BE 기준) 하나에 세 단계를 쌓고, 단계마다 PR을 낸다
   (앞 PR 병합 후 리베이스).
3. **시착 신호의 `status = SUCCESS`.** 엔티티(`TryOnResult.status`)에는 있고 `BE/docs/db/schema.sql`에는 없다.
   운영은 `ddl-auto: update`라 엔티티 기준으로 쓴다. 1단계에서 `schema.sql`도 맞춘다.
4. **"팔로우한 판매자의 상품".** BE 쪽 `/api/home/following`은 그대로 둔다(FE가 팔로우 판매자 목록에 계속 쓴다).

## 구현 중 확인·변경한 것

### 1단계 착수 시 (2026-12-04)

1. **`SaleStatus.LISTED`(Set)과 기존 스케줄러 테스트.** `SimilarProductCacheSchedulerTest`는
   `findIdsBySaleStatusIn(List.of(...))`로 stub한다. `Set`은 `List`와 equals가 성립하지 않아 그대로는 stub이
   맞지 않는다. 상수는 `EnumSet` 기반 불변 Set(순회 순서 = enum 선언 순서 = 기존 순서)으로 두고, 테스트 인자만
   `EnumSet.of(같은 세 값)`으로 바꿔 값 검증은 그대로 유지한다.
2. **`schema.sql`의 `tryon_result`.** `status`만이 아니라 `result_image_url`·`job_id`·`fit_title`·
   `fit_description`도 빠져 있고, `image_key`는 엔티티에서 nullable인데 문서는 NOT NULL이다. 미결정 3대로
   엔티티에 모두 맞춘다.
3. **`similar_product_candidate`도 `BE/docs/db`에 없다**(CH034 때 누락). 이번 범위는 `personalized_recommendation`
   추가뿐이라 그대로 두고 여기 기록만 한다.
4. **신호 질의 위치.** 047은 각 도메인 리포지토리를 가정했으나, 네 도메인 질의를 `recommend/repository/
   RecommendSignalQueryRepository`(읽기 전용 `Repository`) 하나에 모았다. `HomeProductQueryRepository`와
   같은 이유(다른 담당 파일과 병합 충돌 방지)다.
5. **"낙찰받은 경매는 BID가 되지 않는다" 테스트는 DB 테스트다.** 조건이 JPQL 안에 있어 Mockito로는 검증할 수
   없으므로 `RecommendSignalQueryRepositoryTest`(`@SpringBootTest`, `@Transactional` 롤백)로 확인한다. 시착
   `SUCCESS`·삭제 조건도 같은 테스트에서 본다. 나머지 6종은 047대로 Mockito 단위 테스트다. 그 밖에 AiClient
   직렬화(`MockRestServiceServer`), 후보 동기화 0건 생략, 회원별 실패 격리·7일 정리 테스트를 더했다.
6. **`personalized_recommendation.computed_at`은 `TIMESTAMP`**다(047·엔티티 DDL과 같음). `schema.sql`의 다른
   테이블은 `TIMESTAMPTZ`를 쓰지만 이 캐시는 엔티티 기준으로 맞췄다. FK가 없어 ERD 다이어그램은 고치지 않고
   `erd.md` 5절 인덱스 표에만 추가했다. `BE/docs/db/README.md`의 테이블 수(25, 이미 어긋나 있었음)를 29로 고쳤다.
7. **`BE/README.md` 담당 분배 블록에는 `recommend/`를 넣지 않았다.** 리팩토링 기간 담당자가 정해지지 않아서다.
8. **로컬 검증 환경.** 이 PC에는 JDK 21이 없어 CI와 같은 `eclipse-temurin:21-jdk-jammy` 컨테이너로 `be-test`
   스크립트를 돌렸다. CI의 `minio/minio:RELEASE.2025-09-07T16-13-09Z`는 Docker Hub에서 더 이상 받을 수 없어
   (pull access denied) 같은 MinIO 서버의 `cgr.dev/chainguard/minio`로 대신했다. **GitLab 러너에 캐시가 없으면
   CI `be-test`도 같은 이유로 실패할 수 있다** — CI 설정 변경은 이 계획 범위 밖이라 기록만 한다.

### 2단계 (2026-12-04)

1. **컨트롤러 테스트는 `@WebMvcTest`가 아니라 `@SpringBootTest` + `webAppContextSetup`**이다. Spring Boot 4 모듈러
   테스트에서 `@AutoConfigureMockMvc` 계열을 쓸 수 없어 다른 홈 컨트롤러 테스트와 같은 방식으로 실제 시큐리티
   필터 체인을 끼웠다.
2. **온보딩 미완료 회원은 403**(`OnboardingRequiredFilter` 화이트리스트 밖)이다. `/api/home/following`과 같다.
3. **폴백 후보 수.** 단계마다 `size × 5`건을 읽어 본인·찜·판매자 상한으로 거른다. 노출 상품이 그보다 적거나 한
   판매자에게 몰려 있으면 `size`보다 적게 나갈 수 있다(빈 목록은 노출 상품이 하나도 없을 때뿐).
4. **관심 브랜드 일치**는 JPQL `lower(p.brand) in :lowerBrandNames`로 했다(상품 브랜드는 자유 입력 문자열).
   인기·브랜드 질의는 `HomeProductQueryRepositoryTest`(실제 DB)로 정렬·삭제 제외·대소문자 무시를 확인했다.
5. **카드 조립의 찜 여부는 상품마다 질의한다**(`ProductCardAssembler.wishedFor`, 기존 동작). 추천은 최대 20건이라
   그대로 두었다.
6. `docs/APIs.md` 홈 표에 `/home/recommendations`(REC-001)를 추가했다.

### 3단계 (2026-12-04)

1. **AI 삭제 엔드포인트는 develop-AI에만 있다**(`AI/app/recommend/personalize/router.py`, main에는 아직 없음). 049
   5번 본문은 "AI 엔드포인트는 아직 없다"로 남아 있으나 AI 쪽은 이미 구현됐다. develop-AI → main 배포 전에 BE가
   먼저 나가면 삭제 호출이 404로 실패해 warn 로그만 남는다. 상품 삭제는 막히지 않고, 삭제 상품은 다음 배치의
   후보 동기화로 추천에서 빠진다.
2. **이벤트는 `product/service/ProductDeletedEvent`**에 두고, 리스너는 `recommend/service/ProductEmbeddingCleanupHook`
   이다. 상품 서비스는 `AiClient`를 모른다. `ProductCommandService` 생성자에 `ApplicationEventPublisher`가 늘어
   `ProductCommandServiceTest`의 수동 생성도 고쳤다.
3. **커밋 후 호출 테스트는 실제 트랜잭션으로 본다**(`ProductEmbeddingCleanupHookIntegrationTest`). 상품 삭제가
   커밋되면 호출되고, 커밋 전·롤백 시에는 호출되지 않는다. `AiClient`는 `@MockitoBean`이다.

