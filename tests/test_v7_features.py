# -*- coding: utf-8 -*-
"""纯合成单测：``src/got/v7/features.py``。

无网络、无文件 I/O、无 pandas。测试只依赖冻结公式与 ``pytest.approx``；
``peer`` 的 ``corr >= 0.30`` 筛选属于截面构建层，不在本模块测试范围内。
"""

from __future__ import annotations

import math

import pytest

from src.got.v7.features import (
    ANCHOR_FEATURES,
    NEGATIVE_FEATURES,
    V7_A_FEATURES,
    V7_B_FEATURES,
    V7_C_FEATURES,
    V7_FEATURES,
    chip_cost,
    cost_anchor_cross,
    industry_leader_spread,
    info_discreteness,
    max_ret_20d,
    path_efficiency,
    peer_traction,
    residual_momentum,
    ret_surprise,
    smart_money_quality,
    squeeze_ratio,
    turn_surprise,
    vol_surge_return,
)

NAN = float("nan")
INF = float("inf")


# ── 常量清单 ────────────────────────────────────────────────────────


def test_feature_constants_are_frozen_and_concatenated():
    assert V7_A_FEATURES == (
        "peer_traction_1330",
        "ind_leader_spread_1330",
        "res_mom_20_5",
    )
    assert V7_B_FEATURES == (
        "squeeze_amp_5_20",
        "squeeze_turn_5_60",
        "ret_surprise_1330",
        "turn_surprise_1330",
        "cost_anchor_cross_60d",
    )
    assert V7_C_FEATURES == (
        "smart_money_q_15d",
        "vol_surge_ret_15d",
        "info_discreteness_20d",
        "path_eff_20d",
    )
    assert V7_FEATURES == V7_A_FEATURES + V7_B_FEATURES + V7_C_FEATURES
    assert len(V7_FEATURES) == 12
    assert len(set(V7_FEATURES)) == 12
    assert ANCHOR_FEATURES == ("vol_20d", "max_ret_20d")
    assert NEGATIVE_FEATURES == ("smart_money_q_15d",)
    assert set(NEGATIVE_FEATURES) <= set(V7_FEATURES)


# ── Family A ────────────────────────────────────────────────────────


def test_peer_traction_weighted_mean_and_sign():
    # (0.01*3 + 0.03*1) / 4 = 0.015；减去本股 0.02。
    assert peer_traction([0.01, 0.03], [3, 1], 0.02) == pytest.approx(-0.005)
    # 单同僚退化为普通差值，符号由本股决定。
    assert peer_traction([0.05], [7.0], 0.02) == pytest.approx(0.03)
    assert peer_traction([-0.02], [1.0], -0.05) == pytest.approx(0.03)
    assert peer_traction([0.10], [2.0], 0.15) == pytest.approx(-0.05)


def test_peer_traction_invalid_inputs():
    assert peer_traction([], [], 0.01) is None
    assert peer_traction([0.01, 0.02], [1.0], 0.01) is None
    assert peer_traction([0.01, 0.02], [1.0, 0.0], 0.01) is None
    assert peer_traction([0.01, 0.02], [1.0, -1.0], 0.01) is None
    assert peer_traction([0.01, NAN], [1.0, 1.0], 0.01) is None
    assert peer_traction([0.01, INF], [1.0, 1.0], 0.01) is None
    assert peer_traction([0.01], [1.0], NAN) is None
    assert peer_traction([0.01], [1.0], None) is None


def test_industry_leader_spread_mean_and_sign():
    assert industry_leader_spread([0.05, 0.01], 0.02) == pytest.approx(0.01)
    assert industry_leader_spread([-0.03, -0.01], -0.05) == pytest.approx(0.03)
    assert industry_leader_spread([0.00], 0.04) == pytest.approx(-0.04)


def test_industry_leader_spread_invalid_inputs():
    assert industry_leader_spread([], 0.01) is None
    assert industry_leader_spread([0.01, NAN], 0.01) is None
    assert industry_leader_spread([0.01], INF) is None
    assert industry_leader_spread([INF], 0.01) is None


def test_residual_momentum_sums_residuals():
    assert residual_momentum([0.01, -0.02, 0.005]) == pytest.approx(-0.005)
    assert residual_momentum([0.03]) == pytest.approx(0.03)
    assert residual_momentum([-0.01, -0.02]) == pytest.approx(-0.03)


