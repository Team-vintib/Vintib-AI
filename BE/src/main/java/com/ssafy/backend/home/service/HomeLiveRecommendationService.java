package com.ssafy.backend.home.service;

import com.ssafy.backend.home.dto.response.HomeLiveRecommendationItemResponse;
import com.ssafy.backend.home.dto.response.HomeLiveRecommendationResponse;
import com.ssafy.backend.home.dto.response.LiveCardResponse;
import com.ssafy.backend.home.dto.response.LiveRecommendationReasonResponse;
import com.ssafy.backend.home.repository.HomeLiveQueryRepository;
import com.ssafy.backend.home.repository.HomeProductQueryRepository;
import com.ssafy.backend.live.entity.Live;
import com.ssafy.backend.live.entity.LiveStatus;
import com.ssafy.backend.live.repository.LiveRepository;
import com.ssafy.backend.live.service.LiveViewerService;
import com.ssafy.backend.recommend.entity.PersonalizedLiveRecommendation;
import com.ssafy.backend.recommend.repository.PersonalizedLiveRecommendationRepository;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.function.Function;
import java.util.stream.Collectors;
import java.util.stream.Stream;
import lombok.RequiredArgsConstructor;
import org.springframework.data.domain.PageRequest;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 홈 개인화 라이브 추천(REC-001, CH005). <b>AI를 부르지 않는다</b> — 갱신 잡이 채운
 * {@code personalized_live_recommendation} 캐시와 DB·Redis 조회만 쓴다.
 *
 * <h2>채우는 순서</h2>
 * <ol>
 *   <li>개인화 캐시(근거: BID·PURCHASE·TRYON·WISH) — 라이브 상태를 다시 읽어 갱신 이후 끝난 방송을 거른다</li>
 *   <li>FOLLOWING — 팔로우한 판매자의 방송. 진행 중(최근 시작순) 다음에 예정(임박순)</li>
 *   <li>LIVE_NOW — 진행 중인 방송, 시청자 많은 순</li>
 *   <li>UPCOMING — 예약 시각이 아직 안 지난 예정 방송, 임박순</li>
 * </ol>
 *
 * <p>모든 단계에서 종료·취소된 방송, 본인 방송, 이미 담은 방송을 뺀다. 홈의 {@code liveNow}·
 * {@code scheduledLives}와는 별개 목록이다.
 */
@Service
@RequiredArgsConstructor
@Transactional(readOnly = true)
public class HomeLiveRecommendationService {

    /** 폴백 단계마다 읽는 후보 수. 본인 방송·중복으로 걸러질 몫을 포함한다(size 최대 20). */
    static final int FALLBACK_FETCH_SIZE = 50;

    static final String FOLLOWING = "FOLLOWING";
    static final String LIVE_NOW = "LIVE_NOW";
    static final String UPCOMING = "UPCOMING";

    static final String MATCH_EXACT = "EXACT";
    static final String MATCH_SIMILAR = "SIMILAR";

    private static final Set<LiveStatus> VISIBLE_STATUSES = Set.of(LiveStatus.LIVE, LiveStatus.SCHEDULED);
    private static final PageRequest FALLBACK_PAGE = PageRequest.of(0, FALLBACK_FETCH_SIZE);

    private final PersonalizedLiveRecommendationRepository recommendationRepository;
    private final LiveRepository liveRepository;
    private final HomeLiveQueryRepository liveQueryRepository;
    private final HomeProductQueryRepository productQueryRepository;
    private final LiveViewerService liveViewerService;
    private final LiveCardAssembler liveCardAssembler;

    public HomeLiveRecommendationResponse getRecommendations(Long memberId, int size) {
        Picker picker = new Picker(memberId, size);

        fillPersonalized(memberId, picker);
        if (!picker.isFull()) {
            picker.offerAll(followedHostLives(memberId), FOLLOWING);
        }
        if (!picker.isFull()) {
            picker.offerAll(liveNowByViewers(), LIVE_NOW);
        }
        if (!picker.isFull()) {
            picker.offerAll(
                    liveRepository.findByStatusAndScheduledAtAfterOrderByScheduledAtAsc(
                            LiveStatus.SCHEDULED, LocalDateTime.now(), FALLBACK_PAGE),
                    UPCOMING);
        }
        return toResponse(picker.picked());
    }

    private void fillPersonalized(Long memberId, Picker picker) {
        List<PersonalizedLiveRecommendation> cached = recommendationRepository.findByMemberIdOrderByRankAsc(memberId);
        if (cached.isEmpty()) {
            return;
        }
        Map<Long, Live> livesById = liveRepository
                .findAllById(cached.stream().map(PersonalizedLiveRecommendation::getLiveId).toList()).stream()
                .collect(Collectors.toMap(Live::getId, Function.identity()));
        for (PersonalizedLiveRecommendation row : cached) {
            Live live = livesById.get(row.getLiveId());
            if (live == null) {
                continue;
            }
            picker.offer(live, row.getAnchorType(), row.getMatchedProductId(), row.getAnchorProductId());
            if (picker.isFull()) {
                return;
            }
        }
    }

