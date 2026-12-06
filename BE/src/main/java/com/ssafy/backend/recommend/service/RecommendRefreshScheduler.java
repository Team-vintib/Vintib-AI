package com.ssafy.backend.recommend.service;

import com.ssafy.backend.recommend.service.LiveRecommendationCacheService.LiveLineup;
import jakarta.annotation.PreDestroy;
import java.time.Duration;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Component;

/**
 * 추천 신호가 바뀐 회원 한 명의 상품·라이브 추천 캐시를 다시 계산한다(CH006 2·3절).
 *
 * <p><b>묶기 — 회원별 고정 창.</b> 회원의 첫 요청이 오면 {@link #WINDOW} 뒤 실행을 하나 예약하고, 예약이
 * 있는 동안 같은 회원의 요청은 흡수한다(예약을 미루지 않는다 — 계속 입찰하는 회원도 창마다 한 번은 갱신된다).
 * 실행은 그 시점의 DB를 읽으므로 창 안의 행동이 모두 반영된다. 실행이 시작되면 예약을 지우므로, 실행 중에
 * 온 요청은 새 예약을 만든다.
 *
 * <p><b>전용 스레드에서만 계산한다.</b> 갱신 하나가 AI를 기다리는 동안 DB 커넥션을 쥐므로 스레드를
 * {@value #THREADS}개로 묶는다. {@code @Scheduled} 스레드(경매 마감 스캐너)는 쓰지 않는다.
 *
 * <p><b>대기 상한.</b> 예약된 회원이 {@value #MAX_PENDING}명이면 새 회원은 버린다. 버린 회원은 다음
 * 30분 잡(라이브)·야간 배치(상품)가 계산한다. 실패도 재시도하지 않는다 — 두 갱신은 실패하면 기존 캐시를
 * 그대로 둔다.
 *
 * <p>같은 회원을 배치와 동시에 교체하지 않도록 {@link RecommendMemberLock}을 잡는다. 못 잡으면 배치가
 * 행동 커밋 전 신호로 계산하고 있을 수 있어 한 창 뒤로 다시 예약한다. 메모리 대기열이라 backend 1대
 * 전제이고, 재시작 때 대기 중이던 회원은 다음 배치가 계산한다.
 */
@Slf4j
@Component
public class RecommendRefreshScheduler {

    static final Duration WINDOW = Duration.ofSeconds(30);
    static final int THREADS = 2;
    static final int MAX_PENDING = 1_000;
    /** 버림 로그는 이 간격에 한 번만 남긴다(몰릴 때 로그가 넘치지 않게). */
    private static final long DROP_LOG_INTERVAL_MS = 60_000L;

    private final PersonalizedRecommendationCacheService productCacheService;
    private final LiveRecommendationCacheService liveCacheService;
    private final RecommendMemberLock memberLock;
    private final ScheduledExecutorService executor;
    private final Duration window;

    private final Set<Long> pending = ConcurrentHashMap.newKeySet();
    private final AtomicLong droppedSinceLastLog = new AtomicLong();
    private final AtomicLong lastDropLogAt = new AtomicLong();

    @Autowired
    public RecommendRefreshScheduler(
            PersonalizedRecommendationCacheService productCacheService,
            LiveRecommendationCacheService liveCacheService,
            RecommendMemberLock memberLock) {
        this(productCacheService, liveCacheService, memberLock, newExecutor(), WINDOW);
    }

    RecommendRefreshScheduler(
            PersonalizedRecommendationCacheService productCacheService,
            LiveRecommendationCacheService liveCacheService,
            RecommendMemberLock memberLock,
            ScheduledExecutorService executor,
            Duration window) {
        this.productCacheService = productCacheService;
        this.liveCacheService = liveCacheService;
        this.memberLock = memberLock;
        this.executor = executor;
        this.window = window;
    }

    private static ScheduledExecutorService newExecutor() {
        AtomicInteger sequence = new AtomicInteger();
        ThreadFactory threadFactory = runnable -> {
            Thread thread = new Thread(runnable, "recommend-refresh-" + sequence.incrementAndGet());
            thread.setDaemon(true);
            return thread;
        };
        return Executors.newScheduledThreadPool(THREADS, threadFactory);
    }

    /**
     * 회원 갱신을 예약한다. 바로 돌아온다(AI·DB를 부르지 않는다). 이미 예약된 회원이면 아무것도 하지 않는다.
     */
    public void request(Long memberId) {
        if (memberId == null || pending.contains(memberId)) {
            return;
        }
        if (pending.size() >= MAX_PENDING) {
            recordDrop();
            return;
        }
        if (!pending.add(memberId)) {
            return; // 그 사이 다른 스레드가 예약했다.
        }
        try {
            executor.schedule(() -> run(memberId), window.toMillis(), TimeUnit.MILLISECONDS);
        } catch (RejectedExecutionException e) {
            // 종료 중이다. 대기 중이던 회원과 같이 다음 배치가 계산한다.
            pending.remove(memberId);
            log.debug("추천 캐시 갱신 실행기가 닫혀 회원 {} 예약을 버림", memberId);
        }
    }

    void run(Long memberId) {
        pending.remove(memberId);
        if (!memberLock.tryLock(memberId)) {
            log.debug("회원 {} 추천 캐시를 다른 갱신이 교체 중 - 한 창 뒤 다시 예약", memberId);
            request(memberId);
            return;
        }
        try {
            LocalDateTime now = LocalDateTime.now();
            refreshProducts(memberId, now);
            refreshLives(memberId, now);
        } finally {
            memberLock.unlock(memberId);
        }
    }

    private void refreshProducts(Long memberId, LocalDateTime now) {
        try {
            productCacheService.refresh(memberId, now);
        } catch (Exception e) {
            log.warn("회원 {} 상품 추천 캐시 즉시 갱신 중 예외 - 기존 캐시 유지, 다음 배치가 계산한다", memberId, e);
        }
    }

    private void refreshLives(Long memberId, LocalDateTime now) {
        try {
            List<LiveLineup> lineups = liveCacheService.loadLineups(now);
            if (lineups.isEmpty()) {
                // 추천할 라이브가 없다. AI를 부르지 않고 기존 캐시를 둔다(끝난 라이브는 서빙에서 걸러진다).
                return;
            }
            liveCacheService.refresh(memberId, lineups, now);
        } catch (Exception e) {
            log.warn("회원 {} 라이브 추천 캐시 즉시 갱신 중 예외 - 기존 캐시 유지, 다음 주기가 계산한다", memberId, e);
        }
    }

    private void recordDrop() {
        droppedSinceLastLog.incrementAndGet();
        long now = System.currentTimeMillis();
        long last = lastDropLogAt.get();
        if (now - last >= DROP_LOG_INTERVAL_MS && lastDropLogAt.compareAndSet(last, now)) {
            long dropped = droppedSinceLastLog.getAndSet(0);
            log.warn("추천 캐시 즉시 갱신 대기열이 가득 참({}명) - 최근 {}명 요청을 버림, 다음 배치가 계산한다",
                    MAX_PENDING, dropped);
        }
    }

    /** 예약된 회원 수. 테스트·운영 확인용이다. */
    int pendingCount() {
        return pending.size();
    }

    @PreDestroy
    void shutdown() {
        executor.shutdownNow();
    }
}
