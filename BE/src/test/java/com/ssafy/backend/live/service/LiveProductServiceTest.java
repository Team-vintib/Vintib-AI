package com.ssafy.backend.live.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.api.Assertions.tuple;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.BDDMockito.willThrow;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.ssafy.backend.global.client.AiClient;
import com.ssafy.backend.global.client.dto.SeedChatDocumentRequest;
import com.ssafy.backend.global.exception.CustomException;
import com.ssafy.backend.global.exception.ErrorCode;
import com.ssafy.backend.live.dto.request.LiveProductLinkRequest;
import com.ssafy.backend.live.entity.Live;
import com.ssafy.backend.live.entity.LiveProduct;
import com.ssafy.backend.live.entity.LiveStatus;
import com.ssafy.backend.live.port.ProductQueryPort;
import com.ssafy.backend.live.port.ProductQueryPort.ProductCard;
import com.ssafy.backend.live.port.ProductQueryPort.ProductSummary;
import com.ssafy.backend.live.repository.LiveProductRepository;
import com.ssafy.backend.live.repository.LiveRepository;
import com.ssafy.backend.member.entity.Member;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.web.client.RestClientException;

@ExtendWith(MockitoExtension.class)
class LiveProductServiceTest {

    private static final Long HOST_ID = 1L;
    private static final Long OTHER_MEMBER_ID = 2L;
    private static final Long LIVE_ID = 101L;
    private static final Long PRODUCT_ID = 2001L;

    @Mock
    private LiveRepository liveRepository;

    @Mock
    private LiveProductRepository liveProductRepository;

    @Mock
    private ProductQueryPort productQueryPort;

    @Mock
    private AiClient aiClient;

    @Mock
    private Member host;

    private LiveProductService liveProductService;

    @BeforeEach
    void setUp() {
        liveProductService =
                new LiveProductService(liveRepository, liveProductRepository, productQueryPort, aiClient);
    }

    private Live 예약된_라이브() {
        when(host.getId()).thenReturn(HOST_ID);
        return Live.schedule(host, "빈티지 데님 라이브", null, null, LocalDateTime.now().plusDays(1));
    }

    private LiveProductLinkRequest 연결_요청() {
        return new LiveProductLinkRequest(PRODUCT_ID, (short) 0);
    }

    @Test
    void 호스트_본인_상품이면_연결된다() {
        Live live = 예약된_라이브();
        when(liveRepository.findById(LIVE_ID)).thenReturn(Optional.of(live));
        when(productQueryPort.findById(PRODUCT_ID))
                .thenReturn(Optional.of(new ProductSummary(PRODUCT_ID, HOST_ID, "리바이스 501 빈티지")));
        when(liveProductRepository.save(any(LiveProduct.class)))
                .thenAnswer(invocation -> invocation.getArgument(0));
        // 응답에 상품 카드(브랜드·가격·썸네일)까지 실리므로 연결 직후에도 카드를 조회한다.
        when(productQueryPort.findCards(List.of(PRODUCT_ID))).thenReturn(Map.of(
                PRODUCT_ID,
                new ProductCard(PRODUCT_ID, "리바이스 501 빈티지", "Levi's", 45000L,
                        "DIRECT_SALE", "ON_SALE", "A", "https://cdn.example.com/p/2001.jpg",
                        null, null, null, null, null, null)));

        var response = liveProductService.linkProduct(HOST_ID, LIVE_ID, 연결_요청());

        assertThat(response.productId()).isEqualTo(PRODUCT_ID);
        assertThat(response.productTitle()).isEqualTo("리바이스 501 빈티지");
        assertThat(response.brandName()).isEqualTo("Levi's");
        assertThat(response.price()).isEqualTo(45000L);
        assertThat(response.saleType()).isEqualTo("DIRECT_SALE");
        assertThat(response.saleStatus()).isEqualTo("ON_SALE");
        assertThat(response.thumbnailUrl()).isEqualTo("https://cdn.example.com/p/2001.jpg");
        // 판매자 실시간 발언(STT) 없이도 가격 같은 반복질문에 답할 수 있게, 편성 시점에
        // 상품 정보를 근거 문서로 seed한다(-571, CH024).
        verify(aiClient).seedChatRagDocument(eq(LIVE_ID), any(SeedChatDocumentRequest.class));
    }

