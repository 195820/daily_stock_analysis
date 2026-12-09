#!/usr/bin/env python
# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Node 2 自有信息天花板探针：五族 41 个单因子，quiet8 召回 + IC + 选中集超额。

预注册（先于运行冻结）：
`docs/got/archive/node2_node6/GOT_NODE2_FACTOR_CEILING_PREREGISTRATION_20261117.md`

关键约束：
- 只读离线，不写生产；只消费 board_ohlcv_cache（OHLCV + 逐日涨跌家数 + 家族映射）；
- 每个因子独立排序（原始值 → 截面百分位 → top30），零拟合、零权重、不事后改符号；
- 主指标 = T+5 quiet8 population 召回（容量充足日 1≤pop≤K，日等权）；
- 主闸门 = OOS 配对差 block CI95 下界>0 且 BH-FDR q<0.10（41 因子一个家族）；
- 辅助 = 日 rank IC、top5 选中集超额（描述性，不设闸门）。

用法：
    python scripts/audit_node2_factor_ceiling.py \
        --json data/_replay/node2_factor_ceiling.json
    python scripts/audit_node2_factor_ceiling.py --max-days 5   # 冒烟
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from statistics import mean
from typing import Any, Optional

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import (  # noqa: E402
    bh_fdr,
    block_bootstrap_stats,
)
from src.got.family_keywords import FAMILY_KEYWORDS  # noqa: E402
from src.got.nodes.aggregator import PRE_RANK_K, AggregatorNode  # noqa: E402

from scripts.backtest_node2_v2 import (  # noqa: E402
    OhlcvCache,
    _archive_days,
    _load_json,
    _parse_window,
    spearman,
)
from scripts.backtest_node2_v2_universe import OHLCV_CACHE  # noqa: E402
from scripts.phase5_extended_audit import _features_at  # noqa: E402

TRAIN_DEFAULT = "2026-08-01~2026-11-14"
OOS_DEFAULT = "2024-06-18~2026-07-31"
K_DEFAULT = PRE_RANK_K
TOP_K_SELECT = 5
BURST_THRESHOLD = 0.04
QUIET_THRESHOLD = 0.08
MIN_BARS = 61  # 60 日均线 + 当日
MIN_FAMILY_MEMBERS = 3
N_BOOTSTRAP_DEFAULT = 2000
BLOCK_LEN = 5


@dataclass(frozen=True)
class FactorSpec:
    key: str
    family: str
    direction: int  # +1 = high better, -1 = low better
    formula: str


