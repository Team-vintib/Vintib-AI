"""2층(워커) 답변의 근거 이탈 검사 — 근거 문서에 없는 숫자가 답에 있는지 본다.

워커의 소형 생성 모델은 숫자를 옮겨 적다가 틀릴 수 있다(가격·치수). 이 검사는 생성 답변의
숫자를 뽑아 근거 문서의 숫자와 비교하고, **근거에 없는 숫자가 하나라도 있으면** 그 답을 쓰지
않게 한다(호출부가 근거 원문으로 대신한다).

사실 이탈 전체를 잡는 검사가 아니다. 숫자가 없는 답은 그대로 통과한다. 가장 해로운 경우
(가격·치수를 틀리게 말함)만 막는다.

숫자는 표기와 상관없이 값으로 비교한다: "78,000원", "7만 8천원", "칠만팔천원"은 모두 78000이다.
순수 문자열 처리라 모델·네트워크가 필요 없다.

설계: docs/plans/AI/CH042-chat-agent.md (1.5)
"""

from __future__ import annotations

import re
import unicodedata

_UNITS = {"백": 100, "천": 1_000, "만": 10_000, "억": 100_000_000}
_DIGITS = {
    "일": 1,
    "이": 2,
    "삼": 3,
    "사": 4,
    "오": 5,
    "육": 6,
    "칠": 7,
    "팔": 8,
    "구": 9,
}
_SMALL_UNITS = {"십": 10, "백": 100, "천": 1_000}

_COMMA_IN_NUMBER = re.compile(r"(?<=\d),(?=\d{3})")
# 숫자 + 한글 단위가 이어진 값: "7만 8천", "3만5천", "12만 5000", "25만", "1.5만"
_MIXED = re.compile(r"\d+(?:\.\d+)?\s*[억만천백](?:\s*\d+(?:\.\d+)?\s*[억만천백]?)*")
_MIXED_PART = re.compile(r"(\d+(?:\.\d+)?)\s*([억만천백]?)")
_PLAIN = re.compile(r"\d+(?:\.\d+)?")
# 한글로만 쓴 수는 금액일 때만 읽는다("팔만오천원"). "이천", "만" 같은 일반 낱말을 수로 읽지 않기 위해서다.
_KOREAN_AMOUNT = re.compile(r"([일이삼사오육칠팔구십백천만억]+)\s*원")


def _canonical(value: float) -> str:
    """값을 비교용 문자열로: 78000.0 → "78000", 31.50 → "31.5"."""
    if value == int(value):
        return str(int(value))
    return repr(round(value, 4)).rstrip("0").rstrip(".")


def _mixed_value(text: str) -> float:
    total = 0.0
    for number, unit in _MIXED_PART.findall(text):
        total += float(number) * _UNITS.get(unit, 1)
    return total


def _korean_value(text: str) -> float | None:
    """한글 수 → 값. "삼백칠십만" → 3700000. 읽을 수 없으면 `None`."""
    total = 0
    section = 0  # 만·억 단위 아래 묶음
    digit = 0
    for char in text:
        if char in _DIGITS:
            digit = _DIGITS[char]
        elif char in _SMALL_UNITS:
            section += (digit or 1) * _SMALL_UNITS[char]
            digit = 0
        elif char in ("만", "억"):
            section += digit
            total += (section or 1) * _UNITS[char]
            section = 0
            digit = 0
        else:
            return None
    value = total + section + digit
    return float(value) if value else None


def extract_numbers(text: str) -> set[str]:
    """문장 속 숫자 값의 집합(표기 차이를 없앤 문자열)."""
    work = _COMMA_IN_NUMBER.sub("", unicodedata.normalize("NFC", text))
    found: set[str] = set()

    def take_mixed(match: re.Match[str]) -> str:
        found.add(_canonical(_mixed_value(match.group(0))))
        return " "

    work = _MIXED.sub(take_mixed, work)
    for match in _KOREAN_AMOUNT.finditer(work):
        value = _korean_value(match.group(1))
        if value is not None:
            found.add(_canonical(value))
    for match in _PLAIN.finditer(work):
        found.add(_canonical(float(match.group(0))))
    return found


def ungrounded_numbers(answer: str, evidence: str) -> set[str]:
    """답에는 있고 근거에는 없는 숫자. 비어 있으면 통과다."""
    return extract_numbers(answer) - extract_numbers(evidence)


def is_grounded(answer: str, evidence: str) -> bool:
    return not ungrounded_numbers(answer, evidence)
