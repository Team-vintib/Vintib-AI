# AI 게이트웨이 API 레퍼런스

S15P11A108-371(EC2 인프라 배관 E2E 검증)에서 실제로 curl로 검증한 내용 기준. BE가
`AiClient.java`를 구현할 때 참고한다.

루트 `APIs.md`와는 다른 계약이다. `APIs.md`는 **FE↔BE 공개 API**(예:
`POST /users/{id}/tryons`)이고, 이 문서는 **BE↔AI 내부 API**다. FE는 이 API를 직접 호출하지
않는다 — BE가 자신의 공개 엔드포인트를 처리하면서 내부적으로 이 API를 호출하는 구조다.

```
FE → BE  POST /users/{id}/tryons        (APIs.md, BE가 구현)
       ↓ BE가 내부적으로
BE → AI  POST /ai/tryon                 (이 문서)
       ↓ AI가 큐에 적재, 워커가 폴링해 추론
BE ← AI  GET /ai/jobs/{job_id} 폴링
FE ← BE  GET /users/{id}/tryons/{id}    (APIs.md, BE가 구현)
```

구조 배경은 `infra-architecture.md`(게이트웨이·워커·Redis 큐 전체 그림)를 먼저 읽으면 이해가
빠르다.

## 왜 폴링 방식인가

시착·품질검수 같은 작업은 GPU 추론이 필요해서 수 초~수십 초가 걸린다. 요청을 동기로
막아두면 안 되므로, 접수만 즉시 응답하고(`job_id` 반환) 별도로 상태를 조회하는 방식이다.
BE는 `job_id`를 받으면 그걸로 `GET /ai/jobs/{job_id}`를 반복 호출(폴링)해서 `status`가
`success`/`failed`로 바뀔 때까지 기다린다.

## 엔드포인트

| 이름 | Method | Endpoint | 인증 | 호출 주체 |
|---|---|---|---|---|
| 헬스체크 | GET | `/ai/health` | 없음 | 누구나 |
| job 접수 | POST | `/ai/{feature}` | 없음 | BE |
| 품질검수 접수 | POST | `/quality/inspections` | 없음 | BE |
| **가격책정 접수** | POST | `/pricing/estimates` | 없음 | BE — 워커 없이 컨테이너가 처리. 상세는 [`.claude/requests/be/002-pricing-async.md`](../../.claude/requests/be/002-pricing-async.md) |
| job 상태 조회 | GET | `/ai/jobs/{job_id}` | 없음 | BE — 위 세 접수 경로가 모두 이걸로 결과를 돌려준다 |
| 유사 상품 | GET | `/recommend/products/{product_id}/similar` | 없음(내부망) | BE 배치 — 아래 "상품 추천" |
| 추천 후보 동기화 | PUT | `/recommend/products/candidates` | 없음(내부망) | BE 배치 — 아래 "상품 추천" |
| 개인화 추천 | POST | `/recommend/products/personalized` | 없음(내부망) | BE 배치 — 아래 "상품 추천" |
| 임베딩 삭제 | DELETE | `/recommend/products/{product_id}/embedding` | 없음(내부망) | BE — 상품 삭제 커밋 후. 아래 "상품 추천" |
| 개인화 라이브 추천 | POST | `/recommend/lives/personalized` | 없음(내부망) | BE 배치 — 아래 "상품 추천" |
| 워커 poll | GET | `/ai/workers/poll?feature={feature}` | `X-API-Key` | 워커(로컬 노트북) |
| 워커 결과 제출 | POST | `/ai/workers/result` | `X-API-Key` | 워커 |
| 워커 이미지 업로드 | POST | `/ai/workers/upload-image?prefix={prefix}` | `X-API-Key` | 워커 |
| 워커 JSON 업로드 | POST | `/ai/workers/upload-json?prefix={prefix}&name={name}` | `X-API-Key` | 워커 |
| 결과 파일 서빙 | GET | `/results/{prefix}/{filename}` | **없음(공개)** | 누구나 — 접근 제어 검토 중, [`results-access-control.md`](./results-access-control.md) 참고 |

