#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 策略 skill 因子批 2（离线只读，不切生产）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_STRATEGY_FACTORS_BATCH2_PREREGISTRATION_20261129.md`

- 来源：`strategies/bull_trend.yaml` / `ma_golden_cross.yaml` /
  `volume_breakout.yaml` / `bottom_volume.yaml` / `dragon_head.yaml`；
- 6 个趋势/量能/相对强度因子；
- Target `Y_high = U5 top30`，K=30；
- 家族 C 单因子 + 家族 D 预注册组合；过闸 q<0.05（同一 OOS 多次观察，加严）。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import bh_fdr  # noqa: E402
from scripts.audit_node2_chan_structure_factors import (  # noqa: E402
    K,
    OOS_START,
    PURGE_DAYS,
    TRAIN_END,
    _arr,
    _daily_precision,
    _delta_vs,
    _fmt,
    _load_data,
    _pctv,
    _rank_daily,
    _rank_ic,
    _split_mean,
)
from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402
from scripts.phase5_extended_audit import _board_indices  # noqa: E402

BOARD_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
OOS_END = "2026-11-02"
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_STRATEGY_FACTORS_BATCH2_PREREGISTRATION_20261129.md"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_strategy_factors_batch2.json"

STRATEGY_FACTORS: tuple[tuple[str, int, str], ...] = (
    ("v_golden_cross", +1, "MA5xMA10 (w=1) / MA10xMA20 (w=0.6) cross <=5d, volume-confirmed"),
    ("v_ma_spread_mom5", +1, "(MA5/MA20-1)[t] - (MA5/MA20-1)[t-5]"),
    ("v_breakout_quality", +1, "close>max(high,20)shift1 & vol>2x vol5, close strength x bias filter"),
    ("v_platform_compression", +1, "1 - range20/range60"),
    ("v_bottom_volume", +1, "4 conditions: -10% drawdown, vol>=2x, yang, hold 20d low"),
    ("v_rs_mom5", +1, "mom5 - daily cross-section mean(mom5)"),
)
KEYS = tuple(f[0] for f in STRATEGY_FACTORS)
DIR = {k: d for k, d, _ in STRATEGY_FACTORS}
FORMULA = {k: f for k, _, f in STRATEGY_FACTORS}
BOARD_KEYS = tuple(k for k in KEYS if k != "v_rs_mom5")


def _ma(values: np.ndarray, window: int) -> np.ndarray:
    return pd.Series(values).rolling(window).mean().to_numpy(dtype=float)


