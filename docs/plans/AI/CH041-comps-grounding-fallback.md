# CH041 그라운딩 메타데이터 없는 시세 응답의 URL 근거 인정

> 상태: **승인됨 (2026-12-04)** — 미결정 1~4는 모두 제안대로. 구현 완료.
> 에픽 `[PROD] 상품 등록·판매`(`S15P11A108-211`). Jira `S15P11A108-609`.
> 관련: CH040(GMS 데이터 확보), CH017(관측 원장·잘림 복구), CH003(시세 프로토타입).
> ⛔ `AI/CLAUDE.md` 하드 룰: 이 계획의 측정·테스트는 GMS를 호출하지 않는다. 저장된 원본 파일을 읽어 파싱만 한다.

## 배경/목표

2026-12-04 CH040 시험 수집에서 GMS 시세 검색 응답에 `groundingMetadata`가 빠져 있었다. 그런데 매물 URL은
실제 중고거래 주소이거나 구글 그라운딩 리다이렉트였다. 운영 파서는 이 응답을 통째로 버려서 운영 시세 산정,
CH040 D 묶음, 원장 적재가 모두 0건이 된다. 메타데이터가 없을 때 **URL만 근거로 일부 매물을 받아들이는 좁은 예외**를
`parse_comps_response` 한 곳에 넣는다.

## 확인한 사실 (origin/develop-AI 1be30879, 2026-12-04)

| # | 사실 | 근거 |
| --- | --- | --- |
| 1 | `parse_comps_response`는 `candidates[0].groundingMetadata`에 `groundingChunks`나 `webSearchQueries`가 없으면 텍스트를 보지 않고 빈 결과 + `NO_SEARCH_PERFORMED`를 돌려준다 | `app/pricing/comps.py:539-549` |
| 2 | 이 함수를 쓰는 곳은 셋이다. 운영 `LlmWebSearchCompsSource._parse`, 수집 스크립트 D 묶음, 원장 적재 스크립트 | `comps.py:209`, `scripts/capture_gms_data.py:309`, `scripts/import_gms_observations.py:99` |
| 3 | 시험 수집은 20건이다. 성공 19건, 실패 1건(ReadTimeout). 요청 모델은 `gemini-3.5-flash`인데 응답의 `modelVersion`은 19건 모두 `gemini-3.6-flash`다 | `~/gms_capture/comps_raw.jsonl` |
| 4 | 성공 19건 모두 `candidates[0]`에 `content`·`finishReason`(전부 `STOP`)·`index`만 있다. `groundingMetadata`는 한 건도 없다 | 같은 파일 |
| 5 | 텍스트는 19건 모두 JSON 배열이다. 17건에 매물이 있고 2건은 `[]`다. 매물 50건 모두 가격이 있다 | 같은 파일 |
| 6 | 그라운딩 리다이렉트 URL(`vertexaisearch.cloud.google.com/grounding-api-redirect/…`)은 응답 1건에 3개 있다. 토큰 길이는 176~360자다 | 같은 파일 |
| 7 | `usageMetadata.promptTokenCount`가 1,061~3,821로 응답마다 크게 다르다. 검색 결과가 입력에 들어간 흔적일 수 있지만 문서화된 신호가 아니라서 판정에는 쓰지 않는다 | 같은 파일 |
| 8 | 운영 `llm_web_search`의 `min_comps_for_pricing`은 1이다. 받아들인 매물이 1건만 있어도 가격이 나간다 | `app/pricing/registry.py:57-66` |
| 9 | `CompsFetch.notes`는 BE 응답 `PricingResult.notes`로 그대로 나간다. 자유 문구라서 문구를 더해도 계약은 바뀌지 않는다. `ReasonCode`는 BE 계약 enum이다 | `service.py:131`, `schemas.py:47-58, 259` |
| 10 | 기존 테스트 `test_parse_drops_response_without_grounding`은 `"[]"` 텍스트로 메타데이터 없음 → `NO_SEARCH_PERFORMED`를 확인한다 | `test/pricing/test_pricing_comps.py:393` |

## 오프라인 측정 (저장된 원본 20줄, GMS 호출 없음)

원본 파일을 읽기만 했다. 파싱은 worktree의 `parse_comps_response`, `_extract_json_array_lenient`, `_rows_to_items`를
그대로 썼다. 실상품명과 실제 URL은 적지 않고 줄 번호와 호스트만 적는다.

- **현재**: 지금 파서 그대로
- **안 A**: 메타데이터가 없으면 호스트만 본다. 그라운딩 리다이렉트이거나 허용 목록 도메인이면 인정
- **안 B (제안)**: 안 A에 더해, 허용 도메인은 **매물 상세 경로**일 때만 인정한다. 한 응답 안에서 같은 URL이 겹치면 한 번만 센다

