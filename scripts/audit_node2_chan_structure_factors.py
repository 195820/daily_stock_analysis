#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 缠论结构因子（离线只读，不切生产）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_CHAN_STRUCTURE_FACTORS_PREREGISTRATION_20261129.md`

- 来源：`strategies/chan_theory.yaml` + `wave_theory` / `box_oscillation` /
  `one_yang_three_yin` / `shrink_pullback` 中可计算的价格结构；
- 11 个结构因子（分型/笔/中枢/背驰/三买/回撤/形态）；
- Target `Y_high = U5 top30`，K=30；
- 评估：11 个单因子（家族 A）+ 预注册组合/混合（家族 B）；
- 不做 2^11 子集搜索，不做 OOS 调参。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any, Optional

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import bh_fdr, block_bootstrap_stats  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import _load_data  # noqa: E402
from scripts.audit_node2_ma60_anchored_lambda import K, _top_rows  # noqa: E402
from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402
from scripts.phase5_extended_audit import _board_indices  # noqa: E402

BOARD_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
TRAIN_START = "2024-07-17"
TRAIN_END = "2025-12-31"
OOS_START = "2026-01-05"
OOS_END = "2026-11-02"
PURGE_DAYS = 5
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_CHAN_STRUCTURE_FACTORS_PREREGISTRATION_20261129.md"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_chan_structure_factors.json"

CHAN_FACTORS: tuple[tuple[str, int, str], ...] = (
    ("z_pen_net_dir_20", +1, "(up_pens-down_pens)/pens, confirmed in last 20 bars"),
    ("z_swing_slope_atr", +1, "(end_price[-1]-start_price[-5]) / (bar span) / ATR14"),
    ("z_zs_pos", +1, "clip((close-ZD)/(ZG-ZD), -1, 2) of latest pivot"),
    ("z_zs_width", -1, "(ZG-ZD)/close of latest pivot"),
    ("z_zs_break_up", +1, "min(3, (close/ZG-1)/(ATR/close)) if breakout <=10d"),
    ("z_third_buy", +1, "1 - age/20 after pivot breakout with pullback low > ZG"),
    ("z_div_bottom", +1, "lower low x smaller MACD negative area (bottom divergence)"),
    ("z_div_top", -1, "higher high x smaller MACD positive area (top divergence)"),
    ("w_fib_retrace", +1, "1-|r-0.5|/0.3 for pullback retrace r in [0.2,0.8]"),
    ("z_yyy_score", +1, "one-yang-three-yin: satisfied condition ratio (6 groups)"),
    ("z_shrink_pullback", +1, "shrink pullback: satisfied condition ratio (4 groups)"),
)
KEYS = tuple(f[0] for f in CHAN_FACTORS)
DIR = {k: d for k, d, _ in CHAN_FACTORS}
FORMULA = {k: f for k, _, f in CHAN_FACTORS}
BI_MIN_BARS = 4
ZS_MAX_AGE = 30
BREAK_MAX_AGE = 10
THIRD_BUY_WINDOW = 20
DIV_MAX_AGE = 20


def _arr(entry: dict, key: str) -> np.ndarray:
    return pd.to_numeric(pd.Series(entry.get(key) or [], dtype="object"), errors="coerce").to_numpy(dtype=float)


def _fractals(h: np.ndarray, l: np.ndarray) -> list[tuple[int, str, float]]:
    """3 根严格分型；返回按时间排序的 (idx, 'top'|'bot', price)。"""
    n = len(h)
    events: list[tuple[int, str, float]] = []
    for i in range(1, n - 1):
        hi, lo = h[i], l[i]
        if not (np.isfinite(hi) and np.isfinite(lo)):
            continue
        prev_h, next_h = h[i - 1], h[i + 1]
        prev_l, next_l = l[i - 1], l[i + 1]
        if not all(np.isfinite(v) for v in (prev_h, next_h, prev_l, next_l)):
            continue
        if hi > prev_h and hi > next_h and lo > min(prev_l, next_l):
            events.append((i, "top", float(hi)))
        elif lo < prev_l and lo < next_l and hi < max(prev_h, next_h):
            events.append((i, "bot", float(lo)))
    return events