    @Test
    void 연결하면_상품_정보가_반복질문_근거_문서로_seed된다() {
        Live live = 예약된_라이브();
        when(liveRepository.findById(LIVE_ID)).thenReturn(Optional.of(live));
        when(productQueryPort.findById(PRODUCT_ID))
                .thenReturn(Optional.of(new ProductSummary(PRODUCT_ID, HOST_ID, "리바이스 501 빈티지")));
        when(liveProductRepository.existsByProductIdAndRemovedAtIsNullAndLive_StatusIn(
                        PRODUCT_ID, Set.of(LiveStatus.SCHEDULED, LiveStatus.LIVE)))
                .thenReturn(false);
        when(liveProductRepository.save(any(LiveProduct.class)))
                .thenAnswer(invocation -> invocation.getArgument(0));
        when(productQueryPort.findCards(List.of(PRODUCT_ID))).thenReturn(Map.of(
                PRODUCT_ID,
                new ProductCard(PRODUCT_ID, "리바이스 501 빈티지", "Levi's", 45000L,
                        "DIRECT_SALE", "ON_SALE", "A", null, "데님", Map.of("허리", 76), "밑단 해짐",
                        "32", "blue", "90년대 미국 생산")));

        liveProductService.linkProduct(HOST_ID, LIVE_ID, 연결_요청());

        // 한 줄 문장이 아니라 필드를 나눠 보낸다(CH007). 문장은 AI가 만든다.
        ArgumentCaptor<SeedChatDocumentRequest> captor = ArgumentCaptor.forClass(SeedChatDocumentRequest.class);
        verify(aiClient).seedChatRagDocument(eq(LIVE_ID), captor.capture());
        assertThat(captor.getValue()).isEqualTo(new SeedChatDocumentRequest(
                PRODUCT_ID, "리바이스 501 빈티지", "Levi's", "A", "데님", Map.of("허리", 76), 45000L,
                "DIRECT_SALE", "32", "blue", "밑단 해짐", "90년대 미국 생산"));
    }

    @Test
    void seed_실패해도_상품_연결은_성공한다() {
        // AI 게이트웨이 장애는 보조 기능(근거 문서 seed)만 못 하게 할 뿐, 편성 자체를 막으면 안 된다.
        Live live = 예약된_라이브();
        when(liveRepository.findById(LIVE_ID)).thenReturn(Optional.of(live));
        when(productQueryPort.findById(PRODUCT_ID))
                .thenReturn(Optional.of(new ProductSummary(PRODUCT_ID, HOST_ID, "리바이스 501 빈티지")));
        when(liveProductRepository.existsByProductIdAndRemovedAtIsNullAndLive_StatusIn(
                        PRODUCT_ID, Set.of(LiveStatus.SCHEDULED, LiveStatus.LIVE)))
                .thenReturn(false);
        when(liveProductRepository.save(any(LiveProduct.class)))
                .thenAnswer(invocation -> invocation.getArgument(0));
        when(productQueryPort.findCards(List.of(PRODUCT_ID))).thenReturn(Map.of(
                PRODUCT_ID,
                new ProductCard(PRODUCT_ID, "리바이스 501 빈티지", "Levi's", 45000L,
                        "DIRECT_SALE", "ON_SALE", "A", null, null, null, null, null, null, null)));
        willThrow(new RestClientException("connection refused"))
                .given(aiClient).seedChatRagDocument(anyLong(), any(SeedChatDocumentRequest.class));

        var response = liveProductService.linkProduct(HOST_ID, LIVE_ID, 연결_요청());

        assertThat(response.productId()).isEqualTo(PRODUCT_ID);
    }