| # | 매물 | 현재 | 안 A | 안 B | 호스트(건수) |
| --- | --- | --- | --- | --- | --- |
| 1 | 0 | 0 | 0 | 0 | - |
| 2 | 2 | 0 | 2 | 2 | fruitsfamily.com 2 |
| 3 | 3 | 0 | 3 | 3 | fruitsfamily.com 3 |
| 4 | 2 | 0 | 2 | 2 | fruitsfamily.com 2 |
| 5 | 1 | 0 | 1 | 1 | fruitsfamily.com 1 |
| 6 | 4 | 0 | 4 | 4 | fruitsfamily.com 3, web.joongna.com 1 |
| 7 | 1 | 0 | 1 | 1 | fruitsfamily.com 1 |
| 8 | 7 | 0 | 7 | 7 | fruitsfamily.com 7 |
| 9 | 1 | 0 | 1 | 1 | fruitsfamily.com 1 |
| 10 | 실패(타임아웃) | - | - | - | - |
| 11 | 3 | 0 | 3 | 3 | vertexaisearch.cloud.google.com 3 |
| 12 | 1 | 0 | 1 | 1 | fruitsfamily.com 1 |
| 13 | 5 | 0 | 5 | 5 | fruitsfamily.com 5 |
| 14 | 6 | 0 | 6 | 2 | fruitsfamily.com 6 |
| 15 | 4 | 0 | 4 | 3 | fruitsfamily.com 3, kream.co.kr 1 |
| 16 | 0 | 0 | 0 | 0 | - |
| 17 | 2 | 0 | 2 | 2 | fruitsfamily.com 2 |
| 18 | 3 | 0 | 3 | 0 | fruitsfamily.com 3 |
| 19 | 4 | 0 | 4 | 4 | fruitsfamily.com 4 |
| 20 | 1 | 0 | 1 | 1 | fruitsfamily.com 1 |
| **합계** | **50** | **0** | **50** | **42** | |

URL 형태별 분포 (매물 50건):

| 형태 | 건수 | 나온 응답 | 안 A | 안 B |
| --- | --- | --- | --- | --- |
| fruitsfamily.com `/product/<id>` | 39 (서로 다른 URL 38) | 15개 응답 | 인정 | 인정(겹친 1건 제외) |
| 그라운딩 리다이렉트 | 3 | #11 | 인정 | 인정 |
| fruitsfamily.com `/brand/<브랜드>` (같은 URL 3번) | 3 | #14 | 인정 | **제외** |
| fruitsfamily.com 루트(경로 없음, 같은 URL 3번) | 3 | #18 | 인정 | **제외** |
| web.joongna.com `/product/<숫자>` | 1 | #6 | 인정 | 인정 |
| kream.co.kr 루트(경로 없음) | 1 | #15 | 인정 | **제외** |
| 허용 목록 밖 도메인 | 0 | - | - | - |

읽은 것:
- 이 표본에는 허용 목록 밖 도메인이 하나도 없다. 그래서 **도메인 허용 목록만으로는 아무것도 걸러지지 않았다**(안 A = 50/50).
- 실제로 걸러야 할 것은 사이트 루트·브랜드 목록 페이지 URL이었다(7건). 이런 매물은 가격이 어느 매물에서 나왔는지
  알 수 없다. #18은 매물 3건이 모두 같은 루트 URL이다. 모델이 출처를 대지 못하고 가격만 적었을 가능성이 크다.
- #14에서는 매물 2건이 같은 상품 URL을 썼다. 서로 다른 가격이 같은 URL을 가리키면 적어도 하나는 근거가 없다.
- 프롬프트 예시 URL(`web.joongna.com/product/123456`)을 그대로 베낀 매물은 없다. joongna 1건은 숫자 ID가 다르다.
- 실제로 열리는 URL인지는 확인하지 않았다(외부 GET 안 함).

## 작업 내용

### 인정 규칙 (안 B)

메타데이터에 `groundingChunks`나 `webSearchQueries`가 **있으면 지금과 똑같이** 동작한다. URL은 보지 않는다.

메타데이터가 없으면 응답을 바로 버리지 않는다. 텍스트를 파싱한 뒤, 매물마다 URL을 보고 다음 중 하나일 때만 받는다.

1. `https://vertexaisearch.cloud.google.com/grounding-api-redirect/<토큰>`: 그라운딩 리다이렉트. 토큰이 비어 있으면 제외
2. `https` + 허용 도메인(그 도메인이거나 하위 도메인) + 그 도메인의 매물 상세 경로

