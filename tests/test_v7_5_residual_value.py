# -*- coding: utf-8 -*-
"""GOT v7.5 单元测试：宏观状态机、排雷、H-Tranche、板块微观。"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from src.got.v7_5.macro import build_macro_frame, state_from_score
from src.got.v7_5.portfolio import (
    apply_macro_overlay,
    count_weight_changes,
    daily_returns_from_cohorts,
    metrics,
)
from src.got.v7_5.sector_micro import (
    add_labels,
    add_sector_time_features,
    aggregate_sector_micro,
    build_stock_features,
    hybrid_selection,
    recall_at_k,
    style_switch_days,
)
from src.got.v7_5.veto import (
    add_veto_features,
    assign_pools,
    select_kept,
    veto_score,
)


DATES = [day.strftime("%Y-%m-%d") for day in pd.bdate_range("2024-11-25", periods=80)]


def _panel(codes: int = 20, industries: int = 1) -> pd.DataFrame:
    rows = []
    for code_index in range(codes):
        code = f"{code_index:06d}"
        industry = f"行业{code_index % industries}"
        price = 10.0 + code_index * 0.1
        for day_index, day in enumerate(DATES):
            prev = price
            change = ((code_index + day_index) % 7 - 3) / 1000.0
            if code_index < 2 and day_index % 10 == 0:
                change = 0.08
            price = price * (1.0 + change)
            amount = 100_000_000.0 + code_index * 1_000_000.0 + day_index * 10_000.0
            vwap_factor = 1.0 + ((code_index + day_index) % 5 - 2) / 100.0
            volume = amount / (price * vwap_factor)
            rows.append(
                {
                    "trade_date": day,
                    "code": code,
                    "industry": industry,
                    "close_1330": price,
                    "prev_close": prev,
                    "limit_pct": 0.10,
                    "morning_amount": amount,
                    "morning_volume": volume,
                    "turnover_1330": volume / 1_000_000_000.0,
                    "float_shares": 1_000_000_000.0,
                    "vol_20d": 0.01 + (code_index % 5) * 0.005,
                    "vol_surge_ret_15d": -0.002 * (code_index % 4),
                    "eligible": True,
                    "is_st": False,
                    "masked": False,
                    "tier_amt65": True,
                    "entry_adj": price,
                    "adj_factor": 1.0,
                    "morning_volume": volume,
                }
            )
    return pd.DataFrame(rows)


def test_state_machine_hysteresis_and_panic():
    state = None
    up = 0
    low = 0
    sequence = [0.35, 0.55, 0.55, 0.45, 0.38, 0.24, 0.24, 0.31]
    states = []
    for score in sequence:
        up = up + 1 if score >= 0.50 else 0
        low = low + 1 if score < 0.25 else 0
        state, up, low, weight = state_from_score(
            score,
            previous_state=state,
            up_streak=up,
            low_streak=low,
            panic=False,
        )
        states.append((state, weight))
    assert states[0] == (1, 0.5)
    assert states[2] == (2, 1.0)
    assert states[4] == (1, 0.5)
    assert states[6] == (0, 0.15)

    panic, _, _, weight = state_from_score(
        0.80,
        previous_state=2,
        up_streak=2,
        low_streak=0,
        panic=True,
    )
    assert panic == 0
    assert weight == 0.15


def test_macro_frame_has_finite_score_after_warmup():
    panel = _panel(codes=30, industries=1)
    macro = build_macro_frame(panel)
    assert len(macro) == len(DATES)
    valid = macro["macro_score_1330"].dropna()
    assert len(valid) > 0
    assert valid.between(0.0, 1.0).all()
    assert set(macro["target_weight"].dropna().unique()) <= {0.15, 0.5, 1.0}


def test_h_tranche_and_overlay_accounting():
    cohorts = {pos: [0.01] * 15 for pos in range(15)}
    returns = daily_returns_from_cohorts(cohorts, DATES, 15, 0.002)
    assert len(returns) == 29
    assert abs(returns.iloc[0] - (((1.01 * 0.998) - 1.0) / 15.0)) < 1e-12
    assert metrics(returns)["annualized_return"] is not None

    weights = pd.Series(
        [1.0, 1.0, 0.5, 0.5, 0.15, 0.15],
        index=DATES[:6],
    )
    base = pd.Series([0.01] * 5, index=DATES[:5])
    overlaid = apply_macro_overlay(base, weights, cost=0.002)
    # day0 exposure is prior (outside base) -> 0; day1 prior = 1.0.
    assert abs(overlaid.iloc[0]) < 1e-12
    assert abs(overlaid.iloc[1] - 0.01) < 1e-12
    assert count_weight_changes(weights) == 2


def test_veto_score_and_selection_drop_top_tail():
    panel = _panel(codes=100, industries=10)
    panel = add_veto_features(panel)
    block = panel[panel["trade_date"] == DATES[-1]].copy()
    block["vol_20d"] = np.arange(len(block), dtype="float64")
    block["abn_turn_5_60"] = np.arange(len(block), dtype="float64")
    block["negative_surge_ret_15d"] = np.arange(len(block), dtype="float64")
    scores = veto_score(block)
    assert scores.notna().all()
    kept = select_kept(block, drop_fraction=0.20)
    assert len(kept) == pytest.approx(80, abs=1)
    dropped = set(block["code"]) - set(kept)
    assert block.loc[block["code"].isin(dropped), "vol_20d"].min() >= block["vol_20d"].quantile(0.80) - 1e-9


def test_veto_missing_features_fail_open():
    block = pd.DataFrame(
        {
            "code": ["000001", "000002", "000003"],
            "vol_20d": [0.1, 0.2, np.nan],
            "abn_turn_5_60": [np.nan, np.nan, np.nan],
            "negative_surge_ret_15d": [np.nan, np.nan, np.nan],
        }
    )
    scores = veto_score(block)
    assert scores.isna().all()


def test_pools_use_lagged_liquidity_and_market_cap():
    panel = _panel(codes=6, industries=1)
    panel["morning_amount"] = panel["code"].astype(int) * 100_000_000.0
    pools = assign_pools(panel, active_top_n=2, midlarge_top_n=2)
    last = pools[pools["trade_date"] == DATES[-1]]
    assert last["pool_active300"].sum() == 2
    assert last["pool_midlarge500"].sum() == 2
    # First day has no T-1 amount/market-cap rank.
    first = pools[pools["trade_date"] == DATES[0]]
    assert first["pool_active300"].sum() == 0
    assert first["pool_midlarge500"].sum() == 0


def test_sector_micro_is_invariant_to_post_1330_columns():
    panel = _panel(codes=60, industries=10)
    panel["entry_vwap"] = 1.0
    panel["daily_vwap_adj"] = 1.0
    features = build_stock_features(panel)
    sector = aggregate_sector_micro(features)
    sector = add_sector_time_features(sector)
    sector = add_labels(sector)
    assert not sector.empty
    assert {"pioneer_z20", "sector_turn_surprise", "t3_score", "Y_high"}.issubset(sector.columns)
    assert sector["t3_score"].notna().any()

    tampered = panel.copy()
    tampered["entry_vwap"] = 999.0
    tampered["daily_vwap_adj"] = 999.0
    features2 = build_stock_features(tampered)
    sector2 = aggregate_sector_micro(features2)
    sector2 = add_sector_time_features(sector2)
    sector2 = add_labels(sector2)
    a = sector.sort_values(["trade_date", "industry"]).reset_index(drop=True)
    b = sector2.sort_values(["trade_date", "industry"]).reset_index(drop=True)
    pd.testing.assert_frame_equal(a, b)


def test_sector_selection_helpers():
    block = pd.DataFrame(
        {
            "industry": [f"行业{index}" for index in range(20)],
            "ma60_bias_sector": np.arange(20, dtype="float64"),
            "t3_score": np.arange(20, dtype="float64")[::-1],
        }
    )
    hybrid = hybrid_selection(block, k=10)
    assert len(hybrid) == 10
    assert len(set(hybrid)) == 10
    assert recall_at_k(["行业0", "行业1"], ["行业0", "行业2"]) == 0.5
    assert math.isclose(
        recall_at_k(["行业0", "行业1"], ["行业0", "行业1"]), 1.0
    )


def test_hybrid_selection_excludes_ma60_top_k():
    block = pd.DataFrame(
        {
            "industry": [f"行业{index}" for index in range(20)],
            "ma60_bias_sector": np.arange(20, dtype="float64")[::-1],
            "t3_score": np.arange(20, dtype="float64")[::-1],
        }
    )
    hybrid = hybrid_selection(block, k=10)
    assert hybrid[:5] == [f"行业{index}" for index in range(5)]
    ma_top = {f"行业{index}" for index in range(10)}
    added = [code for code in hybrid if code not in {f"行业{index}" for index in range(5)}]
    assert len(added) == 5
    assert all(code not in ma_top for code in added)


def test_micro_tradable_pool_keeps_near_limit_pioneers():
    panel = _panel(codes=6, industries=1)
    last = panel["trade_date"] == DATES[-1]
    for code in ("000000", "000001", "000002"):
        row = last & (panel["code"] == code)
        panel.loc[row, "close_1330"] = panel.loc[row, "prev_close"] * 1.09
        panel.loc[row, "eligible"] = False
    features = build_stock_features(panel)
    sector = aggregate_sector_micro(features)
    block = sector[sector["trade_date"] == DATES[-1]]
    assert len(block) == 1
    assert block["n_stocks"].iloc[0] == 6
    assert math.isclose(block["pioneer_density"].iloc[0], 0.5)


def test_macro_counts_limit_up_outside_eligible_filter():
    panel = _panel(codes=20, industries=1)
    last = panel["trade_date"] == DATES[-1]
    for code in ("000000", "000001"):
        row = last & (panel["code"] == code)
        panel.loc[row, "close_1330"] = panel.loc[row, "prev_close"] * 1.10
        panel.loc[row, "eligible"] = False
    macro = build_macro_frame(panel)
    day = macro[macro["trade_date"] == DATES[-1]].iloc[0]
    assert day["lu_count"] == 2
    assert day["lu_strength_1330"] > 0.0
