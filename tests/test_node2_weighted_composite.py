# -*- coding: utf-8 -*-
"""Node 2 加权复合（2026-11-26 预注册）：契约、切分、约束、baseline 构造测试。"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np

from scripts.audit_node2_factor_ceiling import FACTOR_SPECS, compute_board_factors
from scripts.audit_node2_b_residual import RESIDUAL_SPECS
from scripts.audit_node2_weighted_composite import (
    EXCLUDED_FAMILY_KEYS,
    WEIGHTED_KEYS,
    cluster_partition,
    contiguous_blocks,
    fit_weighted_logistic,
    jaccard,
    jaccard_median,
    purge_around,
    regime_map,
    sample_weights,
    select_representatives,
    split_holdout,
)
from scripts.backtest_node2_v2 import _load_json
from scripts.backtest_node2_v2_universe import OHLCV_CACHE
from src.got.nodes.aggregator import AggregatorNode
from src.got.schemas import SectorDetail
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX_CACHE = ROOT / "data" / "_replay" / "index_ohlcv_cache.json"


def _days(n: int) -> list[str]:
    start = date(2024, 1, 1)
    return [(start + timedelta(days=i)).isoformat() for i in range(n)]


def test_factor_registry_is_frozen_47():
    expected = tuple(
        spec.key for spec in (*FACTOR_SPECS, *RESIDUAL_SPECS)
        if spec.key not in EXCLUDED_FAMILY_KEYS
    )
    assert len(expected) == 47
    assert WEIGHTED_KEYS == expected
    assert len(set(WEIGHTED_KEYS)) == 47
    assert all(k.startswith("e_family_") is False for k in WEIGHTED_KEYS if k.startswith("e_"))
    assert "e_market_rs_20" in WEIGHTED_KEYS
    assert "c_ma60_bias" in WEIGHTED_KEYS


def test_regime_map_matches_preregistered_counts():
    payload = _load_json(INDEX_CACHE)
    assert payload and "000300.SH" in payload
    regimes = regime_map(payload["000300.SH"])
    values = list(regimes.values())
    assert len(values) == 742
    assert values.count("bull") == 398
    assert values.count("bear") == 344


def test_split_holdout_and_blocks_are_disjoint():
    days = _days(100)
    dev, hold = split_holdout(days, 0.2)
    assert len(hold) == 20
    assert len(dev) == 80
    assert not set(dev) & set(hold)
    assert max(dev) < min(hold)
    blocks = contiguous_blocks(dev, 5)
    assert len(blocks) == 5
    flattened = [d for block in blocks for d in block]
    assert flattened == dev
    assert all(len(block) >= 1 for block in blocks)


def test_purge_around_drops_validation_neighbourhood():
    days = _days(10)
    pos = {d: i for i, d in enumerate(days)}
    train = days[:]
    val = [days[4], days[5]]
    purged = purge_around(train, [val], 1, pos)
    assert set(purged) == set(days) - {days[3], days[4], days[5], days[6]}
    purged2 = purge_around(train, [val], 2, pos)
    assert set(purged2) == set(days) - {
        days[2], days[3], days[4], days[5], days[6], days[7],
    }


def test_jaccard_helpers():
    assert jaccard({"a", "b"}, {"b", "c"}) == 1 / 3
    assert jaccard(set(), set()) == 0.0
    sets = [{"a", "b"}, {"a", "b"}, {"a", "b"}]
    assert jaccard_median(sets) == 1.0


def test_cluster_partition_recovers_block_structure():
    keys = tuple(f"f{i}" for i in range(20))
    corr = np.zeros((20, 20))
    for block in range(10):
        idx = [2 * block, 2 * block + 1]
        for i in idx:
            for j in idx:
                corr[i, j] = 1.0
    labels, count = cluster_partition(corr, keys)
    again, count_again = cluster_partition(corr, keys)
    assert (labels, count) == (again, count_again)
    assert count == 10
    for block in range(10):
        pair = {labels[f"f{2 * block}"], labels[f"f{2 * block + 1}"]}
        assert len(pair) == 1


def test_select_representatives_drops_unstable_cluster():
    keys = ("c_ma60_bias", "c_ma20_bias", "c_mom10")
    labels = {"c_ma60_bias": 0, "c_ma20_bias": 0, "c_mom10": 1}
    coverage = {"c_ma60_bias": 0.95, "c_ma20_bias": 0.90, "c_mom10": 0.99}
    auc_bull = {"c_ma60_bias": 0.55, "c_ma20_bias": 0.56, "c_mom10": 0.45}
    auc_bear = {"c_ma60_bias": 0.54, "c_ma20_bias": 0.55, "c_mom10": 0.60}
    reps, clusters, dropped = select_representatives(
        keys,
        labels,
        coverage=coverage,
        auc_bull=auc_bull,
        auc_bear=auc_bear,
        stable={"c_ma20_bias"},
    )
    assert reps == ["c_ma20_bias"]
    assert dropped == {1: "no_sign_stable_member"}
    assert sorted(clusters[0]) == ["c_ma20_bias", "c_ma60_bias"]


def test_fit_weighted_logistic_is_non_negative_and_learns_signal():
    rng = np.random.default_rng(7)
    n = 2000
    good = rng.uniform(0, 1, n)
    decoy = 1.0 - good + 0.2 * rng.uniform(0, 1, n)  # 负相关但非精确互补
    noise = rng.uniform(0, 1, n)
    logit = 3.0 * (good - 0.5) + 0.4 * (noise - 0.5)
    y = (rng.uniform(0, 1, n) < 1.0 / (1.0 + np.exp(-logit))).astype(float)
    x = np.column_stack([good, decoy, noise])
    weights = sample_weights(y, np.array(["bull"] * n))
    assert abs(float(weights.sum()) - 1.0) < 1e-9
    fitted = fit_weighted_logistic(x, y, weights, lam=0.01)
    assert np.all(fitted["weights"] >= 0.0)
    assert fitted["weights"][0] > fitted["weights"][1]
    assert fitted["weights"][1] < 0.1


def test_logistic_gradient_matches_finite_differences():
    rng = np.random.default_rng(11)
    n, p = 40, 3
    x = rng.uniform(0, 1, (n, p))
    y = (rng.uniform(0, 1, n) < 0.4).astype(float)
    weights = np.full(n, 1.0 / n)
    lam = 0.3
    theta = rng.normal(0, 0.3, p + 1)

    def loss(t):
        w, b = t[:-1], t[-1]
        z = x @ w + b
        return float(np.sum(weights * (np.logaddexp(0.0, z) - y * z)) + 0.5 * lam * w @ w)

    def grad(t):
        w, b = t[:-1], t[-1]
        residue = weights * (1.0 / (1.0 + np.exp(-(x @ w + b))) - y)
        return np.concatenate([x.T @ residue + lam * w, [residue.sum()]])

    eps = 1e-6
    numeric = np.array([
        (loss(theta + eps * np.eye(p + 1)[i]) - loss(theta - eps * np.eye(p + 1)[i])) / (2 * eps)
        for i in range(p + 1)
    ])
    assert np.allclose(grad(theta), numeric, atol=1e-6)


def test_sample_weights_balance_regime_and_class():
    y = np.array([1.0, 0.0, 1.0, 0.0])
    regime = np.array(["bull", "bull", "bear", "bear"])
    weights = sample_weights(y, regime)
    assert np.isclose(weights[:2].sum(), 0.5)
    assert np.isclose(weights[2:].sum(), 0.5)
    assert np.isclose(weights[0], weights[1])
    assert np.isclose(weights[2], weights[3])


def _feature(code: str, bias: float, strength: float) -> SectorDetail:
    return SectorDetail(
        code=code,
        name=code,
        strength_score=strength,
        indicators={"ma60_bias": bias},
    )


def test_production_baseline_ranks_by_ma60_bias(monkeypatch):
    monkeypatch.delenv("GOT_NODE2_MA60_RANKING", raising=False)
    features = [
        _feature("A", 0.05, 90.0),
        _feature("B", 0.20, 10.0),
        _feature("C", 0.10, 50.0),
        _feature("D", 0.30, 30.0),
    ]
    ranked = AggregatorNode._pre_rank_features(features, k=3)
    assert [f.code for f in ranked] == ["D", "B", "C"]

    monkeypatch.setenv("GOT_NODE2_MA60_RANKING", "0")
    legacy = AggregatorNode._pre_rank_features(features, k=2)
    # 旧融合只看到 strength_score（其余 3 维缺失）→ A(90), C(50)
    assert [f.code for f in legacy] == ["A", "C"]


def test_legacy_probe_trap_without_ma60_bias(monkeypatch):
    """缺 ma60_bias 时生产路径回退旧融合（历史 24.62% 基线误用形态）。"""
    monkeypatch.delenv("GOT_NODE2_MA60_RANKING", raising=False)
    features = [
        SectorDetail(code="A", name="A", strength_score=90.0, indicators={}),
        SectorDetail(code="B", name="B", strength_score=10.0, indicators={}),
    ]
    ranked = AggregatorNode._pre_rank_features(features, k=2)
    assert [f.code for f in ranked] == ["A", "B"]


def test_factor_series_are_causal():
    payload = _load_json(OHLCV_CACHE)
    assert payload
    code, entry = next(iter(payload.items()))
    full = compute_board_factors(entry)
    cut = 200
    truncated = {
        key: (value[:cut] if isinstance(value, list) else value)
        for key, value in entry.items()
    }
    part = compute_board_factors(truncated)
    j = cut - 1
    for key in ("c_ma60_bias", "b_bb_width_pct", "d_adx14", "c_obv_slope_20"):
        a = full[key][j]
        b = part[key][j]
        if np.isnan(a) and np.isnan(b):
            continue
        assert np.isclose(a, b, rtol=1e-9, atol=1e-12), key
