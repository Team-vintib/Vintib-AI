"""`Sam3PcsSegmenter.crop_garment()`(하자 탐지 없는 의류 크롭) 검증.

실 모델(torch/SAM3) 없이 돈다 — `_ensure_loaded`·`_detect_garment`만 스텁으로 갈아끼우면
크롭·마스킹·좌표 로직은 순수 numpy/PIL이라 CI에서 그대로 검증된다. 품질검수 경로(`segment`)가
같은 메서드를 거쳐 기존과 같은 `garment_crop`/`garment_mask`를 내는지도 함께 확인한다.
"""

import numpy as np
from PIL import Image
from sam3 import registry
from sam3.contracts import BaseColor, GarmentCategory
from sam3.prompts import select_prompt_set
from sam3.segmenter import GarmentCrop, InspectionTarget, Sam3PcsSegmenter

_W, _H = 100, 80


class _StubSegmenter(Sam3PcsSegmenter):
    """모델 로딩·추론을 건너뛰고 `_detect_garment` 결과를 고정한다."""

    def __init__(self, picked):
        super().__init__(model_id="stub", config=registry.segmenter_config("sam3_pcs"))
        self._picked = picked
        self.detect_calls = 0

    def _ensure_loaded(self) -> None:
        return None

    def _detect_garment(self, image):
        self.detect_calls += 1
        return self._picked

    # segment() 경로에서 하자 탐지를 건너뛴다(여기서는 의류 크롭만 본다).
    def _vision_embeds(self, image):
        return None

    def _instances_from(self, image, prompts, score_threshold, vision_embeds):
        return []


def _garment_mask() -> np.ndarray:
    mask = np.zeros((_H, _W), dtype=np.uint8)
    mask[20:60, 30:70] = 1  # x 30..70, y 20..60
    return mask


def _picked():
    return _garment_mask(), (30.0, 20.0, 70.0, 60.0)


def _white_image() -> Image.Image:
    return Image.fromarray(np.full((_H, _W, 3), 255, dtype=np.uint8))


def test_crop_garment_returns_none_when_no_garment_found():
    segmenter = _StubSegmenter(picked=None)

    assert segmenter.crop_garment(_white_image()) is None


def test_crop_garment_crops_to_padded_bbox_and_blacks_out_background():
    segmenter = _StubSegmenter(picked=_picked())

    result = segmenter.crop_garment(_white_image())

    assert isinstance(result, GarmentCrop)
    x1, y1, x2, y2 = result.crop_box
    # 여백(garment_crop_pad_ratio)만큼 bbox보다 넓지만 이미지 경계 안이다.
    assert 0 <= x1 < 30 and 0 <= y1 < 20 and 70 < x2 <= _W and 60 < y2 <= _H
    assert result.image.size == (x2 - x1, y2 - y1)

    arr = np.array(result.image)
    mask_in_crop = _garment_mask()[y1:y2, x1:x2]
    assert (arr[mask_in_crop == 1] == 255).all()  # 의류 픽셀은 그대로
    assert (arr[mask_in_crop == 0] == 0).all()  # 배경은 검정
    assert result.garment_mask.shape == (_H, _W)  # 마스크는 원본 좌표계


def test_crop_garment_does_not_run_defect_detection():
    segmenter = _StubSegmenter(picked=_picked())
    calls = []
    segmenter._instances_from = lambda *args, **kwargs: calls.append(args) or []

    segmenter.crop_garment(_white_image())

    assert segmenter.detect_calls == 1  # 의류 검출 1회뿐
    assert calls == []  # 하자·양성 프롬프트 탐지는 돌지 않는다


def _inspection_target(path) -> InspectionTarget:
    return InspectionTarget(
        product_id=1,
        image_urls=(str(path),),
        prompt_set=select_prompt_set(GarmentCategory.top_knit, BaseColor.light),
    )


def test_segment_uses_crop_garment_and_keeps_garment_crop_and_mask(tmp_path):
    path = tmp_path / "front.png"
    _white_image().save(path)
    segmenter = _StubSegmenter(picked=_picked())
    expected = segmenter.crop_garment(_white_image())

    result = segmenter.segment(_inspection_target(path), image_index=0)

    assert result.garment_crop is not None
    assert np.array_equal(np.array(result.garment_crop), np.array(expected.image))
    assert np.array_equal(result.garment_mask, expected.garment_mask)
    assert result.size == (_H, _W)


def test_segment_falls_back_to_original_when_garment_not_found(tmp_path):
    path = tmp_path / "front.png"
    _white_image().save(path)
    segmenter = _StubSegmenter(picked=None)

    result = segmenter.segment(_inspection_target(path), image_index=0)

    assert result.garment_crop is None  # 임베딩용 크롭 없음
    assert result.garment_mask is None  # 겹침 필터 건너뜀(기존 동작)