def test_residual_momentum_invalid_inputs():
    assert residual_momentum([]) is None
    assert residual_momentum([0.01, NAN]) is None
    assert residual_momentum([0.01, INF]) is None


# ── Family B ────────────────────────────────────────────────────────


def test_squeeze_ratio_mean_ratio():
    assert squeeze_ratio([0.02, 0.04], [0.04, 0.08]) == pytest.approx(0.5)
    assert squeeze_ratio([0.0, 0.0], [0.02, 0.04]) == pytest.approx(0.0)
    assert squeeze_ratio([0.06], [0.03, 0.05]) == pytest.approx(1.5)


def test_squeeze_ratio_invalid_inputs():
    assert squeeze_ratio([], [0.01]) is None
    assert squeeze_ratio([0.01], []) is None
    assert squeeze_ratio([0.02], [0.0, 0.0]) is None
    assert squeeze_ratio([NAN], [0.02]) is None
    assert squeeze_ratio([0.02], [INF]) is None
    assert squeeze_ratio([0.02], [0.01, -0.01]) is None  # 长期均值恰为 0


def test_ret_surprise_uses_max_of_sigma_and_cross_section_floor():
    assert ret_surprise(0.03, 0.02, 0.01) == pytest.approx(1.5)
    assert ret_surprise(0.03, 0.01, 0.02) == pytest.approx(1.5)
    assert ret_surprise(-0.03, 0.02, 0.01) == pytest.approx(-1.5)
    assert ret_surprise(0.03, 0.0, 0.02) == pytest.approx(1.5)


def test_ret_surprise_invalid_denominators():
    assert ret_surprise(0.03, 0.0, 0.0) is None
    assert ret_surprise(0.03, -0.01, -0.02) is None
    assert ret_surprise(NAN, 0.02, 0.01) is None
    assert ret_surprise(0.03, INF, 0.01) is None
    assert ret_surprise(0.03, 0.02, NAN) is None


def test_turn_surprise_uses_sample_std_ddof_1():
    # mean=0.02, sample std=0.01；今日 0.05 -> 3.0。
    # 若误用 population std（≈0.008165）结果会是 3.674，故此处锁死 ddof=1。
    assert turn_surprise(0.05, [0.01, 0.02, 0.03]) == pytest.approx(3.0)
    assert turn_surprise(0.02, [0.01, 0.03]) == pytest.approx(0.0)
    assert turn_surprise(0.01, [0.01, 0.02]) == pytest.approx(
        (0.01 - 0.015) / math.sqrt(0.00005)
    )


def test_turn_surprise_invalid_inputs():
    assert turn_surprise(0.02, []) is None
    assert turn_surprise(0.02, [0.01]) is None
    assert turn_surprise(0.02, [0.01, 0.01, 0.01]) is None  # std == 0
    assert turn_surprise(NAN, [0.01, 0.02]) is None
    assert turn_surprise(0.02, [0.01, NAN]) is None
    assert turn_surprise(0.02, [0.01, INF]) is None


def test_chip_cost_initialization_and_recurrence():
    # 首日直接用 VWAP 初始化，换手率不参与。
    assert chip_cost(None, 12.5, 0.5) == pytest.approx(12.5)
    assert chip_cost(None, 12.5, NAN) == pytest.approx(12.5)
    # (1-0.1)*10 + 0.1*20 = 11。
    assert chip_cost(10.0, 20.0, 0.1) == pytest.approx(11.0)
    assert chip_cost(10.0, 20.0, 0.0) == pytest.approx(10.0)
    assert chip_cost(10.0, 20.0, 1.0) == pytest.approx(20.0)


def test_chip_cost_clamps_turnover_and_rejects_invalid():
    assert chip_cost(10.0, 20.0, 1.5) == pytest.approx(20.0)
    assert chip_cost(10.0, 20.0, -0.5) == pytest.approx(10.0)
    assert chip_cost(10.0, NAN, 0.1) is None
    assert chip_cost(10.0, INF, 0.1) is None
    assert chip_cost(NAN, 20.0, 0.1) is None
    assert chip_cost(INF, 20.0, 0.1) is None
    assert chip_cost(10.0, 20.0, NAN) is None


def test_cost_anchor_cross_level_increment():
    assert cost_anchor_cross(1.05, 1.02) == pytest.approx(0.03)
    assert cost_anchor_cross(0.98, 1.01) == pytest.approx(-0.03)
    assert cost_anchor_cross(0.0, 0.0) == pytest.approx(0.0)


