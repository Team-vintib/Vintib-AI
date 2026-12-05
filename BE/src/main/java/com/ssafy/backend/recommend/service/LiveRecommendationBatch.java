package com.ssafy.backend.recommend.service;

import com.ssafy.backend.recommend.service.LiveRecommendationCacheService.LiveLineup;
import com.ssafy.backend.recommend.service.PersonalizedRecommendationCacheService.RefreshOutcome;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Set;
import java.util.concurrent.atomic.AtomicBoolean;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Component;

/**
 * 개인화 라이브 추천 캐시 갱신(CH005). 진행 중·곧 시작할 라이브를 한 번 읽고, 최근
 * {@value PersonalizedRecommendationBatch#SIGNAL_WINDOW_DAYS}일 안에 신호가 있는 회원마다 캐시를 다시
 * 계산한다. 스스로 스케줄되지 않고 {@link RecommendationNightlyJob}(03:00)과
 * {@link LiveRecommendationRefreshScheduler}(30분 주기)가 부른다.
 */
@Slf4j
@Component
@RequiredArgsConstructor
public class LiveRecommendationBatch {

    static final int RETENTION_DAYS = 7;
    /**
     * 이만큼 연달아 실패하면 AI가 내려간 것으로 보고 실행을 멈춘다. 호출 하나가 타임아웃까지 몇 초씩
     * 걸리므로, 30분마다 도는 잡이 전 회원을 끝까지 두드리지 않게 한다.
     */
    static final int MAX_CONSECUTIVE_FAILURES = 5;

    private final RecommendSignalCollector signalCollector;
    private final LiveRecommendationCacheService cacheService;
    private final RecommendMemberLock memberLock;

    /** 야간 단계와 30분 실행이 겹치면 나중 것은 건너뛴다(같은 회원을 동시에 교체하지 않는다). */
    private final AtomicBoolean running = new AtomicBoolean(false);

    public void refreshAll() {
        if (!running.compareAndSet(false, true)) {
            log.info("라이브 추천 캐시 갱신이 이미 실행 중 - 이번 실행은 건너뜀");
            return;
        }
        try {
            doRefreshAll();
        } finally {
            running.set(false);
        }
    }

    private void doRefreshAll() {
        LocalDateTime now = LocalDateTime.now();
        List<LiveLineup> lineups = cacheService.loadLineups(now);
        if (lineups.isEmpty()) {
            // 추천할 라이브가 없다. 남은 캐시의 라이브는 전부 끝난 것이라 서빙에서 걸러진다.
            int purged = cacheService.purgeComputedBefore(now.minusDays(RETENTION_DAYS));
            log.info("라이브 추천 캐시 갱신 - 대상 라이브 없음, 오래된 캐시 정리 {}행", purged);
            return;
        }

        Set<Long> memberIds = signalCollector.findTargetMemberIds(
                now.minusDays(PersonalizedRecommendationBatch.SIGNAL_WINDOW_DAYS));
        log.info("라이브 추천 캐시 갱신 시작 - 라이브 {}개, 대상 {}명", lineups.size(), memberIds.size());

        int succeeded = 0;
        int none = 0;
        int failed = 0;
        int skipped = 0;
        int consecutiveFailures = 0;
        boolean aborted = false;
        for (Long memberId : memberIds) {
            if (!memberLock.tryLock(memberId)) {
                // 행동 직후 갱신(CH006)이 이 회원을 지금 최신 신호로 계산하고 있다. 실패가 아니라 연속 실패에 세지 않는다.
                skipped++;
                continue;
            }
            RefreshOutcome outcome;
            try {
                outcome = cacheService.refresh(memberId, lineups, now);
            } catch (Exception e) {
                // 회원 하나의 실패(DB 오류 등)가 실행 전체를 멈추면 안 된다. 다음 주기에 다시 시도한다.
                outcome = RefreshOutcome.FAILED;
                log.warn("회원 {} 라이브 추천 캐시 갱신 중 예외 - 스킵", memberId, e);
            } finally {
                memberLock.unlock(memberId);
            }
            switch (outcome) {
                case SUCCESS -> succeeded++;
                case NONE -> none++;
                case FAILED -> failed++;
            }
            consecutiveFailures = outcome == RefreshOutcome.FAILED ? consecutiveFailures + 1 : 0;
            if (consecutiveFailures >= MAX_CONSECUTIVE_FAILURES) {
                aborted = true;
                log.warn("라이브 추천 캐시 갱신 - {}명 연속 실패, 실행 중단(다음 주기에 재시도)", consecutiveFailures);
                break;
            }
        }

        // 이번에 계산한 행은 computed_at = now라 지워지지 않는다.
        int purged = cacheService.purgeComputedBefore(now.minusDays(RETENTION_DAYS));
        log.info("라이브 추천 캐시 갱신 종료{} - 대상 {}명, 성공 {}, none {}, 실패 {}, 갱신 중이라 건너뜀 {}, 오래된 캐시 정리 {}행",
                aborted ? "(중단)" : "", memberIds.size(), succeeded, none, failed, skipped, purged);
    }
}