    @Test
    void 상품이_삭제됐어도_연결_목록에서_사라지지_않는다() {
        // 목록 조회는 호스트 검증을 하지 않는다(비회원도 본다) — 호스트 스텁을 두면 불필요 스텁이 된다.
        Live live = Live.openNow(host, "빈티지 데님 라이브", null, null, LocalDateTime.now());
        when(liveRepository.existsById(LIVE_ID)).thenReturn(true);
        when(liveProductRepository.findByLiveIdAndRemovedAtIsNullOrderBySortOrderAsc(LIVE_ID))
                .thenReturn(List.of(LiveProduct.link(live, PRODUCT_ID, (short) 0, LocalDateTime.now())));
        // 연결 당시 있던 상품이 이후 삭제된 상황 — 카드가 없다.
        when(productQueryPort.findCards(List.of(PRODUCT_ID))).thenReturn(Map.of());

        var products = liveProductService.getLinkedProducts(LIVE_ID);

        // 조용히 사라지면 호스트가 왜 하나가 없어졌는지 알 수 없다. 상품 필드만 빈다.
        assertThat(products).hasSize(1);
        assertThat(products.get(0).productId()).isEqualTo(PRODUCT_ID);
        assertThat(products.get(0).productTitle()).isNull();
        assertThat(products.get(0).brandName()).isNull();
    }

    @Test
    void 남의_상품은_연결할_수_없다() {
        Live live = 예약된_라이브();
        when(liveRepository.findById(LIVE_ID)).thenReturn(Optional.of(live));
        when(productQueryPort.findById(PRODUCT_ID))
                .thenReturn(Optional.of(new ProductSummary(PRODUCT_ID, OTHER_MEMBER_ID, "남의 상품")));
        LiveProductLinkRequest request = 연결_요청();

        assertThatThrownBy(() -> liveProductService.linkProduct(HOST_ID, LIVE_ID, request))
                .isInstanceOf(CustomException.class)
                .hasFieldOrPropertyWithValue("errorCode", ErrorCode.NOT_PRODUCT_OWNER);
        verify(liveProductRepository, never()).save(any());
    }

    @Test
    void 본인_라이브가_아니면_연결할_수_없다() {
        when(host.getId()).thenReturn(HOST_ID);
        Live 남의_라이브 = Live.openNow(host, "남의 라이브", null, null, LocalDateTime.now());
        when(liveRepository.findById(LIVE_ID)).thenReturn(Optional.of(남의_라이브));
        LiveProductLinkRequest request = 연결_요청();

        assertThatThrownBy(() -> liveProductService.linkProduct(OTHER_MEMBER_ID, LIVE_ID, request))
                .isInstanceOf(CustomException.class)
                .hasFieldOrPropertyWithValue("errorCode", ErrorCode.NOT_LIVE_HOST);
    }

    @Test
    void 이미_연결된_상품은_중복_연결되지_않는다() {
        // 같은 라이브에 이미 걸려 있는 상품도 "아직 끝나지 않은 라이브에 걸림"에 해당한다 —
        // 지금 편집 중인 라이브 자신도 SCHEDULED라 이 라이브 무관 조회에 그대로 잡힌다.
        Live live = 예약된_라이브();
        when(liveRepository.findById(LIVE_ID)).thenReturn(Optional.of(live));
        when(productQueryPort.findById(PRODUCT_ID))
                .thenReturn(Optional.of(new ProductSummary(PRODUCT_ID, HOST_ID, "리바이스 501 빈티지")));
        when(liveProductRepository.existsByProductIdAndRemovedAtIsNullAndLive_StatusIn(
                        PRODUCT_ID, Set.of(LiveStatus.SCHEDULED, LiveStatus.LIVE)))
                .thenReturn(true);
        LiveProductLinkRequest request = 연결_요청();

        assertThatThrownBy(() -> liveProductService.linkProduct(HOST_ID, LIVE_ID, request))
                .isInstanceOf(CustomException.class)
                .hasFieldOrPropertyWithValue("errorCode", ErrorCode.PRODUCT_ALREADY_LINKED);
        verify(liveProductRepository, never()).save(any());
    }

