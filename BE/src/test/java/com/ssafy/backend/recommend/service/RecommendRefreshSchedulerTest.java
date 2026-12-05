package com.ssafy.backend.recommend.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.BDDMockito.given;
import static org.mockito.BDDMockito.willAnswer;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.timeout;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;

import com.ssafy.backend.recommend.service.LiveRecommendationCacheService.LiveLineup;
import com.ssafy.backend.recommend.service.PersonalizedRecommendationCacheService.RefreshOutcome;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

/**
 * 행동 직후 추천 캐시 갱신(CH006) — 묶기, 실행 순서, 실패 격리, 배치와의 잠금, 대기 상한.
 *
 * <p>대부분은 예약된 작업을 붙잡아 두었다가 테스트가 직접 실행한다(시간에 기대지 않는다). 마지막 테스트만
 * 실제 스레드 풀로 "요청이 바로 돌아온다"와 "같은 회원을 겹쳐 계산하지 않는다"를 본다.
 */
@ExtendWith(MockitoExtension.class)
class RecommendRefreshSchedulerTest {

    private static final long MEMBER_ID = 1L;
    private static final List<LiveLineup> LINEUPS = List.of(new LiveLineup(100L, 10L, List.of(33L)));

    @Mock
    private PersonalizedRecommendationCacheService productCacheService;

    @Mock
    private LiveRecommendationCacheService liveCacheService;

    @Mock
    private ScheduledExecutorService executor;

    private final RecommendMemberLock memberLock = new RecommendMemberLock();
    private final List<Runnable> scheduledTasks = new ArrayList<>();
    private final List<Long> scheduledDelaysMs = new ArrayList<>();

    private RecommendRefreshScheduler scheduler;

    @BeforeEach
    void setUp() {
        lenient().when(executor.schedule(any(Runnable.class), anyLong(), eq(TimeUnit.MILLISECONDS)))
                .thenAnswer(invocation -> {
                    scheduledTasks.add(invocation.getArgument(0));
                    scheduledDelaysMs.add(invocation.getArgument(1));
                    return null;
                });
        scheduler = new RecommendRefreshScheduler(
                productCacheService, liveCacheService, memberLock, executor, RecommendRefreshScheduler.WINDOW);
    }

    private void runScheduled(int index) {
        scheduledTasks.get(index).run();
    }

    @Test
    void 요청은_계산하지_않고_30초_뒤_실행만_예약한다() {
        scheduler.request(MEMBER_ID);

        assertThat(scheduledTasks).hasSize(1);
        assertThat(scheduledDelaysMs).containsExactly(30_000L);
        verifyNoInteractions(productCacheService, liveCacheService);
    }

    @Test
    void 같은_회원의_요청이_창_안에_여러_번_와도_한_번만_예약하고_한_번만_계산한다() {
        given(liveCacheService.loadLineups(any())).willReturn(LINEUPS);

        scheduler.request(MEMBER_ID);
        scheduler.request(MEMBER_ID);
        scheduler.request(MEMBER_ID);
        assertThat(scheduledTasks).hasSize(1);

        runScheduled(0);

        verify(productCacheService).refresh(eq(MEMBER_ID), any());
        verify(liveCacheService).refresh(eq(MEMBER_ID), eq(LINEUPS), any());
        assertThat(scheduler.pendingCount()).isZero();
    }

    @Test
    void 다른_회원은_각자_예약하고_자기_캐시만_계산한다() {
        given(liveCacheService.loadLineups(any())).willReturn(LINEUPS);

        scheduler.request(1L);
        scheduler.request(2L);
        assertThat(scheduledTasks).hasSize(2);

        runScheduled(1);

        verify(productCacheService).refresh(eq(2L), any());
        verify(productCacheService, never()).refresh(eq(1L), any());
        verify(liveCacheService).refresh(eq(2L), eq(LINEUPS), any());
    }

