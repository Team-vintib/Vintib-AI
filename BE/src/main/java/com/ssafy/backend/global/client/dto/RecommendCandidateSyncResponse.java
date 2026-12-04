package com.ssafy.backend.global.client.dto;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import com.fasterxml.jackson.annotation.JsonProperty;

/**
 * {@code PUT /recommend/products/candidates} 응답(AI, CH035). {@code withoutEmbedding}은 후보 중
 * 의류 임베딩이 없는 상품 수다 — 크면 임베딩 백필이 필요하다는 신호다.
 */
@JsonIgnoreProperties(ignoreUnknown = true)
public record RecommendCandidateSyncResponse(
        int candidates, @JsonProperty("without_embedding") int withoutEmbedding) {
}
