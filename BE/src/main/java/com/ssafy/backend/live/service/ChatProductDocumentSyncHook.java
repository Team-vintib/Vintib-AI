package com.ssafy.backend.live.service;

import com.ssafy.backend.live.port.ProductQueryPort.ProductCard;
import com.ssafy.backend.product.service.ProductDeletedEvent;
import com.ssafy.backend.product.service.ProductUpdatedEvent;
import java.util.List;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;
import org.springframework.transaction.event.TransactionPhase;
import org.springframework.transaction.event.TransactionalEventListener;

/**
 * 편성된 상품을 고치거나 지우면 그 방송의 채팅 근거 문서를 맞춘다(CH007).
 *
 * <p>seed는 편성 때 한 번만 간다. 그런데 상품은 DRAFT·ON_SALE·AUCTION_SCHEDULED이면 방송 중에도 고칠 수
 * 있어서, 고친 뒤에도 AI가 옛 가격·치수로 답하게 된다. 그래서 수정이 커밋되면 같은 seed를 다시 보낸다
 * (AI가 방송·상품으로 덮어쓴다). 상품을 지우면 그 상품 문서를 지운다.
 *
 * <p>대상은 아직 끝나지 않은 방송(SCHEDULED/LIVE)뿐이다 — 끝난 방송의 문서는 종료 때 이미 지워진다
 * ({@link ChatRagDocumentCleanupHook}). 커밋 후에 부르는 이유도 그 훅과 같다. 실패는
 * {@link LiveProductService}가 로그만 남기고 삼킨다.
 */
@Component
@RequiredArgsConstructor
public class ChatProductDocumentSyncHook {

    private final LiveProductService liveProductService;

    @TransactionalEventListener(phase = TransactionPhase.AFTER_COMMIT, fallbackExecution = true)
    public void reseedAfterUpdate(ProductUpdatedEvent event) {
        List<Long> liveIds = liveProductService.findOpenLiveIds(event.productId());
        if (liveIds.isEmpty()) {
            return;
        }
        ProductCard card = liveProductService.findCard(event.productId());
        liveIds.forEach(liveId -> liveProductService.seedChatRagDocument(liveId, card));
    }

    @TransactionalEventListener(phase = TransactionPhase.AFTER_COMMIT, fallbackExecution = true)
    public void removeAfterDelete(ProductDeletedEvent event) {
        liveProductService.findOpenLiveIds(event.productId())
                .forEach(liveId -> liveProductService.deleteChatProduct(liveId, event.productId()));
    }
}