def _pens(h: np.ndarray, l: np.ndarray) -> list[dict[str, Any]]:
    """简化笔：交替分型，同型取更极端，异型间距 >= BI_MIN_BARS。"""
    events = _fractals(h, l)
    pens: list[dict[str, Any]] = []
    last: Optional[tuple[int, str, float]] = None
    for idx, kind, price in events:
        if last is None:
            last = (idx, kind, price)
            continue
        last_idx, last_kind, last_price = last
        if kind == last_kind:
            if (kind == "top" and price > last_price) or (kind == "bot" and price < last_price):
                last = (idx, kind, price)
            continue
        if idx - last_idx < BI_MIN_BARS:
            continue
        window_hi = np.nanmax(h[last_idx:idx + 1])
        window_lo = np.nanmin(l[last_idx:idx + 1])
        pens.append(
            {
                "start_idx": last_idx,
                "end_idx": idx,
                "start_price": last_price,
                "end_price": price,
                "dir": 1 if kind == "top" else -1,
                "confirmed": idx + 1,
                "hi": float(window_hi),
                "lo": float(window_lo),
            }
        )
        last = (idx, kind, price)
    return pens


def _zhongshus(pens: list[dict[str, Any]]) -> list[dict[str, float]]:
    """连续 3 笔区间重叠 → 中枢；ZG=min(hi), ZD=max(lo)。"""
    out: list[dict[str, float]] = []
    for k in range(2, len(pens)):
        trio = pens[k - 2:k + 1]
        zg = min(p["hi"] for p in trio)
        zd = max(p["lo"] for p in trio)
        if zg > zd:
            out.append({"formed": float(pens[k]["confirmed"]), "zg": float(zg), "zd": float(zd)})
    return out


def _pen_area(hist: np.ndarray, pen: dict[str, Any], sign: int) -> float:
    """笔区间内 MACD 柱面积；sign=+1 取正面积，-1 取负面积（正值）。"""
    seg = hist[pen["start_idx"]:pen["end_idx"] + 1]
    seg = seg[np.isfinite(seg)]
    if seg.size == 0:
        return 0.0
    if sign > 0:
        return float(np.sum(np.clip(seg, 0.0, None)))
    return float(np.sum(np.clip(-seg, 0.0, None)))


