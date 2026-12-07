package com.ssafy.backend.global.client.dto;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.annotation.JsonProperty;
import java.util.Map;

/**
 * {@code POST /chat/lives/{liveId}/documents} 요청 — 반복질문·채팅 에이전트 근거 문서를 채운다
 * (-571, CH024). BE가 상품 편성 시점과 편성된 상품을 고친 뒤에 호출한다.
 *
 * <p><b>필드 seed(CH007).</b> 예전에는 BE가 상품 정보를 한 줄 문장({@code content})으로 이어 붙여
 * 보냈다. 이제는 필드를 나눠 보내고, 같은 형식의 문장은 AI가 만든다 — 문장에 없던 사이즈 표기·색상·
 * 하자로도 답할 수 있게 하려는 것이다. AI는 (방송, {@code product_id})로 덮어쓴다. 필드명은 AI 쪽 계약
 * (AI/app/chat/schemas.py의 {@code SeedDocumentRequest})을 따른다. 값이 없는 필드는 보내지 않는다.
 *
 * @param measurements 부위 → cm
 * @param saleType     {@code DIRECT_SALE} / {@code AUCTION}
 * @param color        FE 색상 id(소문자, 예: {@code black})
 * @param defectSummary 하자 목록을 ", "로 이은 한 줄
 */
@JsonInclude(JsonInclude.Include.NON_NULL)
public record SeedChatDocumentRequest(
        @JsonProperty("product_id") Long productId,
        String title,
        String brand,
        @JsonProperty("condition_grade") String conditionGrade,
        String material,
        Map<String, Integer> measurements,
        Long price,
        @JsonProperty("sale_type") String saleType,
        @JsonProperty("size_label") String sizeLabel,
        String color,
        @JsonProperty("defect_summary") String defectSummary,
        String description) {
}
