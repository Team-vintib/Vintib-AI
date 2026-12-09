"""finding별 감점·점수 규칙 노출(CH036 2-C).

FE는 판매자가 제외한 하자를 빼고 `max(floor, base − Σ남은 penalty)`로 점수를 다시 내고
`grade_thresholds`로 등급을 다시 낸다. 그 재계산이 워커의 `score_findings`·`grade_for`와 같아야
한다. 경계값은 `registry.GRADE_THRESHOLDS`가 단일 출처다.
"""

import json
from itertools import combinations

import pytest
from sam3 import registry
from sam3.contracts import (
    ConditionGrade,
    DefectType,
    Finding,
    FindingStatus,
    GarmentSection,
    Severity,
)
from sam3.scoring import (
    MAX_SCORE,
    MIN_SCORE,
    grade_for,
    penalty_of,
    score_findings,
    scoring_policy,
    with_penalties,
)


def _finding(
    index: int,
    defect_type: DefectType,
    severity: Severity,
    status: FindingStatus = FindingStatus.detected,
) -> Finding:
    return Finding(
        key=f"{defect_type.value.lower()}_0_5_{index}",
        defect_type=defect_type,
        status=status,
        image_index=0,
        section_no=5,
        section=GarmentSection.chest_center,
        confidence=0.8,
        area_ratio=0.02,
        bbox=(0.4, 0.4, 0.5, 0.5),
        severity=severity,
        matched_prompt="p",
        statement_required=True,
        needs_seller_review=False,
    )


_FINDINGS = [
    _finding(1, DefectType.stain, Severity.minor),
    _finding(2, DefectType.hole_tear, Severity.moderate),
    _finding(3, DefectType.pilling, Severity.major, FindingStatus.suspected),
    _finding(4, DefectType.discoloration, Severity.minor, FindingStatus.suspected),
    _finding(5, DefectType.fray, Severity.moderate),
]


def _recompute(findings_with_penalty, policy) -> tuple[float, str]:
    """FE 쪽 재계산(047 2번)을 그대로 옮긴 것 — 결과 JSON의 값만 쓴다."""
    total = sum(f["penalty"] for f in findings_with_penalty)
    score = round(max(policy["floor"], policy["base"] - total), 1)
    grade = next(t["grade"] for t in policy["grade_thresholds"] if score >= t["min_score"])
    return score, grade


def test_with_penalties_fills_rounded_penalty_only():
    filled = with_penalties(_FINDINGS)

    for original, finding in zip(_FINDINGS, filled, strict=True):
        assert finding.penalty == round(penalty_of(original), 4)
        assert finding.to_dict() | {"penalty": None} == original.to_dict()
    assert all(f.penalty is None for f in _FINDINGS)  # 원본은 그대로


@pytest.mark.parametrize("size", range(len(_FINDINGS) + 1))
def test_sum_of_penalties_reproduces_condition_score(size):
    """판매자가 어떤 하자를 제외해도 남은 penalty 합으로 같은 점수·등급이 나온다."""
    policy = json.loads(json.dumps(scoring_policy()))
    for kept in combinations(_FINDINGS, size):
        score, grade = score_findings(kept)
        dumped = [f.to_dict() for f in with_penalties(kept)]

        assert MAX_SCORE - sum(f["penalty"] for f in dumped) > MIN_SCORE  # 하한 미적용 구간
        assert _recompute(dumped, policy) == (score, grade.value)


def test_scoring_policy_matches_registry():
    policy = scoring_policy()

    assert (policy["base"], policy["floor"]) == (MAX_SCORE, MIN_SCORE)
    expected = [{"grade": g.value, "min_score": s} for s, g in registry.GRADE_THRESHOLDS]
    expected.append({"grade": ConditionGrade.c.value, "min_score": MIN_SCORE})
    assert policy["grade_thresholds"] == expected


def _boundary_scores() -> list[float]:
    scores = [MIN_SCORE, MAX_SCORE]
    for threshold, _ in registry.GRADE_THRESHOLDS:
        scores += [threshold, round(threshold - 0.1, 1)]
    return scores


@pytest.mark.parametrize("score", _boundary_scores())
def test_policy_grades_match_grade_for_at_boundaries(score):
    policy = scoring_policy()
    grade = next(t["grade"] for t in policy["grade_thresholds"] if score >= t["min_score"])

    assert grade == grade_for(score).value
