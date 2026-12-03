# CH036 상품 등록 자동화 파이프라인 정비 (분류 → 품질검수 → 가격 → 임베딩)

> 상태: **1단계 승인됨 (2026-12-03)** — 요청 문서 발송 완료(BE 049, FE 044). AI 작업(1-B, 1-A)은
> CH037 1단계 다음 순서다.
> 2·3단계는 방향만 적었고, 착수할 때 이 문서에 세부를 추가해 다시 승인받는다.
> Jira: 설계·요청 `S15P11A108-600`, 1-B `S15P11A108-602`, 1-A `S15P11A108-603`.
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
| 5 | 검수 결과는 FE가 폴링할 때만 BE에 저장된다. FE는 120초 뒤 포기하고, AI 결과는 1시간 뒤 만료되며, 만료 뒤의 404를 BE는 일시적 오류로 보고 `PENDING`을 유지한다. 재접수는 `NONE`일 때만 된다. 큐 항목 자체는 만료되지 않아 워커를 나중에 켜면 처리되지만, 그 뒤 1시간 안에 누군가 상태를 조회하지 않으면 결과는 다시 사라진다 | `ProductAiJobStatusService.java`, `ProductImageService.java`, `app/gateway/router.py` |
| 6 | BE가 검수 job마다 히트맵과 하자 설명을 요청한다. 설명은 finding당 수 초다 | `AiClient.java`, `app/quality/schemas.py` |
| 7 | 임베딩은 품질검수가 성공해야만 생긴다. SAM3 미지원 카테고리(원피스·신발·가방·액세서리)는 BE가 검수 job을 만들지 않는다 | `ProductImageService.java`, `GarmentCategoryMapper.java` |
| 8 | 임베딩 삭제 경로가 없다. 사진을 바꾸면 FE가 새 DRAFT 상품을 만들고 옛 DRAFT의 임베딩은 남는다 | `embedding_store.py`, `docs/plans/FE/SY043` |
| 9 | 판매자는 등급을 직접 고른다. AI가 낸 `condition_score`/`condition_grade`는 등급 선택에도 가격에도 쓰이지 않고, 하자를 제외해도 점수는 그대로다 | `ProductRegistrationPage.vue` |
| 10 | 점수는 `100 − Σ감점`(하한 0)이고 감점은 finding 단위 순수 계산이다 | `worker/models/sam3/scoring.py` |
| 11 | BE는 검수 결과 원본과 판매자의 제외 목록을 둘 다 상품에 저장한다. 분류 결과는 저장하지 않는다(무상태 프록시) | `Product.java`, `ProductPreUploadService.java` |
| 12 | `base_color`는 지금 프롬프트에 영향을 주지 않는다. 조합 키만 달라지고 문구는 고정이다 | `worker/models/sam3/prompts.py::select_prompt_set` |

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

## 2단계 — 끊긴 것 (방향만, 착수 시 세부 추가)

- **AI 등급을 등급 선택과 가격에 연결.** 검수 결과에 finding별 감점과 등급 경계를 실어
  보낸다. 그러면 하자를 제외했을 때 `100 − Σ(남은 감점)`을 FE가 산술로 다시 계산할 수 있어
  새 엔드포인트가 필요 없다. FE는 그 등급을 기본 제안으로 넣고, 가격은 실제 점수로 요청한다.
- **임베딩을 검수에서 분리.** 품질검수 job에 임베딩만 계산하는 모드를 둬서 SAM3 미지원
  카테고리도 같은 시점에 임베딩이 생기게 한다. 새 큐를 만들지 않는다.
- **판매자 피드백으로 임계값 보정.** 검수 원본과 제외 목록은 BE에 이미 있으므로 내보내기만
  있으면 하자 유형별 수용률을 낼 수 있다. 분류는 제안값을 제출 때 같이 보내 BE가 저장해야
  수용률을 잴 수 있다.
- **처리 중 유실 job 회수.** 워커가 job을 가져간 뒤 죽으면 만료까지 `processing`으로 남는
  알려진 한계(`AI/docs/infra-architecture.md` §6)를 게이트웨이에서 되돌린다. CH037 1-B가
  같은 파일에 job 만료 처리를 먼저 넣으므로 그 위에 얹는다.

## 3단계 — 없는 것 (각각 별도 승인)

