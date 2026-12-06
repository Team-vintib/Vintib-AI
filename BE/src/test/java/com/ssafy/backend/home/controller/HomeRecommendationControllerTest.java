package com.ssafy.backend.home.controller;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.ssafy.backend.auth.jwt.JwtTokenProvider;
import com.ssafy.backend.member.entity.Member;
import com.ssafy.backend.member.entity.MemberType;
import com.ssafy.backend.member.repository.MemberRepository;
import com.ssafy.backend.product.entity.Product;
import com.ssafy.backend.product.repository.CategoryRepository;
import com.ssafy.backend.product.repository.ProductRepository;
import com.ssafy.backend.recommend.entity.PersonalizedRecommendation;
import com.ssafy.backend.recommend.repository.PersonalizedRecommendationRepository;
import java.time.LocalDateTime;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.security.web.FilterChainProxy;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.web.context.WebApplicationContext;

/**
 * 홈 개인화 추천 API(CH004 2단계) — 인증·size 검증·응답 형태.
 *
 * <p>실제 시큐리티 필터 체인을 끼운다. {@code @WebMvcTest}·{@code @AutoConfigureMockMvc}는 Spring Boot 4
 * 모듈러 테스트에서 쓸 수 없어 다른 홈 컨트롤러 테스트처럼 {@code webAppContextSetup}으로 구성한다.
 */
@SpringBootTest
class HomeRecommendationControllerTest {

    @Autowired
    private WebApplicationContext context;

    @Autowired
    private FilterChainProxy springSecurityFilterChain;

    @Autowired
    private JwtTokenProvider jwtTokenProvider;

    @Autowired
    private MemberRepository memberRepository;

    @Autowired
    private ProductRepository productRepository;

    @Autowired
    private CategoryRepository categoryRepository;

    @Autowired
    private PersonalizedRecommendationRepository recommendationRepository;

    private MockMvc mockMvc;
    private Member viewer;

    @BeforeEach
    void setUp() {
        mockMvc = MockMvcBuilders.webAppContextSetup(context)
                .addFilters(springSecurityFilterChain)
                .build();
        viewer = Member.builder()
                .email("recommend-viewer-" + UUID.randomUUID() + "@example.com")
                .password("encoded")
                .name("조회자")
                .build();
        // 온보딩 미완료 회원은 OnboardingRequiredFilter에 막힌다 — 실제 흐름처럼 완료시켜 둔다.
        viewer.completeOnboarding(MemberType.GENERAL);
        viewer = memberRepository.save(viewer);
    }

    private String bearer() {
        return "Bearer " + jwtTokenProvider.createAccessToken(viewer.getId(), viewer.getEmail());
    }

    private Product 판매중_상품(Member seller, String title) {
        Product product = Product.builder()
                .seller(seller)
                .categoryId(categoryRepository.findAll().get(0).getId())
                .title(title)
                .build();
        product.registerDirectSale(45_000L);
        return productRepository.save(product);
    }

    @Test
    void 미인증이면_401을_반환한다() throws Exception {
        mockMvc.perform(get("/api/home/recommendations"))
                .andExpect(status().isUnauthorized());
    }

    @Test
    void size가_1보다_작거나_20보다_크면_400을_반환한다() throws Exception {
        mockMvc.perform(get("/api/home/recommendations").param("size", "0").header("Authorization", bearer()))
                .andExpect(status().isBadRequest());
        mockMvc.perform(get("/api/home/recommendations").param("size", "21").header("Authorization", bearer()))
                .andExpect(status().isBadRequest());
    }

    @Test
    void 개인화_캐시가_있으면_카드와_추천_근거를_함께_반환한다() throws Exception {
        Member seller = memberRepository.save(Member.builder()
                .email("recommend-seller-" + UUID.randomUUID() + "@example.com")
                .password("encoded")
                .name("판매자")
                .build());
        Product 추천 = 판매중_상품(seller, "버버리 트렌치코트");
        Product 앵커 = 판매중_상품(seller, "리바이스 501 데님");
        recommendationRepository.save(PersonalizedRecommendation.builder()
                .memberId(viewer.getId())
                .productId(추천.getId())
                .score(0.83)
                .rank(0)
                .anchorProductId(앵커.getId())
                .anchorType("BID")
                .computedAt(LocalDateTime.now())
                .build());

        mockMvc.perform(get("/api/home/recommendations").param("size", "1").header("Authorization", bearer()))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.success").value(true))
                .andExpect(jsonPath("$.data.items.length()").value(1))
                .andExpect(jsonPath("$.data.items[0].product.productId").value(추천.getId()))
                .andExpect(jsonPath("$.data.items[0].product.name").value("버버리 트렌치코트"))
                .andExpect(jsonPath("$.data.items[0].product.isWished").value(false))
                .andExpect(jsonPath("$.data.items[0].reason.type").value("BID"))
                .andExpect(jsonPath("$.data.items[0].reason.anchorProductId").value(앵커.getId()))
                .andExpect(jsonPath("$.data.items[0].reason.anchorProductName").value("리바이스 501 데님"))
                .andExpect(jsonPath("$.error").doesNotExist());
    }
}