def test_cost_anchor_cross_invalid_inputs():
    assert cost_anchor_cross(NAN, 1.0) is None
    assert cost_anchor_cross(1.0, NAN) is None
    assert cost_anchor_cross(INF, 1.0) is None
    assert cost_anchor_cross(None, 1.0) is None


# ── Family C ────────────────────────────────────────────────────────


def test_smart_money_quality_ceil_top_selection_and_amount_weighting():
    returns = [0.01, 0.20, 0.02, 0.15, 0.01, 0.01]
    amounts = [100.0, 1000.0, 100.0, 1000.0, 100.0, 100.0]
    vwaps = [10.0, 20.0, 10.0, 30.0, 10.0, 10.0]
    # n=6 -> ceil(0.2*6)=2；S 最高为第 2、4 根 bar。
    selected_vwap = (1000.0 * 20.0 + 1000.0 * 30.0) / 2000.0
    all_vwap = (
        100.0 * 10.0
        + 1000.0 * 20.0
        + 100.0 * 10.0
        + 1000.0 * 30.0
        + 100.0 * 10.0
        + 100.0 * 10.0
    ) / 2400.0
    assert smart_money_quality(returns, amounts, vwaps) == pytest.approx(
        selected_vwap / all_vwap
    )
    assert smart_money_quality(returns, amounts, vwaps) == pytest.approx(25.0 / 22.5)


def test_smart_money_quality_weights_selected_vwap_by_amount():
    returns = [0.01, 0.20, 0.02, 0.15, 0.01, 0.01]
    amounts = [100.0, 1000.0, 100.0, 3000.0, 100.0, 100.0]
    vwaps = [10.0, 20.0, 10.0, 30.0, 10.0, 10.0]
    selected_vwap = (1000.0 * 20.0 + 3000.0 * 30.0) / 4000.0
    all_vwap = (
        100.0 * 10.0
        + 1000.0 * 20.0
        + 100.0 * 10.0
        + 3000.0 * 30.0
        + 100.0 * 10.0
        + 100.0 * 10.0
    ) / 4400.0
    assert smart_money_quality(returns, amounts, vwaps) == pytest.approx(
        selected_vwap / all_vwap
    )


def test_smart_money_quality_top_fraction_edges():
    returns = [0.01, 0.20, 0.02, 0.15, 0.01, 0.01]
    amounts = [100.0, 1000.0, 100.0, 1000.0, 100.0, 100.0]
    vwaps = [10.0, 20.0, 10.0, 30.0, 10.0, 10.0]
    # top_fraction > 1：全部 bar 入选，比值恰为 1。
    assert smart_money_quality(returns, amounts, vwaps, top_fraction=2.0) == pytest.approx(1.0)
    # top_fraction <= 0：没有 bar 入选，无法构造分母。
    assert smart_money_quality(returns, amounts, vwaps, top_fraction=0.0) is None


def test_smart_money_quality_invalid_inputs():
    returns = [0.01, -0.02]
    amounts = [100.0, 100.0]
    vwaps = [10.0, 11.0]
    assert smart_money_quality([], [], []) is None
    assert smart_money_quality([0.01], [100.0], [10.0]) is None
    assert smart_money_quality(returns, amounts[:1], vwaps) is None
    assert smart_money_quality([0.01, NAN], amounts, vwaps) is None
    assert smart_money_quality(returns, [100.0, INF], vwaps) is None
    assert smart_money_quality(returns, amounts, [10.0, NAN]) is None
    assert smart_money_quality(returns, [0.0, 0.0], vwaps) is None
    assert smart_money_quality(returns, [-100.0, 100.0], vwaps) is None
    assert smart_money_quality(returns, amounts, [-10.0, -11.0]) is None


def test_vol_surge_return_averages_event_and_next_return():
    # amounts: mean=200, ddof=1 std=200 -> threshold=400；仅第 3 根触发。
    returns = [0.01, 0.02, 0.30, 0.05]
    amounts = [100.0, 100.0, 500.0, 100.0]
    assert vol_surge_return(returns, amounts) == pytest.approx((0.30 + 0.05) / 2.0)


