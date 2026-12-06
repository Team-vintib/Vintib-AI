package com.ssafy.backend.recommend.service;

import static org.assertj.core.api.Assertions.assertThatCode;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.BDDMockito.willThrow;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;

import com.ssafy.backend.global.exception.CustomException;
import com.ssafy.backend.member.entity.Member;
import com.ssafy.backend.member.repository.MemberRepository;
import com.ssafy.backend.product.entity.Product;
import com.ssafy.backend.product.repository.CategoryRepository;
import com.ssafy.backend.product.repository.ProductRepository;
import com.ssafy.backend.recommend.event.RecommendSignalChangedEvent;
import com.ssafy.backend.social.service.WishService;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.ApplicationEventPublisher;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * 추천 신호 이벤트 → 갱신 예약이 <b>커밋 후에만</b> 일어나는지 실제 트랜잭션으로 본다(CH006).
 *
 * <p>테스트에 {@code @Transactional}을 걸지 않는다 — 걸면 커밋이 일어나지 않아 AFTER_COMMIT 리스너를
 * 확인할 수 없다. 예약기는 목으로 바꿔 AI·스레드를 쓰지 않는다.
 */
@SpringBootTest
class RecommendRefreshListenerIntegrationTest {

    @MockitoBean
    private RecommendRefreshScheduler refreshScheduler;

    @Autowired
    private ApplicationEventPublisher eventPublisher;

    @Autowired
    private PlatformTransactionManager transactionManager;

    @Autowired
    private WishService wishService;

    @Autowired
    private MemberRepository memberRepository;

    @Autowired
    private ProductRepository productRepository;

    @Autowired
    private CategoryRepository categoryRepository;

    @Test
    void 찜이_커밋되면_찜한_회원을_예약하고_실패한_찜은_예약하지_않는다() {
        Member seller = saveMember("판매자");
        Member wisher = saveMember("찜한 회원");
        Product product = Product.builder()
                .seller(seller)
                .categoryId(categoryRepository.findAll().get(0).getId())
                .title("찜할 상품")
                .build();
        product.registerDirectSale(30_000L);
        productRepository.save(product);

        wishService.wish(wisher.getId(), product.getId());
        verify(refreshScheduler).request(wisher.getId());

        // 이미 찜한 상품 — 예외로 롤백되므로 더 예약하지 않는다.
        assertThatThrownBy(() -> wishService.wish(wisher.getId(), product.getId()))
                .isInstanceOf(CustomException.class);
        verify(refreshScheduler, times(1)).request(wisher.getId());

        wishService.unwish(wisher.getId(), product.getId());
        verify(refreshScheduler, times(2)).request(wisher.getId());
    }

    private Member saveMember(String name) {
        return memberRepository.save(Member.builder()
                .email("recommend-refresh-" + UUID.randomUUID() + "@example.com")
                .password("encoded")
                .name(name)
                .build());
    }

    @Test
    void 행동이_커밋되기_전에는_예약하지_않고_커밋된_뒤에_그_회원을_예약한다() {
        TransactionTemplate transaction = new TransactionTemplate(transactionManager);

        transaction.executeWithoutResult(status -> {
            eventPublisher.publishEvent(new RecommendSignalChangedEvent(42L));
            verify(refreshScheduler, never()).request(anyLong());
        });

        verify(refreshScheduler).request(42L);
    }

    @Test
    void 행동이_롤백되면_예약하지_않는다() {
        TransactionTemplate transaction = new TransactionTemplate(transactionManager);

        transaction.executeWithoutResult(status -> {
            eventPublisher.publishEvent(new RecommendSignalChangedEvent(43L));
            status.setRollbackOnly();
        });

        verify(refreshScheduler, never()).request(anyLong());
    }

    @Test
    void 예약이_예외로_실패해도_이미_커밋된_행동은_예외_없이_끝난다() {
        willThrow(new IllegalStateException("queue broken")).given(refreshScheduler).request(44L);
        TransactionTemplate transaction = new TransactionTemplate(transactionManager);

        assertThatCode(() -> transaction.executeWithoutResult(
                status -> eventPublisher.publishEvent(new RecommendSignalChangedEvent(44L))))
                .doesNotThrowAnyException();

        verify(refreshScheduler).request(44L);
    }

    @Test
    void 트랜잭션_밖에서_발행해도_바로_예약한다() {
        eventPublisher.publishEvent(new RecommendSignalChangedEvent(45L));

        verify(refreshScheduler).request(45L);
    }
}