# 与预注册 §4 一一对应；顺序冻结。
FACTOR_SPECS: tuple[FactorSpec, ...] = (
    # A 宽度动态
    FactorSpec("breadth_ad_slope_20", "A_breadth", +1,
               "(ad_b[t]-ad_b[t-20]) / mean(tot) / 20"),
    FactorSpec("breadth_ratio_mom_5", "A_breadth", +1, "ur[t]-ur[t-5]"),
    FactorSpec("breadth_ratio_mom_10", "A_breadth", +1, "ur[t]-ur[t-10]"),
    FactorSpec("breadth_thrust_10", "A_breadth", +1,
               "mean(ur,10) - mean(ur,10) shifted 10"),
    FactorSpec("breadth_persistence_20", "A_breadth", +1,
               "mean(1[ur>0.5], 20)"),
    FactorSpec("breadth_price_divergence_20", "A_breadth", +1,
               "(ur[t]-ur[t-20]) - mom20"),
    FactorSpec("breadth_price_divergence_5", "A_breadth", +1,
               "(ur[t]-ur[t-5]) - mom5"),
    FactorSpec("breadth_balance_20", "A_breadth", +1,
               "mean((u-d)/tot, 20)"),
    # B Node 2 已算层
    FactorSpec("b_rrg_ratio_20", "B_node2_layer", +1, "mom20"),
    FactorSpec("b_rrg_momentum_5", "B_node2_layer", +1,
               "mom20[t]-mom20[t-5]"),
    FactorSpec("b_ma20_slope", "B_node2_layer", +1,
               "ma20[t]/ma20[t-5]-1"),
    FactorSpec("b_high20_dist", "B_node2_layer", +1,
               "close/max(high,20)-1"),
    FactorSpec("b_turnover_expansion", "B_node2_layer", +1,
               "mean(amount,5)/mean(amount,20)"),
    FactorSpec("b_vol20", "B_node2_layer", -1,
               "std(r1,20,ddof=1)*sqrt(252)"),
    FactorSpec("b_vcv20", "B_node2_layer", +1,
               "std(volume,20)/mean(volume,20)"),
    FactorSpec("b_ad_confirm", "B_node2_layer", +1,
               "AD 20d change vs price 20d change (0.9/0.7/0.2/0.3)"),
    FactorSpec("b_ad_slope_20", "B_node2_layer", +1,
               "(ad_pv[t]-ad_pv[t-20]) / mean(volume) / 20"),
    FactorSpec("b_bb_width_pct", "B_node2_layer", -1,
               "strict percentile of bw in trailing min(252,t+1)"),
    FactorSpec("b_ma_order", "B_node2_layer", +1,
               "(bull_pairs-bear_pairs)/3, MA5/10/20/60"),
    # C 经典价量
    FactorSpec("c_ma5_bias", "C_price_volume", +1, "close/ma5-1"),
    FactorSpec("c_ma10_bias", "C_price_volume", +1, "close/ma10-1"),
    FactorSpec("c_ma20_bias", "C_price_volume", +1, "close/ma20-1"),
    FactorSpec("c_ma60_bias", "C_price_volume", +1, "close/ma60-1"),
    FactorSpec("c_mom10", "C_price_volume", +1, "mom10"),
    FactorSpec("c_mom60", "C_price_volume", +1, "mom60"),
    FactorSpec("c_accel_5_20", "C_price_volume", +1, "mom5 - mom20/4"),
    FactorSpec("c_reversal_5", "C_price_volume", +1, "-mom5"),
    FactorSpec("c_atr14_pct", "C_price_volume", -1,
               "mean(TR,14)/close"),
    FactorSpec("c_obv_slope_20", "C_price_volume", +1,
               "(obv[t]-obv[t-20])/(mean(volume,20)*20)"),
    FactorSpec("c_pv_corr_20", "C_price_volume", +1,
               "corr(r1, volume_pct_change, 20)"),
    FactorSpec("c_new_high_count_20", "C_price_volume", +1,
               "count(close>=rolling_max20, 20)"),
    # D 库函数
    FactorSpec("d_adx14", "D_library", +1, "calculate_adx(14)"),
    FactorSpec("d_macd_score", "D_library", +1, "calculate_macd_score"),
    FactorSpec("d_bollinger_score", "D_library", +1,
               "calculate_bollinger_score"),
    FactorSpec("d_volume_price_score", "D_library", +1,
               "calculate_volume_price_score"),
    # E 截面结构
    FactorSpec("e_family_rs_20", "E_cross_section", +1,
               "mom20 - mean(family mom20)"),
    FactorSpec("e_family_resid_mom_5", "E_cross_section", +1,
               "mom5 - mean(family mom5)"),
    FactorSpec("e_family_breadth", "E_cross_section", +1,
               "ur - mean(family ur)"),
    FactorSpec("e_family_breadth_mom_5", "E_cross_section", +1,
               "(ur[t]-ur[t-5]) - mean(family ur 5d change)"),
    FactorSpec("e_family_lead_5", "E_cross_section", +1,
               "mom5 - max(family mom5)"),
    FactorSpec("e_market_rs_20", "E_cross_section", +1,
               "mom20 - mean(all mom20)"),
)
FACTOR_KEYS = tuple(spec.key for spec in FACTOR_SPECS)
FACTOR_BY_KEY = {spec.key: spec for spec in FACTOR_SPECS}
FAMILY_NAMES = ("A_breadth", "B_node2_layer", "C_price_volume", "D_library", "E_cross_section")


# ── 基础工具 ────────────────────────────────────────────────────────────

def _num(entry: dict, key: str) -> pd.Series:
    vals = entry.get(key) or []
    return pd.to_numeric(pd.Series(vals, dtype="object"), errors="coerce")


def _roll(s: pd.Series, window: int, how: str = "mean") -> pd.Series:
    r = s.rolling(window, min_periods=window)
    if how == "mean":
        return r.mean()
    if how == "std":
        return r.std(ddof=1)
    if how == "max":
        return r.max()
    if how == "min":
        return r.min()
    if how == "sum":
        return r.sum()
    raise ValueError(how)


def _float_array(series: pd.Series) -> np.ndarray:
    return np.asarray(series, dtype=float)


def _strict_pct_rank_current(values: np.ndarray, window: int = 252, min_obs: int = 10) -> np.ndarray:
    """当前值在过去 window 个值中的严格小于比例（含当前值）。"""
    out = np.full(len(values), np.nan, dtype=float)
    for i, value in enumerate(values):
        if not np.isfinite(value):
            continue
        lo = max(0, i - window + 1)
        hist = values[lo:i + 1]
        hist = hist[np.isfinite(hist)]
        if len(hist) >= min_obs:
            out[i] = float(np.mean(hist < value))
    return out


