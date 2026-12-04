# CH038 추천 후속 — 임베딩 삭제 API와 개인화 추천 평가·조정

> 상태: **1·2단계 승인됨 (2026-12-03)** — 3단계는 2단계 평가 결과를 본 뒤 범위를 추가해 다시 승인받는다.
> 에픽 `[REC] 추천`(`S15P11A108-206`). Jira: 1단계 `S15P11A108-604`, 2·3단계 `S15P11A108-605`.
> 구현은 `AI/` 폴더에서 연 세션에서 한다.
> 선행: CH035 1단계(PR `[REC] 개인화 추천을 의류 임베딩 기반으로 전환`). 머지 전에는
> `feat/206-rec-eval-cleanup` 브랜치를 그 위에 쌓고, 머지 후 `develop-AI`로 리베이스한다.
> 미결정 1은 제안대로 합성(A)으로 먼저 결론을 낸다. 미결정 2(2%p)는 시드 3회 표준편차를 보고 판단한다.
> **2단계 실행 데이터 변경안(2.8) 승인됨 (2026-12-04).** 운영 임베딩을 확보할 수 없어 공개 데이터셋
> (DeepFashion In-shop)을 대리 데이터로 쓴다. 미결정 1~3은 제안대로. 원본 데이터는 저장소에 두지도 커밋하지도 않는다.
> **2단계 완료 (2026-12-04, 대리 데이터).** 채택 규칙을 통과한 조합이 없어 상수를 유지한다. 추가 측정(2.9, 페르소나
> 3,000명)도 결론이 같다. 3단계는 아래 "3단계 범위 제안"을
> 승인받은 뒤 진행한다.

## 배경/목표

CH035 1단계로 개인화 추천이 실데이터(의류 CLIP 임베딩) 위로 옮겨졌다. 남은 AI 작업은 두 가지다.

1. **임베딩 삭제 경로가 없다**(CH036 사실 8). 삭제된 상품의 임베딩이 남는다. 추천·유사 상품은 후보
   필터로 걸러지지만, 가격 책정의 내부 시세 비교(`find_similar` 기본값, 후보 필터 없음)에는 그대로 나온다.
2. **랭킹 상수가 전부 정성적 초기값이다.** 가중치·반감기·묶음 임계값·코사인 하한이 실제로 나은지 잰 적이
   없다. CH035 2단계로 미뤄 둔 평가를 여기서 설계한다.

CH036 1-D(임베딩 삭제)는 같은 파일(`embedding_store.py`)을 고치므로 이 계획으로 옮긴다.

## 확인한 사실

| # | 사실 | 위치 |
| --- | --- | --- |
| 1 | `profile.py`의 함수들은 반감기·묶음 임계값·최대 묶음 수·하한을 인자로 받는다. 유형 가중치만 모듈 상수(`TYPE_WEIGHTS`)를 직접 읽는다 | `app/recommend/personalize/profile.py` |
| 2 | 서비스는 저장소 함수(다건 조회·최근접)를 주입받는다. 평가에서 인메모리 최근접으로 갈아끼울 수 있다 | `personalize/service.py` |
| 3 | 최근접 조회는 항상 후보 필터를 건다. 평가에서 가린 상품은 대개 이미 팔려 후보가 아니므로 운영 함수로는 잴 수 없다 | `embedding_store.find_nearest` |
| 4 | 임베딩 테이블의 `category`(BE categoryId)는 컬럼 추가 전에 저장된 행에서 비어 있다 | `embedding_store.ProductGarmentEmbedding` |
| 5 | AI는 BE DB(주문·입찰·시착·찜)에 접근하지 않는다. 실데이터 신호는 내보내기가 필요하다 | CH035 "책임 분리" |
| 6 | 1:1 중고 거래라 상품이 팔리면 다시 나오지 않는다. "가린 상품 그 자체를 맞혔는가"만 재면 거의 항상 0이다 | 도메인 |

## 1단계 — 임베딩 삭제 API (승인 즉시 구현 가능)

- `DELETE /recommend/products/{product_id}/embedding` → **204**. 없어도 204(멱등). 벡터 DB 장애는 503.
- 임베딩 행과 추천 후보 행(`product_recommend_candidate`)을 한 트랜잭션으로 지운다.
- `embedding_store.delete_product_embedding(product_id) -> bool`(지운 행이 있었는지). 라우터는 결과와 무관하게 204다.
- 내부망 전용(Caddy 라우트 없음)이다. 인증은 기존 `/recommend/*`와 같다(없음).
- 테스트: SQLite로 삭제·멱등·후보 행 동시 삭제를 검증한다. 라우터는 가짜 저장소로 204·503을 검증한다.
- 문서: `AI/docs/api-reference.md` 추천 절. CH036 체크리스트의 1-D를 "CH038로 이동"으로 고친다.
- BE 호출은 이미 요청돼 있다(`docs/requests/BE/049` 5번: 상품 삭제 커밋 후 호출). BE의
  `ChatRagDocumentCleanupHook`과 같은 형태다.

## 2단계 — 오프라인 평가 하네스

### 2.1 데이터

두 가지를 다 만든다. 합성은 어디서나 돌고, 실데이터는 양이 있을 때만 의미가 있다.

**A. 합성 페르소나(기본)** — 임베딩만으로 만든다.

- 임베딩을 한 번 내보낸다(`product_id`, 벡터, `category`). `category`가 빈 행은 페르소나 생성에서 뺀다.
- 페르소나 = 카테고리 1~2개. 카테고리마다 상품을 뽑아 신호를 만들고, 유형과 경과일은 시드 고정
  난수로 정한다(유형 분포는 운영 추정치를 상수로 둔다).
- 정답은 같은 카테고리에서 신호로 쓰지 않은 상품이다.
- 한계: 카테고리 = 취향이라는 가정이다. 스타일·색 같은 카테고리 밖 취향은 재지 못한다. 그래서 절대값보다
  **설정 간 비교**에만 쓴다.

**B. 실데이터 신호(가능하면)**

