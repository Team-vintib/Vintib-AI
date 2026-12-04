package com.ssafy.backend.recommend.entity;

/**
 * 개인화 추천에 보내는 행동 신호 유형(AI 계약 {@code type}, CH004). 이름이 그대로 AI로 나가고,
 * AI가 돌려주는 {@code anchor_type}도 이 값 중 하나다.
 */
public enum RecommendSignalType {
    /** 구매·낙찰(취소·환불 제외). */
    PURCHASE,
    /** 입찰했으나 낙찰받지 못한 경매. 낙찰받은 경매는 주문이 생겨 {@link #PURCHASE}로 잡힌다. */
    BID,
    /** 성공한 AI 시착(삭제 제외). */
    TRYON,
    /** 찜. */
    WISH
}