    @Test
    void 종료된_라이브에만_걸려있던_상품은_다시_연결할_수_있다() {
        // 방송 종료 후에는 편성을 바꿀 수 없어 removedAt이 끝내 채워지지 않는다 — 그걸
        // "여전히 활성"으로 치면 이미 방송했던 상품을 다음 라이브에 다시 걸 수 없게 된다.
        Live live = 예약된_라이브();
        when(liveRepository.findById(LIVE_ID)).thenReturn(Optional.of(live));
        when(productQueryPort.findById(PRODUCT_ID))
                .thenReturn(Optional.of(new ProductSummary(PRODUCT_ID, HOST_ID, "리바이스 501 빈티지")));
        when(liveProductRepository.existsByProductIdAndRemovedAtIsNullAndLive_StatusIn(
                        PRODUCT_ID, Set.of(LiveStatus.SCHEDULED, LiveStatus.LIVE)))
                .thenReturn(false);
        when(liveProductRepository.save(any(LiveProduct.class)))
                .thenAnswer(invocation -> invocation.getArgument(0));
        when(productQueryPort.findCards(List.of(PRODUCT_ID))).thenReturn(Map.of(
                PRODUCT_ID,
                new ProductCard(PRODUCT_ID, "리바이스 501 빈티지", "Levi's", 45000L,
                        "DIRECT_SALE", "ON_SALE", "A", "https://cdn.example.com/p/2001.jpg",
                        null, null, null, null, null, null)));

        var response = liveProductService.linkProduct(HOST_ID, LIVE_ID, 연결_요청());

        assertThat(response.productId()).isEqualTo(PRODUCT_ID);
    }

    @Test
    void 개설_시_아직_끝나지_않은_다른_라이브에_걸린_상품은_편성할_수_없다() {
        Live live = Live.schedule(host, "빈티지 데님 라이브", null, null, LocalDateTime.now().plusDays(1));
        when(productQueryPort.findById(PRODUCT_ID))
                .thenReturn(Optional.of(new ProductSummary(PRODUCT_ID, HOST_ID, "리바이스 501 빈티지")));
        when(liveProductRepository.existsByProductIdAndRemovedAtIsNullAndLive_StatusIn(
                        PRODUCT_ID, Set.of(LiveStatus.SCHEDULED, LiveStatus.LIVE)))
                .thenReturn(true);
        List<Long> 편성 = List.of(PRODUCT_ID);

        assertThatThrownBy(() -> liveProductService.linkProductsOnCreate(HOST_ID, live, 편성))
                .isInstanceOf(CustomException.class)
                .hasFieldOrPropertyWithValue("errorCode", ErrorCode.PRODUCT_ALREADY_LINKED);
        verify(liveProductRepository, never()).save(any());
    }

    @Test
    void 존재하지_않는_상품은_연결할_수_없다() {
        Live live = 예약된_라이브();
        when(liveRepository.findById(LIVE_ID)).thenReturn(Optional.of(live));
        when(productQueryPort.findById(PRODUCT_ID)).thenReturn(Optional.empty());
        LiveProductLinkRequest request = 연결_요청();

        assertThatThrownBy(() -> liveProductService.linkProduct(HOST_ID, LIVE_ID, request))
                .isInstanceOf(CustomException.class)
                .hasFieldOrPropertyWithValue("errorCode", ErrorCode.PRODUCT_NOT_FOUND);
    }

