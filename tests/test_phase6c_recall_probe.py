# -*- coding: utf-8 -*-
"""Phase 6c population 召回探针的口径单测。

锁定预注册的三条硬口径：
1. 事件排除 = T+1..T+h 内单日 close-to-close ≥4%；
2. 容量充足 = 1≤pop≤K，溢出/空 population 分开；
3. 日召回聚合用日等权均值 + block CI，随机基线按 K/|U| 配对。
"""

from __future__ import annotations

import pytest

from scripts.audit_node2_recall_probe import (
    _has_burst,
    _pop_stats,
    _quantile,
    _recall_stats,
)


def _entry(closes: list[float]) -> dict:
    n = len(closes)
    return {
        "close": closes,
        "open": closes,
        "high": closes,
        "low": closes,
        "volume": [1000.0] * n,
    }


def test_has_burst_detects_close_to_close_4pct():
    entry = _entry([100.0, 100.0, 104.0, 100.0])
    assert _has_burst(entry, 0, 2) is True


def test_has_burst_ignores_outside_window_and_below_threshold():
    # 3.99% 不算；暴涨在 T+3 但 h=2 不看
    entry = _entry([100.0, 100.0, 103.99, 110.0])
    assert _has_burst(entry, 0, 2) is False
    assert _has_burst(entry, 0, 3) is True


def test_has_burst_returns_false_for_short_or_flat_window():
    assert _has_burst(_entry([100.0]), 0, 5) is False
    assert _has_burst(_entry([100.0, 101.0, 102.0]), 0, 2) is False


def test_quantile_linear_interpolation():
    assert _quantile([], 0.5) is None
    assert _quantile([3.0], 0.9) == 3.0
    assert _quantile([0.0, 1.0], 0.5) == pytest.approx(0.5)
    assert _quantile([0.0, 1.0, 2.0, 3.0], 0.5) == pytest.approx(1.5)


def test_pop_stats_separates_capacity_overflow_and_zero():
    stats = _pop_stats({"d1": 0, "d2": 1, "d3": 30, "d4": 31}, k=30)
    assert stats["days"] == 4
    assert stats["days_zero"] == 1
    assert stats["days_capacity"] == 2
    assert stats["days_overflow"] == 1
    assert stats["capacity_share"] == pytest.approx(0.5)


def test_recall_stats_day_weighted_mean_and_random_delta():
    by_date = {"d1": 0.0, "d2": 1.0, "d3": 0.5}
    random = {"d1": 0.1, "d2": 0.2, "d3": 0.3}
    stats = _recall_stats(
        by_date,
        block_len=5,
        n_bootstrap=50,
        random_by_date=random,
    )
    assert stats["mean"] == pytest.approx(0.5)
    assert stats["median"] == pytest.approx(0.5)
    assert stats["n_days"] == 3
    assert stats["random_mean"] == pytest.approx(0.2)
    # 日等权配对差 = [(−0.1)+(0.8)+(0.2)]/3 = 0.3
    assert stats["delta_mean"] == pytest.approx(0.3)


def test_recall_stats_empty_is_explicit_null():
    stats = _recall_stats({}, block_len=5, n_bootstrap=10)
    assert stats["mean"] is None
    assert stats["n_days"] == 0
    assert stats["random_mean"] is None
