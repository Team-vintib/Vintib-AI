package com.ssafy.backend.home.dto.response;

import io.swagger.v3.oas.annotations.media.Schema;

/** 홈 추천 라이브 카드의 추천 근거(REC-001, CH005). */
public record LiveRecommendationReasonResponse(

        @Schema(
                description = "추천 근거. BID·PURCHASE·TRYON·WISH는 그 행동을 한 상품(앵커)과 같거나 비슷한 상품이 편성돼 "
                        + "나온 개인화 추천이고, FOLLOWING(팔로우한 판매자의 방송), LIVE_NOW(진행 중인 방송), "
                        + "UPCOMING(곧 시작할 예정 방송)은 폴백이다",
                example = "WISH",
                allowableValues = {"BID", "PURCHASE", "TRYON", "WISH", "FOLLOWING", "LIVE_NOW", "UPCOMING"})
        String type,

        @Schema(
                description = "근거 상품과 편성 상품의 관계. EXACT는 근거 상품 그 자체가 이 방송에 편성된 것(\"찜한 상품이 나오는 "
                        + "방송\"), SIMILAR는 근거 상품과 비슷한 상품이 편성된 것(\"찜한 상품과 비슷한 상품이 나오는 방송\")이다. "
                        + "폴백이면 null",
                example = "EXACT",
                allowableValues = {"EXACT", "SIMILAR"},
                nullable = true)
        String matchType,

        @Schema(description = "근거 상품 ID(회원이 찜·시착·입찰·구매한 상품). 폴백이면 null", example = "101", nullable = true)
        Long anchorProductId,

        @Schema(description = "근거 상품 제목. 근거 상품이 삭제됐거나 폴백이면 null", example = "리바이스 501 데님", nullable = true)
        String anchorProductName,

        @Schema(
                description = "이 방송에 편성된 상품 중 회원 취향에 가장 잘 맞는 상품 ID. matchType이 EXACT면 anchorProductId와 "
                        + "같다. 폴백이면 null",
                example = "101",
                nullable = true)
        Long matchedProductId,

        @Schema(description = "편성 상품 제목. 그 상품이 삭제됐거나 폴백이면 null", example = "리바이스 501 데님", nullable = true)
        String matchedProductName
) {
}
