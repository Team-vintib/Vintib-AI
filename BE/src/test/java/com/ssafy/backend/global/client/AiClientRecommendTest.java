package com.ssafy.backend.global.client;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.hamcrest.Matchers.contains;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.jsonPath;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.method;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withNoContent;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withServiceUnavailable;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withSuccess;

import com.ssafy.backend.global.client.dto.PersonalizedLiveRecommendRequest;
import com.ssafy.backend.global.client.dto.PersonalizedLiveRecommendResponse;
import com.ssafy.backend.global.client.dto.PersonalizedRecommendRequest;
import com.ssafy.backend.global.client.dto.PersonalizedRecommendResponse;
import com.ssafy.backend.global.client.dto.RecommendCandidateSyncResponse;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpMethod;
import org.springframework.http.MediaType;
import org.springframework.test.web.client.MockRestServiceServer;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;

/**
 * 추천 AI 호출(CH004) — 요청이 AI 계약(snake_case, 오프셋 붙은 시각)대로 나가고 응답을 읽는지 본다.
 * 실제 직렬화를 거치도록 {@link MockRestServiceServer}를 RestClient에 붙인다.
 */
class AiClientRecommendTest {

    private MockRestServiceServer server;
    private AiClient aiClient;

    @BeforeEach
    void setUp() {
        RestClient.Builder builder = RestClient.builder().baseUrl("http://ai.test");
        server = MockRestServiceServer.bindTo(builder).build();
        aiClient = new AiClient(builder.build());
    }

    @Test
    void 후보_동기화는_상품_id를_PUT으로_보내고_응답을_읽는다() {
        server.expect(requestTo("http://ai.test/recommend/products/candidates"))
                .andExpect(method(HttpMethod.PUT))
                .andExpect(jsonPath("$.product_ids", contains(1, 2, 3)))
                .andRespond(withSuccess(
                        "{\"candidates\": 3, \"without_embedding\": 1}", MediaType.APPLICATION_JSON));

        RecommendCandidateSyncResponse response = aiClient.syncRecommendCandidates(List.of(1L, 2L, 3L));

        server.verify();
        assertThat(response.candidates()).isEqualTo(3);
        assertThat(response.withoutEmbedding()).isEqualTo(1);
    }

    @Test
    void 개인화_조회는_snake_case로_보내고_발생_시각에_오프셋을_붙인다() {
        server.expect(requestTo("http://ai.test/recommend/products/personalized"))
                .andExpect(method(HttpMethod.POST))
                .andExpect(jsonPath("$.signals[0].product_id").value(101))
                .andExpect(jsonPath("$.signals[0].type").value("BID"))
                .andExpect(jsonPath("$.signals[0].occurred_at").value("2026-12-01T21:00:00+09:00"))
                .andExpect(jsonPath("$.exclude_product_ids", contains(55, 56)))
                .andExpect(jsonPath("$.k").value(60))
                .andRespond(withSuccess("""
                        {
                          "strategy": "interaction",
                          "items": [
                            {"product_id": 7, "score": 0.83, "anchor_product_id": 101, "anchor_type": "BID"}
                          ],
                          "signal_coverage": {"received": 12, "embedded": 9}
                        }
                        """, MediaType.APPLICATION_JSON));

        OffsetDateTime occurredAt = OffsetDateTime.of(2026, 12, 1, 21, 0, 0, 0, ZoneOffset.ofHours(9));
        PersonalizedRecommendResponse response = aiClient.getPersonalizedRecommendations(
                new PersonalizedRecommendRequest(
                        List.of(new PersonalizedRecommendRequest.Signal(101L, "BID", occurredAt)),
                        List.of(55L, 56L),
                        60));

        server.verify();
        assertThat(response.isNone()).isFalse();
        assertThat(response.items()).containsExactly(
                new PersonalizedRecommendResponse.Item(7L, 0.83, 101L, "BID"));
        assertThat(response.signalCoverage()).isEqualTo(new PersonalizedRecommendResponse.SignalCoverage(12, 9));
    }

    @Test
    void 쓸_신호가_없으면_none_전략으로_읽힌다() {
        server.expect(requestTo("http://ai.test/recommend/products/personalized"))
                .andRespond(withSuccess("""
                        {"strategy": "none", "items": [], "signal_coverage": {"received": 0, "embedded": 0}}
                        """, MediaType.APPLICATION_JSON));

        PersonalizedRecommendResponse response = aiClient.getPersonalizedRecommendations(
                new PersonalizedRecommendRequest(List.of(), List.of(), 60));

        assertThat(response.isNone()).isTrue();
        assertThat(response.items()).isEmpty();
    }

    @Test
    void 라이브_추천_조회는_라이브와_편성_상품을_snake_case로_보내고_응답을_읽는다() {
        server.expect(requestTo("http://ai.test/recommend/lives/personalized"))
                .andExpect(method(HttpMethod.POST))
                .andExpect(jsonPath("$.signals[0].product_id").value(101))
                .andExpect(jsonPath("$.signals[0].type").value("WISH"))
                .andExpect(jsonPath("$.signals[0].occurred_at").value("2026-12-01T21:00:00+09:00"))
                .andExpect(jsonPath("$.lives[0].live_id").value(7))
                .andExpect(jsonPath("$.lives[0].product_ids", contains(33, 34, 35)))
                .andExpect(jsonPath("$.k").value(30))
                .andRespond(withSuccess("""
                        {
                          "strategy": "interaction",
                          "items": [
                            {"live_id": 7, "score": 0.91, "matched_product_id": 33,
                             "anchor_product_id": 101, "anchor_type": "WISH"}
                          ],
                          "signal_coverage": {"received": 12, "embedded": 9},
                          "lives_without_embedding": 2
                        }
                        """, MediaType.APPLICATION_JSON));

        OffsetDateTime occurredAt = OffsetDateTime.of(2026, 12, 1, 21, 0, 0, 0, ZoneOffset.ofHours(9));
        PersonalizedLiveRecommendResponse response = aiClient.getPersonalizedLiveRecommendations(
                new PersonalizedLiveRecommendRequest(
                        List.of(new PersonalizedRecommendRequest.Signal(101L, "WISH", occurredAt)),
                        List.of(new PersonalizedLiveRecommendRequest.Live(7L, List.of(33L, 34L, 35L))),
                        30));

        server.verify();
        assertThat(response.isNone()).isFalse();
        assertThat(response.items()).containsExactly(
                new PersonalizedLiveRecommendResponse.Item(7L, 0.91, 33L, 101L, "WISH"));
        assertThat(response.livesWithoutEmbedding()).isEqualTo(2);
    }

    @Test
    void 임베딩_삭제는_DELETE로_부르고_204면_끝난다() {
        server.expect(requestTo("http://ai.test/recommend/products/42/embedding"))
                .andExpect(method(HttpMethod.DELETE))
                .andRespond(withNoContent());

        aiClient.deleteProductEmbedding(42L);

        server.verify();
    }

    @Test
    void AI가_503이면_예외를_그대로_던진다() {
        server.expect(requestTo("http://ai.test/recommend/products/candidates"))
                .andRespond(withServiceUnavailable());

        assertThatThrownBy(() -> aiClient.syncRecommendCandidates(List.of(1L)))
                .isInstanceOf(RestClientException.class);
    }
}