| 도메인 | 매물 상세 경로 | 표본에 나옴 |
| --- | --- | --- |
| fruitsfamily.com | `/product/<id>` | 예 |
| joongna.com | `/product/<숫자>` | 예 |
| kream.co.kr | `/products/<숫자>` | 루트만 나옴 |
| bunjang.co.kr | `/products/<숫자>` | 아니오 |
| daangn.com | `/kr/buy-sell/<slug>` 또는 `/articles/<숫자>` | 아니오 |
| musinsa.com | `/products/<숫자>` | 아니오 |

- 표본에 나오지 않은 도메인의 경로는 공개 URL 형식을 보고 정한 것이라 실측 근거가 없다(미결정 2).
- 한 응답 안에서 같은 URL을 쓴 매물이 또 나오면 처음 것만 받는다(메타데이터 없음 경로에서만).
- `max_comps` 자르기는 거른 뒤에 한다.
- 허용 도메인·경로 표는 `app/pricing/comps.py`에 상수로 둔다. 나중에 운영에서 끄거나 늘려야 하면 이 상수만 고친다.

### 사유·메모 구분

`ReasonCode`는 BE 계약이라 새 값을 만들지 않는다.

| 경우 | items | reason | notes |
| --- | --- | --- | --- |
| 메타데이터 있음 | 지금과 같음 | 지금과 같음 | 지금과 같음 |
| 메타데이터 없음, 인정 1건 이상 | 인정한 매물 | None | "검색 메타데이터가 없어 매물 URL을 근거로 N건을 인정했습니다(M건 제외)." (잘렸으면 기존 잘림 문구도 함께) |
| 메타데이터 없음, 매물은 있으나 인정 0건 | [] | `NO_SEARCH_PERFORMED` | "검색 메타데이터가 없고 매물 URL도 확인할 수 없어 사용하지 않았습니다." |
| 메타데이터 없음, `[]` 또는 파싱 실패 | [] | `NO_SEARCH_PERFORMED` | 지금 문구 유지(검색 여부를 알 수 없으므로 `PARSE_FAILED`·`INSUFFICIENT_COMPS`로 바꾸지 않는다) |

관측·로깅에서 두 경로를 구분할 수 있도록, `CompsFetch`에 내부 진단 필드 `grounding_basis`(`"metadata"` / `"url"` / None)를
더한다. CH017의 `finish_reason`·`truncated`처럼 BE 응답에는 나가지 않는다.

### 운영 동작 변화의 위험과 완화

| 위험 | 완화 |
| --- | --- |
| 모델이 검색 없이 그럴듯한 URL을 지어낼 수 있다 | 루트·목록 페이지·겹친 URL은 받지 않는다. 허용 도메인은 매물 상세 경로만 받는다. 모델이 ID까지 지어낸 경우는 오프라인으로 막을 수 없다(아래 표본 확인 참고) |
| 리다이렉트 토큰도 지어낼 수 있다 | 리다이렉트는 구글이 검색 결과에 붙이는 주소라서 검색 없이는 정확한 토큰을 만들 수 없다. 다만 형식만 맞춘 가짜는 파서가 구분하지 못한다. 실제로 열리는지는 확인하지 않았다 |
| `min_comps_for_pricing`=1이라 지어낸 매물 1건으로도 가격이 나간다 | 이 계획에서는 기준을 바꾸지 않는다(미결정 3) |
| GMS가 메타데이터를 다시 주기 시작하면 | 메타데이터 경로가 우선이라 동작이 지금과 같아진다. 예외는 자연히 안 쓰이게 된다 |
| 원장에 URL 근거 매물이 섞인다 | 적재 스크립트는 고치지 않는다. 원장 행으로는 두 경로가 구분되지 않는다(미결정 4) |

### 테스트 (합성 픽스처만)

실제 원본(실상품명·실 URL)은 저장소에 넣지 않는다. 가짜 상품명과 `/product/test-1`처럼 지어낸 경로를 쓴다.
`test/pricing/test_pricing_comps.py`에 더한다(새 파일을 만들면 이름은 저장소 전체에서 유일하게 짓는다).

- 메타데이터 있음 → 비허용 도메인이어도 지금처럼 전부 인정, `grounding_basis="metadata"`
- 없음 + 허용 도메인 상세 경로 → 인정, notes에 URL 근거 문구, `grounding_basis="url"`
- 없음 + 그라운딩 리다이렉트 → 인정
- 없음 + 비허용 도메인 → 제외. 전부 제외면 `NO_SEARCH_PERFORMED`
- 없음 + 허용 도메인 루트/목록 경로, 겹친 URL → 제외
- 없음 + `[]` → `NO_SEARCH_PERFORMED`(기존 테스트 유지)
- 섞인 응답 → 인정분만 남고 M건 제외 문구

### URL 표본 확인 (외부 GET, 선택)

리다이렉트 3건과 상세 경로 몇 건이 실제로 열리는지 보면 "지어낸 URL" 위험을 더 정확히 잴 수 있다. 외부 사이트 요청이라서
**하기 전에 사용자에게 먼저 묻는다.** 이 계획은 GET 없이도 진행할 수 있다.

