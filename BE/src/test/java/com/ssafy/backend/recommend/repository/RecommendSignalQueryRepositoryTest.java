package com.ssafy.backend.recommend.repository;

import static org.assertj.core.api.Assertions.assertThat;

import com.ssafy.backend.auction.entity.Auction;
import com.ssafy.backend.auction.entity.Bid;
import com.ssafy.backend.auction.repository.AuctionRepository;
import com.ssafy.backend.auction.repository.BidRepository;
import com.ssafy.backend.live.entity.Live;
import com.ssafy.backend.live.repository.LiveRepository;
import com.ssafy.backend.member.entity.Member;
import com.ssafy.backend.member.repository.MemberRepository;
import com.ssafy.backend.product.entity.Product;
import com.ssafy.backend.product.repository.CategoryRepository;
import com.ssafy.backend.product.repository.ProductRepository;
import com.ssafy.backend.tryon.entity.TryOnResult;
import com.ssafy.backend.tryon.entity.TryOnResultStatus;
import com.ssafy.backend.tryon.repository.TryOnResultRepository;
import java.time.LocalDateTime;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.data.domain.PageRequest;
import org.springframework.transaction.annotation.Transactional;

/**
 * 신호 질의의 거르는 조건이 실제 DB에서 의도대로 동작하는지 본다(CH004, 047 4절 "낙찰받은 경매는
 * BID가 되지 않는다"). 조건이 JPQL 안에 있어 Mockito로는 검증할 수 없다.
 *
 * <p>질의만 보는 테스트라 {@code @Transactional}로 감싸 끝나면 되돌린다.
 */
@SpringBootTest
@Transactional
class RecommendSignalQueryRepositoryTest {

    private static final PageRequest LIMIT = PageRequest.of(0, 100);

    @Autowired
    private RecommendSignalQueryRepository signalQueryRepository;

    @Autowired
    private MemberRepository memberRepository;

    @Autowired
    private ProductRepository productRepository;

    @Autowired
    private CategoryRepository categoryRepository;

    @Autowired
    private LiveRepository liveRepository;

    @Autowired
    private AuctionRepository auctionRepository;

    @Autowired
    private BidRepository bidRepository;

    @Autowired
    private TryOnResultRepository tryOnResultRepository;

    private Member seller;
    private Member bidder;
    private Long categoryId;
    private LocalDateTime now;

    @BeforeEach
    void setUp() {
        seller = memberRepository.save(회원());
        bidder = memberRepository.save(회원());
        categoryId = categoryRepository.findAll().get(0).getId();
        now = LocalDateTime.now().withNano(0);
    }

    private Member 회원() {
        return Member.builder()
                .email("recommend-" + UUID.randomUUID() + "@example.com")
                .password("encoded")
                .name("회원")
                .build();
    }

    private Product 상품(String title) {
        return productRepository.save(Product.builder()
                .seller(seller)
                .categoryId(categoryId)
                .title(title)
                .build());
    }

    /**
     * {@code bidder}가 입찰한 경매. {@code winner}가 있으면 그 회원 낙찰로 마감한다. 방송당 진행 중
     * 경매는 하나뿐이라({@code ux_auction_live_running}) 경매마다 방송을 따로 연다.
     */
    private void 입찰한_경매(Product product, Member winner, LocalDateTime bidAt) {
        Live live = liveRepository.save(Live.openNow(seller, "라이브", null, null, bidAt.minusMinutes(1)));
        Auction auction = Auction.configure(live, product.getId(), 10_000L, 1_000L, 60);
        auction.start(bidAt.minusSeconds(10));
        auction.applyBid(bidder.getId(), 11_000L, bidAt);
        Auction saved = auctionRepository.save(auction);
        bidRepository.save(Bid.place(saved, bidder, 11_000L, bidAt));
        if (winner != null) {
            saved.applyBid(winner.getId(), 12_000L, bidAt.plusSeconds(1));
            if (!winner.getId().equals(bidder.getId())) {
                bidRepository.save(Bid.place(saved, winner, 12_000L, bidAt.plusSeconds(1)));
            }
            saved.closeAsSuccess(bidAt.plusSeconds(60));
        }
    }

    @Test
    void 낙찰받은_경매는_입찰_신호가_되지_않는다() {
        Member other = memberRepository.save(회원());
        Product 내가_낙찰 = 상품("내가 낙찰받은 상품");
        Product 남이_낙찰 = 상품("남이 낙찰받은 상품");
        Product 진행_중 = 상품("아직 진행 중인 경매 상품");

        입찰한_경매(내가_낙찰, bidder, now.minusHours(3));
        입찰한_경매(남이_낙찰, other, now.minusHours(2));
        입찰한_경매(진행_중, null, now.minusHours(1));

        List<RecommendSignalRow> signals = signalQueryRepository.findBidSignals(bidder.getId(), LIMIT);

        assertThat(signals).extracting(RecommendSignalRow::productId)
                .containsExactly(진행_중.getId(), 남이_낙찰.getId());
        assertThat(signals.get(0).occurredAt()).isEqualTo(now.minusHours(1));
    }

    @Test
    void 시착은_성공했고_삭제되지_않은_것만_신호가_된다() {
        Product 성공 = 상품("시착 성공");
        Product 실패 = 상품("시착 실패");
        Product 삭제 = 상품("시착 삭제");
        tryOnResultRepository.save(시착(성공, TryOnResultStatus.SUCCESS));
        tryOnResultRepository.save(시착(실패, TryOnResultStatus.FAILED));
        TryOnResult deleted = 시착(삭제, TryOnResultStatus.SUCCESS);
        deleted.softDelete();
        tryOnResultRepository.save(deleted);

        List<RecommendSignalRow> signals =
                signalQueryRepository.findTryOnSignals(bidder.getId(), TryOnResultStatus.SUCCESS, LIMIT);

        assertThat(signals).extracting(RecommendSignalRow::productId).containsExactly(성공.getId());
        assertThat(signalQueryRepository.findTryOnMemberIdsSince(now.minusDays(1), TryOnResultStatus.SUCCESS))
                .contains(bidder.getId());
    }

    private TryOnResult 시착(Product product, TryOnResultStatus status) {
        return TryOnResult.builder()
                .member(bidder)
                .product(product)
                .imageKey("tryon/" + UUID.randomUUID())
                .status(status)
                .build();
    }
}
