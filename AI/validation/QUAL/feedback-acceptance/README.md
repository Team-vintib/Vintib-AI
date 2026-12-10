# feedback-acceptance — 품질검수 판매자 피드백 수용률 (PoC)

판매자가 등록 화면에서 "하자 아님"으로 제외한 finding을 세어, 하자 유형 × 상태 × 심각도와 신뢰도
구간별로 **수용률 = 1 − 제외 수 / 탐지 수**를 낸다. 설계는 `docs/plans/AI/CH036-registration-pipeline.md`
2-D다. 운영 코드가 아니고, 임계값·가중치를 바꾸지 않는다. 바꿀 근거 데이터를 만드는 데까지다.
분류(카테고리·색상) 수용률은 BE 052·FE 047의 2번(분류 제안값 저장)이 반영된 뒤 이 폴더에 더한다.

| 파일 | 역할 |
| --- | --- |
| `export.sql` | BE DB에서 검수 결과의 finding을 한 줄씩 내보내는 읽기 전용 SQL |
| `aggregate.py` | 내보낸 CSV로 표본 수를 출력하고, 표본이 충분하면 수용률 표를 쓴다(표준 라이브러리만) |

단위 테스트는 `AI/test/quality/test_quality_feedback_acceptance.py`이며 CI에서 돈다.

## 실행 순서 (사용자가 직접)

```bash
cd AI/validation/QUAL/feedback-acceptance
mkdir -p artifacts
psql "<BE DB 접속 문자열>" -f export.sql          # → artifacts/quality_feedback.csv
python aggregate.py                              # 기본값: --input artifacts/quality_feedback.csv --out artifacts
```

읽기 전용 계정으로 돌아간다(DDL 없음, psql 12+). 과금 API는 쓰지 않는다.

## 출력

`artifacts/`는 `AI/.gitignore`로 제외한다.

| 파일 | 내용 |
| --- | --- |
| `artifacts/quality_feedback.csv` | SQL 출력. 한 줄 = finding 1건(하자 0건 상품은 finding 칸이 빈 한 줄) |
| `artifacts/acceptance_report.md` | 표본 수 요약 + (충분하면) 표. 늘 쓴다 |
| `artifacts/acceptance.csv` | 수용률 표(긴 형식). 표본이 충분할 때만 쓴다 |

CSV 컬럼: `product_seq`(내보내기 안에서만 쓰는 무작위 순번), `reviewed`(제외 기록 있음),
`unmatched_excluded_keys`, `defect_type`, `status`, `severity`, `confidence`, `excluded`.
회원·상품 식별자와 finding key는 내보내지 않는다.

## 표본 기준

`aggregate.py` 상단 상수다. 바꾸면 이 표도 같이 바꾼다.

| 상수 | 값 | 뜻 |
| --- | ---: | --- |
| `MIN_REVIEWED_PRODUCTS` | 20 | 제외 기록이 있는 상품이 이보다 적으면 수용률을 내지 않는다 |
| `MIN_REVIEWED_FINDINGS` | 50 | 그 상품들의 탐지가 이보다 적으면 수용률을 내지 않는다 |
| `MIN_CELL_FINDINGS` | 10 | 표의 한 칸에서 탐지가 이보다 적으면 그 칸은 '표본 부족'(빈칸) |
| `CONFIDENCE_EDGES` | 0.40, 0.55, 0.70, 0.85 | 신뢰도 구간 경계. 0.40은 워커 `confident_threshold`(DETECTED/SUSPECTED 경계), 나머지는 보기용 |

기준값에 근거가 있는 것은 아니다. 시드가 60건 안팎이라, 한 칸이 1~2건이면 수용률 0이나 1이 쉽게
나와서 걸러 두려는 최소치다.

## 읽는 법

- **제외 기록이 있는 상품만 분모에 들어간다.** `excluded_quality_finding_keys`가 배열이면(빈 배열 =
  모두 인정) 판매자가 결과를 보고 제출한 상품이다. NULL이면 시드이거나 제출 전이라 "인정"과 "안 봄"을
  구분할 수 없어서 뺀다. 그래서 먼저 출력되는 세 수(상품 수, 탐지 수, 제외 기록이 있는 상품 수)를 본다.
- **수용률이 낮은 칸이 오탐 후보다.** 예를 들어 `PILLING / SUSPECTED / MINOR`의 수용률이 낮으면
  판매자가 그 조합을 자주 하자가 아니라고 본다는 뜻이다. 그 칸의 가중치나 강등 규칙을 다시 볼 근거가
  되지만, 이 스크립트는 값을 바꾸지 않는다.
- **판매자 제외는 정답 라벨이 아니다.** 판매자는 하자를 숨기려고 제외할 수도 있다. 수용률은 오탐률의
  상한 쪽 추정으로 읽는다.
- **신뢰도 구간 표**는 구간이 올라갈수록 수용률도 올라가는지 본다. 그렇지 않으면 신뢰도가 판매자
  판단과 맞지 않는다는 뜻이다.
- **"결과에 없는 key를 가리키는 제외 기록" 경고**는 판매자가 제외한 뒤 재검수로 결과가 바뀐 상품에서
  생길 수 있다. 수용률에는 넣지 않는다.

결과 요약은 계획 문서 2단계 구현 목록의 "2-D 사용자 로컬 실행 → 결과 기록"에 옮겨 적는다.

## BE 확인 필요

- 컬럼명은 엔티티(`Product.java`)를 따랐다. `BE/docs/db/schema.sql`에는 `quality_inspection_status`·
  `quality_inspection_result`·`excluded_quality_finding_keys`가 아직 없다.
- 대상은 `deleted_at IS NULL`, `quality_inspection_status = 'COMPLETED'`인 상품이다. 삭제된 상품의 제외
  기록은 넣지 않는다.
- NULL과 빈 배열의 구분은 FE `productApi.ts`가 수정(PATCH) 때 늘 배열을 보낸다는 것에 기댄다.
