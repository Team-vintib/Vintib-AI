package com.ssafy.backend.recommend.entity;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import jakarta.persistence.Index;
import jakarta.persistence.Table;
import java.time.LocalDateTime;
import lombok.AccessLevel;
import lombok.Builder;
import lombok.Getter;
import lombok.NoArgsConstructor;

/**
 * 회원별 개인화 추천 캐시(CH004, REC-001).
 *
 * <p>야간 배치({@code PersonalizedRecommendationBatch})가 AI 결과로 채우고, 홈 추천 API는 이
 * 테이블만 읽는다 — 홈 조회 경로가 AI를 부르지 않게 하려는 것이다({@code SimilarProductCandidate}와
 * 같은 원칙·형태). 회원·상품과 관계를 맺지 않고 id만 둔다: 배치가 회원 단위로 통째로 지우고
 * 다시 넣는 캐시라 연관이 필요 없고, 삭제된 상품은 서빙 시점에 거른다.
 */
@Entity
@Table(
        name = "personalized_recommendation",
        indexes = {@Index(name = "idx_personalized_recommendation_member_rank", columnList = "member_id, rank")})
@Getter
@NoArgsConstructor(access = AccessLevel.PROTECTED)
public class PersonalizedRecommendation {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(name = "member_id", nullable = false)
    private Long memberId;

    /** 추천 상품. */
    @Column(name = "product_id", nullable = false)
    private Long productId;

    /** AI 코사인 유사도. 참고용이고 순서는 {@link #rank}가 정한다. */
    @Column(nullable = false)
    private Double score;

    /** 0부터 — AI 응답 순서 그대로. */
    @Column(nullable = false)
    private Integer rank;

    /** 추천 근거가 된 상품("입찰했던 ○○와 비슷한 상품"). */
    @Column(name = "anchor_product_id")
    private Long anchorProductId;

    /**
     * 근거 신호 유형({@link RecommendSignalType} 이름). AI 응답 값을 그대로 담는다 — 문자열로 두는
     * 이유는 AI가 유형을 늘려도 배치가 깨지지 않게 하려는 것이다.
     */
    @Column(name = "anchor_type", length = 16)
    private String anchorType;

    @Column(name = "computed_at", nullable = false)
    private LocalDateTime computedAt;

    @Builder
    private PersonalizedRecommendation(
            Long memberId,
            Long productId,
            Double score,
            Integer rank,
            Long anchorProductId,
            String anchorType,
            LocalDateTime computedAt) {
        this.memberId = memberId;
        this.productId = productId;
        this.score = score;
        this.rank = rank;
        this.anchorProductId = anchorProductId;
        this.anchorType = anchorType;
        this.computedAt = computedAt;
    }
}
