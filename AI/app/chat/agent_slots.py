"""채팅 에이전트 1층 — 질문이 묻는 항목을 규칙으로 가린다(모델 없음).

여기서 정하는 것은 "이 문장이 1층이 답할 수 있는 항목 하나를 묻는가"뿐이다. 값이 실제로 있는지,
질문이 가리키는 부위가 상품 카드에 있는지는 `agent_tools`가 본다.

원칙은 **틀린 답보다 침묵**이다. 그래서 규칙은 항목을 잡는 말(trigger)보다 기권시키는 말(blocker)이
더 많다. 아래 경우는 전부 기권(`None`)하고, 기권한 질문은 지금의 2층(묶음 2건 이상 → 워커)으로 간다.

- 질문 꼴이 아니다.
- 판매자 발언을 가리킨다("아까 ~라고 하셨나요") — 답이 전사문에 있다.
- 판매자 개인, 다른 상품을 묻는다.
- 1층 항목이 둘 이상 잡힌다.
- 항목은 맞지만 카드 값으로 답할 수 없는 세부다(하자 위치, 촉감, 핏, 재는 방법, 흥정, 할부 등).

1층이 답하는 항목은 1단계 여섯 개(실측치수, 소재, 상태등급, 즉시구매가, 결제, 환불)에 2단계 둘(사이즈 표기,
색상)을 더한 여덟 개다. 하자 질문은 상태등급 항목의 세부(`asks_defect`)로 잡되, 설정으로 켰을 때만 잡는다
(`classify(defect=...)`, 기본 꺼짐). 경매 항목(현재 입찰가, 남은 시간, 입찰 단위)은 BE 경매 조회가 있어야
답하므로 따로 둔다(`AUCTION_SLOTS`). 브랜드·정품은 답하지 않는다.

규칙은 0단계 평가셋의 학습·조정 묶음만 보고 만들었다. 시험 묶음 수치는 계획 문서에 있다. 사이즈 표기·색상·
입찰 단위의 정답 라벨은 규칙을 쓰기 전에 사람이 붙였다(`data/agent_eval_manual_labels.json`).

설계: docs/plans/AI/CH042-chat-agent.md (1.2, 1.4, 1.10 "세부 일치", 2.4, 2.5, 2.15)
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

SLOT_MEASUREMENT = "measurement"
SLOT_MATERIAL = "material"
SLOT_CONDITION = "condition"
SLOT_BUY_NOW_PRICE = "buy_now_price"
SLOT_PAYMENT = "payment"
SLOT_REFUND = "refund"
SLOT_SIZE_LABEL = "size_label"
SLOT_COLOR = "color"
SLOT_CURRENT_BID = "current_bid"
SLOT_TIME_LEFT = "time_left"
SLOT_BID_UNIT = "bid_method"  # 평가셋의 입찰 방법 항목 가운데 입찰 단위를 묻는 질문만 잡는다

TIER1_SLOTS = (
    SLOT_MEASUREMENT,
    SLOT_MATERIAL,
    SLOT_CONDITION,
    SLOT_BUY_NOW_PRICE,
    SLOT_PAYMENT,
    SLOT_REFUND,
    SLOT_SIZE_LABEL,
    SLOT_COLOR,
)
# 상품 카드가 있어야 답하는 항목(정책 항목은 정책 문서로 답한다).
CARD_SLOTS = frozenset(
    {
        SLOT_MEASUREMENT,
        SLOT_MATERIAL,
        SLOT_CONDITION,
        SLOT_BUY_NOW_PRICE,
        SLOT_SIZE_LABEL,
        SLOT_COLOR,
    }
)
POLICY_SLOTS = frozenset({SLOT_PAYMENT, SLOT_REFUND})
# BE 경매 조회로 답하는 항목.
AUCTION_SLOTS = frozenset({SLOT_CURRENT_BID, SLOT_TIME_LEFT, SLOT_BID_UNIT})


@dataclass(frozen=True)
class SlotMatch:
    """규칙이 확정한 항목 하나.

    `parts`: 실측치수 질문에서 찾은 부위 이름(어휘표의 대표 이름). 비어 있으면 전체 값을 묻는 말이다.
    `explicit_buy_now`: 가격 질문에 "즉시구매/바로 구매/판매가"처럼 즉시구매를 분명히 가리키는 말이
    있는가. 경매 상품에서는 이 말이 있을 때만 "경매로 진행" 안내를 낸다.
    `asks_composition`: 소재 질문이 비율·혼용을 묻는가("면 100 맞죠", "스판 섞였나요"). 카드 소재에
    비율이 없으면("Cotton") 그 값으로는 답이 되지 않는다.
    `asks_defect`: 상태 질문이 등급이 아니라 하자·오염을 묻는가. 등록된 하자 요약으로만 답한다.
    """

    slot: str
    parts: tuple[str, ...] = ()
    explicit_buy_now: bool = False
    asks_composition: bool = False
    asks_defect: bool = False


_SPACE = re.compile(r"\s+")


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


# 아래 정규식은 대부분 **공백을 지운 소문자 문장**에 건다("입 찰 단위", "얼 마에" 같은 띄어쓰기 오타 대응).
# 영문 한 글자 등급처럼 낱말 경계가 필요한 것만 원문(소문자)에 건다.

_QUESTION = _rx(
    r"[?？]|[나가까][요여욤용염]|ㄱㄴ|ㄲㄴ|가능|불가|됨|[되돼대데][나요여]|임$|임[?ㅋㅎ]|인가|인지|는지|"
    r"맞[나죠음아져쥬는습냐]|맞$|마자|몇|몆|얼마|얼만|알려|궁금|어떻게|어케|있음|없음|ㄴㄴ|죠|쬬|ㅈㅂ|좀요|주세요|뭐|뭔|머[예에임]"
)

# -- 어느 항목이든 기권시키는 말 ------------------------------------------------
_MENTION = _rx(
    r"아까|방금|좀전|조금전|말씀하|"
    r"(?:다|라|이라|냐)[고구거]?(?:하셨|하셧|하신|했|햇|한거|한건|함|그랬|그랫|써있|써잇|적혀|되어있|돼있)"
)
# 값을 묻는 말이 아니라 보여 달라는 요청이다.
_REQUEST = _rx(r"사진|보여|착샷|인증|찍어|비춰|비쳐|ㅂㄹ주|ㅂㅇ주")
_PERSON = _rx(r"진행자|판매자|셀러|방장|호스트|모델분|모델님|언니|오빠|쥔장|주인장|사장님")
_OTHER_PRODUCT = _rx(
    r"다른|딴(?:것|거|색|바지|옷)|재입고|입고|예정|판매중|"
    r"도(?:있|잇|이써|ㅇㅅ|없|업|엎|안파|올라)"
)

# -- 사양 항목(실측·소재·상태)을 기권시키는 말 -----------------------------------
_DEFECT = _rx(
    r"하자|ㅎㅈ|스크래치|ㅋㄹㅊ|오염|얼룩|구멍|보풀|보플|ㅂㅍ|늘어|변색|마모|상처|찢|이염|물빠짐|기스|흠집|"
    r"크랙|데미지|사용감|때타|올나|수선|주름|곰팡|끈적|풀림|지워|빛바램|찍힘|벗겨|해짐|마찰|쓸린|까짐|냄새"
)
_FIT = _rx(
    r"핏|체형|몸무게|kg|키로|인치|입으면|입는|입었|입엇|신으면|신는|체감|루즈|오버|타이트|넉넉|"
    r"맞을까|맞으려나|들어가|드가"
)

# -- 실측치수 -------------------------------------------------------------------
# (대표 이름, 문장에서 찾는 꼴). 긴 것부터 찾아 지워 가므로 "소매통"이 "소매"에 먹히지 않는다.
# 대표 이름은 BE 실측 키에 쓰이는 낱말이다. 카드에 그 부위가 있는지는 agent_tools가 본다.
_PART_VOCAB: tuple[tuple[str, str], ...] = (
    ("총길이", r"총길이|전체길이"),
    ("소매통", r"소매통|소매단면|팔통"),
    ("목둘레", r"목둘레|목너비|넥둘레"),
    ("발볼", r"발볼|발폭"),
    ("발길이", r"발길이"),
    ("끈", r"끈길이|스트랩|손잡이|끈"),
    ("허벅지", r"허벅지|허벅"),
    ("엉덩이", r"엉덩이|힙"),
    ("암홀", r"암홀"),
    ("밑위", r"밑위"),
    ("밑단", r"밑단"),
    ("총장", r"총장|ㅊㅈ|총기장|기장"),
    ("어깨", r"어깨"),
    ("가슴", r"가슴|가단|품단면"),
    ("소매", r"소매|팔길이"),
    ("허리", r"허리"),
    ("굽", r"굽높이|굽"),
    ("챙", r"챙"),
    ("가로", r"가로"),
    ("세로", r"세로"),
    ("높이", r"높이"),
)
_PARTS = tuple((name, _rx(pattern)) for name, pattern in _PART_VOCAB)
_MEASURE_GENERAL = _rx(r"실측|치수")
# 부위어만으로는 실측 질문이 아니다("소매 쪽에 보풀 심함?"). 재는 말이 같이 있어야 한다.
_MEASURE_CUE = _rx(
    r"몇|몆|\d|cm|센치|센티|길이|단면|너비|둘레|기장|총장|ㅊㅈ|실측|치수|어떻게|어케|알려"
)
_MEASURE_HOW = _rx(r"잰|재는|재신|재서|측정|부터|기준|어디서|방법|빼고|말고|제외|포함")

# -- 소재 -----------------------------------------------------------------------
_MATERIAL = _rx(
    r"소재|재질|원단(?!위)|혼용|혼방|함유|성분|코튼|cotton|폴리|나일론|ㄴㅇㄹ|가죽|가쥭|레더|leather|실크|silk|"
    r"린넨|캐시미어|스판|아크릴|레이온|메쉬|스웨이드|아세테이트|925|\d\dk|"
    r"울(?:100|백|혼방|소재|재질|맞|인가|임)|면(?:100|백|혼방|이랑|소재|재질)|"
    r"100(?:%|프로|퍼)|백(?:프로|퍼)"
)
_MATERIAL_PART = _rx(
    r"안감|겉감|끈|밑창|아웃솔|미드솔|중창|부분|부위|내부|충전재|단추|지퍼|버클|패치|프린팅|자수|등판|"
    r"쿠션|렌즈|안경테|테(?:부분|부위|는|가|소재|재질)|줄(?:부분|부위|은|는|이)"
)
_TACTILE = _rx(
    r"촉감|감촉|느낌|부드|ㅂㄷ|까슬|탄탄|짱짱|뻣뻣|빳빳|떳떳|두께|두껍|두툼|얇|비침|비치|무게|가볍|무겁|"
    r"시원|따뜻|덥|신축|늘어나|쫀|바스락|톡톡|묵직|착용감|빵빵|차르르|매끈|방수|기모|어때|어떤가|어떰|단단|두꺼"
)

# 비율·혼용을 묻는 말. 카드 소재에 숫자가 없으면 이 질문에는 답하지 않는다.
_COMPOSITION = _rx(r"100|백프로|백퍼|몇프로|몇퍼|퍼센트|함유|혼용|섞|포함|들어")

# -- 상태등급 -------------------------------------------------------------------
# 영문 한 글자 등급은 앞이 영문이면 안 된다("class급"). 원문(소문자)에 건다.
_GRADE_RAW = _rx(r"(?:^|[^a-z])(?:[sabcd]|ㅂ)\s?(?:급|등급)|(?:에스|에이|씨)\s?(?:급|등급)")
_GRADE_WORD = _rx(r"등급|ㄷㄱ")
_GRADE_CONDITIONAL = _rx(r"급(?:이면|이라|인데|으로|이니|치고|정도|수준)")
_QUALITY = _rx(
    r"깨끗|새상품|새제품|새거|새것|신품|미착용|미시착|착용|괜찮|괜춘|갠찮|ㄱㅊ|좋|조은|택|어느|정도|수준|점이|"
    r"보관|세탁|컬러|칼라|색상|색깔|사이즈|소재|횟수|실착|전반"
)

# -- 즉시구매가 -----------------------------------------------------------------
_PRICE = _rx(
    r"얼마|얼만|가격|판매가|구매가|즉구|직구가|즉시구매|ㅈㅅㄱ|ㅈㅅ구매|ㅂㄹ구매|금액|"
    r"\d(?:만|천)?원|[일이삼사오육칠팔구십백천만]+원|처넌|마논"
)
_BUY_NOW = _rx(
    r"즉구|직구가|즉시구매|즉시|ㅈㅅㄱ|ㅈㅅ구매|ㅂㄹ구매|판매가|구매가|"
    r"바로(?:구매|사|살)|지금(?:바로)?(?:구매|사면|사려)"
)
_HOW_MUCH_MORE = _rx(r"얼마나|얼마까지|얼마정도")  # 가격이 아니라 정도·한도를 묻는 말
_NEGOTIATION = _rx(
    r"네고|ㄴㄱ|깎|깍|에누리|에눌|쿨거|흥정|할인|디씨|부담|해주|정가|이하|안될까|안되나|안대나|안데나|앙대|"
    r"(?:원|만|천|\d)(?:에|으로)?(?:ㄱㄴ|가능|될까|되나|됨)"
)
_SHIPPING = _rx(
    r"배송|뱌송|택배|ㅂㅅ|발송|출고|택포|무배|착불|반값|출발|포장|우체국|대한통운|제주|도착|언제와"
)
_AUCTION = _rx(
    r"입찰|ㅇㅊ|ㅂㄷ|비딩|낙찰|경매|현재가|시작가|최고가|올라|올랐|종료|마감|남은|남았|ㄴㅁ|단위"
)
_TIME = _rx(r"시간|언제|몇분|몇시")

# -- 사이즈 표기 ----------------------------------------------------------------
_SIZE = _rx(r"사이즈|싸이즈|ㅆㅇㅈ|ㅅㅇㅈ|ㅆ즈|size|표기|라벨|택에|텍에|택사|탭사")
# 표기 값이 아니라 몸에 맞는지, 다른 표기로 환산하면 어떤지를 묻는 말. 숫자는 호칭 환산(95, 250, 28인치)이다.
_SIZE_CONVERT = _rx(
    r"\d|키가|키는|키큰|키작|체중|체형|머리|발볼|체감|실사이즈|실제|정사이즈|국내|해외|기준|크기|길이|둘레|"
    r"크[나냐니게]|큼|작[나냐니게을은]|커[요여]|여유|넉넉|정핏|맞게"
)
# "사이즈 안 맞으면 환불 되나요"처럼 사이즈 낱말이 조건으로만 들어간 교환·환불 질문.
_SIZE_CONDITION = _rx(r"안맞|안마|맞으면|마즈면|교환|변경|벼경|환불|환블|반품|반픔|뱐품|ㅋㅎ")
# 정품·라벨·구성품을 묻는 말. 라벨·탭·택 낱말이 사이즈·색상 낱말과 겹친다("케어라벨", "오렌지탭").
_AUTHENTICITY = _rx(
    r"정품|정푸|가품|짝퉁|케어|부착|달려|수입|사입|브랜드|ㅂㄹㄷ|탭(?:제품|정품|인가)|보증|ㅂㅈㅅ|구성품|보내"
)
# 다른 사이즈·색상 재고를 묻는 말("L도 있나요", "블랙 말고 화이트는요").
_OTHER_STOCK = _rx(
    r"말고|말구|따로|재고|없[나음어니]|업[나음]|도[ㄱ-ㅎ]*(?:있|잇|ㅇㅅ|ㄱㄴ|가능|나오|나와)"
)

# -- 색상 -----------------------------------------------------------------------
_COLOR_GENERIC = _rx(r"색|컬러|칼라|ㅋㄹ|color")
_COLOR = _rx(
    r"색|컬러|칼라|color|블랙|검정|검은|까만|화이트|흰|하양|그레이|회색|레드|빨강|빨간|ㅃ강|오렌지|주황|"
    r"핑크|분홍|옐로|노랑|노란|브라운|갈색|그린|초록|올리브|카키|블루|파랑|파란|네이비|남색|퍼플|보라|"
    r"베이지|아이보리|믹스|챠콜|차콜"
)
# 초성으로 쓴 색 이름("ㅂㄹ" 블랙, "ㅂㅈ" 베이지). "별로", "보증서"와 겹치므로 색·컬러 낱말이 함께 있을 때만 본다.
_COLOR_CODE = _rx(r"ㅂㄹ|ㄴㅇㅂ|ㅂㅈ|ㄱㄹ")
# 등록 값 한 단어로는 답이 안 되는 말: 톤·실물 색감 비교, 부위 색.
_COLOR_TONE = _rx(
    r"톤|진청|연청|중청|흑청|딥|밝|어둡|진한|진하|연한|연하|완전|퓨어|정확|실물|화면|색감|느낌|빛|가깝|가까|"
    r"계열|도는|아니면|섞|다양|어때|어떤|어떰|패턴"
)
_COLOR_PART = _rx(
    r"안감|겉감|끈|로고|단추|지퍼|자수|프린팅|글씨|스티치|부분|부위|스우시|삼선|밑창|솔|줄|라인|무늬"
)

# -- 경매 -----------------------------------------------------------------------
_BID_NOW = _rx(
    r"현재가|입찰가|힙찰가|입찰가|ㅇㅊ가|ㅎㅈ가|ㅂㄷ|최고가|얼마까지|올라[갔갓왔왓옴온]|들어왔|들어옴|나왔|나왓"
)
_TIME_LEFT = _rx(r"남은|남았|남앗|남음|남아|ㄴㅁ|몇분|몆분|몇시|몆시|마감|종료|끝나")
_BID_UNIT_WORD = _rx(r"단위|단이|호가|[원만천]씩|얼마씩|얼머씩")
_BID_HOW = _rx(r"참여|방법")

# -- 결제·환불 ------------------------------------------------------------------
_PAYMENT = _rx(r"결제|결재|결쩨|카드|ㅋㄷ|계좌|이체|무통장|입금|페이|현금")
_INSTALLMENT = _rx(r"할부|무이자")
_REFUND = _rx(
    r"환불|환블|반품|반픔|뱐품|ㅋㅎㅂ|"
    r"(?:ㅂㅍ|ㅎㅂ)(?:ㄱㄴ|가능|됨|되나|불가|ㅂㄱ)|(?:변심|맞으면|마즈면)(?:ㅂㅍ|ㅎㅂ|ㅋㅎ)"
)


# 첫소리 자모(U+1100~)로 들어온 초성체를 호환 자모(ㄱ~ㅎ)로 바꾼다. 입력기에 따라 섞여 들어온다.
_CHOSEONG = str.maketrans(
    {chr(0x1100 + i): compat for i, compat in enumerate("ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ")}
)


def normalize_text(text: str) -> str:
    """규칙을 걸기 전의 정리 — 풀어쓴 한글(NFD)을 모으고, 초성 자모를 통일하고, 소문자로 바꾼다."""
    return unicodedata.normalize("NFC", text).translate(_CHOSEONG).lower().strip()


def _squash(normalized: str) -> str:
    return _SPACE.sub("", normalized)


def find_parts(squashed: str) -> tuple[str, ...]:
    """문장에서 부위어를 긴 것부터 찾아 대표 이름으로 돌려준다(나온 순서, 중복 없음)."""
    found: list[tuple[int, str]] = []
    rest = squashed
    for name, pattern in _PARTS:
        match = pattern.search(rest)
        while match:
            found.append((match.start(), name))
            # 길이를 유지한 채 지워 위치가 밀리지 않게 한다.
            rest = (
                rest[: match.start()] + "\0" * (match.end() - match.start()) + rest[match.end() :]
            )
            match = pattern.search(rest)
    ordered: list[str] = []
    for _, name in sorted(found):
        if name not in ordered:
            ordered.append(name)
    return tuple(ordered)


def _spec_blocked(squashed: str) -> bool:
    return bool(_DEFECT.search(squashed) or _FIT.search(squashed))


def _measurement(squashed: str) -> SlotMatch | None:
    parts = find_parts(squashed)
    general = bool(_MEASURE_GENERAL.search(squashed))
    if not parts and not general:
        return None
    if not _MEASURE_CUE.search(squashed):
        return None
    if _spec_blocked(squashed) or _MEASURE_HOW.search(squashed):
        return None
    return SlotMatch(SLOT_MEASUREMENT, parts=parts)


def _material(squashed: str) -> SlotMatch | None:
    if not _MATERIAL.search(squashed):
        return None
    if _spec_blocked(squashed) or _MATERIAL_PART.search(squashed) or _TACTILE.search(squashed):
        return None
    return SlotMatch(SLOT_MATERIAL, asks_composition=bool(_COMPOSITION.search(squashed)))


def _condition(raw: str, squashed: str) -> SlotMatch | None:
    if not (_GRADE_RAW.search(raw) or _GRADE_WORD.search(squashed)):
        return None
    if _spec_blocked(squashed) or _GRADE_CONDITIONAL.search(squashed) or _QUALITY.search(squashed):
        return None
    return SlotMatch(SLOT_CONDITION)


def _defect(squashed: str) -> SlotMatch | None:
    if not _DEFECT.search(squashed):
        return None
    # 사이즈·표기 말이 있으면 하자 질문으로 보지 않는다("표기 L사이즈 ㅂㅍ?"의 ㅂㅍ은 보풀이 아니다).
    if _MEASURE_HOW.search(squashed) or _FIT.search(squashed) or _SIZE.search(squashed):
        return None
    return SlotMatch(SLOT_CONDITION, asks_defect=True)


def _size_label(squashed: str) -> SlotMatch | None:
    if not _SIZE.search(squashed):
        return None
    if (
        _spec_blocked(squashed)
        or _SIZE_CONVERT.search(squashed)
        or _SIZE_CONDITION.search(squashed)
        or _AUTHENTICITY.search(squashed)
        or _OTHER_STOCK.search(squashed)
        or _MEASURE_HOW.search(squashed)
    ):
        return None
    return SlotMatch(SLOT_SIZE_LABEL)


def _color(squashed: str) -> SlotMatch | None:
    named = _COLOR.search(squashed) or (
        _COLOR_CODE.search(squashed) and _COLOR_GENERIC.search(squashed)
    )
    if not named:
        return None
    if (
        _DEFECT.search(squashed)
        or _COLOR_TONE.search(squashed)
        or _COLOR_PART.search(squashed)
        or _OTHER_STOCK.search(squashed)
        or _AUTHENTICITY.search(squashed)
        or _TACTILE.search(squashed)
        or _GRADE_WORD.search(squashed)
        or _PRICE.search(squashed)
        or _NEGOTIATION.search(squashed)
        or re.search(r"새제품|새상품|미시착|미착용|급", squashed)
    ):
        return None
    return SlotMatch(SLOT_COLOR)


def _auction(squashed: str) -> SlotMatch | None:
    """경매 항목. 남은 시간 → 입찰 단위 → 현재 입찰가 순으로 하나만 잡는다."""
    if _NEGOTIATION.search(squashed) and not _BID_UNIT_WORD.search(squashed):
        return None
    if _DEFECT.search(squashed):  # "마감 부분 보풀" — 바느질 마감이다
        return None
    if _TIME_LEFT.search(squashed) and (
        _TIME.search(squashed) or re.search(r"경매|마감|종료|남", squashed)
    ):
        return SlotMatch(SLOT_TIME_LEFT)
    if _BID_UNIT_WORD.search(squashed) and re.search(r"입찰|경매|ㅇㅊ|ㅂㄷ|올려|올리", squashed):
        if _BID_HOW.search(squashed):
            return None
        return SlotMatch(SLOT_BID_UNIT)
    if _BID_NOW.search(squashed) and re.search(r"얼마|얼만|몇|어디", squashed):
        return SlotMatch(SLOT_CURRENT_BID)
    return None


def _price(squashed: str) -> SlotMatch | None:
    if not _PRICE.search(squashed):
        return None
    if (
        _HOW_MUCH_MORE.search(squashed)
        or _NEGOTIATION.search(squashed)
        or _SHIPPING.search(squashed)
        or _AUCTION.search(squashed)
        or _TIME.search(squashed)
    ):
        return None
    return SlotMatch(SLOT_BUY_NOW_PRICE, explicit_buy_now=bool(_BUY_NOW.search(squashed)))


def _payment(squashed: str) -> SlotMatch | None:
    if not _PAYMENT.search(squashed):
        return None
    if _INSTALLMENT.search(squashed) or _NEGOTIATION.search(squashed) or _SHIPPING.search(squashed):
        return None
    return SlotMatch(SLOT_PAYMENT)


def _refund(squashed: str) -> SlotMatch | None:
    if not _REFUND.search(squashed):
        return None
    return SlotMatch(SLOT_REFUND)


def classify(text: str, *, defect: bool = False) -> SlotMatch | None:
    """문장이 1층 항목 하나를 묻는 질문이면 그 항목, 아니면 `None`(기권).

    `defect`: 하자 질문을 상태 항목으로 잡는다(설정으로 켤 때만, 설계 2.4). 끄면 1단계와 같다.
    """
    raw = normalize_text(text)
    squashed = _squash(raw)
    if not squashed or not _QUESTION.search(squashed):
        return None
    if (
        _MENTION.search(squashed)
        or _PERSON.search(squashed)
        or _OTHER_PRODUCT.search(squashed)
        or _REQUEST.search(squashed)
    ):
        return None

    matches = [
        match
        for match in (
            _measurement(squashed),
            _material(squashed),
            _condition(raw, squashed),
            _price(squashed),
            _payment(squashed),
            _refund(squashed),
            _size_label(squashed),
            _color(squashed),
            _auction(squashed),
            _defect(squashed) if defect else None,
        )
        if match is not None
    ]
    if len(matches) != 1:
        return None
    return matches[0]
