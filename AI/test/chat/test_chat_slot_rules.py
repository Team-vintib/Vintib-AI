"""채팅 에이전트 1층 항목 규칙(`app/chat/agent_slots.py`).

평가셋의 질문은 값을 알고 만든 확인형("면 100 맞죠?")에 치우쳐 있다(설계 1.10 발견 6). 값을
모르고 묻는 꼴("소재 뭐예요")은 여기 대표 문장으로 보충한다. 수치에는 섞지 않는다.
"""

import unicodedata

import pytest

from app.chat import agent_slots
from app.chat.agent_slots import (
    SLOT_BUY_NOW_PRICE,
    SLOT_CONDITION,
    SLOT_MATERIAL,
    SLOT_MEASUREMENT,
    SLOT_PAYMENT,
    SLOT_REFUND,
    classify,
)


@pytest.mark.parametrize(
    ("text", "slot"),
    [
        # 값을 모르고 묻는 꼴
        ("총장 몇이에요", SLOT_MEASUREMENT),
        ("어깨 몇 나와요?", SLOT_MEASUREMENT),
        ("실측 알려주세요", SLOT_MEASUREMENT),
        ("소재가 뭔가요?", SLOT_MATERIAL),
        ("소재 뭐예요", SLOT_MATERIAL),
        ("상태 등급 알려주세요", SLOT_CONDITION),
        ("얼마예요", SLOT_BUY_NOW_PRICE),
        ("가격 알려주세요", SLOT_BUY_NOW_PRICE),
        ("결제 어떻게 해요?", SLOT_PAYMENT),
        ("환불 돼요?", SLOT_REFUND),
        # 확인형
        ("총장 93 맞음?", SLOT_MEASUREMENT),
        ("면 100프로 마자여?", SLOT_MATERIAL),
        ("상태 A급 맞죠?", SLOT_CONDITION),
        ("판매가 8만원?", SLOT_BUY_NOW_PRICE),
        ("카드 결제 ㄱㄴ?", SLOT_PAYMENT),
        ("단순변심 환불 됨?", SLOT_REFUND),
    ],
)
def test_representative_questions(text, slot):
    match = classify(text)
    assert match is not None and match.slot == slot


@pytest.mark.parametrize(
    ("text", "slot"),
    [
        ("ㅊㅈ 110cm 맞아요?", SLOT_MEASUREMENT),  # 초성
        ("원피스 총장 ㅊㅈ 몇 cm에요?", SLOT_MEASUREMENT),
        ("총장 75센치 마자여??", SLOT_MEASUREMENT),  # 오타
        ("상태 ㅂ등급 맞죠?", SLOT_CONDITION),
        ("이거 혹시 얼 마에 파는건가여", SLOT_BUY_NOW_PRICE),  # 띄어쓰기 오타
        ("ㅋㄷ 결제도 ㄱㄴ?", SLOT_PAYMENT),
        ("단순변심 ㅂㅍ ㄱㄴ?", SLOT_REFUND),
    ],
)
def test_style_variants(text, slot):
    match = classify(text)
    assert match is not None and match.slot == slot


def test_decomposed_hangul_and_conjoining_jamo_are_normalized():
    # macOS 입력 등에서 풀어쓴 한글(NFD)이 들어온다. 모아 쓴 것과 같게 읽어야 한다.
    decomposed = unicodedata.normalize("NFD", "상태 S급 새제품 맞죠?")
    assert decomposed != "상태 S급 새제품 맞죠?"
    assert classify(decomposed) is None  # "새제품"은 등급만으로 답할 수 없는 말이다
    assert classify(unicodedata.normalize("NFD", "소재가 뭔가요?")).slot == SLOT_MATERIAL
    # 첫소리 자모(U+110E U+110C)로 쓴 초성체도 호환 자모와 같게 읽는다.
    assert classify("ᄎᄌ 몇?").slot == SLOT_MEASUREMENT


