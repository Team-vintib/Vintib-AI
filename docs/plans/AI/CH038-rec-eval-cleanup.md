# CH038 추천 후속 — 임베딩 삭제 API와 개인화 추천 평가·조정

> 상태: **1·2단계 승인됨 (2026-12-03)** — 3단계는 2단계 평가 결과를 본 뒤 범위를 추가해 다시 승인받는다.
> 에픽 `[REC] 추천`(`S15P11A108-206`). Jira: 1단계 `S15P11A108-604`, 2·3단계 `S15P11A108-605`.
> 구현은 `AI/` 폴더에서 연 세션에서 한다.
> 선행: CH035 1단계(PR `[REC] 개인화 추천을 의류 임베딩 기반으로 전환`). 머지 전에는
> `feat/206-rec-eval-cleanup` 브랜치를 그 위에 쌓고, 머지 후 `develop-AI`로 리베이스한다.
> 미결정 1은 제안대로 합성(A)으로 먼저 결론을 낸다. 미결정 2(2%p)는 시드 3회 표준편차를 보고 판단한다.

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
- [ ] 사용자 로컬 실행 → "평가 결과"에 기록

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

- [ ] 채택 규칙을 통과한 상수 반영
- [ ] (근접중복률 > 10%일 때만) MMR

## 평가 결과

(2단계 실행 후 기록)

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
