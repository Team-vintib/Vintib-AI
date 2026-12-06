# CH040 GMS 키 만료 전 데이터 확보

> 상태: **승인됨 (2026-12-04)** — 미결정 3·4는 제안대로, 1(예산)은 계획 출력을 본 뒤 정한다.
> 에픽 `[PROD] 상품 등록·판매`(`S15P11A108-211`). Jira `S15P11A108-607`.
> 관련: CH017(관측 원장), CH016(내부 시세 헤지, 보류), CH030(내부 텍스트 매칭), CH031(LLM 속성 추출),
> CH015(히스토그램 스윕).
> ⛔ `AI/CLAUDE.md` 하드 룰: 이 계획의 GMS 호출 스크립트는 **Claude가 작성만 하고 실행은 사용자가 한다.**
> 테스트는 GMS 호출을 가짜 함수로 바꿔 끼워 네트워크 없이 돈다.

## 배경/목표

GMS 키가 곧 만료된다. 키가 없어지면 실제 웹 시세 검색(`llm_web_search`)과 LLM 속성 추출을 다시 할 수 없다.
만료 전에 **나중에 다시 만들 수 없는 데이터**(웹 중고 시세 매물, 상품명 속성 라벨)를 정해 둔 호출 상한 안에서
최대한 모아 파일로 남기고, 관측 원장(`pricing_search_observation`)에 적재할 수 있게 한다. 만료 뒤 운영 설정을
GMS 없이 도는 쪽으로 바꾸는 절차도 정리한다.

## 확인한 사실 (origin/develop-AI 046e0668, 2026-12-04)

| # | 사실 | 근거 |
| --- | --- | --- |
| 1 | 운영 코드에서 GMS를 부르는 곳은 둘뿐이다. 시세 검색 `LlmWebSearchCompsSource`(`gemini-3.5-flash`, 웹검색 그라운딩, 응답 상한 4096토큰, 90초)와 속성 추출 `LlmAttributeExtractor`(같은 모델, 검색 없음, 256토큰, 15초) | `app/pricing/comps.py:158-251`, `attribute_extraction.py:73-138` |
| 2 | 채팅·품질검수·워커·`scripts/`는 GMS를 쓰지 않는다 | grep |
| 3 | 관측 원장은 `estimate()`가 실제 검색을 한 번 할 때마다 파싱된 매물만 적는다. **원본 응답(그라운딩 URL 포함)은 어디에도 남지 않는다** | `service.py:168-181`, `store.py:40-55` |
| 4 | 원장을 한꺼번에 채우는 스크립트가 없고, 원장을 읽는 코드도 없다(`fetch_recent`는 정의만 있음). `init_schema()`를 부르는 곳도 없다 | grep |
| 5 | 원장은 AI 벡터 DB(`vector_db_*` 설정, 기본 localhost:5433 `vintib_rag`)에 있다. `fetched_at`은 DB 기본값(now)이라 지난 시각을 넣을 수 없다 | `store.py`, `app/core/db.py` |
| 6 | 속성 추출 결과는 저장되지 않는다. 키가 없거나 호출이 실패하면 정규식 추출로 돌아간다 | `attribute_extraction.py` |
| 7 | 검색 쿼리는 `build_query(상품명, 브랜드, 6종 카테고리)`로 만든다 | `comps.py:75-90` |
| 8 | 실제 등록 상품은 `product_corpus_item`(제목·`brand_id`·BE `category_id`)에 있고, 브랜드 이름은 `GET /api/brands` 캐시로 얻는다 | `product_corpus.py` |
| 9 | 히스토그램 스윕(`run_histogram_sweep.py`)은 `--backend gemini --limit --repeat --pool-out`을 받고, 파일로는 `--pool-out` JSONL만 남긴다. 미리 호출 수를 보여 주는 기능이 없다 | `validation/PRICE/pricing-histogram-check/` |
| 10 | 시세 검색 백엔드가 `llm_web_search`인데 키가 만료되면 `CompsUnavailable`이 올라가 가격 산정이 실패한다 | `comps.py:189-203`, `service.py:76` |
| 11 | `AI/.gitignore`에 `validation/PRICE` 결과 폴더 규칙이 없다. 결과를 만들면 커밋 대상이 된다 | `AI/.gitignore` |

