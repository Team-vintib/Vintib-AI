package com.ssafy.backend.recommend.service;

import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.inOrder;

import com.ssafy.backend.product.service.SimilarProductCacheScheduler;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.InOrder;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.web.client.ResourceAccessException;

/** 추천 야간 배치(CH004, 047 4절) — 실행 순서와 단계별 실패 격리. */
@ExtendWith(MockitoExtension.class)
class RecommendationNightlyJobTest {

    @Mock
    private RecommendCandidateSyncService candidateSyncService;

    @Mock
    private SimilarProductCacheScheduler similarProductCacheScheduler;

    @Mock
    private PersonalizedRecommendationBatch personalizedRecommendationBatch;

    @Mock
    private LiveRecommendationBatch liveRecommendationBatch;

    @Test
    void 후보_동기화가_실패해도_유사_상품과_개인화가_순서대로_돈다() {
        RecommendationNightlyJob job = new RecommendationNightlyJob(
                candidateSyncService, similarProductCacheScheduler, personalizedRecommendationBatch,
                liveRecommendationBatch);
        doThrow(new ResourceAccessException("AI down")).when(candidateSyncService).sync();

        job.run();

        InOrder order = inOrder(candidateSyncService, similarProductCacheScheduler, personalizedRecommendationBatch);
        order.verify(candidateSyncService).sync();
        order.verify(similarProductCacheScheduler).refreshAll();
        order.verify(personalizedRecommendationBatch).refreshAll();
    }

    @Test
    void 유사_상품_단계가_실패해도_개인화는_돈다() {
        RecommendationNightlyJob job = new RecommendationNightlyJob(
                candidateSyncService, similarProductCacheScheduler, personalizedRecommendationBatch,
                liveRecommendationBatch);
        doThrow(new IllegalStateException("db error")).when(similarProductCacheScheduler).refreshAll();

        job.run();

        InOrder order = inOrder(similarProductCacheScheduler, personalizedRecommendationBatch);
        order.verify(similarProductCacheScheduler).refreshAll();
        order.verify(personalizedRecommendationBatch).refreshAll();
    }

    @Test
    void 개인화_단계가_실패해도_라이브_추천은_마지막에_돈다() {
        RecommendationNightlyJob job = new RecommendationNightlyJob(
                candidateSyncService, similarProductCacheScheduler, personalizedRecommendationBatch,
                liveRecommendationBatch);
        doThrow(new IllegalStateException("db error")).when(personalizedRecommendationBatch).refreshAll();

        job.run();

        InOrder order = inOrder(personalizedRecommendationBatch, liveRecommendationBatch);
        order.verify(personalizedRecommendationBatch).refreshAll();
        order.verify(liveRecommendationBatch).refreshAll();
    }
}
