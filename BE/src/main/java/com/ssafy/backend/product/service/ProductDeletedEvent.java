package com.ssafy.backend.product.service;

/**
 * 상품이 삭제(soft delete)됐다. {@link ProductCommandService#deleteProduct}가 트랜잭션 안에서 발행한다.
 *
 * <p>상품 삭제에 딸린 외부 정리(AI 추천 임베딩 삭제 등)를 상품 서비스가 직접 부르지 않게 하려는
 * 것이다 — 받는 쪽은 커밋 후({@code @TransactionalEventListener(AFTER_COMMIT)})에 처리한다.
 */
public record ProductDeletedEvent(Long productId) {
}
