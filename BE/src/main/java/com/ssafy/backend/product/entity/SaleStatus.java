package com.ssafy.backend.product.entity;

import java.util.Collections;
import java.util.EnumSet;
import java.util.Set;

public enum SaleStatus {
    DRAFT,
    ON_SALE,
    AUCTION_SCHEDULED,
    AUCTION_IN_PROGRESS,
    SOLD;

    /**
     * 구매자에게 노출되는 판매상태(정찰제 판매 중·경매 예정·경매 진행 중). 유사 상품 캐시·추천
     * 후보 동기화·개인화 추천이 같은 기준을 쓴다.
     *
     * <p>DRAFT(미공개)는 애초에 노출되지 않고, SOLD는 판매가 끝나 추천할 실익이 없다.
     * {@link EnumSet}이라 순회 순서는 선언 순서(ON_SALE → AUCTION_SCHEDULED → AUCTION_IN_PROGRESS)다.
     */
    public static final Set<SaleStatus> LISTED =
            Collections.unmodifiableSet(EnumSet.of(ON_SALE, AUCTION_SCHEDULED, AUCTION_IN_PROGRESS));
}
