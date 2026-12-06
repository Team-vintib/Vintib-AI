"""개인화 상품 추천 요청/응답 스키마.

BE 야간 배치가 회원 1명의 행동 신호를 실어 보내고, AI는 상품 id·점수·추천 근거(앵커)만
돌려준다. 회원 식별자는 받지 않는다. 카드 메타(제목·썸네일·가격)는 BE가 채운다.

라이브 추천(`Live*`)은 같은 신호에 라이브별 편성 상품 id를 더해 받고, 라이브 id·점수·근거를 돌려준다.

설계: `docs/plans/AI/CH035-personalized-rec-clip.md`("AI API 계약"),
`docs/plans/AI/CH043-live-recommend.md`
"""

from datetime import UTC, datetime
from enum import Enum
from typing import Annotated

from pydantic import BaseModel, Field, PositiveInt, field_validator, model_validator


class SignalType(str, Enum):
    """행동 신호 유형. 가중치는 `profile.TYPE_WEIGHTS`."""

    PURCHASE = "PURCHASE"  # 구매·낙찰
    BID = "BID"  # 입찰했으나 낙찰받지 못함
    TRYON = "TRYON"
    WISH = "WISH"


class Strategy(str, Enum):
    interaction = "interaction"  # 행동 신호의 임베딩으로 계산
    none = "none"  # 쓸 수 있는 신호가 없음 — 에러가 아니다. BE가 폴백으로 채운다


class InteractionSignal(BaseModel):
    product_id: PositiveInt
    type: SignalType
    occurred_at: datetime = Field(description="시간대가 없으면 UTC로 본다")

    @field_validator("occurred_at")
    @classmethod
    def _assume_utc(cls, value: datetime) -> datetime:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value


class PersonalizedRequest(BaseModel):
    signals: list[InteractionSignal] = Field(
        default_factory=list, max_length=100, description="최근순으로 잘라 보낸 행동 신호"
    )
    exclude_product_ids: list[PositiveInt] = Field(
        default_factory=list,
        max_length=500,
        description="결과에서 뺄 상품(본인 상품 등). 신호 상품은 AI가 알아서 뺀다",
    )
    k: int = Field(60, ge=1, le=200, description="반환할 최대 건수")


class PersonalizedItem(BaseModel):
    product_id: int
    score: float = Field(description="코사인 유사도. 참고용 — 순위는 items 순서다")
    anchor_product_id: int = Field(description="추천 근거가 된 신호 상품")
    anchor_type: SignalType


class SignalCoverage(BaseModel):
    received: int = Field(description="신호에 담긴 서로 다른 상품 수")
    embedded: int = Field(description="그중 임베딩이 있는 상품 수")


class PersonalizedResponse(BaseModel):
    strategy: Strategy
    items: list[PersonalizedItem]
    signal_coverage: SignalCoverage


class LiveLineup(BaseModel):
    live_id: PositiveInt
    product_ids: list[PositiveInt] = Field(
        min_length=1, max_length=100, description="이 라이브의 편성 상품. 중복은 하나로 센다"
    )


class LivePersonalizedRequest(BaseModel):
    signals: list[InteractionSignal] = Field(
        default_factory=list, max_length=100, description="상품 추천에 보내는 것과 같은 행동 신호"
    )
    lives: list[LiveLineup] = Field(
        min_length=1, max_length=200, description="점수를 매길 라이브(진행 중·예정)와 편성 상품"
    )
    k: int = Field(20, ge=1, le=50, description="반환할 최대 라이브 수")

    @model_validator(mode="after")
    def _unique_live_ids(self) -> "LivePersonalizedRequest":
        ids = [live.live_id for live in self.lives]
        if len(ids) != len(set(ids)):
            raise ValueError("lives에 같은 live_id가 두 번 있다")
        return self


class LivePersonalizedItem(BaseModel):
    live_id: int
    score: float = Field(description="편성 상품 점수 상위 3개의 평균. 참고용 — 순위는 items 순서다")
    matched_product_id: int = Field(description="이 라이브에서 가장 잘 맞는 편성 상품")
    anchor_product_id: int = Field(
        description="추천 근거가 된 신호 상품. matched_product_id와 같으면 그 상품 자체가 편성된 것이다"
    )
    anchor_type: SignalType


class LivePersonalizedResponse(BaseModel):
    strategy: Strategy
    items: list[LivePersonalizedItem]
    signal_coverage: SignalCoverage
    lives_without_embedding: int = Field(
        description="편성 상품에 임베딩이 하나도 없는 라이브 수. strategy가 none이면 세지 않고 0이다"
    )


class CandidateSyncRequest(BaseModel):
    product_ids: Annotated[list[PositiveInt], Field(min_length=1, max_length=200_000)] = Field(
        description="지금 노출 가능한 상품 id 전체. 보내지 않은 상품은 후보에서 빠진다"
    )


class CandidateSyncResponse(BaseModel):
    candidates: int = Field(description="중복을 뺀 후보 수")
    without_embedding: int = Field(description="후보 중 임베딩이 없는 상품 수(백필 필요량)")