@pytest.mark.parametrize(
    "text",
    [
        # 질문이 아닌 말
        "총장 길어서 좋네요",
        "소재 좋아 보여요",
        "이 소재 계절에 잘 맞을 것 같아요",
        "이 옷 진짜 예쁘네요 판매자님 감사합니다",
        "ㅅㅂ 이게 무슨 가격이야",
        # 1층이 답하지 않는 항목
        "정품인가요",
        "배송비 얼마예요",
        "교환 되나요?",
        "카드 할부 됨?",
        # 가격·경매 중 AI가 값을 모르는 것, 흥정
        "입찰 어케 참여하나요 1만원단위로 올려야하나여",
        "네고 되나요",
        "8만원에 네고 ㄱㄴ?",
        "가격 좀 깎아주세요",
        "조던1 브레드 혹시 정가 이하로 즉시 구매는 불가능할까요?",
        # 판매자 발언을 가리키는 말(답이 전사문에 있다)
        "아까 면 100프로라 하셨는데 원단 탄탄한 편인가요?",
        "아까 총장 93이라고 하셨나요?",
        # 판매자 개인, 다른 상품, 보여 달라는 요청
        "호스트님 ㅋ 얼마이신가요?",
        "진행자님 키 몇이심?",
        "다른 색상 맨투맨도 있음?",
        "상태 ㅂ등급 사진 보여주실 수 있나요?",
    ],
)
def test_abstains(text):
    assert classify(text) is None


@pytest.mark.parametrize(
    "text",
    [
        # 실측: 하자 위치의 부위어, 재는 방법, 핏
        "밑단 스크래치가 정확히 어느 위치에 있나요?",
        "소매 쪽에 보풀 심함?",
        "총장 86 어깨부터 잰 건가요?",
        "어깨 빼고 총장 90cm임?",
        "혹시 허리 32인치 ㄴㄴ?",
        # 소재: 부위어, 촉감·두께
        "안감이 기모 처리되어 있는 면인가요?",
        "트러커 자켓 안감에 플리스 소재 들어갔나요?",
        "소재 바스락거리는 촉감인가여",
        "바지 원단 재질이 많이 단단하고 두꺼운 편인가요?",
        "원단 어때요?",
        # 상태: 하자, 등급에서 하자 유무를 끌어내는 말, 다른 사양이 섞인 말
        "목늘어남 잇나여",
        "상태 A급인데 하자 ㅂㄹ 없음?",
        "A급이면 상태 개깨끗함?",
        "상태 S급 새제품 맞죠?",
        "그린 컬러 A등급 맞져",
        "실착 횟수랑 전반적인 상태 등급이 어떻게 되나요?",
    ],
)
def test_detail_mismatch_abstains(text):
    assert classify(text) is None


def test_two_slots_in_one_sentence_abstain():
    assert classify("계좌 입금 후 단순변심 환불 ㄴㄴ?") is None  # 결제 + 환불
    assert classify("소재랑 가격 알려주세요") is None  # 소재 + 가격


def test_measurement_parts_are_extracted_longest_first():
    assert classify("총장이랑 밑단 단면이 몇 cm 정도 나오나요?").parts == ("총장", "밑단")
    assert classify("소매통 단면 몇센치 인가여").parts == ("소매통",)  # "소매"로 읽히지 않는다
    assert classify("허벅지 31.5 맞나요 밑단도 24 맞는지").parts == ("허벅지", "밑단")
    assert classify("실측 알려주세요").parts == ()


def test_material_composition_flag():
    assert classify("면 100프로 마자여?").asks_composition is True
    assert classify("스판 섞였나요?").asks_composition is True
    assert classify("소재가 뭔가요?").asks_composition is False


def test_explicit_buy_now_flag():
    assert classify("즉구가 얼마임?").explicit_buy_now is True
    assert classify("지금 바로 사면 얼마임?").explicit_buy_now is True
    assert classify("얼마예요").explicit_buy_now is False


