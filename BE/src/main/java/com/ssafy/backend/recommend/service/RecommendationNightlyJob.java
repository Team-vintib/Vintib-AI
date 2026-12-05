package com.ssafy.backend.recommend.service;

import com.ssafy.backend.product.service.SimilarProductCacheScheduler;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/**
 * 추천 야간 배치(CH004). 03:00 cron을 여기 하나로 모아 순서를 보장한다.
 *
 * <ol>
 *   <li>추천 후보 동기화 — 이게 먼저여야 뒤 두 단계가 AI에서 팔린 상품을 거른 결과를 받는다.</li>
 *   <li>유사 상품 캐시(CH034)</li>
 *   <li>개인화 추천 캐시</li>
 *   <li>개인화 라이브 추천 캐시(CH005) — 앞 단계와 순서 관계가 없어 맨 뒤에 둔다. 낮에는
 *       {@link LiveRecommendationRefreshScheduler}가 30분마다 따로 돌린다.</li>
 * </ol>
 *
 * <p>앞 단계가 실패해도 다음 단계는 돈다 — 후보 동기화가 실패하면 AI가 어제 후보로 계산할 뿐이고,
 * 서빙 경로가 판매상태를 다시 거른다. 다중 인스턴스 잠금은 없다(backend 1대 전제).
 *
 * <p>다른 스케줄러(전부 {@code fixedDelay} 폴링)와 달리 {@code cron}을 쓴다 — 트래픽이 적은
 * 새벽에 몰아서 도는 배치라 시각 지정이 필요하다.
 */
@Slf4j
@Component
@RequiredArgsConstructor
public class RecommendationNightlyJob {

    private final RecommendCandidateSyncService candidateSyncService;
    private final SimilarProductCacheScheduler similarProductCacheScheduler;
    private final PersonalizedRecommendationBatch personalizedRecommendationBatch;
    private final LiveRecommendationBatch liveRecommendationBatch;

    /** 매일 새벽 3시 1회. */
    @Scheduled(cron = "0 0 3 * * *")
    public void run() {
        runStep("추천 후보 동기화", candidateSyncService::sync);
        runStep("유사 상품 캐시", similarProductCacheScheduler::refreshAll);
        runStep("개인화 추천 캐시", personalizedRecommendationBatch::refreshAll);
        runStep("개인화 라이브 추천 캐시", liveRecommendationBatch::refreshAll);
    }

    private void runStep(String name, Runnable step) {
        try {
            step.run();
        } catch (Exception e) {
            log.error("추천 야간 배치 - {} 단계 실패, 다음 단계로 진행", name, e);
        }
    }
}
