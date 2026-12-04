package com.ssafy.backend.recommend.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.BDDMockito.given;

import com.ssafy.backend.global.client.dto.PersonalizedRecommendRequest.Signal;
import com.ssafy.backend.product.entity.SaleStatus;
import com.ssafy.backend.recommend.repository.RecommendSignalQueryRepository;
import com.ssafy.backend.recommend.repository.RecommendSignalRow;
import com.ssafy.backend.recommend.service.RecommendSignalCollector.CollectedSignals;
import com.ssafy.backend.tryon.entity.TryOnResultStatus;
import java.time.LocalDateTime;
import java.time.OffsetDateTime;
import java.time.ZoneId;
import java.util.List;
import java.util.stream.LongStream;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.data.domain.Pageable;

/** 개인화 추천 입력 수집(CH004, 047 4절) — 신호 병합·상한·오프셋, 제외 목록 상한. */
@ExtendWith(MockitoExtension.class)
class RecommendSignalCollectorTest {

    private static final Long MEMBER_ID = 1L;
    private static final LocalDateTime BASE = LocalDateTime.of(2026, 12, 1, 21, 0);

    @Mock
    private RecommendSignalQueryRepository signalQueryRepository;

    private RecommendSignalCollector collector;

    @BeforeEach
    void setUp() {
        collector = new RecommendSignalCollector(signalQueryRepository);
    }

    /** 상품 id {@code fromId}부터 {@code count}개. BASE-{@code startMinutes}분부터 {@code step}분씩 오래되어 간다. */
    private static List<RecommendSignalRow> rows(long fromId, int count, long startMinutes, long step) {
        return LongStream.range(0, count)
                .mapToObj(i -> new RecommendSignalRow(fromId + i, BASE.minusMinutes(startMinutes + i * step)))
                .toList();
    }

    private void givenSignals(
            List<RecommendSignalRow> purchases,
            List<RecommendSignalRow> bids,
            List<RecommendSignalRow> tryOns,
            List<RecommendSignalRow> wishes,
            List<Long> ownProductIds) {
        given(signalQueryRepository.findPurchaseSignals(eq(MEMBER_ID), any(), any(Pageable.class)))
                .willReturn(purchases);
        given(signalQueryRepository.findBidSignals(eq(MEMBER_ID), any(Pageable.class))).willReturn(bids);
        given(signalQueryRepository.findTryOnSignals(
                        eq(MEMBER_ID), eq(TryOnResultStatus.SUCCESS), any(Pageable.class)))
                .willReturn(tryOns);
        given(signalQueryRepository.findWishSignals(eq(MEMBER_ID), any(Pageable.class))).willReturn(wishes);
        given(signalQueryRepository.findOwnProductIds(eq(MEMBER_ID), eq(SaleStatus.LISTED), any(Pageable.class)))
                .willReturn(ownProductIds);
    }

    @Test
    void 유형별_신호가_합쳐지고_최신순_100건으로_잘린다() {
        // 유형별 40건씩 160건. 시각이 1분씩 번갈아 겹치지 않게 심는다(구매 0·4·8…분 전, 입찰 1·5·9…분 전 …).
        givenSignals(
                rows(1_000, 40, 0, 4),
                rows(2_000, 40, 1, 4),
                rows(3_000, 40, 2, 4),
                rows(4_000, 40, 3, 4),
                List.of());

        CollectedSignals collected = collector.collect(MEMBER_ID);

        List<Signal> signals = collected.signals();
        assertThat(signals).hasSize(RecommendSignalCollector.SIGNAL_LIMIT);
        assertThat(signals).extracting(Signal::occurredAt)
                .isSortedAccordingTo((a, b) -> b.compareTo(a));
        // 최근 100분(0~99분 전)만 남고 그보다 오래된 60건이 잘렸다 — 유형마다 25건씩이다.
        assertThat(signals.get(0).occurredAt().toLocalDateTime()).isEqualTo(BASE);
        assertThat(signals.get(99).occurredAt().toLocalDateTime()).isEqualTo(BASE.minusMinutes(99));
        assertThat(signals).filteredOn(signal -> signal.type().equals("PURCHASE")).hasSize(25);
        assertThat(signals).filteredOn(signal -> signal.type().equals("BID")).hasSize(25);
        assertThat(signals).filteredOn(signal -> signal.type().equals("TRYON")).hasSize(25);
        assertThat(signals).filteredOn(signal -> signal.type().equals("WISH")).hasSize(25);
    }

    @Test
    void 발생_시각에_서버_시간대의_오프셋이_붙는다() {
        givenSignals(List.of(new RecommendSignalRow(101L, BASE)), List.of(), List.of(), List.of(), List.of());

        Signal signal = collector.collect(MEMBER_ID).signals().get(0);

        OffsetDateTime occurredAt = signal.occurredAt();
        assertThat(occurredAt.toLocalDateTime()).isEqualTo(BASE);
        assertThat(occurredAt.getOffset()).isEqualTo(ZoneId.systemDefault().getRules().getOffset(BASE));
        assertThat(signal.type()).isEqualTo("PURCHASE");
        assertThat(signal.productId()).isEqualTo(101L);
    }

    @Test
    void 제외_목록은_본인_상품을_먼저_채우고_500건을_넘지_않는다() {
        // 본인 상품 450건 + 찜 600건(앞 100건은 신호로 간다). 제외 후보는 450 + 500 = 950건.
        List<Long> ownProductIds = LongStream.range(10_000, 10_450).boxed().toList();
        givenSignals(List.of(), List.of(), List.of(), rows(20_000, 600, 0, 1), ownProductIds);

        CollectedSignals collected = collector.collect(MEMBER_ID);

        List<Long> excludes = collected.excludeProductIds();
        assertThat(excludes).hasSize(RecommendSignalCollector.EXCLUDE_LIMIT);
        assertThat(excludes.subList(0, 450)).isEqualTo(ownProductIds);
        // 신호로 보낸 찜(앞 100건)은 제외 목록에 넣지 않는다 — 나머지 찜이 그 뒤를 채운다.
        assertThat(excludes.subList(450, 500)).containsExactlyElementsOf(
                LongStream.range(20_100, 20_150).boxed().toList());
        assertThat(collected.signals()).hasSize(100)
                .allSatisfy(signal -> assertThat(signal.type()).isEqualTo("WISH"));
    }

    @Test
    void 최근_90일_신호가_있는_회원을_네_유형에서_중복_없이_모은다() {
        LocalDateTime since = BASE.minusDays(90);
        given(signalQueryRepository.findBuyerIdsSince(eq(since), any())).willReturn(List.of(1L, 2L));
        given(signalQueryRepository.findBidderIdsSince(since)).willReturn(List.of(2L, 3L));
        given(signalQueryRepository.findTryOnMemberIdsSince(since, TryOnResultStatus.SUCCESS))
                .willReturn(List.of(4L));
        given(signalQueryRepository.findWishMemberIdsSince(since)).willReturn(List.of(1L, 5L));

        assertThat(collector.findTargetMemberIds(since)).containsExactly(1L, 2L, 3L, 4L, 5L);
    }
}