def test_material_word_inside_other_word_is_not_material():
    # "만원단위"의 "원단"을 소재로 읽으면 안 된다.
    assert agent_slots._MATERIAL.search("1만원단위로올려야하나여") is None


# --- 2단계: 사이즈 표기·색상·경매·하자 (설계 2.4, 2.5) ------------------------------


@pytest.mark.parametrize(
    ("text", "slot"),
    [
        ("사이즈 뭐예요?", agent_slots.SLOT_SIZE_LABEL),
        ("사이즈 L 맞나요?", agent_slots.SLOT_SIZE_LABEL),
        ("택 사이즈 프리임?", agent_slots.SLOT_SIZE_LABEL),
        ("키츠네 M사이즈 맞음?", agent_slots.SLOT_SIZE_LABEL),  # "키"는 키 높이가 아니다
        ("색상이 뭐예요?", agent_slots.SLOT_COLOR),
        ("색상 블랙임?", agent_slots.SLOT_COLOR),
        ("ㅂㄹ 색상인가요?", agent_slots.SLOT_COLOR),
        ("경매 몇 분 남음?", agent_slots.SLOT_TIME_LEFT),
        ("마감까지 남은시간 몇분이에요?", agent_slots.SLOT_TIME_LEFT),
        ("지금 입찰가 얼마임?", agent_slots.SLOT_CURRENT_BID),
        ("현재 최고가 얼마까지 올라갔나요?", agent_slots.SLOT_CURRENT_BID),
        ("입찰 단위 얼마임?", agent_slots.SLOT_BID_UNIT),
        ("경매 입찰 호가 단위 얼마씩 올려야 하나여", agent_slots.SLOT_BID_UNIT),
    ],
)
def test_stage2_slots(text, slot):
    match = classify(text)
    assert match is not None and match.slot == slot


@pytest.mark.parametrize(
    "text",
    [
        # 사이즈: 호칭 환산, 핏, 다른 재고, 교환·환불 조건, 정품 라벨
        "105 입는 사람한테 맞나요?",
        "키 175에 체중 70kg 대충 맞음?",
        "혹시 L사이즈도 재고 있나요?",
        "혹시 XL는 없음?",
        "케어라벨에 정품 택이 달려 있나요?",
        "사이즈 어떻게 재신 건가요?",
        # 색상: 톤 비교, 실물, 부위 색, 다른 색 재고, 초성이 색이 아닌 말
        "밝은 청색인가요 아니면 진청인가요?",
        "실물 색상이 정확히 어떤 베이지 톤인가요?",
        "안감도 파란색인가요?",
        "블랙 말고 화이트도 있나요?",
        "착용감 ㅂㄹ 안 빡빡한가요?",
        "크림 ㅂㅈㅅ도 같이 보내주나요?",
        "이거 리바이스 화이트탭 정품인가요?",
        # 경매: 참여 방법, 바느질 마감
        "경매 입찰 어케 참여하나요?",
        "혹시 마감부분 보풀 있나요?",
    ],
)
def test_stage2_abstains(text):
    assert classify(text) is None


def test_size_as_a_condition_goes_to_refund():
    match = classify("사이즈 안 맞으면 환불 돼요?")
    assert match is not None and match.slot == SLOT_REFUND


def test_defect_questions_only_when_enabled():
    assert classify("하자 있나요?") is None  # 기본은 1단계와 같다
    match = classify("하자 있나요?", defect=True)
    assert match is not None and match.slot == SLOT_CONDITION and match.asks_defect
    assert classify("하자 사진 보여주세요", defect=True) is None
    # 사이즈·표기 말이 있으면 하자 질문으로 보지 않는다(2.18.3).
    size_question = classify("표기 L사이즈 ㅂㅍ?", defect=True)
    assert size_question is None or not size_question.asks_defect
