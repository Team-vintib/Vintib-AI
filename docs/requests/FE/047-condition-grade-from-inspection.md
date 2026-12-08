# 047 상품 등록: 검수 점수로 등급 기본값·재채점·가격 점수 · 분류 제안값 동봉

- **요청자 파트**: AI
- **대상 파트**: FE
- **설계**: `docs/plans/AI/CH036-registration-pipeline.md` 2-C, 2-D
- **관련**: 앞선 FE 요청 `044-registration-pricing-and-reinspection.md`, BE 요청 `docs/requests/BE/052-registration-embedding-and-feedback.md`

## 배경/이유

- 판매자는 등급을 직접 고른다. AI가 낸 `condition_score`·`condition_grade`는 등급 선택에도 가격에도
  쓰이지 않고, 판매자가 하자를 제외해도 점수는 그대로다. 가격 요청에는 등급별 임시 대표 점수가 들어간다.
- 분류 모델이 제안한 카테고리·색상을 판매자가 얼마나 받아들였는지 잴 기록이 없다.

## 요청 내용

### 1. 검수 점수를 등급 선택과 가격에 연결 — **AI 반영 뒤, 가격 부분은 FE 044 1번 뒤**

AI가 검수 결과에 아래를 추가한다(AI 반영 전이므로 **임시**, 반영 시 이 문서를 갱신). BE는 등록 화면에
결과 원본을 그대로 내려주므로 BE 변경 없이 받을 수 있다.

```jsonc
{
  "condition_score": 82.0,
  "condition_grade": "A",
  "findings": [{ "key": "hole_tear_0_9_1", "penalty": 12.0 /* 소수 넷째 자리까지 */ }],
  "scoring": {
    "base": 100,
    "floor": 0,
    "grade_thresholds": [
      { "grade": "S", "min_score": 90 },
      { "grade": "A", "min_score": 75 },
      { "grade": "B", "min_score": 55 },
      { "grade": "C", "min_score": 0 }
    ]
  }
}
```

1. **등급 기본값.** 검수가 끝나면 `condition_grade`를 등급 선택의 기본값으로 넣는다. 판매자는 바꿀 수 있다.
2. **하자 제외 시 재채점.** 판매자가 하자를 제외하면 `max(floor, base − Σ 남은 penalty)`를 소수 첫째 자리로
   다시 계산하고, `grade_thresholds`에서 위부터 처음 만족하는 등급을 낸다. 판매자가 등급을 직접 바꾼
   뒤에는 덮어쓰지 않는다. 등급 경계와 기준점은 상수로 두지 말고 `scoring` 값을 쓴다.
3. **가격 요청의 점수.** FE 044의 1건 호출에서 `condition_score`는 다음과 같이 넣는다.
   - 선택 등급이 재계산 등급과 같으면 재계산 점수.
   - 다르면 선택 등급의 대표 점수(`grade_prices`의 해당 등급 `condition_score`).
   - 등급별 가격표는 지금 계획대로 `grade_prices`를 쓴다.
4. **제출 점수.** 제출 시 `conditionScore`에 3번의 점수를 보낸다.
5. **옛 결과.** 검수 결과에 `scoring`이 없으면 지금 동작을 유지한다.

### 2. 제출 때 분류 제안값 동봉 — BE 052 2번 뒤, 급하지 않음

- 사전 업로드 분류에서 받은 제안을 제출(PATCH) 때 함께 보낸다. 필드명은 BE가 정한다(BE 052 2번).
- 담는 값: 카테고리와 색상 각각의 최상위 제안값, 신뢰도, 구간(자동 입력 / 제안). 분류를 받지 못했으면 보내지 않는다.

## 확인 부탁

- 1번의 3번 규칙(판매자가 고른 등급이 재계산 등급과 다르면 대표 점수)이 화면 흐름과 맞는지.
- 판매자가 등급을 직접 바꿨는지를 화면 상태로 구분할 수 있는지.
