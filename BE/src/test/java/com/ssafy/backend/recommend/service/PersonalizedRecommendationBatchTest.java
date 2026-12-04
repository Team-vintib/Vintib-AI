package com.ssafy.backend.recommend.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.BDDMockito.given;
import static org.mockito.Mockito.verify;

import com.ssafy.backend.recommend.service.PersonalizedRecommendationCacheService.RefreshOutcome;
import java.time.Duration;
import java.time.LocalDateTime;
import java.util.Set;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

/** 개인화 추천 캐시 배치(CH004) — 회원별 실패 격리와 오래된 캐시 정리. */
@ExtendWith(MockitoExtension.class)
class PersonalizedRecommendationBatchTest {

    @Mock
    private RecommendSignalCollector signalCollector;

    @Mock
    private PersonalizedRecommendationCacheService cacheService;

    private PersonalizedRecommendationBatch batch;

    @BeforeEach
    void setUp() {
        batch = new PersonalizedRecommendationBatch(signalCollector, cacheService);
    }

    @Test
    void 한_회원이_예외로_실패해도_나머지_회원은_계속_갱신하고_7일_지난_캐시를_정리한다() {
        given(signalCollector.findTargetMemberIds(any())).willReturn(Set.of(1L, 2L));
        given(cacheService.refresh(eq(1L), any())).willThrow(new IllegalStateException("db error"));
        given(cacheService.refresh(eq(2L), any())).willReturn(RefreshOutcome.SUCCESS);

        batch.refreshAll();

        ArgumentCaptor<LocalDateTime> sinceCaptor = ArgumentCaptor.forClass(LocalDateTime.class);
        ArgumentCaptor<LocalDateTime> computedAtCaptor = ArgumentCaptor.forClass(LocalDateTime.class);
        ArgumentCaptor<LocalDateTime> purgeCaptor = ArgumentCaptor.forClass(LocalDateTime.class);
        verify(signalCollector).findTargetMemberIds(sinceCaptor.capture());
        verify(cacheService).refresh(eq(2L), computedAtCaptor.capture());
        verify(cacheService).purgeComputedBefore(purgeCaptor.capture());

        LocalDateTime now = computedAtCaptor.getValue();
        assertThat(Duration.between(sinceCaptor.getValue(), now)).isEqualTo(Duration.ofDays(90));
        assertThat(Duration.between(purgeCaptor.getValue(), now)).isEqualTo(Duration.ofDays(7));
    }
}