## 무엇을 얼마나 모을지 (호출 1건당 가치 순)

| 순위 | 묶음 | 입력 | 호출 수 | 남기는 것 | 만료 뒤 쓰임 |
| --- | --- | --- | --- | --- | --- |
| A | **실등록 상품 시세** | `product_corpus_item` 전체(제목·브랜드·카테고리) | 상품당 1건(검색 포함) | 원본 응답 + 파싱 매물 | 원장 적재. CH016·CH030 내부 시세 근거와 비교·보강 |
| B | **실등록 상품명 속성 라벨** | A와 같은 상품명 | 상품당 1건(검색 없음, 저렴) | 브랜드·키워드 라벨 | 정규식 추출기 평가셋, 규칙 보강 |
| C | **브랜드 × 카테고리 시세 격자** | `GET /api/brands` 브랜드 × 6종 카테고리 | 칸당 1건(검색 포함) | A와 같음 | 등록 상품이 없는 브랜드·카테고리의 시세 근거 |
| D | **웹 매물 제목 속성 라벨** | A·C에서 모은 매물 제목(중복 제거) | 제목당 1건(검색 없음) | B와 같음 | 실제 중고 매물 제목 기준의 라벨. 평가셋을 넓힌다 |
| E | (선택) 히스토그램 스윕 판정 풀 | 기존 10개 쿼리, R0 | 10건 | `--pool-out` JSONL | CH015 적합성 판정용. CH015 결론이 이미 있으면 생략 |

검색이 붙는 호출(A·C)이 비싸고, 검색 없는 호출(B·D)은 응답이 짧아 싸다. 예산이 모자라면 C·D를 줄인다.
정확한 호출 수는 스크립트가 실행 전에 묶음별로 계산해 보여 준다(아래 안전장치).

## 작업 내용

### 1. 수집 스크립트 `AI/scripts/capture_gms_data.py`

- 묶음 A~D를 `--phase A,B,C,D`로 고른다. 모델은 각 묶음이 운영에서 쓰는 설정(`registry`)을 그대로 읽는다.
  **모델을 바꾸는 옵션은 두지 않는다**(고가 모델 금지 규칙).
- 프롬프트·파싱은 운영 코드를 그대로 쓴다. 운영 동작을 바꾸지 않고 다음만 공개 함수로 뺀다.
  - `comps.py`: 쿼리 → 프롬프트, 원본 응답 → 매물 목록.
  - `attribute_extraction.py`: 상품명 → 프롬프트, 응답 텍스트 → 라벨.
- 입력 만들기
  - A·B: `product_corpus_item`을 읽는다. 브랜드 이름은 별칭 사전을 뒤집어 얻는다. BE `category_id` → 6종 카테고리
    매핑이 코드에 있으면 쓰고, 없으면 카테고리 없이 쿼리를 만든다(구현 때 확인).
  - C: 브랜드 목록 × 6종. 쿼리는 `build_query(브랜드, None, 카테고리)`.
  - D: A·C 결과 파일의 매물 제목. 정규화 후 중복을 뺀다.
  - 같은 쿼리·상품명은 한 번만 부른다.
- 출력(커밋하지 않는 폴더 `AI/data/gms_capture/`, `.gitignore`에 추가)
  - `comps_raw.jsonl`: 쿼리, 입력 출처(상품 id 또는 격자 칸), 호출 시각, 모델, HTTP 상태, **원본 응답 JSON 전체**.
  - `attr_labels.jsonl`: 상품명, 출처, 호출 시각, 모델, 응답 텍스트, 파싱한 브랜드·키워드.
  - `run_log.jsonl`: 실행마다 묶음별 계획·실제 호출 수, 오류 수, 중단 이유.
