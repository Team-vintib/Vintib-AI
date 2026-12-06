package com.ssafy.backend.home.repository;

import com.ssafy.backend.live.entity.Live;
import com.ssafy.backend.live.entity.LiveStatus;
import java.util.Collection;
import java.util.List;
import org.springframework.data.domain.Pageable;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.Repository;
import org.springframework.data.repository.query.Param;

/**
 * 홈 라이브 추천(REC-001, CH005)이 라이브를 읽기 위한 <b>읽기 전용</b> 리포지토리.
 * {@link HomeProductQueryRepository}와 같은 이유로 따로 둔다 — 라이브·팔로우 담당 파일을 홈 사정으로
 * 고치지 않고, {@code save}·{@code delete}가 노출되지 않는다.
 */
public interface HomeLiveQueryRepository extends Repository<Live, Long> {

    /** 회원이 팔로우한 판매자가 호스트인 라이브. 정렬은 호출부가 한다(진행 중 먼저, 그다음 임박순). */
    @Query("""
            SELECT l FROM Live l JOIN FETCH l.host
            WHERE l.status IN :statuses
              AND l.host.id IN (SELECT f.following.id FROM Follow f WHERE f.follower.id = :memberId)
            ORDER BY l.createdAt DESC
            """)
    List<Live> findFollowedHostLives(
            @Param("memberId") Long memberId,
            @Param("statuses") Collection<LiveStatus> statuses,
            Pageable pageable);
}