- BE DB에서 신호를 내보내는 읽기 전용 SQL을 `AI/validation/REC/personalize-eval/`에 둔다.
  - 047 2.3과 같은 규칙으로 뽑는다.
  - 회원 id는 솔트를 섞은 해시로 바꾼다.
  - 출력 파일은 gitignore한다.
- 실행은 사용자가 한다(BE DB 접속 정보가 필요하다).
- 신호가 3건 이상인 회원이 30명 미만이면 결과를 결론에 쓰지 않는다.

### 2.2 프로토콜

- 회원마다 신호를 시간순으로 정렬하고 **가장 최근 1건을 가린다**(leave-last-out). 나머지로 추천한다.
- 후보 풀은 "전체 임베딩 − 남은 신호 상품"이다. 운영의 후보 필터는 끈다(사실 3).
- 최근접은 numpy 브루트포스로 한다. 상품이 수만 건이어도 512차원 float32라 메모리에 들어간다.

### 2.3 지표

| 지표 | 정의 | 왜 |
| --- | --- | --- |
| SimHit@k | 상위 k개 중 가린 상품과 코사인 ≥ τ인 것이 하나라도 있는 회원 비율 | 사실 6. 같은 상품 대신 "그만큼 비슷한 상품"을 맞혔는지 본다. τ는 임베딩 분포에서 정한다(2.5) |
| CatHit@k | 상위 k개 중 가린 상품과 카테고리가 같은 것이 있는 비율 | 거친 기준. `category`가 있는 행만 |
| Hit@k | 가린 상품 자체가 상위 k개에 있는 비율 | 참고용. 사실 6 때문에 낮다 |
| ILD@k | 1 − 상위 k개 쌍별 코사인 평균 | 목록 안 다양성 |
| 근접중복률 | 상위 k개 쌍 중 코사인 ≥ 0.95 비율 | MMR 도입 판단(3단계) |
| 부족률 | 하한 때문에 k개를 못 채운 목록 비율 | `MIN_SCORE`가 너무 높은지 |
| 커버리지 | 전체 목록에 한 번이라도 나온 상품 / 후보 풀 | 인기 쏠림 |

k는 8(홈 노출 수), 20, 60(BE 요청 수)이다.

### 2.4 비교 대상

- **현재 설정**(CH035 상수)
- **단일 평균 벡터**: 묶음 1개, 반감기 없음, 유형 가중치 동일. CH035가 다중 관심사로 바꾼 근거를 확인한다.
- **최근 신호 1건 kNN**: 가장 단순한 기준선
- **무작위**: 하한선

### 2.5 스윕

| 상수 | 값 |
| --- | --- |
| 반감기(일) | 7, 14, 30, 60, ∞ |
| 묶음 임계값 | 0.60, 0.65, 0.70, 0.75, 0.80 |
| 코사인 하한 | 0.45, 0.50, 0.55, 0.60 |
| 유형 가중치 | 현재(BID 1.0 / PURCHASE 0.8 / TRYON 0.6 / WISH 0.5), 동일(전부 1.0) |

- 조합은 200개다. 인메모리라 로컬에서 몇 분 안에 끝난다.
- τ는 "같은 카테고리 상품 쌍 코사인 분포의 상위 10% 지점"으로 정하고 결과에 함께 적는다.

### 2.6 채택 규칙

결과를 보고 고르지 않도록 미리 정해 둔다.

- 상수를 바꾸는 조건(셋 다 만족):
  - 합성 페르소나 SimHit@20이 현재 설정보다 **2%p 이상** 높다.
  - ILD@20이 0.05 넘게 떨어지지 않는다.
  - 부족률이 늘지 않는다.
- 실데이터(B)가 기준을 넘으면 B의 SimHit@20이 현재보다 낮지 않아야 한다.
- 위 조건을 아무 조합도 만족하지 못하면 상수를 그대로 둔다. 그것도 결과로 이 문서에 적는다.

### 2.7 코드 위치

- 평가 코드는 PoC다: `AI/validation/REC/personalize-eval/`
  - 모듈명은 다른 스파이크 폴더와 겹치지 않게 한다: `rec_eval_data.py`(내보내기·페르소나),
    `rec_eval_metrics.py`(지표), `run_rec_eval.py`(스윕·리포트), `test_rec_eval_metrics.py`(지표 단위 테스트)
  - 지금 `validation/`과 `test/`에 `rec_eval*` 이름은 없다.
- 운영 코드 변경은 하나다: `profile.weigh_signals`에 `type_weights` 인자를 더한다(기본값 `TYPE_WEIGHTS`,
  동작 동일). 평가는 `profile` 함수를 직접 부르고, 최근접만 인메모리로 바꾼다.
- 임베딩 내보내기는 로컬 `postgres-vector`에 접속하는 스크립트다. 실행은 사용자가 한다(DB가 필요하다).
  과금 API는 쓰지 않는다.
- 리포트(`artifacts/`, gitignore)와 요약은 이 문서의 "평가 결과"에 적는다.

### 2.8 대리 데이터로 실행 (승인됨 2026-12-04)

2.1 A는 운영 임베딩을 전제로 했다. 그 임베딩을 지금 구할 수 없어서, 공개 패션 데이터셋을 같은 FashionCLIP으로
임베딩해 하네스를 돌리는 안이다. **하네스(`run_rec_eval.py`·`rec_eval_metrics.py`)와 운영 코드는 고치지 않는다.**
하네스가 읽는 `embeddings.npz`(`ids`·`vectors`·`categories`)만 다른 출처에서 만든다.

#### 확인한 사실 (2026-12-04)

