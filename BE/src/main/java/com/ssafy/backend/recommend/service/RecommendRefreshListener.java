package com.ssafy.backend.recommend.service;

import com.ssafy.backend.recommend.event.RecommendSignalChangedEvent;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Component;
import org.springframework.transaction.event.TransactionPhase;
import org.springframework.transaction.event.TransactionalEventListener;

/**
 * 추천 신호가 바뀐 행동이 커밋되면 그 회원의 추천 캐시 갱신을 예약한다(CH006 1절).
 *
 * <p><b>여기서는 예약만 한다.</b> 입찰 요청 스레드와 경매 마감 스캐너({@code @Scheduled}) 스레드에서도
 * 불리므로 AI·DB를 건드리지 않는다. 계산은 {@link RecommendRefreshScheduler}의 전용 스레드가 한다.
 *
 * <p><b>예외를 밖으로 내보내지 않는다.</b> 커밋 후 리스너의 예외는 커밋한 호출자에게 전파된다 — 행동은
 * 이미 커밋됐는데 요청이 500으로 끝나거나 경매 마감 뒤처리가 끊길 수 있다. 예약을 놓친 회원은 다음
 * 배치가 계산한다.
 */
@Slf4j
@Component
@RequiredArgsConstructor
public class RecommendRefreshListener {

    private final RecommendRefreshScheduler refreshScheduler;

    @TransactionalEventListener(phase = TransactionPhase.AFTER_COMMIT, fallbackExecution = true)
    public void onSignalChanged(RecommendSignalChangedEvent event) {
        try {
            refreshScheduler.request(event.memberId());
        } catch (RuntimeException e) {
            log.warn("회원 {} 추천 캐시 갱신 예약 실패 - 다음 배치가 계산한다", event.memberId(), e);
        }
    }
}
