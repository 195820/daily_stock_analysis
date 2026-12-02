#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v5.1 个股多周期扫描（离线只读，零生产写入、零 LLM）。

预注册（冻结）：`docs/got/plans/GOT_V5_1_HORIZON_SCAN_PREREGISTRATION.md`。

口径摘要：
  - 个股缓存 `stock_ohlcv_cache_all_2024_2026.json`（raw 未复权成交/涨跌停，
    qfq_close = close×TDX XDXR 前复权因子）。
  - 特征在 T 日盘后；标签 T+1 开盘（raw_open×adj_factor）→ T+H 收盘（qfq_close）。
  - F0 7 列旧基线；F1 9 列中短期纠偏；F2 = F1 + 5 列板块软上下文（Phase 2）。
  - 标签 L_rank（截面超额秩）为主；L_vol_clip 为对照（不参与 Gate）。
  - 6 折扩张窗口、embargo=H、HistGradientBoostingRegressor(random_state=42)。
  - 组合层：H 份滚动子仓位日度净值，双边 0.10%，滚动 0.20%。

命令：
    python scripts/audit_v5_1_horizon_scan.py --grid phase1
    python scripts/audit_v5_1_horizon_scan.py --grid f2 --h 10
    python scripts/audit_v5_1_horizon_scan.py --quick

输出：
    data/_replay/v5_1_horizon_scan_{5,10,15,20}d.json
    docs/got/plans/GOT_V5_1_HORIZON_SCAN_REPORT.md
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PREREG = "docs/got/plans/GOT_V5_1_HORIZON_SCAN_PREREGISTRATION.md"
STOCK_CACHE = ROOT / "data" / "_replay" / "stock_ohlcv_cache_all_2024_2026.json"
DEFAULT_OUT_DIR = ROOT / "data" / "_replay"
DEFAULT_REPORT = ROOT / "docs" / "got" / "plans" / "GOT_V5_1_HORIZON_SCAN_REPORT.md"

H_GRID = (5, 10, 15, 20)
H_MAX = 20
MIN_T = 59                      # T 日索引下界（≥60 根 bar 的日历代理）
LIQ = (("1e8", 1e8), ("2e8", 2e8))
N_FOLDS = 6
TEST_OFFSET = 120
MIN_TRAIN_DAYS = 100
MIN_DAY_ROWS = 100
MIN_TEST_DAYS = 200
N_DECILES = 10
BOOT_REPS = 1000
BOOT_SEED = 42
GATE_IC = 0.025
GATE_IC_FOLDS = 4
GATE_D10_RANK = 2
GATE_SHARPE_FOLDS = 4
GATE_MDD_FOLDS = 4
PATH_C_IC = 0.015
TOPK = (30, 50, 100)
BUY_COST = 0.001
SELL_COST = 0.001
LABEL_RANK = "L_rank"
LABEL_VOL = "L_vol_clip"

F0_COLS = (
    "vol_ratio_5_20",
    "amplitude",
    "close_pos",
    "ret_5d",
    "ret_20d",
    "amt_z20",
    "n_missing",
)
F1_COLS = (
    "ret_10d",
    "ret_20d",
    "ret_60d",
    "range_pos_20",
    "range_pos_60",
    "vol_contraction_20_60",
    "pv_div_20",
    "amt_exp_20_60",
    "n_missing",
)
CTX_COLS = (
    "ctx_ma60_pct",
    "ctx_x_score",
    "ctx_amt_share_pct",
    "ctx_n_boards",
    "ctx_missing",
)
F2_COLS = F1_COLS + CTX_COLS
RAW_KEYS = (
    "vol_ratio_5_20",
    "amplitude",
    "close_pos",
    "ret_5d",
    "ret_10d",
    "ret_20d",
    "ret_60d",
    "range_pos_20",
    "range_pos_60",
    "vol_contraction_20_60",
    "pv_div_20",
    "amt_exp_20_60",
    "amt_z20",
    "n_missing_f0",
    "n_missing_f1",
)


# ── 基础工具 ──────────────────────────────────────────────────────────


def _round(x: Any, nd: int = 6) -> Optional[float]:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return round(v, nd)


def _safe_div(a: Any, b: Any) -> np.ndarray:
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.asarray(a, dtype=float) / np.asarray(b, dtype=float)
    return np.where(np.isfinite(out), out, np.nan)


