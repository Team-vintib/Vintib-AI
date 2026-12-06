package com.ssafy.backend.recommend.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.verify;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

/** 라이브 추천 30분 갱신(CH005) — 스케줄러 스레드를 잡지 않고 전용 스레드에서 돌린다. */
@ExtendWith(MockitoExtension.class)
class LiveRecommendationRefreshSchedulerTest {

    @Mock
    private LiveRecommendationBatch liveRecommendationBatch;

    private final ExecutorService executor = Executors.newSingleThreadExecutor();

    @AfterEach
    void tearDown() {
        executor.shutdownNow();
    }

    @Test
    void 갱신은_호출한_스레드가_아니라_전용_스레드에서_돈다() throws Exception {
        LiveRecommendationRefreshScheduler scheduler =
                new LiveRecommendationRefreshScheduler(liveRecommendationBatch, executor);
        AtomicReference<Thread> ranOn = new AtomicReference<>();
        CountDownLatch done = new CountDownLatch(1);
        doAnswer(invocation -> {
            ranOn.set(Thread.currentThread());
            done.countDown();
            return null;
        }).when(liveRecommendationBatch).refreshAll();

        scheduler.trigger();

        assertThat(done.await(5, TimeUnit.SECONDS)).isTrue();
        assertThat(ranOn.get()).isNotSameAs(Thread.currentThread());
    }

    @Test
    void 갱신이_예외로_끝나도_다음_주기에_다시_돌_수_있다() throws Exception {
        LiveRecommendationRefreshScheduler scheduler =
                new LiveRecommendationRefreshScheduler(liveRecommendationBatch, executor);
        doThrow(new IllegalStateException("db error")).when(liveRecommendationBatch).refreshAll();

        assertThatCode(scheduler::trigger).doesNotThrowAnyException();
        scheduler.trigger();
        executor.shutdown();

        assertThat(executor.awaitTermination(5, TimeUnit.SECONDS)).isTrue();
        verify(liveRecommendationBatch, org.mockito.Mockito.times(2)).refreshAll();
    }
}
