package com.ssafy.backend.global.client.dto;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import com.fasterxml.jackson.annotation.JsonProperty;
import java.util.List;

/**
 * {@code POST /recommend/products/personalized} 응답(AI, CH035). {@code items} 순서가 추천
 * 순위이고 {@code score}는 참고용이다.
 *
 * @param strategy {@code interaction}, 또는 쓸 신호가 없을 때 {@code none}(그때 {@code items}는 빈 배열)
 */
@JsonIgnoreProperties(ignoreUnknown = true)
public record PersonalizedRecommendResponse(
        String strategy,
        List<Item> items,
        @JsonProperty("signal_coverage") SignalCoverage signalCoverage) {

    /** 쓸 신호가 없다는 뜻의 {@code strategy} 값. 에러가 아니다 — 홈이 폴백으로 채운다. */
    public static final String STRATEGY_NONE = "none";

    public boolean isNone() {
        return STRATEGY_NONE.equals(strategy);
    }

    /** {@code anchor*}는 추천 근거("입찰했던 ○○와 비슷한 상품")다. */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record Item(
            @JsonProperty("product_id") Long productId,
            Double score,
            @JsonProperty("anchor_product_id") Long anchorProductId,
            @JsonProperty("anchor_type") String anchorType) {
    }

    /** {@code received}: 신호에 담긴 서로 다른 상품 수, {@code embedded}: 그중 임베딩이 있는 수. */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record SignalCoverage(int received, int embedded) {
    }
}