def _adx_series(high: np.ndarray, low: np.ndarray, close: np.ndarray,
                period: int = 14) -> np.ndarray:
    """Wilder ADX 逐日序列；等价于 indicators.calculate_adx 的滚动调用。"""
    n = len(close)
    out = np.full(n, np.nan, dtype=float)
    if n < period * 2:
        return out
    h, l, c = high, low, close
    tr = np.zeros(n)
    tr[0] = h[0] - l[0]
    for i in range(1, n):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    plus_dm = np.zeros(n)
    minus_dm = np.zeros(n)
    for i in range(1, n):
        up_move = h[i] - h[i - 1]
        down_move = l[i - 1] - l[i]
        if up_move > down_move and up_move > 0:
            plus_dm[i] = up_move
        if down_move > up_move and down_move > 0:
            minus_dm[i] = down_move
    atr = np.zeros(n)
    plus_s = np.zeros(n)
    minus_s = np.zeros(n)
    atr[period - 1] = np.sum(tr[:period])
    plus_s[period - 1] = np.sum(plus_dm[:period])
    minus_s[period - 1] = np.sum(minus_dm[:period])
    for i in range(period, n):
        atr[i] = atr[i - 1] - atr[i - 1] / period + tr[i]
        plus_s[i] = plus_s[i - 1] - plus_s[i - 1] / period + plus_dm[i]
        minus_s[i] = minus_s[i - 1] - minus_s[i - 1] / period + minus_dm[i]
    plus_di = np.zeros(n)
    minus_di = np.zeros(n)
    for i in range(period - 1, n):
        if atr[i] > 0:
            plus_di[i] = plus_s[i] / atr[i] * 100
            minus_di[i] = minus_s[i] / atr[i] * 100
    dx = np.zeros(n)
    for i in range(period - 1, n):
        di_sum = plus_di[i] + minus_di[i]
        if di_sum > 0:
            dx[i] = abs(plus_di[i] - minus_di[i]) / di_sum * 100
    adx = np.zeros(n)
    start = period * 2 - 1
    if start < n:
        adx[start] = np.sum(dx[period - 1:start + 1]) / period
        for i in range(start + 1, n):
            adx[i] = (adx[i - 1] * (period - 1) + dx[i]) / period
        for i in range(start, n):
            out[i] = float(np.clip(adx[i] if adx[i] > 0 else 25.0, 0.0, 100.0))
    return out


def _macd_score_series(close: np.ndarray) -> np.ndarray:
    s = pd.Series(close)
    dif = s.ewm(span=12, adjust=False).mean() - s.ewm(span=26, adjust=False).mean()
    dea = dif.ewm(span=9, adjust=False).mean()
    bar = (dif - dea) * 2.0
    out = np.full(len(close), np.nan, dtype=float)
    for t in range(29, len(close)):
        d, e, b = float(dif.iloc[t]), float(dea.iloc[t]), float(bar.iloc[t])
        bp = float(bar.iloc[t - 1])
        dp, ep = float(dif.iloc[t - 1]), float(dea.iloc[t - 1])
        if not all(np.isfinite([d, e, b, bp, dp, ep])):
            continue
        score = 0.0
        if d > 0 and e > 0:
            score += 0.3
        elif d < 0 and e < 0:
            score -= 0.3
        if b > 0:
            score += 0.4 if b > bp else 0.1
        else:
            score += -0.1 if b > bp else -0.4
        if dp <= ep and d > e:
            score += 0.3 if d > 0 else 0.1
        elif dp >= ep and d < e:
            score -= 0.3 if d < 0 else 0.1
        out[t] = float(np.clip(score, -1.0, 1.0))
    return out


def _bollinger_score_series(close: np.ndarray) -> np.ndarray:
    s = pd.Series(close)
    ma = _roll(s, 20, "mean")
    std = _roll(s, 20, "std")
    upper = ma + 2.0 * std
    lower = ma - 2.0 * std
    bw = (upper - lower) / ma
    prev = bw.shift(5)
    out = np.full(len(close), np.nan, dtype=float)
    for t in range(25, len(close)):
        c, m, b, pb = float(s.iloc[t]), float(ma.iloc[t]), float(bw.iloc[t]), float(prev.iloc[t])
        if not all(np.isfinite([c, m, b, pb])):
            continue
        if c > m:
            out[t] = 1.0 if b > pb else 0.3
        elif c < m:
            out[t] = -1.0 if b > pb else -0.3
        else:
            out[t] = 0.0
    return out


def _volume_price_score_series(close: np.ndarray, volume: np.ndarray,
                               lookback: int = 5) -> np.ndarray:
    c = pd.Series(close)
    v = pd.Series(volume)
    price_change = c - c.shift(lookback)
    vol_avg = _roll(v, lookback, "mean")
    ratio = v / vol_avg
    out = np.full(len(close), np.nan, dtype=float)
    for t in range(lookback, len(close)):
        pc, r = float(price_change.iloc[t]), float(ratio.iloc[t])
        if not all(np.isfinite([pc, r])):
            continue
        if pc > 0:
            out[t] = 1.0 if r > 1.2 else 0.3
        elif pc < 0:
            out[t] = -1.0 if r > 1.2 else -0.3
        else:
            out[t] = 0.0
    return out


