"""`rec_eval_metrics`·`run_rec_eval.InMemoryIndex`·`rec_eval_data` 단위 테스트 — numpy만 쓴다(CI 실행)."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
import rec_eval_data as data
import rec_eval_metrics as metrics
import rec_eval_proxy_data as proxy
import rec_eval_score_dist as score_dist
import run_rec_eval as harness
from run_rec_eval import InMemoryIndex

from app.recommend.personalize import profile
from app.recommend.personalize.profile import Signal

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _catalog(vectors, categories=None, ids=None):
    n = len(vectors)
    return data.make_catalog(
        ids if ids is not None else list(range(1, n + 1)),
        vectors,
        categories if categories is not None else [""] * n,
    )


def _angle(deg: float) -> list[float]:
    rad = np.deg2rad(deg)
    return [float(np.cos(rad)), float(np.sin(rad)), 0.0]


# --- 지표 -------------------------------------------------------------------


def test_sim_hit_boundary_around_tau():
    catalog = _catalog([_angle(0), _angle(30), _angle(31)])
    tau = float(np.cos(np.deg2rad(30.5)))
    assert metrics.sim_hit([2], 1, catalog, tau) is True  # 30도: tau보다 가깝다
    assert metrics.sim_hit([3], 1, catalog, tau) is False  # 31도: tau보다 멀다
    assert metrics.sim_hit([], 1, catalog, tau) is False
    assert metrics.sim_hit([3, 2], 1, catalog, tau) is True


def test_cat_hit_and_exact_hit():
    catalog = _catalog([_angle(0), _angle(10), _angle(80)], ["A", "A", "B"])
    assert metrics.cat_hit([2], 1, catalog) is True
    assert metrics.cat_hit([3], 1, catalog) is False
    assert metrics.exact_hit([3, 1], 1) is True
    assert metrics.exact_hit([2, 3], 1) is False
    no_category = _catalog([_angle(0), _angle(10)])
    assert metrics.cat_hit([2], 1, no_category) is None


def test_intra_list_diversity_bounds():
    assert np.isnan(metrics.intra_list_diversity(np.array([[1.0, 0, 0]])))
    same = np.array([[1.0, 0, 0], [2.0, 0, 0], [3.0, 0, 0]])
    assert metrics.intra_list_diversity(same) == pytest.approx(0.0)
    orthogonal = np.eye(3)
    assert metrics.intra_list_diversity(orthogonal) == pytest.approx(1.0)


def test_near_dup_rate_cut():
    vectors = np.array([_angle(0), _angle(10), _angle(90)])  # cos(10도)=0.985 ≥ 0.95
    assert metrics.near_dup_rate(vectors) == pytest.approx(1 / 3)
    just_below = np.array([_angle(0), _angle(18.2)])  # cos(18.2도)=0.950 바로 아래
    assert metrics.near_dup_rate(just_below, cut=0.951) == 0.0
    assert metrics.near_dup_rate(just_below, cut=0.949) == 1.0
    assert np.isnan(metrics.near_dup_rate(np.array([[1.0, 0, 0]])))


def test_coverage():
    assert metrics.coverage([[1, 2], [2, 3]], pool_size=6) == pytest.approx(0.5)
    with pytest.raises(ValueError):
        metrics.coverage([[1]], pool_size=0)


def test_similarity_tau_quantile_of_same_category_pairs():
    # 카테고리 A에 상품 4개: 각 쌍의 코사인이 알려진 값이 되도록 0/10/20/30도에 둔다.
    angles = [0, 10, 20, 30]
    catalog = _catalog([_angle(a) for a in angles] + [_angle(90)], ["A"] * 4 + ["B"])
    pairs = [np.cos(np.deg2rad(abs(a - b))) for i, a in enumerate(angles) for b in angles[i + 1 :]]
    tau = metrics.similarity_tau(catalog, seed=0)
    assert tau == pytest.approx(float(np.quantile(pairs, 0.9)))
    # B는 1개뿐이라 쌍이 없다. 카테고리가 전부 비면 에러.
    with pytest.raises(ValueError):
        metrics.similarity_tau(_catalog([_angle(0), _angle(1)]), seed=0)


def test_similarity_tau_sampling_is_seeded():
    rng = np.random.default_rng(0)
    catalog = _catalog(rng.normal(size=(60, 8)), ["A"] * 30 + ["B"] * 30)
    first = metrics.similarity_tau(catalog, seed=1, max_pairs=100)
    assert first == metrics.similarity_tau(catalog, seed=1, max_pairs=100)


# --- InMemoryIndex ------------------------------------------------------------


def test_index_excludes_floors_and_orders():
    catalog = _catalog([_angle(0), _angle(10), _angle(10), _angle(40), _angle(80)])
    index = InMemoryIndex(catalog)
    found = index.nearest(_angle(0), 10, exclude=[1])
    assert [n.product_id for n in found] == [2, 3, 4, 5]  # 동점(10도)은 id 오름차순
    assert [n.score for n in found] == sorted((n.score for n in found), reverse=True)

    floor = float(np.cos(np.deg2rad(45)))
    assert [n.product_id for n in index.nearest(_angle(0), 10, [1], min_score=floor)] == [2, 3, 4]
    assert [n.product_id for n in index.nearest(_angle(0), 2)] == [1, 2]
    assert index.nearest([0.0, 0.0, 0.0], 3) == []
    assert index.nearest(_angle(0), 3, exclude=[999])[0].product_id == 1  # 모르는 id는 무시


# --- 페르소나 ------------------------------------------------------------------


def _big_catalog(n_per_category=12, categories=("A", "B", "C")):
    rng = np.random.default_rng(7)
    total = n_per_category * len(categories)
    cats = [c for c in categories for _ in range(n_per_category)]
    return _catalog(rng.normal(size=(total, 16)), cats, ids=list(range(100, 100 + total)))


def test_personas_are_reproducible_for_same_seed():
    catalog = _big_catalog()
    first = data.build_personas(catalog, n=20, seed=3, now=NOW)
    second = data.build_personas(catalog, n=20, seed=3, now=NOW)
    assert first == second
    assert first != data.build_personas(catalog, n=20, seed=4, now=NOW)
    for persona in first:
        # 가린 신호를 뺀 신호가 2~11건, 가린 상품은 남은 신호에 없다.
        assert 2 <= len(persona.signals) <= data.MAX_SIGNALS - 1
        assert persona.heldout_product_id not in {s.product_id for s in persona.signals}


def test_personas_skip_small_categories():
    rng = np.random.default_rng(0)
    catalog = _catalog(rng.normal(size=(14, 4)), ["A"] * 12 + ["B"] * 2)
    persona_ids = {
        s.product_id for p in data.build_personas(catalog, n=10, seed=0, now=NOW) for s in p.signals
    }
    assert persona_ids <= set(range(1, 13))  # B 상품(13, 14)은 쓰지 않는다


def test_split_last_hides_chronologically_last_signal():
    signals = [
        Signal(1, "WISH", NOW - timedelta(days=5)),
        Signal(2, "BID", NOW - timedelta(days=1)),
        Signal(3, "TRYON", NOW - timedelta(days=9)),
    ]
    visible, held = data.split_last(signals)
    assert held.product_id == 2
    assert {s.product_id for s in visible} == {1, 3}
    assert max(s.occurred_at for s in visible) < held.occurred_at
    with pytest.raises(ValueError):
        data.split_last([])


def test_load_real_personas_drops_unusable(tmp_path):
    catalog = _catalog([_angle(0), _angle(10), _angle(20), _angle(30)])
    lines = ["member_hash,product_id,type,occurred_at"]
    for pid, day in ((1, 1), (2, 2), (3, 3), (4, 4)):
        lines.append(f"aaa,{pid},WISH,2025-12-0{day} 00:00:00+00")
    lines += ["bbb,1,BID,2025-12-01 00:00:00+00", "bbb,2,BID,2025-12-02 00:00:00+00"]
    lines += [f"ccc,{pid},WISH,2025-12-0{i} 00:00:00+00" for i, pid in ((1, 1), (2, 2), (3, 99))]
    path = tmp_path / "signals.csv"
    path.write_text("\n".join(lines))
    personas, stats = data.load_real_personas(path, catalog)
    assert [p.key for p in personas] == ["real-aaa"]
    assert personas[0].heldout_product_id == 4
    assert (stats.members_total, stats.members_kept, stats.members_dropped_few_signals) == (3, 1, 2)
    assert stats.signals_dropped_no_embedding == 1


# --- 대리 데이터(2.8) --------------------------------------------------------


def test_proxy_selects_one_front_per_item():
    item_ids = [
        "MEN_Denim_id_00000080_01_2_side",
        "MEN_Denim_id_00000080_02_1_front",
        "MEN_Denim_id_00000080_01_1_front",
        "WOMEN_Tees_Tanks_id_00000001_01_1_front",
        "WOMEN_Tees_Tanks_id_00000001_01_3_back",
        "WOMEN_Skirts_id_00000002_01_7_additional",
    ]
    cat1 = ["men", "men", "men", "women", "women", "women"]
    cat2 = ["denim", "denim", "denim", "tees", "tees", "skirts"]
    cat3 = [None, None, None, "tanks", "tanks", None]
    rows, categories, products = proxy.select_front_items(item_ids, cat1, cat2, cat3)
    # 정면이 없는 상품(id_00000002)은 빠지고, 묶음이 여럿이면 번호가 작은 묶음(01)을 쓴다.
    assert products == ["id_00000001", "id_00000080"]
    assert rows == [3, 2]
    assert categories == ["women_tees_tanks", "men_denim"]


def test_proxy_category_name_skips_missing_parts():
    assert proxy.category_name("men", "denim", None) == "men_denim"
    assert proxy.category_name("Women", "Tees", "Tanks") == "women_tees_tanks"
    assert proxy.category_name("women", "skirts", "") == "women_skirts"


def test_proxy_sample_rows_is_deterministic():
    a = proxy.sample_rows(100, 10, seed=0)
    assert np.array_equal(a, proxy.sample_rows(100, 10, seed=0))
    assert len(set(a.tolist())) == 10 and np.all(np.diff(a) > 0)
    assert np.array_equal(proxy.sample_rows(5, 10, seed=0), np.arange(5))


# --- 하한별 지표·판정 후보 (CH038 2.10) -----------------------------------------


def _floor_sample():
    # 신호 1(0도) → 묶음 1개. 후보: 10도(코사인 0.985), 60도(0.5). 가린 상품은 5도.
    catalog = _catalog([_angle(0), _angle(10), _angle(60), _angle(5)])
    index = InMemoryIndex(catalog)
    persona = data.Persona(
        key="p", signals=[Signal(1, "BID", NOW - timedelta(days=1))], heldout_product_id=4
    )
    return catalog, score_dist.collect([persona], index, NOW)


def test_floor_rows_counts_shortage_and_removed_precision():
    catalog, samples = _floor_sample()
    tau = float(
        np.cos(np.deg2rad(20))
    )  # 가린 상품(5도)과 20도 안: 상품 2만 해당(상품 4는 추천에 포함됨)
    rows = score_dist.floor_rows(samples, 3, [0.45, 0.60], catalog, tau)
    base, low, high = rows
    assert base["floor"] == score_dist.NO_FLOOR
    assert base["mean_len"] == 3 and base["shortage"] == 0.0
    assert low["mean_len"] == 3 and np.isnan(low["removed_precision"])
    # 하한 0.60: 60도 상품(코사인 0.5)만 빠진다. 빠진 상품은 가린 상품과 55도라 관련 없다.
    assert high["mean_len"] == 2 and high["shortage"] == 1.0
    assert high["removed_share"] == pytest.approx(1 / 3)
    assert high["removed_precision"] == 0.0
    assert high["precision"] == 1.0
    assert score_dist.binding_floor(rows, 3) == 0.60
    assert score_dist.useful_floors(rows, 3) == [0.60]


def test_score_arrays_returns_item_scores_and_list_minimum():
    _, samples = _floor_sample()
    scores, minimums = score_dist.score_arrays(samples, 3)
    assert len(scores) == 3 and len(minimums) == 1
    assert minimums[0] == pytest.approx(0.5, abs=1e-6)


def _sweep_row(half_life, weights, threshold, sim_hit):
    return {
        "config": "sweep",
        "k": harness.REPORT_K,
        "half_life_days": half_life,
        "cluster_threshold": threshold,
        "min_score": profile.MIN_SCORE,
        "weights": weights,
        "sim_hit": sim_hit,
        "sim_hit_std": 0.0,
        "ild": 0.2,
        "shortage": 0.0,
    }


def test_judge_ignores_half_life_and_weights_without_real_data():
    current = _sweep_row(
        profile.HALF_LIFE_DAYS, "current", profile.CLUSTER_SIMILARITY_THRESHOLD, 0.50
    )
    other_half_life = _sweep_row(7.0, "current", profile.CLUSTER_SIMILARITY_THRESHOLD, 0.90)
    other_weights = _sweep_row(profile.HALF_LIFE_DAYS, "equal", 0.60, 0.90)
    other_threshold = _sweep_row(profile.HALF_LIFE_DAYS, "current", 0.60, 0.60)
    verdict = harness.judge([current, other_half_life, other_weights, other_threshold], [], 0)
    assert verdict.adopted == [other_threshold]
