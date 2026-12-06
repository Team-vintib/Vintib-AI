package com.ssafy.backend.recommend.repository;

import com.ssafy.backend.order.entity.OrderStatus;
import com.ssafy.backend.product.entity.SaleStatus;
import com.ssafy.backend.recommend.entity.PersonalizedRecommendation;
import com.ssafy.backend.tryon.entity.TryOnResultStatus;
import java.time.LocalDateTime;
import java.util.Collection;
import java.util.List;
import org.springframework.data.domain.Pageable;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.Repository;
import org.springframework.data.repository.query.Param;

/**
 * 개인화 추천 배치가 행동 신호(주문·입찰·시착·찜)를 읽기 위한 <b>읽기 전용</b> 질의 모음(CH004).
 *
 * <p>신호가 네 도메인에 걸쳐 있어 각 도메인 리포지토리에 메서드를 흩어 두지 않고 여기 모은다 —
 * {@code home/repository/HomeProductQueryRepository}와 같은 이유(다른 담당자 파일과 병합 충돌을
 * 줄인다)다. {@code Repository}를 상속해 쓰기 메서드가 노출되지 않는다. 도메인 타입 인자는 Spring
 * Data가 요구해서 둘 뿐이고, 질의는 모두 JPQL로 대상 엔티티를 직접 지정한다.
 *
 * <p>상품별 질의는 "상품별 마지막 행동 1건"으로 묶어 최신순으로 돌려준다. 개수 상한은 호출부가
 * {@link Pageable}로 준다.
 */
public interface RecommendSignalQueryRepository extends Repository<PersonalizedRecommendation, Long> {

    // ---- 배치 대상 회원: since 이후 신호가 하나라도 있는 회원 ----

    @Query("select distinct o.buyer.id from Order o where o.createdAt >= :since and o.status not in :excluded")
    List<Long> findBuyerIdsSince(
            @Param("since") LocalDateTime since, @Param("excluded") Collection<OrderStatus> excluded);

    @Query("select distinct b.bidder.id from Bid b where b.createdAt >= :since")
    List<Long> findBidderIdsSince(@Param("since") LocalDateTime since);

    @Query("""
            select distinct t.member.id from TryOnResult t
            where t.createdAt >= :since and t.deletedAt is null and t.status = :status
            """)
    List<Long> findTryOnMemberIdsSince(
            @Param("since") LocalDateTime since, @Param("status") TryOnResultStatus status);

    @Query("select distinct w.member.id from Wish w where w.createdAt >= :since")
    List<Long> findWishMemberIdsSince(@Param("since") LocalDateTime since);

    // ---- 회원별 신호 ----

    /** PURCHASE — 취소·환불을 뺀 주문. */
    @Query("""
            select new com.ssafy.backend.recommend.repository.RecommendSignalRow(o.product.id, max(o.createdAt))
            from Order o
            where o.buyer.id = :memberId and o.status not in :excluded
            group by o.product.id
            order by max(o.createdAt) desc
            """)
    List<RecommendSignalRow> findPurchaseSignals(
            @Param("memberId") Long memberId,
            @Param("excluded") Collection<OrderStatus> excluded,
            Pageable pageable);

    /**
     * BID — 입찰했으나 낙찰받지 못한 경매(진행 중·유찰·남이 낙찰). 낙찰받은 경매는 주문이 생겨
     * PURCHASE로 잡히므로 뺀다. 입찰 상태(ACTIVE/OUTBID/...)로는 거르지 않는다 — 전부 "원했다"는 신호다.
     */
    @Query("""
            select new com.ssafy.backend.recommend.repository.RecommendSignalRow(a.productId, max(b.createdAt))
            from Bid b join b.auction a
            where b.bidder.id = :memberId and (a.winnerId is null or a.winnerId <> :memberId)
            group by a.productId
            order by max(b.createdAt) desc
            """)
    List<RecommendSignalRow> findBidSignals(@Param("memberId") Long memberId, Pageable pageable);

    /** TRYON — 성공한 시착만. {@code TryOnResult}에는 {@code @SQLRestriction}이 없어 삭제 조건을 직접 건다. */
    @Query("""
            select new com.ssafy.backend.recommend.repository.RecommendSignalRow(t.product.id, max(t.createdAt))
            from TryOnResult t
            where t.member.id = :memberId and t.deletedAt is null and t.status = :status
            group by t.product.id
            order by max(t.createdAt) desc
            """)
    List<RecommendSignalRow> findTryOnSignals(
            @Param("memberId") Long memberId,
            @Param("status") TryOnResultStatus status,
            Pageable pageable);

    /** WISH — 회원·상품당 한 건뿐이라 묶지 않는다. */
    @Query("""
            select new com.ssafy.backend.recommend.repository.RecommendSignalRow(w.product.id, w.createdAt)
            from Wish w
            where w.member.id = :memberId
            order by w.createdAt desc
            """)
    List<RecommendSignalRow> findWishSignals(@Param("memberId") Long memberId, Pageable pageable);

    // ---- 제외 목록 ----

    /** 본인이 판매자인 노출 상품. {@code Product}의 {@code @SQLRestriction}이 삭제 상품을 뺀다. */
    @Query("""
            select p.id from Product p
            where p.seller.id = :memberId and p.saleStatus in :statuses
            order by p.createdAt desc
            """)
    List<Long> findOwnProductIds(
            @Param("memberId") Long memberId,
            @Param("statuses") Collection<SaleStatus> statuses,
            Pageable pageable);
}
