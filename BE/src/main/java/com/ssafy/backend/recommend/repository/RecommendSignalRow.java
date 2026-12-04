package com.ssafy.backend.recommend.repository;

import java.time.LocalDateTime;

/** 신호 조회 결과 한 줄 — 상품과 그 상품에 대한 마지막 행동 시각. JPQL {@code select new}로 채운다. */
public record RecommendSignalRow(Long productId, LocalDateTime occurredAt) {
}
