package com.ssafy.backend.home.dto.response;

import io.swagger.v3.oas.annotations.media.Schema;

/** 홈 추천 한 건 — 기존 상품 카드에 추천 근거를 붙인다(REC-001). */
public record HomeRecommendationItemResponse(

        @Schema(description = "상품 카드. 홈·팔로잉과 같은 형태다")
        ProductCardResponse product,

        @Schema(description = "추천 근거")
        RecommendationReasonResponse reason
) {
}
