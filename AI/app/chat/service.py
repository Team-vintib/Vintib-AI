"""라이브 댓글 관리 파이프라인 오케스트레이션.

동기 판정 3단계를 우선순위대로 단락 평가한다: 스팸 → 악성 → 질문 게이트.
반복질문으로 판정되면 티켓만 즉시 돌려주고 **답변 생성은 응답 이후로 미룬다**
(라우터가 `BackgroundTasks`로 실행) — 생성 지연이 채팅을 막지 않게 하려는 것이다.

AI는 판정만 하고 실제 차단/숨김은 BE가 집행한다. 이유는 설계 문서의
"판정 위임 vs 직접 집행" 표 참고 — 1 RTT, 게시 전 판정이라 노출 없음, AI 장애가 격리됨.

**답변 생성은 게이트웨이가 직접 하지 않는다.** `rag_store.fetch_documents()`로 이 방송의 문서
후보를 가져와 `chat_rag` job으로 워커에 넘기고, 검색·그라운딩 판단·생성은 전부 워커가
처리한다(`worker/chat_rag_worker_example.py`, `S15P11A108-444`) — 게이트웨이(`ai` 컨테이너)엔
torch가 없어서다. `Retriever`/`AnswerGenerator`(`app/chat/faq.py`) 인터페이스는 이제 평가
파이프라인(`app/chat/evaluation.py`) 전용이고 이 서비스는 더 이상 참조하지 않는다.

**채팅 에이전트(CH042 1단계)는 이 흐름에 두 가지를 더한다.** 기존 동작은 빼지 않는다.

- 1층(`app/chat/agent.py`): 질문 1건이 상품 카드·정책 문서로 답할 수 있는 항목이면, 묶음 크기와
  상관없이 틀 문장 답을 답변 저장소에 바로 넣는다. 모델을 쓰지 않는다. 1층이 기권하면 아래의
  기존 흐름(묶음 2건 이상 → 워커)이 그대로 돈다. 항목 규칙은 판정 안에서 돌고(문자열 처리뿐),
  seed 문서를 읽는 일은 응답 이후로 미룬다.
- 근거 이탈 검사(`app/chat/grounding.py`): 워커가 만든 답에 근거 문서에 없는 숫자가 있으면 그
  답을 버리고 근거 원문을 답으로 쓴다.

**2단계(CH042 2.2~2.7)에서 더한 것.** BE가 상품 필드를 나눠 보내면(필드 seed) AI가 한 줄 문장을 만들어
seed 문서로 넣고 필드는 카드로 함께 저장한다. 판정 요청에 지금 소개 중인 상품(`current_product_id`)이
오면 1층이 그 상품으로 답하고, 질문 묶음과 2층 후보 문서도 그 상품으로 나눈다. 편성 해제가 오면 그
상품의 문서를 지운다. 이 값들이 오지 않으면 1단계와 똑같이 동작한다.

`get_chat_service()`의 조립부가 **유일한 구현 스왑 지점**이다.

설계: .claude/plans/ai/003-live-comment-moderation-prototype.md,
.claude/plans/ai/009-chat-rag-generator.md, docs/plans/AI/CH042-chat-agent.md
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import lru_cache

from app.chat import grounding, rag_store, registry
from app.chat.agent import Outcome, Tier1Agent, Tier1Answer, ticket_for
from app.chat.agent_card import build_seed_sentence, resolve_product
from app.chat.agent_slots import SlotMatch
from app.chat.agent_tools import AuctionState
from app.chat.answers import AnswerNotFound, AnswerStore, build_answer_store
from app.chat.classifier import AbuseClassifier, build_classifier
from app.chat.decision_log import DecisionLog, DecisionRecord
from app.chat.faq import Cluster, QuestionClusterer, QuestionDetector
from app.chat.schemas import (
    AnswerListResponse,
    AnswerSource,
    FaqAnswer,
    ModerateRequest,
    ModerateResponse,
    ModerationAction,
    Scores,
    SeedDocumentRequest,
    Verdict,
)
from app.chat.spam import SpamDetector, build_state_store
from app.chat.timeout import UserTimeoutTracker
from app.gateway.router import enqueue
from app.shared import be_client

# 라우터가 import하기 쉽도록 재노출(404 매핑용).
__all__ = [
    "ChatModerationService",
    "AnswerNotFound",
    "get_chat_service",
]

logger = logging.getLogger(__name__)


class ChatModerationService:
    """댓글 한 건을 판정하고, 반복질문이면 `chat_rag` job을 큐에 넣는다."""

    def __init__(
        self,
        spam_detector: SpamDetector,
        classifier: AbuseClassifier,
        question_detector: QuestionDetector,
        clusterer: QuestionClusterer,
        answer_store: AnswerStore,
        *,
        timeout_tracker: UserTimeoutTracker | None = None,
        agent: Tier1Agent | None = None,
        decision_log: DecisionLog | None = None,
        grounding_check: bool = registry.GROUNDING_CHECK_ENABLED,
        abuse_threshold: float = registry.ABUSE_THRESHOLD,
        min_cluster_size: int = registry.MIN_CLUSTER_SIZE,
        candidate_limit: int = registry.CHAT_RAG_CANDIDATE_LIMIT,
        answer_cooldown_seconds: float = registry.ANSWER_COOLDOWN_SECONDS,
        job_ttl_seconds: float = registry.CHAT_RAG_JOB_TTL_SECONDS,
        pending_timeout_seconds: float = registry.CHAT_RAG_PENDING_TIMEOUT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._spam = spam_detector
        self._decision_log = decision_log
        self._classifier = classifier
        self._questions = question_detector
        self._clusterer = clusterer
        self._answers = answer_store
        self._timeouts = timeout_tracker or UserTimeoutTracker()
        # 채팅 에이전트 1층. 없으면(None) 1층 없이 CH042 이전과 똑같이 동작한다.
        self._agent = agent
        self._grounding_check = grounding_check
        self._abuse_threshold = abuse_threshold
        self._min_cluster_size = min_cluster_size
        self._candidate_limit = candidate_limit
        self._answer_cooldown_seconds = answer_cooldown_seconds
        self._job_ttl_seconds = job_ttl_seconds
        self._pending_timeout_seconds = pending_timeout_seconds
        self._clock = clock
        # 이미 워커에 보내 결과를 기다리는 중인 티켓 → (방송 id, 접수 시각). 프로세스 인메모리라
        # 다중 게이트웨이 환경에서는 안 맞는다 — InMemoryAnswerStore와 같은 한계(S15P11A108-188).
        # 접수 시각을 두는 이유: 워커가 꺼져 있으면 만료·실패 통지가 오지 않아, 시간으로 풀지
        # 않으면 그 질문 묶음이 영영 다시 접수되지 않는다(CH037 1-B).
        self._pending: dict[str, tuple[int, float]] = {}

    # -- 동기 판정 --------------------------------------------------------
    def moderate(
        self, request: ModerateRequest
    ) -> tuple[ModerateResponse, Callable[[], None] | None]:
        """판정 결과와, 있으면 지연 실행할 작업을 함께 돌려준다."""
        started = time.perf_counter()
        moment = request.sent_at.timestamp() if request.sent_at else time.time()

        timeout_status = self._timeouts.status(request.live_id, request.user_id, now=moment)
        if timeout_status.muted:
            return (
                self._response(
                    request,
                    Verdict.timed_out,
                    ModerationAction.block,
                    "user_timed_out",
                    abuse=0.0,
                    spam_score=0.0,
                    started=started,
                    mute_remaining_seconds=timeout_status.remaining_seconds,
                ),
                None,
            )

        spam = self._spam.check(request.user_id, request.content, now=moment)
        if spam.is_spam:
            self._timeouts.record_violation(request.live_id, request.user_id, now=moment)
            return (
                self._response(
                    request,
                    Verdict.spam,
                    ModerationAction.hide,
                    spam.reason,
                    abuse=0.0,
                    spam_score=spam.score,
                    started=started,
                ),
                None,
            )

        abuse = self._classifier.score(request.content)
        if abuse.score >= self._abuse_threshold:
            self._timeouts.record_violation(request.live_id, request.user_id, now=moment)
            return (
                self._response(
                    request,
                    Verdict.abusive,
                    ModerationAction.block,
                    f"abuse:{abuse.label}",
                    abuse=abuse.score,
                    spam_score=spam.score,
                    started=started,
                ),
                None,
            )

        # 1층 항목 규칙. 문자열 처리뿐이라 판정 안에서 돈다. 실제 답변(seed 문서 읽기)은 응답 뒤로 미룬다.
        slot_match = None
        if self._agent is not None:
            self._agent.note_current_product(request.live_id, request.current_product_id)
            slot_match = self._agent.classify(request.content)

        enqueue_job: Callable[[], None] | None = None
        verdict, reason, ticket = Verdict.normal, "clean", None
        if self._questions.is_question(request.content):
            cluster = self._clusterer.add(
                request.live_id, request.content, product_id=request.current_product_id
            )
            if cluster.size >= self._min_cluster_size:
                enqueue_job = self._make_enqueue_job(cluster)
                verdict, reason, ticket = (
                    Verdict.repeated_question,
                    "question_repeated",
                    cluster.ticket,
                )
            # 처음 나온 질문은 아직 "반복"이 아니다 — 통과시키고 클러스터만 열어 둔다.

        deferred = enqueue_job
        if slot_match is not None:
            # 1층이 답하면 워커로 보내지 않는다. 기권하면 위에서 정한 기존 흐름이 그대로 돈다.
            deferred = self._make_agent_job(
                request.live_id,
                request.content,
                slot_match,
                current_product_id=request.current_product_id,
                message_id=request.message_id,
                fallback=enqueue_job,
            )

        return (
            self._response(
                request,
                verdict,
                ModerationAction.pass_,
                reason,
                abuse=abuse.score,
                spam_score=spam.score,
                started=started,
                ticket=ticket,
            ),
            deferred,
        )

    def _response(
        self,
        request: ModerateRequest,
        verdict: Verdict,
        action: ModerationAction,
        reason: str,
        *,
        abuse: float,
        spam_score: float,
        started: float,
        ticket: str | None = None,
        mute_remaining_seconds: float | None = None,
    ) -> ModerateResponse:
        return ModerateResponse(
            message_id=request.message_id,
            verdict=verdict,
            action=action,
            reason=reason,
            scores=Scores(abuse=round(abuse, 4), spam=round(spam_score, 4)),
            answer_ticket=ticket,
            mute_remaining_seconds=mute_remaining_seconds,
            latency_ms=round((time.perf_counter() - started) * 1000, 3),
        )

    # -- 채팅 에이전트 1층(CH042) --------------------------------------------
    def _make_agent_job(
        self,
        live_id: int,
        question: str,
        match: SlotMatch,
        *,
        current_product_id: int | None = None,
        message_id: int | None = None,
        fallback: Callable[[], None] | None,
    ) -> Callable[[], None]:
        def job() -> None:
            answered = self._try_agent_answer(
                live_id,
                question,
                match,
                current_product_id=current_product_id,
                message_id=message_id,
            )
            if not answered and fallback is not None:
                fallback()

        return job

    def _try_agent_answer(
        self,
        live_id: int,
        question: str,
        match: SlotMatch,
        *,
        current_product_id: int | None = None,
        message_id: int | None = None,
    ) -> bool:
        """1층 답변을 시도한다. 이 질문을 1층이 맡았으면(답했거나 방금 같은 답을 냈으면) `True`.

        `False`면 기권이다 — 호출부가 기존 흐름(워커)으로 넘긴다. seed 문서를 읽다가 실패해도
        기권으로 본다. 1층은 더하기만 하는 층이라 실패가 기존 동작을 막으면 안 된다.
        """
        assert self._agent is not None
        try:
            outcome, found = self._agent.answer(
                live_id, question, match, current_product_id=current_product_id
            )
        except Exception:  # noqa: BLE001 — DB 장애 등. 기권하고 기존 흐름으로 넘긴다
            logger.exception("채팅 에이전트 1층 답변 실패(live_id=%s) — 기권", live_id)
            return False
        self._record_decision(
            live_id, message_id, question, match, current_product_id, outcome, found
        )
        if outcome is Outcome.abstained or found is None:
            return outcome is Outcome.suppressed

        source_id = found.source_id
        self._answers.save(
            FaqAnswer(
                ticket=ticket_for(live_id, found.key),
                live_id=live_id,
                question=question,
                cluster_size=1,
                answer=found.answer,
                grounded=True,
                grounding_score=1.0,
                sources=[AnswerSource(doc_id=source_id, score=1.0)],
                created_at=datetime.now(UTC),
            )
        )
        return True

    def _record_decision(
        self,
        live_id: int,
        message_id: int | None,
        question: str,
        match: SlotMatch,
        current_product_id: int | None,
        outcome: Outcome,
        found: Tier1Answer | None,
    ) -> None:
        """판정 1건을 기록 큐에 넣는다(CH042 2.18.1). 실패해도 판정에는 영향이 없다."""
        if self._decision_log is None or self._agent is None:
            return
        try:
            context = self._agent.decision_context(live_id, question)
            self._decision_log.record(
                DecisionRecord(
                    live_id=live_id,
                    message_id=message_id,
                    content=question,
                    slot=match.slot,
                    detail="defect" if match.asks_defect else None,
                    current_product_id=current_product_id,
                    product_count=context.product_count,
                    seconds_since_switch=context.seconds_since_switch,
                    named_product_id=context.named_product_id,
                    outcome=outcome.value,
                    answered_product_id=found.product_id if found is not None else None,
                    source_id=found.source_id if found is not None else None,
                    products=context.products or None,
                )
            )
        except Exception:  # noqa: BLE001 — 기록은 보조 기능이다
            logger.warning("판정 기록 실패(live_id=%s)", live_id, exc_info=True)

    # -- 답변 생성: chat_rag job 큐 -----------------------------------------
    def _make_enqueue_job(self, cluster: Cluster) -> Callable[[], None]:
        def job() -> None:
            self._try_enqueue_chat_rag(cluster)

        return job

    def _try_enqueue_chat_rag(self, cluster: Cluster) -> None:
        """이미 최근에 답변됐거나 이미 워커에 보낸 티켓이면 건너뛰고, 아니면 job을 큐에 넣는다.

        실제 검색·그라운딩 판단·생성은 워커가 한다(`worker/chat_rag_worker_example.py`) —
        여기선 이 방송의 후보 문서를 모아 job payload에 실어 보내기만 한다.
        """
        try:
            existing = self._answers.get(cluster.ticket)
        except AnswerNotFound:
            pass
        else:
            # 쿨다운 안에 있으면 재생성하지 않는다. 지났으면(방송이 길어져 나중에 들어온
            # 시청자가 예전 답변을 못 봤을 수 있다) 그냥 통과시켜 아래에서 다시 enqueue한다.
            age = (datetime.now(UTC) - existing.created_at).total_seconds()
            if age < self._answer_cooldown_seconds:
                return

        pending = self._pending.get(cluster.ticket)
        if pending is not None:
            # 워커 처리가 poll 주기(수 초)만큼 걸리는 동안 같은 클러스터에 메시지가 더 들어와도
            # moderate()는 매번 cluster.size >= min_cluster_size를 다시 통과시킨다 — 이 가드가
            # 없으면 같은 질문에 대해 워커로 중복 job이 계속 쌓인다. 단, 대기가 너무 길면
            # 결과가 오지 않는 것으로 보고 다시 접수한다.
            if self._clock() - pending[1] < self._pending_timeout_seconds:
                return
            del self._pending[cluster.ticket]

        docs = self._candidate_documents(cluster)
        if not docs:
            # 아직 이 방송에 대한 근거 문서(STT 전사문)가 하나도 없다 — 침묵.
            return

        self._pending[cluster.ticket] = (cluster.live_id, self._clock())
        enqueue(
            "chat_rag",
            {
                "ticket": cluster.ticket,
                "live_id": cluster.live_id,
                "question": cluster.canonical,
                "cluster_size": cluster.size,
                "docs": [{"id": d.id, "content": d.content} for d in docs],
            },
            ttl_seconds=self._job_ttl_seconds,
        )

    def _candidate_documents(self, cluster: Cluster) -> list[rag_store.RagDocument]:
        """워커에 실을 후보 문서. 질문의 상품이 가려지면 그 상품 문서와 상품 없는 문서(전사문)만 싣는다.

        상품은 묶음의 소개 중 상품, 없으면 1층과 같은 규칙(이름, 편성 상품 1건)으로 가린다(CH042 2.7).
        가려지지 않으면 지금처럼 방송 전체 문서를 싣는다.
        """
        docs = rag_store.fetch_documents(cluster.live_id, limit=self._candidate_limit)
        product_id = cluster.product_id
        if product_id is None and self._agent is not None:
            try:
                card = resolve_product(cluster.canonical, self._agent.cards_for(cluster.live_id))
            except Exception:  # noqa: BLE001 — 카드를 못 읽으면 좁히지 않는다
                logger.exception("후보 문서 상품 좁히기 실패(live_id=%s)", cluster.live_id)
                card = None
            product_id = card.product_id if card is not None else None
        if product_id is None:
            return docs
        return [d for d in docs if d.product_id is None or d.product_id == product_id]

    def check_generated_answer(
        self, answer: str, sources: list[dict], docs: list[dict]
    ) -> str | None:
        """워커가 만든 답의 근거 이탈 검사(CH042 1.5). 쓸 답을 돌려주고, 버려야 하면 `None`.

        `sources`는 워커 결과의 출처(`doc_id`), `docs`는 그 job에 실어 보낸 후보 문서다. 근거
        원문은 DB에서 다시 읽지 않고 job에 실린 문서에서 찾는다 — 워커가 본 것과 같은 글이다.

        - 답의 숫자가 전부 근거에 있으면 답을 그대로 쓴다. 숫자가 없는 답도 그대로 쓴다.
        - 근거에 없는 숫자가 있으면 답을 버리고 첫 출처 문서의 원문을 답으로 쓴다.
        - 출처 문서를 찾을 수 없는데 답에 숫자가 있으면 확인할 수 없으므로 버린다.
        """
        if not self._grounding_check:
            return answer
        by_id = {str(doc.get("id")): doc.get("content") or "" for doc in docs}
        evidence = [by_id[str(s.get("doc_id"))] for s in sources if str(s.get("doc_id")) in by_id]
        if not evidence:
            return answer if not grounding.extract_numbers(answer) else None
        if grounding.is_grounded(answer, " ".join(evidence)):
            return answer
        logger.info("근거에 없는 숫자가 있는 답변을 근거 원문으로 대체함")
        return evidence[0]

    def save_generated_answer(self, answer: FaqAnswer) -> None:
        """`chat_rag` job 결과가 근거 있음(`grounded`)일 때 게이트웨이가 호출한다."""
        self._answers.save(answer)
        self.release_pending(answer.ticket)

    def mark_chat_rag_ungrounded(self, ticket: str) -> None:
        """`chat_rag` job 결과가 근거 부족(`grounded=false`)일 때 대기 상태만 해제한다."""
        self.release_pending(ticket)

    def release_pending(self, ticket: str) -> None:
        """대기를 푼다. 결과 수신 외에, job이 만료되거나 최종 실패했을 때 게이트웨이가 부른다."""
        self._pending.pop(ticket, None)

    # -- 근거 문서 seed(-571, CH024) ----------------------------------------
    def seed_document(self, live_id: int, request: SeedDocumentRequest | str) -> None:
        """STT 없이 반복질문 근거 문서를 채운다 — BE가 상품 편성 시점에 호출한다.

        필드 seed(`product_id` 있음)면 AI가 BE 형식의 한 줄 문장을 만들어 seed 문서로 넣고, 받은
        필드는 카드로 함께 저장한다. 같은 상품의 옛 문서는 지운다. 문장 seed면 지금처럼 문장을 넣는다.

        STT 워커와 달리 임베딩을 미리 계산하지 않는다(게이트웨이엔 torch가 없다) — `chat_rag`
        워커가 어차피 검색 시점에 `doc["content"]`를 직접 재임베딩하므로 지금 당장은 필요
        없다(`rag_store.py` 모듈 docstring 참고).
        """
        if isinstance(request, str):
            request = SeedDocumentRequest(content=request)
        fields = request.product_fields()
        if fields is not None:
            rag_store.replace_product_documents(
                live_id,
                int(fields["product_id"]),
                build_seed_sentence(fields),
                fields,
                description=fields.get("description"),
            )
        else:
            rag_store.save_document(live_id, source_type="seed", content=request.content or "")
        if self._agent is not None:
            self._agent.invalidate_cards(live_id)  # 새 상품이 다음 질문부터 1층 카드에 잡히게

    def remove_product(self, live_id: int, product_id: int) -> int:
        """편성 해제된 상품의 문서(카드 포함)를 지운다 — BE가 해제·상품 삭제 때 호출한다."""
        removed = rag_store.delete_product_documents(live_id, product_id)
        if self._agent is not None:
            self._agent.invalidate_cards(live_id)
        return removed

    def clear_documents(self, live_id: int) -> int:
        """방송 종료 시 근거 문서를 전부 지운다(CH026 후속) — BE `LiveCleanupHook`이 호출한다.

        같은 호출에서 그 방송의 인메모리 상태(클러스터·답변·대기 티켓·음소거)도 비운다
        (CH037 1-C). 그대로 두면 프로세스가 살아 있는 동안 끝난 방송의 상태가 계속 쌓인다.
        인메모리 정리는 실패할 일이 없으므로 DB 삭제보다 먼저 한다.
        """
        self.clear_live_state(live_id)
        return rag_store.delete_for_live(live_id)

    def clear_live_state(self, live_id: int) -> None:
        """방송 하나의 인메모리 상태를 비우고, 도배 이력의 빈 사용자 키를 걷어 낸다."""
        self._clusterer.clear_live(live_id)
        self._answers.clear_live(live_id)
        self._timeouts.clear_live(live_id)
        if self._agent is not None:
            self._agent.clear_live(live_id)
        for ticket in [t for t, (lid, _) in self._pending.items() if lid == live_id]:
            del self._pending[ticket]
        self._spam.prune()

    # -- 답변 조회 --------------------------------------------------------
    def list_answers(self, live_id: int, since: datetime | None = None) -> AnswerListResponse:
        return AnswerListResponse(
            live_id=live_id,
            answers=self._answers.list_for_live(live_id, since),
        )

    def get_answer(self, ticket: str) -> FaqAnswer:
        """없으면 `AnswerNotFound` — 미생성이거나 근거 부족으로 생성되지 않은 경우."""
        return self._answers.get(ticket)


def _load_seed_documents(live_id: int) -> list[tuple[int, str, dict | None]]:
    docs = rag_store.fetch_seed_documents(live_id, limit=registry.AGENT_SEED_LIMIT)
    return [(doc.id, doc.content, doc.card) for doc in docs]


def _load_current_auction(live_id: int) -> AuctionState | None:
    found = be_client.fetch_current_auction(live_id, timeout=registry.AGENT_AUCTION_TIMEOUT_SECONDS)
    if found is None:
        return None
    return AuctionState(
        auction_id=found.auction_id,
        product_id=found.product_id,
        status=found.status,
        start_price=found.start_price,
        bid_unit=found.bid_unit,
    )


def build_tier1_agent() -> Tier1Agent:
    """운영 설정의 채팅 에이전트 1층. seed 문서는 RAG 저장소에서, 경매는 BE에서 읽는다."""
    return Tier1Agent(
        _load_seed_documents,
        cooldown_seconds=registry.AGENT_ANSWER_COOLDOWN_SECONDS,
        max_per_minute=registry.AGENT_MAX_ANSWERS_PER_MINUTE,
        card_cache_seconds=registry.AGENT_CARD_CACHE_SECONDS,
        load_auction=_load_current_auction if registry.AGENT_AUCTION_ENABLED else None,
        defect_enabled=registry.AGENT_DEFECT_ANSWER_ENABLED,
        require_name=registry.AGENT_MULTI_PRODUCT_REQUIRE_NAME,
        switch_grace_seconds=registry.AGENT_PRODUCT_SWITCH_GRACE_SECONDS,
    )


def build_decision_log() -> DecisionLog | None:
    """운영 설정의 판정 기록기(CH042 2.18.1). 꺼져 있으면 `None`. 쓰는 스레드를 바로 띄운다."""
    if not registry.AGENT_DECISION_LOG_ENABLED:
        return None
    log = DecisionLog(
        queue_size=registry.AGENT_DECISION_LOG_QUEUE_SIZE,
        retention_days=registry.AGENT_DECISION_LOG_RETENTION_DAYS,
    )
    log.start()
    return log


@lru_cache
def get_chat_service() -> ChatModerationService:
    """FastAPI 의존성 주입용 서비스 프로바이더(싱글턴).

    **여기가 유일한 스왑 지점이다.** `app/gateway/router.py`의 `chat_rag` 결과 처리도 이
    싱글턴을 재사용해 같은 `AnswerStore`/`_pending` 상태에 접근한다(같은 프로세스 안이라
    `lru_cache`로 보장됨 — 다중 게이트웨이 환경에서는 안 맞는 한계는 위 `_pending` 주석과 동일).
    """
    return ChatModerationService(
        spam_detector=SpamDetector(build_state_store()),
        classifier=build_classifier(),
        question_detector=QuestionDetector(),
        clusterer=QuestionClusterer(
            similarity_threshold=registry.embedder_config()["cluster_similarity"]
        ),
        answer_store=build_answer_store(),
        agent=build_tier1_agent() if registry.AGENT_TIER1_ENABLED else None,
        decision_log=build_decision_log() if registry.AGENT_TIER1_ENABLED else None,
    )
