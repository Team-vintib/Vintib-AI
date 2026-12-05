package com.ssafy.backend.home.dto.response;

import io.swagger.v3.oas.annotations.media.Schema;
import java.util.List;

/** 홈 개인화 라이브 추천 응답(REC-001, CH005). */
public record HomeLiveRecommendationResponse(

        @Schema(description = "추천 라이브. 앞쪽일수록 우선한다. 최대 size건이며, 진행 중·예정 방송이 모자라면 그보다 적거나 "
                + "빈 배열일 수 있다")
        List<HomeLiveRecommendationItemResponse> items
) {
}