| # | 사실 | 근거 |
| --- | --- | --- |
| 1 | 로컬 `postgres-vector`는 새 볼륨이라 테이블이 없다(임베딩 0건). 이름 없는 pg18 볼륨 5개에도 `product_garment_embedding`이 없다 | `docker compose up -d postgres-vector` 후 `\dt`, 볼륨 읽기 전용 확인 |
| 2 | 운영 서버 접속 키가 없어 서버 임베딩 덤프를 받을 수 없다 | 사용자 확인 |
| 3 | BE 시드 상품은 101건이고, 10건 이상인 카테고리는 데님(21)·티셔츠(15) 둘뿐이다. 시드 이미지는 이 Mac에 없다 | `BE/.../product-seed.sql`, `docs/sync-images-to-prod.md` |
| 4 | 운영 임베딩 함수는 `worker/models/sam3/garment_embedding.embed_garment(PIL 이미지)`다. torch·transformers만 있으면 SAM3 없이 부를 수 있고, CUDA가 없으면 CPU로 돈다 | `garment_embedding.py` |
| 5 | 하네스는 npz만 읽는다(`load_catalog`). 카테고리는 문자열이면 되고, 10건 미만 카테고리는 페르소나에서 뺀다 | `rec_eval_data.py` |
| 6 | 이 Mac의 miniconda(3.13)에 numpy·pyarrow·PIL·huggingface_hub는 있고 torch·transformers는 없다 | `import` 확인 |

#### 데이터셋 선택

| 후보 | 이미지 | 규모 | 라이선스 | 판단 |
| --- | --- | --- | --- | --- |
| **`Marqo/deepfashion-inshop`** (DeepFashion In-shop) | 224×224, 쇼핑몰 착용 사진 | 52,591장, 216MB(parquet 1개) | 원본 DeepFashion: 비상업 연구용. HF 카드에 라이선스 표기 없음 | **추천.** CLIP 입력 해상도와 같고, 카테고리(성별 × 의류 16종)가 BE 카테고리와 비슷하다 |
| `Marqo/fashion200k` | 가변(예: 266×430), 쇼핑몰 사진 | 201,624장, 3.5GB | Apache-2.0 | 차선. 라이선스는 가장 깔끔하나 성별 구분이 없고 다운로드가 크다 |
| `ashraq/fashion-product-images-small` (KAGL) | **60×80** | 44,072장, 271MB | 표기 없음 | 제외. 해상도가 낮아 224로 늘리면 벡터 분포가 왜곡된다 |
| `Marqo/KAGL` (원본 해상도) | 1800×2400 | 44,434장, 12.7GB | MIT | 제외. 다운로드가 너무 크다 |

#### 만드는 방법

- **선택 규칙**
  - 한 상품에 여러 시점 사진이 있다(`…_1_front`, `…_2_side` 등). 같은 상품 사진끼리는 거의 같은 벡터라
    SimHit를 부풀린다. **상품당 정면 1장(`_1_front`)만** 쓴다.
  - 카테고리 = `category1`(성별) + `category2`(+ `category3`). 예: `women_tees_tanks`, `men_denim`.
    BE가 성별 상위 카테고리 아래에 세부 카테고리를 두는 구조와 같다.
  - 10건 미만 카테고리는 하네스가 이미 뺀다(별도 처리 없음).
  - 상품 id는 `item_ID`를 정렬한 순번(1부터)으로 매기고, 대응표를 `artifacts/`에 CSV로 남긴다.
- **임베딩**: 운영 함수 `embed_garment`를 그대로 부른다(전처리·정규화가 운영과 같다).
  SAM3 크롭은 하지 않는다(사실 4, 아래 한계 참고).
- **출력**: `artifacts/embeddings_deepfashion.npz`(형식은 `export_embeddings`와 같다). 이후는 기존 순서 그대로
  `python run_rec_eval.py --embeddings artifacts/embeddings_deepfashion.npz`.
- **환경**: 저장소 밖 별도 venv(`~/rec_eval/.venv`)에 torch·transformers·pillow·pyarrow·huggingface_hub를
  설치한다. `AI/` 의존성 파일은 건드리지 않는다.
- **다운로드(모두 무료)**: 데이터셋 parquet 216MB, FashionCLIP 가중치 약 600MB(HF 캐시), PyPI 패키지.
  원본 데이터는 저장소 밖(`~/rec_eval/`, HF 캐시)에만 둔다. 과금 API와 `GMS_API_KEY`는 쓰지 않는다.

#### 코드

- 새 파일 하나: `AI/validation/REC/personalize-eval/rec_eval_proxy_data.py`(PoC). 지금 `rec_eval_proxy*` 이름은 없다.
  - 순수 함수 `select_front_items(item_ids, cat1, cat2, cat3) -> (rows, categories, id_map)`: 정면 선택·카테고리 이름·순번.
    numpy만 쓴다.
  - `main()`: parquet 내려받기 → 선택 → 이미지 디코드 → `embed_garment` → npz와 대응표 저장.
    torch·pyarrow·PIL은 함수 안에서 import한다(CI가 이 모듈을 import해도 numpy만 필요하다).
  - CLI: `python rec_eval_proxy_data.py --out artifacts/embeddings_deepfashion.npz [--limit N]`
- 테스트는 기존 `test_rec_eval_metrics.py`에 더한다(새 파일 없음, numpy만):
  - 정면 사진만 고르고 상품당 1장이다.
  - 카테고리 이름 규칙(`category3`가 없을 때 포함).
  - 같은 입력이면 순번이 같다.
- README의 파일 표와 실행 순서에 대리 데이터 경로를 더한다.

#### 결과 해석 규칙 (미리 정함)

- 하네스 리포트의 2.6 판정은 그대로 적는다. 단 **대리 데이터 판정만으로는 상수를 바꾸지 않는다.**
  - 기준선 대비 우위(현재 설정 > 단일 평균 > 최근 1건 > 무작위)는 결론으로 쓴다. 구조(CH035 다중 관심사)의 근거다.
  - 스윕 결과는 "바꾼다면 어느 방향인가"까지만 적는다. 코사인 하한·τ는 벡터 분포에 묶여 있어 운영으로 옮길 수 없다.
  - 3단계(상수 반영·MMR)는 운영 임베딩으로 같은 하네스를 다시 돌려 확인한 뒤에 범위를 정한다.
- 근접중복률(> 10%)도 대리 데이터 값으로는 MMR 도입을 결정하지 않고 참고로만 적는다.