`X-API-Key`는 `WORKER_API_KEY` 환경변수 값과 정확히 일치해야 한다(EC2 `.env`와 워커 로컬
환경변수 양쪽에 동일하게 설정). 워커 전용 엔드포인트는 BE가 호출할 일이 없다.

## job 접수: `POST /ai/{feature}`

`feature`는 `tryon` / `quality_check` / `chat_rag` / `recommend_offline` / `stt` 중 하나
(`app/gateway/schemas.py`의 `FeatureType`). **`tryon`·`quality_check`·`stt`만 워커까지 실제로
연결되어 있고, 나머지는 타입만 정의되어 있을 뿐 아직 처리하는 워커가 없다** — 지금 그것들로
job을 넣으면 큐에는 쌓이지만 아무도 꺼내가지 않는다.

> ⚠️ **가격책정(`pricing`)은 이 목록에 없다.** `FeatureType`에 일부러 넣지 않았다 — 큐를 읽는
> 워커가 없고 `ai` 컨테이너가 직접 처리하기 때문이다. 접수는 전용 엔드포인트
> `POST /pricing/estimates`를 쓴다. 결과 조회만 아래 공통 경로(`GET /ai/jobs/{job_id}`)를
> 공유한다.

body는 feature별로 자유 형식 dict다(게이트웨이 레벨에서는 검증하지 않는다 — 워커가
필요한 키를 직접 읽는다).

### `tryon` payload (실제 구현, `worker/tryon_worker_example.py` 기준)

```json
{
  "user_image_url": "https://.../person.jpg",
  "product_image_url": "https://.../cloth.jpg",
  "fit_type": "regular"
}
```

| 필드 | 필수 | 설명 |
|---|---|---|
| `user_image_url` | 필수 | 인증 없이 HTTP(S) GET으로 받아올 수 있는 URL이어야 한다. 로컬 경로는 안 된다(`storage_utils.download_image`는 HTTP(S)만 지원). |
| `product_image_url` | 필수 | 위와 동일 |
| `fit_type` | 선택(기본 `regular`) | `regular` \| `oversized` \| `cropped` |

- 응답(성공 시 `GET /ai/jobs/{job_id}`의 `result`):
  ```json
  {
    "image_url": "https://i15a108.p.ssafy.io/results/tryon-results/xxx.png",
    "mask_preview_url": "https://i15a108.p.ssafy.io/results/tryon-masks/xxx.png",
    "fit_type": "regular"
  }
  ```
- `app/tryon/schemas.py`에 `MaskType`·`num_inference_steps`(10~50, 기본 30)·
  `guidance_scale`(1.0~10.0, 기본 2.5) 같은 더 상세한 파라미터 계약이 정의되어 있지만,
  **현재 워커 구현은 이 값들을 payload에서 읽지 않는다** — `num_inference_steps=20`,
  `guidance_scale=2.5`가 코드에 고정되어 있다. 비동기 전환/고도화 시 이 스키마가 실제로
  쓰일 예정이다(`AI/docs/tryon-advancement-strategy.md` 참고).

### `quality_check`

범용 경로 대신 검증이 붙은 `POST /quality/inspections`로 접수한다. 아래 "품질검수 요청·결과" 참고.

### `chat_rag` / `recommend_offline`

BE가 이 경로로 접수하지 않는다. `chat_rag`는 AI 채팅 서비스가 직접 넣고, `recommend_offline`은
처리하는 워커가 없다.

## job 상태 조회: `GET /ai/jobs/{job_id}`

```json
{
  "job_id": "0e83aede-253b-4081-8054-a67f605e7884",
  "status": "queued",
  "result": null,
  "error": null,
  "worker_id": null,
  "finished_at": null
}
```

