# -*- coding: utf-8 -*-
"""Node 2 加权复合 V2：全局确认/IC 代表/块 bootstrap 稳定性测试。"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np

from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS
from scripts.audit_node2_weighted_composite_v2 import (
    BOOTSTRAP_B,
    BOOTSTRAP_BLOCK,
    GATE_JACCARD_MEDIAN,
    GATE_CLUSTER_REPRESENTATION,
    bootstrap_stability,
    day_corr_cache,
    day_ic_cache,
    matched_cluster_jaccard,
    mean_ic,
    select_representatives_ic,
)
from scripts.audit_node2_weighted_composite import Dataset

DAYS = [
    (date(2024, 1, 1) + timedelta(days=i)).isoformat() for i in range(12)
]
BOARDS = [f"S{i:02d}" for i in range(30)]


def _toy_dataset() -> Dataset:
    rng = np.random.default_rng(3)
    n_days, n_boards = len(DAYS), len(BOARDS)
    rows = n_days * n_boards
    x = rng.normal(0.0, 1.0, size=(rows, len(WEIGHTED_KEYS))).astype(np.float32)
    present = np.ones_like(x, dtype=bool)
    ret = (0.02 * x[:, 0] + rng.normal(0.0, 0.004, size=rows)).astype(np.float32)
    quiet = np.where(ret >= 0.08, 1, 0).astype(np.int8)
    abs8 = quiet.copy()
    day_slices = {
        day: (i * n_boards, (i + 1) * n_boards) for i, day in enumerate(DAYS)
    }
    day_meta = {
        day: {
            "regime": "bull" if i % 2 == 0 else "bear",
            "eligible": n_boards,
            "baseline_codes": BOARDS[:30],
            "baseline_matches_ma60": True,
            "all_have_ma60": True,
            "quiet_counts": {5: 0, 10: 0, 20: 0},
            "abs_counts": {5: 0, 10: 0, 20: 0},
        }
        for i, day in enumerate(DAYS)
    }
    labels = {
        n: {
            "quiet": quiet.copy(),
            "abs": abs8.copy(),
            "ret": ret.copy(),
        }
        for n in (5, 10, 20)
    }
    return Dataset(
        x=x,
        present=present,
        dates=np.repeat(np.asarray(DAYS, dtype=object), n_boards),
        codes=np.tile(np.asarray(BOARDS, dtype=object), n_days),
        regime=np.repeat(
            np.asarray(
                ["bull" if i % 2 == 0 else "bear" for i in range(n_days)],
                dtype=object,
            ),
            n_boards,
        ),
        labels=labels,
        day_slices=day_slices,
        day_meta=day_meta,
        calendar=DAYS,
    )


def test_v2_protocol_constants_frozen():
    assert BOOTSTRAP_B == 20
    assert BOOTSTRAP_BLOCK == 20
    assert GATE_JACCARD_MEDIAN == 0.60
    assert GATE_CLUSTER_REPRESENTATION == 16
    assert len(WEIGHTED_KEYS) == 47


def test_select_representatives_ic_requires_positive_ic():
    keys = ("c_ma60_bias", "c_ma20_bias", "c_mom10")
    labels = {"c_ma60_bias": 0, "c_ma20_bias": 0, "c_mom10": 1}
    coverage = {"c_ma60_bias": 0.95, "c_ma20_bias": 0.99, "c_mom10": 0.98}
    # 覆盖率更高的 c_ma20_bias 的熊市 IC 为负 → 必须跳过，选 c_ma60_bias
    reps, clusters, dropped = select_representatives_ic(
        keys,
        labels,
        coverage=coverage,
        ic_pooled={"c_ma60_bias": 0.02, "c_ma20_bias": 0.03, "c_mom10": 0.01},
        ic_bull={"c_ma60_bias": 0.02, "c_ma20_bias": 0.03, "c_mom10": 0.01},
        ic_bear={"c_ma60_bias": 0.01, "c_ma20_bias": -0.01, "c_mom10": 0.01},
    )
    assert reps == ["c_ma60_bias", "c_mom10"]
    assert sorted(clusters[0]) == ["c_ma20_bias", "c_ma60_bias"]
    assert dropped == {}


def test_select_representatives_ic_drops_cluster_without_signal():
    keys = ("c_ma60_bias", "c_mom10")
    labels = {"c_ma60_bias": 0, "c_mom10": 1}
    reps, _clusters, dropped = select_representatives_ic(
        keys,
        labels,
        coverage={"c_ma60_bias": 0.9, "c_mom10": 0.9},
        ic_pooled={"c_ma60_bias": -0.01, "c_mom10": 0.0},
        ic_bull={"c_ma60_bias": -0.01, "c_mom10": 0.0},
        ic_bear={"c_ma60_bias": -0.01, "c_mom10": 0.0},
    )
    assert reps == []
    assert dropped == {0: "no_positive_ic_member", 1: "no_positive_ic_member"}


def test_matched_cluster_jaccard():
    ref = {"a": 0, "b": 0, "c": 1}
    same = {"a": 0, "b": 0, "c": 1}
    assert matched_cluster_jaccard(ref, same) == 1.0
    split = {"a": 0, "b": 1, "c": 1}
    assert abs(matched_cluster_jaccard(ref, split) - 0.5) < 1e-12


def test_day_caches_and_mean_ic():
    ds = _toy_dataset()
    corr, corr_index = day_corr_cache(ds, DAYS, WEIGHTED_KEYS)
    assert corr.shape == (len(DAYS), 47, 47)
    assert np.isfinite(corr).any()
    ic = day_ic_cache(ds, DAYS, horizon=5)
    assert ic.shape == (len(DAYS), 47)
    # 因子 0 是前向收益的生成源 → 平均 IC 必须显著为正
    values = mean_ic(ic, {d: i for i, d in enumerate(DAYS)}, DAYS)
    assert values[WEIGHTED_KEYS[0]] > 0.2


def test_bootstrap_stability_runs_and_reports_frequency():
    ds = _toy_dataset()
    keys = WEIGHTED_KEYS
    corr, corr_index = day_corr_cache(ds, DAYS, keys)
    ic = day_ic_cache(ds, DAYS, horizon=5)
    ic_index = {d: i for i, d in enumerate(DAYS)}
    ref_reps = [WEIGHTED_KEYS[0]]
    ref_labels = {key: (0 if i < 10 else i) for i, key in enumerate(keys)}
    out = bootstrap_stability(
        ds,
        keys,
        DAYS,
        corr,
        corr_index,
        ic,
        ic_index,
        ref_reps,
        ref_labels,
        b_times=3,
        block=2,
        seed=42,
    )
    assert out["b_times"] == 3
    assert set(out["rep_frequency"]) == set(ref_reps)
    assert set(out["cluster_representation"]) == {"0"}
    assert 0.0 <= out["content_jaccard_median"] <= 1.0
    assert 0.0 <= out["rep_jaccard_median"] <= 1.0
    assert out["n_days"] == len(DAYS)
