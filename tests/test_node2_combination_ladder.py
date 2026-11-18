# -*- coding: utf-8 -*-
"""Node 2 组合阶梯 Stage 0 纯函数契约测试（不跑全样本）。"""

from __future__ import annotations

import numpy as np
import pytest

from scripts.audit_node2_combination_ladder import (
    CLUSTER_DISTANCE,
    UNION_THRESHOLD,
    effective_factor_count,
    jaccard,
    participation_ratio,
    rank_percentile_corr,
    should_continue,
    union_recall,
)


def test_union_recall_counts_population_hits_not_union_size():
    top_sets = {
        "f1": {"A", "B"},
        "f2": {"B", "C"},
        "f3": {"D"},
    }
    assert union_recall(top_sets, {"A", "C", "E"}) == pytest.approx(2 / 3)
    assert union_recall(top_sets, set()) is None
    assert union_recall({}, {"A"}) == pytest.approx(0.0)


def test_jaccard_handles_empty_and_overlap():
    assert jaccard({"A", "B"}, {"B", "C"}) == pytest.approx(1 / 3)
    assert jaccard({"A"}, {"B"}) == 0.0
    assert jaccard(set(), {"A"}) is None


def test_rank_percentile_corr_is_pearson_on_common_boards():
    left = {"A": 0.1, "B": 0.2, "C": 0.3, "D": 0.4}
    right = {"A": 0.2, "B": 0.4, "C": 0.6, "D": 0.8}
    assert rank_percentile_corr(left, right, min_common=4) == pytest.approx(1.0)
    reverse = {"A": 0.8, "B": 0.6, "C": 0.4, "D": 0.2}
    assert rank_percentile_corr(left, reverse, min_common=4) == pytest.approx(-1.0)
    assert rank_percentile_corr(left, right, min_common=5) is None
    assert rank_percentile_corr(
        {"A": 0.5, "B": 0.5, "C": 0.5, "D": 0.5},
        right,
        min_common=4,
    ) is None


def test_effective_factor_count_groups_high_abs_corr():
    corr = np.array([
        [1.0, 0.9, 0.0, 0.0],
        [0.9, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.8],
        [0.0, 0.0, 0.8, 1.0],
    ])
    count, labels = effective_factor_count(corr)
    assert count == 2
    assert len(set(labels)) == 2
    assert labels[0] == labels[1]
    assert labels[2] == labels[3]
    assert labels[0] != labels[2]
    assert CLUSTER_DISTANCE == pytest.approx(0.30)


def test_effective_factor_count_keeps_independent_factors_separate():
    corr = np.eye(5)
    count, labels = effective_factor_count(corr)
    assert count == 5
    assert len(set(labels)) == 5


def test_participation_ratio_identity_and_rank_one():
    assert participation_ratio(np.eye(4)) == pytest.approx(4.0)
    assert participation_ratio(np.ones((4, 4))) == pytest.approx(1.0)


def test_stage0_threshold_is_point_estimate_80pct():
    assert UNION_THRESHOLD == pytest.approx(0.80)
    assert should_continue(0.80)
    assert not should_continue(0.7999)
    assert not should_continue(None)