    @Test
    void 계산이_시작된_뒤_온_요청은_흡수되지_않고_한_창_뒤로_새로_예약된다() {
        // 실행이 신호를 이미 읽은 뒤의 행동일 수 있어 다시 계산해야 한다.
        given(liveCacheService.loadLineups(any())).willReturn(LINEUPS);
        given(productCacheService.refresh(eq(MEMBER_ID), any())).willAnswer(invocation -> {
            scheduler.request(MEMBER_ID);
            return RefreshOutcome.SUCCESS;
        });

        scheduler.request(MEMBER_ID);
        runScheduled(0);

        assertThat(scheduledTasks).hasSize(2);
        assertThat(scheduler.pendingCount()).isEqualTo(1);
    }

    @Test
    void 추천_대상_라이브가_없으면_라이브_추천은_AI를_부르지_않고_기존_캐시를_둔다() {
        given(liveCacheService.loadLineups(any())).willReturn(List.of());

        scheduler.request(MEMBER_ID);
        runScheduled(0);

        verify(productCacheService).refresh(eq(MEMBER_ID), any());
        verify(liveCacheService, never()).refresh(anyLong(), anyList(), any());
    }

    @Test
    void 상품_추천_갱신이_예외로_끝나도_라이브_추천은_갱신하고_잠금을_푼다() {
        given(productCacheService.refresh(eq(MEMBER_ID), any())).willThrow(new IllegalStateException("db down"));
        given(liveCacheService.loadLineups(any())).willReturn(LINEUPS);

        scheduler.request(MEMBER_ID);
        assertThatCode(() -> runScheduled(0)).doesNotThrowAnyException();

        verify(liveCacheService).refresh(eq(MEMBER_ID), eq(LINEUPS), any());
        assertThat(memberLock.tryLock(MEMBER_ID)).isTrue();
    }

    @Test
    void 라이브_추천_갱신이_예외로_끝나도_밖으로_내보내지_않고_잠금을_푼다() {
        given(liveCacheService.loadLineups(any())).willReturn(LINEUPS);
        given(liveCacheService.refresh(eq(MEMBER_ID), eq(LINEUPS), any()))
                .willThrow(new IllegalStateException("db down"));

        scheduler.request(MEMBER_ID);
        assertThatCode(() -> runScheduled(0)).doesNotThrowAnyException();

        verify(productCacheService).refresh(eq(MEMBER_ID), any());
        assertThat(memberLock.tryLock(MEMBER_ID)).isTrue();
    }

    @Test
    void 라이브_대상_조회가_예외로_끝나도_상품_추천_결과는_남고_잠금을_푼다() {
        given(liveCacheService.loadLineups(any())).willThrow(new IllegalStateException("db down"));

        scheduler.request(MEMBER_ID);
        assertThatCode(() -> runScheduled(0)).doesNotThrowAnyException();

        verify(productCacheService).refresh(eq(MEMBER_ID), any());
        verify(liveCacheService, never()).refresh(anyLong(), anyList(), any());
        assertThat(memberLock.tryLock(MEMBER_ID)).isTrue();
    }

    @Test
    void 배치가_같은_회원을_교체_중이면_계산하지_않고_한_창_뒤로_다시_예약한다() {
        given(liveCacheService.loadLineups(any())).willReturn(LINEUPS);
        memberLock.tryLock(MEMBER_ID); // 배치가 이 회원을 교체하고 있다.

        scheduler.request(MEMBER_ID);
        runScheduled(0);

        verifyNoInteractions(productCacheService, liveCacheService);
        assertThat(scheduledTasks).hasSize(2);
        assertThat(scheduledDelaysMs.get(1)).isEqualTo(30_000L);

        memberLock.unlock(MEMBER_ID); // 배치가 끝났다.
        runScheduled(1);

        verify(productCacheService).refresh(eq(MEMBER_ID), any());
        verify(liveCacheService).refresh(eq(MEMBER_ID), eq(LINEUPS), any());
    }