#### 한계

- 우리 상품이 아니다. 쇼핑몰 착용 사진(사람·배경 포함)과 운영의 SAM3 크롭(배경 제거된 중고 실사진)은 분포가 다르다.
- 후보 풀이 운영보다 훨씬 크다(정면 기준 수천 건 vs 시드 101건). 풀 크기에 따라 SimHit·커버리지가 달라진다.
- 카테고리 = 취향 가정(2.1 A)은 그대로다.

#### 실행 순서 (승인 후)

1. venv 생성과 패키지 설치, 데이터셋·가중치 다운로드
2. `rec_eval_proxy_data.py`와 테스트 작성 → `--limit 50`으로 짧게 확인
3. 전체 임베딩 → 건수·카테고리 분포 보고(멈춤 기준: 10건 이상 카테고리 3개 이상, 합계 200건 이상)
4. `run_rec_eval.py` 실행 → 시드 3회 표준편차와 채택 마진 적용 확인
5. "평가 결과"에 기록(데이터 출처·버전 명시) → `ruff`·`black`·`pytest`

#### 구현 결과 (2.8, 계획과 달라진 것)

1. **CLI를 하위 명령 둘로 나눴다.** `embed --out … [--limit N]`(임베딩)과 `sample --src … --out … --n … --seed …`
   (풀 크기 민감도용 표본 npz). 표본은 임베딩을 다시 계산하지 않고 전체 npz에서 고른다.
2. **상품 단위를 데이터셋 상품 id(`id_XXXXXXXX`)로 정했다.** 같은 id에 촬영 묶음(`_01`, `_02` …)이 여럿이면
   번호가 가장 작은 묶음의 정면 1장만 쓴다. 정면 사진 12,827장 → 상품 7,944건.
3. 대응표는 `<out>.ids.csv`(순번 · 데이터셋 상품 id · 카테고리)로 `artifacts/`에 남긴다.
4. 임베딩은 `~/rec_eval/.venv`(torch 2.15.0, torchvision 0.29.2, transformers 5.26.0)에서
   `HF_HUB_OFFLINE=1`로 돌렸다(가중치·데이터셋은 미리 받은 HF 캐시). 7,944건 CPU 임베딩은 수 분 걸렸다.
   하네스는 기존 환경(miniconda)에서 돌렸다.

#### 미결정 (2.8) — 셋 다 제안대로 결정됨 (2026-12-04)

1. **데이터셋.** 제안: DeepFashion In-shop. 비상업 연구용 라이선스이고, 원본·이미지는 저장소에 넣지 않고 숫자만 기록한다.
   라이선스를 더 엄격히 보려면 fashion200k(Apache-2.0, 3.5GB)로 바꾼다.
2. **풀 크기 민감도.** 제안: 전체로 한 번, 1,000건 무작위 표본(시드 고정)으로 한 번 더 돌려 결론이 같은지 본다.
   결론이 다르면 "풀 크기에 민감"이라고 적는다.
3. **결과 해석 규칙(위).** 제안대로 대리 데이터로는 상수를 바꾸지 않는다.

### 2.9 추가 측정 — 페르소나 3,000명 (2026-12-04, 사용자 요청)

2단계 결과에서 현재 설정과 단일 평균 벡터의 SimHit@20 차이(+2.4%p)가 시드 표준편차(2.5%p) 안이라 구분되지 않았다.
페르소나 수를 늘려 시드 간 편차를 줄이고 다시 판정한다.

- **실행**: 대리 데이터 전체(7,944건) 그대로, `python run_rec_eval.py --embeddings artifacts/embeddings_deepfashion.npz
  --personas 3000 --seeds 3 --out artifacts/p3000/`. 코드 변경 없음. 시드·τ·기준 시각은 2단계와 같다.
- **기대**: 표준편차는 대략 √10배 줄어 1%p 안팎이 된다. 2%p보다 작으면 채택 마진은 2%p로 돌아간다(2.6 규칙 그대로).
- **미리 정한 판정**
  - 채택 규칙(2.6)은 그대로 적용한다. 2.8 해석 규칙도 그대로다(대리 데이터로는 상수를 바꾸지 않는다).
  - 현재 설정 vs 단일 평균 벡터: SimHit@20 차이가 두 설정 시드 표준편차 중 큰 값의 2배 이상이면 "구분된다", 아니면
    "구분되지 않는다"로 적는다. CatHit·ILD·커버리지 방향이 2단계와 같은지도 적는다.
- **기록**: 이 문서 "평가 결과"의 "추가 측정" 절과 Notion.

## 3단계 — 결과에 따른 조정 (2단계 결과를 본 뒤 이 문서에 범위를 추가)

- 채택 규칙을 통과한 상수만 `profile.py`에서 바꾸고, 테스트 기대값을 갱신한다.
- **MMR 재정렬**은 근접중복률이 10%를 넘을 때만 넣는다.
  - `merge` 안에서 묶음별 결과를 λ = 0.7로 재정렬한다.
  - `find_nearest`가 이미 결과 벡터를 돌려주므로 추가 조회가 없다.
  - λ도 2단계 하네스로 0.5 / 0.7 / 0.9를 비교해 고른다.

## 구현 세부 (규칙 수준 — AI 세션에서 그대로 따라 만들 것)

- **로컬 테스트 실행**: `RESULTS_DIR=<쓰기 가능한 경로> pytest -q`. 기준선은 CH035 머지 시점의
  1313 passed, 23 skipped다.

### 1단계 — 삭제 API

- **`embedding_store.delete_product_embedding(product_id: int) -> bool`**
  - 먼저 `_ensure_candidate_table()`을 부른다. 후보 테이블이 아직 없는 DB에서도 동작해야 한다.
  - 한 `Session`, 한 트랜잭션에서 후보 행을 지우고 임베딩 행을 지운다.
  - 반환값은 임베딩 행을 지웠는지다. `SQLAlchemyError`는 잡지 않는다.