- 부분 결과: 하자 박스·점수를 먼저 내고 설명을 나중에 채운다(job 결과에 진행 단계).
- 실측 스캔: 워커 실백엔드와 BE·FE 연동.
- 상품 설명 초안: 분류·하자·실측을 입력으로 한 초안 생성. 기능 정의서 우선순위 확인 후.

## 다른 파트에 요청할 내용 (승인 후 요청 문서로 작성)

- `docs/requests/BE/049-quality-inspection-recovery.md`: 1-C(만료 처리·재검수·사진 교체·히트맵 끄기),
  1-D(삭제 호출, AI 엔드포인트 반영 뒤).
- `docs/requests/FE/044-registration-pricing-and-reinspection.md`: 1-B(가격 호출 1건 + `grade_prices`,
  스냅샷 구성), 1-C(사진 교체 시 재검수, 검수 대기 한도 300초 임시).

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

- 1-B: AI 쪽에는 점수→등급 경계가 없어(`ConditionGrade` docstring의 `GRADE_THRESHOLDS`는 실재하지 않음)
  대표 점수만 registry로 옮겼다. 등급 하나라도 가격을 못 내면 일부만 내지 않고 빈 목록으로 둔다.
- 1-A: 계획의 `Sam3Segmenter`는 실제로 `Sam3PcsSegmenter`(`worker/models/sam3/segmenter.py`)다.
  private `_crop_and_mask_to_garment`를 공개 `crop_garment()`로 바꾸고 `segment()`가 그것을 부른다
  (의류 미검출 시 `None` → 원본으로 탐지, 기존 동작 동일).
- 1-A 평가 스크립트는 BE 공개 API(`GET /api/categories`, `GET /api/products`, `GET /api/products/{id}`)로
  정답 카테고리·색상과 대표 사진을 받는다. 채택 판정은 미결정 1의 제안 기준으로 출력하되 "확정 아님"으로 표기한다.

### 1-A 측정 결과 (사용자 실행 대기)

```bash
cd AI/validation/CLASS/garment-crop-effect-check
python crop_effect_eval.py --base-url https://<BE 주소> --limit 60
```

필요: torch, transformers>=5, SAM3 접근(HF 로그인), 분류 체크포인트 2개.

### 2단계

- [ ] 검수 결과에 finding별 감점·등급 경계 추가, FE 요청(등급 제안·재채점·실점수 가격)
- [ ] 품질검수 job의 임베딩 전용 모드, BE 요청(미지원 카테고리 트리거)
- [ ] 피드백 내보내기 요청, 수용률 집계 스크립트
- [ ] 처리 중 유실 job 회수

## 범위 밖

- `base_color` 연결(12번), 착용컷 `mask_type` 카테고리 연동(영향 미확인).
- 가격 계수·등급 경계·하자 가중치의 값 자체를 바꾸는 일. 2단계 피드백 데이터가 쌓인 뒤다.
- `ACTIVE_COMPS_SOURCE`·`ACTIVE_RETAIL_SOURCE` 전환, GMS 호출.
- 의류 분할을 모든 워커가 공유하는 통합 워커. 1-A의 공개 메서드까지만 한다.

## 확인이 필요한 미결정 사항

1. **1-A의 채택 기준.** 제안: 크롭이 소분류 top-1을 5%p 이상 올리고 장당 지연 증가가 2초
   이내일 때만 연결한다. 시드 상품이 60건 안팎이라 5%p는 3건 차이다.
2. **하자 설명의 실제 지연.** 워커 판단 로그(`worker/logs/quality/*.jsonl`)의 `latency_ms`로
   알 수 있다(이 PC에는 로그가 없다). 값에 따라 FE 폴링 한도(지금 300초 임시 요청)를 맞추거나,
   설명을 3단계(부분 결과)로 미룰지 정한다.
3. ~~커밋에 쓸 Jira 키~~ → 커밋 시점에 에픽 `S15P11A108-211` 아래 작업으로 만든다.
4. **CH035·CH037과의 순서.** `CH037-chat-manager-fix.md`의 "세 계획의 작업 순서" 표를 따른다.
   추천 품질이 임베딩 보유율에 달려 있고 임베딩은 등록 경로에서 생기므로 등록이 추천보다
   앞이고, 채팅 1단계는 다른 파트 의존이 없어 요청 회신을 기다리는 동안 먼저 한다.
