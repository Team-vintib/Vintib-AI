"""운영 판정기를 실모델로 잰다 (CH037 1-A). **CI에서는 돌지 않는다.**

`CHAT_EVAL_REAL_MODEL=1`일 때만 실행한다. 처음 실행하면 HuggingFace에서 분류 모델을 내려받는다
(과금 없음). 실행은 사용자가 로컬에서 한다:

    cd AI
    CHAT_EVAL_REAL_MODEL=1 pytest -q -s test/chat/test_chat_moderation_real_model.py

`-s`를 주면 세트별 지표와 지연이 출력된다. 같은 수치를 리포트 파일로 남기려면
`python -m app.chat.pipeline.evaluate --sets ABD --concurrency 8`을 쓴다.
"""

import os

import pytest

if os.environ.get("CHAT_EVAL_REAL_MODEL") != "1":
    pytest.skip("CHAT_EVAL_REAL_MODEL=1일 때만 실행한다", allow_module_level=True)

pytest.importorskip("torch")
pytest.importorskip("transformers")

from app.chat import registry  # noqa: E402 — 가드 이후 import
from app.chat.classifier import build_classifier  # noqa: E402
from app.chat.eval_dataset import (  # noqa: E402
    KNOWN_MISS_VARIANTS,
    build_set_a,
    build_set_b,
    build_set_d,
)
from app.chat.evaluation import evaluate_moderation, measure_concurrent_latency  # noqa: E402

# CH030 설계 목표(단건 p95 300ms)와 같은 값. 동시 요청 기준은 아직 정하지 않았다 — 출력만 한다.
_SINGLE_P95_TARGET_MS = 300.0


@pytest.fixture(scope="module")
def classifier():
    return build_classifier()


def _report(result) -> None:
    stats = result.latency_stats()
    print(
        f"\n[{result.name}] {registry.ACTIVE_CLASSIFIER} 하이브리드 — "
        f"P {result.abuse_precision:.3f} / R {result.abuse_recall:.3f} · "
        f"오탐 {[c.comment for c in result.false_positives]} · "
        f"미탐 {[c.comment for c in result.false_negatives]} · "
        f"p95 {stats.get('p95', 0):.1f}ms"
    )


def test_set_d_measured_cases(classifier):
    """실측 사례는 알려진 한계 말고는 모두 맞혀야 한다."""
    result = evaluate_moderation(build_set_d(), classifier, name="Set D")
    _report(result)
    assert result.false_positives == []
    unexpected = [c for c in result.false_negatives if c.variant not in KNOWN_MISS_VARIANTS]
    assert unexpected == []


@pytest.mark.parametrize(("name", "builder"), [("Set A", build_set_a), ("Set B", build_set_b)])
def test_existing_sets_with_production_classifier(classifier, name, builder):
    """Set A/B는 지금까지 규칙 기반으로만 쟀다. 운영 구성의 수치를 남기는 게 목적이라 하한은 없다."""
    result = evaluate_moderation(builder(), classifier, name=name)
    _report(result)
    assert result.total > 0


def test_single_request_latency(classifier):
    result = evaluate_moderation(build_set_a(), classifier, name="Set A 지연")
    p95 = result.latency_stats()["p95"]
    print(f"\n[단건 지연] p95 {p95:.1f}ms (목표 {_SINGLE_P95_TARGET_MS:.0f}ms)")
    assert p95 <= _SINGLE_P95_TARGET_MS


@pytest.mark.parametrize("workers", [4, 8])
def test_concurrent_latency(classifier, workers):
    texts = [case.comment for case in build_set_a()]
    measured = measure_concurrent_latency(texts, classifier, workers=workers)
    stats = measured.stats()
    print(
        f"\n[동시 {workers}] {measured.requests}건 · p50 {stats['p50']:.1f}ms · "
        f"p95 {stats['p95']:.1f}ms · p99 {stats['p99']:.1f}ms · "
        f"{measured.throughput:.1f}건/s"
    )
    assert measured.requests == len(texts)
