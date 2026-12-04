package com.ssafy.backend.recommend.service;

import com.ssafy.backend.global.client.AiClient;
import com.ssafy.backend.product.service.ProductDeletedEvent;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Component;
import org.springframework.transaction.event.TransactionPhase;
import org.springframework.transaction.event.TransactionalEventListener;
import org.springframework.web.client.RestClientException;

/**
 * 상품이 삭제되면 AI 추천용 의류 임베딩을 지운다(CH004 3단계, 요청 049 5번).
 *
 * <p>{@code ChatRagDocumentCleanupHook}과 같은 이유로 커밋 후에 부른다 — 트랜잭션 안에서 HTTP를
 * 부르면 AI 응답을 기다리는 동안 DB 커넥션을 쥐고, 롤백된 삭제에도 임베딩이 지워질 수 있다.
 *
 * <p>실패해도 로그만 남긴다. 상품 삭제는 이미 끝났고, 삭제된 상품은 다음 야간 배치의 후보
 * 동기화에서 빠지므로 추천·유사 상품에는 나오지 않는다. AI 쪽은 멱등이라 재시도가 필요해지면
 * 그대로 다시 불러도 된다.
 */
@Slf4j
@Component
@RequiredArgsConstructor
public class ProductEmbeddingCleanupHook {

    private final AiClient aiClient;

    @TransactionalEventListener(phase = TransactionPhase.AFTER_COMMIT, fallbackExecution = true)
    public void deleteEmbeddingAfterCommit(ProductDeletedEvent event) {
        try {
            aiClient.deleteProductEmbedding(event.productId());
        } catch (RestClientException e) {
            log.warn("상품 임베딩 삭제 실패(productId={}): {}", event.productId(), e.getMessage());
        }
    }
}
