# -*- coding: utf-8 -*-
"""6f.1 五经济块等权的纯函数与预注册契约测试（不跑全样本）。"""

from __future__ import annotations

import pytest

from scripts.audit_node2_combination_ladder import (
    BLOCK_ARMS,
    BLOCK_FACTOR_KEYS,
    BLOCKS,
    CONTROL_ARMS,
    DROPPED_EXACT_DUPLICATE,
    block_scores,
    passes_block_gate,
    top_codes,
)
from scripts.audit_node2_factor_horizon import FEATURE_KEYS, HORIZONS


def test_block_mapping_is_a_partition_of_51_after_exact_dedup():
    assert len(BLOCKS) == 5
    assert len(BLOCK_FACTOR_KEYS) == 51
    assert len(set(BLOCK_FACTOR_KEYS)) == 51
    assert DROPPED_EXACT_DUPLICATE == "b_rrg_ratio_20"
    assert DROPPED_EXACT_DUPLICATE not in BLOCK_FACTOR_KEYS
    assert set(BLOCK_FACTOR_KEYS) | {DROPPED_EXACT_DUPLICATE} == set(FEATURE_KEYS)
    assert [len(BLOCKS[b]) for b in BLOCK_ARMS] == [16, 4, 10, 11, 10]


def test_bh_family_is_25_block_arms():
    assert len(BLOCK_ARMS) == 5
    assert len(BLOCK_ARMS) * len(HORIZONS) == 25
    assert CONTROL_ARMS == ("baseline", "four_factor", "all_52_equal")


def test_block_scores_equal_weight_and_missing_exclusion():
    scores = {
        "a": {"X": 0.2, "Y": 0.4},
        "b": {"X": 0.6},
        "c": {"Y": 0.8},
    }
    out = block_scores(scores, ["X", "Y", "Z"], {"B": ("a", "b", "c")})
    assert out["B"]["X"] == pytest.approx((0.2 + 0.6) / 2)
    assert out["B"]["Y"] == pytest.approx((0.4 + 0.8) / 2)
    assert "Z" not in out["B"]


def test_block_scores_all_missing_is_absent():
    out = block_scores({"a": {}}, ["X"], {"B": ("a",)})
    assert out == {"B": {}}


def test_top_codes_descending_with_code_tie_break():
    scores = {"B": 0.5, "A": 0.5, "C": 0.9, "D": 0.1}
    assert top_codes(scores, 3) == ["C", "A", "B"]
    assert top_codes({}, 3) == []


def test_block_gate_requires_recall_q_and_ci_only():
    assert passes_block_gate(0.05, 0.01)
    assert not passes_block_gate(0.10, 0.01)
    assert not passes_block_gate(0.05, 0.0)
    assert not passes_block_gate(None, 0.01)
    assert not passes_block_gate(0.05, None)
