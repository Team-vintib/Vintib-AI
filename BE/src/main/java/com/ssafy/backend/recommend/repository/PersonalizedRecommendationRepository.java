package com.ssafy.backend.recommend.repository;

import com.ssafy.backend.recommend.entity.PersonalizedRecommendation;
import java.time.LocalDateTime;
import java.util.List;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Modifying;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;

public interface PersonalizedRecommendationRepository extends JpaRepository<PersonalizedRecommendation, Long> {

    List<PersonalizedRecommendation> findByMemberIdOrderByRankAsc(Long memberId);

    // 배치가 회원마다 기존 행을 전부 지우고 새로 넣는다(upsert-by-replace).
    @Modifying
    @Query("delete from PersonalizedRecommendation r where r.memberId = :memberId")
    void deleteByMemberId(@Param("memberId") Long memberId);

    // 신호가 90일 밖으로 밀려나 배치 대상에서 빠진 회원의 캐시가 영원히 남지 않게 한다.
    @Modifying
    @Query("delete from PersonalizedRecommendation r where r.computedAt < :threshold")
    int deleteByComputedAtBefore(@Param("threshold") LocalDateTime threshold);
}
