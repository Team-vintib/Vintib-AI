package com.ssafy.backend.live.service;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.ssafy.backend.live.port.ProductQueryPort.ProductCard;
import com.ssafy.backend.product.service.ProductDeletedEvent;
import com.ssafy.backend.product.service.ProductUpdatedEvent;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

/** 편성된 상품을 고치거나 지운 뒤 채팅 근거 문서를 맞추는지(CH007). */
@ExtendWith(MockitoExtension.class)
class ChatProductDocumentSyncHookTest {

    private static final Long PRODUCT_ID = 5L;

    @Mock
    private LiveProductService liveProductService;

    @InjectMocks
    private ChatProductDocumentSyncHook hook;

    @Test
    void 수정된_상품이_편성된_방송마다_seed를_다시_보낸다() {
        ProductCard card = new ProductCard(PRODUCT_ID, "니트", null, 39000L, "DIRECT_SALE", "ON_SALE",
                null, null, null, null, null, "M", "navy", null);
        when(liveProductService.findOpenLiveIds(PRODUCT_ID)).thenReturn(List.of(10L, 11L));
        when(liveProductService.findCard(PRODUCT_ID)).thenReturn(card);

        hook.reseedAfterUpdate(new ProductUpdatedEvent(PRODUCT_ID));

        verify(liveProductService).seedChatRagDocument(10L, card);
        verify(liveProductService).seedChatRagDocument(11L, card);
    }

    @Test
    void 편성되지_않은_상품을_고치면_아무것도_보내지_않는다() {
        when(liveProductService.findOpenLiveIds(PRODUCT_ID)).thenReturn(List.of());

        hook.reseedAfterUpdate(new ProductUpdatedEvent(PRODUCT_ID));

        verify(liveProductService, never()).findCard(anyLong());
        verify(liveProductService, never()).seedChatRagDocument(anyLong(), any());
    }

    @Test
    void 상품을_지우면_편성된_방송에서_그_상품_문서를_지운다() {
        when(liveProductService.findOpenLiveIds(PRODUCT_ID)).thenReturn(List.of(10L));

        hook.removeAfterDelete(new ProductDeletedEvent(PRODUCT_ID));

        verify(liveProductService).deleteChatProduct(10L, PRODUCT_ID);
    }
}
