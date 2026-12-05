package com.ssafy.backend.home.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyCollection;
import static org.mockito.ArgumentMatchers.anyIterable;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.BDDMockito.given;
import static org.mockito.Mockito.lenient;

import com.ssafy.backend.home.dto.response.HomeLiveRecommendationResponse;
import com.ssafy.backend.home.dto.response.LiveCardResponse;
import com.ssafy.backend.home.dto.response.LiveRecommendationReasonResponse;
import com.ssafy.backend.home.repository.HomeLiveQueryRepository;
import com.ssafy.backend.home.repository.HomeProductQueryRepository;
import com.ssafy.backend.live.entity.Live;
import com.ssafy.backend.live.entity.LiveStatus;
import com.ssafy.backend.live.repository.LiveRepository;
import com.ssafy.backend.live.service.LiveViewerService;
import com.ssafy.backend.member.entity.Member;
import com.ssafy.backend.product.entity.Product;
import com.ssafy.backend.recommend.entity.PersonalizedLiveRecommendation;
import com.ssafy.backend.recommend.repository.PersonalizedLiveRecommendationRepository;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.data.domain.Pageable;
import org.springframework.test.util.ReflectionTestUtils;

/** 홈 라이브 추천 서빙(CH005) — 끝난·본인 방송 거르기, 폴백 순서, 근거(EXACT/SIMILAR)와 상품 이름. */
@ExtendWith(MockitoExtension.class)
class HomeLiveRecommendationServiceTest {

    private static final Long MEMBER_ID = 1L;
    private static final LocalDateTime BASE = LocalDateTime.of(2026, 12, 5, 12, 0);

    @Mock
    private PersonalizedLiveRecommendationRepository recommendationRepository;

    @Mock
    private LiveRepository liveRepository;

    @Mock
    private HomeLiveQueryRepository liveQueryRepository;

    @Mock
    private HomeProductQueryRepository productQueryRepository;

    @Mock
    private LiveViewerService liveViewerService;

    @Mock
    private LiveCardAssembler liveCardAssembler;

    private HomeLiveRecommendationService service;
    private Member me;
    private Member sellerA;
    private Member sellerB;

    @BeforeEach
    void setUp() {
        service = new HomeLiveRecommendationService(
                recommendationRepository, liveRepository, liveQueryRepository, productQueryRepository,
                liveViewerService, liveCardAssembler);
        me = 회원(MEMBER_ID);
        sellerA = 회원(10L);
        sellerB = 회원(20L);

        // 기본값: 캐시·폴백 모두 비어 있다. 테스트마다 필요한 것만 덮어쓴다.
        lenient().when(recommendationRepository.findByMemberIdOrderByRankAsc(MEMBER_ID)).thenReturn(List.of());
        lenient().when(liveQueryRepository.findFollowedHostLives(eq(MEMBER_ID), anyCollection(), any(Pageable.class)))
                .thenReturn(List.of());
        lenient().when(liveRepository.findByStatusOrderByStartedAtDesc(eq(LiveStatus.LIVE), any(Pageable.class)))
                .thenReturn(List.of());
        lenient().when(liveRepository.findByStatusAndScheduledAtAfterOrderByScheduledAtAsc(
                        eq(LiveStatus.SCHEDULED), any(), any(Pageable.class)))
                .thenReturn(List.of());
        lenient().when(liveViewerService.getViewerCounts(anyCollection())).thenReturn(Map.of());
        lenient().when(productQueryRepository.findByIdIn(anyCollection())).thenReturn(List.of());
        // 카드는 라이브 ID만 채운 것으로 대신한다 — 순서가 유지되는지만 보면 된다.
        lenient().when(liveCardAssembler.toCards(anyList())).thenAnswer(invocation -> {
            List<Live> lives = invocation.getArgument(0);
            return lives.stream().map(live -> 카드(live.getId())).toList();
        });
    }

