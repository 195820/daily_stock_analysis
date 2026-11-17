# -*- coding: utf-8 -*-
"""Node 2 因子天花板探针的契约测试（不跑全样本）。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from datetime import date, timedelta

from scripts.audit_node2_factor_ceiling import (
    FACTOR_KEYS,
    FACTOR_SPECS,
    FAMILY_NAMES,
    _adjusted_pct,
    _midrank_pct,
    _top_codes,
    compute_board_factors,
)
from src.got.indicators import (
    calculate_adx,
    calculate_bollinger_score,
    calculate_macd_score,
    calculate_volume_price_score,
)


def _entry(n: int = 180) -> dict:
    idx = np.arange(n, dtype=float)
    close = 100.0 + 0.05 * idx + 4.0 * np.sin(idx / 9.0)
    high = close + 1.2 + 0.2 * np.cos(idx / 7.0)
    low = close - 1.1 - 0.2 * np.sin(idx / 8.0)
    volume = 1_000_000.0 + 120_000.0 * np.sin(idx / 5.0) + 40_000.0 * idx
    amount = volume * close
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
        "amount": amount.tolist(),
        "up_count": up.tolist(),
        "down_count": down.tolist(),
    }


def test_factor_registry_is_frozen_at_41_across_five_families():
    assert len(FACTOR_SPECS) == 41
    assert len(FACTOR_KEYS) == len(set(FACTOR_KEYS)) == 41
    assert {spec.family for spec in FACTOR_SPECS} == set(FAMILY_NAMES)
    for spec in FACTOR_SPECS:
        assert spec.direction in (-1, 1)
        assert spec.formula


def test_library_family_matches_production_functions_at_sample_days():
    entry = _entry()
    factors = compute_board_factors(entry)
    df = pd.DataFrame({
        "open": entry["open"], "high": entry["high"], "low": entry["low"],
        "close": entry["close"], "volume": entry["volume"],
    })
    for t in (40, 80, 150):
        sub = df.iloc[: t + 1]
        assert factors["d_adx14"][t] == pytest.approx(calculate_adx(sub), abs=1e-9)
        assert factors["d_macd_score"][t] == pytest.approx(calculate_macd_score(sub), abs=1e-9)
        assert factors["d_bollinger_score"][t] == pytest.approx(
            calculate_bollinger_score(sub), abs=1e-9,
        )
        assert factors["d_volume_price_score"][t] == pytest.approx(
            calculate_volume_price_score(sub), abs=1e-9,
        )


def test_factor_values_do_not_use_future_rows():
    entry = _entry()
    base = compute_board_factors(entry)
    mutated = {k: list(v) for k, v in entry.items() if isinstance(v, list)}
    for key in ("open", "high", "low", "close"):
        mutated[key] = [v * 3.0 if i > 80 else v for i, v in enumerate(mutated[key])]
    # volume/amount/宽度也随未来变化，确保任何前视都会被抓到
    mutated["volume"] = [v * 7.0 if i > 80 else v for i, v in enumerate(mutated["volume"])]
    mutated["amount"] = [v * 7.0 if i > 80 else v for i, v in enumerate(mutated["amount"])]
    mutated["up_count"] = [v + 10 if i > 80 else v for i, v in enumerate(mutated["up_count"])]
    after = compute_board_factors(mutated)
    for key in FACTOR_KEYS:
        np.testing.assert_allclose(
            base[key][:81], after[key][:81], equal_nan=True,
            err_msg=f"future leak in {key}",
        )


def test_midrank_and_direction_handles_ties():
    raw = {"A": 1.0, "B": 2.0, "C": 2.0, "D": 4.0}
    pct = _midrank_pct(raw)
    assert pct["A"] == pytest.approx(0.25)
    assert pct["B"] == pytest.approx(0.625)
    assert pct["C"] == pytest.approx(0.625)
    assert pct["D"] == pytest.approx(1.0)
    high = _adjusted_pct(raw, +1)
    low = _adjusted_pct(raw, -1)
    assert high["D"] == pytest.approx(1.0)
    assert low["D"] == pytest.approx(0.0)
    assert high["A"] == pytest.approx(0.25)
    assert low["A"] == pytest.approx(0.75)


def test_top_codes_deterministic_tie_break():
    scores = {"B": 0.9, "A": 0.9, "C": 0.1}
    assert _top_codes(scores, 2) == ["A", "B"]
