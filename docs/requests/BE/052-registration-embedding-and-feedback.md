# 052 상품 등록: 미지원 카테고리 임베딩 접수 · 분류 제안값 저장

- **요청자 파트**: AI
- **대상 파트**: BE
- **설계**: `docs/plans/AI/CH036-registration-pipeline.md` 2-B, 2-D
- **관련**: FE 요청 `docs/requests/FE/047-condition-grade-from-inspection.md`, 앞선 BE 요청 `049-quality-inspection-recovery.md`

## 배경/이유

- 의류 임베딩(유사 상품·개인화 추천의 재료)은 품질검수 job의 부산물로만 생긴다. 품질검수가 지원하지
  않는 카테고리(원피스·신발·가방·액세서리)는 `GarmentCategoryMapper.resolve()`가 비어 job이 접수되지
  않으므로, 그 상품들은 추천에 나오지 않는다.
- 분류 모델이 제안한 카테고리·색상을 판매자가 얼마나 받아들였는지 잴 기록이 어디에도 없다.

## 요청 내용

### 1. 미지원 카테고리는 임베딩 전용으로 접수 — **AI 게이트웨이와 검수 워커 반영 뒤**

AI가 `POST /quality/inspections` 요청에 `mode`를 추가한다. 값은 `"full"`(기본, 지금과 같음)과
`"embedding_only"`다. `embedding_only`일 때는 `category`를 보내지 않는다.

- `triggerQualityInspectionJob`에서 카테고리 매핑이 비면 조용히 끝내지 말고 `mode=embedding_only`로 접수한다.
- 이 job은 검수가 아니다. `qualityInspectionStatus`와 job id를 저장하지 않고, 결과를 폴링하지 않는다.
  임베딩 저장은 AI가 워커 결과를 받을 때 한다.
- 사진은 있는 것만 보낸다. 앞 사진(sortOrder 0) 1장이면 되고, 뒤 사진을 기다리지 않아도 된다.
- 상태를 저장하지 않으므로 사진 등록 때마다 다시 접수될 수 있다. 같은 `product_id`는 덮어쓰기라 결과는
  같다. 중복 접수를 줄일지는 BE 재량이다.
- `include_attention_maps`·`include_descriptions`는 보내지 않거나 `false`로 보낸다.

요청 예시(AI 반영 전이므로 **임시**, 반영 시 이 문서를 갱신):

```jsonc
{
  "product_id": 1042,
  "image_urls": ["https://.../front.jpg"],
  "mode": "embedding_only"
}
```

**적용 순서.** 옛 검수 워커는 `category` 없는 job을 받으면 실패한다. AI가 "게이트웨이와 워커 반영 완료"를
이 문서에 적은 뒤에 적용한다.

참고: 같은 작업에서 AI는 job 결과의 `garment_embedding`(512개 실수)을 지운다. BE가 이 필드를 읽지
않는 것을 확인했다(`quality_inspection_result` JSONB가 작아진다). BE 변경은 없다.

### 2. 분류 제안값 저장 — 1번 뒤, 급하지 않음

- 상품에 분류 제안값을 담는 JSONB 컬럼 하나를 추가하고, 상품 제출(PATCH) 때 FE가 보내는 값을 그대로 저장한다
  (FE 047 2번). 컬럼명과 요청 필드명은 BE 재량이다.
- 담는 값: 카테고리와 색상 각각의 최상위 제안값, 신뢰도, 구간(자동 입력 / 제안). 후보 전체 목록은 담지 않는다.
- 조회 API는 필요 없다. AI는 읽기 전용 SQL로 집계한다.

## 확인 부탁

- 1번에서 상태를 저장하지 않는 방식에 무리가 없는지(예: 접수 실패를 로그로만 남기는 것).
- 2번의 컬럼 추가 시점. 실제 등록이 쌓여야 쓸 수 있는 값이라 뒤로 미뤄도 된다.