    @Test
    void 연결_해제하면_삭제하지_않고_제외_시각을_남긴다() {
        Live live = 예약된_라이브();
        when(liveRepository.findById(LIVE_ID)).thenReturn(Optional.of(live));
        LiveProduct linked = LiveProduct.link(live, PRODUCT_ID, (short) 0, LocalDateTime.now());
        when(liveProductRepository.findByLiveIdAndProductIdAndRemovedAtIsNull(LIVE_ID, PRODUCT_ID))
                .thenReturn(Optional.of(linked));

        liveProductService.unlinkProduct(HOST_ID, LIVE_ID, PRODUCT_ID);

        assertThat(linked.getRemovedAt()).isNotNull();
        assertThat(linked.isLinked()).isFalse();
        // 다시보기 타임라인(LIVE-008) 근거가 남아야 하므로 물리 삭제하지 않는다.
        verify(liveProductRepository, never()).delete(any());
    }

    @Test
    void 연결되지_않은_상품은_해제할_수_없다() {
        Live live = 예약된_라이브();
        when(liveRepository.findById(LIVE_ID)).thenReturn(Optional.of(live));
        when(liveProductRepository.findByLiveIdAndProductIdAndRemovedAtIsNull(LIVE_ID, PRODUCT_ID))
                .thenReturn(Optional.empty());

        assertThatThrownBy(() -> liveProductService.unlinkProduct(HOST_ID, LIVE_ID, PRODUCT_ID))
                .isInstanceOf(CustomException.class)
                .hasFieldOrPropertyWithValue("errorCode", ErrorCode.LIVE_PRODUCT_NOT_FOUND);
    }

    @Test
    void 방송이_시작되면_상품을_추가할_수_없다() {
        // 운영 정책 — 시청자가 보고 있는 판매 목록이 도중에 바뀌면 안 된다.
        when(host.getId()).thenReturn(HOST_ID);
        Live 진행중인_라이브 = Live.openNow(host, "빈티지 데님 라이브", null, null, LocalDateTime.now());
        when(liveRepository.findById(LIVE_ID)).thenReturn(Optional.of(진행중인_라이브));
        LiveProductLinkRequest request = 연결_요청();

        assertThatThrownBy(() -> liveProductService.linkProduct(HOST_ID, LIVE_ID, request))
                .isInstanceOf(CustomException.class)
                .hasFieldOrPropertyWithValue("errorCode", ErrorCode.INVALID_LIVE_STATE);
        verify(liveProductRepository, never()).save(any());
    }

    @Test
    void 방송이_시작되면_상품을_제외할_수_없다() {
        when(host.getId()).thenReturn(HOST_ID);
        Live 진행중인_라이브 = Live.openNow(host, "빈티지 데님 라이브", null, null, LocalDateTime.now());
        when(liveRepository.findById(LIVE_ID)).thenReturn(Optional.of(진행중인_라이브));

        assertThatThrownBy(() -> liveProductService.unlinkProduct(HOST_ID, LIVE_ID, PRODUCT_ID))
                .isInstanceOf(CustomException.class)
                .hasFieldOrPropertyWithValue("errorCode", ErrorCode.INVALID_LIVE_STATE);
    }

    @Test
    void 개설_시_편성한_상품이_순서대로_저장된다() {
        Live live = Live.schedule(host, "빈티지 데님 라이브", null, null, LocalDateTime.now().plusDays(1));
        when(productQueryPort.findById(2001L))
                .thenReturn(Optional.of(new ProductSummary(2001L, HOST_ID, "리바이스 501")));
        when(productQueryPort.findById(2002L))
                .thenReturn(Optional.of(new ProductSummary(2002L, HOST_ID, "칼하트 워크팬츠")));

        liveProductService.linkProductsOnCreate(HOST_ID, live, List.of(2001L, 2002L));

        ArgumentCaptor<LiveProduct> captor = ArgumentCaptor.forClass(LiveProduct.class);
        verify(liveProductRepository, times(2)).save(captor.capture());
        assertThat(captor.getAllValues())
                .extracting(LiveProduct::getProductId, LiveProduct::getSortOrder)
                .containsExactly(tuple(2001L, (short) 0), tuple(2002L, (short) 1));
    }

