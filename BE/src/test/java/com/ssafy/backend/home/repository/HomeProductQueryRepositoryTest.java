package com.ssafy.backend.home.repository;

import static org.assertj.core.api.Assertions.assertThat;

import com.ssafy.backend.member.entity.Member;
import com.ssafy.backend.member.repository.MemberRepository;
import com.ssafy.backend.product.entity.Product;
import com.ssafy.backend.product.entity.SaleStatus;
import com.ssafy.backend.product.repository.CategoryRepository;
import com.ssafy.backend.product.repository.ProductRepository;
import com.ssafy.backend.social.entity.Wish;
import com.ssafy.backend.social.repository.WishRepository;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.data.domain.PageRequest;
import org.springframework.transaction.annotation.Transactional;

/**
 * 홈 추천 폴백 질의(CH004 2단계)가 실제 DB에서 의도대로 거르고 정렬하는지 본다. 다른 테스트가 남긴
 * 행이 섞여 있으므로 이 테스트가 심은 상품만 골라 확인한다. 끝나면 되돌린다.
 */
@SpringBootTest
@Transactional
class HomeProductQueryRepositoryTest {

    private static final PageRequest MANY = PageRequest.of(0, 1_000);

    @Autowired
    private HomeProductQueryRepository productQueryRepository;

    @Autowired
    private MemberRepository memberRepository;

    @Autowired
    private ProductRepository productRepository;

    @Autowired
    private CategoryRepository categoryRepository;

    @Autowired
    private WishRepository wishRepository;

    private Member seller;
    private Long categoryId;

    @BeforeEach
    void setUp() {
        seller = 회원();
        categoryId = categoryRepository.findAll().get(0).getId();
    }

    private Member 회원() {
        return memberRepository.save(Member.builder()
                .email("home-query-" + UUID.randomUUID() + "@example.com")
                .password("encoded")
                .name("회원")
                .build());
    }

    private Product 판매중(String title, String brand) {
        Product product = Product.builder().seller(seller).categoryId(categoryId).title(title).brand(brand).build();
        product.registerDirectSale(10_000L);
        return productRepository.save(product);
    }

    private void 찜(Product product, int count) {
        for (int i = 0; i < count; i++) {
            wishRepository.save(Wish.builder().member(회원()).product(product).build());
        }
    }

    @Test
    void 인기_상품은_찜_수가_많은_순이고_삭제된_상품은_빠진다() {
        Product 많음 = 판매중("찜 3건", null);
        Product 적음 = 판매중("찜 1건", null);
        Product 삭제 = 판매중("찜 5건이지만 삭제", null);
        찜(많음, 3);
        찜(적음, 1);
        찜(삭제, 5);
        삭제.softDelete();
        productRepository.save(삭제);
        Set<Long> mine = Set.of(많음.getId(), 적음.getId(), 삭제.getId());

        List<Long> ids = productQueryRepository.findPopularProductIds(
                LocalDateTime.now().minusDays(30), SaleStatus.ON_SALE, MANY);

        assertThat(ids.stream().filter(mine::contains).toList()).containsExactly(많음.getId(), 적음.getId());
    }

    @Test
    void 관심_브랜드는_대소문자를_무시하고_완전_일치로_찾는다() {
        Product 일치 = 판매중("리바이스 501", "Levi's");
        Product 부분일치 = 판매중("리바이스 정품 아님", "Levi's Vintage");

        List<Product> products = productQueryRepository.findByBrandNamesIgnoreCase(
                List.of("levi's"), SaleStatus.ON_SALE, MANY);

        assertThat(products).extracting(Product::getId).contains(일치.getId()).doesNotContain(부분일치.getId());
    }
}
