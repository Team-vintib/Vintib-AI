package com.ssafy.backend.home.dto.response;

import io.swagger.v3.oas.annotations.media.Schema;

/** 홈 추천 카드의 추천 근거(REC-001). */
public record RecommendationReasonResponse(

        @Schema(
                description = "추천 근거. BID·PURCHASE·TRYON·WISH는 그 행동을 한 상품(앵커)과 비슷해서 나온 개인화 추천이고, "
                        + "INTEREST(온보딩 관심 카테고리·브랜드), POPULAR(최근 30일 찜이 많음), LATEST(최신 등록)는 폴백이다",
                example = "BID",
                allowableValues = {"BID", "PURCHASE", "TRYON", "WISH", "INTEREST", "POPULAR", "LATEST"})
        String type,

        @Schema(description = "근거 상품 ID. 개인화 추천(BID·PURCHASE·TRYON·WISH)일 때만 값이 있고 그 외는 null", example = "101")
        Long anchorProductId,

        @Schema(description = "근거 상품 제목. 근거 상품이 삭제됐거나 폴백이면 null", example = "리바이스 501 데님")
        String anchorProductName
) {
}
