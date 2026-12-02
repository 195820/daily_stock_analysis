# -*- coding: utf-8 -*-
"""GOT v5.1 多周期扫描的纯函数单测（不加载全量缓存、不联网）。"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.audit_v5_1_horizon_scan import (  # noqa: E402
    F0_COLS,
    F1_COLS,
    F2_COLS,
    build_base_rows,
    build_fold_plan,
    circular_block_bootstrap_ci,
    demean_by_day,
    deterministic_order,
    f0_raw,
    f1_raw,
    feature_columns,
    midrank_by_day,
    nav_metrics,
    r_h_series,
    simulate_tranche_nav,
    vol_clip_values,
    winsorize_by_day,
)


def _flat_arrays(n: int = 90, seed: int = 7) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    qclose = 10.0 * np.cumprod(1.0 + rng.normal(0.0, 0.01, n))
    qhigh = qclose * (1.0 + np.abs(rng.normal(0.0, 0.01, n)))
    qlow = qclose * (1.0 - np.abs(rng.normal(0.0, 0.01, n)))
    vol = np.full(n, 1e6) * (1.0 + np.abs(rng.normal(0.0, 0.1, n)))
    amt = np.full(n, 5e8) * (1.0 + np.abs(rng.normal(0.0, 0.1, n)))
    return {
        "qclose": qclose,
        "qhigh": qhigh,
        "qlow": qlow,
        "close_raw": qclose.copy(),
        "high_raw": qhigh.copy(),
        "low_raw": qlow.copy(),
        "vol": vol,
        "amt": amt,
    }


# ── 标签 ──────────────────────────────────────────────────────────────


def test_r_h_series_alignment() -> None:
    q = np.array([10.0, 11.0, 12.0, 13.0, 14.0])
    o = np.array([10.0, 10.5, 11.0, 12.0, 12.5])
    r = r_h_series(q, o, 2)
    assert np.isclose(r[0], 12.0 / 10.5 - 1.0)
    assert np.isclose(r[1], 13.0 / 11.0 - 1.0)
    assert np.isclose(r[2], 14.0 / 12.0 - 1.0)
    assert np.isnan(r[3]) and np.isnan(r[4])


def test_demean_by_day() -> None:
    vals = np.array([1.0, 3.0, 5.0])
    days = np.array([0, 0, 1])
    out = demean_by_day(vals, days)
    assert np.allclose(out, [-1.0, 1.0, 0.0])


def test_winsorize_by_day_clips_tails() -> None:
    vals = np.array([0.0, 1.0, 2.0, 3.0, 100.0])
    days = np.zeros(5, dtype=int)
    out = winsorize_by_day(vals, days)
    assert out[0] < out[1] < out[2] < out[3] < out[4]
    assert out[4] < 100.0
    assert np.all(np.diff(out) >= 0)


def test_midrank_average_rank_and_ties() -> None:
    vals = np.array([1.0, 2.0, 2.0, 3.0])
    days = np.zeros(4, dtype=int)
    out = midrank_by_day(vals, days)
    # 平均秩 [1, 2.5, 2.5, 4] → (r−0.5)/4
    assert np.allclose(out, [0.125, 0.5, 0.5, 0.875])


def test_vol_clip_floor_when_p25_nonpositive() -> None:
    r_ex = np.array([0.1, 0.2])
    vol20 = np.array([0.0, 0.0])
    days = np.zeros(2, dtype=int)
    out = vol_clip_values(r_ex, vol20, days)
    assert np.allclose(out, [0.1 / 1e-6, 0.2 / 1e-6])
    assert np.all(np.isfinite(out))


def test_vol_clip_uses_cross_sectional_p25() -> None:
    r_ex = np.array([0.01, 0.02, 0.03])
    vol20 = np.array([0.1, 0.2, 0.3])
    days = np.zeros(3, dtype=int)
    out = vol_clip_values(r_ex, vol20, days)
    p25 = float(np.percentile(vol20, 25))
    assert np.allclose(out, r_ex / np.maximum(vol20, p25))


# ── 特征 ──────────────────────────────────────────────────────────────


def test_feature_counts() -> None:
    assert len(F0_COLS) == 7
    assert len(F1_COLS) == 9
    assert len(F2_COLS) == 14
    assert feature_columns("F0") == F0_COLS
    assert feature_columns("F1") == F1_COLS
    assert feature_columns("F2") == F2_COLS
    assert feature_columns("F2")[9:] == F2_COLS[9:]


def test_features_ignore_future_bars() -> None:
    a = _flat_arrays()
    t = 70
    f0 = f0_raw(a["qclose"], a["close_raw"], a["high_raw"], a["low_raw"], a["vol"], a["amt"], t)
    f1 = f1_raw(a["qclose"], a["qhigh"], a["qlow"], a["vol"], a["amt"], t)

    b = {k: v.copy() for k, v in a.items()}
    for k in b:
        b[k][t + 1:] *= 3.0
    g0 = f0_raw(b["qclose"], b["close_raw"], b["high_raw"], b["low_raw"], b["vol"], b["amt"], t)
    g1 = f1_raw(b["qclose"], b["qhigh"], b["qlow"], b["vol"], b["amt"], t)

    for key in f0:
        assert np.allclose(np.asarray(f0[key]), np.asarray(g0[key]), equal_nan=True)
    for key in f1:
        assert np.allclose(np.asarray(f1[key]), np.asarray(g1[key]), equal_nan=True)


def test_features_return_expected_keys() -> None:
    a = _flat_arrays()
    f0 = f0_raw(a["qclose"], a["close_raw"], a["high_raw"], a["low_raw"], a["vol"], a["amt"], 70)
    f1 = f1_raw(a["qclose"], a["qhigh"], a["qlow"], a["vol"], a["amt"], 70)
    assert set(f0) == {
        "vol_ratio_5_20",
        "amplitude",
        "close_pos",
        "ret_5d",
        "ret_20d",
        "amt_z20",
        "n_missing_f0",
    }
    assert set(f1) == {
        "ret_10d",
        "ret_20d",
        "ret_60d",
        "range_pos_20",
        "range_pos_60",
        "vol_contraction_20_60",
        "pv_div_20",
        "amt_exp_20_60",
        "n_missing_f1",
    }


# ── 折与排序 ──────────────────────────────────────────────────────────


def test_fold_embargo_boundary() -> None:
    days = list(range(150))
    folds = build_fold_plan(days, 10)
    first = folds[0]
    assert first["test_first"] == 120
    assert max(first["train"]) == 109          # d < 120 − 10
    assert 110 not in first["train"]
    assert first["valid"] is True


def test_fold_without_test_days_is_invalid() -> None:
    folds = build_fold_plan(list(range(100)), 5, test_offset=200)
    assert all(not f["valid"] for f in folds)
    assert folds[0]["reason"] == "empty_test"


def test_fold_needs_min_train_days() -> None:
    folds = build_fold_plan(list(range(130)), 5)
    # 首折测试首日 120，训练日 0..114 共 115 天 ≥100 → 有效
    assert folds[0]["test_first"] == 120
    assert folds[0]["train_days"] < 120


def test_deterministic_tie_order() -> None:
    pred = np.array([0.5, 0.5, 0.9])
    codes = np.array([3, 1, 2])
    order = deterministic_order(pred, codes)
    assert order.tolist() == [2, 1, 0]  # 最高分在前；同分按 code 升序


# ── 组合层 NAV ────────────────────────────────────────────────────────


def _flat_specs(signal_days: list[int], code: int = 0) -> list[dict]:
    return [
        {
            "signal_day": d,
            "index": i,
            "codes": np.array([code]),
            "entry_price": np.array([10.0]),
        }
        for i, d in enumerate(signal_days)
    ]


def test_nav_cash_ramp_entry_exit_and_roll_costs() -> None:
    h = 2
    grid = np.arange(0, 6)
    close = np.full((1, len(grid)), 10.0)
    sim = simulate_tranche_nav(_flat_specs([0, 1, 2, 3]), close, grid, h)
    nav = sim["nav"]

    buy, sell = 0.001, 0.001
    cap = 0.5
    inv0 = cap * (1 - buy)
    end0 = inv0 * (1 - sell)
    inv1 = cap * (1 - buy)
    end1 = inv1 * (1 - sell)
    inv2 = end0 * (1 - buy)
    end2 = inv2 * (1 - sell)
    inv3 = end1 * (1 - buy)
    end3 = inv3 * (1 - sell)

    assert sim["first_entry"] == 1
    assert nav[0] == 1.0                       # 建仓前全现金
    assert np.isclose(nav[1], 0.5 + inv0)      # 首个子仓位建仓（买成本）
    assert np.isclose(nav[2], end0 + inv1)     # 第 0 个到期卖出 + 第 1 个在建
    # 第 2 个由第 0 个回款建仓：滚动资金扣 0.20%
    assert np.isclose(nav[3], end1 + inv2)
    # 第 3 个由第 1 个回款建仓
    assert np.isclose(nav[4], end2 + inv3)
    # 第 3 个到期，全部回到现金
    assert np.isclose(nav[5], end2 + end3)


def test_nav_single_signal_entry_and_exit_cost() -> None:
    grid = np.arange(0, 3)
    close = np.full((1, 3), 10.0)
    sim = simulate_tranche_nav(_flat_specs([0]), close, grid, 2)
    nav = sim["nav"]
    assert np.isclose(nav[1], 0.5 + 0.5 * 0.999)
    assert np.isclose(nav[2], 0.5 + 0.5 * 0.999 * 0.999)
    met = nav_metrics(nav, sim["first_entry"])
    assert met["n_days"] == 2
    assert met["mdd"] <= 0.0


def test_nav_flat_prices_no_cost_is_constant() -> None:
    grid = np.arange(0, 8)
    close = np.full((1, 8), 10.0)
    sim = simulate_tranche_nav(
        _flat_specs([0, 1, 2, 3, 4, 5]), close, grid, 3, buy_cost=0.0, sell_cost=0.0
    )
    assert np.allclose(sim["nav"], 1.0)


def test_nav_replay_is_deterministic() -> None:
    grid = np.arange(0, 6)
    close = np.full((1, 6), 10.0)
    specs = _flat_specs([0, 1, 2, 3])
    a = simulate_tranche_nav(specs, close, grid, 2)["nav"]
    b = simulate_tranche_nav(specs, close, grid, 2)["nav"]
    assert np.max(np.abs(a - b)) == 0.0


# ── 自助法与基座 ──────────────────────────────────────────────────────


def test_bootstrap_ci_positive_series() -> None:
    series = np.full(40, 0.01)
    ci = circular_block_bootstrap_ci(series, block=5, reps=200, seed=42)
    assert ci["ci_low"] is not None and ci["ci_low"] > 0
    ci2 = circular_block_bootstrap_ci(series, block=5, reps=200, seed=42)
    assert ci == ci2


def _synthetic_mats(n_codes: int = 6, n_days: int = 90) -> dict:
    rng = np.random.default_rng(11)
    q = 10.0 * np.cumprod(1.0 + rng.normal(0.0, 0.01, (n_codes, n_days)), axis=1)
    o = q * 1.001
    hi = q * 1.01
    lo = q * 0.99
    return {
        "codes": [f"{i:06d}" for i in range(n_codes)],
        "cal": [f"2025-01-{i + 1:02d}" for i in range(n_days)],
        "n_codes": n_codes,
        "n_days": n_days,
        "qclose": q,
        "ffclose": q.copy(),
        "qopen": o,
        "qhigh": hi,
        "qlow": lo,
        "open_raw": o,
        "high_raw": hi,
        "low_raw": lo,
        "close_raw": q.copy(),
        "vol": np.full((n_codes, n_days), 1e6),
        "amt": np.full((n_codes, n_days), 5e8),
        "bar_cum": np.tile(np.arange(1, n_days + 1), (n_codes, 1)),
        "is_st": np.zeros(n_codes, dtype=bool),
        "mask": np.zeros((n_codes, n_days), dtype=np.int8),
    }


def test_base_rows_replay_is_deterministic() -> None:
    mats = _synthetic_mats()
    a = build_base_rows(mats, h_grid=(10,), h_max=20)
    b = build_base_rows(mats, h_grid=(10,), h_max=20)
    assert len(a["day"]) > 0
    for key in ("day", "code", "vol20", "amt20"):
        assert np.array_equal(a[key], b[key])
    for key in a["raw"]:
        assert np.allclose(a["raw"][key], b["raw"][key], equal_nan=True)
    for key in a["r"]:
        assert np.allclose(a["r"][key], b["r"][key], equal_nan=True)
        assert np.array_equal(a["elig"][key], b["elig"][key])


def test_base_rows_rows_sorted_by_day_then_code() -> None:
    rows = build_base_rows(_synthetic_mats(), h_grid=(10,), h_max=20)
    day = rows["day"]
    code = rows["code"]
    assert np.all(np.diff(day) >= 0)
    for d in np.unique(day):
        c = code[day == d]
        assert np.all(np.diff(c) >= 0)
