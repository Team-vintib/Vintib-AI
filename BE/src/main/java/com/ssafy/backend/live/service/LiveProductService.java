package com.ssafy.backend.live.service;

import com.ssafy.backend.global.client.AiClient;
import com.ssafy.backend.global.client.dto.SeedChatDocumentRequest;
import com.ssafy.backend.global.exception.CustomException;
import com.ssafy.backend.global.exception.ErrorCode;
import com.ssafy.backend.live.dto.request.LiveProductLinkRequest;
import com.ssafy.backend.live.dto.response.LiveProductResponse;
import com.ssafy.backend.live.entity.Live;
import com.ssafy.backend.live.entity.LiveProduct;
import com.ssafy.backend.live.entity.LiveStatus;
import com.ssafy.backend.live.port.ProductQueryPort;
import com.ssafy.backend.live.port.ProductQueryPort.CategorySummary;
import com.ssafy.backend.live.port.ProductQueryPort.ProductCard;
import com.ssafy.backend.live.port.ProductQueryPort.ProductSummary;
import com.ssafy.backend.live.repository.LiveProductRepository;
import com.ssafy.backend.live.repository.LiveRepository;
import java.time.LocalDateTime;
import java.util.Collection;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.client.RestClientException;

/**
 * 라이브 상품 편성(LIVE-003).
 *
 * <p>{@link LiveService}와 분리한 이유는 관심사가 다르기 때문이다 — 이쪽은 방 자체가 아니라
 * 방에 걸리는 상품 목록을 다룬다. 상품 조회는 {@link ProductQueryPort}만 거친다.
 */
@Slf4j
@Service
@RequiredArgsConstructor
@Transactional(readOnly = true)
public class LiveProductService {

    // 아직 끝나지 않은 방송 상태 — 이 상태의 방송에 상품이 걸려 있으면 다른 방송에 또 걸 수 없다.
    private static final Set<LiveStatus> OPEN_LIVE_STATUSES = Set.of(LiveStatus.SCHEDULED, LiveStatus.LIVE);

    private final LiveRepository liveRepository;
    private final LiveProductRepository liveProductRepository;
    private final ProductQueryPort productQueryPort;
    private final AiClient aiClient;

    /**
     * 라이브 개설과 동시에 판매 상품을 편성한다.
     *
     * <p>개설 트랜잭션 안에서 호출되므로 라이브 조회·호스트 검증을 다시 하지 않는다. 대신
     * 상품 소유·중복 검증은 그대로 건다. 편성 순서는 요청에 담긴 순서를 그대로 쓴다.
     */
    @Transactional
    public void linkProductsOnCreate(Long hostId, Live live, List<Long> productIds) {
        // 같은 상품을 두 번 담아 보내면 부분 UNIQUE 인덱스(ux_live_product_active)에 걸려
        // 500 으로 새어 나간다. 저장 전에 걸러 400 으로 돌려준다.
        if (Set.copyOf(productIds).size() != productIds.size()) {
            throw new CustomException(ErrorCode.PRODUCT_ALREADY_LINKED);
        }

        LocalDateTime now = LocalDateTime.now();
        short sortOrder = 0;
        Map<Long, ProductCard> cards = productQueryPort.findCards(productIds);

        for (Long productId : productIds) {
            ProductSummary product = findProduct(productId);
            if (!product.sellerId().equals(hostId)) {
                throw new CustomException(ErrorCode.NOT_PRODUCT_OWNER);
            }
            // 아직 끝나지 않은 다른 라이브에 이미 걸려 있는 상품을 또 걸면 상품 상세의
            // "연결된 라이브" 조회가 라이브 무관 유일성을 전제하고 있어 깨진다 — 여기서
            // 400/409로 막는다. 종료/취소된 라이브의 연결은 재사용을 막지 않는다.
            if (liveProductRepository.existsByProductIdAndRemovedAtIsNullAndLive_StatusIn(
                    productId, OPEN_LIVE_STATUSES)) {
                throw new CustomException(ErrorCode.PRODUCT_ALREADY_LINKED);
            }
            liveProductRepository.save(LiveProduct.link(live, product.id(), sortOrder++, now));
            seedChatRagDocument(live.getId(), cards.get(productId));
        }
    }

