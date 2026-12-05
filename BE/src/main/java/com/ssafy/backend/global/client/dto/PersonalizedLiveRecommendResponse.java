package com.ssafy.backend.global.client.dto;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import com.fasterxml.jackson.annotation.JsonProperty;
import java.util.List;

/**
 * {@code POST /recommend/lives/personalized} 응답(AI, CH043). {@code items} 순서가 추천 순위다.
 * 점수를 못 낸 라이브는 {@code items}에 없다.
 *
 * @param strategy {@code interaction}, 또는 쓸 신호가 없을 때 {@code none}(그때 {@code items}는 빈 배열)
 * @param livesWithoutEmbedding 편성 상품에 임베딩이 하나도 없는 라이브 수
 */
@JsonIgnoreProperties(ignoreUnknown = true)
public record PersonalizedLiveRecommendResponse(
        String strategy,
        List<Item> items,
        @JsonProperty("signal_coverage") PersonalizedRecommendResponse.SignalCoverage signalCoverage,
        @JsonProperty("lives_without_embedding") int livesWithoutEmbedding) {

    public boolean isNone() {
        return PersonalizedRecommendResponse.STRATEGY_NONE.equals(strategy);
    }

    /**
     * {@code matchedProductId}는 그 라이브에서 가장 잘 맞는 편성 상품, {@code anchor*}는 그 상품과
     * 가장 가까운 회원 신호다. 둘의 상품이 같으면 "찜한 상품이 나오는 방송"이다.
     */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record Item(
            @JsonProperty("live_id") Long liveId,
            Double score,
            @JsonProperty("matched_product_id") Long matchedProductId,
            @JsonProperty("anchor_product_id") Long anchorProductId,
            @JsonProperty("anchor_type") String anchorType) {
    }
}
