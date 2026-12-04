package com.ssafy.backend.home.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyCollection;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.BDDMockito.given;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.mock;

import com.ssafy.backend.home.dto.response.HomeRecommendationItemResponse;
import com.ssafy.backend.home.dto.response.HomeRecommendationResponse;
import com.ssafy.backend.home.dto.response.ProductCardResponse;
import com.ssafy.backend.home.repository.HomeProductQueryRepository;
import com.ssafy.backend.member.entity.Member;
import com.ssafy.backend.member.entity.MemberInterestBrand;
import com.ssafy.backend.member.repository.MemberInterestBrandRepository;
import com.ssafy.backend.member.repository.MemberInterestCategoryRepository;
import com.ssafy.backend.product.entity.Brand;
import com.ssafy.backend.product.entity.Product;
import com.ssafy.backend.product.entity.SaleStatus;
import com.ssafy.backend.product.repository.CategoryRepository;
import com.ssafy.backend.recommend.entity.PersonalizedRecommendation;
import com.ssafy.backend.recommend.repository.PersonalizedRecommendationRepository;
import java.time.LocalDateTime;
import java.util.Arrays;
import java.util.Collection;
import java.util.List;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.data.domain.Pageable;
import org.springframework.test.util.ReflectionTestUtils;

/** 홈 개인화 추천 서빙(CH004 2단계, 047 4절) — 거르기, 판매자 상한, 폴백 순서, 앵커 이름. */
@ExtendWith(MockitoExtension.class)
class HomeRecommendationServiceTest {

    private static final Long MEMBER_ID = 1L;
    private static final LocalDateTime BASE = LocalDateTime.of(2026, 12, 1, 12, 0);

    @Mock
    private PersonalizedRecommendationRepository recommendationRepository;

    @Mock
    private HomeProductQueryRepository productQueryRepository;

    @Mock
    private MemberInterestCategoryRepository interestCategoryRepository;

    @Mock
    private MemberInterestBrandRepository interestBrandRepository;

    @Mock
    private CategoryRepository categoryRepository;

    @Mock
    private ProductCardAssembler productCardAssembler;

    private HomeRecommendationService service;
    private Member me;
    private Member sellerA;
    private Member sellerB;

    @BeforeEach
    void setUp() {
        service = new HomeRecommendationService(
                recommendationRepository, productQueryRepository, interestCategoryRepository,
                interestBrandRepository, categoryRepository, productCardAssembler);
        me = 회원(MEMBER_ID);
        sellerA = 회원(10L);
        sellerB = 회원(20L);

        // 기본값: 캐시·찜·폴백 모두 비어 있다. 테스트마다 필요한 것만 덮어쓴다.
        lenient().when(productQueryRepository.findWishedProductIds(MEMBER_ID)).thenReturn(List.of());
        lenient().when(recommendationRepository.findByMemberIdOrderByRankAsc(MEMBER_ID)).thenReturn(List.of());
        lenient().when(interestCategoryRepository.findByMember_Id(MEMBER_ID)).thenReturn(List.of());
        lenient().when(interestBrandRepository.findByMember_Id(MEMBER_ID)).thenReturn(List.of());
        lenient().when(productQueryRepository.findPopularProductIds(any(), eq(SaleStatus.ON_SALE), any(Pageable.class)))
                .thenReturn(List.of());
        lenient().when(productQueryRepository.findBySaleStatusOrderByCreatedAtDesc(
                        eq(SaleStatus.ON_SALE), any(Pageable.class)))
                .thenReturn(List.of());
        lenient().when(productQueryRepository.findByIdIn(anyCollection())).thenReturn(List.of());
        // 카드는 상품 ID만 채운 것으로 대신한다 — 순서가 유지되는지만 보면 된다.
        lenient().when(productCardAssembler.toCards(anyList(), eq(MEMBER_ID))).thenAnswer(invocation -> {
            List<Product> products = invocation.getArgument(0);
            return products.stream().map(product -> 카드(product.getId())).toList();
        });
    }

    private static Member 회원(Long id) {
        Member member = Member.builder().email(id + "@example.com").password("encoded").name("회원" + id).build();
        ReflectionTestUtils.setField(member, "id", id);
        return member;
    }

    private static Product 판매중(Long id, Member seller) {
        Product product = Product.builder().seller(seller).categoryId(5L).title("상품" + id).build();
        product.registerDirectSale(10_000L);
        ReflectionTestUtils.setField(product, "id", id);
        ReflectionTestUtils.setField(product, "createdAt", BASE.minusMinutes(id));
        return product;
    }

    private static ProductCardResponse 카드(Long productId) {
        return new ProductCardResponse(productId, null, null, null, "NORMAL", "ON_SALE", 10_000L, false,
                null, null, false, null, null);
    }

    private static PersonalizedRecommendation 캐시(Long productId, int rank, Long anchorProductId) {
        return PersonalizedRecommendation.builder()
                .memberId(MEMBER_ID)
                .productId(productId)
                .score(0.8)
                .rank(rank)
                .anchorProductId(anchorProductId)
                .anchorType("BID")
                .computedAt(BASE)
                .build();
    }

    private void 상품_로드(Product... products) {
        given(productQueryRepository.findByIdIn(anyCollection())).willAnswer(invocation -> {
            Collection<Long> ids = invocation.getArgument(0);
            return Arrays.stream(products).filter(product -> ids.contains(product.getId())).toList();
        });
    }