# ── 单板因子序列 ────────────────────────────────────────────────────────

def compute_board_factors(entry: dict) -> dict[str, np.ndarray]:
    """逐板计算 41 个因子；只用 <=t 的数据，缺失保留 NaN。"""
    close = _num(entry, "close")
    high = _num(entry, "high")
    low = _num(entry, "low")
    volume = _num(entry, "volume")
    amount = _num(entry, "amount")
    up = _num(entry, "up_count")
    down = _num(entry, "down_count")
    n = len(close)
    factors: dict[str, np.ndarray] = {
        key: np.full(n, np.nan, dtype=float) for key in FACTOR_KEYS
    }
    if n < MIN_BARS:
        return factors

    r1 = close.pct_change()
    mom = {h: close / close.shift(h) - 1.0 for h in (5, 10, 20, 60)}
    ma = {h: _roll(close, h, "mean") for h in (5, 10, 20, 60)}
    tot = up + down
    ur = up.div(tot).where(tot > 0)

    # A 宽度动态
    ad_b = (up - down).cumsum()
    factors["breadth_ad_slope_20"] = _float_array(
        (ad_b - ad_b.shift(20)) / _roll(tot, 20, "mean") / 20.0
    )
    factors["breadth_ratio_mom_5"] = _float_array(ur - ur.shift(5))
    factors["breadth_ratio_mom_10"] = _float_array(ur - ur.shift(10))
    factors["breadth_thrust_10"] = _float_array(
        _roll(ur, 10, "mean") - _roll(ur, 10, "mean").shift(10)
    )
    factors["breadth_persistence_20"] = _float_array(
        ur.gt(0.5).astype(float).where(ur.notna()).rolling(20, min_periods=20).mean()
    )
    factors["breadth_price_divergence_20"] = _float_array(
        (ur - ur.shift(20)) - mom[20]
    )
    factors["breadth_price_divergence_5"] = _float_array(
        (ur - ur.shift(5)) - mom[5]
    )
    factors["breadth_balance_20"] = _float_array(
        _roll((up - down).div(tot).where(tot > 0), 20, "mean")
    )

    # B Node 2 已算层
    factors["b_rrg_ratio_20"] = _float_array(mom[20])
    factors["b_rrg_momentum_5"] = _float_array(mom[20] - mom[20].shift(5))
    factors["b_ma20_slope"] = _float_array(ma[20] / ma[20].shift(5) - 1.0)
    factors["b_high20_dist"] = _float_array(close / _roll(high, 20, "max") - 1.0)
    factors["b_turnover_expansion"] = _float_array(
        _roll(amount, 5, "mean") / _roll(amount, 20, "mean")
    )
    factors["b_vol20"] = _float_array(_roll(r1, 20, "std") * np.sqrt(252.0))
    factors["b_vcv20"] = _float_array(
        _roll(volume, 20, "std") / _roll(volume, 20, "mean")
    )
    high_low = (high - low).replace(0, np.nan)
    clv = ((close - low) - (high - close)) / high_low
    ad_pv = (clv * volume).cumsum()
    ad_chg = ad_pv - ad_pv.shift(20)
    price_chg = mom[20]
    confirm = pd.Series(np.full(n, np.nan), dtype=float)
    valid = ad_chg.notna() & price_chg.notna()
    confirm[valid] = 0.3
    confirm[valid & (ad_chg > 0) & (price_chg > 0)] = 0.9
    confirm[valid & (ad_chg > 0) & (price_chg <= 0)] = 0.7
    confirm[valid & (ad_chg <= 0) & (price_chg > 0)] = 0.2
    factors["b_ad_confirm"] = _float_array(confirm)
    factors["b_ad_slope_20"] = _float_array(
        (ad_pv - ad_pv.shift(20)) / _roll(volume, 20, "mean") / 20.0
    )
    bw = 2.0 * _roll(close, 20, "std") / ma[20]
    factors["b_bb_width_pct"] = _strict_pct_rank_current(_float_array(bw), 252, 10)
    bull = (
        (ma[5] > ma[10]).astype(float)
        + (ma[10] > ma[20]).astype(float)
        + (ma[20] > ma[60]).astype(float)
    )
    bear = (
        (ma[5] < ma[10]).astype(float)
        + (ma[10] < ma[20]).astype(float)
        + (ma[20] < ma[60]).astype(float)
    )
    order = (bull - bear) / 3.0
    order[ma[60].isna()] = np.nan
    factors["b_ma_order"] = _float_array(order)

    # C 经典价量
    for h in (5, 10, 20, 60):
        factors[f"c_ma{h}_bias"] = _float_array(close / ma[h] - 1.0)
    factors["c_mom10"] = _float_array(mom[10])
    factors["c_mom60"] = _float_array(mom[60])
    factors["c_accel_5_20"] = _float_array(mom[5] - mom[20] / 4.0)
    factors["c_reversal_5"] = _float_array(-mom[5])
    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)
    factors["c_atr14_pct"] = _float_array(_roll(tr, 14, "mean") / close)
    obv = (np.sign(r1).fillna(0.0) * volume).cumsum()
    factors["c_obv_slope_20"] = _float_array(
        (obv - obv.shift(20)) / (_roll(volume, 20, "mean") * 20.0)
    )
    factors["c_pv_corr_20"] = _float_array(
        r1.rolling(20, min_periods=20).corr(volume.pct_change())
    )
    is_new = (close >= _roll(close, 20, "max")).astype(float)
    is_new[_roll(close, 20, "max").isna()] = np.nan
    factors["c_new_high_count_20"] = _float_array(
        is_new.rolling(20, min_periods=20).sum()
    )

    # D 库函数（滚动等价）
    factors["d_adx14"] = _adx_series(
        _float_array(high), _float_array(low), _float_array(close)
    )
    factors["d_macd_score"] = _macd_score_series(_float_array(close))
    factors["d_bollinger_score"] = _bollinger_score_series(_float_array(close))
    factors["d_volume_price_score"] = _volume_price_score_series(
        _float_array(close), _float_array(volume)
    )
    return factors


