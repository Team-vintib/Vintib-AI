package com.ssafy.backend.recommend.service;

import com.ssafy.backend.recommend.service.PersonalizedRecommendationCacheService.RefreshOutcome;
import java.time.LocalDateTime;
import java.util.Set;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Component;

/**
 * 개인화 추천 캐시 배치(CH004). 최근 {@value #SIGNAL_WINDOW_DAYS}일 안에 신호가 있는 회원마다 캐시를
 * 다시 계산하고, 끝에 {@value #RETENTION_DAYS}일 지난 캐시를 지운다. 스스로 스케줄되지 않고
 * {@link RecommendationNightlyJob}이 부른다.
 */
@Slf4j
@Component
@RequiredArgsConstructor
public class PersonalizedRecommendationBatch {

    static final int SIGNAL_WINDOW_DAYS = 90;
    static final int RETENTION_DAYS = 7;

    private final RecommendSignalCollector signalCollector;
    private final PersonalizedRecommendationCacheService cacheService;
    private final RecommendMemberLock memberLock;

    public void refreshAll() {
        LocalDateTime now = LocalDateTime.now();
        Set<Long> memberIds = signalCollector.findTargetMemberIds(now.minusDays(SIGNAL_WINDOW_DAYS));
        log.info("개인화 추천 캐시 배치 시작 - 대상 {}명", memberIds.size());

        int succeeded = 0;
        int none = 0;
        int failed = 0;
        int skipped = 0;
        for (Long memberId : memberIds) {
            if (!memberLock.tryLock(memberId)) {
                // 행동 직후 갱신(CH006)이 이 회원을 지금 최신 신호로 계산하고 있다.
                skipped++;
                continue;
            }
            try {
                RefreshOutcome outcome = cacheService.refresh(memberId, now);
                switch (outcome) {
                    case SUCCESS -> succeeded++;
                    case NONE -> none++;
                    case FAILED -> failed++;
                }
            } catch (Exception e) {
                // 회원 하나의 실패(DB 오류 등)가 배치 전체를 멈추면 안 된다. 다음 배치 때 다시 시도한다.
                failed++;
                log.warn("회원 {} 개인화 추천 캐시 갱신 중 예외 - 스킵", memberId, e);
            } finally {
                memberLock.unlock(memberId);
            }
        }

        // 신호가 90일 밖으로 밀려나 대상에서 빠진 회원의 캐시가 영원히 남지 않게 한다. 이번에 계산한
        // 행은 computed_at = now라 지워지지 않는다.
        int purged = cacheService.purgeComputedBefore(now.minusDays(RETENTION_DAYS));
        log.info("개인화 추천 캐시 배치 종료 - 대상 {}명, 성공 {}, none {}, 실패 {}, 갱신 중이라 건너뜀 {}, 오래된 캐시 정리 {}행",
                memberIds.size(), succeeded, none, failed, skipped, purged);
    }
}