- **`PersonalizeService`**
  - 생성자에 `delete_embedding` 주입 인자를 더한다(기본 `embedding_store.delete_product_embedding`).
  - `delete_embedding(product_id) -> bool`은 기존 `_call`로 감싼다. `SQLAlchemyError`가 `VectorStoreUnavailable`이 된다.
- **라우터** `personalize/router.py`
  - `@router.delete("/products/{product_id}/embedding", status_code=204)`
  - `product_id`는 `Path(gt=0)`이라 0 이하는 422다.
  - 반환은 `Response(status_code=204)`. 지운 게 없어도 204다.
  - `VectorStoreUnavailable`은 기존 엔드포인트처럼 503으로 바꾼다.
- **테스트**(새 파일 없이 기존 파일에 추가)
  - `test_embedding_store_candidates.py`, SQLite
    - 임베딩과 후보 행이 함께 지워진다.
    - 없는 id는 False이고 예외가 없다.
    - 후보 테이블이 없는 상태에서도 동작한다.
  - `test_personalize_router.py`, 가짜 저장소
    - 204, 없는 id도 204
    - 0 → 422
    - 저장소 예외 → 503

### 2단계 — 평가 하네스

**운영 코드 변경(하나뿐)**

- `profile.weigh_signals(..., type_weights: Mapping[str, float] = TYPE_WEIGHTS)`
  - 기본값 동작은 그대로다.
  - `half_life_days=math.inf`이면 감쇠가 없어야 한다(`0.5 ** 0 = 1`).
- 테스트를 `test_personalize_profile.py`에 추가한다.
  - 사용자 가중치를 넘기면 순서가 바뀐다.
  - 반감기 ∞이면 경과일과 무관하게 같은 가중치다.

**`validation/REC/personalize-eval/` 파일**

- **`rec_eval_data.py`**: 데이터 준비
  - `export_embeddings(out_path)`
    - 로컬 `postgres-vector`에서 전체 임베딩을 읽어 npz로 쓴다.
    - npz 구성: `ids` int64[N], `vectors` float32[N, 512](L2 정규화), `categories` str[N](없으면 `""`)
    - CLI: `python rec_eval_data.py export --out artifacts/embeddings.npz`
  - `Catalog`(위 세 배열 + `index_of: dict[int, int]`)와 `load_catalog(path)`
  - `build_personas(catalog, *, n=300, seed, now)`
    - 상품이 10개 이상인 카테고리만 쓴다.
    - 페르소나마다 카테고리 수는 1개(확률 0.6) 또는 2개(0.4)다.
    - 신호 수는 3~12개이고, 상품은 비복원 추출한다.
    - 유형 분포 `TYPE_MIX = {WISH: 0.5, TRYON: 0.2, BID: 0.2, PURCHASE: 0.1}`(가정 상수, 결과에 명시)
    - `occurred_at`은 `now`에서 0~90일 전 균등 분포다.
    - 반환: `Persona(key, signals, heldout_product_id)`
  - `split_last(signals)`: 시간순 마지막 1건을 가린다. 합성과 실데이터가 같은 함수를 쓴다.
  - `load_real_personas(csv_path, catalog)`
    - 신호 3건 미만 회원은 버린다.
    - 임베딩이 없는 신호 상품도 버리고, 버린 수를 리포트에 적는다.
- **`export_rec_signals.sql`**: 사용자가 `psql`로 실행
  - 047 2.3 규칙대로 네 유형을 `UNION ALL`한다.
  - 컬럼: `member_hash, product_id, type, occurred_at`
  - `member_hash = md5(member_id::text || :'salt')`. pgcrypto 없이 되는 내장 함수다.
  - 출력은 `\copy (…) to 'artifacts/signals.csv' csv header`다.
- **`rec_eval_metrics.py`**: numpy만 쓰는 순수 함수
  - `sim_hit(rec_ids, heldout_id, catalog, tau)`, `cat_hit`, `exact_hit`
  - `intra_list_diversity(vectors)`
    - 1건 이하이면 `nan`
    - 같은 벡터만 있으면 0
    - 직교 벡터만 있으면 1
  - `near_dup_rate(vectors, cut=0.95)`
  - `coverage(lists, pool_size)`
  - `similarity_tau(catalog, *, seed, max_pairs=20_000, quantile=0.9)`: 같은 카테고리 쌍 코사인의 상위 10% 지점
- **`run_rec_eval.py`**: 실행과 리포트
  - `InMemoryIndex(catalog).nearest(vector, k, exclude, min_score) -> list[profile.Neighbor]`
    - 행렬곱 + `argpartition`
    - 운영 후보 필터는 없다(사실 3).
  - `EvalConfig(half_life_days, cluster_threshold, min_score, type_weights, max_clusters=4)`
  - `recommend(signals, config, index, k, now)`
    - 운영 서비스와 같은 순서다: `weigh_signals` → `build_clusters` → 묶음별 `nearest` → `merge`
    - 신호 상품은 제외한다.
  - 기준선
    - 단일 평균 벡터: `max_clusters=1`, `cluster_threshold=-1.0`, 반감기 ∞, 가중치 전부 1.0
    - 최근 신호 1건 kNN
    - 무작위(시드 고정)
  - 스윕
    - 2.5의 200개 조합 × 시드 3개(합성 페르소나만 시드를 바꾼다)
    - `now`는 데이터의 최대 `occurred_at` + 1일로 고정한다(재현성).
  - CLI
    - `python run_rec_eval.py --embeddings artifacts/embeddings.npz [--signals artifacts/signals.csv] --personas 300 --seeds 3 --out artifacts/`
  - 출력
    - `rec_eval_results.csv`(조합 × 데이터셋 × 지표)
    - `rec_eval_report.md`
      - 현재 설정 대비 상위 10개 조합
      - 기준선 표
      - τ 값
      - 채택 규칙 판정
      - 버린 신호 수
- **`test_rec_eval_metrics.py`**: CI에서 실행, numpy만 사용
  - 지표 경계값(τ 바로 위·아래, ILD 0과 1, 근접중복률)
  - `InMemoryIndex`의 제외·하한·순서
  - 페르소나가 같은 시드에서 같다
  - 가린 신호가 시간상 마지막이다
