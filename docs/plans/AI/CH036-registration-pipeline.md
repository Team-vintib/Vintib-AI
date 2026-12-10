# CH036 상품 등록 자동화 파이프라인 정비 (분류 → 품질검수 → 가격 → 임베딩)

> 상태: **1단계 승인됨·병합 (2026-12-03, PR #4)** — 1-A 측정과 그에 따른 연결만 남았다.
> **2단계 승인됨 (2026-12-08)** — 2026-12-03 초안을 코드와 다시 대조해 보완했고, 미결정 5~10은 제안대로 확정했다. 3단계는 방향만이다.
> Jira: 설계·요청 `S15P11A108-600`, 1-B `S15P11A108-602`, 1-A `S15P11A108-603`.
> 2단계 Jira: 설계·요청 `S15P11A108-627`, 2-A `S15P11A108-628`, 2-B `S15P11A108-629`, 2-C `S15P11A108-630`, 2-D `S15P11A108-631`.
> 구현은 `AI/` 폴더에서 연 세션에서 한다(루트 세션은 훅이 `AI/` 수정을 막는다).

## 배경/목표

상품 등록 화면의 AI 단계(분류·품질검수·착용컷·가격·임베딩)는 각자 동작하지만, 지금 동작이
잘못된 곳과 앞 단계 결과를 뒤 단계가 쓰지 않는 곳이 섞여 있다. 이 문서는 그것을
**틀린 것 → 끊긴 것 → 없는 것** 순서로 나눠 정비한다. 새 모델을 붙이는 작업이 아니라,
이미 있는 단계들이 서로 맞물리게 만드는 작업이다.

분류를 맨 앞에 두는 이유는 카테고리가 뒤 단계 전부의 입력이기 때문이다. 품질검수 지원 여부,
가격의 카테고리, 임베딩 생성 여부가 카테고리로 갈린다.

## 현재 흐름

```
사진 선택 ─▶ [사전업로드] 분류 job(카테고리·색상) ─▶ 폼 프리필
기본정보 입력 완료 ─▶ DRAFT 상품 생성 + 이미지 등록
   ├─▶ 품질검수 job(SAM3 + 하자 설명) ─▶ 부산물로 의류 임베딩 저장(pgvector)
   └─▶ 착용컷 job(대표 이미지)
판매자가 하자 확인·등급 선택 ─▶ 가격 job × 4(등급별) ─▶ 제출(PATCH)
```

실측은 수동 입력이고, 실측 스캔(`/measurement/scans`)은 워커가 전부 mock이며 BE·FE가 호출하지
않는다. 상품 설명 초안은 코드도 계획도 없다.

## 확인한 사실 (설계 근거)

| # | 사실 | 위치 |
| --- | --- | --- |
| 1 | 분류기는 배경을 제거한 크롭으로 학습했는데 워커는 원본 사진을 그대로 넣는다. 커밋 기본값은 mock이라 환경변수 없이 띄우면 폼에 아무것도 채워지지 않는다 | `worker/product_classifier_worker_example.py`, `worker/models/product_classifier/registry.py` |
| 2 | 분류 임계값의 근거는 N=17 리포트 하나다 | `worker/models/product_classifier/thresholds.py` |
| 3 | FE가 가격 job을 등급별로 4건 만든다. 시세 수집은 등급과 무관하고 등급은 중앙값에 계수만 곱한다. AI 동시 처리 상한은 2건이고 초과는 503이다 | `ProductRegistrationPage.vue`, `app/pricing/pricer.py`, `app/pricing/registry.py` |
| 4 | 등급별 대표 점수(S95/A82/B68/C50)는 FE 임시값이다 | `FE/.../productAiApi.ts` |
| 5 | 검수 결과는 FE가 폴링할 때만 BE에 저장된다. FE는 600초 뒤 포기하고(`QUALITY_INSPECTION_POLL_TIMEOUT_MS`, 120초는 분류 폴링), AI 결과는 1시간 뒤 만료되며, 만료 뒤의 404를 BE는 일시적 오류로 보고 `PENDING`을 유지한다. 재접수는 `NONE`일 때만 된다. 큐 항목 자체는 만료되지 않아 워커를 나중에 켜면 처리되지만, 그 뒤 1시간 안에 누군가 상태를 조회하지 않으면 결과는 다시 사라진다 | `ProductService.java`(`refreshQualityInspectionStatus`), `ProductImageService.java`, `app/gateway/router.py` |
| 6 | BE가 검수 job마다 히트맵과 하자 설명을 요청한다. 설명은 finding당 수 초다 | `AiClient.java`, `app/quality/schemas.py` |
| 7 | 임베딩은 품질검수가 성공해야만 생긴다. SAM3 미지원 카테고리(원피스·신발·가방·액세서리)는 BE가 검수 job을 만들지 않는다 | `ProductImageService.java`, `GarmentCategoryMapper.java` |
| 8 | 임베딩 삭제 경로가 없다. 사진을 바꾸면 FE가 새 DRAFT 상품을 만들고 옛 DRAFT의 임베딩은 남는다 | `embedding_store.py`, `docs/plans/FE/SY043` |
| 9 | 판매자는 등급을 직접 고른다. AI가 낸 `condition_score`/`condition_grade`는 등급 선택에도 가격에도 쓰이지 않고, 하자를 제외해도 점수는 그대로다 | `ProductRegistrationPage.vue` |
| 10 | 점수는 `100 − Σ감점`(하한 0)이고 감점은 finding 단위 순수 계산이다 | `worker/models/sam3/scoring.py` |
| 11 | BE는 검수 결과 원본과 판매자의 제외 목록을 둘 다 상품에 저장한다. 분류 결과는 저장하지 않는다(무상태 프록시) | `Product.java`, `ProductPreUploadService.java` |
| 12 | `base_color`는 지금 프롬프트에 영향을 주지 않는다. 조합 키만 달라지고 문구는 고정이다 | `worker/models/sam3/prompts.py::select_prompt_set` |
| 13 | (2단계 조사) 게이트웨이는 Redis만 쓴다. 워커가 `blpop`으로 job을 꺼내면 큐에서 사라지고 `result:{id}`에 `processing`만 남는다. 워커가 죽으면 job 본문이 없어져 재시도할 수 없고, 1시간 뒤 404가 된다. 리스·하트비트·`claimed_at`은 없다. 게이트웨이는 uvicorn 단일 프로세스다 | `app/gateway/router.py` `poll_job`·`submit_result`, `app/gateway/schemas.py`, `AI/Dockerfile` |
| 14 | (2단계 조사) 임베딩은 워커가 결과에 실어 보내고 게이트웨이가 `submit_result`에서 pgvector에 쓴다(BE 폴링과 무관). 그 결과 원본이 그대로 남아 BE가 512차원 벡터까지 `quality_inspection_result` JSONB에 저장한다. BE·FE는 이 필드를 읽지 않는다 | `router.py::_ingest_quality_embedding_result`, `quality_check_worker_example.py::_embed_first_garment` |
| 15 | (2단계 조사) 검수 요청의 `category`는 필수(SAM3 6종 enum)라 미지원 카테고리는 422다. 의류 검출 프롬프트는 카테고리와 무관한 `"clothing"`이다 | `app/quality/schemas.py::InspectionRequest`, `worker/models/sam3/prompts.py::GARMENT_PROMPT` |
| 16 | (2단계 조사) 점수→등급 경계는 워커에 있다: `GRADE_THRESHOLDS` S≥90·A≥75·B≥55·그 외 C. 감점 = 가중치 × 심각도 계수 × 상태 계수. finding별 감점은 결과에 실리지 않는다 | `worker/models/sam3/registry.py`, `worker/models/sam3/scoring.py` |
| 17 | (2단계 조사) FE는 검수 결과의 `condition_score`·`condition_grade`를 읽지 않고, 가격 요청에 대표 점수를 넣는다. 하자 제외는 `excludedQualityFindingKeys`로 BE에 저장된다. 관리자·내보내기 API는 BE에 없다 | `ProductRegistrationPage.vue` `buildInput`, `productApi.ts`, `Product.java` |
| 18 | (2026-12-08 확인) BE는 등록 화면에 검수 결과 원본 map을 그대로 내려준다(`ProductQualityInspectionResponse.result`). AI가 결과에 필드를 더하면 BE 변경 없이 FE에 닿는다. 상품 상세용 `AiQualityFindingResponse`만 필드를 골라 조립한다 | `ProductQualityInspectionResponse.java`, `productApi.ts::ProductQualityInspectionResultDto` |
| 19 | (2026-12-08 확인) 검수 워커는 `payload["category"]`를 바로 읽는다. 옛 워커가 `category` 없는 job을 받으면 예외 → 재시도 3회 → `dead_letter`다 | `worker/quality_check_worker_example.py::run_inference` |
| 20 | (2026-12-08 확인) BE 검수 트리거는 앞·뒤 사진(sortOrder 0·1)이 둘 다 있고 상태가 `NONE`일 때만 접수한다. 접수 경로는 `POST /quality/inspections`이고 `include_attention_maps`·`include_descriptions`를 둘 다 켜서 보낸다(049 4번 미반영) | `ProductImageService.java::triggerQualityInspectionJob`, `AiClient.java` |
| 21 | (2026-12-08 확인) 게이트웨이의 실패 보고 처리는 워커가 보낸 Job 사본의 `retry_count`로 재시도를 센다. `poll_job`은 동기 함수라 스레드풀에서 동시에 돈다 | `app/gateway/router.py::submit_result` |

**재확인(2026-12-08, `develop-AI` df9bc9ea).** 초안 기준 커밋(046e0668) 이후 `worker/`, `AI/app/quality`,
백필 스크립트, `infra-architecture.md`, BE 상품 코드, FE 상품 코드는 바뀌지 않았다. `app/gateway/router.py`는
채팅 답변 검사(CH042)만 추가됐고 `poll_job`·`submit_result`·`_expire_job`은 그대로다. 13~17번은 지금도 맞다.
BE 049와 FE 044는 아직 반영되지 않았다(요청 문서가 남아 있고, FE는 등급별로 가격을 4건 요청한다).

12번 때문에 "분류 색상을 품질검수 `base_color`로 넘긴다"는 이번 범위에서 뺀다. 연결해도
결과가 달라지지 않는다.

## 1단계 — 틀린 것 (이번 승인 대상)

### 1-A. 분류: 먼저 잰 뒤에 고친다

크롭을 넣으면 정확도가 실제로 오르는지 근거가 없다. 분류는 폼을 먼저 채우려고 가볍게 둔
단계라, SAM3를 앞에 붙여 느려지는 값을 치를 만한지 숫자로 확인한 뒤 결정한다.

1. **평가 스크립트**(`AI/validation/CLASS/` 아래). BE 공개 API로 노출 상품을 받아 판매자가
   지정한 카테고리·색상을 정답으로 삼고, 같은 사진을 원본과 SAM3 마스크 크롭 두 가지로
   분류해 비교한다. 지표는 소분류·대분류 top-1, 색상 top-1, 임계값 구간(autofill/suggest)별
   건수와 정밀도, 장당 지연이다. torch·SAM3·체크포인트가 필요하므로 **실행은 사용자가
   로컬에서 한다.**
2. **의류 크롭 공용화.** `Sam3Segmenter`의 의류 검출·크롭·마스킹을 하자 탐지 없이 부를 수
   있는 공개 메서드로 뺀다. 품질검수의 동작은 그대로다. 2단계의 임베딩 분리와 백필
   스크립트도 이 메서드를 쓴다(백필은 지금 더미 프롬프트로 하자 탐지까지 돈다).
3. **판정 후 연결.** 크롭이 이득이면 분류 워커에 전처리 옵션을 붙인다(환경변수, 기본은
   끔, 의류를 못 찾으면 원본으로 폴백). 이득이 없으면 연결하지 않고 결과만 기록한다.
   임계값(`thresholds.py`)도 같은 결과로 다시 잡는다.
4. 워커 실행 안내(`worker/README.md`, `.env.example`)에 실백엔드 환경변수를 명시한다.
   커밋 기본값 mock은 CI 때문에 유지한다.

### 1-B. 가격: job 하나로 등급별 가격표

- `PricingResult`에 `grade_prices`를 추가한다. 등급 S/A/B/C마다 대표 점수·계수·가격 범위·근거
  문장(`rationale`)을 담는다. 시세는 한 번만 모으고 같은 비교 매물에 등급별로 산정기를 다시 돌린다.
  `priced=false`면 빈 목록이다.
- 근거 문장까지 등급별로 두는 이유: FE는 판매자가 확정한 등급의 결과 원본을 `priceEstimateSnapshot`으로
  BE에 넘기고 상품 상세가 그것을 읽는다. 원본의 근거 문장에는 "컨디션 A(82점) 계수 1.05" 같은 등급별
  문장이 들어 있어서, FE가 확정 등급 항목으로 `price_range`·`rationale`·`condition`을 바꿔 넣어야
  스냅샷이 맞는다(FE 044). BE는 바꿀 것이 없다.
- 등급별 대표 점수를 `app/pricing/registry.py`로 옮겨 단일 출처로 만든다. 값은 지금 FE와
  같게 둬서 화면 숫자가 바뀌지 않게 한다(임의값이라는 성격은 그대로 주석에 남긴다).
- 기존 필드와 요청 형태는 그대로다. BE는 접수만 프록시하므로 바꿀 것이 없고, FE만 호출을
  1건으로 줄이고 `grade_prices`를 읽으면 된다.
- 테스트: 등급별 가격이 계수 순서대로 단조인지, 요청 등급의 `price_range`와 `grade_prices`의
  같은 점수 항목이 일치하는지, comps 부족 시 빈 목록인지.

### 1-C. 품질검수: 유실과 과부하 (BE·FE 요청)

AI 코드는 바꾸지 않는다. 아래를 요청 문서로 넘긴다.

- 만료(404)를 `FAILED`로 확정하고, `FAILED`·만료 상태에서 다시 검수를 걸 수 있게 한다.
- 사진 교체 시 새 DRAFT를 만드는 대신 같은 상품에 재검수를 건다(8번의 원인).
- 히트맵 요청을 끈다. 하자 설명은 유지하되 FE 폴링 한도를 실측 지연에 맞춘다(미결정 2).

### 1-D. 임베딩 삭제 경로

> **CH038로 이동(2026-12-03).** 같은 파일(`embedding_store.py`)을 고치는 추천 후속 작업과 묶었다.
> AI 구현은 `docs/plans/AI/CH038-rec-eval-cleanup.md` 1단계에서 한다. BE 요청(049 5번)은 그대로다.

- `DELETE /recommend/products/{product_id}/embedding` — 내부망 전용, 멱등(없어도 204).
  임베딩과 CH035의 추천 후보 행을 함께 지운다.
- BE에는 상품 삭제 시 호출을 요청한다. 방송 종료 시 문서를 지우는 기존 훅과 같은 형태다.
- `embedding_store.py`를 CH035 1단계가 먼저 고치므로 **CH035 1단계 뒤에 구현한다.**

## 2단계 — 끊긴 것 (2026-12-08 승인)

순서: **요청 문서(BE 052, FE 047)를 먼저 쓰고**, AI 작업은 2-A → 2-B → 2-C → 2-D 순으로 한다.
2-A는 AI 단독이고, 2-B·2-C는 AI 쪽을 먼저 넣어도 기존 호출자에게 영향이 없다(새 필드·새 모드는
기본값이 지금 동작과 같다). 요청 번호는 한 번 쓰고 지운 번호(BE 050·051, FE 045·046)를 피해 매겼다.

다른 파트 쪽 선행 관계:

- FE 047의 가격 점수(2-C 3번)는 **FE 044(가격 1건 호출)가 먼저** 반영돼야 한다.
- BE 052의 `embedding_only` 접수(2-B)는 **AI 게이트웨이와 검수 워커가 둘 다 새 버전일 때** 켠다(사실 19).

### 2-A. 처리 중 유실 job 회수 (AI 단독, 게이트웨이)

워커가 job을 꺼낸 뒤 죽어도 job 본문을 잃지 않게 **임대(lease)** 를 둔다. 워커 코드는 바꾸지 않는다.

- **접수 기록.** `poll_job`이 job을 꺼내 `processing`을 쓸 때, 같은 자리에서 Redis 해시
  `inflight:{feature}`에 `job_id → {"job": <Job JSON>, "lease_until": now + lease}`를 쓴다.
- **임대 시간.** feature별 상수 `PROCESSING_LEASE_SECONDS`(새 파일 `app/gateway/registry.py`). 초기값은
  `quality_check` 900초(하자 설명 포함, 미결정 2의 실측으로 다시 잡는다), `product_classifier`
  120초, `chat_rag` 60초(job 만료와 같게), 나머지 600초. 워커 하트비트는 두지 않는다(범위 밖).
  - 임대가 실제 처리 시간보다 짧을 때의 결과: 워커가 기능당 1대면 상태가 잠깐 `queued`로 보이고
    사본 하나가 큐에 남았다가 건너뛰어질 뿐이다(아래 "결과 제출"). 2대 이상이면 같은 job을 한 번 더 처리한다.
    결과 저장이 멱등이라 틀린 결과는 나오지 않는다. 그래서 초기값을 정밀하게 맞추지 않고 시작한다.
- **회수 시점 두 곳.**
  1. `poll_job`이 `blpop` 하기 전에 그 feature의 `inflight`를 훑어 임대가 지난 항목을 회수한다.
  2. `GET /ai/jobs/{id}`가 `processing`을 돌려주려는데 그 job의 임대가 지났으면 그 자리에서 회수하고
     `queued`를 돌려준다. 워커가 전부 꺼져 있어도 BE 폴링이 오래된 `processing`을 보지 않는다.
- **회수 규칙.** `HDEL`이 1을 돌려준 호출만 회수한다(중복 회수 방지, 단일 프로세스라 이걸로 충분).
  - job이 만료됐으면 기존 `_expire_job`(→ `failed`/`expired`, `chat_rag` 대기 해제).
  - `retry_count + 1 > MAX_RETRY`면 기존 실패 경로와 같이 `dead_letter` + `failed`(error `lease_expired`).
  - 그 외에는 `retry_count + 1`로 **큐 앞(`lpush`)** 에 다시 넣고 `queued`를 쓴다.
- **성공 보고.** `submit_result`는 `inflight`에서 지우고 지금처럼 저장한다. 이미 회수된 job의 결과가
  늦게 와도 받는다(결과 덮어쓰기·임베딩 upsert라 멱등). 큐에 다시 들어간 사본은 `poll_job`이 꺼낼 때
  결과가 이미 `success`면 건너뛴다.
- **실패 보고(2026-12-08 추가).** 지금 코드는 워커가 보낸 사본의 `retry_count`로 다시 큐에 넣는다(사실 21).
  회수된 job의 실패 보고가 늦게 오면 같은 job이 큐에 두 벌 생기므로, 보고를 아래처럼 가린다.
  - `inflight`에 항목이 있고 `retry_count`가 보고된 사본과 같다 → 지금처럼 처리하고 항목을 지운다.
  - 항목이 있는데 `retry_count`가 다르다(회수 뒤 다른 워커가 처리 중) → 무시하고 로그만 남긴다.
  - 항목이 없다 → 현재 상태가 `processing`이면 배포 전에 꺼내 간 job이므로 지금처럼 처리하고,
    그 외(`queued`·`success`·`failed`)면 무시한다.
- **바꾸지 않는 것.** `POST /ai/{feature}`와 품질검수 접수에 TTL을 붙이는 일(BE 049의 만료 처리로
  해결), 워커의 실패 보고 경로.
- **테스트**(`test_gateway_job_lease.py`, 기존 `redis_queue` 픽스처): 접수 시 `inflight` 기록, 임대
  경과 후 poll이 회수해 큐 앞에 넣음, 상태 조회가 회수해 `queued`를 돌려줌, 제출 시 `inflight` 삭제,
  회수 뒤 늦은 결과 수용과 사본 건너뛰기, 재시도 한도 초과 시 `dead_letter`, 만료 job 회수 시
  `expired`, 회수 중복 방지, 실패 보고 세 갈래(일치·불일치·항목 없음), 임대 상수가 모든 `FeatureType`을 덮는지.
- 문서: `AI/docs/infra-architecture.md` §6의 "알려진 한계"를 임대 방식 설명으로 바꾼다.

### 2-B. 임베딩 전용 모드 (AI + BE 요청)

SAM3 미지원 카테고리(원피스·신발·가방·액세서리)도 등록 시점에 임베딩을 만든다. 같은
`quality_check` 큐와 워커를 쓴다.

- **요청.** `InspectionRequest`에 `mode: "full" | "embedding_only"`(기본 `full`)를 추가한다.
  `embedding_only`일 때만 `category`를 생략할 수 있다(검증기). `full`의 요청 형태는 그대로다.
- **워커.** `embedding_only`면 사진마다 `crop_garment()`(1-A 공개 메서드, 카테고리 무관한
  `"clothing"` 검출)로 크롭하고, 첫 번째로 크롭된 사진을 임베딩한다. 어느 사진도 의류를 못 찾으면
  첫 사진 원본으로 임베딩한다. 하자 탐지·설명·점수는 하지 않는다. 결과:
  `{product_id, mode, garment_embedding, garment_embedding_model_id, embedding_source: "crop" | "full_image"}`.
  `full` 결과에도 `embedding_source`를 넣는다.
- **저장.** 게이트웨이의 기존 적재 경로(`_ingest_quality_embedding_result`)가 그대로 처리한다.
  카테고리는 지금처럼 BE `category_id`를 조회해 쓴다.
- **결과에서 벡터 빼기.** 적재를 시도한 뒤 `result:{id}`에 저장하는 결과에서 `garment_embedding`을
  지운다(모델 id·`embedding_source`는 남긴다). BE가 512개 실수를 JSONB에 저장하던 것이 없어진다.
  BE·FE는 이 필드를 읽지 않는다(사실 14).
- **BE 요청(052 1번).** `triggerQualityInspectionJob`에서 `GarmentCategoryMapper.resolve()`가
  비면 지금처럼 조용히 끝내지 말고 `mode=embedding_only`로 접수한다. 이 job은
  `qualityInspectionStatus`·job id를 저장하지 않는다(검수가 아니므로 화면 상태와 무관, 결과 폴링 불필요).
  - 사진은 있는 것만 보낸다(앞 사진 1장이면 된다, 뒤 사진을 기다리지 않아도 된다 — 사실 20).
  - 상태를 저장하지 않으므로 사진 등록 때마다 다시 접수될 수 있다. 같은 `product_id`는 덮어쓰기라
    결과는 같다. 중복을 줄일지는 BE 재량이다.
  - `include_attention_maps`·`include_descriptions`는 보내지 않거나 `false`로 보낸다(쓰지 않는다).
- **배포 순서.** AI 게이트웨이 → 검수 워커 → BE 순이다. 옛 워커가 `embedding_only` job을 받으면
  실패한다(사실 19). 워커는 팀원 노트북에서 돌므로 워커를 새 코드로 띄운 뒤 BE 052를 반영한다.
- **백필.** 기존 백필 스크립트(`AI/scripts/backfill_garment_embeddings.py`)가 더미 프롬프트로 하자 탐지까지 도는 것을 `crop_garment()` 기반으로
  바꾸는 일은 이 항목에 포함한다(같은 임베딩 경로).
- **테스트**: 스키마 검증(`full`은 category 필수, `embedding_only`는 생략 가능), 워커의
  `embedding_only` 경로(스텁 세그멘터: 크롭 성공·전부 실패 폴백), 게이트웨이 결과에서 벡터 제거와
  적재 호출 유지, 계약 테스트 갱신.

### 2-C. 검수 점수를 등급 선택과 가격에 연결 (AI + FE 요청)

- **결과에 실을 것(워커).** finding마다 `penalty`(소수 넷째 자리 — 둘째 자리로 자르면 FE 재계산 합이 경계에서 0.1점 어긋날 수 있다)와, 결과 최상위에
  `scoring: {"base": 100, "floor": 0, "grade_thresholds": [{"grade": "S", "min_score": 90}, {"grade": "A", "min_score": 75}, {"grade": "B", "min_score": 55}, {"grade": "C", "min_score": 0}]}`.
  값은 워커 registry가 단일 출처이고 FE는 상수를 갖지 않는다. `AI/app/quality/schemas.py`의
  `Finding.penalty`·`InspectionResult.scoring`은 선택 필드로 추가한다(옛 워커 결과도 통과).
- **FE 요청(047).**
  1. 검수가 끝나면 `condition_grade`를 등급 선택의 기본값으로 넣는다. 판매자는 바꿀 수 있다.
  2. 판매자가 하자를 제외하면 `max(0, 100 − Σ 남은 penalty)`를 소수 첫째 자리로 다시 계산하고
     `grade_thresholds`로 등급을 다시 낸다. 판매자가 등급을 직접 바꾼 뒤에는 덮어쓰지 않는다.
  3. 가격 요청(044의 1건 호출)의 `condition_score`: 선택 등급이 재계산 등급과 같으면 재계산 점수,
     다르면 선택 등급의 대표 점수(`grade_prices`의 `condition_score`). 등급표는 그대로 `grade_prices`를 쓴다.
  4. 제출 시 `conditionScore`에 3번의 점수를 보낸다(BE는 지금도 받는다).
  5. 검수 결과에 `scoring`이 없으면(옛 결과) 지금 동작을 유지한다.
- BE는 바꿀 것이 없다. 등록 화면은 결과 원본을 그대로 받는다(사실 18).
- **테스트**: 감점 합과 `condition_score`의 일치(하한 0 미적용 구간), 경계값 등급, 직렬화에
  `penalty`·`scoring` 포함, 계약 테스트 갱신.

### 2-D. 판매자 피드백 수용률 (AI 단독 측정 + BE·FE 요청 1건)

- **품질검수(AI 단독).** BE DB에서 읽기 전용 SQL로 `product.quality_inspection_result`의
  `findings[]`와 `excluded_quality_finding_keys`를 내보내고, 스크립트가 하자 유형 × 상태 × 심각도,
  신뢰도 구간별로 **수용률 = 1 − 제외 수 / 탐지 수**를 낸다. CH038 신호 추출과 같은 방식
  (`\pset format csv` + `\o`, 회원·상품 식별자 미포함, 출력 gitignore)이고 **실행은 사용자가 한다.**
  위치 `AI/validation/QUALITY/feedback-acceptance/`. 컬럼명은 엔티티(`Product.java`) 기준이며
  `BE/docs/db` 스키마와 대조는 BE 확인 필요로 표시한다. BE 내보내기 API는 요청하지 않는다.
- **분류(BE·FE 요청).** 분류 제안값은 어디에도 남지 않는다(사실 11). FE가 제출 때 받았던 제안
  (카테고리·색상과 신뢰도·구간)을 함께 보내고(047 2번), BE가 상품에 JSONB로 저장한다(052 2번).
  쌓이면 위 스크립트에 분류 수용률을 추가한다.
- **지금 낼 수 있는 숫자의 한계(2026-12-08 추가).** 수용률은 판매자가 등록 화면에서 하자를 제외한
  기록이 있어야 의미가 있다. 시드로 넣은 상품은 그 기록이 없을 수 있어서, 첫 실행은 "탐지 수와
  제외 기록이 있는 상품 수"를 먼저 출력하고 표본이 부족하면 수용률을 내지 않는다(미결정 9).
- 임계값·가중치 값을 바꾸는 일은 여전히 범위 밖이다. 이 단계는 근거 데이터를 만드는 데까지다.

## 3단계 — 없는 것 (각각 별도 승인)

- 부분 결과: 하자 박스·점수를 먼저 내고 설명을 나중에 채운다(job 결과에 진행 단계).
- 실측 스캔: 워커 실백엔드와 BE·FE 연동.
- 상품 설명 초안: 분류·하자·실측을 입력으로 한 초안 생성. 기능 정의서 우선순위 확인 후.

## 다른 파트에 요청할 내용 (승인 후 요청 문서로 작성)

- `docs/requests/BE/049-quality-inspection-recovery.md`: 1-C(만료 처리·재검수·사진 교체·히트맵 끄기),
  1-D(삭제 호출, AI 엔드포인트 반영 뒤).
- `docs/requests/FE/044-registration-pricing-and-reinspection.md`: 1-B(가격 호출 1건 + `grade_prices`,
  스냅샷 구성), 1-C(사진 교체 시 재검수, 검수 대기 한도 300초 임시).
- (2단계) `docs/requests/BE/052-registration-embedding-and-feedback.md`: 2-B(미지원 카테고리는
  `embedding_only` 접수, 상태 저장 안 함), 2-D(분류 제안값 저장 컬럼). 2-B는 AI 게이트웨이와 워커 반영 뒤에 적용해야 한다.
- (2단계) `docs/requests/FE/047-condition-grade-from-inspection.md`: 2-C(등급 기본값·하자 제외 재채점·
  가격 점수·제출 점수), 2-D(제출 때 분류 제안값 동봉). 2-C는 AI 반영과 FE 044 반영 뒤에 적용해야 한다.

## 구현 목록

### 1단계

- [x] BE·FE 요청 문서 작성 (`docs/requests/BE/049-quality-inspection-recovery.md`, `docs/requests/FE/044-registration-pricing-and-reinspection.md`)
- [x] 1-B `grade_prices` + 대표 점수 registry 이전(`GRADE_REPRESENTATIVE_SCORES`) + 테스트, `AI/docs/api-reference.md` 갱신
- [x] 1-A 평가 스크립트 작성(`AI/validation/CLASS/garment-crop-effect-check/`)
- [ ] 1-A 사용자 로컬 실행 → 결과를 아래 "1-A 측정 결과"에 기록
- [x] 1-A 의류 크롭 공개 메서드 `Sam3PcsSegmenter.crop_garment()` + 테스트(스텁 모델로 CI에서 실행)
- [ ] 1-A 판정에 따라 분류 워커 전처리 옵션 연결, 임계값 재조정 — 측정 결과 대기
- [x] 1-A 워커 실행 안내 갱신(`worker/README.md`, `worker/.env.example`)
- [ ] ~~1-D 임베딩 삭제 API + 테스트~~ → CH038 1단계로 이동
- [x] `ruff check .` / `black --check .` / `pytest -q` (1296 passed, 20 skipped)

### 구현 중 확인·변경한 것

- 1-B: `AI/app` 쪽에는 점수→등급 경계가 없어 대표 점수만 registry로 옮겼다. (정정: `GRADE_THRESHOLDS`는
  워커 `worker/models/sam3/registry.py`에 있다 — 사실 16. 2-C에서 결과에 실어 보낸다.) 등급 하나라도 가격을 못 내면 일부만 내지 않고 빈 목록으로 둔다.
- 1-A: 계획의 `Sam3Segmenter`는 실제로 `Sam3PcsSegmenter`(`worker/models/sam3/segmenter.py`)다.
  private `_crop_and_mask_to_garment`를 공개 `crop_garment()`로 바꾸고 `segment()`가 그것을 부른다
  (의류 미검출 시 `None` → 원본으로 탐지, 기존 동작 동일).
- 1-A 평가 스크립트는 BE 공개 API(`GET /api/categories`, `GET /api/products`, `GET /api/products/{id}`)로
  정답 카테고리·색상과 대표 사진을 받는다. 채택 판정은 미결정 1의 제안 기준으로 출력하되 "확정 아님"으로 표기한다.
- 2-A(2026-12-08): 계획대로 넣었고, 계획에 적혀 있지 않던 부분을 아래처럼 정했다.
  - 조회 경로(`GET /ai/jobs/{id}`)의 회수 결과는 늘 `queued`가 아니라 회수 규칙을 따른다. 유효시간이
    지난 job은 `failed`(`expired`), 재시도 한도를 넘은 job은 `failed`(`lease_expired`)를 돌려준다.
  - 결과 키에 job 종류가 없어서, 조회 경로는 `processing`일 때만 모든 기능의 `inflight`를 HGET으로
    찾는다(기능 수만큼). 항목이 없는 `processing`(배포 전에 꺼내 간 job, 큐를 거치지 않는 가격 책정
    job)은 그대로 돌려준다.
  - poll은 꺼낸 job의 결과가 이미 `success`인지를 **만료 검사보다 먼저** 본다. 순서가 반대면 늦게
    받은 성공 결과를 `expired`로 덮어쓴다.
  - 실패 보고 "항목 없음"에서 결과 키까지 없는 경우(1시간 TTL 만료)도 무시한다. 계획은
    `queued`·`success`·`failed`만 적었다. 또 "항목 있고 일치"인데 그 사이 회수돼 `HDEL`이 0이면
    회수 쪽이 이미 다시 넣었으므로 무시한다. 무시한 보고에도 응답은 지금처럼 `{"ok": true}`다
    (워커 코드는 그대로다).
  - poll은 HSET으로 임대를 **먼저** 쓰고 `processing`을 쓴다. 그래서 `processing`이 보일 때는
    항상 회수할 본문이 있다. 임대 시계는 테스트를 위해 `router._now_epoch()`(epoch 초)로 뺐다.
  - 테스트: `test_gateway_job_expiry.py`의 가짜 Redis(`_QueueRedis`)와 `released` 픽스처를
    `test/gateway/conftest.py`로 옮기고 해시 명령과 `lpush`를 더했다. 두 테스트 파일이 같이 쓴다.
    그 파일의 실패 보고 테스트 2개는 job을 poll로 먼저 꺼내 가게 바꿨다. 항목도 없고 `processing`도
    아닌 job의 실패 보고는 이제 무시되기 때문이다.
  - `infra-architecture.md`는 §6과 함께 §3.3의 Redis 키 표에도 `inflight:{feature}`를 더했다.
- 2-A 보완(2026-12-09, 2-B·2-C와 같은 PR): 임대 항목을 읽지 못하면(JSON·job 검증 실패) 로그를 남기고
  `HDEL`로 지운다. 전에는 그 기능의 poll이 매번 500이었다. 요청은 poll·조회 경로였고, 실패 보고
  가리기(`_accept_failure_report`)도 같은 헬퍼(`_load_inflight`)를 써서 깨진 항목을 "항목 없음"으로
  본다(본문을 잃었으니 그 보고가 유일한 재시도 경로다). 조회 경로에서 깨진 항목을 지운 job은 회수할
  본문이 없어 `processing`으로 남고, 결과가 오지 않으면 TTL 뒤 사라진다.
- 2-B(2026-12-09): 계획대로 넣었고, 계획에 없던 부분을 아래처럼 정했다.
  - `mode`는 `Literal["full", "embedding_only"]`이다(다른 enum처럼 대문자 값이 아니다 — 요청 계약에
    적힌 소문자 그대로). `category`는 `None` 기본값 + 검증기로 `full`일 때만 필수다. `embedding_only`에
    `category`를 보내도 받되 6종 enum 검증은 그대로 한다. 접수 payload에는 `mode`가 늘 실리고,
    `embedding_only`는 `category: null`로 실린다.
  - 세그멘터 인터페이스(`DefectSegmenter`)에 `crop_garment()` 기본 구현(늘 `None`)을 더했다. 목업
    백엔드는 의류를 못 찾으므로 `embedding_only`가 첫 원본으로 폴백한다(torch가 없으면 임베딩에서 실패).
  - "첫 원본"은 읽기에 성공한 첫 사진이다. 읽지 못한 사진은 건너뛰고, 한 장도 못 읽으면
    `ImageFetchFailed`로 job이 실패한다.
  - `embedding_only`는 임베딩 실패(`GarmentEmbeddingNotReady` 포함)를 삼키지 않고 job 실패로 올린다
    (게이트웨이가 재시도한다). 검수 경로(`_embed_first_garment`)는 지금처럼 삼킨다. 판단 근거
    로그(CH008)는 하자 판정 기록이라 `embedding_only`에서는 남기지 않는다. 결과에 `latency_ms`는 없다.
  - `full` 결과의 `embedding_source`는 임베딩을 실을 때만 `"crop"`으로 넣는다(검수 경로는 크롭이
    있을 때만 임베딩한다). `mode` 필드는 `embedding_only` 결과에만 있다.
  - 게이트웨이는 `quality_check` 성공 결과를 적재(임베딩·attention map)한 **뒤에** 벡터를 뺀 사본을
    `result:{id}`에 저장한다. 전에는 저장 뒤 적재였다. 모드와 무관하게 뺀다.
  - 백필은 `segment()`(더미 프롬프트로 하자 탐지까지) 대신 `load_source_image()` + `crop_garment()`를
    쓴다. 옷을 못 찾은 상품은 지금처럼 건너뛴다 — 원본 폴백은 등록 시점의 `embedding_only`만 한다.
    시드의 신발·가방 상품에도 원본 임베딩을 채울지는 미결정 6(추천 평가)과 같이 정한다.
  - 계약 테스트: 2-B는 워커 계약 사본(`contracts.py`)을 바꾸지 않아 계약 테스트는 그대로다.
- 2-C(2026-12-09): 계획대로 넣었고, 계획에 없던 부분을 아래처럼 정했다.
  - 감점 채우기는 `scoring.with_penalties()`, 점수 규칙은 `scoring.scoring_policy()`다. 워커가 설명을
    붙인 뒤 `with_penalties`를 부른다. 하한 0을 `scoring.MIN_SCORE`로 뺐고 `score_findings`도 그것을 쓴다.
  - `grade_thresholds`의 마지막 `C`는 registry에 없다(`grade_for`의 기본값). `min_score`를 하한
    (`MIN_SCORE`)으로 붙인다. 값은 float(`100.0`, `90.0` …)로 나간다.
  - 게이트웨이 스키마는 `Finding.penalty: float | None`, `InspectionResult.scoring: ScoringPolicy | None`
    (`GradeThreshold`·`ScoringPolicy` 신규)이다.
  - 계약 테스트: 모델 쌍 목록은 그대로이고, `penalty`가 양쪽에서 선택 필드인지와 워커 `scoring_policy()`가
    게이트웨이 `ScoringPolicy`를 통과하는지를 더했다.
- 2-D(2026-12-09): 품질검수 수용률(AI 단독)만 넣었다. 분류 수용률은 BE 052·FE 047 2번이 반영된 뒤다.
  계획에 없던 부분을 아래처럼 정했다.
  - 위치는 `AI/validation/QUAL/feedback-acceptance/`다. 계획의 `QUALITY`는 실제 폴더 이름(`QUAL`)과 달라
    바로잡았다. 파일은 `export.sql`·`aggregate.py`·`README.md`이고, 단위 테스트는
    `AI/test/quality/test_quality_feedback_acceptance.py`다(하이픈 폴더라 파일 경로로 불러온다). 출력
    `artifacts/`는 `AI/.gitignore`에 넣었다.
  - **분모는 제외 기록이 있는 상품의 탐지만이다.** `excluded_quality_finding_keys`가 배열(빈 배열 = 모두
    인정)이면 기록 있음, NULL이면 시드·제출 전이라 "인정"과 "안 봄"을 구분할 수 없어 뺀다. FE가 수정
    (PATCH) 때 늘 배열을 보낸다는 것(`productApi.ts`)에 기댄다 — BE 확인 필요로 적었다.
  - 대상은 `deleted_at IS NULL`, `quality_inspection_status = 'COMPLETED'`, `findings`가 배열인 결과다.
    `embedding_only` 결과는 혹시 저장돼도 뺀다. 컬럼 셋은 `BE/docs/db/schema.sql`에 아직 없어 엔티티를
    따랐다(BE 확인 필요).
  - 상품 순번은 `row_number() OVER (ORDER BY random())`이라 실행마다 바뀌고 id 순서와 무관하다. finding
    key는 SQL 안에서 제외 여부를 맞추는 데만 쓰고 내보내지 않는다. 하자 0건 상품도 빈 한 줄로 남겨 상품
    수에 넣는다.
  - 결과에 없는 key를 가리키는 제외 기록(재검수로 결과가 바뀐 경우)은 수용률에 넣지 않고 경고로 센다.
  - 표본 기준은 상수다: 제외 기록 있는 상품 20개, 그 탐지 50건 미만이면 수용률을 내지 않고 이유를
    출력한다. 표의 한 칸은 탐지 10건 미만이면 '표본 부족'. 근거 있는 값이 아니라 시드 규모(60건 안팎)에서
    0·1이 쉽게 나오는 칸을 거르는 최소치다.
  - 신뢰도 구간 경계는 0.40·0.55·0.70·0.85다. 0.40은 워커 `confident_threshold`(DETECTED/SUSPECTED
    경계)이고 나머지는 보기용이다. 표는 유형 × 상태 × 심각도 외에 전체·유형·상태·심각도 각각도 낸다
    (표본이 작아 3원 교차표 칸이 대부분 비기 때문이다).

### 1-A 측정 결과 (사용자 실행 대기)

```bash
cd AI/validation/CLASS/garment-crop-effect-check
python crop_effect_eval.py --base-url https://<BE 주소> --limit 60
```

필요: torch, transformers>=5, SAM3 접근(HF 로그인), 분류 체크포인트 2개.

### 2단계

- [x] Jira 작업 생성(에픽 `S15P11A108-211`): 627(설계·요청), 628(2-A), 629(2-B), 630(2-C), 631(2-D)
- [x] 요청 문서 BE 052, FE 047 작성
- [x] 2-A 게이트웨이 임대·회수(`app/gateway/registry.py`, 실패 보고 가리기 포함) + `test_gateway_job_lease.py`, `infra-architecture.md` §6 갱신
- [x] 2-B `InspectionRequest.mode`, 워커 `embedding_only` 경로, 결과 벡터 제거, 백필 스크립트 `crop_garment()` 전환 + 테스트, 계약 테스트·`api-reference.md` 갱신
- [x] 2-C finding `penalty`·결과 `scoring` + 테스트, 스키마·계약 테스트·`api-reference.md` 갱신
- [x] 2-D `AI/validation/QUAL/feedback-acceptance/`(SQL, 집계 스크립트, 집계 단위 테스트, README) — 품질검수 수용률만. 분류 수용률은 052·047 2번 반영 뒤
- [ ] 2-D 사용자 로컬 실행 → 결과를 이 문서에 기록
- [ ] `ruff check .` / `black --check .` / `pytest -q`

## 범위 밖

- `base_color` 연결(12번), 착용컷 `mask_type` 카테고리 연동(영향 미확인).
- 가격 계수·등급 경계·하자 가중치의 값 자체를 바꾸는 일. 2단계 피드백 데이터가 쌓인 뒤다.
- `ACTIVE_COMPS_SOURCE`·`ACTIVE_RETAIL_SOURCE` 전환, GMS 호출.
- 의류 분할을 모든 워커가 공유하는 통합 워커. 1-A의 공개 메서드까지만 한다.

## 확인이 필요한 미결정 사항

> 5~10번은 2026-12-08에 제안대로 확정했다.

1. **1-A의 채택 기준.** 제안: 크롭이 소분류 top-1을 5%p 이상 올리고 장당 지연 증가가 2초
   이내일 때만 연결한다. 시드 상품이 60건 안팎이라 5%p는 3건 차이다.
2. **하자 설명의 실제 지연.** 워커 판단 로그(`worker/logs/quality/*.jsonl`)의 `latency_ms`로
   알 수 있다(이 PC에는 로그가 없다). 값에 따라 FE 폴링 한도(지금 300초 임시 요청)를 맞추거나,
   설명을 3단계(부분 결과)로 미룰지 정한다.
3. ~~커밋에 쓸 Jira 키~~ → 커밋 시점에 에픽 `S15P11A108-211` 아래 작업으로 만든다.
4. **CH035·CH037과의 순서.** `CH037-chat-manager-fix.md`의 "세 계획의 작업 순서" 표를 따른다.
   추천 품질이 임베딩 보유율에 달려 있고 임베딩은 등록 경로에서 생기므로 등록이 추천보다
   앞이고, 채팅 1단계는 다른 파트 의존이 없어 요청 회신을 기다리는 동안 먼저 한다.
5. **2-A 임대 시간 초기값.** 제안: `quality_check` 900초(FE 폴링 한도 600초보다 길게 둬서, 정상 처리
   중인 job을 회수하지 않게 한다). 너무 짧으면 같은 job을 두 워커가 처리하고, 너무 길면 회수가 늦다.
   미결정 2의 실측 지연 p99 × 2로 다시 잡는다.
6. **2-B 크롭 실패 시 원본 임베딩.** 제안: 원본으로 만든다(없는 것보다 낫다). 대신
   `embedding_source=full_image`를 남겨 추천 평가(CH038)에서 따로 볼 수 있게 한다. 원본 임베딩을
   추천 후보에서 빼야 할지는 그 평가 결과로 정한다.
7. **2-C 등급 선택이 재계산 등급과 다를 때의 가격 점수.** 제안: 선택 등급의 대표 점수. 판매자가
   AI보다 낮은 등급을 고르면 가격이 그 등급 대표값으로 내려가는 것이 자연스럽다.
8. **2-D 분류 제안값 저장 범위.** 제안: 카테고리·색상의 최상위 제안과 신뢰도·구간만 저장한다(후보
   전체 목록은 저장하지 않음). BE 테이블에 컬럼 하나(JSONB)로 충분하다.
9. **2-D의 실행 시점과 분류 제안값 저장(2026-12-08 추가).** 제안: 집계 스크립트와 SQL은 이번에 만들고
   (AI 단독, 작다), BE·FE의 분류 제안값 저장(052 2번, 047 2번)은 요청 문서에 넣되 2-B·2-C 뒤로 둔다.
   실제 등록이 쌓이기 전에는 숫자가 나오지 않는다.
10. **2단계 Jira 작업 구성(2026-12-08 추가).** 제안: 에픽 `S15P11A108-211` 아래 5개(설계·요청, 2-A, 2-B,
    2-C, 2-D). PR은 2-A 하나, 2-B·2-C 하나, 2-D 하나로 나눈다.