def compute_chan_factors(entry: dict) -> dict[str, np.ndarray]:
    c = _arr(entry, "close")
    h = _arr(entry, "high")
    l = _arr(entry, "low")
    o = _arr(entry, "open")
    v = _arr(entry, "volume")
    n = len(c)
    out = {key: np.full(n, np.nan, dtype=float) for key in KEYS}
    if n < 30 or not (len(h) == len(l) == len(o) == len(v) == n):
        return out

    prev_c = np.roll(c, 1)
    prev_c[0] = np.nan
    tr = np.nanmax(np.vstack([h - l, np.abs(h - prev_c), np.abs(l - prev_c)]), axis=0)
    atr = pd.Series(tr).ewm(alpha=1.0 / 14.0, adjust=False, min_periods=14).mean().to_numpy(dtype=float)

    ema12 = pd.Series(c).ewm(span=12, adjust=False).mean()
    ema26 = pd.Series(c).ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    hist = (dif - dea).to_numpy(dtype=float)

    pens = _pens(h, l)
    zss = _zhongshus(pens)

    # ── 中枢相关：逐中枢写窗口，后形成者覆盖前者 ──────────────────────
    for zs in zss:
        f = int(zs["formed"])
        if f >= n:
            continue
        zg, zd = zs["zg"], zs["zd"]
        width = zg - zd
        hi = min(n - 1, f + ZS_MAX_AGE)
        bars = np.arange(f, hi + 1)
        with np.errstate(invalid="ignore", divide="ignore"):
            out["z_zs_pos"][bars] = np.clip((c[bars] - zd) / width, -1.0, 2.0)
            out["z_zs_width"][bars] = width / c[bars]
        out["z_zs_break_up"][bars] = 0.0
        out["z_third_buy"][bars] = 0.0
        brk = np.flatnonzero(np.isfinite(c) & (c > zg))
        brk = brk[(brk >= f) & (brk <= hi)]
        if brk.size == 0:
            continue
        t0 = int(brk[0])
        if t0 - f <= BREAK_MAX_AGE:
            with np.errstate(invalid="ignore", divide="ignore"):
                atr_pct = atr / c
                lift = (c / zg - 1.0) / atr_pct
            end = min(n - 1, t0 + BREAK_MAX_AGE)
            seg = np.arange(t0, end + 1)
            out["z_zs_break_up"][seg] = np.clip(lift[seg], 0.0, 3.0)
            after = np.arange(t0 + 1, min(n - 1, t0 + THIRD_BUY_WINDOW) + 1)
            if after.size:
                holds = np.isfinite(l[after]) & (l[after] > zg)
                run = np.cumprod(holds.astype(int)).astype(bool)
                tb_bars = after[run]
                if tb_bars.size:
                    out["z_third_buy"][tb_bars] = 1.0 - (tb_bars - t0) / float(THIRD_BUY_WINDOW)

    # ── 笔相关（逐 bar 用已确认笔） ───────────────────────────────────
    pen_ptr = 0
    for j in range(n):
        while pen_ptr < len(pens) and pens[pen_ptr]["confirmed"] <= j:
            pen_ptr += 1
        if pen_ptr == 0:
            continue
        seen = pens[max(0, pen_ptr - 40):pen_ptr]
        recent = [p for p in seen if p["end_idx"] >= j - 20]
        if recent:
            ups = sum(1 for p in recent if p["dir"] > 0)
            out["z_pen_net_dir_20"][j] = (2.0 * ups - len(recent)) / float(len(recent))
        if pen_ptr >= 5:
            tail = pens[pen_ptr - 5:pen_ptr]
            span = tail[-1]["end_idx"] - tail[0]["start_idx"]
            a = atr[j]
            if span > 0 and np.isfinite(a) and a > 0:
                slope = (tail[-1]["end_price"] - tail[0]["start_price"]) / float(span)
                out["z_swing_slope_atr"][j] = slope / a
        if pen_ptr >= 2:
            p1 = pens[pen_ptr - 1]
            if j - p1["confirmed"] <= DIV_MAX_AGE:
                bottoms = [p for p in pens[max(0, pen_ptr - 12):pen_ptr] if p["dir"] < 0]
                if len(bottoms) >= 2:
                    cur, prev = bottoms[-1], bottoms[-2]
                    if j - cur["end_idx"] <= DIV_MAX_AGE:
                        a_cur = _pen_area(hist, cur, -1)
                        a_prev = _pen_area(hist, prev, -1)
                        if cur["end_price"] < prev["end_price"] and a_cur < a_prev and a_prev > 0:
                            aj = atr[j]
                            if np.isfinite(aj) and aj > 0:
                                out["z_div_bottom"][j] = min(
                                    2.0, (prev["end_price"] - cur["end_price"]) / aj
                                ) * min(2.0, (a_prev - a_cur) / a_prev)
                        else:
                            out["z_div_bottom"][j] = 0.0
                tops = [p for p in pens[max(0, pen_ptr - 12):pen_ptr] if p["dir"] > 0]
                if len(tops) >= 2:
                    cur, prev = tops[-1], tops[-2]
                    if j - cur["end_idx"] <= DIV_MAX_AGE:
                        a_cur = _pen_area(hist, cur, +1)
                        a_prev = _pen_area(hist, prev, +1)
                        if cur["end_price"] > prev["end_price"] and a_cur < a_prev and a_prev > 0:
                            aj = atr[j]
                            if np.isfinite(aj) and aj > 0:
                                out["z_div_top"][j] = min(
                                    2.0, (cur["end_price"] - prev["end_price"]) / aj
                                ) * min(2.0, (a_prev - a_cur) / a_prev)
                        else:
                            out["z_div_top"][j] = 0.0
            if pen_ptr >= 2 and j - p1["confirmed"] <= 10:
                p0 = pens[pen_ptr - 2]
                if p0["dir"] > 0 and p1["dir"] < 0:
                    leg = p0["end_price"] - p0["start_price"]
                    if leg > 0 and np.isfinite(c[j]):
                        r = (p0["end_price"] - c[j]) / leg
                        if 0.2 <= r <= 0.8:
                            out["w_fib_retrace"][j] = max(0.0, 1.0 - abs(r - 0.5) / 0.3)
                        else:
                            out["w_fib_retrace"][j] = 0.0

    # ── 一阳夹三阴（6 组条件比例） ─────────────────────────────────────
    vol = pd.Series(v)
    vol5_prev = vol.shift(1).rolling(5).mean().to_numpy(dtype=float)
    for j in range(10, n):
        base = j - 4
        if not all(np.isfinite(x) for x in (c[base], o[base], v[j - 1])):
            continue
        conds: list[bool] = []
        conds.append(bool(c[base] > o[base] and o[base] > 0 and c[base] / o[base] - 1.0 >= 0.02))
        trio = range(j - 3, j)
        conds.append(all(c[t] <= o[t] * 1.002 for t in trio))
        conds.append(all(l[t] >= o[base] for t in trio))
        conds.append(all(o[base] <= c[t] <= c[base] for t in trio))
        vref = vol5_prev[j]
        conds.append(bool(np.isfinite(vref) and vref > 0 and all(v[t] < 0.8 * vref for t in trio)))
        conds.append(bool(c[j - 1] > c[base]))
        out["z_yyy_score"][j] = sum(1 for x in conds if x) / 6.0

    # ── 缩量回踩（4 组条件比例） ───────────────────────────────────────
    cs = pd.Series(c)
    ma5 = cs.rolling(5).mean().to_numpy(dtype=float)
    ma10 = cs.rolling(10).mean().to_numpy(dtype=float)
    ma20 = cs.rolling(20).mean().to_numpy(dtype=float)
    for j in range(20, n):
        if not all(np.isfinite(x) for x in (ma5[j], ma10[j], ma20[j], c[j])):
            continue
        conds = [
            ma5[j] > ma10[j] > ma20[j],
            c[j] >= ma20[j],
            ma5[j] > 0 and abs(c[j] / ma5[j] - 1.0) <= 0.02,
            np.isfinite(vol5_prev[j]) and vol5_prev[j] > 0 and v[j] < 0.7 * vol5_prev[j],
        ]
        out["z_shrink_pullback"][j] = sum(1 for x in conds if x) / 4.0

    return out


