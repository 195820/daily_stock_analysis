# -*- coding: utf-8 -*-
"""纯合成单测：src/got/v6/features.py（无网络、无文件 I/O）。"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from src.got.v6 import features as F


def test_bar_weight_formula_and_flat_fallback():
    # (2c - h - l) / (h - l)
    assert F.bar_weight(11, 9, 10.5, 10.0) == pytest.approx(0.5)
    assert F.bar_weight(11, 9, 10.0, 10.0) == pytest.approx(0.0)
    assert F.bar_weight(11, 9, 9.5, 10.0) == pytest.approx(-0.5)

    # 一字板：sign(close - prev_close)
    assert F.bar_weight(10, 10, 10.0, 9.8) == pytest.approx(1.0)
    assert F.bar_weight(10, 10, 10.0, 10.2) == pytest.approx(-1.0)
    assert F.bar_weight(10, 10, 10.0, 10.0) == pytest.approx(0.0)

    assert F.bar_weight(float("nan"), 9, 10, 10) is None
    assert F.bar_weight(10, 10, 10, float("nan")) is None
    assert F.bar_weight(9, 11, 10, 10) is None  # h < l 非法


def _bars(rows):
    return pd.DataFrame(
        rows,
        columns=["datetime", "open", "high", "low", "close", "volume", "amount"],
    )


def test_dde_proxy_filters_after_1330_and_weights_amount():
    bars = _bars(
        [
            ["2026-01-05 09:30:00", 10.0, 11.0, 9.0, 10.5, 100.0, 100.0],
            ["2026-01-05 10:00:00", 10.5, 11.0, 9.0, 10.0, 300.0, 300.0],
            ["2026-01-05 13:30:00", 10.0, 11.0, 9.0, 10.0, 500.0, 500.0],
            ["2026-01-05 14:00:00", 10.0, 20.0, 1.0, 20.0, 9999.0, 9999.0],
        ]
    )
    # 13:30 前：w1=0.5, w2=0, w3=0 → (0.5*100)/900
    assert F.dde_proxy(bars) == pytest.approx(50.0 / 900.0)

    flat = _bars(
        [
            ["2026-01-05 09:30:00", 10.0, 10.0, 10.0, 10.0, 100.0, 100.0],
            ["2026-01-05 10:00:00", 10.0, 10.0, 10.0, 10.2, 100.0, 100.0],
        ]
    )
    # 首根用 open 兜底 → 0；第二根 sign(10.2-10)=+1 → 0.5
    assert F.dde_proxy(flat) == pytest.approx(0.5)
    assert F.dde_proxy(pd.DataFrame()) is None


def test_vwap_dev_and_vol_ratio():
    assert F.vwap_dev(10.5, 10.0) == pytest.approx(0.05)
    assert F.vwap_dev(10.0, 0.0) is None
    assert F.vwap_dev(float("nan"), 10.0) is None

    bars = _bars(
        [
            ["2026-01-05 10:00:00", 10.0, 10.1, 9.9, 10.0, 1.0, 120.0],
            ["2026-01-05 13:30:00", 10.0, 10.1, 9.9, 10.0, 1.0, 80.0],
            ["2026-01-05 14:00:00", 10.0, 10.1, 9.9, 10.0, 1.0, 1e6],
        ]
    )
    assert F.vol_ratio(bars, [100.0, 100.0]) == pytest.approx(2.0)
    assert F.vol_ratio(bars, []) is None
    assert F.vol_ratio(bars, [float("nan"), -1.0]) is None


def test_chip_cost_recurrence_and_dev():
    assert F.chip_cost(None, 12.0, 0.5) == pytest.approx(12.0)
    assert F.chip_cost(10.0, 12.0, 0.5) == pytest.approx(11.0)
    assert F.chip_cost(10.0, 12.0, 0.0) == pytest.approx(10.0)
    assert F.chip_cost(10.0, 12.0, 1.0) == pytest.approx(12.0)
    # τ 超界截断
    assert F.chip_cost(10.0, 12.0, 1.5) == pytest.approx(12.0)
    assert F.chip_cost(10.0, 12.0, None) == pytest.approx(10.0)
    assert F.chip_cost(10.0, None, 0.5) == pytest.approx(10.0)
    assert F.chip_cost(None, None, 0.5) is None

    assert F.chip_cost_dev(11.0, 10.0) == pytest.approx(0.1)
    assert F.chip_cost_dev(11.0, 0.0) is None


def test_chip_profit_ratio_weights():
    assert F.chip_profit_ratio_20d([8.0, 9.0, 12.0], 10.0) == pytest.approx(2 / 3)
    assert F.chip_profit_ratio_20d([8.0, 12.0], 10.0, weights=[3.0, 1.0]) == pytest.approx(0.75)
    assert F.chip_profit_ratio_20d([], 10.0) is None


def test_ideal_reversal_median_split():
    returns = [0.01, 0.02, 0.03, 0.04]
    activity = [1.0, 2.0, 3.0, 4.0]
    # 中位数 2.5：高活跃 {0.03,0.04}=0.07，低活跃 {0.01,0.02}=0.03
    assert F.ideal_reversal(returns, activity) == pytest.approx(0.04)
    # 均值切分 2.5 同结果
    assert F.ideal_reversal(returns, activity, median_split=False) == pytest.approx(0.04)

    assert F.ideal_reversal([0.01, float("nan")], [1.0, 2.0]) is None
    assert F.ideal_reversal([0.01, 0.02], [1.0, 1.0]) is None


def test_overnight_intraday_split():
    daily = pd.DataFrame(
        {
            "prev_close": [100.0, 101.0],
            "open": [101.0, 102.0],
            "close": [102.0, 103.0],
        }
    )
    overnight, intraday, diff = F.overnight_intraday_split(daily)
    assert overnight == pytest.approx(math.log(102.0 / 100.0))
    assert intraday == pytest.approx(math.log(103.0 / 101.0))
    assert diff == pytest.approx(overnight - intraday)

    empty = F.overnight_intraday_split(pd.DataFrame({"open": [], "close": []}))
    assert empty == (None, None, None)


def test_ma_convergence():
    assert F.ma_convergence(10.0, 10.0, 10.0) == pytest.approx(0.0)
    assert F.ma_convergence(8.0, 10.0, 12.0) == pytest.approx(0.4)
    assert F.ma_convergence(8.0, None, 12.0) is None
    assert F.ma_convergence(0.0, 10.0, 12.0) is None


def test_amihud_and_change():
    values = F.amihud([0.01, 0.02], [1e9, 1e9])
    assert values == pytest.approx(0.015)
    assert F.amihud([0.01, 0.02], [1e9, 0.0]) == pytest.approx(0.01)
    assert F.amihud([], []) is None
    assert F.amihud_change(0.015, 0.01) == pytest.approx(0.5)
    assert F.amihud_change(0.015, 0.0) is None


def test_bar_microstructure_helpers():
    bars = _bars(
        [
            ["2026-01-05 10:00:00", 10.0, 10.2, 9.8, 10.2, 10.0, 100.0],
            ["2026-01-05 10:30:00", 10.2, 10.4, 10.0, 10.0, 20.0, 900.0],
            ["2026-01-05 13:30:00", 10.0, 10.1, 9.9, 9.9, 5.0, 50.0],
        ]
    )
    returns = F.bar_returns(bars)
    assert len(returns) == 3
    spread = F.smart_money_spread(bars)
    assert spread is not None and math.isfinite(spread)
    assert F.pv_corr(bars) is not None
    ratio = F.down_volume_ratio(bars)
    assert ratio is not None and 0.0 <= ratio <= 1.0
    assert F.return_skew([1.0, 2.0, 3.0]) is not None
    assert F.return_skew([1.0, 2.0]) is None


def test_spearman_ic_known_ordering():
    feature = [1, 2, 3, 4, 5, 6]
    assert F.spearman_ic(feature, feature) == pytest.approx(1.0)
    assert F.spearman_ic(feature, list(reversed(feature))) == pytest.approx(-1.0)
    assert F.spearman_ic([1, 2, 3], [1, 2, 3]) is None  # 样本 < 5
    assert F.spearman_ic([1, 1, 1, 1, 1], [1, 2, 3, 4, 5]) is None


def test_decile_means_ordering():
    feature = list(range(20))
    label = list(range(20))
    means = F.decile_means(feature, label)
    assert len(means) == 10
    assert means[0] == pytest.approx(0.5)
    assert means[9] == pytest.approx(18.5)
    assert means[0] < means[1] < means[8] < means[9]

    reversed_means = F.decile_means(feature, list(reversed(feature)))
    assert reversed_means[0] == pytest.approx(18.5)
    assert reversed_means[9] == pytest.approx(0.5)

    assert F.decile_means([], []) == [None] * 10


def test_midrank_and_winsorized_zscore():
    ranks = F.midrank([10.0, 20.0, 30.0])
    assert list(ranks) == pytest.approx([0.0, 0.5, 1.0])
    tied = F.midrank([10.0, 10.0, 20.0])
    assert list(tied) == pytest.approx([0.25, 0.25, 1.0])

    z = F.winsorized_zscore([1.0, 2.0, 3.0, 4.0, 100.0])
    assert math.isfinite(float(z.iloc[0]))
    assert float(z.iloc[4]) < 2.5  # 100 被 99% 缩尾
    assert float(z.mean()) == pytest.approx(0.0, abs=1e-9)
