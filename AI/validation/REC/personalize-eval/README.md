# personalize-eval — 개인화 추천 오프라인 평가 하네스 (PoC)

CH035 개인화 추천의 랭킹 상수(유형 가중치·반감기·묶음 임계값·코사인 하한)를 잰다. 설계와 채택 규칙은
`docs/plans/AI/CH038-rec-eval-cleanup.md` 2단계. 운영 코드가 아니며 CI에서는 `test_rec_eval_metrics.py`
(numpy만 사용)만 돈다.

| 파일 | 역할 |
| --- | --- |
| `rec_eval_data.py` | 임베딩 내보내기(npz), 합성 페르소나, 실데이터 신호 읽기 |
| `export_rec_signals.sql` | BE DB에서 실데이터 신호를 내보내는 읽기 전용 SQL(회원 id 해시) |
| `rec_eval_proxy_data.py` | 대리 데이터(DeepFashion In-shop) 임베딩·표본 npz 만들기(CH038 2.8) |
| `rec_eval_metrics.py` | SimHit/CatHit/Hit/ILD/근접중복률/커버리지/τ (순수 numpy) |
| `run_rec_eval.py` | 인메모리 최근접, 기준선, 200개 조합 스윕, 리포트 |
| `rec_eval_score_dist.py` | 추천 목록 점수 분포, 코사인 하한별 지표(CH038 2.10) |
| `test_rec_eval_metrics.py` | 지표·인메모리 최근접·페르소나 단위 테스트 |

`artifacts/`(임베딩·신호·리포트)는 `.gitignore`로 제외한다. 과금 API는 쓰지 않는다.

## 실행 순서 (사용자가 직접)

```bash
cd AI/validation/REC/personalize-eval
python rec_eval_data.py export --out artifacts/embeddings.npz         # 로컬 postgres-vector 필요
python run_rec_eval.py --embeddings artifacts/embeddings.npz          # 합성만
# (선택) psql "<BE DB>" -v salt=<임의 문자열> -f export_rec_signals.sql  → artifacts/signals.csv
# (선택) python run_rec_eval.py --embeddings artifacts/embeddings.npz --signals artifacts/signals.csv
```

결과는 `artifacts/rec_eval_results.csv`와 `artifacts/rec_eval_report.md`에 쓰인다. 요약은 계획 문서의
"평가 결과"에 옮겨 적는다.

### 대리 데이터로 실행 (운영 임베딩이 없을 때, CH038 2.8)

torch·transformers가 있는 환경(저장소 밖 venv 권장)에서 임베딩만 만들고, 하네스는 그대로 돌린다. 원본 데이터는 HF 캐시에만
두고 저장소에 넣지 않는다.

```bash
python rec_eval_proxy_data.py embed --out artifacts/embeddings_deepfashion.npz        # --limit 50 으로 짧게 확인
python run_rec_eval.py --embeddings artifacts/embeddings_deepfashion.npz --out artifacts/full/
python rec_eval_proxy_data.py sample --src artifacts/embeddings_deepfashion.npz \
    --out artifacts/embeddings_deepfashion_1000.npz --n 1000 --seed 0               # 풀 크기 민감도
python run_rec_eval.py --embeddings artifacts/embeddings_deepfashion_1000.npz --out artifacts/s1000/
```

### 코사인 하한이 어디서 걸리는지 보기 (CH038 2.10)

하한은 스윕의 SimHit 규칙으로 판정하지 않고 여기서 본다. 현재 설정으로 하한 0.40~0.90마다 부족률·정밀도를 잰다.

```bash
python rec_eval_score_dist.py --embeddings artifacts/embeddings.npz --out artifacts/scoredist/
```

결과는 `rec_eval_score_dist.md`·`.csv`다. `run_rec_eval.py`와 이 스크립트의 페르소나 기본값은 3,000명이다.
