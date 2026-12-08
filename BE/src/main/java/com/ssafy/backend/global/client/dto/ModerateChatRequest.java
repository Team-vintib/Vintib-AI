package com.ssafy.backend.global.client.dto;

import com.fasterxml.jackson.annotation.JsonProperty;
import java.time.LocalDateTime;

/**
 * {@code POST /chat/moderate} 요청. 필드명은 AI 쪽 계약(AI/app/chat/schemas.py의
 * {@code ModerateRequest})을 그대로 따른다 — snake_case로 직렬화해야 한다.
 *
 * <p>{@code currentProductId}는 방송에서 지금 소개 중인 상품이다(CH007). AI가 상품 이름 없는 질문을
 * 어느 상품에 대한 것으로 볼지 정하는 데 쓴다. 소개 중인 상품이 없으면 {@code null}.
 */
public record ModerateChatRequest(
        @JsonProperty("live_id") Long liveId,
        @JsonProperty("message_id") Long messageId,
        @JsonProperty("user_id") Long userId,
        String content,
        @JsonProperty("sent_at") LocalDateTime sentAt,
        @JsonProperty("current_product_id") Long currentProductId) {
}
