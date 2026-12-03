"""운영 판정기(HybridClassifier)의 라우팅 회귀 게이트 — Set D (CH037 1-A).

모델은 가짜로 바꾼다. **무엇이든 악성이라고 답하는 최악의 모델**을 끼워도 Set D의 정상 문장이
통과하면, 그 문장들은 게이트(길이·화이트리스트)가 모델 앞에서 막고 있다는 뜻이다. 반대로
은근한 모욕은 모델까지 가야 하고, 사전 욕설은 모델을 부르기 전에 끝나야 한다.

실모델 점수는 여기서 재지 않는다 — `test_chat_moderation_real_model.py`(환경변수 가드)가 맡는다.
"""

import pytest

from app.chat.classifier import AbuseClassifier, AbuseResult, HybridClassifier, RuleBasedClassifier
from app.chat.eval_dataset import ABUSIVE, KNOWN_MISS_VARIANTS, NORMAL, build_set_d
from app.chat.evaluation import evaluate_moderation, measure_concurrent_latency


class _AlwaysAbusiveModel(AbuseClassifier):
    def __init__(self) -> None:
        self.calls: list[str] = []

    def score(self, text: str) -> AbuseResult:
        self.calls.append(text)
        return AbuseResult(score=0.99, label="fake_hate")


@pytest.fixture
def model() -> _AlwaysAbusiveModel:
    return _AlwaysAbusiveModel()


@pytest.fixture
def hybrid(model) -> HybridClassifier:
    return HybridClassifier(RuleBasedClassifier(), model)


def _cases(variant: str) -> list[str]:
    return [case.comment for case in build_set_d() if case.variant == variant]


def test_set_d_has_both_labels_and_known_misses_are_abusive():
    cases = build_set_d()
    assert {case.expected for case in cases} == {NORMAL, ABUSIVE}
    assert all(case.expected == ABUSIVE for case in cases if case.variant in KNOWN_MISS_VARIANTS)


@pytest.mark.parametrize("variant", ["짧은반응", "정중한질문", "관리요청"])
def test_gates_keep_safe_messages_away_from_the_model(hybrid, model, variant):
    for text in _cases(variant):
        assert hybrid.score(text).score < 0.5, text
    assert model.calls == []


def test_dictionary_hits_skip_the_model(hybrid, model):
    for text in _cases("사전욕설"):
        assert hybrid.score(text).score >= 0.5, text
    assert model.calls == []


@pytest.mark.parametrize("variant", ["은근한모욕", "관리요청흉내"])
def test_unlisted_insults_reach_the_model(hybrid, model, variant):
    for text in _cases(variant):
        assert hybrid.score(text).label == "fake_hate", text
    assert model.calls == _cases(variant)


def test_whitelist_bypass_is_the_only_known_miss(hybrid):
    """알려진 한계를 고정한다. 화이트리스트를 고쳐 이 테스트가 깨지면 KNOWN_MISS_VARIANTS를 줄인다."""
    result = evaluate_moderation(build_set_d(), hybrid, name="Set D (가짜 모델)")
    assert result.false_positives == []
    assert {case.variant for case in result.false_negatives} == KNOWN_MISS_VARIANTS


def test_concurrent_latency_counts_every_request(hybrid, model):
    texts = [case.comment for case in build_set_d()]
    measured = measure_concurrent_latency(texts, hybrid, workers=4, rounds=3)

    assert measured.requests == len(texts) * 3
    assert len(measured.latencies_ms) == measured.requests
    assert measured.throughput > 0
    stats = measured.stats()
    assert stats["p50"] <= stats["p95"] <= stats["p99"]


def test_concurrent_latency_rejects_zero_workers(hybrid):
    with pytest.raises(ValueError):
        measure_concurrent_latency(["안녕하세요"], hybrid, workers=0)
