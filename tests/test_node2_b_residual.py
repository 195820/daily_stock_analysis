# -*- coding: utf-8 -*-
"""Node 2 B 残余探针的契约测试（不跑全样本）。"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from scripts.audit_node2_b_residual import (
    RESIDUAL_KEYS,
    RESIDUAL_SPECS,
    _ambush_daily,
    compute_board_residual,
)
from src.got.indicators import accumulation_score


def _entry(n: int = 180) -> dict:
    idx = np.arange(n, dtype=float)
    close = 100.0 + 0.05 * idx + 4.0 * np.sin(idx / 9.0)
    high = close + 1.2 + 0.2 * np.cos(idx / 7.0)
    low = close - 1.1 - 0.2 * np.sin(idx / 8.0)
    volume = 1_000_000.0 + 120_000.0 * np.sin(idx / 5.0) + 40_000.0 * idx
    up = np.clip(20.0 + 6.0 * np.sin(idx / 6.0), 1, 50)
    down = np.clip(20.0 - 6.0 * np.sin(idx / 6.0), 1, 50)
    return {
        "name": "测试板块",
        "dates": [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(n)],
        "open": close.tolist(),
        "high": high.tolist(),
        "low": low.tolist(),
        "close": close.tolist(),
        "volume": volume.tolist(),
        "amount": (volume * close).tolist(),
        "up_count": up.tolist(),
        "down_count": down.tolist(),
    }


def test_residual_registry_is_frozen_at_11():
    assert len(RESIDUAL_SPECS) == 11
    assert len(RESIDUAL_KEYS) == len(set(RESIDUAL_KEYS)) == 11
    assert {spec.family for spec in RESIDUAL_SPECS} == {"B_residual"}
    for spec in RESIDUAL_SPECS:
        assert spec.direction in (-1, 1)
        assert spec.formula


def test_accumulation_score_matches_production_at_sample_days():
    entry = _entry()
    residual = compute_board_residual(entry)
    df = pd.DataFrame({
        "open": entry["open"], "high": entry["high"], "low": entry["low"],
        "close": entry["close"], "volume": entry["volume"],
    })
    for t in (61, 100, 150):
        assert residual["b_ambush_accumulation_score"][t] == pytest.approx(
            accumulation_score(df.iloc[: t + 1]), abs=1e-12,
        )


def test_launch_breakout_trigger_is_binary_and_fires():
    entry = _entry(100)
    # 最后一天：突破前 20 日高、量能 2x、站上 MA20。
    last = 99
    entry["close"][last] = 140.0
    entry["high"][last] = 141.0
    entry["low"][last] = 139.0
    entry["open"][last] = 140.0
    entry["volume"][last] = 20_000_000.0
    residual = compute_board_residual(entry)
    trigger = residual["b_launch_trigger"]
    assert trigger[last] == 1.0
    assert np.isfinite(trigger[last - 3])
    assert set(np.unique(trigger[np.isfinite(trigger)])) <= {0.0, 1.0}


def test_ambush_4d_composite_and_probe_use_cross_sectional_indicators():
    n = 3
    components = {
        "ambush_compression": np.array([1.0, 0.0, 1.0]),
        "ambush_accum": np.array([1.0, 0.0, 1.0]),
        "ambush_vcv_score": np.array([1.0, 0.0, 1.0]),
        "ambush_intraday": np.array([0.01, 0.05, 0.01]),
    }
    score, probe = _ambush_daily(
        components, 0,
        {"turnover_expansion": 0.8, "breadth_health": 0.5},
    )
    assert probe == 1.0
    assert score == pytest.approx(1.0)
    score2, probe2 = _ambush_daily(
        components, 1,
        {"turnover_expansion": 0.0, "breadth_health": 0.1},
    )
    assert probe2 == 0.0
    assert score2 == pytest.approx(0.0)


def test_residual_values_do_not_use_future_rows():
    entry = _entry()
    base = compute_board_residual(entry)
    mutated = {k: list(v) for k, v in entry.items() if isinstance(v, list)}
    for key in ("open", "high", "low", "close"):
        mutated[key] = [v * 3.0 if i > 80 else v for i, v in enumerate(mutated[key])]
    mutated["volume"] = [v * 7.0 if i > 80 else v for i, v in enumerate(mutated["volume"])]
    mutated["amount"] = [v * 7.0 if i > 80 else v for i, v in enumerate(mutated["amount"])]
    mutated["up_count"] = [v + 10 if i > 80 else v for i, v in enumerate(mutated["up_count"])]
    after = compute_board_residual(mutated)
    for key in RESIDUAL_KEYS:
        np.testing.assert_allclose(
            base[key][:81], after[key][:81], equal_nan=True,
            err_msg=f"future leak in {key}",
        )
