"""라이브 댓글 관리 요청/응답 스키마.

**BE 계약이 바뀌면 이 파일만 고친다.** AI는 판정만 하고 실제 차단/숨김 집행은 BE가 하므로
`action`은 강제가 아니라 권고다(설계 문서 "판정 위임 vs 직접 집행" 참고).

설계: .claude/plans/ai/003-live-comment-moderation-prototype.md
"""

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

# 상품 설명은 근거 문서 한 건으로 들어간다. 문서 길이 상한과 같은 값에서 자른다.
DESCRIPTION_MAX_CHARS = 1000


class Verdict(str, Enum):
    """댓글 판정 결과."""

    normal = "NORMAL"
    abusive = "ABUSIVE"  # 욕설·혐오·인신공격
    spam = "SPAM"  # 도배(rate-limit / 근접중복)
    repeated_question = "REPEATED_QUESTION"  # 같은 질문이 MIN_CLUSTER_SIZE 이상 반복
    timed_out = "TIMED_OUT"  # 반복 위반으로 방송 내 임시 음소거 중(-571 후속, CH025)


class ModerationAction(str, Enum):
    """BE에 권고하는 처리. 집행 주체는 BE(chat_message.is_blocked, CHAT-004)."""

    pass_ = "PASS"
    hide = "HIDE"
    block = "BLOCK"


class ModerateRequest(BaseModel):
    """BE가 메시지를 게시하기 **전에** 보내는 판정 요청."""

    live_id: int = Field(ge=1, description="라이브 방송 id (클러스터링 세션 단위)")
    message_id: int = Field(ge=1, description="BE가 채번한 메시지 id. AI는 에코만 함")
    user_id: int = Field(ge=1, description="작성자 id (스팸 윈도우 키)")
    content: str = Field(min_length=1, max_length=1000, description="댓글 본문")
    sent_at: datetime | None = Field(None, description="작성 시각. 없으면 서버 시각 사용")
    current_product_id: int | None = Field(
        None,
        ge=1,
        description="지금 소개 중인 상품 id(BE `Live.currentProductId`). 없으면 null (CH042 2.3)",
    )


class Scores(BaseModel):
    """판정 근거 점수(디버그/튜닝용. FE는 무시 가능)."""

    abuse: float
    spam: float


class ModerateResponse(BaseModel):
    message_id: int
    verdict: Verdict
    action: ModerationAction
    reason: str  # 어떤 규칙에 걸렸는지(예: rate_limit, abuse_term, question_repeated)
    scores: Scores
    answer_ticket: str | None = None  # 반복질문일 때만. 답변 조회용 키
    mute_remaining_seconds: float | None = None  # TIMED_OUT일 때만. 음소거 잔여 초
    latency_ms: float


class AnswerSource(BaseModel):
    """답변의 근거가 된 FAQ 문서."""

    doc_id: str
    score: float


class FaqAnswer(BaseModel):
    """반복질문에 대해 생성된 답변. 근거가 없으면 애초에 만들어지지 않는다."""

    ticket: str
    live_id: int
    question: str
    cluster_size: int
    answer: str
    grounded: bool
    grounding_score: float
    sources: list[AnswerSource]
    created_at: datetime


class AnswerListResponse(BaseModel):
    live_id: int
    answers: list[FaqAnswer]


class SeedDocumentRequest(BaseModel):
    """STT 없이 반복질문 근거 문서를 채우는 경로(-571, CH024). BE가 상품 편성 시점에 호출한다.

    두 형식을 받는다(CH042 2.15). `content` 또는 `product_id` 중 하나는 있어야 한다.

    - 필드 seed: `product_id`와 상품 필드. 같은 방송·상품으로 다시 오면 덮어쓴다. `content`는 쓰지 않는다.
    - 문장 seed: `content`(BE가 이어 붙인 한 줄 문장)만. BE가 필드 seed로 바꾸기 전의 요청이다.
    """

    content: str | None = Field(None, min_length=1, max_length=1000)
    product_id: int | None = Field(None, ge=1)
    title: str | None = None
    brand: str | None = None
    condition_grade: str | None = None
    material: str | None = None
    measurements: dict[str, float] | None = Field(None, description="부위 → cm")
    price: int | None = Field(None, ge=0)
    sale_type: str | None = Field(None, description="DIRECT_SALE | AUCTION")
    size_label: str | None = None
    color: str | None = None
    defect_summary: str | None = None
    description: str | None = None

    @field_validator("description")
    @classmethod
    def _cut_description(cls, value: str | None) -> str | None:
        return value[:DESCRIPTION_MAX_CHARS] if value else value

    @model_validator(mode="after")
    def _needs_content_or_product(self) -> "SeedDocumentRequest":
        if self.content is None and self.product_id is None:
            raise ValueError("content 또는 product_id 중 하나는 있어야 합니다")
        return self

    def product_fields(self) -> dict[str, Any] | None:
        """필드 seed면 상품 필드(값이 있는 것만), 문장 seed면 `None`."""
        if self.product_id is None:
            return None
        return self.model_dump(exclude={"content"}, exclude_none=True)
