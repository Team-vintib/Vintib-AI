# 049 품질검수 job 유실 복구 · 재검수 · 히트맵 끄기 · 임베딩 삭제 호출

- **요청자 파트**: AI
- **대상 파트**: BE
- **설계**: `docs/plans/AI/CH036-registration-pipeline.md` 1-C, 1-D
- **관련**: FE 요청 `docs/requests/FE/044-registration-pricing-and-reinspection.md`(같은 흐름의 FE 쪽)

## 배경/이유

상품 등록의 품질검수 결과가 조용히 사라지는 경로가 있다. 검수 결과는 FE가 폴링할 때만 BE에 저장되는데,
FE는 120초 뒤 포기하고 AI 결과는 1시간 뒤 만료된다. 만료 뒤 AI가 주는 404를 BE가 일시 오류로 보고
`PENDING`을 유지하며, 재접수는 `NONE`일 때만 되므로 그 상품은 다시 검수를 받을 방법이 없다.
임베딩(유사 상품·개인화 추천의 재료)도 검수가 성공해야만 생기므로 같이 사라진다.

또 사진을 바꾸면 FE가 새 DRAFT 상품을 만들어 옛 DRAFT와 그 임베딩이 남는다.

## 요청 내용

### 1. 만료된 검수 job을 `FAILED`로 확정

- `GET /ai/jobs/{job_id}`가 **404**(`job not found or expired`)를 주면 그 상품의 검수 상태를 `FAILED`로 바꾼다.
  지금은 `RestClientException`으로 묶여 일시 오류 취급이라 `PENDING`에 머문다.
- 네트워크 오류·5xx는 지금처럼 일시 오류로 두면 된다. 404만 구분해 달라는 요청이다.

### 2. `FAILED` 상태에서 재검수

- `FAILED`인 상품에 검수를 다시 걸 수 있는 경로를 만든다(예: `POST /products/{id}/quality-inspection/retry`,
  경로·응답은 BE 재량). 앞/뒤 이미지와 카테고리 조건은 최초 트리거와 같다.
- 재접수하면 이전 검수 결과와 판매자 제외 목록(`excludedQualityFindingKeys`)을 비운다.

### 3. 사진 교체 시 같은 상품에 재검수

- DRAFT 상품의 앞(sortOrder 0)·뒤(sortOrder 1) 이미지를 교체할 수 있게 하고, 교체되면 검수를 다시 접수한다
  (상태와 이전 결과·제외 목록 초기화). 대표 이미지가 바뀌면 착용컷 job도 다시 접수한다.
- FE는 이 경로가 생기면 사진을 바꿀 때 새 DRAFT를 만들지 않는다(FE 044).
- AI 쪽은 같은 `product_id`로 다시 검수하면 임베딩을 덮어쓴다(upsert). 추가 작업이 없다.

### 4. 검수 요청에서 히트맵 끄기

- `AiClient.createQualityInspectionJob`의 `include_attention_maps`를 `false`로 바꾼다.
  주석대로 워커 연동 검증용으로 켜 둔 값이고, FE는 히트맵을 쓰지 않는다(`FE/src` 검색 결과 없음).
  워커에서 이미지 생성·업로드가 빠져 검수가 빨라진다.
- `include_descriptions`(하자 설명)는 화면에 쓰이므로 그대로 둔다.

### 5. 상품 삭제 시 임베딩 삭제 호출 — **AI 엔드포인트가 반영된 뒤**

- 상품을 삭제할 때 `DELETE /recommend/products/{product_id}/embedding`을 호출한다(내부망, 멱등, 없어도 204).
  AI는 임베딩과 추천 후보 행을 함께 지운다.
- 방송 종료 시 `DELETE /chat/lives/{id}/documents`를 부르는 기존 훅과 같은 형태로 보면 된다.
  실패해도 상품 삭제를 막지 않는다(로그만).
- AI 엔드포인트는 아직 없다(CH036 1-D). 반영되면 이 문서에 표시한다. 그 전에는 1~4만 보면 된다.

## 확인 부탁

- 2·3번의 경로 형태와 FE에 줄 응답을 정해 주면 FE 044의 해당 항목을 확정한다.
- 사진 교체를 DRAFT 상태에서만 허용할지, 판매 중 상품에도 허용할지.