`status`는 `queued` → `processing` → `success`/`failed` 순으로 바뀐다. job은 Redis에
**TTL 1시간**으로만 보관되므로, 그 안에 폴링을 끝내야 한다. 만료된 job을 조회하면
`404 {"detail": "job not found or expired"}`.

`failed`가 3회 재시도(`MAX_RETRY=3`)를 넘기면 dead-letter 큐로 이동하고 최종
`status: "failed"`로 고정된다.

## 품질검수 요청·결과: `POST /quality/inspections`

요청은 `InspectionRequest`(`app/quality/schemas.py`), 결과는 `GET /ai/jobs/{job_id}`의 `result`로 온다.

| 요청 필드 | 설명 |
|---|---|
| `mode` | `"full"`(기본, 하자 검수 + 임베딩) 또는 `"embedding_only"`(추천용 의류 임베딩만, CH036 2-B) |
| `category` | `full`이면 필수(SAM3 6종 enum, 없으면 422). `embedding_only`면 생략할 수 있다 |
| `product_id`, `image_urls`, `base_color`, `include_*` | 그대로. `embedding_only`에서는 `include_*`를 보내지 않거나 `false`로 보낸다 |

**`embedding_only` 결과**는 검수 결과가 아니다. 등록 화면 상태와 무관하므로 BE는 job id를 저장하거나
폴링하지 않아도 된다.

```json
{
  "product_id": 1042,
  "mode": "embedding_only",
  "garment_embedding_model_id": "patrickjohncyh/fashion-clip",
  "embedding_source": "crop"
}
```

`embedding_source`는 `crop`(의류를 잘라 임베딩) 또는 `full_image`(어느 사진에서도 의류를 못 찾아 첫
원본 사진으로 임베딩)다. **`garment_embedding`(512개 실수)은 결과에 남지 않는다.** 워커가 보낸 벡터는
게이트웨이가 pgvector에 적재한 뒤 결과에서 뺀다. `full` 결과도 같다(`embedding_source`는 `crop`).

**`full` 결과에 더해진 필드(CH036 2-C).** 둘 다 선택 필드라 옛 워커 결과에는 없다.

- `findings[].penalty`: 그 항목의 감점(소수 넷째 자리).
- `scoring`: 점수 규칙. 값은 워커 `worker/models/sam3/registry.py`가 단일 출처다.

```json
"scoring": {
  "base": 100.0,
  "floor": 0.0,
  "grade_thresholds": [
    {"grade": "S", "min_score": 90.0},
    {"grade": "A", "min_score": 75.0},
    {"grade": "B", "min_score": 55.0},
    {"grade": "C", "min_score": 0.0}
  ]
}
```

`condition_score` = `max(floor, base − Σ penalty)`를 소수 첫째 자리로 반올림한 값이다. 등급은
`grade_thresholds`를 위에서부터 보고 처음 `score >= min_score`를 만족하는 것이다. 판매자가 하자를
제외하면 남은 `penalty`로 같은 식을 다시 계산한다(FE 047).

## 가격책정 결과: `result.grade_prices`

`GET /ai/jobs/{job_id}`의 `result`는 `PricingResult`다(`app/pricing/schemas.py`). 기존 필드와 요청
형태는 그대로이고, 등급별 가격표 `grade_prices`가 추가됐다. 시세(comps)는 한 번만 모으고 같은
비교 매물에 S/A/B/C 등급마다 산정기를 다시 돌린 결과다. `priced=false`면 빈 배열이다.

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `grade` | `"S"\|"A"\|"B"\|"C"` | 등급. 배열은 S, A, B, C 순 |
| `condition_score` | number | 등급 대표 점수. S 95 / A 82 / B 68 / C 50 (`registry.GRADE_REPRESENTATIVE_SCORES`, **잠정값**) |
| `coefficient` | number | 그 점수에서 중앙값에 곱한 상태 계수 |
| `price_range` | `{min, mid, max}` | 그 등급의 제안 가격대(원) |
| `rationale` | string[] | 그 등급 기준의 한국어 근거 문장 |

