package com.ssafy.backend.recommend.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyCollection;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.BDDMockito.given;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;

import com.ssafy.backend.global.client.AiClient;
import com.ssafy.backend.global.client.dto.PersonalizedLiveRecommendRequest;
import com.ssafy.backend.global.client.dto.PersonalizedLiveRecommendResponse;
import com.ssafy.backend.global.client.dto.PersonalizedRecommendRequest.Signal;
import com.ssafy.backend.global.client.dto.PersonalizedRecommendResponse.SignalCoverage;
import com.ssafy.backend.live.entity.Live;
import com.ssafy.backend.live.entity.LiveProduct;
import com.ssafy.backend.live.entity.LiveStatus;
import com.ssafy.backend.live.repository.LiveProductRepository;
import com.ssafy.backend.live.repository.LiveRepository;
import com.ssafy.backend.member.entity.Member;
import com.ssafy.backend.recommend.entity.PersonalizedLiveRecommendation;
import com.ssafy.backend.recommend.repository.PersonalizedLiveRecommendationRepository;
import com.ssafy.backend.recommend.service.LiveRecommendationCacheService.LiveLineup;
import com.ssafy.backend.recommend.service.PersonalizedRecommendationCacheService.RefreshOutcome;
import com.ssafy.backend.recommend.service.RecommendSignalCollector.CollectedSignals;
import java.time.LocalDateTime;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.stream.LongStream;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Captor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.data.domain.Pageable;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.web.client.ResourceAccessException;

/** 라이브 추천 캐시(CH005) — 대상 라이브 수집(상한·편성 없는 라이브)과 회원 1명의 캐시 교체. */
@ExtendWith(MockitoExtension.class)
class LiveRecommendationCacheServiceTest {

    private static final Long MEMBER_ID = 7L;
    private static final LocalDateTime NOW = LocalDateTime.of(2026, 12, 5, 12, 0);

    @Mock
    private LiveRepository liveRepository;

    @Mock
    private LiveProductRepository liveProductRepository;

    @Mock
    private RecommendSignalCollector signalCollector;

    @Mock
    private AiClient aiClient;

    @Mock
    private PersonalizedLiveRecommendationRepository recommendationRepository;

    @Captor
    private ArgumentCaptor<List<PersonalizedLiveRecommendation>> savedCaptor;

    @Captor
    private ArgumentCaptor<PersonalizedLiveRecommendRequest> requestCaptor;

    private LiveRecommendationCacheService service;

    @BeforeEach
    void setUp() {
        service = new LiveRecommendationCacheService(
                liveRepository, liveProductRepository, signalCollector, aiClient, recommendationRepository);
        lenient().when(signalCollector.collect(MEMBER_ID)).thenReturn(new CollectedSignals(
                List.of(new Signal(101L, "WISH", OffsetDateTime.parse("2026-12-01T21:00:00+09:00"))),
                List.of(55L)));
        lenient().when(liveRepository.findByStatusOrderByStartedAtDesc(eq(LiveStatus.LIVE), any(Pageable.class)))
                .thenReturn(List.of());
        lenient().when(liveRepository.findByStatusAndScheduledAtLessThanEqualOrderByScheduledAtAsc(
                        eq(LiveStatus.SCHEDULED), any(), any(Pageable.class)))
                .thenReturn(List.of());
    }

    private static Member 회원(Long id) {
        Member member = Member.builder().email(id + "@example.com").password("encoded").name("회원" + id).build();
        ReflectionTestUtils.setField(member, "id", id);
        return member;
    }

    private static Live 진행중(Long id, Long hostId) {
        Live live = Live.openNow(회원(hostId), "라이브" + id, null, null, NOW.minusMinutes(id));
        ReflectionTestUtils.setField(live, "id", id);
        return live;
    }

    private static Live 예정(Long id, Long hostId, LocalDateTime scheduledAt) {
        Live live = Live.schedule(회원(hostId), "라이브" + id, null, null, scheduledAt);
        ReflectionTestUtils.setField(live, "id", id);
        return live;
    }

    private static LiveProduct 편성(Live live, long productId, int sortOrder) {
        return LiveProduct.link(live, productId, (short) sortOrder, NOW);
    }