    @Test
    void 개설_시_같은_상품을_두_번_담으면_거부된다() {
        // DB 부분 UNIQUE 인덱스에 걸려 500 이 되기 전에 걸러낸다.
        Live live = Live.schedule(host, "빈티지 데님 라이브", null, null, LocalDateTime.now().plusDays(1));
        List<Long> 중복_편성 = List.of(PRODUCT_ID, PRODUCT_ID);

        assertThatThrownBy(() -> liveProductService.linkProductsOnCreate(HOST_ID, live, 중복_편성))
                .isInstanceOf(CustomException.class)
                .hasFieldOrPropertyWithValue("errorCode", ErrorCode.PRODUCT_ALREADY_LINKED);
        verify(liveProductRepository, never()).save(any());
    }

    @Test
    void 개설_시_남의_상품은_편성할_수_없다() {
        Live live = Live.schedule(host, "빈티지 데님 라이브", null, null, LocalDateTime.now().plusDays(1));
        when(productQueryPort.findById(PRODUCT_ID))
                .thenReturn(Optional.of(new ProductSummary(PRODUCT_ID, OTHER_MEMBER_ID, "남의 상품")));
        List<Long> 편성 = List.of(PRODUCT_ID);

        assertThatThrownBy(() -> liveProductService.linkProductsOnCreate(HOST_ID, live, 편성))
                .isInstanceOf(CustomException.class)
                .hasFieldOrPropertyWithValue("errorCode", ErrorCode.NOT_PRODUCT_OWNER);
    }

    @Test
    void 연결_해제하면_AI에서_그_상품_근거_문서를_지운다() {
        // 해제한 상품의 seed가 방송 내내 답변 근거로 남으면 안 된다(CH007).
        Live live = 예약된_라이브();
        when(liveRepository.findById(LIVE_ID)).thenReturn(Optional.of(live));
        when(liveProductRepository.findByLiveIdAndProductIdAndRemovedAtIsNull(LIVE_ID, PRODUCT_ID))
                .thenReturn(Optional.of(LiveProduct.link(live, PRODUCT_ID, (short) 0, LocalDateTime.now())));

        liveProductService.unlinkProduct(HOST_ID, LIVE_ID, PRODUCT_ID);

        verify(aiClient).deleteChatProduct(LIVE_ID, PRODUCT_ID);
    }

    @Test
    void AI_해제_알림이_실패해도_연결_해제는_성공한다() {
        Live live = 예약된_라이브();
        when(liveRepository.findById(LIVE_ID)).thenReturn(Optional.of(live));
        LiveProduct linked = LiveProduct.link(live, PRODUCT_ID, (short) 0, LocalDateTime.now());
        when(liveProductRepository.findByLiveIdAndProductIdAndRemovedAtIsNull(LIVE_ID, PRODUCT_ID))
                .thenReturn(Optional.of(linked));
        willThrow(new RestClientException("connection refused"))
                .given(aiClient).deleteChatProduct(LIVE_ID, PRODUCT_ID);

        liveProductService.unlinkProduct(HOST_ID, LIVE_ID, PRODUCT_ID);

        assertThat(linked.isLinked()).isFalse();
    }

    @Test
    void 값이_없는_필드와_빈_실측은_seed에서_뺀다() {
        ProductCard card = new ProductCard(PRODUCT_ID, "니트", null, null, "AUCTION", "AUCTION_SCHEDULED",
                null, null, null, Map.of(), null, null, null, null);

        liveProductService.seedChatRagDocument(LIVE_ID, card);

        verify(aiClient).seedChatRagDocument(LIVE_ID, new SeedChatDocumentRequest(
                PRODUCT_ID, "니트", null, null, null, null, null, "AUCTION", null, null, null, null));
    }
}
