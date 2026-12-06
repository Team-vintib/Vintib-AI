package com.ssafy.backend.recommend.service;

import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import org.springframework.stereotype.Component;

/**
 * 회원 단위 추천 캐시 갱신 잠금(CH006 4절). 한 회원의 상품·라이브 추천 캐시를 두 곳에서 동시에 교체하지 않게
 * 한다 — 두 캐시 갱신은 "회원 행 전부 삭제 → 새 행 저장"이고 {@code (member_id, rank)} 유일 제약이 없어서,
 * 겹치면 행이 두 벌 남을 수 있다.
 *
 * <p>행동 직후 갱신({@link RecommendRefreshScheduler}), 상품 배치, 라이브 배치(야간·30분)가 같이 쓴다.
 * 기다리지 않는다(못 얻으면 호출한 쪽이 건너뛰거나 다시 예약한다). 재진입은 안 된다. 메모리 잠금이라
 * backend 1대 전제다.
 */
@Component
public class RecommendMemberLock {

    private final Set<Long> locked = ConcurrentHashMap.newKeySet();

    /** 잠금을 얻으면 {@code true}. 이미 누가 쥐고 있으면 {@code false}. */
    public boolean tryLock(Long memberId) {
        return locked.add(memberId);
    }

    public void unlock(Long memberId) {
        locked.remove(memberId);
    }
}
