package com.ssafy.backend.global.client.dto;

import com.fasterxml.jackson.annotation.JsonProperty;
import java.time.OffsetDateTime;
import java.util.List;

/**
 * {@code POST /recommend/products/personalized} 요청(AI, CH035). 회원 식별자는 보내지 않는다 —
 * AI는 신호만 보고 계산한다.
 *
 * @param signals 0~100건. 같은 상품에 여러 유형이 있으면 AI가 가장 강한 것 하나만 쓴다
 * @param excludeProductIds 0~500건. 결과에서 뺄 상품
 * @param k 1~200
 */
public record PersonalizedRecommendRequest(
        List<Signal> signals,
        @JsonProperty("exclude_product_ids") List<Long> excludeProductIds,
        int k) {

    /**
     * @param type {@code PURCHASE} / {@code BID} / {@code TRYON} / {@code WISH}
     * @param occurredAt <b>오프셋을 붙여 보낸다.</b> 오프셋이 없으면 AI는 UTC로 읽는다
     */
    public record Signal(
            @JsonProperty("product_id") Long productId,
            String type,
            @JsonProperty("occurred_at") OffsetDateTime occurredAt) {
    }
}
