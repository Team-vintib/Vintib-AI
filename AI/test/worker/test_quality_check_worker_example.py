"""`worker/quality_check_worker_example.py` 검증.

- `_embed_first_garment()`: 유사 상품 추천용 임베딩을 검수 결과에 실을지 말지 결정하는 순수 로직.
- `run_inference()`: 임베딩 전용 모드(CH036 2-B, 스텁 세그멘터)와 검수 결과의 감점·점수 규칙
  (CH036 2-C, 목업 세그멘터로 전 경로).

실제 임베딩 계산(`sam3.garment_embedding.embed_garment`)은 torch가 필요해 여기서
monkeypatch로 대체한다. `AI/test/conftest.py`가 `worker/`를 sys.path에 넣어 둬서
`import quality_check_worker_example`이 바로 된다.
"""

from types import SimpleNamespace

import pytest
import quality_check_worker_example as worker_module
from sam3 import registry
from sam3.scoring import MAX_SCORE, MIN_SCORE, scoring_policy
from sam3.segmenter import ImageFetchFailed, MockSegmenter


def _result(garment_crop=None):
    return SimpleNamespace(garment_crop=garment_crop)


def test_returns_none_when_no_result_has_a_garment_crop(monkeypatch):
    calls = []
    monkeypatch.setattr(worker_module, "embed_garment", lambda image: calls.append(image))

    out = worker_module.QualityCheckWorker._embed_first_garment([_result(), _result()])

    assert out is None
    assert calls == []


def test_embeds_the_first_available_garment_crop(monkeypatch):
    """이미지 여러 장 중 첫 번째로 의류를 찾은 크롭만 쓴다 — 상품당 벡터는 1개면 충분하다."""
    calls = []
    monkeypatch.setattr(
        worker_module, "embed_garment", lambda image: calls.append(image) or [0.1, 0.2]
    )

    out = worker_module.QualityCheckWorker._embed_first_garment(
        [_result(garment_crop=None), _result(garment_crop="crop-2"), _result(garment_crop="crop-3")]
    )

    assert out == [0.1, 0.2]
    assert calls == ["crop-2"]  # crop-3까지 안 가고 멈춘다


def test_not_ready_error_is_swallowed(monkeypatch):
    def _raise(image):
        raise worker_module.GarmentEmbeddingNotReady("torch 없음")

    monkeypatch.setattr(worker_module, "embed_garment", _raise)

    out = worker_module.QualityCheckWorker._embed_first_garment([_result(garment_crop="crop")])

    assert out is None


def test_unexpected_error_is_swallowed(monkeypatch):
    """임베딩 계산 실패가 검수 자체를 막으면 안 된다 — 어떤 예외든 None으로 삼킨다."""

    def _raise(image):
        raise RuntimeError("무언가 터짐")

    monkeypatch.setattr(worker_module, "embed_garment", _raise)

    out = worker_module.QualityCheckWorker._embed_first_garment([_result(garment_crop="crop")])

    assert out is None


# --- run_inference: 임베딩 전용 모드(CH036 2-B)·감점과 점수 규칙(CH036 2-C) ---------------


class _StubSegmenter:
    """사진(이 테스트에서는 URL 문자열)마다 크롭을 미리 정해 둔 세그멘터. 하자 탐지는 금지."""

    def __init__(self, crops: dict[str, object]):
        self._crops = crops
        self.cropped: list[str] = []

    def crop_garment(self, image):
        self.cropped.append(image)
        crop = self._crops.get(image)
        return None if crop is None else SimpleNamespace(image=crop)

    def segment(self, target, image_index):
        raise AssertionError("embedding_only는 하자 탐지를 하지 않는다")


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("WORKER_API_KEY", "k")
    monkeypatch.setattr(worker_module, "QUALITY_BACKEND", "mock")
    logged = []
    monkeypatch.setattr(worker_module, "log_inspection_result", lambda p, r: logged.append(r))
    instance = worker_module.QualityCheckWorker()
    instance.logged = logged
    return instance


@pytest.fixture
def images(monkeypatch):
    """`load_source_image`가 URL을 그대로 돌려주게 한다. `failing`에 넣은 URL은 읽기 실패."""
    failing: set[str] = set()

    def _load(url):
        if url in failing:
            raise ImageFetchFailed(url)
        return url

    monkeypatch.setattr(worker_module, "load_source_image", _load)
    return failing


@pytest.fixture
def embedded(monkeypatch):
    calls = []
    monkeypatch.setattr(
        worker_module, "embed_garment", lambda image: calls.append(image) or [0.5, 0.5]
    )
    return calls


