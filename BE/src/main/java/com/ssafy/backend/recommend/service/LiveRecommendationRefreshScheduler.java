package com.ssafy.backend.recommend.service;

import jakarta.annotation.PreDestroy;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/**
 * 개인화 라이브 추천 캐시의 30분 주기 갱신(CH005). 예약 없이 시작하는 즉시 라이브는 야간 배치만으로는
 * 점수가 붙지 않아 낮에도 돌린다.
 *
 * <p><b>스케줄러 스레드에서 직접 돌리지 않는다.</b> {@code @Scheduled} 작업은 스레드 하나를 나눠 쓰고,
 * 거기서 경매 마감 스캐너가 1초마다 돈다. 회원 수만큼 AI를 부르는 이 잡이 그 스레드를 잡으면 낮 시간에
 * 경매 마감·라이브 자동 시작이 밀린다. 그래서 여기서는 전용 스레드에 넘기기만 하고 바로 돌아온다.
 * 실행이 겹치는 경우는 {@link LiveRecommendationBatch}가 건너뛴다.
 */
@Slf4j
@Component
public class LiveRecommendationRefreshScheduler {

    private static final long INTERVAL_MS = 30 * 60_000L;
    /** 기동 직후에는 AI가 아직 안 떠 있을 수 있어 조금 기다렸다가 첫 실행을 한다. */
    private static final long INITIAL_DELAY_MS = 5 * 60_000L;

    private final LiveRecommendationBatch liveRecommendationBatch;
    private final ExecutorService executor;

    @Autowired
    public LiveRecommendationRefreshScheduler(LiveRecommendationBatch liveRecommendationBatch) {
        this(liveRecommendationBatch, Executors.newSingleThreadExecutor(runnable -> {
            Thread thread = new Thread(runnable, "live-recommend-refresh");
            thread.setDaemon(true);
            return thread;
        }));
    }

    LiveRecommendationRefreshScheduler(LiveRecommendationBatch liveRecommendationBatch, ExecutorService executor) {
        this.liveRecommendationBatch = liveRecommendationBatch;
        this.executor = executor;
    }

    @Scheduled(fixedDelay = INTERVAL_MS, initialDelay = INITIAL_DELAY_MS)
    public void trigger() {
        executor.execute(this::refresh);
    }

    private void refresh() {
        try {
            liveRecommendationBatch.refreshAll();
        } catch (Exception e) {
            log.error("라이브 추천 캐시 30분 갱신 실패 - 다음 주기에 재시도한다", e);
        }
    }

    @PreDestroy
    void shutdown() {
        executor.shutdownNow();
    }
}
