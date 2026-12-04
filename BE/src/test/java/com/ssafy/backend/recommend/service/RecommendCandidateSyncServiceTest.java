package com.ssafy.backend.recommend.service;

import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.BDDMockito.given;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;

import com.ssafy.backend.global.client.AiClient;
import com.ssafy.backend.global.client.dto.RecommendCandidateSyncResponse;
import com.ssafy.backend.product.entity.SaleStatus;
import com.ssafy.backend.product.repository.ProductRepository;
import java.util.List;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

/** 추천 후보 동기화(CH004) — 노출 상품 전체를 보내고, 0건이면 부르지 않는다. */
@ExtendWith(MockitoExtension.class)
class RecommendCandidateSyncServiceTest {

    @Mock
    private ProductRepository productRepository;

    @Mock
    private AiClient aiClient;

    private RecommendCandidateSyncService service;

    @BeforeEach
    void setUp() {
        service = new RecommendCandidateSyncService(productRepository, aiClient);
    }

    @Test
    void 노출_상품_id_전체를_AI에_보낸다() {
        given(productRepository.findIdsBySaleStatusIn(SaleStatus.LISTED)).willReturn(List.of(1L, 2L, 3L));
        given(aiClient.syncRecommendCandidates(List.of(1L, 2L, 3L)))
                .willReturn(new RecommendCandidateSyncResponse(3, 1));

        service.sync();

        verify(aiClient).syncRecommendCandidates(List.of(1L, 2L, 3L));
    }

    @Test
    void 노출_상품이_없으면_AI를_부르지_않는다() {
        given(productRepository.findIdsBySaleStatusIn(SaleStatus.LISTED)).willReturn(List.of());

        service.sync();

        verify(aiClient, never()).syncRecommendCandidates(anyList());
    }
}
