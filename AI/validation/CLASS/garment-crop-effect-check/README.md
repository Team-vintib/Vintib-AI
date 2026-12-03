# garment-crop-effect-check — 의류 크롭이 분류 정확도를 올리는가

CH036 §1-A 1번. 상품 분류(카테고리+색상)에 SAM3 의류 크롭을 앞단에 붙이면 정확도가 오르는지,
느려지는 값을 치를 만한지 **연결하기 전에** 잰다. 설계: `docs/plans/AI/CH036-registration-pipeline.md`.

BE 공개 API로 노출 상품을 받아 판매자가 지정한 카테고리·색상을 정답으로 삼고, 대표 사진을
**원본** / **SAM3 의류 마스크 크롭** 두 경로로 분류해 비교한다(의류를 못 찾으면 크롭 경로도 원본으로 폴백).

- 지표: 소분류·대분류·색상 top-1, 임계값 구간(autofill/suggest/below)별 건수·정밀도, 장당 지연
- 산출물(`artifacts/`, gitignore): 항목별 CSV + markdown 요약
- 요약 끝에 계획서가 **제안한** 채택 기준(소분류 +5%p 이상, 장당 지연 증가 2초 이하) 판정이 붙는다 — 확정 기준이 아니다.

## 실행 (사용자가 로컬에서)

torch·transformers·SAM3(`facebook/sam3` gated, HF 로그인 필요)·분류 체크포인트가 필요하다.
`worker/models/sam3/requirements.txt` 환경을 쓰고, 체크포인트는 워커와 같은 경로/환경변수를 따른다
(`PRODUCT_CLASSIFIER_CATEGORY_CHECKPOINT`, `PRODUCT_CLASSIFIER_COLOR_CHECKPOINT`; 자세한 건 `worker/README.md`).

```bash
cd AI/validation/CLASS/garment-crop-effect-check
python crop_effect_eval.py --base-url https://<BE 주소> --limit 60
# 또는 BE_BASE_URL=https://<BE 주소> python crop_effect_eval.py
python crop_effect_eval.py --help   # 의존성 없이도 동작
```

백엔드는 기본 `clip_finetuned`다(`--category-backend`/`--color-backend` 또는 워커와 같은 환경변수로 변경).
`mock`이면 score가 항상 0이라 결과가 의미 없다.

## 구성

- `crop_effect_eval.py` — BE 조회 + 두 경로 분류 + 리포트 출력(무거운 import는 `main()` 안에서 지연)
- `crop_effect_metrics.py` — 지표·집계·markdown/CSV 렌더링(순수 파이썬)
- `test_crop_effect_metrics.py` — 위 순수 로직의 CI 단위 테스트