    private static List<Long> 상품_ID(HomeRecommendationResponse response) {
        return response.items().stream().map(item -> item.product().productId()).toList();
    }

    @Test
    void 팔린_삭제된_본인_찜한_상품이_빠진다() {
        Product 팔림 = 판매중(1L, sellerA);
        팔림.markSold();
        Product 본인 = 판매중(3L, me);
        Product 찜함 = 판매중(4L, sellerA);
        Product 정상 = 판매중(5L, sellerB);
        // 2번은 삭제돼 로드되지 않는다.
        given(recommendationRepository.findByMemberIdOrderByRankAsc(MEMBER_ID)).willReturn(List.of(
                캐시(1L, 0, 100L), 캐시(2L, 1, 100L), 캐시(3L, 2, 100L), 캐시(4L, 3, 100L), 캐시(5L, 4, 100L)));
        given(productQueryRepository.findWishedProductIds(MEMBER_ID)).willReturn(List.of(4L));
        상품_로드(팔림, 본인, 찜함, 정상);

        HomeRecommendationResponse response = service.getRecommendations(MEMBER_ID, 8);

        assertThat(상품_ID(response)).containsExactly(5L);
        assertThat(response.items().get(0).reason().type()).isEqualTo("BID");
    }

    @Test
    void 한_판매자의_상품은_2건까지만_담는다() {
        Product a1 = 판매중(1L, sellerA);
        Product a2 = 판매중(2L, sellerA);
        Product a3 = 판매중(3L, sellerA);
        Product b1 = 판매중(4L, sellerB);
        given(recommendationRepository.findByMemberIdOrderByRankAsc(MEMBER_ID)).willReturn(List.of(
                캐시(1L, 0, null), 캐시(2L, 1, null), 캐시(3L, 2, null), 캐시(4L, 3, null)));
        상품_로드(a1, a2, a3, b1);
        // 폴백 최신순에도 sellerA 상품이 또 있지만 상한 때문에 들어오지 않는다.
        given(productQueryRepository.findBySaleStatusOrderByCreatedAtDesc(eq(SaleStatus.ON_SALE), any(Pageable.class)))
                .willReturn(List.of(판매중(5L, sellerA)));

        HomeRecommendationResponse response = service.getRecommendations(MEMBER_ID, 8);

        assertThat(상품_ID(response)).containsExactly(1L, 2L, 4L);
    }

    @Test
    void 개인화가_모자라면_INTEREST_POPULAR_LATEST_순으로_채운다() {
        Product 관심 = 판매중(1L, sellerA);
        Product 인기 = 판매중(2L, sellerB);
        Product 최신 = 판매중(3L, 회원(30L));

        MemberInterestBrand interest = mock(MemberInterestBrand.class);
        Brand brand = mock(Brand.class);
        given(brand.getName()).willReturn("LEVI'S");
        given(interest.getBrand()).willReturn(brand);
        given(interestBrandRepository.findByMember_Id(MEMBER_ID)).willReturn(List.of(interest));
        given(productQueryRepository.findByBrandNamesIgnoreCase(
                        eq(List.of("levi's")), eq(SaleStatus.ON_SALE), any(Pageable.class)))
                .willReturn(List.of(관심));
        given(productQueryRepository.findPopularProductIds(any(), eq(SaleStatus.ON_SALE), any(Pageable.class)))
                .willReturn(List.of(2L, 1L));
        상품_로드(관심, 인기);
        given(productQueryRepository.findBySaleStatusOrderByCreatedAtDesc(eq(SaleStatus.ON_SALE), any(Pageable.class)))
                .willReturn(List.of(인기, 최신));

        HomeRecommendationResponse response = service.getRecommendations(MEMBER_ID, 3);

        assertThat(상품_ID(response)).containsExactly(1L, 2L, 3L);
        assertThat(response.items()).extracting(item -> item.reason().type())
                .containsExactly("INTEREST", "POPULAR", "LATEST");
        assertThat(response.items()).allSatisfy(item -> {
            assertThat(item.reason().anchorProductId()).isNull();
            assertThat(item.reason().anchorProductName()).isNull();
        });
    }

    @Test
    void 앵커_상품이_삭제됐으면_앵커_이름이_null이다() {
        Product 추천1 = 판매중(1L, sellerA);
        Product 추천2 = 판매중(2L, sellerB);
        Product 앵커 = 판매중(100L, sellerB);
        given(recommendationRepository.findByMemberIdOrderByRankAsc(MEMBER_ID)).willReturn(List.of(
                캐시(1L, 0, 100L), 캐시(2L, 1, 999L)));
        // 999번 앵커는 삭제돼 로드되지 않는다.
        상품_로드(추천1, 추천2, 앵커);

        HomeRecommendationResponse response = service.getRecommendations(MEMBER_ID, 2);

        List<HomeRecommendationItemResponse> items = response.items();
        assertThat(items.get(0).reason().anchorProductId()).isEqualTo(100L);
        assertThat(items.get(0).reason().anchorProductName()).isEqualTo("상품100");
        assertThat(items.get(1).reason().anchorProductId()).isEqualTo(999L);
        assertThat(items.get(1).reason().anchorProductName()).isNull();
    }
}
