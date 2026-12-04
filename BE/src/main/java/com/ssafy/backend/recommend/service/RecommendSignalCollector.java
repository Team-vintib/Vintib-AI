package com.ssafy.backend.recommend.service;

import com.ssafy.backend.global.client.dto.PersonalizedRecommendRequest.Signal;
import com.ssafy.backend.order.entity.OrderStatus;
import com.ssafy.backend.product.entity.SaleStatus;
import com.ssafy.backend.recommend.entity.RecommendSignalType;
import com.ssafy.backend.recommend.repository.RecommendSignalQueryRepository;
import com.ssafy.backend.recommend.repository.RecommendSignalRow;
import com.ssafy.backend.tryon.entity.TryOnResultStatus;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.EnumSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;
import lombok.RequiredArgsConstructor;
import org.springframework.data.domain.PageRequest;
import org.springframework.stereotype.Component;

/**
 * 개인화 추천 AI 요청의 입력(신호·제외 목록)을 모은다(CH004, {@code docs/requests/BE/047} 2.3).
 *
 * <p>상한은 AI 계약에서 왔다: 신호 0~100건, 제외 목록 0~500건.
 */
@Component
@RequiredArgsConstructor
public class RecommendSignalCollector {

    static final int SIGNAL_LIMIT = 100;
    static final int EXCLUDE_LIMIT = 500;

    /** 주문이 무효가 된 상태 — 구매 신호에서 뺀다. */
    static final Set<OrderStatus> VOID_ORDER_STATUSES = EnumSet.of(OrderStatus.CANCELED, OrderStatus.REFUNDED);

    private final RecommendSignalQueryRepository signalQueryRepository;

    /** {@code since} 이후 신호(구매·입찰·시착·찜)가 하나라도 있는 회원. 순서를 고정하려고 정렬해 둔다. */
    public Set<Long> findTargetMemberIds(LocalDateTime since) {
        Set<Long> memberIds = new TreeSet<>();
        memberIds.addAll(signalQueryRepository.findBuyerIdsSince(since, VOID_ORDER_STATUSES));
        memberIds.addAll(signalQueryRepository.findBidderIdsSince(since));
        memberIds.addAll(signalQueryRepository.findTryOnMemberIdsSince(since, TryOnResultStatus.SUCCESS));
        memberIds.addAll(signalQueryRepository.findWishMemberIdsSince(since));
        return memberIds;
    }

    /**
     * 회원 1명의 신호와 제외 목록.
     *
     * <ul>
     *   <li>신호: 유형별 최근 {@value #SIGNAL_LIMIT}건씩 모아 발생 시각 내림차순으로 {@value #SIGNAL_LIMIT}건.
     *       같은 상품에 여러 유형이 있어도 그대로 보낸다 — 가장 강한 것을 고르는 건 AI 몫이다.</li>
     *   <li>제외 목록({@value #EXCLUDE_LIMIT}건 이내): 본인의 노출 상품을 먼저, 그다음 신호에 들지
     *       못한 찜 상품. 찜한 상품은 다시 추천하지 않는다(신호로 보낸 상품은 AI가 알아서 뺀다).</li>
     * </ul>
     */
    public CollectedSignals collect(Long memberId) {
        PageRequest perType = PageRequest.of(0, SIGNAL_LIMIT);
        // 찜은 신호 후보(앞 100건)와 제외 후보를 한 번에 읽는다.
        List<RecommendSignalRow> wishes =
                signalQueryRepository.findWishSignals(memberId, PageRequest.of(0, SIGNAL_LIMIT + EXCLUDE_LIMIT));

        List<TypedRow> rows = new ArrayList<>();
        addAll(rows, RecommendSignalType.PURCHASE,
                signalQueryRepository.findPurchaseSignals(memberId, VOID_ORDER_STATUSES, perType));
        addAll(rows, RecommendSignalType.BID, signalQueryRepository.findBidSignals(memberId, perType));
        addAll(rows, RecommendSignalType.TRYON,
                signalQueryRepository.findTryOnSignals(memberId, TryOnResultStatus.SUCCESS, perType));
        addAll(rows, RecommendSignalType.WISH, wishes.subList(0, Math.min(SIGNAL_LIMIT, wishes.size())));

        List<Signal> signals = rows.stream()
                .sorted(Comparator.comparing((TypedRow r) -> r.row().occurredAt()).reversed())
                .limit(SIGNAL_LIMIT)
                .map(RecommendSignalCollector::toSignal)
                .toList();

        Set<Long> signalProductIds = new LinkedHashSet<>();
        signals.forEach(signal -> signalProductIds.add(signal.productId()));

        Set<Long> excludes = new LinkedHashSet<>(signalQueryRepository.findOwnProductIds(
                memberId, SaleStatus.LISTED, PageRequest.of(0, EXCLUDE_LIMIT)));
        for (RecommendSignalRow wish : wishes) {
            if (excludes.size() >= EXCLUDE_LIMIT) {
                break;
            }
            if (!signalProductIds.contains(wish.productId())) {
                excludes.add(wish.productId());
            }
        }
        return new CollectedSignals(signals, List.copyOf(excludes));
    }

    private static void addAll(List<TypedRow> target, RecommendSignalType type, List<RecommendSignalRow> rows) {
        rows.forEach(row -> target.add(new TypedRow(type, row)));
    }

    /**
     * 엔티티 시각은 시간대가 없는 서버 벽시계 시각이다. AI는 오프셋이 없으면 UTC로 읽으므로 서버
     * 시간대의 오프셋을 붙여 보낸다.
     */
    private static Signal toSignal(TypedRow typed) {
        return new Signal(
                typed.row().productId(),
                typed.type().name(),
                typed.row().occurredAt().atZone(ZoneId.systemDefault()).toOffsetDateTime());
    }

    private record TypedRow(RecommendSignalType type, RecommendSignalRow row) {
    }

    /** AI 요청에 그대로 들어가는 입력. */
    public record CollectedSignals(List<Signal> signals, List<Long> excludeProductIds) {
    }
}