    private static Member 회원(Long id) {
        Member member = Member.builder().email(id + "@example.com").password("encoded").name("회원" + id).build();
        ReflectionTestUtils.setField(member, "id", id);
        return member;
    }

    private static Live 진행중(Long id, Member host, LocalDateTime startedAt) {
        Live live = Live.openNow(host, "라이브" + id, null, null, startedAt);
        ReflectionTestUtils.setField(live, "id", id);
        return live;
    }

    private static Live 예정(Long id, Member host, LocalDateTime scheduledAt) {
        Live live = Live.schedule(host, "라이브" + id, null, null, scheduledAt);
        ReflectionTestUtils.setField(live, "id", id);
        return live;
    }

    private static Product 상품(Long id, String title) {
        Product product = Product.builder().seller(회원(99L)).categoryId(5L).title(title).build();
        ReflectionTestUtils.setField(product, "id", id);
        return product;
    }

    private static LiveCardResponse 카드(Long liveId) {
        return new LiveCardResponse(liveId, null, null, null, null, "LIVE", null, null, 0, 0);
    }

    private static PersonalizedLiveRecommendation 캐시(Long liveId, int rank, Long matched, Long anchor) {
        return PersonalizedLiveRecommendation.builder()
                .memberId(MEMBER_ID)
                .liveId(liveId)
                .score(0.8)
                .rank(rank)
                .matchedProductId(matched)
                .anchorProductId(anchor)
                .anchorType("WISH")
                .computedAt(BASE)
                .build();
    }

    private void 캐시_라이브(List<PersonalizedLiveRecommendation> rows, Live... lives) {
        given(recommendationRepository.findByMemberIdOrderByRankAsc(MEMBER_ID)).willReturn(rows);
        given(liveRepository.findAllById(anyIterable())).willReturn(List.of(lives));
    }

    private static List<Long> 라이브_ID(HomeLiveRecommendationResponse response) {
        return response.items().stream().map(item -> item.live().liveId()).toList();
    }

    private static List<String> 근거(HomeLiveRecommendationResponse response) {
        return response.items().stream().map(item -> item.reason().type()).toList();
    }

    @Test
    void 캐시에_있어도_종료_취소된_방송과_본인_방송과_없어진_방송은_빠진다() {
        Live 종료 = 진행중(1L, sellerA, BASE);
        종료.transitionTo(LiveStatus.ENDED, BASE.plusHours(1));
        Live 취소 = 예정(2L, sellerA, BASE.plusDays(1));
        취소.transitionTo(LiveStatus.CANCELED, BASE);
        Live 내방송 = 진행중(3L, me, BASE);
        Live 남음 = 예정(4L, sellerB, BASE.plusDays(1));
        캐시_라이브(
                List.of(캐시(1L, 0, 33L, 101L), 캐시(2L, 1, 33L, 101L), 캐시(3L, 2, 33L, 101L),
                        캐시(5L, 3, 33L, 101L), 캐시(4L, 4, 33L, 101L)),
                종료, 취소, 내방송, 남음);

        HomeLiveRecommendationResponse response = service.getRecommendations(MEMBER_ID, 8);

        assertThat(라이브_ID(response)).containsExactly(4L);
    }

    @Test
    void 근거_상품이_편성_상품과_같으면_EXACT_다르면_SIMILAR이고_상품_이름을_붙인다() {
        Live 같은상품 = 진행중(1L, sellerA, BASE);
        Live 비슷한상품 = 진행중(2L, sellerB, BASE);
        캐시_라이브(List.of(캐시(1L, 0, 101L, 101L), 캐시(2L, 1, 33L, 101L)), 같은상품, 비슷한상품);
        given(productQueryRepository.findByIdIn(anyCollection()))
                .willReturn(List.of(상품(101L, "리바이스 501 데님"), 상품(33L, "리 101 데님")));

        HomeLiveRecommendationResponse response = service.getRecommendations(MEMBER_ID, 8);

        assertThat(response.items()).extracting(item -> item.reason()).containsExactly(
                new LiveRecommendationReasonResponse("WISH", "EXACT", 101L, "리바이스 501 데님", 101L, "리바이스 501 데님"),
                new LiveRecommendationReasonResponse("WISH", "SIMILAR", 101L, "리바이스 501 데님", 33L, "리 101 데님"));
    }

