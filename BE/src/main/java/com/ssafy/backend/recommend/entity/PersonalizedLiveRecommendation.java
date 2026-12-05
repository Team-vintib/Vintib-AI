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
 * 회원별 개인화 라이브 추천 캐시(CH005, REC-001).
 *
 * <p>갱신 잡({@code LiveRecommendationBatch})이 AI 결과로 채우고, 홈 라이브 추천 API는 이 테이블만
 * 읽는다({@link PersonalizedRecommendation}과 같은 원칙·형태). 회원 단위로 통째로 지우고 다시 넣는
 * 캐시라 연관 없이 id만 둔다. 종료·취소된 라이브와 삭제된 상품은 서빙 시점에 거른다.
 */
@Entity
@Table(
        name = "personalized_live_recommendation",
        indexes = {
            @Index(name = "idx_personalized_live_recommendation_member_rank", columnList = "member_id, rank")
        })
@Getter
@NoArgsConstructor(access = AccessLevel.PROTECTED)
public class PersonalizedLiveRecommendation {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(name = "member_id", nullable = false)
    private Long memberId;

    /** 추천 라이브. */
    @Column(name = "live_id", nullable = false)
    private Long liveId;

    /** AI 점수. 참고용이고 순서는 {@link #rank}가 정한다. */
    @Column(nullable = false)
    private Double score;

    /** 0부터 — AI 응답 순서 그대로. */
    @Column(nullable = false)
    private Integer rank;

    /** 그 라이브에서 회원 취향에 가장 잘 맞는 편성 상품. */
    @Column(name = "matched_product_id")
    private Long matchedProductId;

    /** 추천 근거가 된 회원 신호 상품. {@link #matchedProductId}와 같으면 그 상품 자체가 편성된 것이다. */
    @Column(name = "anchor_product_id")
    private Long anchorProductId;

    /** 근거 신호 유형({@link RecommendSignalType} 이름). AI 응답 값을 그대로 담는다. */
    @Column(name = "anchor_type", length = 16)
    private String anchorType;

    @Column(name = "computed_at", nullable = false)
    private LocalDateTime computedAt;

    @Builder
    private PersonalizedLiveRecommendation(
            Long memberId,
            Long liveId,
            Double score,
            Integer rank,
            Long matchedProductId,
            Long anchorProductId,
            String anchorType,
            LocalDateTime computedAt) {
        this.memberId = memberId;
        this.liveId = liveId;
        this.score = score;
        this.rank = rank;
        this.matchedProductId = matchedProductId;
        this.anchorProductId = anchorProductId;
        this.anchorType = anchorType;
        this.computedAt = computedAt;
    }
}