- **사전 확인**: 테스트 파일을 넣으면 이 폴더가 `sys.path` 맨 앞에 올라간다(AI/CLAUDE.md).
  - 지금 `validation/`·`test/`에 `rec_eval*` 이름은 없다.
  - `artifacts/`는 이 폴더의 `.gitignore`로 제외한다.

**사용자 실행 순서**

```bash
cd AI/validation/REC/personalize-eval
python rec_eval_data.py export --out artifacts/embeddings.npz         # 로컬 postgres-vector 필요
python run_rec_eval.py --embeddings artifacts/embeddings.npz          # 합성만
# (선택) psql -v salt=<임의 문자열> -f export_rec_signals.sql  → artifacts/signals.csv
# (선택) python run_rec_eval.py --embeddings ... --signals artifacts/signals.csv
```

## 구현 목록

### 1단계

- [x] `embedding_store.delete_product_embedding` + `DELETE /recommend/products/{product_id}/embedding`
- [x] 테스트(SQLite 삭제·멱등·후보 동시 삭제, 라우터 204·422·503)
- [x] `api-reference.md` 갱신, CH036 체크리스트 1-D 이동 표시(CH036 쪽에 이미 반영)
- [x] `ruff check .` / `black --check .` / `pytest -q` (1335 passed, 23 skipped)

### 2단계

- [x] `profile.weigh_signals`에 `type_weights` 인자 추가(기본값 동일) + 테스트
- [x] `validation/REC/personalize-eval/`: 임베딩 내보내기, 합성 페르소나, 지표, 스윕, 리포트
- [x] `test_rec_eval_metrics.py`: 지표 계산을 작은 합성 벡터로 검증(CI에서 실행)
- [x] 실데이터 신호 내보내기 SQL(회원 id 해시, 출력 gitignore)
- [x] 로컬 실행 → "평가 결과"에 기록 (운영 임베딩 대신 대리 데이터, 2.8)
- [x] `rec_eval_proxy_data.py`(대리 데이터 임베딩) + 테스트 3개(`test_rec_eval_metrics.py`)

### 구현 중 확인·변경한 것

- 신호 SQL은 `\copy` 대신 `\pset format csv` + `\o`로 쓴다. psql은 `\copy` 안에서 `:'salt'`를 치환하지
  않는다. DDL이 없어 읽기 전용 계정으로도 돈다(psql 12+). `salt`가 없으면 멈춘다.
- `tryon_result.status = 'SUCCESS'` 조건은 **BE 확인 필요**다. `BE/docs/db/schema.sql`에는 `status` 컬럼이
  없고 엔티티(`TryOnResult.java`)와 047 2.3에는 있다. SQL에 주석으로 표시했다.
- 스윕은 (반감기, 묶음 임계값, 가중치, k)마다 하한 없이 최근접을 한 번 구하고, 코사인 하한 4개는 `merge`에서
  거른다. 상위 k를 거른 결과와 거른 뒤 상위 k가 같아서 결과는 동일하고 약 4배 빠르다.
- 채택 마진: 현재 설정의 시드 3회 표준편차가 2%p를 넘으면 표준편차의 2배, 아니면 2%p(미결정 2).
  실데이터는 회원 30명 이상일 때만 판정에 쓴다.
- 합성 데이터 스모크 실행(상품 360개·6개 카테고리)으로 리포트·CSV 생성까지 확인했다. 숫자는 의미 없다.

### 3단계

- [ ] 채택 규칙을 통과한 상수 반영 — **해당 없음(대리 데이터 판정: 통과 조합 없음, 상수 유지)**
- [ ] (근접중복률 > 10%일 때만) MMR — **해당 없음(근접중복률 최대 0.05%)**

#### 3단계 범위 제안 (2026-12-04, 승인 대기)

- **코드 변경 없음.** `profile.py` 상수와 MMR은 그대로 둔다.
- **운영 임베딩을 다시 확보하면** 같은 하네스로 한 번 더 돌린다(`rec_eval_data.py export` → `run_rec_eval.py`).
  코사인 하한(`MIN_SCORE`)이 대리 데이터에서는 아무 영향이 없었으므로, SAM3 크롭 분포에서도 그런지가 핵심 확인 항목이다.
- **반감기와 유형 가중치는 합성 페르소나로는 판단하지 않는다.** 합성 신호는 유형과 경과일을 취향과 무관하게 무작위로
  정하므로(2.1 A), 두 상수는 구조상 효과가 나올 수 없다. 실데이터 신호(2.1 B)가 생길 때까지 현재값을 유지한다.

## 평가 결과

> 대리 데이터(2.8) 결과다. 숫자는 `artifacts/full/`·`artifacts/s1000/`의 `rec_eval_report.md`(표준편차·근접중복률
> 원값은 `rec_eval_results.csv`)에서 옮겼다. 합성 페르소나는 카테고리 = 취향 가정이라 **설정 간 비교에만** 쓴다.
> 실데이터 평가(2.1 B)는 하지 않았다.

### 실행 조건

| 항목 | 값 |
| --- | --- |
| 실행일 | 2026-12-04 |
| develop-AI 커밋 | `6efad073` |
| 데이터 | DeepFashion In-shop(`Marqo/deepfashion-inshop`) 상품당 정면 1장, `patrickjohncyh/fashion-clip`(`embed_garment`), SAM3 크롭 없음 |
| 임베딩 | 전체 **7,944건**, 카테고리 빈 행 **0건**, 카테고리 23개(10건 이상 22개, 7,937건) |
| 민감도 표본 | 위에서 1,000건(시드 0). 카테고리 23개 중 10건 이상 17개 |
| 페르소나 | 300명 × 시드 3개(0, 1, 2), 기준 시각 2026-01-01T00:00:00+00:00(고정) |
| 유형 분포(가정) | WISH 0.5 / TRYON 0.2 / BID 0.2 / PURCHASE 0.1 |
| τ | 전체 **0.7623**, 1,000건 **0.7668** (같은 카테고리 쌍 코사인 상위 10%) |