## 구현 목록

- [x] Jira 작업 생성: `S15P11A108-609`
- [x] `comps.py`: 허용 도메인·경로 상수, URL 판정 함수, `parse_comps_response`에 메타데이터 없음 경로 추가
- [x] `CompsFetch.grounding_basis` 진단 필드
- [x] 테스트 추가(위 경우)
- [x] `parse_comps_response` docstring 갱신("그라운딩 없는 응답은 통째로 버린다" 문구)
- [x] AI CI: `ruff check .` / `black --check .` / `RESULTS_DIR=<쓰기 가능 경로> python -m pytest -q -p no:cacheprovider`
- [x] 구현 중 달라진 점을 이 문서에 기록

## 사용자 확인 항목

- [ ] 운영 `PRICING_COMPS_SOURCE` 값 확인 (서버 복구 뒤 사용자가 직접 한다)

## 미결정 사항

1. **안 A와 안 B 중 무엇으로 할지**: 제안은 안 B(상세 경로 필수 + 겹친 URL 제외)다. 표본 50건 중 42건을 받는다.
2. **허용 목록 범위**: 표본에 나온 곳은 fruitsfamily·joongna·kream뿐이다. bunjang·daangn·musinsa를 지금 넣을지,
   나올 때까지 뺄지 정해야 한다. 제안은 넣는 것이다(경로 규칙으로 이미 좁혀져 있다). 넣지 않으면 그 매물은 제외된다.
   kream·musinsa는 새 상품 위주라서 `is_used`가 false인 매물은 기존 가격 산정기(`pricer.py:130`)가 뺀다.
3. **URL 근거 경로의 최소 표본**: `min_comps_for_pricing`=1을 이 경로에서만 올릴지. 제안은 이번에는 바꾸지 않는 것이다.
   가격 산정 기준 변경은 별도 판단이 필요하다.
4. **원장 구분**: 원장에 URL 근거 여부를 남기려면 스키마 변경이 필요하다. 제안은 이번 범위에서 제외하는 것이다.

## 구현 결과 (2026-12-04)

- 결정: 미결정 1~4 모두 제안대로 했다. 안 B를 쓰고, 허용 목록 6개 도메인을 모두 넣었다.
  `min_comps_for_pricing`과 원장 스키마는 바꾸지 않았다.
- 바꾼 곳: `app/pricing/comps.py`(`parse_comps_response`, `_parse_without_grounding`,
  `_is_traceable_listing_url`, `_LISTING_PATHS`, `CompsFetch.grounding_basis`).
  테스트는 기존 `test/pricing/test_pricing_comps.py`에 더했다. 새 테스트 파일은 만들지 않았다.
- 원본 재확인: 고친 파서로 `~/gms_capture/comps_raw.jsonl`을 다시 파싱했다(읽기만 함). 측정표의 안 B와 같은 42건이 나왔다.
  16개 응답은 `grounding_basis="url"`이고, 3개 응답(#1·#16 `[]`, #18 루트 URL만)은 `NO_SEARCH_PERFORMED`다.
- AI CI: ruff·black 통과. pytest 1458 passed, 24 skipped.

계획과 달라진 점:

1. **메타데이터 없음 + 매물 0건의 notes 문구를 바꿨다.** 계획은 기존 문구("모델이 웹검색을 수행하지 않아…")를 유지하기로 했다.
   하지만 이번 표본처럼 검색을 하고도 메타데이터만 빠질 수 있어서 그 문구는 사실과 다를 수 있다.
   그래서 "검색 메타데이터가 없고 가격을 확인할 수 있는 매물도 없어 응답을 사용하지 않았습니다."로 바꿨다. `reason`은 계획대로 `NO_SEARCH_PERFORMED`다.
2. **`grounding_basis="metadata"`를 메타데이터가 있는 응답 전체에 붙인다.** 매물이 0건인 `PARSE_FAILED`·`INSUFFICIENT_COMPS`도 포함한다.
   계획 표에는 매물을 인정한 경우만 적혀 있었다.
3. **경로는 전체 일치로 본다.** 끝의 `/`는 허용한다. fruitsfamily만 `/product/<id>/<slug>`처럼 뒤에 경로가 더 붙어도 받는다.
   숫자 ID 도메인은 `/product/abc`처럼 숫자가 아니면 받지 않는다.
4. **테스트 경우를 늘렸다.** 계획의 경우에 더해 `http`, 토큰 없는 리다이렉트, 리다이렉트 외 경로,
   비슷한 이름의 가짜 도메인(`fruitsfamily.com.evil.test`), 거른 뒤 `max_comps` 자르기, 잘린 응답 복구를 확인한다.