- 키는 지금처럼 `GMS_API_KEY`(환경변수 또는 `AI/.env`)에서 읽고, 로그·파일에 남기지 않는다.

### 2. 안전장치

- **기본은 계획만 출력한다.** 묶음별 입력 수, 이미 받은 것, 이번에 부를 호출 수(검색 포함/미포함 따로),
  모델 이름을 보여 주고 끝난다. 실제 호출은 `--execute`와 `--max-calls N`을 둘 다 줘야 한다.
- 이어 받기: 출력 파일에 이미 있는 쿼리·상품명은 다시 부르지 않는다. 중간에 끊겨도 같은 명령으로 이어 간다.
- 호출 사이 대기 `--sleep`(기본 1초). 인증·쿼터 오류(401·403·429)가 연달아 3번 나면 멈춘다(키 만료 신호).
- 매 호출 직후 파일에 한 줄씩 적고 바로 플러시한다. 묶음 순서는 A → B → C → D로 고정한다.

### 3. 원장 적재 스크립트 `AI/scripts/import_gms_observations.py` (GMS 호출 없음)

- `comps_raw.jsonl`을 지금의 파서로 다시 파싱해 `pricing_search_observation`에 넣는다. 출처 키는
  `llm_web_search`(원장은 실제 GMS 관측만 담는다는 CH020 원칙 유지), `fetched_at`은 실제 호출 시각을 쓴다.
- `store.save_observations`에 선택 인자 `fetched_at`을 더한다(기본은 지금처럼 DB 기본값).
- 시작할 때 `init_schema()`를 부른다. 같은 쿼리·같은 호출 시각의 행이 이미 있으면 건너뛰어 여러 번 돌려도 같다.
- 원본을 남겨 두므로 나중에 파서를 고치면 다시 적재할 수 있다. 대상 DB(로컬·운영)는 사용자가 고른다.

### 4. 만료 뒤 전환 절차 (문서)

가격 백엔드 전환을 다루는 운영 문서가 `AI/docs/`에 없다. 절차는 이 문서에 두고, `AI/.env.example`의
`GMS_API_KEY` 주석에 이 문서를 가리키는 한 줄을 더한다.

- `PRICING_COMPS_SOURCE`를 `internal_text`(CH030)로, `PRICING_ATTRIBUTE_EXTRACTOR`를 `regex`로 바꾼다.
  둘 다 배포 환경변수라 코드 커밋이 필요 없다. 지금 운영 값이 무엇인지 먼저 확인한다.
- `GMS_API_KEY`를 배포 환경에서 지운다.
- 원장에 적재한 데이터를 시세 근거로 읽는 백엔드는 이 계획 범위 밖이다. CH016을 다시 열 때 정한다.

### 5. (선택) 히스토그램 스윕 판정 풀

- 코드 변경 없이 `run_histogram_sweep.py --round R0 --backend gemini --pool-out ...`을 사용자가 돌린다.
  출력 위치를 `.gitignore`에 넣는 것만 한다.

## 검증

- `test/scripts/test_capture_gms_data.py`
  - GMS 호출 함수를 가짜로 바꿔 끼워 네트워크 없이 돈다.
  - 계획 출력(호출 수 계산, 중복 제거, 이어 받기 건너뜀), `--execute` 없이는 호출 0건, 상한에서 멈춤,
    401 세 번 연속이면 중단, 원본 응답이 그대로 저장됨을 확인한다.
- `test/scripts/test_import_gms_observations.py`: sqlite로 적재, 호출 시각 보존, 두 번 돌려도 행 수가 같음.
- 공개 함수로 뺀 부분은 기존 `test/pricing` 테스트가 그대로 통과해야 한다.
- AI CI(`ruff`, `black --check`, `pytest`).
- 실제 수집은 사용자가 한다: 먼저 계획 출력만 → 작은 상한(예: 20)으로 한 번 → 결과 파일 확인 → 본 실행.

## 구현 목록

