package com.ssafy.backend.home.repository;

import static org.assertj.core.api.Assertions.assertThat;

import com.ssafy.backend.live.entity.Live;
import com.ssafy.backend.live.entity.LiveStatus;
import com.ssafy.backend.live.repository.LiveRepository;
import com.ssafy.backend.member.entity.Member;
import com.ssafy.backend.member.repository.MemberRepository;
import com.ssafy.backend.social.entity.Follow;
import com.ssafy.backend.social.repository.FollowRepository;
import java.time.LocalDateTime;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.data.domain.PageRequest;
import org.springframework.transaction.annotation.Transactional;

/** 홈 라이브 추천의 팔로우 폴백 질의(CH005)가 실제 DB에서 의도대로 거르는지 본다. 끝나면 되돌린다. */
@SpringBootTest
@Transactional
class HomeLiveQueryRepositoryTest {

    private static final List<LiveStatus> VISIBLE = List.of(LiveStatus.LIVE, LiveStatus.SCHEDULED);

    @Autowired
    private HomeLiveQueryRepository liveQueryRepository;

    @Autowired
    private LiveRepository liveRepository;

    @Autowired
    private MemberRepository memberRepository;

    @Autowired
    private FollowRepository followRepository;

    private Member 회원() {
        return memberRepository.save(Member.builder()
                .email("home-live-query-" + UUID.randomUUID() + "@example.com")
                .password("encoded")
                .name("회원")
                .build());
    }

    @Test
    void 팔로우한_판매자의_진행_중_예정_방송만_나오고_끝난_방송과_남의_방송은_빠진다() {
        Member viewer = 회원();
        Member followed = 회원();
        Member stranger = 회원();
        followRepository.save(Follow.builder().follower(viewer).following(followed).build());
        // 반대 방향 팔로우는 "내가 팔로우한 판매자"가 아니다.
        followRepository.save(Follow.builder().follower(stranger).following(viewer).build());

        LocalDateTime now = LocalDateTime.now();
        Live 진행 = liveRepository.save(Live.openNow(followed, "진행 중", null, null, now));
        Live 예정 = liveRepository.save(Live.schedule(followed, "예정", null, null, now.plusDays(1)));
        Live 종료 = Live.openNow(followed, "종료", null, null, now.minusHours(3));
        종료.transitionTo(LiveStatus.ENDED, now.minusHours(1));
        liveRepository.save(종료);
        liveRepository.save(Live.openNow(stranger, "남의 방송", null, null, now));

        List<Live> lives = liveQueryRepository.findFollowedHostLives(viewer.getId(), VISIBLE, PageRequest.of(0, 50));

        assertThat(lives).extracting(Live::getId).containsExactlyInAnyOrder(진행.getId(), 예정.getId());
        assertThat(lives).allSatisfy(live -> assertThat(live.getHost().getId()).isEqualTo(followed.getId()));
    }
}