요청한 `condition_score`가 등급 대표 점수와 같으면(예: A·82) 최상위 `price_range`·`rationale`은
`grade_prices`의 같은 등급 항목과 일치한다.

```json
"grade_prices": [
  {
    "grade": "S",
    "condition_score": 95.0,
    "coefficient": 1.2,
    "price_range": {"min": 24000, "mid": 28000, "max": 32000},
    "rationale": ["비교 매물 5건의 중앙값은 23,000원입니다.", "컨디션 S(95점)을 반영해 계수 1.20를 적용했습니다."]
  }
]
```

## 상품 추천 (내부망 전용, 동기 응답)

`/recommend/*`는 Caddy 라우트가 없어 외부에 노출되지 않는다. job 큐를 거치지 않고 바로
응답하며, BE 봉투 없이 그대로 내려간다. 이 경로들은 품질검수 때 쌓이는 의류 CLIP 임베딩
(`product_garment_embedding`, pgvector)을 쓴다. 홈·상품 상세 조회 경로에서는 부르지 않는다.
BE 야간 배치가 불러 결과를 BE 캐시에 넣는다(`docs/plans/BE/CH004-home-recommend.md`, CH034·CH035).

배치 순서: **후보 동기화 → 유사 상품 → 개인화.** 후보 동기화가 먼저여야 나머지 둘이 팔린 상품을
거른다.

### `PUT /recommend/products/candidates` — 추천 후보 동기화

```jsonc
// 요청: 지금 노출 가능한 상품 id 전체(1~200,000건). 빈 배열은 422
{"product_ids": [1, 2, 3]}
// 응답
{"candidates": 3, "without_embedding": 1}
```

- 보낸 id만 후보로 남기고 나머지는 후보에서 뺀다(전체 교체). 중복 id는 하나로 센다.
- 한 번도 동기화하지 않았으면 전체가 후보다.
- `without_embedding`은 후보 중 임베딩이 없는 상품 수다. 백필(`scripts/backfill_garment_embeddings.py`)
  필요량을 보는 지표다.
- 유사 상품 조회도 이 후보 안에서만 고른다. 가격 책정의 내부 시세 비교는 영향받지 않는다.

### `POST /recommend/products/personalized` — 회원 1명의 추천 후보

