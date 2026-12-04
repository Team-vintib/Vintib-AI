package com.ssafy.backend.recommend.service;

import static org.assertj.core.api.Assertions.assertThatCode;
import static org.mockito.BDDMockito.willThrow;
import static org.mockito.Mockito.verify;

import com.ssafy.backend.global.client.AiClient;
import com.ssafy.backend.product.service.ProductDeletedEvent;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.web.client.ResourceAccessException;

/** 상품 삭제 후 AI 임베딩 삭제 훅(CH004 3단계) — AI 실패가 밖으로 새지 않는다. */
@ExtendWith(MockitoExtension.class)
class ProductEmbeddingCleanupHookTest {

    @Mock
    private AiClient aiClient;

    @Test
    void AI_호출이_실패해도_예외를_삼키고_로그만_남긴다() {
        ProductEmbeddingCleanupHook hook = new ProductEmbeddingCleanupHook(aiClient);
        willThrow(new ResourceAccessException("AI down")).given(aiClient).deleteProductEmbedding(7L);

        assertThatCode(() -> hook.deleteEmbeddingAfterCommit(new ProductDeletedEvent(7L)))
                .doesNotThrowAnyException();
        verify(aiClient).deleteProductEmbedding(7L);
    }
}