    /**
     * 라이브에 상품을 연결한다. <b>방송 시작 전(SCHEDULED)에만 가능하다</b> — 방송 도중에는
     * 편성을 바꿀 수 없다(운영 정책).
     *
     * <p>호스트 본인의 상품만 걸 수 있다 — 남의 상품을 자기 방송에 올리는 것을 막는다.
     */
    @Transactional
    public LiveProductResponse linkProduct(Long hostId, Long liveId, LiveProductLinkRequest request) {
        Live live = findEditableLive(hostId, liveId);
        ProductSummary product = findProduct(request.productId());

        if (!product.sellerId().equals(hostId)) {
            throw new CustomException(ErrorCode.NOT_PRODUCT_OWNER);
        }
        // 같은 라이브 중복뿐 아니라, 아직 끝나지 않은 다른 라이브에 이미 걸려 있는 경우도
        // 막는다 — 상품 상세의 "연결된 라이브" 조회가 라이브 무관 유일성을 전제한다.
        // 종료/취소된 라이브의 연결은 재사용을 막지 않는다.
        if (liveProductRepository.existsByProductIdAndRemovedAtIsNullAndLive_StatusIn(
                product.id(), OPEN_LIVE_STATUSES)) {
            throw new CustomException(ErrorCode.PRODUCT_ALREADY_LINKED);
        }

        LiveProduct linked = liveProductRepository.save(
                LiveProduct.link(live, product.id(), request.sortOrderOrDefault(), LocalDateTime.now()));

        ProductCard card = productQueryPort.findCards(List.of(product.id())).get(product.id());
        seedChatRagDocument(liveId, card);

        return LiveProductResponse.of(linked, card);
    }

    /**
     * 연결을 해제한다. 물리 삭제가 아니라 제외 시각을 남긴다 — 다시보기 타임라인(LIVE-008)의 근거가 된다.
     */
    @Transactional
    public void unlinkProduct(Long hostId, Long liveId, Long productId) {
        findEditableLive(hostId, liveId);

        LiveProduct linked = liveProductRepository
                .findByLiveIdAndProductIdAndRemovedAtIsNull(liveId, productId)
                .orElseThrow(() -> new CustomException(ErrorCode.LIVE_PRODUCT_NOT_FOUND));

        linked.unlink(LocalDateTime.now());
        // 해제한 상품의 seed가 방송 내내 답변 근거로 남지 않게 한다(CH007).
        deleteChatProduct(liveId, productId);
    }

    /**
     * 라이브의 카테고리. <b>편성 상품에서 유도한다</b> — {@code live} 테이블에는 카테고리 컬럼이 없다.
     *
     * <p>같은 사실을 두 군데 저장하면 반드시 어긋나므로, 편성 상품을 진실로 두고 카테고리는
     * 그때그때 파생시킨다. 여러 카테고리 상품을 걸면 카테고리도 여러 개가 된다 — 대표 하나를
     * 뽑지 않는 이유는, 아우터·하의·액세서리를 파는 방송이 세 탭 모두에서 검색돼야 하기 때문이다.
     */
    public List<CategorySummary> getLiveCategories(Long liveId) {
        List<Long> productIds = liveProductRepository
                .findByLiveIdAndRemovedAtIsNullOrderBySortOrderAsc(liveId).stream()
                .map(LiveProduct::getProductId)
                .toList();

        return productQueryPort.findRootCategories(productIds);
    }

    /**
     * 라이브 여러 건의 카테고리를 한 번에 구한다. 목록 화면용 — 라이브마다
     * {@link #getLiveCategories}를 부르면 N+1이 된다.
     */
    public List<Long> findProductIdsInCategories(Collection<Long> categoryIds) {
        return productQueryPort.findProductIdsInCategories(categoryIds);
    }

    public Map<Long, List<CategorySummary>> getCategoriesByLiveIds(Collection<Long> liveIds) {
        if (liveIds.isEmpty()) {
            return Map.of();
        }

        List<LiveProduct> linked = liveProductRepository.findByLiveIdInAndRemovedAtIsNull(liveIds);
        Map<Long, CategorySummary> categoryByProductId = productQueryPort.findRootCategoryByProductId(
                linked.stream().map(LiveProduct::getProductId).distinct().toList());

        return linked.stream()
                .filter(liveProduct -> categoryByProductId.containsKey(liveProduct.getProductId()))
                .collect(Collectors.groupingBy(
                        liveProduct -> liveProduct.getLive().getId(),
                        Collectors.collectingAndThen(
                                Collectors.toList(),
                                items -> items.stream()
                                        .map(item -> categoryByProductId.get(item.getProductId()))
                                        .distinct()
                                        .sorted(Comparator.comparing(CategorySummary::id))
                                        .toList())));
    }

