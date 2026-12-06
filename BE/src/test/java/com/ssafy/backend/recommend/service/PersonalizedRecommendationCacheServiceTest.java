package com.ssafy.backend.recommend.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.BDDMockito.given;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;

import com.ssafy.backend.global.client.AiClient;
import com.ssafy.backend.global.client.dto.PersonalizedRecommendRequest;
import com.ssafy.backend.global.client.dto.PersonalizedRecommendRequest.Signal;
import com.ssafy.backend.global.client.dto.PersonalizedRecommendResponse;
import com.ssafy.backend.recommend.entity.PersonalizedRecommendation;
import com.ssafy.backend.recommend.repository.PersonalizedRecommendationRepository;
import com.ssafy.backend.recommend.service.PersonalizedRecommendationCacheService.RefreshOutcome;
import com.ssafy.backend.recommend.service.RecommendSignalCollector.CollectedSignals;
import java.time.LocalDateTime;
import java.time.OffsetDateTime;
import java.util.List;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Captor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.web.client.ResourceAccessException;

/** 회원 1명의 개인화 추천 캐시 교체(CH004, 047 4절) — AI 실패·none·성공 각각의 캐시 처리. */
@ExtendWith(MockitoExtension.class)
class PersonalizedRecommendationCacheServiceTest {

    private static final Long MEMBER_ID = 7L;
    private static final LocalDateTime NOW = LocalDateTime.of(2026, 12, 4, 3, 0);

    @Mock
    private RecommendSignalCollector signalCollector;

    @Mock
    private AiClient aiClient;

    @Mock
    private PersonalizedRecommendationRepository recommendationRepository;

    @Captor
    private ArgumentCaptor<List<PersonalizedRecommendation>> savedCaptor;

    @Captor
    private ArgumentCaptor<PersonalizedRecommendRequest> requestCaptor;

    private PersonalizedRecommendationCacheService service;

    @BeforeEach
    void setUp() {
        service = new PersonalizedRecommendationCacheService(signalCollector, aiClient, recommendationRepository);
        given(signalCollector.collect(MEMBER_ID)).willReturn(new CollectedSignals(
                List.of(new Signal(101L, "BID", OffsetDateTime.parse("2026-12-01T21:00:00+09:00"))),
                List.of(55L)));
    }

    @Test
    void AI_호출이_실패하면_기존_캐시를_건드리지_않는다() {
        given(aiClient.getPersonalizedRecommendations(any()))
                .willThrow(new ResourceAccessException("read timed out"));

        RefreshOutcome outcome = service.refresh(MEMBER_ID, NOW);

        assertThat(outcome).isEqualTo(RefreshOutcome.FAILED);
        verify(recommendationRepository, never()).deleteByMemberId(anyLong());
        verify(recommendationRepository, never()).saveAll(anyList());
    }

    @Test
    void 쓸_신호가_없다는_none이면_캐시를_지우기만_한다() {
        given(aiClient.getPersonalizedRecommendations(any())).willReturn(new PersonalizedRecommendResponse(
                "none", List.of(), new PersonalizedRecommendResponse.SignalCoverage(1, 0)));

        RefreshOutcome outcome = service.refresh(MEMBER_ID, NOW);

        assertThat(outcome).isEqualTo(RefreshOutcome.NONE);
        verify(recommendationRepository).deleteByMemberId(MEMBER_ID);
        verify(recommendationRepository, never()).saveAll(anyList());
    }

    @Test
    void 성공하면_기존_캐시를_지우고_AI_순서대로_저장한다() {
        given(aiClient.getPersonalizedRecommendations(requestCaptor.capture()))
                .willReturn(new PersonalizedRecommendResponse(
                        "interaction",
                        List.of(
                                new PersonalizedRecommendResponse.Item(7L, 0.83, 101L, "BID"),
                                new PersonalizedRecommendResponse.Item(9L, 0.71, 101L, "BID")),
                        new PersonalizedRecommendResponse.SignalCoverage(1, 1)));

        RefreshOutcome outcome = service.refresh(MEMBER_ID, NOW);

        assertThat(outcome).isEqualTo(RefreshOutcome.SUCCESS);
        PersonalizedRecommendRequest request = requestCaptor.getValue();
        assertThat(request.k()).isEqualTo(PersonalizedRecommendationCacheService.CANDIDATE_K);
        assertThat(request.excludeProductIds()).containsExactly(55L);

        verify(recommendationRepository).deleteByMemberId(MEMBER_ID);
        verify(recommendationRepository).saveAll(savedCaptor.capture());
        List<PersonalizedRecommendation> saved = savedCaptor.getValue();
        assertThat(saved).extracting(PersonalizedRecommendation::getProductId).containsExactly(7L, 9L);
        assertThat(saved).extracting(PersonalizedRecommendation::getRank).containsExactly(0, 1);
        assertThat(saved).allSatisfy(row -> {
            assertThat(row.getMemberId()).isEqualTo(MEMBER_ID);
            assertThat(row.getAnchorProductId()).isEqualTo(101L);
            assertThat(row.getAnchorType()).isEqualTo("BID");
            assertThat(row.getComputedAt()).isEqualTo(NOW);
        });
    }
}