def _rank_daily(raw: np.ndarray, dates: np.ndarray, direction: int) -> np.ndarray:
    pct = pd.Series(raw).groupby(dates).rank(pct=True, method="average").to_numpy(dtype=float)
    if direction < 0:
        pct = 1.0 - pct
    return pct


def _daily_precision(score: np.ndarray, days: list[dict[str, Any]], codes: np.ndarray) -> dict[str, float]:
    out: dict[str, float] = {}
    for day in days:
        if len(day["rows"]) < K:
            continue
        top = _top_rows(score, day, codes)
        hit = sum(1 for i in top.tolist() if int(i) in day["y_set"])
        out[str(day["date"])] = hit / float(K)
    return out


def _split_mean(values: dict[str, float], split: str) -> Optional[float]:
    if split == "train":
        vals = [v for d, v in values.items() if d <= TRAIN_END]
    elif split == "oos":
        vals = [v for d, v in values.items() if d >= OOS_START]
    else:
        vals = list(values.values())
    return float(mean(vals)) if vals else None


def _rank_ic(score: np.ndarray, days: list[dict[str, Any]], u: np.ndarray) -> Optional[float]:
    vals: list[float] = []
    for day in days:
        rows = day["rows"]
        y = u[rows]
        s = score[rows]
        ok = np.isfinite(y) & np.isfinite(s)
        if int(ok.sum()) < 10:
            continue
        if np.std(s[ok]) == 0 or np.std(y[ok]) == 0:
            continue
        rho = float(spearmanr(s[ok], y[ok]).correlation)
        if np.isfinite(rho):
            vals.append(rho)
    return float(mean(vals)) if vals else None


def _delta_vs(base: dict[str, float], other: dict[str, float]) -> dict[str, Any]:
    diff = {
        d: other[d] - base[d]
        for d in other
        if d in base and d >= OOS_START
    }
    st = block_bootstrap_stats({d: [v] for d, v in diff.items()}, block_len=5, n_bootstrap=2000, seed=42)
    return {
        "delta_pp": 100.0 * st["mean"] if st["n_days"] else None,
        "ci95_pp": [100.0 * v if v is not None else None for v in st["ci95"]],
        "p_gt0": st["p_gt0"],
        "n_oos_days": st["n_days"],
    }


