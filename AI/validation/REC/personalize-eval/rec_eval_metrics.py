"""개인화 추천 오프라인 평가 지표 — numpy만 쓰는 순수 함수(CI에서 단위 테스트한다).

정의는 `docs/plans/AI/CH038-rec-eval-cleanup.md` 2.3 참고. 1:1 중고 거래라 가린 상품 자체를 맞히는
`exact_hit`은 거의 0이어서 참고용이고, 주 지표는 "그만큼 비슷한 상품을 맞혔는가"(`sim_hit`)다.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import numpy as np


def _unit_rows(vectors: np.ndarray) -> np.ndarray:
    arr = np.asarray(vectors, dtype=np.float64)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms[norms == 0.0] = 1.0
    return arr / norms


def _pair_cosines(vectors: np.ndarray) -> np.ndarray:
    """서로 다른 쌍(i<j)의 코사인. 벡터가 1개 이하면 빈 배열."""
    arr = np.asarray(vectors)
    if arr.ndim != 2 or len(arr) < 2:
        return np.empty(0)
    unit = _unit_rows(arr)
    sims = unit @ unit.T
    return sims[np.triu_indices(len(unit), k=1)]


def sim_hit(rec_ids: Sequence[int], heldout_id: int, catalog, tau: float) -> bool:
    """추천 중 가린 상품과 코사인이 `tau` 이상인 것이 하나라도 있는가."""
    ids = [pid for pid in rec_ids if pid in catalog.index_of]
    if not ids or heldout_id not in catalog.index_of:
        return False
    target = catalog.vectors[catalog.index_of[heldout_id]].astype(np.float64)
    rows = catalog.vectors[[catalog.index_of[pid] for pid in ids]].astype(np.float64)
    norm = float(np.linalg.norm(target))
    sims = (rows @ target) / (np.linalg.norm(rows, axis=1) * norm)
    return bool(np.any(sims >= tau))


def cat_hit(rec_ids: Sequence[int], heldout_id: int, catalog) -> bool | None:
    """추천 중 가린 상품과 카테고리가 같은 것이 있는가. 가린 상품에 카테고리가 없으면 `None`."""
    if heldout_id not in catalog.index_of:
        return None
    category = catalog.category_of(heldout_id)
    if category == "":
        return None
    return any(pid in catalog.index_of and catalog.category_of(pid) == category for pid in rec_ids)


def exact_hit(rec_ids: Iterable[int], heldout_id: int) -> bool:
    return heldout_id in set(rec_ids)


def intra_list_diversity(vectors: np.ndarray) -> float:
    """1 − 쌍별 코사인 평균. 1건 이하이면 `nan`, 전부 같으면 0, 전부 직교하면 1."""
    cosines = _pair_cosines(vectors)
    if cosines.size == 0:
        return float("nan")
    return float(1.0 - cosines.mean())


def near_dup_rate(vectors: np.ndarray, cut: float = 0.95) -> float:
    """쌍 중 코사인이 `cut` 이상인 비율. 1건 이하이면 `nan`."""
    cosines = _pair_cosines(vectors)
    if cosines.size == 0:
        return float("nan")
    return float(np.mean(cosines >= cut))


def coverage(lists: Iterable[Sequence[int]], pool_size: int) -> float:
    """전체 목록에 한 번이라도 나온 상품 수 / 후보 풀 크기."""
    if pool_size <= 0:
        raise ValueError("pool_size는 1 이상이어야 한다")
    seen: set[int] = set()
    for items in lists:
        seen.update(items)
    return len(seen) / pool_size


def similarity_tau(catalog, *, seed: int, max_pairs: int = 20_000, quantile: float = 0.9) -> float:
    """같은 카테고리 상품 쌍 코사인 분포의 `quantile` 지점(기본 상위 10%).

    쌍이 `max_pairs`를 넘으면 카테고리를 쌍 수 비율로 골라 시드 고정으로 표집한다.
    """
    groups = []
    for category in sorted(set(catalog.categories.tolist()) - {""}):
        members = np.flatnonzero(catalog.categories == category)
        if len(members) >= 2:
            groups.append(members)
    if not groups:
        raise ValueError("같은 카테고리 쌍이 없다")

    pair_counts = np.asarray([len(g) * (len(g) - 1) // 2 for g in groups], dtype=np.float64)
    total = int(pair_counts.sum())
    vectors = np.asarray(catalog.vectors, dtype=np.float64)
    unit = _unit_rows(vectors)
    if total <= max_pairs:
        values = [(unit[g] @ unit[g].T)[np.triu_indices(len(g), k=1)] for g in groups]
        cosines = np.concatenate(values)
    else:
        rng = np.random.default_rng(seed)
        picks = rng.choice(len(groups), size=max_pairs, p=pair_counts / pair_counts.sum())
        parts = []
        for index, group in enumerate(groups):
            count = int(np.sum(picks == index))
            if count == 0:
                continue
            first = rng.integers(0, len(group), size=count)
            second = rng.integers(0, len(group) - 1, size=count)
            second = second + (second >= first)  # first와 다른 위치
            parts.append(np.sum(unit[group[first]] * unit[group[second]], axis=1))
        cosines = np.concatenate(parts)
    return float(np.quantile(cosines, quantile))
