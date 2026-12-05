package com.ssafy.backend.global.client.dto;

import com.fasterxml.jackson.annotation.JsonProperty;
import java.util.List;

/**
 * {@code POST /recommend/lives/personalized} 요청(AI, CH043). 회원 식별자는 보내지 않는다.
 *
 * @param signals 0~100건. 상품 추천({@link PersonalizedRecommendRequest})에 보내는 것과 같다
 * @param lives 1~200개. {@code live_id}가 겹치면 AI가 422로 거절한다
 * @param k 1~50
 */
public record PersonalizedLiveRecommendRequest(
        List<PersonalizedRecommendRequest.Signal> signals,
        List<Live> lives,
        int k) {

    /** @param productIds 편성 상품 1~100개 */
    public record Live(
            @JsonProperty("live_id") Long liveId,
            @JsonProperty("product_ids") List<Long> productIds) {
    }
}
