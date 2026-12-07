package com.ssafy.backend.product.service;

/**
 * 상품 정보가 수정됐다. {@link ProductCommandService#updateProduct}가 트랜잭션 안에서 발행한다(CH007).
 *
 * <p>{@link ProductDeletedEvent}와 같은 이유로 둔다 — 상품 서비스가 라이브·AI를 직접 부르지 않게 한다.
 * 받는 쪽은 커밋 후({@code @TransactionalEventListener(AFTER_COMMIT)})에 처리한다.
 */
public record ProductUpdatedEvent(Long productId) {
}