def compute_strategy_factors(entry: dict) -> dict[str, np.ndarray]:
    c = _arr(entry, "close")
    h = _arr(entry, "high")
    l = _arr(entry, "low")
    o = _arr(entry, "open")
    v = _arr(entry, "volume")
    n = len(c)
    out = {key: np.full(n, np.nan, dtype=float) for key in BOARD_KEYS}
    if n < 61 or not (len(h) == len(l) == len(o) == len(v) == n):
        return out

    ma5 = _ma(c, 5)
    ma10 = _ma(c, 10)
    ma20 = _ma(c, 20)
    vol5 = pd.Series(v).shift(1).rolling(5).mean().to_numpy(dtype=float)
    res20 = np.full(n, np.nan)
    res20[20:] = pd.Series(h).rolling(20).max().shift(1).to_numpy(dtype=float)[20:]
    res60 = pd.Series(h).rolling(60).max().to_numpy(dtype=float)
    low60 = pd.Series(l).rolling(60).min().to_numpy(dtype=float)
    high20 = pd.Series(h).rolling(20).max().to_numpy(dtype=float)
    low20 = pd.Series(l).rolling(20).min().to_numpy(dtype=float)
    low20_prev = pd.Series(l).rolling(20).min().shift(1).to_numpy(dtype=float)
    low10 = pd.Series(l).rolling(10).min().to_numpy(dtype=float)

    for j in range(n):
        # 均线金叉（近 5 日）
        best = 0.0
        for t in range(max(1, j - 5), j + 1):
            if not (np.isfinite(ma5[t]) and np.isfinite(ma10[t]) and np.isfinite(ma5[t - 1]) and np.isfinite(ma10[t - 1])):
                continue
            vb = vol5[t]
            w = 1.0 if (np.isfinite(vb) and vb > 0 and v[t] > 1.2 * vb) else 0.5
            if ma5[t] > ma10[t] and ma5[t - 1] <= ma10[t - 1]:
                best = max(best, (1.0 - (j - t) / 5.0) * w)
            if np.isfinite(ma20[t]) and np.isfinite(ma20[t - 1]) and ma10[t] > ma20[t] and ma10[t - 1] <= ma20[t - 1]:
                best = max(best, 0.6 * (1.0 - (j - t) / 5.0) * w)
        out["v_golden_cross"][j] = best

        # 均线发散速度
        if j >= 5 and all(np.isfinite(x) for x in (ma5[j], ma20[j], ma5[j - 5], ma20[j - 5])):
            out["v_ma_spread_mom5"][j] = (ma5[j] / ma20[j] - 1.0) - (ma5[j - 5] / ma20[j - 5] - 1.0)

        # 放量突破质量（近 6 日）
        best = 0.0
        for t in range(max(20, j - 5), j + 1):
            if not (np.isfinite(c[t]) and np.isfinite(res20[t]) and np.isfinite(vol5[t]) and vol5[t] > 0):
                continue
            if c[t] > res20[t] and v[t] > 2.0 * vol5[t]:
                rng = h[t] - l[t]
                cpos = (c[t] - l[t]) / rng if rng > 0 else 0.5
                bias5 = c[t] / ma5[t] - 1.0 if np.isfinite(ma5[t]) and ma5[t] > 0 else np.nan
                quality = (1.0 - (j - t) / 5.0) * (0.5 + 0.5 * min(max(cpos, 0.0), 1.0))
                if not (np.isfinite(bias5) and bias5 < 0.05):
                    quality *= 0.5
                best = max(best, quality)
        out["v_breakout_quality"][j] = best

        # 平台收敛
        if j >= 59 and np.isfinite(c[j]) and c[j] > 0:
            r20 = (high20[j] - low20[j]) / c[j]
            if np.isfinite(res60[j]) and np.isfinite(low60[j]):
                r60 = (res60[j] - low60[j]) / c[j]
                if r60 > 0:
                    out["v_platform_compression"][j] = float(np.clip(1.0 - r20 / r60, 0.0, 1.0))

        # 底部放量
        if j >= 20 and all(np.isfinite(x) for x in (c[j], o[j], l[j], high20[j], low10[j], low20_prev[j])):
            dd = low10[j] / high20[j] - 1.0
            vb = vol5[j]
            conds = [
                dd <= -0.10,
                bool(np.isfinite(vb) and vb > 0 and v[j] >= 2.0 * vb),
                bool(c[j] > o[j]),
                bool(l[j] >= low20_prev[j]),
            ]
            out["v_bottom_volume"][j] = sum(1 for x in conds if x) / 4.0

    return out


