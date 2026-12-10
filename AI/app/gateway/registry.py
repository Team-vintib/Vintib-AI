"""게이트웨이 조정값 — 처리 중 job의 임대(lease) 시간.

워커가 job을 꺼낸 뒤 이 시간 안에 결과를 보내지 않으면 게이트웨이가 job을 회수해 큐 앞에 다시
넣는다(`router._reclaim`). 워커 하트비트는 없으므로 이 값은 "정상 처리라면 이 안에 끝난다"는
상한이다.

- 너무 짧으면: 워커가 기능당 1대일 때는 상태가 잠깐 `queued`로 보이고 큐에 남은 사본이 나중에
  건너뛰어질 뿐이다. 2대 이상이면 같은 job을 한 번 더 처리한다. 결과 저장이 멱등이라 틀린
  결과는 나오지 않는다.
- 너무 길면: 워커가 죽었을 때 회수가 늦다.

그래서 초기값을 정밀하게 맞추지 않고 시작한다. `quality_check`는 FE 폴링 한도(600초)보다 길게
두었고, 하자 설명 지연 실측(p99 × 2)으로 다시 잡는다. `chat_rag`는 job 유효시간(60초)과 같다.

설계: docs/plans/AI/CH036-registration-pipeline.md 2-A
"""

DEFAULT_PROCESSING_LEASE_SECONDS = 600

# 모든 `FeatureType`을 덮어야 한다(테스트가 확인한다). 새 기능을 추가하면 여기도 추가한다.
PROCESSING_LEASE_SECONDS: dict[str, int] = {
    "tryon": DEFAULT_PROCESSING_LEASE_SECONDS,
    "quality_check": 900,
    "chat_rag": 60,
    "recommend_offline": DEFAULT_PROCESSING_LEASE_SECONDS,
    "stt": DEFAULT_PROCESSING_LEASE_SECONDS,
    "garment_measurement": DEFAULT_PROCESSING_LEASE_SECONDS,
    "product_classifier": 120,
}