    private static LiveLineup 라인업(Long liveId, Long hostId, Long... productIds) {
        return new LiveLineup(liveId, hostId, List.of(productIds));
    }

    @Test
    void 대상_라이브는_진행_중_다음에_7일_안_예정이고_편성_상품은_정렬_순서대로_담는다() {
        Live 진행 = 진행중(1L, 10L);
        Live 곧 = 예정(2L, 20L, NOW.plusDays(1));
        given(liveRepository.findByStatusOrderByStartedAtDesc(eq(LiveStatus.LIVE), any(Pageable.class)))
                .willReturn(List.of(진행));
        ArgumentCaptor<LocalDateTime> untilCaptor = ArgumentCaptor.forClass(LocalDateTime.class);
        given(liveRepository.findByStatusAndScheduledAtLessThanEqualOrderByScheduledAtAsc(
                        eq(LiveStatus.SCHEDULED), untilCaptor.capture(), any(Pageable.class)))
                .willReturn(List.of(곧));
        given(liveProductRepository.findByLiveIdInAndRemovedAtIsNull(anyCollection())).willReturn(List.of(
                편성(진행, 34L, 1), 편성(진행, 33L, 0), 편성(곧, 40L, 0)));

        List<LiveLineup> lineups = service.loadLineups(NOW);

        assertThat(untilCaptor.getValue()).isEqualTo(NOW.plusDays(7));
        assertThat(lineups).containsExactly(라인업(1L, 10L, 33L, 34L), 라인업(2L, 20L, 40L));
    }

    @Test
    void 편성_상품이_없는_라이브는_빼고_라이브당_상품은_100개까지만_담는다() {
        Live 빈방송 = 진행중(1L, 10L);
        Live 많은방송 = 진행중(2L, 20L);
        given(liveRepository.findByStatusOrderByStartedAtDesc(eq(LiveStatus.LIVE), any(Pageable.class)))
                .willReturn(List.of(빈방송, 많은방송));
        List<LiveProduct> products = new ArrayList<>();
        for (int i = 0; i < 120; i++) {
            products.add(편성(많은방송, 1_000L + i, i));
        }
        given(liveProductRepository.findByLiveIdInAndRemovedAtIsNull(anyCollection())).willReturn(products);

        List<LiveLineup> lineups = service.loadLineups(NOW);

        assertThat(lineups).hasSize(1);
        assertThat(lineups.get(0).liveId()).isEqualTo(2L);
        assertThat(lineups.get(0).productIds())
                .containsExactlyElementsOf(LongStream.range(1_000L, 1_100L).boxed().toList());
    }

    @Test
    void 대상_라이브가_200개를_넘으면_진행_중을_먼저_채우고_200개에서_자른다() {
        List<Live> 진행 = LongStream.rangeClosed(1, 150).mapToObj(id -> 진행중(id, 10L)).toList();
        List<Live> 예정 = LongStream.rangeClosed(151, 300).mapToObj(id -> 예정(id, 20L, NOW.plusHours(id))).toList();
        given(liveRepository.findByStatusOrderByStartedAtDesc(eq(LiveStatus.LIVE), any(Pageable.class)))
                .willReturn(진행);
        given(liveRepository.findByStatusAndScheduledAtLessThanEqualOrderByScheduledAtAsc(
                        eq(LiveStatus.SCHEDULED), any(), any(Pageable.class)))
                .willReturn(예정);
        List<LiveProduct> products = new ArrayList<>();
        진행.forEach(live -> products.add(편성(live, live.getId(), 0)));
        예정.forEach(live -> products.add(편성(live, live.getId(), 0)));
        given(liveProductRepository.findByLiveIdInAndRemovedAtIsNull(anyCollection())).willReturn(products);

        List<LiveLineup> lineups = service.loadLineups(NOW);

        assertThat(lineups).extracting(LiveLineup::liveId)
                .containsExactlyElementsOf(LongStream.rangeClosed(1, 200).boxed().toList());
    }

    @Test
    void 대상_라이브가_없으면_편성_상품을_읽지_않고_빈_목록을_돌려준다() {
        assertThat(service.loadLineups(NOW)).isEmpty();
        verify(liveProductRepository, never()).findByLiveIdInAndRemovedAtIsNull(anyCollection());
    }