- [x] Jira 작업 생성(`S15P11A108-607`)
- [x] `comps.py`·`attribute_extraction.py` 프롬프트·파싱 공개 함수(동작 변화 없음)
- [x] `capture_gms_data.py`: 입력 만들기(A~D), 계획 출력, `--execute`·`--max-calls`, 이어 받기, 연속 오류 중단, JSONL 출력
- [x] `store.save_observations`의 `fetched_at` 선택 인자, `import_gms_observations.py`
- [x] `.gitignore`(`data/gms_capture/`, 히스토그램 `--pool-out` 위치)
- [x] 테스트 2종 + CI 통과
- [x] 만료 뒤 전환 절차(이 문서 4절) + `.env.example` 안내 한 줄
- [x] 보강: `export_seed_capture_inputs.py`(BE 시드 → JSONL) + `--products-file`·`--brands-file` + 테스트
- [ ] 사용자 실행: 계획 출력 → 소량 실행 → 본 실행 → 적재. 실제 호출 수·매물 수를 이 문서에 기록

## 구현 중 확인·변경한 것

- 공개 함수: `comps.build_comps_prompt`·`comps.parse_comps_response(response, source=, max_comps=)`(`CompsFetch` 반환,
  그라운딩 없는 응답은 빈 결과), `attribute_extraction.build_extraction_prompt`·`parse_extraction_response`·
  `extraction_response_text`. 운영 클래스가 같은 함수를 부르며 기존 `test/pricing`은 수정 없이 통과한다
  (`LlmWebSearchCompsSource._parse`는 얇은 위임으로 유지).
- `GmsError.status`는 이미 노출돼 있어 변경 없다. 401·403·429가 연속 3회면 중단하고, 성공이나 다른 오류가 끼면 카운터를 리셋한다.
- **브랜드 이름**: 별칭 사전(`get_brand_alias_map`)은 소문자 키라 한글명/영문명 구분이 사라져 뒤집기가 부적합하다.
  대신 그 사전의 원본인 `be_client.fetch_brands()`를 직접 읽는다(한글명 우선). 로더는 주입 가능하다.
- **카테고리 매핑 없음**: BE `category_id` → 6종 카테고리 대응표가 코드에 없어 A는 카테고리 없이
  `build_query(상품명, 브랜드, None)`로 만든다(`category_for_be_id`가 항상 None). 대응표가 생기면 이 함수만 채운다.
- C는 등록 상품이 많은 브랜드부터 격자를 채운다(미결정 3 제안 반영). 쿼리는 `build_query(브랜드, None, 카테고리)`.
- 실패 호출(`ok: false`)도 파일에 한 줄 남기되 이어 받기 때는 다시 부른다(성공한 것만 건너뜀). `--max-calls`는 실패 호출도 센다.
- D 계획 수는 파일에 이미 있는 A·C 응답 기준이다(dry-run에서는 아직 안 받은 응답의 제목을 알 수 없음). 실행 중에는 A·C 직후 다시 계산한다.
  B에서 부르는 상품명과 같은 제목은 D에서 뺀다.
- 입력 DB(`product_corpus_item`) 읽기는 계획 출력에도 필요하다(읽기 전용, GMS 호출 없음).
- `.gitignore`: `data/gms_capture/`, `validation/PRICE/pricing-histogram-check/artifacts/`(스윕 `--pool-out`은
  이 폴더 아래로 지정할 것).
- 적재 스크립트는 `--dry-run`(스키마 생성·적재 없이 건수만)을 더했다. 같은 `(쿼리, called_at)`이면 건너뛰므로, 파서를 고쳐 다시
  적재하려면 해당 행을 먼저 지워야 한다.

## 보강 — 서버 없이 쓰는 파일 입력 (2026-12-04 승인)

운영 서버가 내려가 있어 입력(`product_corpus_item`, `GET /api/brands`)을 읽을 수 없다. GMS는 외부 서비스라
키만 있으면 호출되므로, 입력만 파일로 받게 한다.

- **입력 원천은 BE 시드다.** `BE/src/main/resources/db/product-seed.sql`(상품 101건)과 `seed.sql`(브랜드 마스터)은
  실제 브랜드·모델명으로 쓴 데이터라 그대로 검색어가 된다. 별도 목업은 만들지 않는다.