    @Test
    void 근거_상품이_삭제됐으면_이름만_null이고_추천은_나간다() {
        캐시_라이브(List.of(캐시(1L, 0, 33L, 101L)), 진행중(1L, sellerA, BASE));
        given(productQueryRepository.findByIdIn(anyCollection())).willReturn(List.of(상품(33L, "리 101 데님")));

        HomeLiveRecommendationResponse response = service.getRecommendations(MEMBER_ID, 8);

        assertThat(response.items().get(0).reason()).isEqualTo(
                new LiveRecommendationReasonResponse("WISH", "SIMILAR", 101L, null, 33L, "리 101 데님"));
    }

    @Test
    void 모자라면_팔로우_진행_중_예정_순으로_채우고_이미_담은_방송은_다시_담지_않는다() {
        Live 개인화 = 진행중(1L, sellerA, BASE);
        Live 팔로우_예정 = 예정(2L, sellerA, BASE.plusDays(2));
        Live 팔로우_진행 = 진행중(3L, sellerA, BASE.minusHours(1));
        Live 진행_한산 = 진행중(4L, sellerB, BASE);
        Live 진행_인기 = 진행중(5L, sellerB, BASE.minusHours(2));
        Live 예정_임박 = 예정(6L, sellerB, BASE.plusHours(1));
        Live 내방송 = 진행중(7L, me, BASE);
        캐시_라이브(List.of(캐시(1L, 0, 33L, 101L)), 개인화);
        given(liveQueryRepository.findFollowedHostLives(eq(MEMBER_ID), anyCollection(), any(Pageable.class)))
                .willReturn(List.of(팔로우_예정, 팔로우_진행, 개인화));
        given(liveRepository.findByStatusOrderByStartedAtDesc(eq(LiveStatus.LIVE), any(Pageable.class)))
                .willReturn(List.of(내방송, 진행_한산, 개인화, 팔로우_진행, 진행_인기));
        given(liveViewerService.getViewerCounts(anyCollection())).willReturn(Map.of(4L, 3, 5L, 40, 7L, 100));
        given(liveRepository.findByStatusAndScheduledAtAfterOrderByScheduledAtAsc(
                        eq(LiveStatus.SCHEDULED), any(), any(Pageable.class)))
                .willReturn(List.of(예정_임박, 팔로우_예정));

        HomeLiveRecommendationResponse response = service.getRecommendations(MEMBER_ID, 8);

        assertThat(라이브_ID(response)).containsExactly(1L, 3L, 2L, 5L, 4L, 6L);
        assertThat(근거(response))
                .containsExactly("WISH", "FOLLOWING", "FOLLOWING", "LIVE_NOW", "LIVE_NOW", "UPCOMING");
        assertThat(response.items().get(1).reason())
                .isEqualTo(new LiveRecommendationReasonResponse("FOLLOWING", null, null, null, null, null));
    }

    @Test
    void size만큼_차면_뒤_단계는_담지_않는다() {
        캐시_라이브(
                List.of(캐시(1L, 0, 33L, 101L), 캐시(2L, 1, 33L, 101L), 캐시(3L, 2, 33L, 101L)),
                진행중(1L, sellerA, BASE), 진행중(2L, sellerA, BASE), 진행중(3L, sellerB, BASE));

        HomeLiveRecommendationResponse response = service.getRecommendations(MEMBER_ID, 2);

        assertThat(라이브_ID(response)).containsExactly(1L, 2L);
    }

    @Test
    void 캐시도_방송도_없으면_빈_목록이다() {
        assertThat(service.getRecommendations(MEMBER_ID, 8).items()).isEmpty();
    }
}