# ── 每日截面 ────────────────────────────────────────────────────────────

def _midrank_pct(values: dict[str, float]) -> dict[str, float]:
    """average-rank / N（并列取平均秩），保持 0-1。"""
    items = sorted(values.items(), key=lambda row: (row[1], row[0]))
    n = len(items)
    out: dict[str, float] = {}
    i = 0
    while i < n:
        j = i
        while j + 1 < n and items[j + 1][1] == items[i][1]:
            j += 1
        avg_rank = (i + 1 + j + 1) / 2.0
        pct = avg_rank / n
        for k in range(i, j + 1):
            out[items[k][0]] = pct
        i = j + 1
    return out


def _adjusted_pct(raw: dict[str, float], direction: int) -> dict[str, float]:
    pct = _midrank_pct(raw)
    return {code: (v if direction > 0 else 1.0 - v) for code, v in pct.items()}


def _top_codes(scores: dict[str, float], k: int) -> list[str]:
    return [code for code, _ in sorted(scores.items(), key=lambda row: (-row[1], row[0]))[:k]]


def _has_burst(entry: dict, j: int, h: int, threshold: float = BURST_THRESHOLD) -> bool:
    closes = entry.get("close") or []
    end = min(j + h, len(closes) - 1)
    for k in range(j + 1, end + 1):
        prev, cur = closes[k - 1], closes[k]
        if prev and prev > 0 and cur is not None and cur / prev - 1.0 >= threshold:
            return True
    return False


def _family_of(name: str) -> str:
    for family, keywords in FAMILY_KEYWORDS:
        if any(kw in name for kw in keywords):
            return family
    return "其他"


def _stats(by_date: dict[str, float], n_bootstrap: int) -> dict[str, Any]:
    if not by_date:
        return {
            "mean": None, "ci95": [None, None], "p_gt0": None,
            "n_days": 0, "n_blocks": 0, "effective_days": 0.0,
        }
    block = block_bootstrap_stats(
        {d: [v] for d, v in by_date.items()},
        block_len=BLOCK_LEN,
        n_bootstrap=n_bootstrap,
    )
    return {
        "mean": block["mean"],
        "ci95": block["ci95"],
        "p_gt0": block["p_gt0"],
        "n_days": block["n_days"],
        "n_blocks": block["n_blocks"],
        "effective_days": block["effective_days"],
    }


def _subset(by_date: dict[str, Any], split: str,
            train_days: set[str], oos_days: set[str]) -> dict[str, Any]:
    keep = train_days | oos_days if split == "all" else train_days if split == "train" else oos_days
    return {d: v for d, v in by_date.items() if d in keep}


def _split_stats(by_date: dict[str, float], split: str,
                 train_days: set[str], oos_days: set[str],
                 n_bootstrap: int) -> dict[str, Any]:
    return _stats(_subset(by_date, split, train_days, oos_days), n_bootstrap)


# ── 主流程 ──────────────────────────────────────────────────────────────

