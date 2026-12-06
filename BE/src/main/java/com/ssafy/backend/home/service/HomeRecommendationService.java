package com.ssafy.backend.home.service;

import com.ssafy.backend.home.dto.response.HomeRecommendationItemResponse;
import com.ssafy.backend.home.dto.response.HomeRecommendationResponse;
import com.ssafy.backend.home.dto.response.ProductCardResponse;
import com.ssafy.backend.home.dto.response.RecommendationReasonResponse;
import com.ssafy.backend.home.repository.HomeProductQueryRepository;
import com.ssafy.backend.member.repository.MemberInterestBrandRepository;
import com.ssafy.backend.member.repository.MemberInterestCategoryRepository;
import com.ssafy.backend.product.entity.Product;
import com.ssafy.backend.product.entity.SaleStatus;
import com.ssafy.backend.product.repository.CategoryRepository;
import com.ssafy.backend.recommend.entity.PersonalizedRecommendation;
import com.ssafy.backend.recommend.repository.PersonalizedRecommendationRepository;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.function.Function;
import java.util.stream.Collectors;
import lombok.RequiredArgsConstructor;
import org.springframework.data.domain.PageRequest;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 홈 개인화 추천(REC-001, CH004 2단계). <b>AI를 부르지 않는다</b> — 야간 배치가 채운
 * {@code personalized_recommendation} 캐시와 DB 질의만 읽는다.
 *
 * <h2>채우는 순서</h2>
 * <ol>
 *   <li>개인화 캐시(근거: BID·PURCHASE·TRYON·WISH) — 배치 이후 팔린 상품은 노출 판매상태로 다시 거른다</li>
 *   <li>INTEREST — 온보딩 관심 카테고리(하위 포함)·관심 브랜드의 ON_SALE 상품, 최신순</li>
 *   <li>POPULAR — 최근 {@value #POPULAR_WINDOW_DAYS}일 찜이 많은 ON_SALE 상품</li>
 *   <li>LATEST — 최신 ON_SALE 상품</li>
 * </ol>
 *
 * <p>모든 단계에서 본인 상품·찜한 상품·이미 담은 상품을 빼고, 한 판매자 상품은
 * {@value #MAX_PER_SELLER}건까지만 담는다. 노출 상품이 있으면 빈 목록이 나가지 않는다.
 */
@Service
@RequiredArgsConstructor
@Transactional(readOnly = true)
public class HomeRecommendationService {

    static final int MAX_PER_SELLER = 2;
    static final int POPULAR_WINDOW_DAYS = 30;
    /** 폴백 단계마다 size의 이 배수만큼 후보를 읽는다. 본인·찜·판매자 상한으로 걸러질 몫이다. */
    static final int FALLBACK_FETCH_MULTIPLIER = 5;

    static final String INTEREST = "INTEREST";
    static final String POPULAR = "POPULAR";
    static final String LATEST = "LATEST";

    private final PersonalizedRecommendationRepository recommendationRepository;
    private final HomeProductQueryRepository productQueryRepository;
    private final MemberInterestCategoryRepository interestCategoryRepository;
    private final MemberInterestBrandRepository interestBrandRepository;
    private final CategoryRepository categoryRepository;
    private final ProductCardAssembler productCardAssembler;

    public HomeRecommendationResponse getRecommendations(Long memberId, int size) {
        Picker picker = new Picker(memberId, Set.copyOf(productQueryRepository.findWishedProductIds(memberId)), size);
        PageRequest fallbackPage = PageRequest.of(0, size * FALLBACK_FETCH_MULTIPLIER);

        fillPersonalized(memberId, picker);
        if (!picker.isFull()) {
            fillInterest(memberId, picker, fallbackPage);
        }
        if (!picker.isFull()) {
            List<Long> popularIds = productQueryRepository.findPopularProductIds(
                    LocalDateTime.now().minusDays(POPULAR_WINDOW_DAYS), SaleStatus.ON_SALE, fallbackPage);
            picker.offerAll(loadInOrder(popularIds), POPULAR);
        }
        if (!picker.isFull()) {
            picker.offerAll(
                    productQueryRepository.findBySaleStatusOrderByCreatedAtDesc(SaleStatus.ON_SALE, fallbackPage),
                    LATEST);
        }
        return toResponse(picker.picked(), memberId);
    }

    private void fillPersonalized(Long memberId, Picker picker) {
        List<PersonalizedRecommendation> cached = recommendationRepository.findByMemberIdOrderByRankAsc(memberId);
        if (cached.isEmpty()) {
            return;
        }
        Map<Long, Product> productsById = loadById(
                cached.stream().map(PersonalizedRecommendation::getProductId).toList());
        for (PersonalizedRecommendation row : cached) {
            Product product = productsById.get(row.getProductId());
            // 삭제 상품은 로드 단계에서 빠지고, 배치 이후 팔린 상품은 여기서 거른다.
            if (product == null || !SaleStatus.LISTED.contains(product.getSaleStatus())) {
                continue;
            }
            picker.offer(product, row.getAnchorType(), row.getAnchorProductId());
            if (picker.isFull()) {
                return;
            }
        }
    }

    private void fillInterest(Long memberId, Picker picker, PageRequest page) {
        List<Long> categoryIds = interestCategoryRepository.findByMember_Id(memberId).stream()
                .map(interest -> interest.getId().getCategoryId())
                .toList();
        List<String> lowerBrandNames = interestBrandRepository.findByMember_Id(memberId).stream()
                .map(interest -> interest.getBrand().getName())
                .filter(Objects::nonNull)
                .map(name -> name.toLowerCase(Locale.ROOT))
                .distinct()
                .toList();

        List<Product> candidates = new ArrayList<>();
        if (!categoryIds.isEmpty()) {
            CategoryTree tree = CategoryTree.of(categoryRepository.findAllByOrderByIdAsc());
            candidates.addAll(productQueryRepository.findByCategoryIdInAndSaleStatusOrderByCreatedAtDesc(
                    tree.selfAndDescendantIds(categoryIds), SaleStatus.ON_SALE, page));
        }
        if (!lowerBrandNames.isEmpty()) {
            candidates.addAll(productQueryRepository.findByBrandNamesIgnoreCase(
                    lowerBrandNames, SaleStatus.ON_SALE, page));
        }
        // 카테고리·브랜드 두 결과를 하나의 최신순으로 합친다. 양쪽에 다 걸린 상품은 Picker가 한 번만 담는다.
        candidates.sort(Comparator.comparing(
                Product::getCreatedAt, Comparator.nullsLast(Comparator.reverseOrder())));
        picker.offerAll(candidates, INTEREST);
    }

    private HomeRecommendationResponse toResponse(List<Pick> picks, Long memberId) {
        List<ProductCardResponse> cards =
                productCardAssembler.toCards(picks.stream().map(Pick::product).toList(), memberId);
        Map<Long, String> anchorNames = loadById(picks.stream()
                        .map(Pick::anchorProductId)
                        .filter(Objects::nonNull)
                        .distinct()
                        .toList())
                .values().stream()
                .collect(Collectors.toMap(Product::getId, Product::getTitle));

        List<HomeRecommendationItemResponse> items = new ArrayList<>(picks.size());
        for (int i = 0; i < picks.size(); i++) {
            Pick pick = picks.get(i);
            items.add(new HomeRecommendationItemResponse(
                    cards.get(i),
                    new RecommendationReasonResponse(
                            pick.type(),
                            pick.anchorProductId(),
                            pick.anchorProductId() == null ? null : anchorNames.get(pick.anchorProductId()))));
        }
        return new HomeRecommendationResponse(items);
    }

    private Map<Long, Product> loadById(List<Long> ids) {
        if (ids.isEmpty()) {
            return Map.of();
        }
        return productQueryRepository.findByIdIn(ids).stream()
                .collect(Collectors.toMap(Product::getId, Function.identity()));
    }

    /** ID 순서대로 상품을 돌려준다. 없는(삭제된) ID는 건너뛴다. */
    private List<Product> loadInOrder(List<Long> ids) {
        Map<Long, Product> productsById = loadById(ids);
        return ids.stream().map(productsById::get).filter(Objects::nonNull).toList();
    }

    private record Pick(Product product, String type, Long anchorProductId) {
    }

    /** 담을 상품을 고른다. 본인·찜·중복을 빼고 판매자당 상한을 지킨다. */
    private static final class Picker {

        private final Long memberId;
        private final Set<Long> wishedProductIds;
        private final int size;
        private final List<Pick> picks = new ArrayList<>();
        private final Set<Long> pickedProductIds = new HashSet<>();
        private final Map<Long, Integer> countBySellerId = new HashMap<>();

        private Picker(Long memberId, Set<Long> wishedProductIds, int size) {
            this.memberId = memberId;
            this.wishedProductIds = wishedProductIds;
            this.size = size;
        }

        boolean isFull() {
            return picks.size() >= size;
        }

        void offerAll(List<Product> products, String type) {
            for (Product product : products) {
                if (isFull()) {
                    return;
                }
                offer(product, type, null);
            }
        }

        void offer(Product product, String type, Long anchorProductId) {
            Long sellerId = product.getSeller().getId();
            if (isFull()
                    || Objects.equals(sellerId, memberId)
                    || wishedProductIds.contains(product.getId())
                    || pickedProductIds.contains(product.getId())
                    || countBySellerId.getOrDefault(sellerId, 0) >= MAX_PER_SELLER) {
                return;
            }
            picks.add(new Pick(product, type, anchorProductId));
            pickedProductIds.add(product.getId());
            countBySellerId.merge(sellerId, 1, Integer::sum);
        }

        List<Pick> picked() {
            return picks;
        }
    }
}