def _embedding_only(*urls) -> dict:
    # category가 없다 — embedding_only 경로는 payload["category"]를 읽지 않는다.
    return {"product_id": 7, "image_urls": list(urls), "mode": "embedding_only"}


def test_embedding_only_embeds_the_first_crop(worker, images, embedded):
    worker._segmenter = _StubSegmenter({"front": None, "back": "crop-back", "side": "crop-side"})

    result = worker.run_inference(_embedding_only("front", "back", "side"))

    assert result == {
        "product_id": 7,
        "mode": "embedding_only",
        "garment_embedding": [0.5, 0.5],
        "garment_embedding_model_id": worker_module.EMBEDDING_MODEL_ID,
        "embedding_source": "crop",
    }
    assert embedded == ["crop-back"]
    assert worker._segmenter.cropped == ["front", "back"]  # 첫 크롭에서 멈춘다
    assert worker.logged == []  # 하자 판정 로그는 남기지 않는다


def test_embedding_only_falls_back_to_the_first_original(worker, images, embedded):
    worker._segmenter = _StubSegmenter({})

    result = worker.run_inference(_embedding_only("front", "back"))

    assert result["embedding_source"] == "full_image"
    assert embedded == ["front"]


def test_embedding_only_skips_unreadable_images(worker, images, embedded):
    worker._segmenter = _StubSegmenter({})
    images.add("front")

    result = worker.run_inference(_embedding_only("front", "back"))

    assert (result["embedding_source"], embedded) == ("full_image", ["back"])


def test_embedding_only_fails_when_no_image_can_be_read(worker, images, embedded):
    worker._segmenter = _StubSegmenter({})
    images.update({"front", "back"})

    with pytest.raises(ImageFetchFailed):
        worker.run_inference(_embedding_only("front", "back"))
    assert embedded == []


def test_embedding_only_does_not_swallow_embedding_errors(worker, images, monkeypatch):
    """임베딩이 이 job의 유일한 산출물이다 — 실패를 올려 게이트웨이가 재시도하게 한다."""
    worker._segmenter = _StubSegmenter({"front": "crop"})

    def _raise(image):
        raise worker_module.GarmentEmbeddingNotReady("torch 없음")

    monkeypatch.setattr(worker_module, "embed_garment", _raise)

    with pytest.raises(worker_module.GarmentEmbeddingNotReady):
        worker.run_inference(_embedding_only("front"))


def test_mock_segmenter_never_finds_a_garment():
    """목업은 의류를 검출하지 못한다 — 임베딩 전용 모드는 원본으로 폴백한다."""
    assert MockSegmenter().crop_garment(object()) is None


def _full(product_id: int) -> dict:
    return {
        "product_id": product_id,
        "image_urls": ["https://x/front.jpg", "https://x/back.jpg"],
        "category": "TOP_KNIT",
    }


def test_full_result_carries_penalties_and_scoring(worker):
    """목업 세그멘터로 검수 전 경로를 돌려 Σpenalty 재계산이 condition_score와 같은지 본다."""
    worker._segmenter = MockSegmenter()
    seen_findings = 0
    for product_id in range(1, 30):
        result = worker.run_inference(_full(product_id))

        assert result["scoring"] == scoring_policy()
        penalties = [f["penalty"] for f in result["findings"]]
        assert all(isinstance(p, float) and p == round(p, 4) for p in penalties)
        recomputed = round(max(MIN_SCORE, MAX_SCORE - sum(penalties)), 1)
        assert recomputed == result["condition_score"]
        seen_findings += len(penalties)
        # 목업은 크롭이 없어 임베딩·출처를 싣지 않는다.
        assert "embedding_source" not in result
    assert seen_findings > 0  # 하자가 있는 상품을 실제로 거쳤다


def test_full_result_scoring_thresholds_come_from_registry(worker):
    worker._segmenter = MockSegmenter()

    thresholds = worker.run_inference(_full(1))["scoring"]["grade_thresholds"]

    assert [(t["min_score"], t["grade"]) for t in thresholds[:-1]] == [
        (score, grade.value) for score, grade in registry.GRADE_THRESHOLDS
    ]
    assert thresholds[-1] == {"grade": "C", "min_score": MIN_SCORE}


def test_full_result_marks_crop_embedding_source(worker, monkeypatch):
    worker._segmenter = MockSegmenter()
    monkeypatch.setattr(
        worker_module.QualityCheckWorker, "_embed_first_garment", staticmethod(lambda r: [0.1])
    )

    result = worker.run_inference(_full(1))

    assert (result["garment_embedding"], result["embedding_source"]) == ([0.1], "crop")
    assert result["garment_category"] == "TOP_KNIT"
