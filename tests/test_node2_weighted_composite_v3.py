# -*- coding: utf-8 -*-
"""Node 2 加权复合 V3：合并清单 / 漂移检查 / 固定分区稳定性测试。"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np

from scripts.audit_node2_weighted_composite import Dataset, WEIGHTED_KEYS
from scripts.audit_node2_weighted_composite_v3 import (
    EXPECTED_CLUSTERS,
    GATE_CLUSTER_REPRESENTATION,
    MERGE_GROUP_6,
    MERGE_GROUP_7,
    bootstrap_fixed_partition,
    merge_labels,
    partition_drift,
)

DAYS = [(date(2024, 1, 1) + timedelta(days=i)).isoformat() for i in range(12)]
BOARDS = [f"S{i:02d}" for i in range(30)]


def _toy_dataset() -> Dataset:
    rng = np.random.default_rng(5)
    n_days, n_boards = len(DAYS), len(BOARDS)
    rows = n_days * n_boards
    x = rng.normal(0.0, 1.0, size=(rows, len(WEIGHTED_KEYS))).astype(np.float32)
    ret = (0.02 * x[:, 0] + rng.normal(0.0, 0.004, size=rows)).astype(np.float32)
    quiet = np.where(ret >= 0.08, 1, 0).astype(np.int8)
    day_slices = {
        day: (i * n_boards, (i + 1) * n_boards) for i, day in enumerate(DAYS)
    }
    day_meta = {
        day: {
            "regime": "bull" if i % 2 == 0 else "bear",
            "eligible": n_boards,
            "baseline_codes": BOARDS,
            "baseline_matches_ma60": True,
            "all_have_ma60": True,
            "quiet_counts": {5: 0, 10: 0, 20: 0},
            "abs_counts": {5: 0, 10: 0, 20: 0},
        }
        for i, day in enumerate(DAYS)
    }
    labels = {
        n: {"quiet": quiet.copy(), "abs": quiet.copy(), "ret": ret.copy()}
        for n in (5, 10, 20)
    }
    return Dataset(
        x=x,
        present=np.ones_like(x, dtype=bool),
        dates=np.repeat(np.asarray(DAYS, dtype=object), n_boards),
        codes=np.tile(np.asarray(BOARDS, dtype=object), n_days),
        regime=np.repeat(
            np.asarray(["bull" if i % 2 == 0 else "bear" for i in range(n_days)], dtype=object),
            n_boards,
        ),
        labels=labels,
        day_slices=day_slices,
        day_meta=day_meta,
        calendar=DAYS,
    )


def test_frozen_merge_lists_are_valid():
    assert len(MERGE_GROUP_6) == 23
    assert len(MERGE_GROUP_7) == 7
    assert not set(MERGE_GROUP_6) & set(MERGE_GROUP_7)
    assert set(MERGE_GROUP_6) | set(MERGE_GROUP_7) <= set(WEIGHTED_KEYS)
    assert EXPECTED_CLUSTERS == 9
    assert GATE_CLUSTER_REPRESENTATION == 16


def test_merge_labels_maps_six_seven_to_six():
    rest = [k for k in WEIGHTED_KEYS if k not in set(MERGE_GROUP_6) | set(MERGE_GROUP_7)]
    labels = {}
    for key in MERGE_GROUP_6:
        labels[key] = 6
    for key in MERGE_GROUP_7:
        labels[key] = 7
    for i, key in enumerate(rest):
        labels[key] = 1 + (i % 4)  # 1..4
    merged = merge_labels(labels)
    assert merged[MERGE_GROUP_6[0]] == 6
    assert merged[MERGE_GROUP_7[0]] == 6
    assert len(set(merged.values())) == 5  # {1,2,3,4,6}


def test_partition_drift_detects_mismatch():
    rest = [k for k in WEIGHTED_KEYS if k not in set(MERGE_GROUP_6) | set(MERGE_GROUP_7)]
    labels = {k: 6 for k in MERGE_GROUP_6}
    labels.update({k: 7 for k in MERGE_GROUP_7})
    labels.update({k: 1 for k in rest})
    drift = partition_drift(labels)
    assert drift["group6_matches"] and drift["group7_matches"]

    wrong = dict(labels)
    wrong[MERGE_GROUP_6[0]] = 7
    drift = partition_drift(wrong)
    assert not drift["group6_matches"]


def test_daily_metrics_exposes_per_day_dicts():
    from scripts.audit_node2_weighted_composite import daily_metrics

    ds = _toy_dataset()
    scores = ds.x[:, 0].astype(float)
    metrics = daily_metrics(ds, 5, DAYS, scores)
    for key in ("quiet", "abs8"):
        assert set(metrics[key]["days"]) == {"model", "baseline", "diff"}
    assert set(metrics["top5"]["days"]) == {"model", "baseline", "diff"}


def test_bootstrap_fixed_partition_reports_representation():
    ds = _toy_dataset()
    keys = WEIGHTED_KEYS
    labels = {key: (6 if i < 40 else 8) for i, key in enumerate(keys)}
    ref_reps = [WEIGHTED_KEYS[0]]
    from scripts.audit_node2_weighted_composite_v2 import day_ic_cache

    ic = day_ic_cache(ds, DAYS, horizon=5)
    ic_index = {d: i for i, d in enumerate(DAYS)}
    out = bootstrap_fixed_partition(
        ds,
        keys,
        DAYS,
        ic,
        ic_index,
        labels,
        ref_reps,
        b_times=3,
        block=2,
        seed=42,
    )
    assert out["b_times"] == 3
    assert "6" in out["cluster_representation"]
    assert set(out["rep_frequency"]) == set(ref_reps)
    assert 0.0 <= out["rep_jaccard_median"] <= 1.0
