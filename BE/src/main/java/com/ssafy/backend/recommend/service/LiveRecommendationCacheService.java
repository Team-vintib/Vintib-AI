package com.ssafy.backend.recommend.service;

import com.ssafy.backend.global.client.AiClient;
import com.ssafy.backend.global.client.dto.PersonalizedLiveRecommendRequest;
import com.ssafy.backend.global.client.dto.PersonalizedLiveRecommendResponse;
import com.ssafy.backend.live.entity.Live;
import com.ssafy.backend.live.entity.LiveProduct;
import com.ssafy.backend.live.entity.LiveStatus;
import com.ssafy.backend.live.repository.LiveProductRepository;
import com.ssafy.backend.live.repository.LiveRepository;
import com.ssafy.backend.recommend.entity.PersonalizedLiveRecommendation;
import com.ssafy.backend.recommend.repository.PersonalizedLiveRecommendationRepository;
import com.ssafy.backend.recommend.service.PersonalizedRecommendationCacheService.RefreshOutcome;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.stream.Collectors;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.data.domain.PageRequest;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 개인화 라이브 추천 캐시(CH005, {@code docs/requests/BE/050})의 읽기·쓰기 단위. 추천 대상 라이브를
 * 모으고, 회원 1명의 캐시를 AI 결과로 교체한다. 회원 1명 = 트랜잭션 1개다
 * ({@link PersonalizedRecommendationCacheService}와 같은 방식).
 */
@Slf4j
@Service
@RequiredArgsConstructor
public class LiveRecommendationCacheService {

    /** AI에 요청할 라이브 수(계약 상한 50). 홈 최대 20건에 종료·취소로 빠질 여유분을 더했다. */
    static final int CANDIDATE_K = 30;
    /** AI 계약 상한: 요청당 라이브 수, 라이브당 편성 상품 수. */
    static final int LIVE_LIMIT = 200;
    static final int PRODUCT_LIMIT = 100;
    /** 예정 라이브는 이 기간 안에 시작하는 것만 추천 대상이다. */
    static final int SCHEDULED_WINDOW_DAYS = 7;

    private final LiveRepository liveRepository;
    private final LiveProductRepository liveProductRepository;
    private final RecommendSignalCollector signalCollector;
    private final AiClient aiClient;
    private final PersonalizedLiveRecommendationRepository recommendationRepository;

    /**
     * 추천 대상 라이브와 편성 상품. 진행 중(최근 시작순) 다음에 {@value #SCHEDULED_WINDOW_DAYS}일 안의
     * 예정(임박순)을 붙여 {@value #LIVE_LIMIT}개까지 담는다.
     *
     * <p>예정 라이브에 "예약 시각이 아직 안 지남" 조건을 걸지 않는다 — 예약 시각이 막 지나 자동 시작
     * ({@code LiveAutoStartScheduler})을 기다리는 방송이 한 주기 동안 캐시에서 빠지지 않게 하려는 것이다.
     * 편성 상품이 없는 라이브는 AI가 받지 않으므로(상품 1개 이상) 뺀다.
     */
    @Transactional(readOnly = true)
    public List<LiveLineup> loadLineups(LocalDateTime now) {
        PageRequest page = PageRequest.of(0, LIVE_LIMIT);
        List<Live> lives = new ArrayList<>(liveRepository.findByStatusOrderByStartedAtDesc(LiveStatus.LIVE, page));
        lives.addAll(liveRepository.findByStatusAndScheduledAtLessThanEqualOrderByScheduledAtAsc(
                LiveStatus.SCHEDULED, now.plusDays(SCHEDULED_WINDOW_DAYS), page));
        if (lives.isEmpty()) {
            return List.of();
        }

        Map<Long, List<LiveProduct>> productsByLiveId = liveProductRepository
                .findByLiveIdInAndRemovedAtIsNull(lives.stream().map(Live::getId).toList()).stream()
                .collect(Collectors.groupingBy(liveProduct -> liveProduct.getLive().getId()));

        List<LiveLineup> lineups = new ArrayList<>();
        int withProducts = 0;
        for (Live live : lives) {
            List<Long> productIds = productsByLiveId.getOrDefault(live.getId(), List.of()).stream()
                    .sorted(Comparator.comparing(LiveProduct::getSortOrder))
                    .map(LiveProduct::getProductId)
                    .distinct()
                    .limit(PRODUCT_LIMIT)
                    .toList();
            if (productIds.isEmpty()) {
                continue;
            }
            withProducts++;
            if (lineups.size() < LIVE_LIMIT) {
                lineups.add(new LiveLineup(live.getId(), live.getHost().getId(), productIds));
            }
        }
        if (withProducts > LIVE_LIMIT) {
            log.warn("라이브 추천 대상이 {}개라 앞 {}개만 보낸다(진행 중 우선, 그다음 임박순)", withProducts, LIVE_LIMIT);
        }
        return lineups;
    }

