package com.ssafy.backend.home.dto.response;

import io.swagger.v3.oas.annotations.media.Schema;
import java.util.List;

/** 홈 개인화 추천 응답(REC-001). */
public record HomeRecommendationResponse(

        @Schema(description = "추천 상품. 앞쪽일수록 우선한다. 최대 size건이며, 노출할 상품이 모자라면 그보다 적을 수 있다")
        List<HomeRecommendationItemResponse> items
) {
}