카테고리 분포(전체): women_blouses_shirts 1,426 · women_tees_tanks 1,387 · women_dresses 1,263 · women_shorts 467 ·
women_sweaters 430 · women_jackets_coats 356 · women_rompers_jumpsuits 324 · men_tees_tanks 311 · women_pants 298 ·
women_skirts 286 · women_graphic_tees 278 · women_cardigans 229 · women_sweatshirts_hoodies 152 · men_shorts 127 ·
men_pants 121 · men_sweatshirts_hoodies 88 · men_shirts_polos 84 · men_sweaters 78 · women_denim 68 · men_denim 61 ·
women_leggings 55 · men_jackets_vests 48 · men_suiting 7

### 비교 대상 (전체 7,944건)

현재 설정 = 반감기 30일 / 묶음 0.70 / 하한 0.55 / 가중치 current.

| k | 설정 | SimHit | CatHit | Hit | ILD | 근접중복률 | 부족률 | 커버리지 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 8 | 현재 설정 | 0.602 | 0.941 | 0.026 | 0.244 | 0.000 | 0.000 | 0.182 |
| 8 | 단일 평균 벡터 | 0.606 | 0.882 | 0.028 | 0.173 | 0.000 | 0.000 | 0.131 |
| 8 | 최근 신호 1건 kNN | 0.429 | 0.813 | 0.019 | 0.192 | 0.000 | 0.000 | 0.214 |
| 8 | 무작위 | 0.130 | 0.290 | 0.001 | 0.395 | 0.000 | 0.000 | 0.262 |
| 20 | 현재 설정 | 0.722 | 0.964 | 0.064 | 0.244 | 0.000 | 0.000 | 0.336 |
| 20 | 단일 평균 벡터 | 0.698 | 0.906 | 0.063 | 0.189 | 0.000 | 0.000 | 0.240 |
| 20 | 최근 신호 1건 kNN | 0.549 | 0.854 | 0.043 | 0.210 | 0.000 | 0.000 | 0.403 |
| 20 | 무작위 | 0.289 | 0.516 | 0.002 | 0.395 | 0.000 | 0.000 | 0.530 |
| 60 | 현재 설정 | 0.826 | 0.978 | 0.146 | 0.257 | 0.000 | 0.000 | 0.595 |
| 60 | 단일 평균 벡터 | 0.801 | 0.924 | 0.156 | 0.215 | 0.000 | 0.000 | 0.446 |
| 60 | 최근 신호 1건 kNN | 0.674 | 0.882 | 0.124 | 0.235 | 0.000 | 0.000 | 0.690 |
| 60 | 무작위 | 0.513 | 0.754 | 0.008 | 0.395 | 0.000 | 0.000 | 0.897 |

SimHit@20 시드 간 표준편차(CSV): 현재 설정 0.0250, 단일 평균 벡터 0.0241, 최근 1건 0.0164, 무작위 0.0398.

1,000건 표본(k=20): 현재 설정 SimHit 0.684 / CatHit 0.974 / ILD 0.282 / 커버리지 0.821, 단일 평균 벡터 0.680 / 0.932 /
0.244 / 0.669, 최근 1건 0.573 / 0.868 / 0.260 / 0.904, 무작위 0.258 / 0.538 / 0.393 / 0.998.

**읽은 것**

- 현재 설정은 최근 1건 kNN·무작위보다 모든 k에서 SimHit·CatHit가 높다.
- 단일 평균 벡터와는 **SimHit로 구분되지 않는다**(k=20에서 +2.4%p, 1,000건에서 +0.4%p — 시드 표준편차 약 2.5%p 안,
  k=8에서는 0.602 vs 0.606). 대신 **CatHit·ILD·커버리지가 두 풀, 세 k 모두에서 높다**(k=20 전체: CatHit 0.964 vs 0.906,
  ILD 0.244 vs 0.189, 커버리지 0.336 vs 0.240). 다중 관심사 구조(CH035)는 "덜 정확하지 않으면서 여러 관심사를 더
  고르게 덮는다"는 근거로 쓸 수 있다.

### 스윕 (k=20)

| 풀 | 현재 설정 SimHit | 상위 조합 | 상위 SimHit | 차이 |
| --- | --- | --- | --- | --- |
| 전체 | 0.722 | 반감기 ∞ / 묶음 0.70 / 하한 0.45~0.60 / 가중치 equal | 0.730 | +0.8%p |
| 1,000건 | 0.684 | 반감기 60일·∞ / 묶음 0.70 / 하한 0.45~0.55 / 가중치 current | 0.690 | +0.6%p |

- 상위 10개 조합의 차이는 전체 +0.3~+0.8%p, 1,000건 +0.4~+0.6%p로 모두 시드 표준편차(2.5%p)보다 작다.
- **코사인 하한 0.45~0.60은 결과를 거의 바꾸지 않았다.** 전체 풀 상위 조합은 네 하한의 지표가 같고, 1,000건에서도
  0.60일 때 SimHit 차이가 0.1%p다. 이 데이터에서는 상위 이웃 대부분의 코사인이 하한보다 높다. 부족률은 전체 스윕에서 0,
  1,000건 스윕 최대 0.0011이다.
- 묶음 임계값 0.70은 두 풀 모두 상위 조합에 있다.
- 반감기 ∞·가중치 equal이 위에 오는 것은 합성 신호의 경과일·유형이 취향과 무관한 난수이기 때문이다(2.1 A). 실제
  선호 방향으로 읽지 않는다.

### 채택 규칙(2.6) 판정

현재 설정의 SimHit@20 시드 표준편차 0.0250 > 2%p이므로 마진은 그 2배인 **5.0%p**(리포트 표기)다.

