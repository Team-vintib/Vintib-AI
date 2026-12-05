package com.ssafy.backend.recommend.event;

/**
 * 회원의 추천 신호(구매·입찰·시착·찜)가 바뀌었다(CH006). 행동을 처리하는 서비스가 트랜잭션 안에서 발행한다.
 *
 * <p>발행하는 쪽은 추천 갱신을 모른다 — 받는 쪽({@code RecommendRefreshListener})이 커밋 후에 그 회원의
 * 추천 캐시 갱신을 예약한다. 롤백된 행동은 아무것도 예약하지 않는다.
 */
public record RecommendSignalChangedEvent(Long memberId) {
}
