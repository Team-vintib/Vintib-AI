package com.ssafy.backend.home.service;

import com.ssafy.backend.product.entity.Category;
import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * 카테고리 마스터를 트리로 펼쳐 "이 카테고리와 그 아래 전부"의 ID를 구한다.
 *
 * <p>상품은 소분류(depth=3)에 달리므로, 대분류 탭(HOME-001)이나 회원 관심 카테고리(홈 추천
 * INTEREST)로 상품을 찾으려면 하위 카테고리까지 펼쳐야 한다. 두 곳이 같은 규칙을 쓰도록 여기 모은다.
 * 트리 깊이가 늘어나도 재귀로 그대로 대응한다.
 */
public final class CategoryTree {

    private final Map<Long, List<Long>> childIdsByParentId;

    private CategoryTree(Map<Long, List<Long>> childIdsByParentId) {
        this.childIdsByParentId = childIdsByParentId;
    }

    /** 카테고리 마스터 전체로 만든다. 순서는 넘긴 목록 순서를 따른다. */
    public static CategoryTree of(List<Category> categories) {
        Map<Long, List<Long>> childIdsByParentId = new LinkedHashMap<>();
        categories.forEach(category -> childIdsByParentId
                .computeIfAbsent(category.getParentId(), key -> new ArrayList<>())
                .add(category.getId()));
        return new CategoryTree(childIdsByParentId);
    }

    /** {@code rootId} 자신과 모든 하위 카테고리 ID(깊이 무관). 자신이 맨 앞이다. */
    public List<Long> selfAndDescendantIds(Long rootId) {
        List<Long> ids = new ArrayList<>(List.of(rootId));
        collectDescendantIds(rootId, ids);
        return ids;
    }

    /** 여러 카테고리 각각의 {@link #selfAndDescendantIds(Long)}를 중복 없이 합친다. */
    public Set<Long> selfAndDescendantIds(Collection<Long> rootIds) {
        Set<Long> ids = new LinkedHashSet<>();
        rootIds.forEach(rootId -> ids.addAll(selfAndDescendantIds(rootId)));
        return ids;
    }

    private void collectDescendantIds(Long parentId, List<Long> out) {
        for (Long childId : childIdsByParentId.getOrDefault(parentId, List.of())) {
            out.add(childId);
            collectDescendantIds(childId, out);
        }
    }
}