| 조건 | 판정 |
| --- | --- |
| SimHit@20이 현재보다 5.0%p 이상 높다 | **미통과** — 최대 +0.8%p(전체), +0.6%p(1,000건) |
| ILD@20이 0.05 넘게 떨어지지 않는다 | 통과 — 상위 조합 ILD 0.240(전체, 현재 0.244), 0.281(1,000건, 현재 0.282) |
| 부족률이 늘지 않는다 | 통과 — 상위 조합 0.000 |
| (실데이터 조건) | 해당 없음 — 실데이터 미사용 |

**통과한 조합 없음 → 상수 유지.** 두 풀(전체·1,000건) 결론이 같다. 2.8 해석 규칙에 따라 통과했더라도 상수는 바꾸지 않았을 것이다.

### 근접중복률 (MMR 도입 조건 > 10%)

- 리포트 표기는 모든 설정·k에서 0.000이고, CSV 원값 최대도 0.0005(0.05%)다. **10%에 한참 못 미친다 → MMR 넣지 않는다**(대리 데이터라 참고).
  상품당 정면 1장만 써서 같은 상품의 다른 사진이 없다는 점도 감안해야 한다.

### 한계

- 합성 페르소나는 카테고리 = 취향 가정이라 설정 간 비교에만 쓴다. 반감기·유형 가중치는 이 생성 방식으로는 효과가 나올 수 없다.
- 대리 데이터다. 쇼핑몰 착용 사진(사람·배경 포함)이고 운영의 SAM3 크롭과 분포가 다르다. τ·코사인 하한 결과는 운영으로 옮기지 않는다.
- 후보 풀이 운영보다 크다(7,944건). 1,000건 표본으로도 결론은 같았다.
- **실데이터 평가는 하지 않았다**(운영 서버 접근 불가, 2.1 B).

### 추가 측정 — 페르소나 3,000명 (2.9)

대리 데이터 전체(7,944건), 페르소나 3,000명 × 시드 3개(0, 1, 2), τ 0.7623, 기준 시각 동일. 실행 34분 40초.
숫자는 `artifacts/p3000/rec_eval_report.md`, 표준편차는 `rec_eval_results.csv`.

| k | 설정 | SimHit | CatHit | ILD | 커버리지 | SimHit 시드 표준편차 |
| --- | --- | --- | --- | --- | --- | --- |
| 8 | 현재 설정 | 0.597 | 0.941 | 0.244 | 0.577 | 0.0060 |
| 8 | 단일 평균 벡터 | 0.603 | 0.892 | 0.173 | 0.369 | 0.0022 |
| 20 | 현재 설정 | 0.711 | 0.964 | 0.243 | 0.777 | 0.0027 |
| 20 | 단일 평균 벡터 | 0.695 | 0.915 | 0.189 | 0.536 | 0.0080 |
| 20 | 최근 신호 1건 kNN | 0.547 | 0.856 | 0.209 | 0.875 | 0.0078 |
| 20 | 무작위 | 0.272 | 0.496 | 0.395 | 0.999 | 0.0044 |
| 60 | 현재 설정 | 0.810 | 0.976 | 0.256 | 0.936 | 0.0078 |
| 60 | 단일 평균 벡터 | 0.791 | 0.936 | 0.214 | 0.748 | 0.0043 |

- **시드 표준편차가 줄었다.** 현재 설정 SimHit@20 0.0250 → **0.0027**. 2%p보다 작아 채택 마진이 **2.0%p**로 돌아갔다(리포트 표기).
- **채택 규칙(2.6)**: SimHit@20 +2.0%p 이상 — **미통과**(상위 조합 반감기 ∞ / 묶음 0.70 / 가중치 equal, 0.720, +0.9%p).
  ILD@20 — 통과(0.239, 현재 0.243). 부족률 — 통과(0.000). **통과 조합 없음 → 상수 유지.** 2단계와 같다.
- **현재 설정 vs 단일 평균 벡터(2.9 판정 규칙)**: SimHit@20 차이 +1.57%p(CSV 0.7107 − 0.6950), 기준은 두 표준편차 중
  큰 값(0.0080)의 2배 = 1.60%p. **기준에 0.03%p 못 미쳐 "구분되지 않는다"**(경계). 참고로 k=60은 +1.93%p로 기준(2 × 0.0078
  = 1.56%p)을 넘고, k=8은 −0.67%p로 기준(1.20%p) 안이다.
- **CatHit·ILD·커버리지 방향은 2단계와 같다.** 세 k 모두 현재 설정이 높다(k=20: CatHit 0.964 vs 0.915, ILD 0.243 vs 0.189,
  커버리지 0.777 vs 0.536).
- 근접중복률 최대 0.07%(CSV 0.00068), 스윕 부족률 최대 0 — MMR 판단은 2단계와 같다.
- 코사인 하한 0.45~0.60은 이번에도 상위 조합 지표를 바꾸지 않았다.

**정리**: 페르소나를 늘려도 결론은 같다. 상수 유지, MMR 불필요. 다중 관심사 구조는 정확도(SimHit)에서는 단일 평균 벡터와
같은 수준이고(k=20 경계, k=60 소폭 우위), 카테고리 적중·다양성·커버리지에서 일관되게 앞선다.

## 범위 밖

- 실시간 갱신(BE 047 5절), 라이브 추천, 온보딩 관심 앵커, 사이즈 적합도 — CH035 3단계
- 온라인 A/B 테스트. 트래픽이 없다.
- 임베딩 모델 교체·파인튜닝

## 확인이 필요한 미결정 사항

1. **실데이터(2.1 B)를 어느 DB에서 뽑을지.** 운영 DB는 개인정보가 섞인다(해시 처리해도 반출이다).
   로컬·개발 DB에 시드 데이터만 있다면 합성(A)만으로 결론을 낸다. 제안: A로 먼저 결론을 내고, B는 운영
   데이터 반출이 허용될 때만 한다.
2. **채택 규칙의 2%p 기준.** 합성 데이터의 회원 수에 따라 노이즈가 이보다 클 수 있다. 시드를 바꿔 3회
   돌린 표준편차가 2%p보다 크면 기준을 표준편차의 2배로 올린다.