def test_vol_surge_return_does_not_wrap_and_ignores_trailing_event():
    # 第 3、4 根触发；第 4 根仍有 k+1（第 5 根），两根事件都计入：
    # mean(0.20,0.10) 与 mean(0.10,0.00) 的均值 = 0.10。
    returns = [0.01, 0.01, 0.20, 0.10, 0.00]
    amounts = [100.0, 100.0, 500.0, 500.0, 100.0]
    assert vol_surge_return(returns, amounts) == pytest.approx(0.10)
    # 唯一事件落在最后一根 bar：无 k+1，返回 None。
    assert vol_surge_return(
        [0.01, 0.02, 0.30, 0.05], [100.0, 100.0, 100.0, 500.0]
    ) is None


def test_vol_surge_return_no_events_and_invalid_inputs():
    assert vol_surge_return([], []) is None
    assert vol_surge_return([0.01, 0.02, 0.03], [100.0, 100.0, 100.0]) is None
    assert vol_surge_return([0.01], [100.0]) is None
    assert vol_surge_return([0.01, 0.02], [100.0]) is None
    assert vol_surge_return([0.01, NAN, 0.02], [100.0, 100.0, 500.0]) is None
    assert vol_surge_return([0.01, 0.02, 0.03], [100.0, INF, 500.0]) is None
    assert vol_surge_return([0.01, 0.02, 0.03], [-100.0, 100.0, 500.0]) is None


def test_vol_surge_return_threshold_uses_sample_std_ddof_1():
    # amounts [1,3,2]：sample std=1 -> threshold=3，amount=3 不满足严格大于，无事件。
    # 若误用 population std（0.816），threshold≈2.816，第 2 根会被误判为事件。
    assert vol_surge_return([0.01, 0.50, 0.02], [1.0, 3.0, 2.0]) is None


def test_info_discreteness_zero_returns_count_neither_but_stay_in_denominator():
    # 2 涨 0 跌 1 平：sign=+1，down-up = 0 - 2/3 = -2/3（若漏掉平盘日分母会是 -1）。
    assert info_discreteness([0.02, 0.01, 0.0]) == pytest.approx(-2.0 / 3.0)
    # 净上涨但多数下跌日：一两天脉冲暴拉 -> 正离散度。
    assert info_discreteness([0.10, -0.01, -0.01]) == pytest.approx(1.0 / 3.0)
    # 净下跌且多数下跌日：碎步阴跌 -> 负离散度。
    assert info_discreteness([-0.02, -0.01, 0.005]) == pytest.approx(-1.0 / 3.0)
    # 全零：sum=0 -> 0。
    assert info_discreteness([0.0, 0.0, 0.0]) == pytest.approx(0.0)


def test_info_discreteness_invalid_inputs():
    assert info_discreteness([]) is None
    assert info_discreteness([0.01, NAN]) is None
    assert info_discreteness([0.01, INF]) is None


def test_path_efficiency_uses_closes_and_absolute_path():
    # |108/100-1| / (0.1 + 0.1 + 0.090909...) = 0.275。
    assert path_efficiency([100.0, 110.0, 99.0, 108.0]) == pytest.approx(0.275)
    # 单调路径效率接近 1；方向由绝对值吸收。
    assert path_efficiency([100.0, 120.0]) == pytest.approx(1.0, rel=1e-9)
    assert path_efficiency([100.0, 90.0]) == pytest.approx(1.0, rel=1e-9)
    # 回到起点 -> 0。
    assert path_efficiency([100.0, 110.0, 100.0]) == pytest.approx(0.0)


def test_path_efficiency_invalid_inputs():
    assert path_efficiency([]) is None
    assert path_efficiency([100.0]) is None
    assert path_efficiency([0.0, 100.0]) is None
    assert path_efficiency([100.0, 0.0, 100.0]) is None
    assert path_efficiency([100.0, NAN]) is None
    assert path_efficiency([100.0, INF]) is None


def test_max_ret_20d_is_compounded_rolling_two_day_return():
    # 相邻两日 10% 复利 -> 21%，不是简单相加的 20%。
    assert max_ret_20d([0.10, 0.10]) == pytest.approx(0.21)
    # max(1.01*1.02-1, 1.02*1.03-1, 1.03*1.01-1)
    assert max_ret_20d([0.01, 0.02, 0.03, 0.01]) == pytest.approx(1.02 * 1.03 - 1.0)
    # 全负收益：最大（最不差）的 2 日复合收益仍为负。
    assert max_ret_20d([-0.02, -0.03]) == pytest.approx(0.98 * 0.97 - 1.0)
    assert max_ret_20d([0.05]) is None
    assert max_ret_20d([]) is None
    assert max_ret_20d([0.01, NAN]) is None
    assert max_ret_20d([0.01, INF]) is None
