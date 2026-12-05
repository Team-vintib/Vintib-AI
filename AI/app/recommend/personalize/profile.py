"""개인화 추천의 순수 로직 — 신호 가중치, 관심사 묶음, 자리 배분, 병합, 앵커.

DB도 웹 프레임워크도 모른다. numpy만 쓴다. `service.py`가 임베딩 조회와 최근접 검색 결과를
넘겨주면 여기서 순위를 정한다.

1. 신호 가중치 `w = 유형 가중치 × 0.5^(경과일 / 반감기)`. 같은 상품의 신호는 가장 큰 값 하나만.
2. 관심사 묶음: 가중치 큰 신호부터, 가장 가까운 묶음 중심과의 코사인이 임계값 이상이면 합치고
   아니면 새 묶음을 만든다. 가중치 합이 큰 묶음만 최대 개수까지 남긴다.
3. 자리 배분: 묶음마다 1자리씩 주고, 남은 자리를 가중치 비율로 최대 잔여 방식으로 나눈다.
4. 병합: 여러 묶음에 걸린 상품은 코사인이 가장 높은 묶음에 넣고, 묶음끼리 번갈아 배치한다.
   한 묶음이 자기 몫을 못 채우면 남는 자리는 다른 묶음의 다음 결과로 채운다.
5. 앵커: 추천 상품마다, 속한 묶음 안에서 가장 가까운 신호 상품.
6. 라이브 점수(`score_lives`): 편성 상품마다 묶음 중심과의 코사인 최댓값을 내고(회원의 신호 상품
   그 자체면 1.0), 라이브마다 상위 몇 개를 평균한다. 벡터 검색 없이 넘겨받은 벡터만 쓴다.

상수는 전부 정성적인 초기값이다. 2단계 평가(hit@k 등)로 조정한다.

설계: `docs/plans/AI/CH035-personalized-rec-clip.md`("랭킹 설계"),
`docs/plans/AI/CH043-live-recommend.md`(라이브 점수)
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import numpy as np

# 유형별 초기 가중치. BID(원했지만 얻지 못한 수요)가 가장 직접적인 신호다.
TYPE_WEIGHTS: dict[str, float] = {
    "BID": 1.0,
    "PURCHASE": 0.8,
    "TRYON": 0.6,
    "WISH": 0.5,
}
HALF_LIFE_DAYS = 30.0
# 신호가 기존 묶음에 합쳐지는 코사인 하한.
CLUSTER_SIMILARITY_THRESHOLD = 0.70
MAX_CLUSTERS = 4
# 추천 결과로 인정하는 코사인 하한. 재고가 적을 때 억지로 k개를 채우지 않기 위해서다.
MIN_SCORE = 0.55
# 라이브 점수는 편성 상품 점수 상위 몇 개의 평균이다. 편성이 많다고 점수가 깎이지 않게 한다.
LIVE_TOP_ITEMS = 3
# 편성 상품이 회원의 신호 상품 그 자체일 때의 점수. 찜한 상품이 나오는 방송이 가장 강한 근거다.
DIRECT_MATCH_SCORE = 1.0
# "그 자체" 규칙에 쓰는 유형. 구매한 상품은 이미 팔려 편성에 나오지 않으므로 뺀다.
DIRECT_MATCH_TYPES = frozenset({"BID", "TRYON", "WISH"})

_SECONDS_PER_DAY = 86_400.0


@dataclass(frozen=True)
class Signal:
    product_id: int
    type: str  # TYPE_WEIGHTS의 키
    occurred_at: datetime


@dataclass(frozen=True)
class WeightedSignal:
    product_id: int
    type: str
    weight: float


@dataclass
class InterestCluster:
    """관심사 묶음. `centroid`는 구성 신호 벡터의 가중 평균을 L2 정규화한 것이다."""

    centroid: np.ndarray
    weight: float
    members: list[WeightedSignal] = field(default_factory=list)
    member_vectors: list[np.ndarray] = field(default_factory=list)


@dataclass(frozen=True)
class Neighbor:
    """한 묶음의 최근접 검색 결과 한 건."""

    product_id: int
    score: float
    embedding: Sequence[float]


@dataclass(frozen=True)
class Recommendation:
    product_id: int
    score: float
    anchor_product_id: int
    anchor_type: str


@dataclass(frozen=True)
class LiveLineup:
    """라이브 한 개와 그 편성 상품."""

    live_id: int
    product_ids: Sequence[int]


@dataclass(frozen=True)
class LiveRecommendation:
    live_id: int
    score: float
    matched_product_id: int  # 이 라이브에서 가장 잘 맞는 편성 상품
    anchor_product_id: int  # 그 상품과 가장 가까운 회원 신호 상품
    anchor_type: str


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _normalize(vector: Sequence[float] | np.ndarray) -> np.ndarray | None:
    arr = np.asarray(vector, dtype=np.float64)
    norm = float(np.linalg.norm(arr))
    if norm == 0.0 or not np.isfinite(norm):
        return None
    return arr / norm


def weigh_signals(
    signals: Iterable[Signal],
    now: datetime,
    half_life_days: float = HALF_LIFE_DAYS,
    type_weights: Mapping[str, float] = TYPE_WEIGHTS,
) -> list[WeightedSignal]:
    """신호마다 가중치를 매기고 상품당 가장 큰 값 하나만 남긴다.

    `half_life_days=math.inf`이면 감쇠가 없다(`0.5 ** 0`). `type_weights`는 오프라인 평가가
    유형 가중치를 바꿔 보려고 여는 인자이며, 서비스는 기본값(`TYPE_WEIGHTS`)을 쓴다.

    반환 순서는 가중치 내림차순, 동점은 `product_id` 오름차순. 미래 시각 신호는 경과 0일로 본다.
    알 수 없는 유형은 버린다(스키마가 막으므로 방어용이다).
    """
    now = _as_utc(now)
    best: dict[int, WeightedSignal] = {}
    for signal in signals:
        type_weight = type_weights.get(signal.type)
        if type_weight is None:
            continue
        elapsed_days = max(0.0, (now - _as_utc(signal.occurred_at)).total_seconds())
        elapsed_days /= _SECONDS_PER_DAY
        weight = type_weight * 0.5 ** (elapsed_days / half_life_days)
        current = best.get(signal.product_id)
        if current is None or weight > current.weight:
            best[signal.product_id] = WeightedSignal(signal.product_id, signal.type, weight)
    return sorted(best.values(), key=lambda ws: (-ws.weight, ws.product_id))


def build_clusters(
    weighted: Sequence[WeightedSignal],
    vectors: Mapping[int, Sequence[float]],
    threshold: float = CLUSTER_SIMILARITY_THRESHOLD,
    max_clusters: int = MAX_CLUSTERS,
) -> list[InterestCluster]:
    """가중치 순으로 신호를 묶는다. 임베딩이 없는 신호는 건너뛴다.

    반환은 가중치 합 내림차순(동점은 첫 구성 신호의 `product_id` 오름차순), 최대 `max_clusters`개.
    """
    clusters: list[InterestCluster] = []
    sums: list[np.ndarray] = []
    for ws in weighted:
        raw = vectors.get(ws.product_id)
        if raw is None:
            continue
        vec = _normalize(raw)
        if vec is None:
            continue

        # 임계값 이상인 묶음 중 가장 가까운 것(동점이면 먼저 생긴 묶음).
        best_index = -1
        best_similarity = threshold
        for index, cluster in enumerate(clusters):
            similarity = float(cluster.centroid @ vec)
            if similarity >= threshold and (best_index < 0 or similarity > best_similarity):
                best_index, best_similarity = index, similarity

        if best_index < 0:
            clusters.append(InterestCluster(centroid=vec, weight=0.0))
            sums.append(np.zeros_like(vec))
            best_index = len(clusters) - 1

        cluster = clusters[best_index]
        sums[best_index] = sums[best_index] + ws.weight * vec
        centroid = _normalize(sums[best_index])
        cluster.centroid = vec if centroid is None else centroid
        cluster.weight += ws.weight
        cluster.members.append(ws)
        cluster.member_vectors.append(vec)

    clusters.sort(key=lambda c: (-c.weight, c.members[0].product_id))
    return clusters[:max_clusters]


def allocate_slots(weights: Sequence[float], k: int) -> list[int]:
    """`k`자리를 묶음에 나눈다. 묶음당 최소 1자리, 나머지는 가중치 비율(최대 잔여 방식).

    묶음 수가 `k`보다 많으면 앞(가중치가 큰) 묶음부터 1자리씩만 준다. 잔여가 같으면 앞 묶음이 먼저다.
    """
    n = len(weights)
    if n == 0 or k <= 0:
        return [0] * n
    if k <= n:
        return [1] * k + [0] * (n - k)

    slots = [1] * n
    remaining = k - n
    total = float(sum(weights))
    if total <= 0:
        quotas = [remaining / n] * n
    else:
        quotas = [remaining * w / total for w in weights]
    floors = [int(q) for q in quotas]
    slots = [s + f for s, f in zip(slots, floors, strict=True)]
    leftover = remaining - sum(floors)
    order = sorted(range(n), key=lambda i: (-(quotas[i] - floors[i]), i))
    for i in order[:leftover]:
        slots[i] += 1
    return slots


def _anchor_for(cluster: InterestCluster, item_vector: np.ndarray | None) -> WeightedSignal:
    """묶음 안에서 추천 상품과 가장 가까운 신호. 동점은 가중치가 크고 id가 작은 쪽."""
    if item_vector is None:
        return cluster.members[0]
    best = cluster.members[0]
    best_key: tuple[float, float, int] | None = None
    for member, vec in zip(cluster.members, cluster.member_vectors, strict=True):
        key = (-float(vec @ item_vector), -member.weight, member.product_id)
        if best_key is None or key < best_key:
            best, best_key = member, key
    return best


def merge(
    clusters: Sequence[InterestCluster],
    neighbors: Sequence[Sequence[Neighbor]],
    k: int,
    exclude_product_ids: Iterable[int] = (),
    min_score: float = MIN_SCORE,
) -> list[Recommendation]:
    """묶음별 최근접 결과를 한 목록으로 합친다. `neighbors[i]`는 `clusters[i]`의 결과다.

    `exclude_product_ids`와 하한 미만 결과는 저장소가 이미 걸렀더라도 여기서 다시 거른다.
    """
    if len(clusters) != len(neighbors):
        raise ValueError("clusters와 neighbors의 길이가 다르다")
    excluded = set(exclude_product_ids)

    # 상품마다 코사인이 가장 높은 묶음 하나에만 배정한다(동점이면 앞 묶음).
    owner: dict[int, tuple[int, Neighbor]] = {}
    for index, results in enumerate(neighbors):
        for neighbor in results:
            if neighbor.product_id in excluded or neighbor.score < min_score:
                continue
            current = owner.get(neighbor.product_id)
            if current is None or neighbor.score > current[1].score:
                owner[neighbor.product_id] = (index, neighbor)

    per_cluster: list[list[Neighbor]] = [[] for _ in clusters]
    for index, neighbor in owner.values():
        per_cluster[index].append(neighbor)
    for items in per_cluster:
        items.sort(key=lambda nb: (-nb.score, nb.product_id))

    slots = allocate_slots([c.weight for c in clusters], k)
    selected = [items[:quota] for items, quota in zip(per_cluster, slots, strict=True)]
    rest = [items[quota:] for items, quota in zip(per_cluster, slots, strict=True)]

    # 자기 몫을 못 채운 묶음의 빈자리를 다른 묶음의 다음 결과로 번갈아 채운다.
    shortfall = k - sum(len(items) for items in selected)
    cursor = [0] * len(clusters)
    while shortfall > 0:
        progressed = False
        for index in range(len(clusters)):
            if shortfall == 0:
                break
            if cursor[index] < len(rest[index]):
                selected[index].append(rest[index][cursor[index]])
                cursor[index] += 1
                shortfall -= 1
                progressed = True
        if not progressed:
            break

    # 묶음끼리 번갈아 배치해 상위 구간에 관심사가 섞이게 한다.
    ordered: list[tuple[int, Neighbor]] = []
    depth = max((len(items) for items in selected), default=0)
    for position in range(depth):
        for index, items in enumerate(selected):
            if position < len(items):
                ordered.append((index, items[position]))

    recommendations: list[Recommendation] = []
    for index, neighbor in ordered[:k]:
        anchor = _anchor_for(clusters[index], _normalize(neighbor.embedding))
        recommendations.append(
            Recommendation(
                product_id=neighbor.product_id,
                score=neighbor.score,
                anchor_product_id=anchor.product_id,
                anchor_type=anchor.type,
            )
        )
    return recommendations


def _score_lineup_item(
    product_id: int,
    clusters: Sequence[InterestCluster],
    vectors: Mapping[int, Sequence[float]],
    direct: Mapping[int, WeightedSignal],
    min_score: float,
) -> tuple[float, WeightedSignal] | None:
    """편성 상품 한 개의 점수와 앵커. 점수를 낼 수 없거나 하한 미만이면 None."""
    signal = direct.get(product_id)
    if signal is not None:
        return DIRECT_MATCH_SCORE, signal
    raw = vectors.get(product_id)
    vec = None if raw is None else _normalize(raw)
    if vec is None:
        return None
    best_score = min_score
    best_cluster: InterestCluster | None = None
    for cluster in clusters:  # 동점이면 앞(가중치가 큰) 묶음
        similarity = float(cluster.centroid @ vec)
        if similarity >= min_score and (best_cluster is None or similarity > best_score):
            best_score, best_cluster = similarity, cluster
    if best_cluster is None:
        return None
    return best_score, _anchor_for(best_cluster, vec)


def score_lives(
    clusters: Sequence[InterestCluster],
    weighted: Sequence[WeightedSignal],
    lives: Sequence[LiveLineup],
    vectors: Mapping[int, Sequence[float]],
    k: int,
    min_score: float = MIN_SCORE,
    top_items: int = LIVE_TOP_ITEMS,
) -> list[LiveRecommendation]:
    """라이브마다 편성 상품 점수 상위 `top_items`개의 평균을 내고 점수순으로 `k`개를 돌려준다.

    `weighted`는 `weigh_signals`의 결과, `vectors`는 편성 상품 id → 임베딩이다. 편성 상품이
    `DIRECT_MATCH_TYPES` 신호 상품 그 자체면 임베딩이 없어도 `DIRECT_MATCH_SCORE`를 준다.
    점수가 남은 편성 상품이 없는 라이브는 결과에서 빠진다. 동점은 `live_id` 오름차순이다.
    """
    if k <= 0:
        return []
    direct = {ws.product_id: ws for ws in weighted if ws.type in DIRECT_MATCH_TYPES}

    results: list[LiveRecommendation] = []
    for live in lives:
        scored: list[tuple[float, int, WeightedSignal]] = []
        for product_id in sorted(set(live.product_ids)):
            item = _score_lineup_item(product_id, clusters, vectors, direct, min_score)
            if item is not None:
                scored.append((item[0], product_id, item[1]))
        if not scored:
            continue
        scored.sort(key=lambda entry: (-entry[0], entry[1]))
        top = scored[: max(1, top_items)]
        _, matched_product_id, anchor = top[0]
        results.append(
            LiveRecommendation(
                live_id=live.live_id,
                score=sum(entry[0] for entry in top) / len(top),
                matched_product_id=matched_product_id,
                anchor_product_id=anchor.product_id,
                anchor_type=anchor.type,
            )
        )
    results.sort(key=lambda rec: (-rec.score, rec.live_id))
    return results[:k]
