package com.ssafy.backend.recommend.service;

import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;

import com.ssafy.backend.global.client.AiClient;
import com.ssafy.backend.member.entity.Member;
import com.ssafy.backend.member.repository.MemberRepository;
import com.ssafy.backend.product.entity.Product;
import com.ssafy.backend.product.repository.CategoryRepository;
import com.ssafy.backend.product.repository.ProductRepository;
import com.ssafy.backend.product.service.ProductCommandService;
import com.ssafy.backend.product.service.ProductDeletedEvent;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.ApplicationEventPublisher;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * 상품 삭제 → AI 임베딩 삭제가 <b>커밋 후에만</b> 일어나는지 실제 트랜잭션으로 본다(CH004 3단계).
 *
 * <p>테스트에 {@code @Transactional}을 걸지 않는다 — 걸면 커밋이 일어나지 않아 AFTER_COMMIT 리스너를
 * 확인할 수 없다.
 */
@SpringBootTest
class ProductEmbeddingCleanupHookIntegrationTest {

    @MockitoBean
    private AiClient aiClient;

    @Autowired
    private ProductCommandService productCommandService;

    @Autowired
    private ApplicationEventPublisher eventPublisher;

    @Autowired
    private PlatformTransactionManager transactionManager;

    @Autowired
    private MemberRepository memberRepository;

    @Autowired
    private ProductRepository productRepository;

    @Autowired
    private CategoryRepository categoryRepository;

    @Test
    void 상품을_삭제하면_커밋_후_AI_임베딩_삭제를_부른다() {
        Member seller = memberRepository.save(Member.builder()
                .email("embedding-cleanup-" + UUID.randomUUID() + "@example.com")
                .password("encoded")
                .name("판매자")
                .build());
        Product product = productRepository.save(Product.builder()
                .seller(seller)
                .categoryId(categoryRepository.findAll().get(0).getId())
                .title("삭제할 상품")
                .build());

        productCommandService.deleteProduct(seller.getId(), product.getId());

        verify(aiClient).deleteProductEmbedding(product.getId());
    }

    @Test
    void 트랜잭션이_커밋되기_전에는_부르지_않고_롤백되면_끝까지_부르지_않는다() {
        TransactionTemplate transaction = new TransactionTemplate(transactionManager);

        transaction.executeWithoutResult(status -> {
            eventPublisher.publishEvent(new ProductDeletedEvent(-1L));
            verify(aiClient, never()).deleteProductEmbedding(-1L);
            status.setRollbackOnly();
        });

        verify(aiClient, never()).deleteProductEmbedding(-1L);
    }
}