```jsonc
// 요청
{
  "signals": [  // 0~100건
    {"product_id": 101, "type": "BID", "occurred_at": "2026-12-01T12:00:00+09:00"}
  ],
  "exclude_product_ids": [55, 56],  // 0~500건
  "k": 60  // 1~200, 기본 60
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

- `type`: `PURCHASE`(구매·낙찰) / `BID`(입찰했으나 낙찰받지 못함) / `TRYON` / `WISH`.
  `occurred_at`에 시간대가 없으면 UTC로 본다.
- 회원 식별자는 받지 않는다. 신호로 보낸 상품은 결과에서 자동으로 빠진다.
- `items` 순서가 추천 순위다. 관심사가 여러 개면 번갈아 섞인다. `score`(코사인 유사도)는 참고용이다.
- `anchor_*`는 추천 근거("입찰했던 ○○와 비슷한 상품")용이다.
- 쓸 수 있는 신호가 없으면(신호 0건, 또는 신호 상품에 임베딩이 하나도 없음) `strategy: "none"`,
  `items: []`로 200이다. 에러가 아니고, BE가 폴백으로 채운다.
- `signal_coverage.received`는 신호에 담긴 서로 다른 상품 수, `embedded`는 그중 임베딩이 있는 수다.
- 코사인 0.55 미만은 버리므로 `k`개를 다 못 채울 수 있다.
- 벡터 DB 장애만 503이다. 랭킹 규칙은 `app/recommend/personalize/profile.py` 참고.

### `GET /recommend/products/{product_id}/similar?k=10&category=` — 유사 상품

응답 `{"product_id": 42, "items": [{"product_id": 7, "score": 0.91}]}`. 대상 상품에 임베딩이
없으면 `items: []`(200). `k` 1~100.

### `DELETE /recommend/products/{product_id}/embedding` — 상품 임베딩 삭제

응답은 본문 없는 **204**다. BE가 상품을 삭제(커밋)한 뒤 부른다.

- 임베딩 행과 추천 후보 행(`product_recommend_candidate`)을 한 트랜잭션으로 지운다.
- 지울 게 없어도 204다(멱등). 재시도해도 안전하다.
- `product_id`가 0 이하이면 422, 벡터 DB 장애는 503이다.

### `POST /recommend/lives/personalized` — 회원 1명의 라이브 추천

회원의 행동 신호와 라이브 편성 상품의 임베딩을 비교해 라이브에 점수를 매긴다. 벡터 검색도 추천
후보 테이블도 쓰지 않으므로 후보 동기화와 순서 관계가 없다.

```jsonc
// 요청
{
  "signals": [  // 0~100건. 상품 추천에 보내는 것과 같다
    {"product_id": 101, "type": "WISH", "occurred_at": "2026-12-01T12:00:00+09:00"}
  ],
  "lives": [  // 1~200개. live_id가 겹치면 422
    {"live_id": 7, "product_ids": [33, 34, 35]}  // 편성 상품 1~100개
  ],
  "k": 20  // 1~50, 기본 20
}
// 응답
{
  "strategy": "interaction",
  "items": [
    {"live_id": 7, "score": 0.91, "matched_product_id": 33,
     "anchor_product_id": 101, "anchor_type": "WISH"}
  ],
  "signal_coverage": {"received": 12, "embedded": 9},
  "lives_without_embedding": 2
}
```

- 어떤 라이브를 보낼지(진행 중·예정), 방송 상태 재확인, 본인 방송 제외, 폴백은 BE 몫이다.
- 편성 상품 점수는 회원의 관심사 묶음과의 코사인 중 가장 큰 값이다. 0.55 미만과 임베딩이 없는
  상품은 건너뛴다.
- 편성 상품이 회원의 `WISH`·`TRYON`·`BID` 신호 상품 **그 자체**면 임베딩이 없어도 1.0이다.
  `PURCHASE`는 해당하지 않는다.
- 라이브 점수는 편성 상품 점수 **상위 3개의 평균**이다(3개 미만이면 있는 만큼). 점수가 남은 편성
  상품이 없는 라이브는 `items`에서 빠진다.
- `items` 순서가 추천 순위다(점수 내림차순, 동점은 `live_id` 오름차순).
- `matched_product_id`는 그 라이브에서 가장 잘 맞는 편성 상품, `anchor_*`는 그 상품과 가장 가까운
  회원 신호다. 둘이 같으면 "찜한 상품이 나오는 방송", 다르면 "찜한 ○○와 비슷한 상품이 나오는 방송"이다.
- 쓸 수 있는 신호가 없으면 `strategy: "none"`, `items: []`로 200이다. 이때
  `lives_without_embedding`은 세지 않고 0이다.
- `lives_without_embedding`은 편성 상품에 임베딩이 하나도 없는 라이브 수다.
- 벡터 DB 장애만 503이다. 점수 규칙은 `app/recommend/personalize/profile.py`의 `score_lives` 참고.

## 참고 — 자체 API 문서(Swagger)는 지금 외부에 안 열려 있음

FastAPI가 자동 생성하는 `/docs`(Swagger UI)·`/openapi.json`은 항상 앱 최상위 경로에
생기는데, Caddy는 `/ai/*`·`/results/*`만 AI 컨테이너로 보내고 나머지는 backend로 보낸다.
그래서 외부에서 `/ai/docs`로 접속하면 실제로는 `/ai/{feature}` 라우트가 `feature="docs"`로
매칭되어 `405 Method Not Allowed`가 뜬다 — Swagger가 아니다. 지금 규모에서는
이 문서가 그 역할을 대신하고, 필요성이 커지면 그때 Caddy 라우팅 추가를 검토한다.
