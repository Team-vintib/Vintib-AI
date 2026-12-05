package com.ssafy.backend.home.dto.response;

import io.swagger.v3.oas.annotations.media.Schema;

/** 홈 추천 라이브 한 건 — 기존 라이브 카드에 추천 근거를 붙인다(REC-001, CH005). */
public record HomeLiveRecommendationItemResponse(

        @Schema(description = "라이브 카드. 홈·팔로잉과 같은 형태다")
        LiveCardResponse live,

        @Schema(description = "추천 근거")
        LiveRecommendationReasonResponse reason
) {
}