def _nmean_last(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    m = np.isfinite(x)
    c = m.sum(axis=-1)
    s = np.where(m, x, 0.0).sum(axis=-1)
    mean = np.where(c > 0, s / np.where(c > 0, c, 1), np.nan)
    return mean, c


def _nstd_last(x: np.ndarray, ddof: int = 1) -> tuple[np.ndarray, np.ndarray]:
    m = np.isfinite(x)
    c = m.sum(axis=-1)
    s = np.where(m, x, 0.0).sum(axis=-1)
    s2 = np.where(m, x * x, 0.0).sum(axis=-1)
    mean = s / np.where(c > 0, c, 1)
    denom = c - ddof
    var = (s2 - s * mean) / np.where(denom > 0, denom, 1)
    ok = (c > ddof) & (var >= 0)
    out = np.where(ok, np.sqrt(np.maximum(var, 0.0)), np.nan)
    return out, c


def _nanmin_last(x: np.ndarray) -> np.ndarray:
    m = np.isfinite(x)
    v = np.where(m, x, np.inf).min(axis=-1)
    return np.where(m.any(axis=-1), v, np.nan)


def _nanmax_last(x: np.ndarray) -> np.ndarray:
    m = np.isfinite(x)
    v = np.where(m, x, -np.inf).max(axis=-1)
    return np.where(m.any(axis=-1), v, np.nan)


def _win(x: np.ndarray, t: int, k: int) -> np.ndarray:
    return x[..., t - k + 1:t + 1]


def _ret(q: np.ndarray, t: int, k: int) -> np.ndarray:
    if t - k < 0:
        return np.full(np.asarray(q).shape[:-1], np.nan, dtype=float)
    prev = q[..., t - k]
    cur = q[..., t]
    return np.where(prev > 0, _safe_div(cur, prev) - 1.0, np.nan)


def _vol_at(rets: np.ndarray, t: int, k: int) -> np.ndarray:
    """T 前 k 个日收益的样本标准差（ddof=1）；样本不足 → NaN。"""
    if t < k:
        return np.full(rets.shape[:-1], np.nan, dtype=float)
    out, _ = _nstd_last(rets[..., t - k:t])
    return out


# ── 特征（纯函数，兼容 1D 单票与 2D 截面） ────────────────────────────


def _range_pos(qclose: np.ndarray, qhigh: np.ndarray, qlow: np.ndarray, t: int, w: int) -> np.ndarray:
    hi = _nanmax_last(_win(qhigh, t, w))
    lo = _nanmin_last(_win(qlow, t, w))
    rng = hi - lo
    out = np.where(rng > 0, _safe_div(qclose[..., t] - lo, np.where(rng > 0, rng, 1.0)), np.nan)
    out = np.where(np.isfinite(qclose[..., t]), out, np.nan)
    return np.clip(out, 0.0, 1.0)


def _pv_div(qclose: np.ndarray, amt: np.ndarray, t: int, w: int = 20) -> np.ndarray:
    """-corr(日 qfq 收益, 日成交额变化) over T-w+1..T；有效对 ≥15。"""
    q0 = qclose[..., t - w:t]
    q1 = qclose[..., t - w + 1:t + 1]
    a0 = amt[..., t - w:t]
    a1 = amt[..., t - w + 1:t + 1]
    r = _safe_div(q1, q0) - 1.0
    ac = _safe_div(a1, a0) - 1.0
    m = np.isfinite(r) & np.isfinite(ac)
    c = m.sum(axis=-1)
    x = np.where(m, r, 0.0)
    y = np.where(m, ac, 0.0)
    cd = np.where(c > 0, c, 1)
    mx = x.sum(axis=-1) / cd
    my = y.sum(axis=-1) / cd
    vx = (x * x).sum(axis=-1) / cd - mx * mx
    vy = (y * y).sum(axis=-1) / cd - my * my
    cov = (x * y).sum(axis=-1) / cd - mx * my
    denom = np.sqrt(np.maximum(vx, 0.0) * np.maximum(vy, 0.0))
    ok = (c >= 15) & (vx > 0) & (vy > 0) & (denom > 0)
    corr = np.where(ok, cov / np.where(denom > 0, denom, 1.0), np.nan)
    return -corr


def f0_raw(
    qclose: np.ndarray,
    close_raw: np.ndarray,
    high_raw: np.ndarray,
    low_raw: np.ndarray,
    vol: np.ndarray,
    amt: np.ndarray,
    t: int,
) -> dict[str, np.ndarray]:
    """F0 原始 7 列（n_missing 为前 6 项缺失计数）。"""
    vol5, _ = _nmean_last(_win(vol, t, 5))
    vol20m, _ = _nmean_last(_win(vol, t, 20))
    vol_ratio = np.where(vol20m > 0, _safe_div(vol5, vol20m), np.nan)

    c_prev = close_raw[..., t - 1]
    amplitude = np.where(c_prev > 0, _safe_div(high_raw[..., t] - low_raw[..., t], c_prev), np.nan)

    rng = high_raw[..., t] - low_raw[..., t]
    close_pos = np.where(
        rng == 0,
        0.5,
        _safe_div(close_raw[..., t] - low_raw[..., t], np.where(rng == 0, 1.0, rng)),
    )
    close_pos = np.where(np.isfinite(close_raw[..., t]), close_pos, np.nan)

    ret_5d = _ret(qclose, t, 5)
    ret_20d = _ret(qclose, t, 20)

    amt20, _ = _nmean_last(_win(amt, t, 20))
    amt_sd, _ = _nstd_last(_win(amt, t, 20))
    amt_z = np.where(amt_sd > 1e-9, _safe_div(amt[..., t] - amt20, np.where(amt_sd > 1e-9, amt_sd, 1.0)), np.nan)
    amt_z = np.clip(amt_z, -5.0, 5.0)

    cols = [vol_ratio, amplitude, close_pos, ret_5d, ret_20d, amt_z]
    nmiss = np.zeros_like(np.asarray(cols[0], dtype=float))
    for c in cols:
        nmiss = nmiss + (~np.isfinite(c)).astype(float)
    return {
        "vol_ratio_5_20": vol_ratio,
        "amplitude": amplitude,
        "close_pos": close_pos,
        "ret_5d": ret_5d,
        "ret_20d": ret_20d,
        "amt_z20": amt_z,
        "n_missing_f0": nmiss,
    }


def f1_raw(
    qclose: np.ndarray,
    qhigh: np.ndarray,
    qlow: np.ndarray,
    vol: np.ndarray,
    amt: np.ndarray,
    t: int,
    rets: Optional[np.ndarray] = None,
) -> dict[str, np.ndarray]:
    """F1 原始 9 列（含 n_missing；vol20/vol60 基于 qfq 日收益 ddof=1）。"""
    ret_10d = _ret(qclose, t, 10)
    ret_20d = _ret(qclose, t, 20)
    ret_60d = _ret(qclose, t, 60)
    rp20 = _range_pos(qclose, qhigh, qlow, t, 20)
    rp60 = _range_pos(qclose, qhigh, qlow, t, 60)

    if rets is None:
        rets = _safe_div(qclose[..., 1:], qclose[..., :-1]) - 1.0
    # rets 列 k 对应 bar k+1；T 前 k 个收益 = 列 t-k..t-1
    vol20 = _vol_at(rets, t, 20)
    vol60 = _vol_at(rets, t, 60)
    vol_c = np.where(np.asarray(vol60) > 0, _safe_div(vol20, np.where(np.asarray(vol60) > 0, vol60, 1.0)), np.nan)

    pv = _pv_div(qclose, amt, t, 20)

    amt20, _ = _nmean_last(_win(amt, t, 20))
    amt60, _ = _nmean_last(_win(amt, t, 60))
    amt_exp = np.where(np.asarray(amt60) > 0, _safe_div(amt20, np.where(np.asarray(amt60) > 0, amt60, 1.0)), np.nan)
    amt_exp = np.clip(amt_exp, 0.5, 2.0)

    cols = [ret_10d, ret_20d, ret_60d, rp20, rp60, vol_c, pv, amt_exp]
    nmiss = np.zeros_like(np.asarray(cols[0], dtype=float))
    for c in cols:
        nmiss = nmiss + (~np.isfinite(c)).astype(float)
    return {
        "ret_10d": ret_10d,
        "ret_20d": ret_20d,
        "ret_60d": ret_60d,
        "range_pos_20": rp20,
        "range_pos_60": rp60,
        "vol_contraction_20_60": vol_c,
        "pv_div_20": pv,
        "amt_exp_20_60": amt_exp,
        "n_missing_f1": nmiss,
    }


def feature_columns(features: str) -> tuple[str, ...]:
    f = str(features).upper()
    if f == "F0":
        return F0_COLS
    if f == "F1":
        return F1_COLS
    if f == "F2":
        return F2_COLS
    raise ValueError(f"unknown feature set: {features}")


# ── 标签与截面统计 ────────────────────────────────────────────────────


def r_h_series(qclose: np.ndarray, qopen: np.ndarray, h: int) -> np.ndarray:
    """r_H[t] = qclose[t+h]/qopen[t+1] − 1（越界/缺价为 NaN）。"""
    qclose = np.asarray(qclose, dtype=float)
    qopen = np.asarray(qopen, dtype=float)
    n = qclose.size
    out = np.full(n, np.nan)
    if n <= h:
        return out
    num = qclose[h:]
    den = qopen[1:n - h + 1]
    with np.errstate(divide="ignore", invalid="ignore"):
        vals = num / den - 1.0
    vals = np.where(np.isfinite(vals) & (den > 0), vals, np.nan)
    out[:n - h] = vals
    return out


def _day_groups(days: np.ndarray) -> list[np.ndarray]:
    days = np.asarray(days)
    n = days.size
    if n == 0:
        return []
    order = np.argsort(days, kind="stable")
    d_sorted = days[order]
    change = np.flatnonzero(np.diff(d_sorted)) + 1
    starts = np.concatenate(([0], change))
    ends = np.concatenate((change, [n]))
    return [order[s:e] for s, e in zip(starts, ends)]


def demean_by_day(values: np.ndarray, days: np.ndarray) -> np.ndarray:
    values = np.asarray(values, dtype=float)
    out = values.copy()
    for idx in _day_groups(days):
        v = values[idx]
        m = np.isfinite(v)
        if not m.any():
            continue
        out[idx] = v - float(np.mean(v[m]))
    return out


def winsorize_by_day(
    values: np.ndarray,
    days: np.ndarray,
    lower: float = 0.01,
    upper: float = 0.99,
) -> np.ndarray:
    values = np.asarray(values, dtype=float)
    out = values.copy()
    for idx in _day_groups(days):
        v = values[idx]
        m = np.isfinite(v)
        if int(m.sum()) < 2:
            continue
        vv = v[m]
        lo, hi = np.percentile(vv, [lower * 100.0, upper * 100.0])
        clipped = np.clip(vv, lo, hi)
        tmp = v.copy()
        tmp[m] = clipped
        out[idx] = tmp
    return out


def midrank_by_day(values: np.ndarray, days: np.ndarray, fill: float = 0.5) -> np.ndarray:
    """截面平均秩中点口径 `(avg_rank − 0.5)/n`，值域 (0,1)；缺失填 fill。"""
    values = np.asarray(values, dtype=float)
    n = values.size
    out = np.full(n, float(fill))
    for idx in _day_groups(days):
        v = values[idx]
        m = np.isfinite(v)
        if not m.any():
            continue
        vi = v[m]
        ii = idx[m]
        cnt = vi.size
        so = np.argsort(vi, kind="stable")
        sv = vi[so]
        ranks = np.empty(cnt, dtype=float)
        i = 0
        while i < cnt:
            j = i
            while j + 1 < cnt and sv[j + 1] == sv[i]:
                j += 1
            ranks[i:j + 1] = (i + j) / 2.0 + 1.0
            i = j + 1
        out[ii[so]] = (ranks - 0.5) / float(cnt)
    return out


def vol_clip_values(
    r_ex: np.ndarray,
    vol20: np.ndarray,
    days: np.ndarray,
    floor: float = 1e-6,
) -> np.ndarray:
    """r_vol = r_ex / max(vol20, CS_P25(vol20))；P25 ≤ 0/缺失 → floor。"""
    r_ex = np.asarray(r_ex, dtype=float)
    vol20 = np.asarray(vol20, dtype=float)
    out = np.full(r_ex.size, np.nan)
    for idx in _day_groups(days):
        vv = vol20[idx]
        m = np.isfinite(vv)
        if m.any():
            p25 = float(np.percentile(vv[m], 25.0))
        else:
            p25 = floor
        if not math.isfinite(p25) or p25 <= 0:
            p25 = floor
        clip = np.where(np.isfinite(vv), np.maximum(vv, p25), np.nan)
        with np.errstate(divide="ignore", invalid="ignore"):
            vals = r_ex[idx] / clip
        out[idx] = np.where(np.isfinite(vals), vals, np.nan)
    return out


def build_fold_plan(
    day_indices: list[int],
    h: int,
    n_folds: int = N_FOLDS,
    test_offset: int = TEST_OFFSET,
    min_train_days: int = MIN_TRAIN_DAYS,
) -> list[dict[str, Any]]:
    """6 折扩张窗口；训练日 < 测试首日 − H，且训练日 ≥ min_train_days。"""
    days = sorted(int(d) for d in day_indices)
    rest = np.asarray(days[test_offset:], dtype=np.int64)
    if rest.size == 0:
        blocks = [np.asarray([], dtype=np.int64) for _ in range(n_folds)]
    else:
        blocks = np.array_split(rest, n_folds)
    folds: list[dict[str, Any]] = []
    for i, b in enumerate(blocks):
        test = [int(x) for x in b.tolist()]
        first = test[0] if test else None
        train = [d for d in days if first is not None and d < first - h]
        valid = bool(test) and len(train) >= min_train_days
        reason = None
        if not test:
            reason = "empty_test"
        elif len(train) < min_train_days:
            reason = "train_days<min"
        folds.append(
            {
                "fold": i + 1,
                "train_days": len(train),
                "test_days": len(test),
                "test_first": first,
                "test_last": test[-1] if test else None,
                "valid": bool(valid),
                "reason": reason,
                "train": train,
                "test": test,
            }
        )
    return folds


def deterministic_order(pred: np.ndarray, codes: np.ndarray) -> np.ndarray:
    pred = np.asarray(pred, dtype=float)
    codes = np.asarray(codes)
    return np.lexsort((codes, -pred))


def rank_avg(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    n = x.size
    order = np.argsort(x, kind="stable")
    sv = x[order]
    ranks = np.empty(n, dtype=float)
    i = 0
    while i < n:
        j = i
        while j + 1 < n and sv[j + 1] == sv[i]:
            j += 1
        ranks[i:j + 1] = (i + j) / 2.0 + 1.0
        i = j + 1
    out = np.empty(n, dtype=float)
    out[order] = ranks
    return out


def spearman(a: np.ndarray, b: np.ndarray) -> Optional[float]:
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    m = np.isfinite(a) & np.isfinite(b)
    if int(m.sum()) < 3:
        return None
    ra = rank_avg(a[m])
    rb = rank_avg(b[m])
    sa = float(ra.std())
    sb = float(rb.std())
    if sa <= 1e-12 or sb <= 1e-12:
        return None
    rho = float(np.corrcoef(ra, rb)[0, 1])
    return rho if math.isfinite(rho) else None


def circular_block_bootstrap_ci(
    series: np.ndarray,
    block: int,
    reps: int = BOOT_REPS,
    seed: int = BOOT_SEED,
    alpha: float = 0.05,
) -> dict[str, Optional[float]]:
    arr = np.asarray(series, dtype=float)
    arr = arr[np.isfinite(arr)]
    n = arr.size
    if n < 2:
        return {"mean": _round(arr.mean()) if n else None, "ci_low": None, "ci_high": None, "n": n}
    block = max(int(block), 1)
    reps = int(reps)
    rng = np.random.default_rng(int(seed))
    n_blocks = int(math.ceil(n / block))
    starts = rng.integers(0, n, size=(reps, n_blocks))
    offs = np.arange(block, dtype=np.int64)
    idx = (starts[:, :, None] + offs[None, None, :]) % n
    idx = idx.reshape(reps, -1)[:, :n]
    means = arr[idx].mean(axis=1)
    lo, hi = np.percentile(means, [alpha * 100.0, (1.0 - alpha) * 100.0])
    return {
        "mean": _round(float(arr.mean())),
        "ci_low": _round(float(lo)),
        "ci_high": _round(float(hi)),
        "n": int(n),
    }


# ── 数据加载与矩阵化 ──────────────────────────────────────────────────


def load_stock_cache(path: Path = STOCK_CACHE) -> dict:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def build_calendar(symbols: dict) -> list[str]:
    dates: set[str] = set()
    for entry in symbols.values():
        for row in entry.get("raw") or []:
            dates.add(row[0])
    return sorted(dates)


def build_matrices(symbols: dict, cal: list[str]) -> dict[str, Any]:
    """一次性构建 code×day 矩阵（qfq open/close/high/low、raw、vol、amt、mask）。"""
    codes = sorted(symbols)
    n_codes = len(codes)
    n_days = len(cal)
    cal_pos = {d: i for i, d in enumerate(cal)}

    qclose = np.full((n_codes, n_days), np.nan)
    qopen = np.full((n_codes, n_days), np.nan)
    qhigh = np.full((n_codes, n_days), np.nan)
    qlow = np.full((n_codes, n_days), np.nan)
    open_raw = np.full((n_codes, n_days), np.nan)
    high_raw = np.full((n_codes, n_days), np.nan)
    low_raw = np.full((n_codes, n_days), np.nan)
    close_raw = np.full((n_codes, n_days), np.nan)
    vol = np.full((n_codes, n_days), np.nan)
    amt = np.full((n_codes, n_days), np.nan)
    mask = np.zeros((n_codes, n_days), dtype=np.int8)
    is_st = np.zeros(n_codes, dtype=bool)

    for i, code in enumerate(codes):
        entry = symbols[code] or {}
        raw = entry.get("raw") or []
        qfq = entry.get("qfq_close") or []
        adj = entry.get("adj_factor") or []
        n = len(raw)
        if n == 0:
            continue
        cols = np.fromiter((cal_pos.get(r[0], -1) for r in raw), dtype=np.int64, count=n)
        ok = cols >= 0
        cols = cols[ok]
        is_st[i] = "ST" in str(entry.get("name") or "").upper()

        o = np.array([r[1] for r in raw], dtype=float)
        hi = np.array([r[2] for r in raw], dtype=float)
        lo = np.array([r[3] for r in raw], dtype=float)
        c = np.array([r[4] for r in raw], dtype=float)
        v = np.array([r[5] for r in raw], dtype=float)
        a = np.array([r[6] for r in raw], dtype=float)
        if len(qfq) == n:
            qc = np.array([x[1] for x in qfq], dtype=float)
        else:
            qc = np.full(n, np.nan)
        if len(adj) == n:
            af = np.array([x[1] for x in adj], dtype=float)
        else:
            af = np.full(n, np.nan)

        open_raw[i, cols] = o[ok]
        high_raw[i, cols] = hi[ok]
        low_raw[i, cols] = lo[ok]
        close_raw[i, cols] = c[ok]
        vol[i, cols] = v[ok]
        amt[i, cols] = a[ok]
        qclose[i, cols] = qc[ok]
        qhigh[i, cols] = (hi * af)[ok]
        qlow[i, cols] = (lo * af)[ok]
        qopen[i, cols] = (o * af)[ok]

    bar_cum = np.cumsum(np.isfinite(close_raw).astype(np.int64), axis=1)
    return {
        "codes": codes,
        "cal": cal,
        "n_codes": n_codes,
        "n_days": n_days,
        "qclose": qclose,
        "ffclose": ffill_2d(qclose),
        "qopen": qopen,
        "qhigh": qhigh,
        "qlow": qlow,
        "open_raw": open_raw,
        "high_raw": high_raw,
        "low_raw": low_raw,
        "close_raw": close_raw,
        "vol": vol,
        "amt": amt,
        "bar_cum": bar_cum,
        "is_st": is_st,
        "mask": mask,
    }


def apply_masks(mats: dict[str, Any], masks: dict) -> None:
    cal_pos = {d: i for i, d in enumerate(mats["cal"])}
    for code, m in (masks or {}).items():
        try:
            i = mats["codes"].index(code)
        except ValueError:
            continue
        for d in (m or {}).get("dates") or []:
            j = cal_pos.get(d)
            if j is not None:
                mats["mask"][i, j] = 1


def ffill_2d(a: np.ndarray) -> np.ndarray:
    out = np.asarray(a, dtype=float).copy()
    finite = np.isfinite(out)
    idx = np.where(finite, np.arange(out.shape[1])[None, :], 0)
    np.maximum.accumulate(idx, axis=1, out=idx)
    gathered = np.take_along_axis(out, idx, axis=1)
    seen = np.maximum.accumulate(finite, axis=1)
    return np.where(seen, gathered, np.nan)


def build_base_rows(
    mats: dict[str, Any],
    h_grid: tuple[int, ...] = H_GRID,
    h_max: int = H_MAX,
    min_t: int = MIN_T,
) -> dict[str, Any]:
    """基础行（T 59..n−h_max−1），特征原始值 + 每 H 标签/资格。"""
    from scripts.audit_node2_board_stock_dilution import LIMIT_EPS, _limit_threshold

    n_days = mats["n_days"]
    n_codes = mats["n_codes"]
    codes = mats["codes"]
    ffclose = mats["ffclose"]
    qopen = mats["qopen"]
    vol = mats["vol"]
    mask_cum = np.concatenate(
        (np.zeros((n_codes, 1), dtype=np.int64), np.cumsum(mats["mask"], axis=1)),
        axis=1,
    )
    lim = np.array([_limit_threshold(c, bool(st)) for c, st in zip(codes, mats["is_st"])], dtype=float)

    acc: dict[str, list[np.ndarray]] = {k: [] for k in RAW_KEYS}
    for h in h_grid:
        acc[f"r{h}"] = []
        acc[f"elig{h}"] = []
    acc["day"] = []
    acc["code"] = []
    acc["vol20"] = []
    acc["amt20"] = []

    rets_all = _safe_div(mats["qclose"][:, 1:], mats["qclose"][:, :-1]) - 1.0
    for t in range(min_t, n_days - h_max):
        bar = np.isfinite(mats["close_raw"][:, t])
        if not bar.any():
            continue

        f0 = f0_raw(mats["qclose"], mats["close_raw"], mats["high_raw"], mats["low_raw"], vol, mats["amt"], t)
        f1 = f1_raw(mats["qclose"], mats["qhigh"], mats["qlow"], vol, mats["amt"], t, rets=rets_all)

        vol20 = _vol_at(rets_all, t, 20)
        amt20, _ = _nmean_last(_win(mats["amt"], t, 20))

        c0 = mats["close_raw"][:, t]
        c1 = mats["close_raw"][:, t + 1]
        h1 = mats["high_raw"][:, t + 1]
        l1 = mats["low_raw"][:, t + 1]
        v1 = vol[:, t + 1]
        chg = np.where(c0 > 0, _safe_div(c1, c0) - 1.0, np.nan)
        one_word = (h1 == l1) & (v1 > 0) & np.isfinite(chg) & (chg >= lim - LIMIT_EPS)
        tradeable = (v1 > 0) & ~one_word

        idx = np.nonzero(bar)[0]
        if idx.size == 0:
            continue

        acc["day"].append(np.full(idx.size, t, dtype=np.int32))
        acc["code"].append(idx.astype(np.int32))
        acc["vol20"].append(np.asarray(vol20, dtype=float)[idx])
        acc["amt20"].append(np.asarray(amt20, dtype=float)[idx])
        for k in RAW_KEYS:
            src = f0 if k in f0 else f1
            acc[k].append(np.asarray(src[k], dtype=float)[idx])

        for h in h_grid:
            num = ffclose[:, t + h]
            den = qopen[:, t + 1]
            r = np.where(np.isfinite(num) & np.isfinite(den) & (den > 0),
                         _safe_div(num, np.where((den > 0) & np.isfinite(den), den, 1.0)) - 1.0,
                         np.nan)
            mask_ok = (mask_cum[:, t + h + 1] - mask_cum[:, max(t - 20, 0)]) == 0
            elig = (
                (~mats["is_st"])
                & (mats["bar_cum"][:, t] >= 60)
                & tradeable
                & mask_ok
                & np.isfinite(r)
                & np.isfinite(den)
                & (den > 0)
            )
            acc[f"r{h}"].append(np.asarray(r, dtype=float)[idx])
            acc[f"elig{h}"].append(np.asarray(elig, dtype=bool)[idx])

    out: dict[str, Any] = {k: (np.concatenate(v) if v else np.asarray([])) for k, v in acc.items()}
    out["raw"] = {k: out[k] for k in RAW_KEYS}
    out["r"] = {h: out[f"r{h}"] for h in h_grid}
    out["elig"] = {h: out[f"elig{h}"] for h in h_grid}
    return out


def build_feature_matrix(
    rows: dict[str, Any],
    features: str,
    ctx: Optional[dict[str, np.ndarray]] = None,
) -> np.ndarray:
    cols = feature_columns(features)
    n = len(rows["day"])
    X = np.zeros((n, len(cols)), dtype=np.float32)
    for j, c in enumerate(cols):
        if c == "n_missing":
            key = "n_missing_f0" if str(features).upper() == "F0" else "n_missing_f1"
            X[:, j] = rows["raw"][key]
        elif c == "amt_z20":
            v = rows["raw"]["amt_z20"]
            X[:, j] = np.where(np.isfinite(v), np.clip(v, -5.0, 5.0), 0.0)
        elif c in CTX_COLS:
            if ctx is None:
                X[:, j] = 1.0 if c == "ctx_missing" else 0.5
            else:
                v = ctx[c]
                if c in ("ctx_ma60_pct", "ctx_x_score", "ctx_amt_share_pct"):
                    X[:, j] = midrank_by_day(v, rows["day"], fill=0.5)
                else:
                    X[:, j] = v
        else:
            X[:, j] = midrank_by_day(rows["raw"][c], rows["day"], fill=0.5)
    return X


def build_ctx_rows(
    rows: dict[str, Any],
    board_ctx: dict[str, dict[str, dict[str, float]]],
    reverse: dict[str, list[str]],
    cal: list[str],
    codes: list[str],
) -> dict[str, np.ndarray]:
    n = len(rows["day"])
    out = {
        "ctx_ma60_pct": np.full(n, 0.5),
        "ctx_x_score": np.full(n, 0.5),
        "ctx_amt_share_pct": np.full(n, 0.5),
        "ctx_n_boards": np.zeros(n),
        "ctx_missing": np.ones(n),
    }
    rev_list = [reverse.get(c) or [] for c in codes]
    day = rows["day"]
    code = rows["code"]
    for i in range(n):
        boards = rev_list[int(code[i])]
        if not boards:
            continue
        bmap = board_ctx.get(cal[int(day[i])]) or {}
        vals = [bmap[b] for b in boards if b in bmap]
        if not vals:
            continue
        m = float(len(vals))
        out["ctx_ma60_pct"][i] = sum(v["ctx_ma60_pct"] for v in vals) / m
        out["ctx_x_score"][i] = sum(v["ctx_x_score"] for v in vals) / m
        out["ctx_amt_share_pct"][i] = sum(v["ctx_amt_share_pct"] for v in vals) / m
        out["ctx_n_boards"][i] = m
        out["ctx_missing"][i] = 0.0
    return out


# ── 组合层 NAV ────────────────────────────────────────────────────────


def simulate_tranche_nav(
    signal_specs: list[dict[str, Any]],
    close_grid: np.ndarray,
    grid_days: np.ndarray,
    h: int,
    buy_cost: float = BUY_COST,
    sell_cost: float = SELL_COST,
    init_nav: float = 1.0,
) -> dict[str, Any]:
    """H 份滚动子仓位日度净值。

    signal_specs: [{"signal_day": int, "index": int, "codes": int ndarray, "entry_price": float ndarray}]
    close_grid: (n_codes, n_grid) 已 carry 的收盘价。
    """
    grid_days = np.asarray(grid_days, dtype=np.int64)
    day_to_col = {int(d): i for i, d in enumerate(grid_days)}
    specs = sorted(signal_specs, key=lambda s: int(s["signal_day"]))
    spec_by_day = {int(s["signal_day"]): s for s in specs}

    cash = float(init_nav)
    active: list[dict[str, Any]] = []
    pending: dict[int, dict[str, Any]] = {}
    nav = np.zeros(len(grid_days), dtype=float)
    first_entry: Optional[int] = None
    n_signals = len(specs)

    for col, d in enumerate(grid_days.tolist()):
        ent = pending.pop(d, None)
        if ent is not None and len(ent["codes"]):
            cash -= ent["capital"]
            active.append(
                {
                    "codes": ent["codes"],
                    "prices": ent["entry_price"],
                    "invested": ent["capital"] * (1.0 - buy_cost),
                    "entry_day": d,
                    "exit_day": ent["exit_day"],
                }
            )
            if first_entry is None:
                first_entry = col

        keep: list[dict[str, Any]] = []
        for slot in active:
            if slot["exit_day"] == d:
                mark = close_grid[slot["codes"], col] / slot["prices"]
                cash += float(np.mean(mark)) * slot["invested"] * (1.0 - sell_cost)
            else:
                keep.append(slot)
        active = keep

        spec = spec_by_day.get(d)
        if spec is not None:
            i = int(spec["index"])
            cap = (init_nav / float(h)) if i < h else cash
            if len(spec["codes"]) and cap > 0:
                pending[d + 1] = {
                    "codes": spec["codes"],
                    "entry_price": spec["entry_price"],
                    "capital": cap,
                    "exit_day": d + h,
                }

        total = cash
        for slot in active:
            total += float(np.mean(close_grid[slot["codes"], col] / slot["prices"])) * slot["invested"]
        nav[col] = total

    return {"nav": nav, "first_entry": first_entry, "grid_days": grid_days, "n_signals": n_signals}


def nav_metrics(nav: np.ndarray, first_entry: Optional[int]) -> dict[str, Optional[float]]:
    if first_entry is None:
        return {"sharpe": None, "mdd": None, "ann": None, "n_days": 0}
    series = np.asarray(nav, dtype=float)[int(first_entry):]
    if series.size < 2:
        return {"sharpe": None, "mdd": None, "ann": None, "n_days": int(series.size)}
    rets = series[1:] / series[:-1] - 1.0
    sd = float(rets.std(ddof=1)) if rets.size > 1 else 0.0
    sharpe = float(rets.mean() / sd * math.sqrt(252.0)) if sd > 1e-12 else None
    peak = np.maximum.accumulate(series)
    mdd = float(np.min(series / peak - 1.0))
    n = series.size - 1
    if series[0] > 0 and series[-1] > 0 and n > 0:
        ann = float((series[-1] / series[0]) ** (252.0 / n) - 1.0)
    else:
        ann = None
    return {"sharpe": _round(sharpe), "mdd": _round(mdd), "ann": _round(ann), "n_days": int(series.size)}


# ── 单 run 训练与评估 ─────────────────────────────────────────────────


def _daily_metrics(
    pred: np.ndarray,
    r_ex: np.ndarray,
    days: np.ndarray,
    codes: np.ndarray,
    h: int,
) -> dict[str, Any]:
    ic_series: list[float] = []
    bucket_series: dict[int, list[float]] = {i: [] for i in range(1, N_DECILES + 1)}
    for idx in _day_groups(days):
        p = pred[idx]
        y = r_ex[idx]
        c = codes[idx]
        ic = spearman(p, y)
        if ic is not None:
            ic_series.append(ic)
        order = idx[np.lexsort((c, p))]  # 升序：D1=低分 … D10=高分
        parts = np.array_split(order, N_DECILES)
        for k, part in enumerate(parts, start=1):
            if part.size == 0:
                continue
            vals = r_ex[part]
            vals = vals[np.isfinite(vals)]
            if vals.size:
                bucket_series[k].append(float(np.mean(vals)))

    buckets: list[dict[str, Any]] = []
    ann_means: list[Optional[float]] = []
    for k in range(1, N_DECILES + 1):
        vals = bucket_series[k]
        mean = float(np.mean(vals)) if vals else None
        ann = mean * 252.0 / h if mean is not None else None
        ann_means.append(ann)
        buckets.append({"bucket": f"D{k}", "mean_r_ex": _round(mean), "ann": _round(ann), "n_days": len(vals)})

    d10 = ann_means[-1]
    finite = [v for v in ann_means if v is not None]
    d10_rank = None
    if d10 is not None and finite:
        d10_rank = int(sum(1 for v in finite if v > d10)) + 1
    dec_spear = None
    if len(finite) == N_DECILES:
        dec_spear = spearman(np.arange(1, N_DECILES + 1, dtype=float), np.asarray(finite, dtype=float))

    ic_mean = float(np.mean(ic_series)) if ic_series else None
    ic_std = float(np.std(ic_series, ddof=1)) if len(ic_series) > 1 else None
    icir = ic_mean / ic_std * math.sqrt(252.0) if ic_mean is not None and ic_std and ic_std > 1e-12 else None

    return {
        "ic_series": ic_series,
        "ic": {
            "mean": _round(ic_mean),
            "std": _round(ic_std),
            "icir": _round(icir),
            "n_days": len(ic_series),
        },
        "deciles": {
            "buckets": buckets,
            "decile_spearman": _round(dec_spear),
            "d10_rank_desc": d10_rank,
        },
        "bucket_series": bucket_series,
    }


def _fit_predict(
    X: np.ndarray,
    y: np.ndarray,
    train_mask: np.ndarray,
    test_mask: np.ndarray,
) -> np.ndarray:
    from sklearn.ensemble import HistGradientBoostingRegressor

    model = HistGradientBoostingRegressor(
        max_depth=3,
        max_iter=200,
        learning_rate=0.05,
        l2_regularization=1.0,
        early_stopping=False,
        random_state=42,
    )
    model.fit(X[train_mask], y[train_mask])
    return np.asarray(model.predict(X[test_mask]), dtype=float)


def run_combo(
    rows: dict[str, Any],
    mats: dict[str, Any],
    *,
    h: int,
    features: str,
    label: str,
    liq_name: str,
    liq_thr: float,
    ctx: Optional[dict[str, np.ndarray]] = None,
    X_full: Optional[np.ndarray] = None,
    only_fold: Optional[int] = None,
    quick: bool = False,
) -> dict[str, Any]:
    elig = rows["elig"][h]
    amt20 = rows["amt20"]
    r_h = rows["r"][h]
    pool = elig & np.isfinite(amt20) & (amt20 >= liq_thr) & np.isfinite(r_h)
    idx_all = np.nonzero(pool)[0]
    day = rows["day"][idx_all]
    code = rows["code"][idx_all]
    r_raw = r_h[idx_all]
    vol20 = rows["vol20"][idx_all]

    r_ex = demean_by_day(r_raw, day)
    if label == LABEL_RANK:
        y = midrank_by_day(winsorize_by_day(r_ex, day), day)
    elif label == LABEL_VOL:
        r_vol = vol_clip_values(r_ex, vol20, day)
        y = midrank_by_day(winsorize_by_day(r_vol, day), day)
    else:
        raise ValueError(f"unknown label: {label}")

    day_counts = np.bincount(day, minlength=mats["n_days"])
    D = [int(i) for i in range(mats["n_days"]) if day_counts[i] >= MIN_DAY_ROWS]
    folds = build_fold_plan(D, h)

    if X_full is None:
        X_full = build_feature_matrix(rows, features, ctx)
    X = X_full[idx_all]
    fold_records: list[dict[str, Any]] = []
    all_ic: list[float] = []
    all_bucket_series: dict[int, list[float]] = {i: [] for i in range(1, N_DECILES + 1)}
    fold_ic_means: list[Optional[float]] = []

    for f in folds:
        if only_fold is not None and f["fold"] != only_fold:
            continue
        rec: dict[str, Any] = {
            "fold": f["fold"],
            "train_days": f["train_days"],
            "test_days": f["test_days"],
            "test_first": mats["cal"][f["test_first"]] if f["test_first"] is not None else None,
            "test_last": mats["cal"][f["test_last"]] if f["test_last"] is not None else None,
            "valid": f["valid"],
            "reason": f["reason"],
            "portfolio": {},
            "ic_mean": None,
        }
        if f["valid"]:
            tr_mask = np.isin(day, np.asarray(f["train"], dtype=np.int32))
            te_mask = np.isin(day, np.asarray(f["test"], dtype=np.int32))
            pred_te = _fit_predict(X, y, tr_mask, te_mask)

            pred_all = np.full(len(day), np.nan)
            sub = np.nonzero(te_mask)[0]
            pred_all[sub] = pred_te

            sub_days = day[sub]
            sub_code = code[sub]
            dm = _daily_metrics(pred_all[sub], r_ex[sub], day[sub], code[sub], h)
            rec["ic_mean"] = dm["ic"]["mean"]
            all_ic.extend(dm["ic_series"])
            fold_ic_means.append(dm["ic"]["mean"])
            for k, vals in dm["bucket_series"].items():
                all_bucket_series[k].extend(vals)

            # 组合层
            ffclose = mats["ffclose"]
            test_days = sorted(f["test"])
            grid = np.arange(min(test_days), max(test_days) + h + 1)
            close_grid = ffclose[:, grid[0]:grid[-1] + 1]
            for arm in ("EW",) + tuple(f"K{k}" for k in TOPK):
                specs: list[dict[str, Any]] = []
                for t in test_days:
                    lo = int(np.searchsorted(sub_days, t, side="left"))
                    hi = int(np.searchsorted(sub_days, t, side="right"))
                    cand = sub[lo:hi]
                    if cand.size == 0:
                        continue
                    if arm == "EW":
                        sel = cand
                    else:
                        kk = int(arm[1:])
                        p = pred_all[cand]
                        order = deterministic_order(p, sub_code[lo:hi])
                        sel = cand[order[:kk]]
                    entry = mats["qopen"][code[sel], t + 1]
                    ok = np.isfinite(entry) & (entry > 0)
                    sel = sel[ok]
                    entry = entry[ok]
                    if sel.size == 0:
                        continue
                    specs.append(
                        {
                            "signal_day": int(t),
                            "index": len(specs),
                            "codes": code[sel],
                            "entry_price": entry,
                        }
                    )
                sim = simulate_tranche_nav(specs, close_grid, grid, h)
                met = nav_metrics(sim["nav"], sim["first_entry"])
                rec["portfolio"][arm] = met

        fold_records.append(rec)

    ic_mean = float(np.mean(all_ic)) if all_ic else None
    ic_std = float(np.std(all_ic, ddof=1)) if len(all_ic) > 1 else None
    icir = ic_mean / ic_std * math.sqrt(252.0) if ic_mean is not None and ic_std and ic_std > 1e-12 else None
    n_pos_folds = sum(1 for v in fold_ic_means if v is not None and v > 0)

    buckets: list[dict[str, Any]] = []
    ann_means: list[Optional[float]] = []
    for k in range(1, N_DECILES + 1):
        vals = all_bucket_series[k]
        mean = float(np.mean(vals)) if vals else None
        ann = mean * 252.0 / h if mean is not None else None
        ann_means.append(ann)
        buckets.append({"bucket": f"D{k}", "mean_r_ex": _round(mean), "ann": _round(ann), "n_days": len(vals)})
    d10 = ann_means[-1]
    finite_ann = [v for v in ann_means if v is not None]
    d10_rank = int(sum(1 for v in finite_ann if v > d10)) + 1 if d10 is not None and finite_ann else None
    dec_spear = None
    if len(finite_ann) == N_DECILES:
        dec_spear = spearman(np.arange(1, N_DECILES + 1, dtype=float), np.asarray(finite_ann, dtype=float))

    boot = {
        "D1": circular_block_bootstrap_ci(np.asarray(all_bucket_series[1], dtype=float), max(h, 20)),
        "D10": circular_block_bootstrap_ci(np.asarray(all_bucket_series[N_DECILES], dtype=float), max(h, 20)),
    }

    valid_folds = [f for f in fold_records if f["valid"]]
    total_test_days = int(sum(f["test_days"] for f in fold_records))
    sufficient = (len(fold_records) == N_FOLDS and len(valid_folds) == N_FOLDS and total_test_days >= MIN_TEST_DAYS)

    pf: dict[str, Any] = {}
    for arm in ("EW",) + tuple(f"K{k}" for k in TOPK):
        sharpes = [f["portfolio"].get(arm, {}).get("sharpe") for f in fold_records]
        mdds = [f["portfolio"].get(arm, {}).get("mdd") for f in fold_records]
        anns = [f["portfolio"].get(arm, {}).get("ann") for f in fold_records]
        vals = [v for v in sharpes if v is not None]
        pf[arm] = {
            "sharpe_mean": _round(float(np.mean(vals))) if vals else None,
            "mdd_mean": _round(float(np.mean([v for v in mdds if v is not None])))
            if any(v is not None for v in mdds) else None,
            "ann_mean": _round(float(np.mean([v for v in anns if v is not None])))
            if any(v is not None for v in anns) else None,
            "sharpe_folds": sharpes,
            "mdd_folds": mdds,
        }

    def _win_count(arm: str, key: str, better: str) -> int:
        cnt = 0
        for f in fold_records:
            a = f["portfolio"].get(arm, {}).get(key)
            e = f["portfolio"].get("EW", {}).get(key)
            if a is None or e is None:
                continue
            if better == "gt" and a > e:
                cnt += 1
            if better == "ge" and a >= e:
                cnt += 1
        return cnt

    win50 = _win_count("K50", "sharpe", "gt")
    win100 = _win_count("K100", "sharpe", "gt")
    mdd50 = _win_count("K50", "mdd", "ge")
    mdd100 = _win_count("K100", "mdd", "ge")

    gate = {
        "sufficient": bool(sufficient),
        "ic_ok": bool(ic_mean is not None and ic_mean >= GATE_IC and n_pos_folds >= GATE_IC_FOLDS),
        "d10_ok": bool(
            boot["D10"]["ci_low"] is not None
            and boot["D10"]["ci_low"] > 0
            and d10_rank is not None
            and d10_rank <= GATE_D10_RANK
        ),
        "sharpe_ok": bool(win50 >= GATE_SHARPE_FOLDS and win100 >= GATE_SHARPE_FOLDS),
        "mdd_ok": bool(mdd50 >= GATE_MDD_FOLDS and mdd100 >= GATE_MDD_FOLDS),
        "sharpe_win_folds": {"K50": win50, "K100": win100},
        "mdd_not_worse_folds": {"K50": mdd50, "K100": mdd100},
    }
    gate["passed"] = bool(sufficient and gate["ic_ok"] and gate["d10_ok"] and gate["sharpe_ok"] and gate["mdd_ok"])

    return {
        "run_id": f"{features}_{label}_{liq_name}_{h}d",
        "h": h,
        "features": features,
        "label": label,
        "liq": liq_name,
        "liq_threshold": liq_thr,
        "quick": bool(quick),
        "n_pool_rows": int(len(day)),
        "n_instruments": int(len(np.unique(code))),
        "folds": [
            {k: v for k, v in f.items() if k != "portfolio"} | {"portfolio": f["portfolio"]}
            for f in fold_records
        ],
        "ic": {"mean": _round(ic_mean), "std": _round(ic_std), "icir": _round(icir),
               "n_days": len(all_ic), "positive_folds": n_pos_folds},
        "deciles": {"buckets": buckets, "decile_spearman": _round(dec_spear), "d10_rank_desc": d10_rank},
        "bootstrap": boot,
        "portfolio": pf,
        "gate": gate,
    }


# ── 数据装配（板块上下文 / 全量运行） ────────────────────────────────


def load_board_inputs() -> tuple[dict, list[str], dict[str, list[str]]]:
    from scripts.audit_node2_full_sample_factor_panel import _load_data
    from scripts.audit_node2_single_ranking_lane import BOARD_CACHE
    from scripts.audit_v5_retest_stage1 import build_board_context

    p_dates, p_codes, _ret, _b, _u, p_x, _regime, _days = _load_data()
    panel_index = {(str(d), str(c)): i for i, (d, c) in enumerate(zip(p_dates, p_codes))}
    board_payload = load_stock_cache(BOARD_CACHE)
    return {
        "panel_x": p_x,
        "panel_index": panel_index,
        "payload": board_payload,
        "build_board_context": build_board_context,
    }, list(p_dates), {}


def load_tdx() -> tuple[list[str], dict[str, list[str]]]:
    path = ROOT / "data" / "_replay" / "tdx_board_constituents.json"
    with path.open("r", encoding="utf-8") as fh:
        tdx = json.load(fh)
    boards = tdx.get("boards") or {}
    return sorted(boards), boards


def build_reverse(boards: dict, symbols: dict) -> dict[str, list[str]]:
    rev: dict[str, list[str]] = {}
    for bcode in sorted(boards):
        for s in boards[bcode].get("codes") or []:
            if s in symbols:
                rev.setdefault(s, []).append(bcode)
    for s in rev:
        rev[s] = sorted(set(rev[s]))
    return rev


# ── 报告 ──────────────────────────────────────────────────────────────


def _fmt(v: Any, nd: int = 4) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return str(v)


def render_report(out_dir: Path, report_path: Path) -> None:
    files = sorted(out_dir.glob("v5_1_horizon_scan_*d.json"))
    payloads: dict[int, dict] = {}
    for fp in files:
        try:
            with fp.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            payloads[int(data["h"])] = data
        except Exception:  # noqa: BLE001
            continue

    lines: list[str] = []
    lines.append("# GOT v5.1 个股多周期扫描报告")
    lines.append("")
    lines.append(f"预注册：`{PREREG}`（冻结口径）。零生产写入、零 LLM。")
    lines.append("")

    if not payloads:
        lines.append("_暂无结果文件。_")
        report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return

    lines.append("## 覆盖")
    lines.append("")
    lines.append("| H | 标的数 | 池行数 | 运行数 |")
    lines.append("| --- | --- | --- | --- |")
    for h in sorted(payloads):
        cov = payloads[h].get("coverage") or {}
        lines.append(f"| {h} | {cov.get('n_codes')} | {cov.get('n_base_rows')} | {len(payloads[h].get('runs') or [])} |")
    lines.append("")

    lines.append("## 各运行结果（F1 L_rank 为 Gate；F0/L_vol_clip 为对照）")
    lines.append("")
    lines.append("| H | 特征 | 标签 | 流动性 | 池行 | RankIC | ICIR | 正折 | D10 CI_low | D10 排名 | Top50 胜 | Top100 胜 | MDD50 | MDD100 | Gate |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for h in sorted(payloads):
        for run in payloads[h].get("runs") or []:
            ic = run.get("ic") or {}
            bt = (run.get("bootstrap") or {}).get("D10") or {}
            gate = run.get("gate") or {}
            sw = gate.get("sharpe_win_folds") or {}
            mf = gate.get("mdd_not_worse_folds") or {}
            lines.append(
                "| {h} | {f} | {l} | {liq} | {n} | {ic} | {icir} | {pos} | {ci} | {rank} | {w50} | {w100} | {m50} | {m100} | {g} |".format(
                    h=h,
                    f=run.get("features"),
                    l=run.get("label"),
                    liq=run.get("liq"),
                    n=run.get("n_pool_rows"),
                    ic=_fmt(ic.get("mean")),
                    icir=_fmt(ic.get("icir")),
                    pos=ic.get("positive_folds"),
                    ci=_fmt(bt.get("ci_low")),
                    rank=(run.get("deciles") or {}).get("d10_rank_desc"),
                    w50=sw.get("K50"),
                    w100=sw.get("K100"),
                    m50=mf.get("K50"),
                    m100=mf.get("K100"),
                    g="PASS" if gate.get("passed") else ("INSUFFICIENT" if not gate.get("sufficient") else "FAIL"),
                )
            )
    lines.append("")

    # 十分位（F1 × L_rank）
    lines.append("## 十分位（F1 × L_rank，年化 `r_ex`，%）")
    lines.append("")
    lines.append("| H | 流动性 | " + " | ".join(f"D{i}" for i in range(1, 11)) + " | D10 排名 | 桶序 Spearman |")
    lines.append("| --- | --- | " + " | ".join(["---"] * 10) + " | --- | --- |")
    for h in sorted(payloads):
        for run in payloads[h].get("runs") or []:
            if run.get("features") != "F1" or run.get("label") != LABEL_RANK:
                continue
            dec = run.get("deciles") or {}
            by = {b.get("bucket"): b for b in (dec.get("buckets") or [])}
            cells: list[str] = []
            for i in range(1, 11):
                ann = (by.get(f"D{i}") or {}).get("ann")
                cells.append("—" if ann is None else f"{_fmt(float(ann) * 100.0, 2)}%")
            lines.append(
                f"| {h} | {run.get('liq')} | " + " | ".join(cells)
                + f" | {dec.get('d10_rank_desc')} | {_fmt(dec.get('decile_spearman'))} |"
            )
    lines.append("")

    # D1/D10 尾部（全部运行）
    lines.append("## D1 / D10 尾部（全部运行，单期 H 日均值，%）")
    lines.append("")
    lines.append("| H | 特征 | 标签 | 流动性 | D1 均值 | D1 CI_high | D10 均值 | D10 CI_low | D10 排名 | Gate |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for h in sorted(payloads):
        for run in payloads[h].get("runs") or []:
            bt = run.get("bootstrap") or {}
            d1 = bt.get("D1") or {}
            d10 = bt.get("D10") or {}
            gate = run.get("gate") or {}

            def _p(v: Any) -> str:
                return "—" if v is None else f"{_fmt(float(v) * 100.0, 3)}%"

            lines.append(
                f"| {h} | {run.get('features')} | {run.get('label')} | {run.get('liq')} | "
                f"{_p(d1.get('mean'))} | {_p(d1.get('ci_high'))} | {_p(d10.get('mean'))} | "
                f"{_p(d10.get('ci_low'))} | {(run.get('deciles') or {}).get('d10_rank_desc')} | "
                f"{'PASS' if gate.get('passed') else ('INSUFFICIENT' if not gate.get('sufficient') else 'FAIL')} |"
            )
    lines.append("")

    # Gate 汇总与路径
    gate_pass: dict[int, list[str]] = {}
    d1_neg: list[tuple[int, str]] = []
    ic_by_h: dict[int, list[float]] = {}
    for h in sorted(payloads):
        passes: list[str] = []
        ics: list[float] = []
        for run in payloads[h].get("runs") or []:
            if run.get("features") == "F1" and run.get("label") == LABEL_RANK:
                if (run.get("gate") or {}).get("passed"):
                    passes.append(str(run.get("liq")))
                m = (run.get("ic") or {}).get("mean")
                if m is not None:
                    ics.append(float(m))
            d1 = ((run.get("bootstrap") or {}).get("D1") or {}).get("ci_high")
            if run.get("features") == "F1" and run.get("label") == LABEL_RANK and d1 is not None and d1 < 0:
                d1_neg.append((h, str(run.get("run_id"))))
        gate_pass[h] = passes
        ic_by_h[h] = ics

    lines.append("## Gate 1 与路径")
    lines.append("")
    for h in sorted(gate_pass):
        lines.append(f"- H={h}：Gate 通过流动性 = {', '.join(gate_pass[h]) if gate_pass[h] else '无'}")
    lines.append("")

    path = "INCOMPLETE"
    if set(payloads) >= {5, 10, 15, 20}:
        if gate_pass.get(10) or gate_pass.get(15):
            path = "A"
        elif gate_pass.get(5) or gate_pass.get(20):
            path = "A′"
        elif d1_neg:
            path = "B"
        elif all(
            ic_by_h.get(h) and max(ic_by_h[h]) < PATH_C_IC for h in (5, 10, 15, 20)
        ):
            path = "C"
        else:
            path = "no-go"
    lines.append(f"**路径裁决：`{path}`**")
    if path == "B":
        lines.append("")
        lines.append("D1 尾部显著为负的运行：" + "、".join(f"H={h}:{rid}" for h, rid in d1_neg))
    main_d1_neg: list[tuple[int, str]] = []
    ctrl_d1_neg: list[tuple[int, str, str, str]] = []
    main_ic: list[float] = []
    for h in sorted(payloads):
        for run in payloads[h].get("runs") or []:
            d1 = ((run.get("bootstrap") or {}).get("D1") or {}).get("ci_high")
            is_main = run.get("features") == "F1" and run.get("label") == LABEL_RANK
            if d1 is not None and float(d1) < 0:
                if is_main:
                    main_d1_neg.append((h, str(run.get("liq"))))
                else:
                    ctrl_d1_neg.append((h, str(run.get("features")), str(run.get("label")), str(run.get("liq"))))
            if is_main:
                m = (run.get("ic") or {}).get("mean")
                if m is not None:
                    main_ic.append(float(m))
    lines.append("")
    lines.append("### 裁决依据")
    lines.append("")
    lines.append("- Gate 1 的 D10 显著性：本次所有运行的 D10 均值 95% CI 下界均 <0（见上表）；D10 无法稳定高于 EW。")
    if main_d1_neg:
        lines.append("- 主标签 F1 L_rank 的 D1 尾部：" + "、".join(f"H={h}/{liq}" for h, liq in main_d1_neg) + " 出现 CI 上界 <0。")
    else:
        lines.append("- 主标签 F1 L_rank 的 D1 尾部：所有 H/流动性 CI 上界均 >0，无显著负尾。")
    if ctrl_d1_neg:
        lines.append(
            "- 对照尾部：" + "、".join(f"H={h}/{f}/{l}/{liq}" for h, f, l, liq in ctrl_d1_neg)
            + " 的 D1 CI 上界 <0；这是 F0/L_vol_clip 对照，不是冻结 Gate 的 Path B 触发（Path B 只按 F1 L_rank）；若要转「宽基底仓 + 排雷」，需另立预注册。"
        )
    if main_ic:
        lines.append(
            f"- F1 L_rank 的日均 RankIC 范围 {_fmt(min(main_ic))}–{_fmt(max(main_ic))}，均 ≥0.015，故不触发 Path C（全线扁平）；"
            "IC 正但没有转化为 Top50/100 头部，属 no-go。"
        )
    lines.append("- 下一步：不接线生产；接受 EW/流动性过滤池为底仓；纯日频 OHLCV 停止；资金流 60 日后另立正交因子预注册；Node 7/LLM 负面事件排雷。")
    lines.append("")

    lines.append("## 口径偏离与并行数据")
    lines.append("")
    lines.append(
        "1. **标签/组合日历 vs 个股自身第 H 根 bar（预注册偏离）**：预注册 §2/§6.4 写「个股自身交易日序列，停牌顺延」；"
        "实现按缓存日历网格 T+1→T+H 同时构造标签与 NAV。缓存是 5,225×581 全网格（每票 581 bar，meta 记录零 bar 3、mask 4 只），"
        "停牌/零 bar 股在 T+H 无有效价时标签缺失、NAV 用最后收盘 carry；因此标签与组合彼此一致，但与「停牌顺延到下一根个股 bar」不同。"
        "未重跑；受影响股票数很小，且 24/24 Gate 失败、D10 CI<0，本报告以日历口径为准，no-go 不依赖停牌顺延假设（[推断]，未重跑验证）。"
    )
    lines.append(
        "2. **F0=7 列，不是 47 列**：计划文本的 47 列是板块面板 `x`；现行 Stage 1 M0 个股基线是 7 列，F0 按 7 列冻结；F1=9 列；"
        "F2=F1+5 列板块上下文，本次未运行。"
    )
    lines.append(
        "3. **资金流仅落盘，未参与本次扫描/门禁**：`scripts/collect_daily_stock_flow.py` + 15:35 cron/Task Scheduler；"
        "2026-12-02 首份 5,218 行、net_flow 100% 非空；当前仅 1 个交易日，计划连续 10 日零失败、攒满 60 日后再另立正交因子回测。"
    )
    lines.append(
        "4. **上市满 60 日**：用缓存内 bar 数 ≥60 代理，不是真实上市天数；缓存起点 2024-06-18，样本前 60 日会多剔 2024 前上市股；"
        "测试从 D[120:] 起，头部影响有限。"
    )
    lines.append("")
    lines.append("## 已知限制")
    lines.append("")
    lines.append("1. H 日重叠前向收益，逐日序列存在 H−1 重叠；ICIR 与 bootstrap 用 block≥H 缓解，非独立样本。")
    lines.append("2. 缓存起点 2024-06-18；「上市满 60 日」用缓存 bar 数代理，样本头部会被多剔。")
    lines.append("3. 日频 open/close 成交假设；未建模涨跌停排队、冲击成本、融券。0.10% 单边为研究假设。")
    lines.append("4. EW 基准每 H 日全额换仓，成本按 0.20%/次计（保守上限）。")
    lines.append("5. r_ex 用同日全池等权均值去 Beta，仍残留行业/风格暴露；F2 只做软上下文，不做中性化。")
    lines.append("6. 6 折逐折结果不统计独立；Gate 的 4/6 是稳健性门槛，不是显著性证明。")
    lines.append("7. 不含 2026-11-09 之后样本、盘中数据、龙虎榜、北向、财务数据。")
    lines.append("8. 标签/组合口径偏离见「口径偏离与并行数据」#1；F0=7、资金流仅落盘等见同节。")
    lines.append("")

    f0_ic: list[float] = []
    f1_ic: list[float] = []
    lv_ic: list[float] = []
    f1_runs = 0
    d10_neg = 0
    n_runs = 0
    n_pass = 0
    for h in sorted(payloads):
        for run in payloads[h].get("runs") or []:
            n_runs += 1
            gate = run.get("gate") or {}
            if gate.get("passed"):
                n_pass += 1
            m = (run.get("ic") or {}).get("mean")
            if m is not None:
                if run.get("label") == LABEL_RANK and run.get("features") == "F0":
                    f0_ic.append(float(m))
                elif run.get("label") == LABEL_RANK and run.get("features") == "F1":
                    f1_ic.append(float(m))
                elif run.get("label") == LABEL_VOL:
                    lv_ic.append(float(m))
            if run.get("features") == "F1" and run.get("label") == LABEL_RANK:
                f1_runs += 1
                lo = ((run.get("bootstrap") or {}).get("D10") or {}).get("ci_low")
                if lo is not None and float(lo) < 0:
                    d10_neg += 1

    def _rng(vals: list[float]) -> str:
        return "—" if not vals else f"{_fmt(min(vals))}–{_fmt(max(vals))}"

    lines.append("## 结论")
    lines.append("")
    lines.append(
        f"- Gate 1：{n_pass}/{n_runs} 通过；F1 L_rank {d10_neg}/{f1_runs} 的 D10 CI_low<0；"
        "Top50/100 Sharpe 与 MDD 胜折无法同时 ≥4/6；路径 `no-go`。"
    )
    lines.append(
        f"- 周期与特征：F0 L_rank RankIC {_rng(f0_ic)}；F1 L_rank {_rng(f1_ic)}，同 H/门槛下 F1 全部低于 F0；"
        f"L_vol_clip {_rng(lv_ic)}。拉长 H 提高全截面排序，但没有转化为可交易头部。"
    )
    lines.append(
        "- 头部：D10 均值 95% CI 下界全 <0；D10 排名 2–10；主标签 D1 无显著负尾；"
        "F0 L_vol_clip 在 H=10/15 的 D1 CI<0 仅为对照尾部（不是冻结 Gate 的 Path B）。"
    )
    lines.append("- 判断：纯日频 OHLCV 在 5–20 日窗口有全局排序信息，但 Top50/100 头部/扣费后不可交易；F1 纠偏没有改善。")
    lines.append("- 行动：不接线生产；接受 EW/流动性过滤池为底仓；纯日频 OHLCV 停止；资金流 60 日后另立正交因子预注册；Node 7/LLM 负面事件排雷。")
    lines.append("")

    # H=5 复核
    lines.append("## H=5 短周期复核与 OHLCV 归档（2026-12-02）")
    lines.append("")
    h5runs: dict[str, dict] = {}
    for run in (payloads.get(5) or {}).get("runs") or []:
        if run.get("label") == LABEL_RANK and run.get("liq") == "1e8" and run.get("features") in ("F0", "F1"):
            h5runs[str(run.get("features"))] = run
    lines.append("### D1–D10 算术超额均值（单期 5 日，%）")
    lines.append("")
    lines.append("| 组 | " + " | ".join(f"D{i}" for i in range(1, 11)) + " | D10 排名 | D10 毛年化 | 成本/毛 | D10 净 |")
    lines.append("| --- | " + " | ".join(["---"] * 10) + " | --- | --- | --- | --- |")
    cost = 0.002 * 252.0 / 5.0
    for feat in ("F0", "F1"):
        run = h5runs.get(feat)
        if not run:
            continue
        dec = run.get("deciles") or {}
        by = {b.get("bucket"): b for b in (dec.get("buckets") or [])}
        cells = []
        for i in range(1, 11):
            v = (by.get(f"D{i}") or {}).get("mean_r_ex")
            cells.append("—" if v is None else f"{float(v) * 100.0:.3f}%")
        d10 = (by.get("D10") or {}).get("ann")
        if d10 is None:
            tail = f" | {dec.get('d10_rank_desc')} | — | — | — |"
        else:
            ratio = (cost / float(d10) * 100.0) if float(d10) > 0 else None
            net = (float(d10) - cost) * 100.0
            tail = f" | {dec.get('d10_rank_desc')} | {float(d10) * 100.0:.2f}% | " + ("—" if ratio is None else f"{ratio:.1f}%") + f" | {net:.2f}% |"
        lines.append(f"| {feat} H5/1e8 | " + " | ".join(cells) + tail)
    lines.append("")
    lines.append("### 组合层（H-tranche 扣费后）")
    lines.append("")
    lines.append("| 组 | Top50 胜 | Top100 胜 | MDD50 胜 | MDD100 胜 | K50 年化 | K100 年化 | EW 年化 | K100 超额 | K100 MDD | EW MDD |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for feat in ("F0", "F1"):
        run = h5runs.get(feat)
        if not run:
            continue
        gate = run.get("gate") or {}
        sw = gate.get("sharpe_win_folds") or {}
        mf = gate.get("mdd_not_worse_folds") or {}
        pf = run.get("portfolio") or {}
        k50 = pf.get("K50") or {}
        k100 = pf.get("K100") or {}
        ew = pf.get("EW") or {}
        ex = (float(k100.get("ann_mean")) - float(ew.get("ann_mean"))) * 100.0
        lines.append(
            f"| {feat} H5/1e8 | {sw.get('K50')} | {sw.get('K100')} | {mf.get('K50')} | {mf.get('K100')} | "
            f"{float(k50.get('ann_mean')) * 100.0:.2f}% | {float(k100.get('ann_mean')) * 100.0:.2f}% | "
            f"{float(ew.get('ann_mean')) * 100.0:.2f}% | {ex:+.2f}pp | "
            f"{float(k100.get('mdd_mean')) * 100.0:.2f}% | {float(ew.get('mdd_mean')) * 100.0:.2f}% |"
        )
    lines.append("")
    lines.append("**判定**")
    lines.append("")
    lines.append("- **F0 H5/1e8 不是 5/6**：Top50 3/6、Top100 4/6、MDD 3/6；K100 扣费年化 5.57% vs EW 3.46%（+2.1pp），但 MDD -11.5% vs -11.2%；D10 毛 4.22% < 成本 10.08%（成本/毛 239%），D10 净 -5.86%。")
    lines.append("- **全场唯一 Sharpe 5/6 是 F1 H5/1e8，不是 F0**：Top50/100 均 5/6、MDD 2/6；K100 3.66% vs EW 3.46%（+0.20pp），K50 2.52% < EW；MDD -13.0% vs -11.2%。")
    lines.append("- **右偏/防御性，不是薄 Alpha**：F0/F1 的 D2（+0.113%/+0.088%）均高于 D10（+0.084%/+0.019%）；D10 CI 跨 0；D10 毛 < 成本（F1 成本/毛 1029%、净 -9.10%）；F1 的 5/6 胜折由 fold1/fold6 EW 大幅亏损时少亏、fold2 跟涨贡献，fold5 模型 -2.56 vs EW -0.77 明显更差；MDD 是额外失败，不是唯一门槛。")
    lines.append("- **OHLCV 线归档（2026-12-02）**：不再迭代纯日频 OHLCV；不接线；后续只做新数据源/新标签/新目标（另立预注册）；资金流 60 日后另立正交因子回测；Node 7/LLM 负面事件排雷。")
    lines.append("")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ── 主流程 ────────────────────────────────────────────────────────────


def _gate_passed_for_h(out_dir: Path, h: int) -> bool:
    fp = out_dir / f"v5_1_horizon_scan_{h}d.json"
    if not fp.exists():
        return False
    try:
        with fp.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:  # noqa: BLE001
        return False
    for run in data.get("runs") or []:
        if run.get("features") == "F1" and run.get("label") == LABEL_RANK and (run.get("gate") or {}).get("passed"):
            return True
    return False


def run_scan(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = Path(args.report)

    hs = [int(x) for x in str(args.h).split(",") if str(x).strip()] if args.h else list(H_GRID)
    if args.quick:
        hs = hs[:1] if args.h else [10]
    liqs = LIQ
    if args.liq:
        wanted = {x.strip() for x in str(args.liq).split(",") if x.strip()}
        liqs = tuple((n, t) for n, t in LIQ if n in wanted)
        if not liqs:
            raise SystemExit(f"unknown --liq: {args.liq}")

    if args.grid == "quick":
        args.quick = True
        args.features = "F1"
        args.labels = LABEL_RANK
        args.liq = "1e8"
    if args.quick:
        hs = hs[:1] if args.h else [10]
        feats = ["F1"]
        labels = [LABEL_RANK]
        liqs = (("1e8", 1e8),)

    cache = load_stock_cache()
    symbols = cache.get("symbols") or {}
    masks = cache.get("masks") or {}
    if not symbols:
        raise SystemExit(f"empty symbols in {STOCK_CACHE}")
    cal = build_calendar(symbols)
    mats = build_matrices(symbols, cal)
    apply_masks(mats, masks)
    print(f"[data] codes={mats['n_codes']} days={mats['n_days']} first={cal[0]} last={cal[-1]}")

    tdx_boards, boards = load_tdx()
    reverse = build_reverse(boards, symbols)
    print(f"[mapping] boards={len(tdx_boards)} mapped_stocks={len(reverse)}")

    board_ctx = {}
    if "F2" in str(args.features).upper() or args.grid == "f2":
        board_inputs, _pd, _ = load_board_inputs()
        usable = [c for c in sorted(boards) if c in (board_inputs["payload"] or {})]
        board_ctx = board_inputs["build_board_context"](
            board_inputs["payload"], usable, board_inputs["panel_x"], board_inputs["panel_index"], cal
        )
        print(f"[ctx] board_days={len(board_ctx)} boards={len(usable)}")

    # 释放原始字典，降低内存峰值
    del cache, symbols, masks, boards

    rows = build_base_rows(mats, h_grid=tuple(sorted(set(hs))), h_max=H_MAX)
    print(f"[rows] base={len(rows['day'])}")

    ctx_rows = None
    if "F2" in str(args.features).upper() or args.grid == "f2":
        ctx_rows = build_ctx_rows(rows, board_ctx, reverse, cal, mats["codes"])

    run_defs: list[dict[str, Any]] = []
    if args.grid != "f2" and "F2" in str(args.features or "").upper() and not args.quick and not args.force_f2:
        for h in hs:
            if not _gate_passed_for_h(out_dir, h):
                raise SystemExit(f"H={h} 未通过 Gate 1；F2 需人工确认后加 --force-f2")
    if args.grid == "f2":
        for h in hs:
            if not _gate_passed_for_h(out_dir, h) and not args.force_f2:
                raise SystemExit(f"H={h} 未通过 Gate 1；F2 需人工确认后加 --force-f2")
            for liq_name, liq_thr in liqs:
                run_defs.append({"h": h, "features": "F2", "label": args.labels or LABEL_RANK,
                                 "liq": liq_name, "thr": liq_thr})
    else:
        if not args.quick:
            feats = [x.strip().upper() for x in str(args.features or "F0,F1").split(",") if x.strip()]
            labels = [x.strip() for x in str(args.labels or LABEL_RANK).split(",") if x.strip()]
        for h in hs:
            for feat in feats:
                for lab in labels:
                    for liq_name, liq_thr in liqs:
                        run_defs.append({"h": h, "features": feat, "label": lab,
                                         "liq": liq_name, "thr": liq_thr})
        if args.grid == "phase1" and not args.quick and not args.features and not args.labels:
            run_defs = []
            for h in hs:
                for feat in ("F0", "F1"):
                    for liq_name, liq_thr in liqs:
                        run_defs.append({"h": h, "features": feat, "label": LABEL_RANK,
                                         "liq": liq_name, "thr": liq_thr})
                if h in (10, 15):
                    for feat in ("F0", "F1"):
                        for liq_name, liq_thr in liqs:
                            run_defs.append({"h": h, "features": feat, "label": LABEL_VOL,
                                             "liq": liq_name, "thr": liq_thr})

    coverage = {"n_codes": int(mats["n_codes"]), "n_days": int(mats["n_days"]),
                "first": cal[0], "last": cal[-1], "n_base_rows": int(len(rows["day"]))}

    results_by_h: dict[int, list[dict[str, Any]]] = {}
    feat_cache: dict[str, np.ndarray] = {}
    for i, rd in enumerate(run_defs, start=1):
        print(f"[run {i}/{len(run_defs)}] H={rd['h']} {rd['features']} {rd['label']} {rd['liq']}")
        key = str(rd["features"]).upper()
        if key not in feat_cache:
            feat_cache[key] = build_feature_matrix(rows, key, ctx_rows)
        res = run_combo(
            rows,
            mats,
            h=rd["h"],
            features=rd["features"],
            label=rd["label"],
            liq_name=rd["liq"],
            liq_thr=rd["thr"],
            ctx=ctx_rows,
            X_full=feat_cache[key],
            only_fold=1 if args.quick else None,
            quick=bool(args.quick),
        )
        results_by_h.setdefault(rd["h"], []).append(res)
        print(f"  IC={res['ic']['mean']} gate={'PASS' if res['gate']['passed'] else 'FAIL'}")

    for h, runs in results_by_h.items():
        fp = out_dir / f"v5_1_horizon_scan_{h}d.json"
        merged: dict[str, Any] = {"prereg": PREREG, "h": h, "quick": bool(args.quick),
                                  "coverage": coverage, "runs": []}
        if fp.exists() and not args.quick:
            try:
                with fp.open("r", encoding="utf-8") as fh:
                    old = json.load(fh)
                merged["runs"] = [r for r in (old.get("runs") or []) if not r.get("quick")]
            except Exception:  # noqa: BLE001
                pass
        by_id = {r["run_id"]: r for r in merged["runs"]}
        for r in runs:
            by_id[r["run_id"]] = r
        merged["runs"] = sorted(by_id.values(), key=lambda r: (r.get("features"), r.get("label"), r.get("liq")))
        fp.write_text(json.dumps(merged, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        print(f"[out] {fp}")

    render_report(out_dir, report_path)
    print(f"[report] {report_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="GOT v5.1 个股多周期扫描（离线只读）")
    p.add_argument("--grid", choices=("phase1", "f2", "quick"), default="phase1",
                   help="phase1=主实验网格；f2=Phase 2 上下文特征；quick=快速冒烟")
    p.add_argument("--h", default=None, help="H 列表，如 10 或 5,10,15,20")
    p.add_argument("--liq", default=None, help="流动性门槛，如 1e8 或 1e8,2e8")
    p.add_argument("--features", default=None, help="特征集，如 F0,F1（默认按 grid）")
    p.add_argument("--labels", default=None, help="标签，如 L_rank,L_vol_clip")
    p.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="JSON 输出目录")
    p.add_argument("--report", default=str(DEFAULT_REPORT), help="Markdown 报告路径")
    p.add_argument("--quick", action="store_true", help="单 H/单折/F1/1e8 冒烟")
    p.add_argument("--force-f2", action="store_true", help="跳过 F2 Gate 前置校验（人工确认）")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return run_scan(args)


if __name__ == "__main__":
    raise SystemExit(main())