def run(
    *,
    train_window: tuple[date, date],
    oos_window: tuple[date, date],
    k: int = K_DEFAULT,
    n_bootstrap: int = N_BOOTSTRAP_DEFAULT,
    max_days: Optional[int] = None,
) -> dict[str, Any]:
    payload = _load_json(OHLCV_CACHE) or {}
    if not payload:
        raise SystemExit(f"缺少缓存：{OHLCV_CACHE}")
    calendar = sorted({d for entry in payload.values() for d in (entry.get("dates") or [])})
    indices = {
        code: {d: i for i, d in enumerate(entry.get("dates") or [])}
        for code, entry in payload.items()
    }
    calendar_set = set(calendar)
    train_days = {
        datetime.strptime(p.name, "%Y%m%d").date().isoformat()
        for p in _archive_days(train_window)
        if p.name and p.name.isdigit()
    } & calendar_set
    oos_days = {
        d for d in calendar
        if oos_window[0].isoformat() <= d <= oos_window[1].isoformat()
    }
    all_days = sorted(train_days | oos_days)
    if max_days is not None:
        all_days = all_days[-max_days:]

    print("计算逐板因子序列 …", flush=True)
    factor_arrays: dict[str, dict[str, np.ndarray]] = {}
    for pos, (code, entry) in enumerate(payload.items(), 1):
        factor_arrays[code] = compute_board_factors(entry)
        if pos % 50 == 0 or pos == len(payload):
            print(f"  boards {pos}/{len(payload)}", flush=True)

    family_by_code = {
        code: _family_of(str(entry.get("name") or code))
        for code, entry in payload.items()
    }
    node = AggregatorNode(use_mock=True)
    cache = OhlcvCache(payload, forward_days=BLOCK_LEN)

    recalls: dict[str, dict[str, float]] = {key: {} for key in FACTOR_KEYS}
    baseline_recalls: dict[str, float] = {}
    ics: dict[str, dict[str, float]] = {key: {} for key in FACTOR_KEYS}
    top5_excess: dict[str, dict[str, float]] = {key: {} for key in FACTOR_KEYS}
    coverage: dict[str, dict[str, int]] = {key: {} for key in FACTOR_KEYS}
    capacity_days = 0
    day_counts: dict[str, int] = {}

    print(
        f"扫描 {len(all_days)} 日（train {len(train_days)} / OOS {len(oos_days)}），K={k}",
        flush=True,
    )
    for pos, iso in enumerate(all_days, 1):
        if pos % 50 == 0 or pos == len(all_days):
            print(f"  days {pos}/{len(all_days)} {iso}", flush=True)
        day = datetime.strptime(iso, "%Y-%m-%d").date()
        features, _, _ = _features_at(payload, indices, iso, gate=False)
        if not features:
            continue
        codes = [f.code for f in features]
        returns = {
            c: r for c in codes
            if (r := cache.forward_return(c, day)) is not None
        }
        if len(returns) < 20:
            continue
        bench = mean(returns.values())
        quiet = {
            c for c, r in returns.items()
            if r >= QUIET_THRESHOLD and not _has_burst(payload[c], indices[c][iso], BLOCK_LEN)
        }
        day_counts[iso] = len(returns)
        cap = 1 <= len(quiet) <= k
        if cap:
            capacity_days += 1
            base_codes = {f.code for f in node._pre_rank_features(features)}
            baseline_recalls[iso] = (
                len(quiet & base_codes) / len(quiet) if quiet else 0.0
            )

        # 当日 E 族所需源值（只用有效成员）
        mom5_by_code: dict[str, float] = {}
        mom20_by_code: dict[str, float] = {}
        ur_by_code: dict[str, float] = {}
        ur5_by_code: dict[str, float] = {}
        for code in codes:
            j = indices[code].get(iso)
            if j is None:
                continue
            # 为独立性重新从原始数组计算，避免借用已调整方向。
            close = payload[code].get("close") or []
            up = payload[code].get("up_count") or []
            down = payload[code].get("down_count") or []
            if j >= 5 and close[j] and close[j - 5]:
                mom5_by_code[code] = close[j] / close[j - 5] - 1.0
            if j >= 20 and close[j] and close[j - 20]:
                mom20_by_code[code] = close[j] / close[j - 20] - 1.0
            if j >= 5:
                try:
                    u_t, d_t = float(up[j]), float(down[j])
                    u_p, d_p = float(up[j - 5]), float(down[j - 5])
                    tot_t, tot_p = u_t + d_t, u_p + d_p
                    if tot_t > 0 and tot_p > 0:
                        ur_by_code[code] = u_t / tot_t
                        ur5_by_code[code] = (u_t / tot_t) - (u_p / tot_p)
                except (TypeError, ValueError):
                    pass

        # E 族原始值（只在当日计算）
        family_raw: dict[str, dict[str, float]] = {key: {} for key in (
            "e_family_rs_20", "e_family_resid_mom_5", "e_family_breadth",
            "e_family_breadth_mom_5", "e_family_lead_5", "e_market_rs_20",
        )}
        by_family: dict[str, list[str]] = {}
        for code in codes:
            fam = family_by_code.get(code, "其他")
            if fam != "其他":
                by_family.setdefault(fam, []).append(code)
        for fam, members in by_family.items():
            if len(members) < MIN_FAMILY_MEMBERS:
                continue
            m20 = {c: mom20_by_code[c] for c in members if c in mom20_by_code}
            m5 = {c: mom5_by_code[c] for c in members if c in mom5_by_code}
            ub = {c: ur_by_code[c] for c in members if c in ur_by_code}
            u5 = {c: ur5_by_code[c] for c in members if c in ur5_by_code}
            if m20:
                avg = mean(m20.values())
                for c, v in m20.items():
                    family_raw["e_family_rs_20"][c] = v - avg
            if m5:
                avg = mean(m5.values())
                for c, v in m5.items():
                    family_raw["e_family_resid_mom_5"][c] = v - avg
            if ub:
                avg = mean(ub.values())
                for c, v in ub.items():
                    family_raw["e_family_breadth"][c] = v - avg
            if u5:
                avg = mean(u5.values())
                for c, v in u5.items():
                    family_raw["e_family_breadth_mom_5"][c] = v - avg
            if m5:
                top = max(m5.values())
                for c, v in m5.items():
                    family_raw["e_family_lead_5"][c] = v - top
        if mom20_by_code:
            avg = mean(mom20_by_code.values())
            for c, v in mom20_by_code.items():
                family_raw["e_market_rs_20"][c] = v - avg

        for spec in FACTOR_SPECS:
            key = spec.key
            if key.startswith("e_"):
                raw_all = family_raw.get(key, {})
            else:
                raw_all = {}
                for code in codes:
                    j = indices[code].get(iso)
                    if j is None:
                        continue
                    value = factor_arrays[code][key][j]
                    if np.isfinite(value):
                        raw_all[code] = float(value)
            if not raw_all:
                continue
            raw = raw_all
            coverage[key][iso] = len(raw)
            if not raw:
                continue
            scores = _adjusted_pct(raw, spec.direction)
            top = _top_codes(scores, k)
            if cap:
                recalls[key][iso] = len(quiet & set(top)) / len(quiet)
            ic_pairs = [(raw[c], returns[c]) for c in raw if c in returns]
            if len(ic_pairs) >= 10:
                ic = spearman([p[0] for p in ic_pairs], [p[1] for p in ic_pairs])
                if ic is not None:
                    ics[key][iso] = ic * spec.direction
            select = _top_codes(scores, TOP_K_SELECT)
            vals = [returns[c] for c in select if c in returns]
            if vals:
                top5_excess[key][iso] = mean(vals) - bench

    # 统计
    baseline = {
        split: _split_stats(baseline_recalls, split, train_days, oos_days, n_bootstrap)
        for split in ("all", "train", "oos")
    }
    results: dict[str, Any] = {}
    oos_p: list[Optional[float]] = []
    for spec in FACTOR_SPECS:
        key = spec.key
        rec = {split: _split_stats(recalls[key], split, train_days, oos_days, n_bootstrap)
               for split in ("all", "train", "oos")}
        delta_days = {
            d: recalls[key][d] - baseline_recalls[d]
            for d in recalls[key] if d in baseline_recalls
        }
        delta = {
            split: _split_stats(delta_days, split, train_days, oos_days, n_bootstrap)
            for split in ("all", "train", "oos")
        }
        ic = {split: _split_stats(ics[key], split, train_days, oos_days, n_bootstrap)
              for split in ("all", "train", "oos")}
        sel = {split: _split_stats(top5_excess[key], split, train_days, oos_days, n_bootstrap)
               for split in ("all", "train", "oos")}
        results[key] = {
            "key": key,
            "family": spec.family,
            "direction": spec.direction,
            "formula": spec.formula,
            "splits": {
                split: {
                    "recall": rec[split],
                    "delta_vs_baseline": delta[split],
                    "rank_ic": ic[split],
                    "top5_excess": sel[split],
                    "coverage_mean": (
                        mean([
                            v for d, v in coverage[key].items()
                            if d in (train_days | oos_days if split == "all"
                                     else train_days if split == "train" else oos_days)
                        ])
                        if any(
                            d in (train_days | oos_days if split == "all"
                                  else train_days if split == "train" else oos_days)
                            for d in coverage[key]
                        ) else None
                    ),
                }
                for split in ("all", "train", "oos")
            },
        }
        oos_p.append(delta["oos"]["p_gt0"])

    qs = bh_fdr(oos_p)
    for spec, q in zip(FACTOR_SPECS, qs):
        cell = results[spec.key]
        oos = cell["splits"]["oos"]["delta_vs_baseline"]
        lo = oos["ci95"][0]
        cell["gate"] = {
            "q_oos": q,
            "ci_low": lo,
            "pass": bool(q is not None and q < 0.10 and lo is not None and lo > 0),
        }

    passed = [key for key, cell in results.items() if cell["gate"]["pass"]]
    return {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": (
                "docs/got/archive/node2_node6/GOT_NODE2_FACTOR_CEILING_PREREGISTRATION_20261117.md"
            ),
            "train_window": f"{train_window[0]}~{train_window[1]}",
            "oos_window": f"{oos_window[0]}~{oos_window[1]}",
            "k": k,
            "top_k_select": TOP_K_SELECT,
            "n_bootstrap": n_bootstrap,
            "block_len": BLOCK_LEN,
            "quiet_threshold": QUIET_THRESHOLD,
            "burst_threshold": BURST_THRESHOLD,
            "train_days": len(train_days),
            "oos_days": len(oos_days),
            "combined_days": len(train_days | oos_days),
            "scanned_days": len(all_days),
            "capacity_days": capacity_days,
            "cache_boards": len(payload),
            "cache_days": len(calendar),
            "max_days": max_days,
            "factor_count": len(FACTOR_SPECS),
            "families": list(FAMILY_NAMES),
            "notes": [
                "主指标=T+5 quiet8 population 日加权召回（容量充足日 1≤pop≤K）",
                "基线=同日生产 _pre_rank_features K=30；主比较=逐日配对差",
                "主闸门=OOS 配对差 block CI95 下界>0 且 BH-FDR q<0.10",
                "IC/top5 超额仅描述，不设闸门；缺失值不填补",
                "E 族家族映射=FAMILY_KEYWORDS 首命中；同族<3 不计算",
            ],
        },
        "baseline": baseline,
        "factor_specs": [asdict(spec) for spec in FACTOR_SPECS],
        "factors": results,
        "gate_summary": {
            "tested": len(FACTOR_SPECS),
            "passed": passed,
            "passed_count": len(passed),
            "oos_pvalues": dict(zip(FACTOR_KEYS, oos_p)),
            "oos_qvalues": dict(zip(FACTOR_KEYS, qs)),
        },
        "coverage": {
            "days_with_factor": len(day_counts),
            "mean_boards": mean(day_counts.values()) if day_counts else None,
            "min_boards": min(day_counts.values()) if day_counts else None,
            "max_boards": max(day_counts.values()) if day_counts else None,
        },
    }