    @Test
    void AI_호출이_실패하면_기존_캐시를_건드리지_않는다() {
        given(aiClient.getPersonalizedLiveRecommendations(any()))
                .willThrow(new ResourceAccessException("read timed out"));

        RefreshOutcome outcome = service.refresh(MEMBER_ID, List.of(라인업(1L, 10L, 33L)), NOW);

        assertThat(outcome).isEqualTo(RefreshOutcome.FAILED);
        verify(recommendationRepository, never()).deleteByMemberId(anyLong());
        verify(recommendationRepository, never()).saveAll(anyList());
    }

    @Test
    void 쓸_신호가_없다는_none이면_캐시를_지우기만_한다() {
        given(aiClient.getPersonalizedLiveRecommendations(any())).willReturn(
                new PersonalizedLiveRecommendResponse("none", List.of(), new SignalCoverage(1, 0), 0));

        RefreshOutcome outcome = service.refresh(MEMBER_ID, List.of(라인업(1L, 10L, 33L)), NOW);

        assertThat(outcome).isEqualTo(RefreshOutcome.NONE);
        verify(recommendationRepository).deleteByMemberId(MEMBER_ID);
        verify(recommendationRepository, never()).saveAll(anyList());
    }

    @Test
    void 성공하면_본인_방송을_뺀_라이브를_보내고_AI_순서대로_저장한다() {
        given(aiClient.getPersonalizedLiveRecommendations(requestCaptor.capture())).willReturn(
                new PersonalizedLiveRecommendResponse(
                        "interaction",
                        List.of(
                                new PersonalizedLiveRecommendResponse.Item(2L, 1.0, 101L, 101L, "WISH"),
                                new PersonalizedLiveRecommendResponse.Item(1L, 0.71, 33L, 101L, "WISH")),
                        new SignalCoverage(1, 1),
                        0));

        RefreshOutcome outcome = service.refresh(
                MEMBER_ID,
                List.of(라인업(1L, 10L, 33L), 라인업(2L, 20L, 101L), 라인업(3L, MEMBER_ID, 50L)),
                NOW);

        assertThat(outcome).isEqualTo(RefreshOutcome.SUCCESS);
        PersonalizedLiveRecommendRequest request = requestCaptor.getValue();
        assertThat(request.k()).isEqualTo(LiveRecommendationCacheService.CANDIDATE_K);
        assertThat(request.signals()).extracting(Signal::productId).containsExactly(101L);
        assertThat(request.lives()).containsExactly(
                new PersonalizedLiveRecommendRequest.Live(1L, List.of(33L)),
                new PersonalizedLiveRecommendRequest.Live(2L, List.of(101L)));

        verify(recommendationRepository).deleteByMemberId(MEMBER_ID);
        verify(recommendationRepository).saveAll(savedCaptor.capture());
        List<PersonalizedLiveRecommendation> saved = savedCaptor.getValue();
        assertThat(saved).extracting(PersonalizedLiveRecommendation::getLiveId).containsExactly(2L, 1L);
        assertThat(saved).extracting(PersonalizedLiveRecommendation::getRank).containsExactly(0, 1);
        assertThat(saved).extracting(PersonalizedLiveRecommendation::getMatchedProductId).containsExactly(101L, 33L);
        assertThat(saved).allSatisfy(row -> {
            assertThat(row.getMemberId()).isEqualTo(MEMBER_ID);
            assertThat(row.getAnchorProductId()).isEqualTo(101L);
            assertThat(row.getAnchorType()).isEqualTo("WISH");
            assertThat(row.getComputedAt()).isEqualTo(NOW);
        });
    }

    @Test
    void 남의_방송이_하나도_없으면_AI를_부르지_않고_캐시를_비운다() {
        RefreshOutcome outcome = service.refresh(MEMBER_ID, List.of(라인업(3L, MEMBER_ID, 50L)), NOW);

        assertThat(outcome).isEqualTo(RefreshOutcome.NONE);
        verify(aiClient, never()).getPersonalizedLiveRecommendations(any());
        verify(recommendationRepository).deleteByMemberId(MEMBER_ID);
    }
}