    @Test
    void 대기열이_가득_차면_새_회원은_버리고_이미_예약된_회원의_요청은_그대로_흡수한다() {
        for (long memberId = 1; memberId <= RecommendRefreshScheduler.MAX_PENDING; memberId++) {
            scheduler.request(memberId);
        }
        assertThat(scheduledTasks).hasSize(RecommendRefreshScheduler.MAX_PENDING);

        long overflow = RecommendRefreshScheduler.MAX_PENDING + 1L;
        scheduler.request(overflow);
        scheduler.request(1L);

        assertThat(scheduledTasks).hasSize(RecommendRefreshScheduler.MAX_PENDING);
        assertThat(scheduler.pendingCount()).isEqualTo(RecommendRefreshScheduler.MAX_PENDING);

        // 한 명이 실행되어 자리가 나면 버려졌던 회원도 다시 예약할 수 있다.
        runScheduled(0);
        scheduler.request(overflow);
        assertThat(scheduledTasks).hasSize(RecommendRefreshScheduler.MAX_PENDING + 1);
    }

    @Test
    void 실행기가_닫혀_예약이_거부되면_예외_없이_버리고_대기열에_남기지_않는다() {
        given(executor.schedule(any(Runnable.class), anyLong(), eq(TimeUnit.MILLISECONDS)))
                .willThrow(new RejectedExecutionException("shut down"));

        assertThatCode(() -> scheduler.request(MEMBER_ID)).doesNotThrowAnyException();

        assertThat(scheduler.pendingCount()).isZero();
    }

    @Test
    void 회원_id가_없으면_아무것도_예약하지_않는다() {
        scheduler.request(null);

        assertThat(scheduledTasks).isEmpty();
    }

    @Test
    void 실제_스레드에서_요청은_계산을_기다리지_않고_같은_회원은_겹쳐_계산하지_않는다() throws Exception {
        ScheduledExecutorService realExecutor = Executors.newScheduledThreadPool(RecommendRefreshScheduler.THREADS);
        RecommendRefreshScheduler realScheduler = new RecommendRefreshScheduler(
                productCacheService, liveCacheService, memberLock, realExecutor, Duration.ofMillis(20));
        AtomicInteger running = new AtomicInteger();
        AtomicInteger maxRunning = new AtomicInteger();
        AtomicInteger calls = new AtomicInteger();
        given(liveCacheService.loadLineups(any())).willReturn(List.of());
        willAnswer(invocation -> {
            int now = running.incrementAndGet();
            maxRunning.accumulateAndGet(now, Math::max);
            calls.incrementAndGet();
            Thread.sleep(80); // 느린 AI 응답
            running.decrementAndGet();
            return RefreshOutcome.SUCCESS;
        }).given(productCacheService).refresh(eq(MEMBER_ID), any());

        try {
            // 4개 스레드가 약 400ms 동안 같은 회원의 행동을 계속 보낸다(입찰이 몰리는 상황).
            AtomicLong slowestRequestNanos = new AtomicLong();
            CountDownLatch done = new CountDownLatch(4);
            for (int t = 0; t < 4; t++) {
                new Thread(() -> {
                    long until = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(400);
                    while (System.nanoTime() < until) {
                        long started = System.nanoTime();
                        realScheduler.request(MEMBER_ID);
                        slowestRequestNanos.accumulateAndGet(System.nanoTime() - started, Math::max);
                    }
                    done.countDown();
                }).start();
            }
            assertThat(done.await(5, TimeUnit.SECONDS)).isTrue();

            // 마지막 예약까지 끝나기를 기다린다.
            verify(productCacheService, timeout(2_000).atLeast(2)).refresh(eq(MEMBER_ID), any());
            long deadline = System.currentTimeMillis() + 2_000;
            while ((realScheduler.pendingCount() > 0 || running.get() > 0) && System.currentTimeMillis() < deadline) {
                Thread.sleep(10);
            }

            // 요청은 계산(80ms)을 기다리지 않는다.
            assertThat(TimeUnit.NANOSECONDS.toMillis(slowestRequestNanos.get())).isLessThan(50);
            // 스레드가 2개여도 같은 회원은 한 번에 하나만 계산한다.
            assertThat(maxRunning.get()).isEqualTo(1);
            // 수천 번의 요청이 창 단위로 묶인다(400ms / (20ms 창 + 80ms 계산) 남짓).
            assertThat(calls.get()).isBetween(2, 10);
            verify(liveCacheService, never()).refresh(anyLong(), anyList(), any());
        } finally {
            realExecutor.shutdownNow();
        }
    }
}