- **변환 스크립트 `AI/scripts/export_seed_capture_inputs.py`**(GMS 호출 없음): 두 SQL을 읽어
  `AI/data/gms_capture/inputs/products.jsonl`·`brands.jsonl`을 만든다. BE 파일은 읽기만 한다.
  - 상품: 시드 순번, 제목, 브랜드(자유 텍스트, 대개 NULL), BE 카테고리(대분류·소분류 `name_en`).
  - 6종 카테고리 대응(시드에 나오는 소분류만): `SHIRT`→셔츠, `JACKET`→자켓, `COAT`→코트,
    `CARDIGAN`·`KNIT`류→니트, 바지류(`DENIM`·`CARGO_PANTS`·`COTTON_PANTS`·`JOGGER_PANTS` 등)→팬츠, `SKIRT`류→스커트.
    나머지(티셔츠·가방·신발·잡화 등)는 카테고리 없이 쿼리를 만든다. 이 대응표는 시드 변환에만 쓴다(운영 `category_for_be_id`는 그대로).
- **수집 스크립트 옵션** `--products-file`·`--brands-file`: 주면 DB·BE 대신 파일을 읽는다. 둘 중 하나만 줘도 되고,
  안 준 쪽은 기존 경로를 쓴다. 출처 표시는 `seed_product:N`으로 운영 상품 id와 구분한다.
- C의 브랜드 순서: 브랜드 id로 묶인 상품 수에 더해, 상품 제목에 브랜드 한글명·영문명이 들어간 수를 함께 센다(시드는 브랜드 컬럼이 대개 비어 있다).
- 서버가 복구되면 서버 데이터로 다시 돌린다. 이어 받기가 쿼리 기준이라 이미 받은 것은 건너뛴다.
- 보강 구현 메모: 시드 101건 중 A·B 입력은 100건이다(쿼리가 같은 1건 중복 제거). 브랜드 마스터는 21건이라 C는 21 x 6 = 126건.
  6종 대응은 자켓 8·코트 1·니트 3·셔츠 3·팬츠 28이고 나머지 58건은 카테고리 없이 쿼리를 만든다.
- 브랜드 파일 입력은 `brand_names`(한글명 우선, 쿼리·표시용)와 별도로 `brand_aliases`(한글명·영문명)를 C 순서 계산에만 쓴다.
  DB 경로는 별칭 없이 이름만 제목과 대조한다(brand_id 일치 + 제목 포함, 행당 브랜드별 1회).
- 시드 브랜드 컬럼은 자유 텍스트라 거의 NULL이므로 A는 브랜드 없이 상품명 그대로 검색한다(제목에 브랜드가 이미 들어 있음).

## 확인이 필요한 미결정 사항

1. **호출 예산.** 검색 포함 호출(A·C)과 검색 없는 호출(B·D)의 상한을 각각 정해 주시면 기본값으로 문서에 적는다.
   예산이 정해지기 전에는 계획 출력으로 필요한 호출 수부터 보고 정해도 된다.
2. **만료 예정일.** 소량 실행과 결과 확인에 하루 정도를 두고 본 실행 날짜를 잡는다.
3. **격자 C의 범위.** 제안: 브랜드 전체 × 6종. 브랜드가 많으면 등록 상품 수가 많은 브랜드부터 상한까지.
4. **D의 묶음 호출.** 제안: 운영 프롬프트 그대로 제목 1개당 1호출(라벨 품질을 운영과 같게). 예산이 빠듯하면
   한 번에 여러 제목을 묻는 프롬프트를 따로 두는 안도 있으나, 운영과 다른 프롬프트라 라벨 품질 비교가 어려워진다.
5. **수집 데이터 보관.** 원본에는 실등록 상품명과 웹 매물 URL이 들어 있어 커밋하지 않는다. 보관 위치(로컬 백업,
   팀 드라이브 등)는 사용자가 정한다.
