package com.ssafy.backend.home.controller;

import com.ssafy.backend.global.response.ApiResponse;
import com.ssafy.backend.home.dto.response.HomeRecommendationResponse;
import com.ssafy.backend.home.service.HomeRecommendationService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.Parameter;
import io.swagger.v3.oas.annotations.responses.ApiResponses;
import io.swagger.v3.oas.annotations.security.SecurityRequirement;
import io.swagger.v3.oas.annotations.tags.Tag;
import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import lombok.RequiredArgsConstructor;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.validation.annotation.Validated;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

@Tag(name = "홈(Home)", description = "홈 화면 콘텐츠 조회 API")
@Validated
@RestController
@RequestMapping("/api/home")
@RequiredArgsConstructor
public class HomeRecommendationController {

    private final HomeRecommendationService homeRecommendationService;

    @Operation(summary = "홈 개인화 추천 조회",
            description = "로그인한 회원에게 추천 상품 카드를 추천 근거와 함께 반환한다. 야간 배치가 계산해 둔 개인화 추천을 "
                    + "먼저 쓰고, 모자라면 관심사(INTEREST) → 인기(POPULAR) → 최신(LATEST) 순으로 채운다. 팔린·삭제된 상품, "
                    + "본인 상품, 찜한 상품은 빠지고 한 판매자의 상품은 2건까지만 담는다.")
    @SecurityRequirement(name = "bearerAuth")
    @ApiResponses({
            @io.swagger.v3.oas.annotations.responses.ApiResponse(responseCode = "200", description = "조회 성공"),
            @io.swagger.v3.oas.annotations.responses.ApiResponse(responseCode = "400", description = "범위를 벗어난 size"),
            @io.swagger.v3.oas.annotations.responses.ApiResponse(responseCode = "401", description = "인증 필요")
    })
    @GetMapping("/recommendations")
    public ResponseEntity<ApiResponse<HomeRecommendationResponse>> getRecommendations(
            Authentication authentication,
            @Parameter(description = "추천 개수(1~20)", example = "8")
            @RequestParam(defaultValue = "8") @Min(1) @Max(20) int size) {
        Long memberId = (Long) authentication.getPrincipal();
        return ResponseEntity.ok(ApiResponse.success(homeRecommendationService.getRecommendations(memberId, size)));
    }
}
