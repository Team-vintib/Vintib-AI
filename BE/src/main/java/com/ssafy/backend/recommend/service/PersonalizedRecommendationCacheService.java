package com.ssafy.backend.recommend.service;

import com.ssafy.backend.global.client.AiClient;
import com.ssafy.backend.global.client.dto.PersonalizedRecommendRequest;
import com.ssafy.backend.global.client.dto.PersonalizedRecommendResponse;
import com.ssafy.backend.recommend.entity.PersonalizedRecommendation;
import com.ssafy.backend.recommend.repository.PersonalizedRecommendationRepository;
import com.ssafy.backend.recommend.service.RecommendSignalCollector.CollectedSignals;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.List;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 회원 1명의 개인화 추천 캐시를 AI 결과로 교체한다(CH004, {@code docs/requests/BE/047} 2.3).
 * 회원 1명 = 트랜잭션 1개다({@code SimilarProductCacheService}와 같은 방식).
 */
@Slf4j
@Service
@RequiredArgsConstructor
public class PersonalizedRecommendationCacheService {

    /** AI에 요청할 후보 수. 홈 서빙이 판매상태·본인·찜·판매자 상한으로 거르고도 남을 여유분이다. */
    static final int CANDIDATE_K = 60;

    private final RecommendSignalCollector signalCollector;
    private final AiClient aiClient;
    private final PersonalizedRecommendationRepository recommendationRepository;

    /**
     * AI 호출이 실패하면 기존 캐시를 그대로 두고 {@link RefreshOutcome#FAILED}를 돌려준다 — 하루 묵은
     * 추천이 빈 추천보다 낫고, 다음 배치가 다시 계산한다. {@code strategy: none}이면 쓸 신호가 없다는
     * 뜻이라 캐시를 지우기만 한다(홈은 폴백으로 채운다).
     */
    @Transactional
    public RefreshOutcome refresh(Long memberId, LocalDateTime computedAt) {
        CollectedSignals collected = signalCollector.collect(memberId);

        PersonalizedRecommendResponse response;
        try {
            response = aiClient.getPersonalizedRecommendations(new PersonalizedRecommendRequest(
                    collected.signals(), collected.excludeProductIds(), CANDIDATE_K));
        } catch (Exception e) {
            log.warn("회원 {} 개인화 추천 계산 실패 - 기존 캐시 유지, 다음 배치에 재시도", memberId, e);
            return RefreshOutcome.FAILED;
        }
        if (response == null) {
            log.warn("회원 {} 개인화 추천 응답이 비어 있음 - 기존 캐시 유지", memberId);
            return RefreshOutcome.FAILED;
        }

        recommendationRepository.deleteByMemberId(memberId);
        if (response.isNone()) {
            return RefreshOutcome.NONE;
        }

        List<PersonalizedRecommendResponse.Item> items = response.items() == null ? List.of() : response.items();
        List<PersonalizedRecommendation> rows = new ArrayList<>(items.size());
        for (int rank = 0; rank < items.size(); rank++) {
            PersonalizedRecommendResponse.Item item = items.get(rank);
            rows.add(PersonalizedRecommendation.builder()
                    .memberId(memberId)
                    .productId(item.productId())
                    .score(item.score())
                    .rank(rank)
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

    public enum RefreshOutcome {
        /** 캐시를 새 결과로 교체했다. */
        SUCCESS,
        /** 쓸 신호가 없어 캐시를 지웠다. */
        NONE,
        /** AI 호출이 실패해 기존 캐시를 그대로 뒀다. */
        FAILED
    }
}