    /**
     * 현재 연결 중인 상품 목록. 제외된 건은 빠진다.
     *
     * <p>상품 정보는 <b>한 번에</b> 가져온다. 편성 상품마다 조회하면 상품 수만큼 쿼리가 나가는데,
     * 시청 화면은 시청자가 들어올 때마다 열려서 그 비용이 그대로 쌓인다.
     */
    public List<LiveProductResponse> getLinkedProducts(Long liveId) {
        if (!liveRepository.existsById(liveId)) {
            throw new CustomException(ErrorCode.LIVE_NOT_FOUND);
        }

        List<LiveProduct> linked =
                liveProductRepository.findByLiveIdAndRemovedAtIsNullOrderBySortOrderAsc(liveId);
        Map<Long, ProductCard> cards =
                productQueryPort.findCards(linked.stream().map(LiveProduct::getProductId).toList());

        // 연결 당시 있던 상품이 이후 삭제될 수 있다. 그때는 카드가 없어 상품 필드만 비고
        // 연결 자체는 목록에 남는다 — 조용히 사라지면 호스트가 이유를 알 수 없다.
        return linked.stream()
                .map(liveProduct -> LiveProductResponse.of(liveProduct, cards.get(liveProduct.getProductId())))
                .toList();
    }

    /** 이 방송에 편성돼 있는 상품인지. 제외된 건은 편성으로 보지 않는다. */
    public boolean isLinked(Long liveId, Long productId) {
        return liveProductRepository.existsByLiveIdAndProductIdAndRemovedAtIsNull(liveId, productId);
    }

    private Live findEditableLive(Long hostId, Long liveId) {
        Live live = liveRepository.findById(liveId)
                .orElseThrow(() -> new CustomException(ErrorCode.LIVE_NOT_FOUND));

        if (!live.isHostedBy(hostId)) {
            throw new CustomException(ErrorCode.NOT_LIVE_HOST);
        }
        if (!live.isOpenForEditing()) {
            throw new CustomException(ErrorCode.INVALID_LIVE_STATE);
        }

        return live;
    }

    private ProductSummary findProduct(Long productId) {
        return productQueryPort.findById(productId)
                .orElseThrow(() -> new CustomException(ErrorCode.PRODUCT_NOT_FOUND));
    }

    /**
     * 상품 정보를 반복질문·채팅 에이전트 근거 문서로 seed한다(-571, CH024). 판매자 실시간 발언(STT)
     * 캡처 파이프라인이 아직 없어서, 이미 DB에 있는 상품 정보만으로도 답할 수 있는 질문은 이걸로
     * 채운다. 실패해도(AI 장애 등) 편성·수정 자체는 막지 않는다 — 보조 기능이다.
     *
     * <p>필드를 나눠 보낸다(CH007). 한 줄 문장은 AI가 같은 형식으로 만든다.
     */
    public void seedChatRagDocument(Long liveId, ProductCard card) {
        if (card == null) {
            return;
        }
        try {
            aiClient.seedChatRagDocument(liveId, toSeedRequest(card));
        } catch (RestClientException e) {
            log.warn("반복질문 근거 문서 seed 실패(liveId={}, productId={}): {}", liveId, card.id(), e.getMessage());
        }
    }

    /** 편성 해제·삭제된 상품의 근거 문서를 AI에서 지운다(CH007). 실패해도 해제·삭제는 막지 않는다. */
    public void deleteChatProduct(Long liveId, Long productId) {
        try {
            aiClient.deleteChatProduct(liveId, productId);
        } catch (RestClientException e) {
            log.warn("반복질문 근거 문서 해제 실패(liveId={}, productId={}): {}", liveId, productId, e.getMessage());
        }
    }

    /**
     * 상품이 편성돼 있는, 아직 끝나지 않은 방송(SCHEDULED/LIVE)의 ID. 상품 수정·삭제 후 근거 문서를
     * 맞출 대상이다({@link ChatProductDocumentSyncHook}).
     */
    public List<Long> findOpenLiveIds(Long productId) {
        return liveProductRepository.findLiveIdsByProductIdAndLiveStatusIn(productId, OPEN_LIVE_STATUSES);
    }

    /** 상품 카드 한 장. 상품이 없으면 {@code null}. */
    public ProductCard findCard(Long productId) {
        return productQueryPort.findCards(List.of(productId)).get(productId);
    }

    private static SeedChatDocumentRequest toSeedRequest(ProductCard card) {
        return new SeedChatDocumentRequest(
                card.id(),
                card.title(),
                card.brandName(),
                card.conditionGrade(),
                card.material(),
                card.measurements() == null || card.measurements().isEmpty() ? null : card.measurements(),
                card.price(),
                card.saleType(),
                card.sizeLabel(),
                card.color(),
                card.defectSummary(),
                card.description());
    }
}