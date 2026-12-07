package com.ssafy.backend.global.client;

import static org.springframework.test.web.client.match.MockRestRequestMatchers.jsonPath;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.method;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withNoContent;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withSuccess;

import com.ssafy.backend.global.client.dto.SeedChatDocumentRequest;
import java.time.LocalDateTime;
import java.util.Map;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpMethod;
import org.springframework.http.MediaType;
import org.springframework.test.web.client.MockRestServiceServer;
import org.springframework.web.client.RestClient;

/**
 * 채팅 에이전트용 AI 호출(CH007) — 필드 seed·판정 요청이 AI 계약(snake_case)대로 나가는지 본다.
 * 필드명이 어긋나면 AI는 그 필드를 버리거나 422로 거절하므로 실제 직렬화를 거쳐 확인한다.
 */
class AiClientChatAgentTest {

    private MockRestServiceServer server;
    private AiClient aiClient;

    @BeforeEach
    void setUp() {
        RestClient.Builder builder = RestClient.builder().baseUrl("http://ai.test");
        server = MockRestServiceServer.bindTo(builder).build();
        aiClient = new AiClient(builder.build());
    }

    @Test
    void 필드_seed는_snake_case로_보내고_값이_없는_필드는_뺀다() {
        server.expect(requestTo("http://ai.test/chat/lives/3/documents"))
                .andExpect(method(HttpMethod.POST))
                .andExpect(jsonPath("$.product_id").value(5))
                .andExpect(jsonPath("$.title").value("리바이스 501"))
                .andExpect(jsonPath("$.condition_grade").value("A"))
                .andExpect(jsonPath("$.measurements.허리").value(76))
                .andExpect(jsonPath("$.price").value(45000))
                .andExpect(jsonPath("$.sale_type").value("DIRECT_SALE"))
                .andExpect(jsonPath("$.size_label").value("32"))
                .andExpect(jsonPath("$.color").value("blue"))
                .andExpect(jsonPath("$.defect_summary").value("밑단 해짐"))
                .andExpect(jsonPath("$.brand").doesNotExist())
                .andExpect(jsonPath("$.description").doesNotExist())
                .andExpect(jsonPath("$.content").doesNotExist())
                .andRespond(withSuccess());

        aiClient.seedChatRagDocument(3L, new SeedChatDocumentRequest(
                5L, "리바이스 501", null, "A", null, Map.of("허리", 76), 45000L, "DIRECT_SALE",
                "32", "blue", "밑단 해짐", null));

        server.verify();
    }

    @Test
    void 판정_요청은_소개_중인_상품을_current_product_id로_보낸다() {
        server.expect(requestTo("http://ai.test/chat/moderate"))
                .andExpect(method(HttpMethod.POST))
                .andExpect(jsonPath("$.live_id").value(3))
                .andExpect(jsonPath("$.current_product_id").value(5))
                .andRespond(withSuccess(
                        "{\"verdict\": \"NORMAL\", \"action\": \"PASS\", \"reason\": \"clean\"}",
                        MediaType.APPLICATION_JSON));

        aiClient.moderateChatMessage(3L, 10L, 2L, "사이즈 몇이에요?", LocalDateTime.of(2026, 12, 7, 20, 0), 5L);

        server.verify();
    }

    @Test
    void 편성_해제는_상품_문서_삭제_경로로_보낸다() {
        server.expect(requestTo("http://ai.test/chat/lives/3/products/5"))
                .andExpect(method(HttpMethod.DELETE))
                .andRespond(withNoContent());

        aiClient.deleteChatProduct(3L, 5L);

        server.verify();
    }
}
