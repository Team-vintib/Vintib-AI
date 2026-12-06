package com.ssafy.backend.recommend.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.BDDMockito.given;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;

import com.ssafy.backend.recommend.service.LiveRecommendationCacheService.LiveLineup;
import com.ssafy.backend.recommend.service.PersonalizedRecommendationCacheService.RefreshOutcome;
import java.time.Duration;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

/** 라이브 추천 캐시 갱신(CH005) — 대상 없음, 회원별 실패 격리, 연속 실패 중단, 겹침 건너뜀, 정리. */
@ExtendWith(MockitoExtension.class)
class LiveRecommendationBatchTest {

    private static final List<LiveLineup> LINEUPS = List.of(new LiveLineup(1L, 10L, List.of(33L)));

    private final RecommendMemberLock memberLock = new RecommendMemberLock();

    @Mock
    private RecommendSignalCollector signalCollector;

    @Mock
    private LiveRecommendationCacheService cacheService;

    private LiveRecommendationBatch batch;

    @BeforeEach
    void setUp() {
        batch = new LiveRecommendationBatch(signalCollector, cacheService, memberLock);
    }

    @Test
    void 대상_라이브가_없으면_회원을_돌지_않고_오래된_캐시만_정리한다() {
        given(cacheService.loadLineups(any())).willReturn(List.of());

        batch.refreshAll();

        verify(signalCollector, never()).findTargetMemberIds(any());
        verify(cacheService, never()).refresh(anyLong(), anyList(), any());
        verify(cacheService).purgeComputedBefore(any());
    }

    @Test
    void 한_회원이_예외로_실패해도_나머지_회원은_같은_라이브_목록으로_갱신하고_7일_지난_캐시를_정리한다() {
        given(cacheService.loadLineups(any())).willReturn(LINEUPS);
        given(signalCollector.findTargetMemberIds(any())).willReturn(Set.of(1L, 2L));
        given(cacheService.refresh(eq(1L), eq(LINEUPS), any())).willThrow(new IllegalStateException("db error"));
        given(cacheService.refresh(eq(2L), eq(LINEUPS), any())).willReturn(RefreshOutcome.SUCCESS);

        batch.refreshAll();

        ArgumentCaptor<LocalDateTime> sinceCaptor = ArgumentCaptor.forClass(LocalDateTime.class);
        ArgumentCaptor<LocalDateTime> computedAtCaptor = ArgumentCaptor.forClass(LocalDateTime.class);
        ArgumentCaptor<LocalDateTime> purgeCaptor = ArgumentCaptor.forClass(LocalDateTime.class);
        verify(cacheService, times(1)).loadLineups(any());
        verify(signalCollector).findTargetMemberIds(sinceCaptor.capture());
        verify(cacheService).refresh(eq(2L), eq(LINEUPS), computedAtCaptor.capture());
        verify(cacheService).purgeComputedBefore(purgeCaptor.capture());

        LocalDateTime now = computedAtCaptor.getValue();
        assertThat(Duration.between(sinceCaptor.getValue(), now)).isEqualTo(Duration.ofDays(90));
        assertThat(Duration.between(purgeCaptor.getValue(), now)).isEqualTo(Duration.ofDays(7));
    }

    @Test
    void 다섯_명이_연달아_실패하면_남은_회원을_부르지_않고_멈춘다() {
        given(cacheService.loadLineups(any())).willReturn(LINEUPS);
        given(signalCollector.findTargetMemberIds(any()))
                .willReturn(new TreeSet<>(Set.of(1L, 2L, 3L, 4L, 5L, 6L, 7L)));
        given(cacheService.refresh(anyLong(), eq(LINEUPS), any())).willReturn(RefreshOutcome.FAILED);

        batch.refreshAll();

        verify(cacheService, times(LiveRecommendationBatch.MAX_CONSECUTIVE_FAILURES))
                .refresh(anyLong(), eq(LINEUPS), any());
        verify(cacheService, never()).refresh(eq(6L), anyList(), any());
        verify(cacheService).purgeComputedBefore(any());
    }

    @Test
    void 실패_사이에_성공이_끼면_연속_실패로_세지_않는다() {
        given(cacheService.loadLineups(any())).willReturn(LINEUPS);
        given(signalCollector.findTargetMemberIds(any()))
                .willReturn(new TreeSet<>(Set.of(1L, 2L, 3L, 4L, 5L, 6L, 7L)));
        given(cacheService.refresh(anyLong(), eq(LINEUPS), any())).willReturn(RefreshOutcome.FAILED);
        given(cacheService.refresh(eq(3L), eq(LINEUPS), any())).willReturn(RefreshOutcome.SUCCESS);

        batch.refreshAll();

        verify(cacheService, times(7)).refresh(anyLong(), eq(LINEUPS), any());
    }

    @Test
    void 실행_중에_다시_부르면_건너뛰고_끝난_뒤에는_다시_돈다() throws Exception {
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        given(cacheService.loadLineups(any())).willAnswer(invocation -> {
            entered.countDown();
            release.await(5, TimeUnit.SECONDS);
            return List.of();
        });

        Thread first = new Thread(batch::refreshAll);
        first.start();
        assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();

        batch.refreshAll();
        verify(cacheService, times(1)).loadLineups(any());

        release.countDown();
        first.join(5_000);
        batch.refreshAll();
        verify(cacheService, times(2)).loadLineups(any());
    }

    @Test
    void 즉시_갱신이_잡고_있는_회원은_건너뛰고_연속_실패로도_세지_않는다() {
        given(cacheService.loadLineups(any())).willReturn(LINEUPS);
        given(signalCollector.findTargetMemberIds(any()))
                .willReturn(new TreeSet<>(Set.of(1L, 2L, 3L, 4L, 5L, 6L)));
        given(cacheService.refresh(anyLong(), eq(LINEUPS), any())).willReturn(RefreshOutcome.FAILED);
        memberLock.tryLock(3L); // 행동 직후 갱신(CH006)이 3번 회원을 계산 중이다.

        batch.refreshAll();

        // 1·2 실패 → 3 건너뜀(연속 실패 2에서 그대로) → 4·5·6 실패로 5명 연속이 되어 6에서 멈춘다.
        verify(cacheService, never()).refresh(eq(3L), anyList(), any());
        verify(cacheService, times(5)).refresh(anyLong(), eq(LINEUPS), any());
        verify(cacheService).refresh(eq(6L), eq(LINEUPS), any());
        // 남이 쥔 잠금은 건드리지 않는다.
        assertThat(memberLock.tryLock(3L)).isFalse();
    }

    @Test
    void 회원_갱신이_예외로_끝나도_잠금을_풀어_다음_갱신이_그_회원을_계산할_수_있다() {
        given(cacheService.loadLineups(any())).willReturn(LINEUPS);
        given(signalCollector.findTargetMemberIds(any())).willReturn(Set.of(1L, 2L));
        given(cacheService.refresh(eq(1L), eq(LINEUPS), any())).willThrow(new IllegalStateException("db error"));
        given(cacheService.refresh(eq(2L), eq(LINEUPS), any())).willReturn(RefreshOutcome.SUCCESS);

        batch.refreshAll();

        assertThat(memberLock.tryLock(1L)).isTrue();
        assertThat(memberLock.tryLock(2L)).isTrue();
    }
}