def _pass(rec: dict[str, Any]) -> bool:
    ci = rec.get("ci95_pp") or [None, None]
    return bool(
        rec.get("delta_pp") is not None
        and rec["delta_pp"] > 0
        and ci[0] is not None
        and ci[0] > 0
        and rec.get("q_bh") is not None
        and rec["q_bh"] < 0.05
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 strategy-skill factors batch 2 (offline)")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    dates, codes, ret, bench, U, x, _regime, days = _load_data()
    if x.shape[1] != len(WEIGHTED_KEYS):
        raise SystemExit(f"expected 47 existing factors, got {x.shape[1]}")
    payload = _load_json(BOARD_CACHE)
    indices = _board_indices(payload)
    print(f"rows={len(dates)} days={len(days)} boards={len(payload)}", flush=True)

    factor_arrays: dict[str, dict[str, np.ndarray]] = {}
    for pos, (code, entry) in enumerate(payload.items(), 1):
        factor_arrays[code] = compute_strategy_factors(entry)
        if pos % 100 == 0 or pos == len(payload):
            print(f"  strategy factors {pos}/{len(payload)}", flush=True)

    raw = np.full((len(dates), len(KEYS)), np.nan, dtype=float)
    mom5_raw = np.full(len(dates), np.nan, dtype=float)
    for i, (d, c) in enumerate(zip(dates, codes)):
        j = indices.get(c, {}).get(d)
        if j is None:
            continue
        arrs = factor_arrays.get(c)
        if arrs is not None:
            for fi, key in enumerate(BOARD_KEYS):
                a = arrs.get(key)
                if a is not None and j < len(a):
                    val = float(a[j])
                    if np.isfinite(val):
                        raw[i, fi] = val
        closes = payload[c].get("close") or []
        if j is not None and j >= 5 and j < len(closes):
            a0, a1 = closes[j], closes[j - 5]
            if a0 and a1:
                mom5_raw[i] = float(a0) / float(a1) - 1.0
    daily_mean = pd.Series(mom5_raw).groupby(dates).transform("mean").to_numpy(dtype=float)
    raw[:, KEYS.index("v_rs_mom5")] = mom5_raw - daily_mean
    print("strategy raw aligned", flush=True)

    pct = np.full_like(raw, np.nan)
    for fi, key in enumerate(KEYS):
        pct[:, fi] = _rank_daily(raw[:, fi], dates, DIR[key])
    pct = np.where(np.isfinite(pct), pct, 0.5)
    print("strategy daily pct done", flush=True)

    train_days = [d for d in days if str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if OOS_START <= str(d["date"]) <= OOS_END]
    fit_days = train_days[:-PURGE_DAYS]
    if len(train_days) != 356 or len(oos_days) != 199 or len(fit_days) != 351:
        raise SystemExit(f"unexpected split sizes train={len(train_days)} oos={len(oos_days)} fit={len(fit_days)}")
    all_days = train_days + oos_days

    ma_idx = WEIGHTED_KEYS.index("c_ma60_bias")
    ma_score = x[:, ma_idx]
    ma_daily = _daily_precision(ma_score, all_days, codes)
    ma_oos = _split_mean(ma_daily, "oos")
    if ma_oos is None or abs(100.0 * ma_oos - 16.6834) > 0.01:
        raise SystemExit(f"ma60 OOS mismatch: {None if ma_oos is None else 100.0 * ma_oos:.4f}%")
    print(f"ma60 OOS {100.0 * ma_oos:.4f}%", flush=True)

    train_rows = np.zeros(len(dates), dtype=bool)
    for day in fit_days:
        train_rows[day["rows"]] = True
    coverage = {
        key: {
            "full": float(np.isfinite(raw[:, fi]).mean()),
            "train": float(np.isfinite(raw[train_rows, fi]).mean()) if train_rows.any() else 0.0,
            "nonzero_train": (
                float(np.mean(raw[train_rows, fi][np.isfinite(raw[train_rows, fi])] != 0.0))
                if train_rows.any() and np.isfinite(raw[train_rows, fi]).any()
                else 0.0
            ),
        }
        for fi, key in enumerate(KEYS)
    }

    factors: dict[str, Any] = {}
    for fi, key in enumerate(KEYS):
        score = pct[:, fi]
        daily = _daily_precision(score, all_days, codes)
        rec: dict[str, Any] = {
            "direction": DIR[key],
            "formula": FORMULA[key],
            "coverage": coverage[key],
            "train_rank_ic_vs_u5": _rank_ic(score, fit_days, U),
            "train_precision30": _split_mean(daily, "train"),
            "full_precision30": _split_mean(daily, "all"),
            "oos_precision30": _split_mean(daily, "oos"),
        }
        rec.update(_delta_vs(ma_daily, daily))
        factors[key] = rec

    qs = bh_fdr([factors[k]["p_gt0"] for k in KEYS])
    for key, q in zip(KEYS, qs):
        factors[key]["q_bh"] = q
        factors[key]["pass"] = _pass(factors[key])

    print("correlation vs existing 47 ...", flush=True)
    acc = np.zeros((len(KEYS), len(WEIGHTED_KEYS)), dtype=float)
    cnt = np.zeros_like(acc)
    for day in fit_days:
        rows = day["rows"]
        if len(rows) < 10:
            continue
        mat = np.column_stack([x[rows], pct[rows]])
        corr = pd.DataFrame(mat).corr(method="spearman", min_periods=10).to_numpy(dtype=float)
        block = corr[len(WEIGHTED_KEYS):, :len(WEIGHTED_KEYS)]
        ok = np.isfinite(block)
        acc[ok] += block[ok]
        cnt[ok] += 1.0
    with np.errstate(invalid="ignore", divide="ignore"):
        avg = np.where(cnt > 0, acc / cnt, 0.0)
    for fi, key in enumerate(KEYS):
        row = avg[fi]
        bi = int(np.argmax(np.abs(row)))
        factors[key]["corr_max_abs_vs_47"] = {
            "max_abs": float(abs(row[bi])),
            "with": WEIGHTED_KEYS[bi],
            "rho": float(row[bi]),
        }

    eligible = [
        k for k in KEYS
        if coverage[k]["train"] >= 0.50
        and (factors[k]["train_rank_ic_vs_u5"] or 0.0) > 0.0
    ]
    comp_parts: list[dict[str, Any]] = []

    def _score_of(keys: list[str]) -> np.ndarray:
        if not keys:
            return np.full(len(dates), np.nan)
        idx = [KEYS.index(k) for k in keys]
        return pct[:, idx].mean(axis=1)

    def _register(name: str, key_list: list[str], score: np.ndarray) -> None:
        daily = _daily_precision(score, all_days, codes)
        rec: dict[str, Any] = {
            "members": key_list,
            "train_precision30": _split_mean(daily, "train"),
            "full_precision30": _split_mean(daily, "all"),
            "oos_precision30": _split_mean(daily, "oos"),
        }
        rec.update(_delta_vs(ma_daily, daily))
        comp_parts.append({"name": name, **rec})

    if eligible:
        comp = _score_of(eligible)
        _register("strategy_composite", list(eligible), comp)
        _register("blend_ma_comp", ["c_ma60_bias", *eligible], 0.5 * ma_score + 0.5 * comp)
        print(f"eligible={eligible}", flush=True)
    else:
        print("no eligible strategy factors", flush=True)

    all_new = _score_of(list(KEYS))
    _register("blend_ma_all", ["c_ma60_bias", *KEYS], 0.5 * ma_score + 0.5 * all_new)

    qs_b = bh_fdr([c["p_gt0"] for c in comp_parts])
    for c, q in zip(comp_parts, qs_b):
        c["q_bh"] = q
        c["pass"] = _pass(c)

    ma_stats = {
        "full_precision30": _split_mean(ma_daily, "all"),
        "train_precision30": _split_mean(ma_daily, "train"),
        "oos_precision30": _split_mean(ma_daily, "oos"),
        "n_oos_days": len([d for d in ma_daily if d >= OOS_START]),
    }

    out = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": PREREG,
            "dataset": "data/_replay/node2_single_ranking_dataset.npz",
            "board_cache": str(BOARD_CACHE),
            "n_rows": int(len(dates)),
            "n_days": len(all_days),
            "train_days": len(train_days),
            "fit_days": len(fit_days),
            "oos_days": len(oos_days),
            "k": K,
            "oos_start": OOS_START,
            "oos_end": OOS_END,
            "missing_fill": 0.5,
            "coverage_source": "raw",
            "ic_window": "train fit days (last 5 purged)",
            "pass_threshold": "delta>0, ci_lo>0, q<0.05",
            "factors": list(KEYS),
        },
        "ma60": ma_stats,
        "factors": factors,
        "composites": comp_parts,
        "eligible": eligible,
        "status": "not_production",
    }
    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== Strategy-skill factors batch 2: single (family C) ===")
    print(f"{'factor':24s} {'cov':>5s} {'trainIC':>8s} {'train%':>7s} {'oos%':>7s} "
          f"{'d_pp':>7s} {'ci_lo':>7s} {'q':>6s} {'max|rho|':>8s}")
    for key in KEYS:
        r = factors[key]
        ci = r["ci95_pp"]
        print(
            f"{key:24s} {r['coverage']['train']:5.2f} "
            f"{_fmt(r['train_rank_ic_vs_u5'], 3):>8s} {_fmt(_pctv(r['train_precision30']), 2):>7s} "
            f"{_fmt(_pctv(r['oos_precision30']), 2):>7s} {_fmt(r['delta_pp'], 2):>7s} "
            f"{_fmt(ci[0], 2):>7s} {_fmt(r['q_bh'], 3):>6s} "
            f"{r['corr_max_abs_vs_47']['max_abs']:8.2f}"
        )
    print("\n=== Family D: pre-registered combos ===")
    for c in comp_parts:
        ci = c["ci95_pp"]
        print(
            f"{c['name']:20s} oos={_fmt(_pctv(c['oos_precision30']), 2):>6s}% "
            f"d={_fmt(c['delta_pp'], 2):>6s}pp ci_lo={_fmt(ci[0], 2):>6s} "
            f"q={_fmt(c['q_bh'], 3):>5s} pass={c['pass']}"
        )
    print(f"\nma60 oos={100.0 * ma_oos:.4f}% (199d)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