    /** 진행 중(최근 시작순)이 먼저, 그다음 예정(임박순). */
    private List<Live> followedHostLives(Long memberId) {
        List<Live> lives = liveQueryRepository.findFollowedHostLives(memberId, VISIBLE_STATUSES, FALLBACK_PAGE);
        List<Live> ordered = new ArrayList<>(lives.size());
        lives.stream()
                .filter(live -> live.getStatus() == LiveStatus.LIVE)
                .sorted(Comparator.comparing(Live::getStartedAt, Comparator.nullsLast(Comparator.reverseOrder())))
                .forEach(ordered::add);
        lives.stream()
                .filter(live -> live.getStatus() == LiveStatus.SCHEDULED)
                .sorted(Comparator.comparing(Live::getScheduledAt, Comparator.nullsLast(Comparator.naturalOrder())))
                .forEach(ordered::add);
        return ordered;
    }

    /** 최근 시작한 진행 중 방송 안에서 시청자 많은 순. 정렬이 안정적이라 동률은 최근 시작순이 유지된다. */
    private List<Live> liveNowByViewers() {
        List<Live> lives = liveRepository.findByStatusOrderByStartedAtDesc(LiveStatus.LIVE, FALLBACK_PAGE);
        if (lives.isEmpty()) {
            return lives;
        }
        Map<Long, Integer> viewerCounts = liveViewerService.getViewerCounts(lives.stream().map(Live::getId).toList());
        return lives.stream()
                .sorted(Comparator.comparing(
                        (Live live) -> viewerCounts.getOrDefault(live.getId(), 0), Comparator.reverseOrder()))
                .toList();
    }

    private HomeLiveRecommendationResponse toResponse(List<Pick> picks) {
        List<LiveCardResponse> cards = liveCardAssembler.toCards(picks.stream().map(Pick::live).toList());
        Map<Long, String> productNames = loadProductNames(picks);

        List<HomeLiveRecommendationItemResponse> items = new ArrayList<>(picks.size());
        for (int i = 0; i < picks.size(); i++) {
            Pick pick = picks.get(i);
            items.add(new HomeLiveRecommendationItemResponse(
                    cards.get(i),
                    new LiveRecommendationReasonResponse(
                            pick.type(),
                            pick.matchType(),
                            pick.anchorProductId(),
                            pick.anchorProductId() == null ? null : productNames.get(pick.anchorProductId()),
                            pick.matchedProductId(),
                            pick.matchedProductId() == null ? null : productNames.get(pick.matchedProductId()))));
        }
        return new HomeLiveRecommendationResponse(items);
    }

    /** 근거·편성 상품 제목. 삭제된 상품은 조회에서 빠져 이름이 null로 나간다. */
    private Map<Long, String> loadProductNames(List<Pick> picks) {
        List<Long> productIds = picks.stream()
                .flatMap(pick -> Stream.of(pick.anchorProductId(), pick.matchedProductId()))
                .filter(Objects::nonNull)
                .distinct()
                .toList();
        if (productIds.isEmpty()) {
            return Map.of();
        }
        Map<Long, String> names = new HashMap<>();
        productQueryRepository.findByIdIn(productIds).forEach(product -> names.put(product.getId(), product.getTitle()));
        return names;
    }

    private record Pick(Live live, String type, String matchType, Long matchedProductId, Long anchorProductId) {
    }

    /** 담을 라이브를 고른다. 종료·취소·본인 방송·중복을 뺀다. */
    private static final class Picker {

        private final Long memberId;
        private final int size;
        private final List<Pick> picks = new ArrayList<>();
        private final Set<Long> pickedLiveIds = new HashSet<>();

        private Picker(Long memberId, int size) {
            this.memberId = memberId;
            this.size = size;
        }

        boolean isFull() {
            return picks.size() >= size;
        }

        /** 폴백: 근거 상품이 없다. */
        void offerAll(List<Live> lives, String type) {
            for (Live live : lives) {
                if (isFull()) {
                    return;
                }
                add(live, new Pick(live, type, null, null, null));
            }
        }

        /** 개인화: 근거 상품과 편성 상품이 같으면 그 상품 자체가 나오는 방송이다. */
        void offer(Live live, String anchorType, Long matchedProductId, Long anchorProductId) {
            String matchType = anchorProductId != null && anchorProductId.equals(matchedProductId)
                    ? MATCH_EXACT
                    : MATCH_SIMILAR;
            add(live, new Pick(live, anchorType, matchType, matchedProductId, anchorProductId));
        }

        private void add(Live live, Pick pick) {
            if (isFull()
                    || !VISIBLE_STATUSES.contains(live.getStatus())
                    || live.isHostedBy(memberId)
                    || !pickedLiveIds.add(live.getId())) {
                return;
            }
            picks.add(pick);
        }

        List<Pick> picked() {
            return picks;
        }
    }
}
