package com.ssafy.backend.global.client.dto;

import com.fasterxml.jackson.annotation.JsonProperty;
import java.util.List;

/**
 * {@code PUT /recommend/products/candidates} 요청(AI, CH035). 지금 노출 가능한 상품 id 전체를
 * 보낸다 — AI는 보낸 id만 추천 후보로 남긴다(전체 교체). 1~200,000건이고 빈 배열은 422다.
 */
public record RecommendCandidateSyncRequest(@JsonProperty("product_ids") List<Long> productIds) {
}
