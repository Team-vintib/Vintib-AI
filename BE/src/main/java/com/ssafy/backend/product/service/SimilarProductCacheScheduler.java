package com.ssafy.backend.product.service;

import com.ssafy.backend.product.entity.SaleStatus;
import com.ssafy.backend.product.repository.ProductRepository;
import java.util.List;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Component;

/**
 * 유사 상품 캐시 배치 갱신(CH034). 노출 대상 상품마다 {@link SimilarProductCacheService}로
 * AI 유사 상품 후보를 미리 계산해 캐시에 채운다 — 상품 상세 조회(서빙 경로)는 이 캐시만 읽고
 * AI를 직접 호출하지 않는다.
 *
 * <p><b>스스로 스케줄되지 않는다.</b> 추천 후보 동기화가 먼저 돌아야 AI가 팔린 상품을 유사 상품
 * 후보에서 거르므로, 03:00 cron은 {@code recommend.service.RecommendationNightlyJob}이 쥐고
 * 후보 동기화 → 이 배치 → 개인화 캐시 순서로 부른다(CH004).
 */
@Slf4j
@Component
@RequiredArgsConstructor
public class SimilarProductCacheScheduler {

    private final ProductRepository productRepository;
    private final SimilarProductCacheService cacheService;

    /**
     * 노출 상품({@link SaleStatus#LISTED}) 전체의 캐시를 갱신한다. SOLD는 대상에서 빠지지만, 이미
     * 계산돼 있던 캐시가 남아 있어도 서빙 시점의 실시간 판매상태 필터링이 걸러낸다.
     */
    public void refreshAll() {
        List<Long> productIds = productRepository.findIdsBySaleStatusIn(SaleStatus.LISTED);
        log.info("유사 상품 캐시 배치 시작 - 대상 {}건", productIds.size());

        int succeeded = 0;
        for (Long productId : productIds) {
            try {
                cacheService.refreshCache(productId);
                succeeded++;
            } catch (Exception e) {
                // 상품 하나의 실패가 배치 전체를 멈추면 안 된다. 다음 배치 때 다시 시도한다.
                log.warn("상품 {} 유사 상품 캐시 갱신 중 예외 - 스킵", productId, e);
            }
        }
        log.info("유사 상품 캐시 배치 종료 - 성공 {}/{}건", succeeded, productIds.size());
    }
}
