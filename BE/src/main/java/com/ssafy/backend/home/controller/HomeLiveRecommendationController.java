package com.ssafy.backend.home.controller;

import com.ssafy.backend.global.response.ApiResponse;
import com.ssafy.backend.home.dto.response.HomeLiveRecommendationResponse;
import com.ssafy.backend.home.service.HomeLiveRecommendationService;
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
public class HomeLiveRecommendationController {

    private final HomeLiveRecommendationService homeLiveRecommendationService;

    @Operation(summary = "홈 개인화 라이브 추천 조회",
            description = "로그인한 회원에게 추천 라이브 카드를 추천 근거와 함께 반환한다. 미리 계산해 둔 개인화 추천(야간 + 30분 "
                    + "주기 갱신)을 먼저 쓰고, 모자라면 팔로우한 판매자의 방송(FOLLOWING) → 진행 중(LIVE_NOW) → "
                    + "예정(UPCOMING) 순으로 채운다. 종료·취소된 방송과 본인 방송은 빠진다. 홈 조회(`/api/home`)의 "
                    + "liveNow·scheduledLives와는 별개 목록이다.")
    @SecurityRequirement(name = "bearerAuth")
    @ApiResponses({
            @io.swagger.v3.oas.annotations.responses.ApiResponse(responseCode = "200", description = "조회 성공"),
            @io.swagger.v3.oas.annotations.responses.ApiResponse(responseCode = "400", description = "범위를 벗어난 size"),
            @io.swagger.v3.oas.annotations.responses.ApiResponse(responseCode = "401", description = "인증 필요")
    })
    @GetMapping("/live-recommendations")
    public ResponseEntity<ApiResponse<HomeLiveRecommendationResponse>> getLiveRecommendations(
            Authentication authentication,
            @Parameter(description = "추천 개수(1~20)", example = "8")
            @RequestParam(defaultValue = "8") @Min(1) @Max(20) int size) {
        Long memberId = (Long) authentication.getPrincipal();
        return ResponseEntity.ok(
                ApiResponse.success(homeLiveRecommendationService.getRecommendations(memberId, size)));
    }
}
