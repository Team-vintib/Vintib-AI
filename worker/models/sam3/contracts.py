"""품질 검수 job result 계약 — 워커 쪽 사본 (SAM3 백엔드용).

`AI/app/quality/schemas.py`와 **필드 단위로 동일한 사본**이다. 워커는 게이트웨이와 배포
단위가 달라서(팀원 노트북에서 git clone으로 실행, 도커 이미지에 안 들어감) `AI/` 코드를
import할 수 없다 — `AI/test/quality/test_quality_contract.py`가 두 사본이 어긋나지 않는지
상호 대조한다.

**pydantic을 쓰지 않는다.** 워커 의존성을 가볍게 유지하려는 것이다. 대신 `to_dict()`로 job
result에 실을 순수 dict를 만든다 — 검증은 요청 시점에 게이트웨이가 이미 한다.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum


class GarmentCategory(str, Enum):
    top_knit = "TOP_KNIT"
    top_shirt = "TOP_SHIRT"
    outer_jacket = "OUTER_JACKET"
    outer_coat = "OUTER_COAT"
    bottom_pants = "BOTTOM_PANTS"
    bottom_skirt = "BOTTOM_SKIRT"


class BaseColor(str, Enum):
    light = "LIGHT"
    dark = "DARK"
    patterned = "PATTERNED"


class DefectType(str, Enum):
    stain = "STAIN"
    dirt_mark = "DIRT_MARK"
    hole_tear = "HOLE_TEAR"
    discoloration = "DISCOLORATION"
    pilling = "PILLING"
    fray = "FRAY"


class FindingStatus(str, Enum):
    detected = "DETECTED"
    suspected = "SUSPECTED"


class Severity(str, Enum):
    minor = "MINOR"
    moderate = "MODERATE"
    major = "MAJOR"


class ConditionGrade(str, Enum):
    s = "S"
    a = "A"
    b = "B"
    c = "C"


class GarmentSection(str, Enum):
    # 상의·아웃터
    shoulder_left = "SHOULDER_LEFT"
    collar = "COLLAR"
    shoulder_right = "SHOULDER_RIGHT"
    sleeve_left = "SLEEVE_LEFT"
    chest_center = "CHEST_CENTER"
    sleeve_right = "SLEEVE_RIGHT"
    hem_left = "HEM_LEFT"
    hem_center = "HEM_CENTER"
    hem_right = "HEM_RIGHT"
    # 하의 (HEM_LEFT / HEM_RIGHT 는 위와 공유)
    waist_left = "WAIST_LEFT"
    waist_center = "WAIST_CENTER"
    waist_right = "WAIST_RIGHT"
    thigh_left = "THIGH_LEFT"
    crotch = "CROTCH"
    thigh_right = "THIGH_RIGHT"
    shin_center = "SHIN_CENTER"


def _plain(value):
    """enum은 값으로, 나머지는 그대로 — JSON 직렬화 가능한 형태로 편다."""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, tuple):
        return list(value)
    return value


@dataclass(frozen=True)
class Finding:
    """하자 항목 1건. 필드 의미는 `AI/app/quality/schemas.py`의 동명 모델과 같다."""

    key: str
    defect_type: DefectType
    status: FindingStatus
    image_index: int
    section_no: int
    section: GarmentSection
    confidence: float
    area_ratio: float
    bbox: tuple[float, float, float, float]
    severity: Severity
    matched_prompt: str
    statement_required: bool
    needs_seller_review: bool
    # CH007(넘버링 bbox 이미지 + 불릿 리스트). no/label은 findings.py가 채운다. description은
    # CH011(quality_vlm)이 채운다 — 요청의 include_descriptions가 True이고 status가
    # DETECTED일 때만(그 외에는 None).
    no: int | None = None
    label: str | None = None
    description: str | None = None
    # CH036 2-C. 이 항목의 감점(소수 넷째 자리). scoring.with_penalties()가 채운다.
    penalty: float | None = None

    def to_dict(self) -> dict:
        return {key: _plain(value) for key, value in asdict(self).items()}


@dataclass(frozen=True)
class SectionScore:
    """부위별 하자 확률 9개, 이미지 1장 기준. 여러 이미지가 오면 이미지마다 9개씩 나온다.

    CH020 전에는 `image_index`가 없어 이미지 간 확률이 `max()`로 섞였다(앞/뒤 5번 섹션이
    서로의 값을 덮어씀). 이제 이미지별로 완전히 독립된 9개 세트를 낸다.
    """

    image_index: int
    section_no: int
    section: GarmentSection
    score: float

    def to_dict(self) -> dict:
        return {key: _plain(value) for key, value in asdict(self).items()}


@dataclass(frozen=True)
class ImageSummary:
    """이미지 1장에 대한 한 줄 요약(CH020). `InspectionResult.summary`는 전체 합산이고,
    이건 이미지별 상세다 — 앞/뒤를 캐러셀로 넘길 때 설명도 같이 바뀌어야 하는 요구
    (`docs/requests/BE/019-product-quality-multi-image.md`)에 대응한다."""

    image_index: int
    summary: str

    def to_dict(self) -> dict:
        return {key: _plain(value) for key, value in asdict(self).items()}


@dataclass(frozen=True)
class AttentionMap:
    image_index: int
    defect_type: DefectType
    url: str

    def to_dict(self) -> dict:
        return {key: _plain(value) for key, value in asdict(self).items()}


@dataclass(frozen=True)
class AnnotatedImage:
    """숫자만 넘버링된 bbox 오버레이 PNG. 숫자는 같은 image_index의 Finding.no와 일치한다."""

    image_index: int
    url: str

    def to_dict(self) -> dict:
        return {key: _plain(value) for key, value in asdict(self).items()}