def _pass(rec: dict[str, Any]) -> bool:
    ci = rec.get("ci95_pp") or [None, None]
    return bool(
        rec.get("delta_pp") is not None
        and rec["delta_pp"] > 0
        and ci[0] is not None
        and ci[0] > 0
        and rec.get("q_bh") is not None
        and rec["q_bh"] < 0.10
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 chan/structure factors (offline)")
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
        factor_arrays[code] = compute_chan_factors(entry)
        if pos % 100 == 0 or pos == len(payload):
            print(f"  chan factors {pos}/{len(payload)}", flush=True)

    raw = np.full((len(dates), len(KEYS)), np.nan, dtype=float)
    for i, (d, c) in enumerate(zip(dates, codes)):
        j = indices.get(c, {}).get(d)
        if j is None:
            continue
        arrs = factor_arrays.get(c)
        if arrs is None:
            continue
        for fi, key in enumerate(KEYS):
            a = arrs.get(key)
            if a is not None and j < len(a):
                val = float(a[j])
                if np.isfinite(val):
                    raw[i, fi] = val
    print("chan raw aligned", flush=True)

    pct = np.full_like(raw, np.nan)
    for fi, key in enumerate(KEYS):
        pct[:, fi] = _rank_daily(raw[:, fi], dates, DIR[key])
    pct = np.where(np.isfinite(pct), pct, 0.5)
    print("chan daily pct done", flush=True)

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

    # ── 冗余诊断：训练段日截面 Spearman vs 现有 47 因子 ────────────────
    print("correlation vs existing 47 ...", flush=True)
    p_exist = x
    acc = np.zeros((len(KEYS), len(WEIGHTED_KEYS)), dtype=float)
    cnt = np.zeros_like(acc)
    for day in fit_days:
        rows = day["rows"]
        if len(rows) < 10:
            continue
        mat = np.column_stack([p_exist[rows], pct[rows]])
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

    # ── 家族 B：预注册组合 + 两种混合 ─────────────────────────────────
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

    def _register(name: str, key_list: Optional[list[str]], score: np.ndarray) -> None:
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
        _register("chan_composite", list(eligible), comp)
        blend = 0.5 * ma_score + 0.5 * comp
        _register("blend_ma_comp", ["c_ma60_bias", *eligible], blend)
        print(f"eligible={eligible}", flush=True)
    else:
        print("no eligible chan factors (train coverage/IC gate)", flush=True)

    all_new = _score_of(list(KEYS))
    blend_all = 0.5 * ma_score + 0.5 * all_new
    _register("blend_ma_all", ["c_ma60_bias", *KEYS], blend_all)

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

    print("\n=== Chan/structure factors: single (family A) ===")
    print(f"{'factor':22s} {'cov':>5s} {'trainIC':>8s} {'train%':>7s} {'oos%':>7s} "
          f"{'d_pp':>7s} {'ci_lo':>7s} {'q':>6s} {'max|rho|':>8s}")
    for key in KEYS:
        r = factors[key]
        ci = r["ci95_pp"]
        print(
            f"{key:22s} {r['coverage']['train']:5.2f} "
            f"{_fmt(r['train_rank_ic_vs_u5'], 3):>8s} {_fmt(_pctv(r['train_precision30']), 2):>7s} "
            f"{_fmt(_pctv(r['oos_precision30']), 2):>7s} {_fmt(r['delta_pp'], 2):>7s} "
            f"{_fmt(ci[0], 2):>7s} {_fmt(r['q_bh'], 3):>6s} "
            f"{r['corr_max_abs_vs_47']['max_abs']:8.2f}"
        )
    print("\n=== Family B: pre-registered combos ===")
    for c in comp_parts:
        ci = c["ci95_pp"]
        print(
            f"{c['name']:16s} oos={_fmt(_pctv(c['oos_precision30']), 2):>6s}% "
            f"d={_fmt(c['delta_pp'], 2):>6s}pp ci_lo={_fmt(ci[0], 2):>6s} "
            f"q={_fmt(c['q_bh'], 3):>5s} pass={c['pass']}"
        )
    print(f"\nma60 oos={100.0 * ma_oos:.4f}% (199d)")
    return 0


def _pctv(value: Optional[float]) -> Optional[float]:
    return None if value is None else 100.0 * value


def _fmt(value: Optional[float], ndigits: int = 2) -> str:
    if value is None or not np.isfinite(value):
        return "-"
    return f"{float(value):.{ndigits}f}"


if __name__ == "__main__":
    raise SystemExit(main())
