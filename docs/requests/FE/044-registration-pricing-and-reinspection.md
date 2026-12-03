# 044 상품 등록: 가격 추천 1회 호출 · 사진 교체 재검수 · 검수 대기 한도

- **요청자 파트**: AI
- **대상 파트**: FE
- **설계**: `docs/plans/AI/CH036-registration-pipeline.md` 1-B, 1-C
- **관련**: BE 요청 `docs/requests/BE/049-quality-inspection-recovery.md`

## 배경/이유

- 가격 추천은 지금 등급(S/A/B/C)마다 job을 하나씩, 2건씩 나눠 4건 만든다. 그런데 시세 수집은 등급과
  무관하고 등급은 중앙값에 계수만 곱한다. AI가 한 job에서 등급별 가격표를 같이 주면 호출이 1건으로 줄고,
  AI 동시 처리 상한(2건, 초과 시 503)에 걸릴 일도 없어진다.
- 사진을 바꾸면 새 DRAFT 상품을 만들어 옛 DRAFT와 그 임베딩이 남는다.
- 검수 폴링을 120초에 포기하면, 그 뒤에 끝난 결과는 BE에 저장되지 않는다.

## 요청 내용

### 1. 가격 추천을 job 1건으로 — **AI 반영 뒤**

AI가 `PricingResult`에 `grade_prices`를 추가한다. 형태(AI 확정 전이므로 **임시**, 반영 시 이 문서를 갱신):

```jsonc
"grade_prices": [
  {
    "grade": "S",
    "condition_score": 95,
    "coefficient": 1.2,
    "price_range": {"min": 0, "mid": 0, "max": 0},
    "rationale": ["비교 매물 12건의 중앙값은 …", "컨디션 S(95점)을 반영해 …"]
  }
  // A, B, C 순
]
```

- `priced=false`면 빈 배열이다. 그때는 지금처럼 "가격 추천 불가" 처리다.
- `triggerAiPriceRecommendation`은 job을 **1건만** 만든다. 요청의 `conditionScore`/`conditionGrade`는
  아무 등급이나 넣어도 되며(예: A·82), 결과의 `grade_prices`로 4개 등급 버킷을 채운다.
- 등급별 대표 점수(`AI_PRICE_GRADE_SCORES`)는 응답의 `condition_score`를 쓰면 되므로 FE 상수가 필요 없다.
  값은 지금과 같다(S95/A82/B68/C50).
- **`priceEstimateSnapshot` 만들기**: 판매자가 확정한 등급의 항목으로 원본의 `price_range`·`rationale`과
  `condition`(`score`·`grade`·`coefficient`)을 바꿔 넣은 객체를 보낸다. 나머지 필드(`comps_used`, `notes` 등)는
  등급과 무관하므로 그대로 둔다. BE 상세 화면은 지금처럼 이 스냅샷을 읽는다(BE 변경 없음).

### 2. 사진 교체 시 같은 상품에 재검수 — **BE 049 반영 뒤**

- 지금은 사진이 바뀌면 `resetAiAnalysis()`가 `draft.draftProductId`까지 지워 새 DRAFT를 만든다.
  BE가 이미지 교체 + 재검수 경로를 주면, 같은 `draftProductId`로 이미지를 교체하고 검수 폴링을 다시 시작한다.
- 검수가 `FAILED`로 끝나면 재검수 버튼을 보여 주고 BE의 재검수 경로를 호출한다(BE 049 2번).

### 3. 검수 대기 한도

- 검수 폴링 한도 120초를 **300초(임시)**로 올리고, 한도를 넘으면 실패로 확정하지 말고 "분석이 길어지고
  있습니다 · 다시 확인" 상태로 둔다. 다시 확인을 누르면 폴링을 이어 간다.
- BE가 히트맵 생성을 끄면(BE 049 4번) 검수가 빨라진다. 하자 설명의 실제 지연은 아직 재지 않았으므로,
  측정 후 한도를 다시 맞춘다(AI가 이 문서를 갱신한다).

## 확인 부탁

- 1번의 스냅샷 구성 방식(확정 등급 항목으로 일부 필드 교체)에 무리가 없는지.
