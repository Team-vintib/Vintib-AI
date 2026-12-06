package com.ssafy.backend.recommend.service;

import com.ssafy.backend.global.client.AiClient;
import com.ssafy.backend.global.client.dto.RecommendCandidateSyncResponse;
import com.ssafy.backend.product.entity.SaleStatus;
import com.ssafy.backend.product.repository.ProductRepository;
import java.util.List;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Component;

/**
 * AI 추천 후보 동기화(CH004). 지금 노출 중인 상품 id 전체를 AI에 보내, 유사 상품·개인화 추천이
 * 팔린·삭제된 상품을 후보에서 빼게 한다. 그래서 야간 잡에서 두 캐시보다 먼저 돈다.
 *
 * <p>AI 호출 예외는 그대로 던진다 — {@link RecommendationNightlyJob}이 잡아 로그를 남기고 다음
 * 단계로 넘어간다.
 */
@Slf4j
@Component
@RequiredArgsConstructor
public class RecommendCandidateSyncService {

    private final ProductRepository productRepository;
    private final AiClient aiClient;

    public void sync() {
        List<Long> productIds = productRepository.findIdsBySaleStatusIn(SaleStatus.LISTED);
        if (productIds.isEmpty()) {
            // 빈 목록은 AI가 422로 거절한다. 후보를 비우는 수단이 없으니 그대로 둔다.
            log.info("추천 후보 동기화 생략 - 노출 상품 0건");
            return;
        }
        RecommendCandidateSyncResponse response = aiClient.syncRecommendCandidates(productIds);
        // without_embedding이 크면 임베딩 백필(AI/scripts/backfill_garment_embeddings.py)이 필요하다는 신호다.
        log.info("추천 후보 동기화 완료 - 전송 {}건, 후보 {}건, 임베딩 없음 {}건",
                productIds.size(), response.candidates(), response.withoutEmbedding());
    }
}