    /**
     * AI 호출이 실패하면 기존 캐시를 그대로 두고 {@link RefreshOutcome#FAILED}를 돌려준다 — 다음 주기가
     * 다시 계산한다. {@code strategy: none}이면 쓸 신호가 없다는 뜻이라 캐시를 지우기만 한다(홈은 폴백으로
     * 채운다). 본인이 호스트인 라이브는 요청에서 뺀다 — 어차피 서빙에서 빠질 것이 {@code k} 자리를
     * 차지하지 않게 한다.
     */
    @Transactional
    public RefreshOutcome refresh(Long memberId, List<LiveLineup> lineups, LocalDateTime computedAt) {
        List<PersonalizedLiveRecommendRequest.Live> lives = lineups.stream()
                .filter(lineup -> !Objects.equals(lineup.hostId(), memberId))
                .map(lineup -> new PersonalizedLiveRecommendRequest.Live(lineup.liveId(), lineup.productIds()))
                .toList();
        if (lives.isEmpty()) {
            // 추천할 남의 방송이 없다. AI는 라이브 0개를 받지 않으므로 부르지 않고 캐시만 비운다.
            recommendationRepository.deleteByMemberId(memberId);
            return RefreshOutcome.NONE;
        }

        PersonalizedLiveRecommendResponse response;
        try {
            response = aiClient.getPersonalizedLiveRecommendations(new PersonalizedLiveRecommendRequest(
                    signalCollector.collect(memberId).signals(), lives, CANDIDATE_K));
        } catch (Exception e) {
            log.warn("회원 {} 라이브 추천 계산 실패 - 기존 캐시 유지, 다음 주기에 재시도", memberId, e);
            return RefreshOutcome.FAILED;
        }
        if (response == null) {
            log.warn("회원 {} 라이브 추천 응답이 비어 있음 - 기존 캐시 유지", memberId);
            return RefreshOutcome.FAILED;
        }

        recommendationRepository.deleteByMemberId(memberId);
        if (response.isNone()) {
            return RefreshOutcome.NONE;
        }

        List<PersonalizedLiveRecommendResponse.Item> items = response.items() == null ? List.of() : response.items();
        List<PersonalizedLiveRecommendation> rows = new ArrayList<>(items.size());
        for (int rank = 0; rank < items.size(); rank++) {
            PersonalizedLiveRecommendResponse.Item item = items.get(rank);
            rows.add(PersonalizedLiveRecommendation.builder()
                    .memberId(memberId)
                    .liveId(item.liveId())
                    .score(item.score())
                    .rank(rank)
                    .matchedProductId(item.matchedProductId())
                    .anchorProductId(item.anchorProductId())
                    .anchorType(item.anchorType())
                    .computedAt(computedAt)
                    .build());
        }
        recommendationRepository.saveAll(rows);
        return RefreshOutcome.SUCCESS;
    }

    /** {@code threshold}보다 먼저 계산된 캐시를 지운다. 지운 행 수를 돌려준다. */
    @Transactional
    public int purgeComputedBefore(LocalDateTime threshold) {
        return recommendationRepository.deleteByComputedAtBefore(threshold);
    }

    /** 추천 대상 라이브 하나. 실행당 한 번 읽어 회원마다 재사용한다. */
    public record LiveLineup(Long liveId, Long hostId, List<Long> productIds) {
    }
}