def _fmt(value: Optional[float], pct: bool = True) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.1f}%" if pct else f"{value:.3f}"


def _print_report(report: dict[str, Any]) -> None:
    baseline = report["baseline"]
    print("\n=== Node 2 自有信息天花板探针（quiet8 / T+5）===")
    for split in ("all", "train", "oos"):
        b = baseline[split]
        print(
            f"baseline {split:5s}: recall={_fmt(b['mean'])} "
            f"CI=[{_fmt(b['ci95'][0])},{_fmt(b['ci95'][1])}] n={b['n_days']}"
        )
    rows = sorted(
        report["factors"].values(),
        key=lambda c: (
            -(c["splits"]["oos"]["delta_vs_baseline"]["mean"] or -9),
            c["key"],
        ),
    )
    print("\nOOS 配对差 Top 12（factor recall - baseline recall）")
    print(f"{'factor':30s} {'family':16s} {'delta':>8s} {'CI95':>21s} {'q':>6s} {'pass':>5s}")
    for cell in rows[:12]:
        d = cell["splits"]["oos"]["delta_vs_baseline"]
        q = cell["gate"]["q_oos"]
        print(
            f"{cell['key']:30s} {cell['family']:16s} {_fmt(d['mean']):>8s} "
            f"[{_fmt(d['ci95'][0]):>7s},{_fmt(d['ci95'][1]):>7s}] "
            f"{('—' if q is None else f'{q:.3f}'):>6s} "
            f"{('Y' if cell['gate']['pass'] else 'n'):>5s}"
        )
    gs = report["gate_summary"]
    print(f"\n通过主闸门: {gs['passed_count']}/{gs['tested']} {gs['passed']}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 自有信息天花板探针（五族 41 因子）")
    parser.add_argument("--train", default=TRAIN_DEFAULT)
    parser.add_argument("--oos", default=OOS_DEFAULT)
    parser.add_argument("--k", type=int, default=K_DEFAULT)
    parser.add_argument("--bootstrap", type=int, default=N_BOOTSTRAP_DEFAULT)
    parser.add_argument("--max-days", type=int, default=None)
    parser.add_argument("--json", default="data/_replay/node2_factor_ceiling.json")
    args = parser.parse_args(argv)
    report = run(
        train_window=_parse_window(args.train),
        oos_window=_parse_window(args.oos),
        k=args.k,
        n_bootstrap=args.bootstrap,
        max_days=args.max_days,
    )
    _print_report(report)
    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n已写入 {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
