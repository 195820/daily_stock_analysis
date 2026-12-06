# -*- coding: utf-8 -*-
"""GOT v6 特征函数（纯计算、零 IO、零网络）。

口径源：``docs/got/plans/GOT_V6_INTRADAY_1330_PREREGISTRATION.md`` §4。
所有函数只接收 pandas Series / DataFrame / 序列，返回 ``float`` 或 ``Series``；
输入不足、全 NaN、分母非正时返回 ``None``（或对应位置的 NaN），绝不抛异常。

设计约束：
- 不读文件、不发请求、不写库；
- 特征只看 ``datetime.time() <= 13:30`` 的 bar（``CUTOFF``）；
- 所有收益用自然对数，且不做除权假设（调用方负责传入同口径价格）。

名词约定：
- 5m/30m bar 的 ``prev_close`` 是同一交易日内的上一根 bar 收盘；
  当日第一根 bar 用自身 ``open`` 兜底。
- 一字板（``high == low``）无法用 bar 形状定价，改用
  ``sign(close - prev_close)`` 兜底（预注册 §4 族 2）。
"""

from __future__ import annotations

import math
from datetime import time
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

__all__ = [
    "CUTOFF",
    "AMIHUD_SCALE",
    "bar_weight",
    "bar_returns",
    "dde_proxy",
    "vwap_dev",
    "vol_ratio",
    "chip_cost",
    "chip_cost_dev",
    "chip_profit_ratio_20d",
    "ideal_reversal",
    "overnight_intraday_split",
    "ma_convergence",
    "amihud",
    "amihud_change",
    "smart_money_spread",
    "pv_corr",
    "return_skew",
    "down_volume_ratio",
    "spearman_ic",
    "decile_means",
    "midrank",
    "winsorized_zscore",
]

# 13:30 物理隔离（与 src/got/v6/store.py::CUTOFF 保持一致）。
CUTOFF = time(13, 30)
# |r| / amount 的量纲放大；只影响读数大小，不改变截面排序。
AMIHUD_SCALE = 1e9

_EPS = 1e-12


# ── 基础工具 ──────────────────────────────────────────────────────────


def _finite(value: Any) -> float | None:
    """转有限浮点；None/NaN/inf/bool/不可解析统一返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return out


def _positive(value: Any) -> float | None:
    out = _finite(value)
    if out is None or out <= 0.0:
        return None
    return out


def _as_frame(bars: Any) -> pd.DataFrame:
    """把 DataFrame / 记录序列统一成 DataFrame 副本。"""
    if isinstance(bars, pd.DataFrame):
        frame = bars.copy()
    else:
        try:
            frame = pd.DataFrame.from_records(list(bars or ()))
        except (TypeError, ValueError):
            return pd.DataFrame()
    return frame.reset_index(drop=True)


def _window_frame(bars: Any) -> pd.DataFrame:
    """取 ``time <= 13:30`` 的 bar，按时间升序；无时间列时原样返回。"""
    frame = _as_frame(bars)
    if frame.empty or "datetime" not in frame.columns:
        return frame
    stamps = pd.to_datetime(frame["datetime"], errors="coerce")
    keep = stamps.notna() & (stamps.dt.time <= CUTOFF)
    frame = frame.loc[keep].copy()
    frame["_stamp"] = stamps.loc[keep]
    return frame.sort_values("_stamp", kind="mergesort").reset_index(drop=True)


def _numpy_column(frame: pd.DataFrame, name: str) -> np.ndarray:
    if name not in frame.columns:
        return np.full(len(frame), np.nan, dtype="float64")
    return pd.to_numeric(frame[name], errors="coerce").to_numpy(dtype="float64")


def _bar_prev_close(frame: pd.DataFrame) -> np.ndarray:
    """bar 内上一根收盘；首根用 open 兜底。"""
    close = _numpy_column(frame, "close")
    opening = _numpy_column(frame, "open")
    prev = np.empty_like(close)
    if len(close) == 0:
        return prev
    prev[0] = opening[0] if math.isfinite(opening[0]) else np.nan
    prev[1:] = close[:-1]
    missing = ~np.isfinite(prev)
    if missing.any():
        prev[missing] = opening[missing]
    return prev


def _numeric_array(values: Any) -> np.ndarray:
    """任意序列 → float64 numpy；非数值转 NaN。"""
    if isinstance(values, np.ndarray):
        return values.astype("float64", copy=False)
    if isinstance(values, pd.Series):
        return pd.to_numeric(values, errors="coerce").to_numpy(dtype="float64")
    return pd.to_numeric(pd.Series(values), errors="coerce").to_numpy(dtype="float64")


def _paired_arrays(left: Any, right: Any) -> tuple[np.ndarray, np.ndarray]:
    """两个等长序列 → 仅保留双方有限值的 numpy 数组。"""
    a = _numeric_array(left)
    b = _numeric_array(right)
    size = min(len(a), len(b))
    if size == 0:
        return np.empty(0), np.empty(0)
    a, b = a[:size], b[:size]
    mask = np.isfinite(a) & np.isfinite(b)
    return a[mask], b[mask]


def _pearson(a: np.ndarray, b: np.ndarray) -> float | None:
    if len(a) < 2 or len(a) != len(b):
        return None
    a_mean = float(np.mean(a))
    b_mean = float(np.mean(b))
    da = a - a_mean
    db = b - b_mean
    denom = math.sqrt(float(np.dot(da, da)) * float(np.dot(db, db)))
    if denom <= _EPS:
        return None
    value = float(np.dot(da, db) / denom)
    if not math.isfinite(value):
        return None
    return max(-1.0, min(1.0, value))


# ── 族 2：bar 权重与主动资金流代理 ────────────────────────────────────


def bar_weight(
    high: Any, low: Any, close: Any, prev_close: Any
) -> float | None:
    """单根 bar 的主动方向权重。

    ``w = (2c - h - l) / (h - l)``；``h == l``（一字板/停牌撮合）时
    用 ``sign(c - prev_close)`` 兜底。h < l 或关键值缺失返回 ``None``。
    """
    h = _finite(high)
    l = _finite(low)
    c = _finite(close)
    if h is None or l is None or c is None or h < l:
        return None
    if h > l:
        value = (2.0 * c - h - l) / (h - l)
        return value if math.isfinite(value) else None
    prev = _finite(prev_close)
    if prev is None:
        return None
    if c > prev:
        return 1.0
    if c < prev:
        return -1.0
    return 0.0


def dde_proxy(bars: Any) -> float | None:
    """13:30 前的 bar 加权资金流代理：``Σ(w * amount) / Σamount``。

    权重来自 :func:`bar_weight`；首根 bar 的 ``prev_close`` 用自身 open。
    权重不可算的 bar 整根剔除（分子分母同步），无有效成交返回 ``None``。
    """
    frame = _window_frame(bars)
    if frame.empty:
        return None
    prev = _bar_prev_close(frame)
    highs = _numpy_column(frame, "high")
    lows = _numpy_column(frame, "low")
    closes = _numpy_column(frame, "close")
    amounts = _numpy_column(frame, "amount")

    numerator = 0.0
    denominator = 0.0
    for idx in range(len(frame)):
        weight = bar_weight(highs[idx], lows[idx], closes[idx], prev[idx])
        amount = _finite(amounts[idx])
        if weight is None or amount is None or amount <= 0.0:
            continue
        numerator += weight * amount
        denominator += amount
    if denominator <= _EPS:
        return None
    return numerator / denominator


def bar_returns(bars: Any) -> pd.Series:
    """13:30 前逐 bar 对数收益（首根用 open 作前收）。"""
    frame = _window_frame(bars)
    if frame.empty:
        return pd.Series(dtype="float64")
    close = _numpy_column(frame, "close")
    prev = _bar_prev_close(frame)
    with np.errstate(divide="ignore", invalid="ignore"):
        values = np.log(close / prev)
    values[~np.isfinite(values)] = np.nan
    return pd.Series(values)


# ── 族 1：13:30 实时状态 ──────────────────────────────────────────────


def vwap_dev(close_1330: Any, vwap_1330: Any) -> float | None:
    """``close_1330 / vwap_1330 - 1``；VWAP 非正返回 ``None``。"""
    close = _finite(close_1330)
    vwap = _positive(vwap_1330)
    if close is None or vwap is None:
        return None
    return close / vwap - 1.0


def vol_ratio(bars: Any, prior_same_window_amounts: Iterable[Any]) -> float | None:
    """当日 09:30–13:30 成交额 / 历史同窗口成交额均值。

    ``prior_same_window_amounts`` 通常是最近 5/10 个交易日的同窗口成交额；
    非有限/非正值忽略。历史不足或当日无成交返回 ``None``。
    """
    frame = _window_frame(bars)
    if frame.empty:
        return None
    amounts = _numpy_column(frame, "amount")
    today = float(np.nansum(np.where(np.isfinite(amounts) & (amounts > 0), amounts, 0.0)))
    if today <= _EPS:
        return None

    priors: list[float] = []
    for value in prior_same_window_amounts or ():
        number = _positive(value)
        if number is not None:
            priors.append(number)
    if not priors:
        return None
    baseline = sum(priors) / len(priors)
    if baseline <= _EPS:
        return None
    return today / baseline


# ── 族 5：筹码成本 / 行为结构 ─────────────────────────────────────────


def chip_cost(prev_cost: Any, vwap: Any, turnover: Any) -> float | None:
    """筹码成本递推 ``Cost_d = (1-τ)·Cost_{d-1} + τ·VWAP_d``。

    ``τ`` 截断到 ``[0, 1]``（PIT 股本缺失时换手可能异常大）。
    首日 ``prev_cost`` 缺失时直接用当日 VWAP 初始化。
    """
    current = _positive(vwap)
    previous = _positive(prev_cost)
    if current is None:
        return previous
    if previous is None:
        return current

    tau = _finite(turnover)
    if tau is None:
        return previous
    tau = min(1.0, max(0.0, tau))
    value = (1.0 - tau) * previous + tau * current
    return value if math.isfinite(value) and value > 0.0 else None


def chip_cost_dev(close_1330: Any, cost_T1: Any) -> float | None:
    """收盘价相对 T-1 筹码成本的偏离。"""
    close = _finite(close_1330)
    cost = _positive(cost_T1)
    if close is None or cost is None:
        return None
    return close / cost - 1.0


def chip_profit_ratio_20d(
    costs: Sequence[Any], close_1330: Any, weights: Sequence[Any] | None = None
) -> float | None:
    """20 日筹码成本低于现价的加权占比（获利盘比例代理）。

    ``costs`` 为最近 20 个交易日的筹码成本；``weights`` 可选（如换手率），
    缺省等权。无有效成本或现价无效返回 ``None``。
    """
    close = _finite(close_1330)
    if close is None:
        return None
    cost_values = _numeric_array(costs)
    if weights is None:
        weight_values = np.ones(len(cost_values), dtype="float64")
    else:
        weight_values = _numeric_array(weights)
        size = min(len(weight_values), len(cost_values))
        cost_values = cost_values[:size]
        weight_values = weight_values[:size]
        weight_values = np.where(np.isfinite(weight_values) & (weight_values > 0), weight_values, 0.0)

    mask = np.isfinite(cost_values) & (cost_values > 0)
    total = float(weight_values[mask].sum())
    if total <= _EPS:
        return None
    winners = float(weight_values[mask][cost_values[mask] < close].sum())
    return winners / total


def ideal_reversal(
    daily_returns: Iterable[Any],
    activity: Iterable[Any],
    median_split: bool = True,
) -> float | None:
    """高活跃组收益和 − 低活跃组收益和（预注册 §4 族 5）。

    活跃度通常用换手率或振幅；``median_split=True`` 取中位数切分，
    否则用均值。任一组为空返回 ``None``。
    """
    returns = _numeric_array(daily_returns)
    acts = _numeric_array(activity)
    size = min(len(returns), len(acts))
    if size == 0:
        return None
    returns, acts = returns[:size], acts[:size]
    mask = np.isfinite(returns) & np.isfinite(acts)
    if not mask.any():
        return None
    returns, acts = returns[mask], acts[mask]
    if len(returns) < 2:
        return None

    threshold = float(np.median(acts)) if median_split else float(np.mean(acts))
    high = acts > threshold
    low = acts < threshold
    if not high.any() or not low.any():
        return None
    return float(returns[high].sum() - returns[low].sum())


def overnight_intraday_split(
    daily: Any,
) -> tuple[float | None, float | None, float | None]:
    """窗口内隔夜/日内收益分解。

    输入列：``open``、``close``，可选 ``prev_close``（缺省用窗口内
    ``close.shift(1)``，会牺牲首行）。返回
    ``(Σln(open/prev_close), Σln(close/open), 隔夜 − 日内)``。
    无有效行时三项均为 ``None``。
    """
    if isinstance(daily, pd.DataFrame):
        frame = daily
    else:
        try:
            frame = pd.DataFrame.from_records(list(daily or ()))
        except (TypeError, ValueError):
            return (None, None, None)
    if frame.empty:
        return (None, None, None)

    opening = _numpy_column(frame, "open")
    close = _numpy_column(frame, "close")
    if "prev_close" in frame.columns:
        previous = _numpy_column(frame, "prev_close")
    else:
        previous = np.empty_like(close)
        if len(close):
            previous[0] = np.nan
            previous[1:] = close[:-1]
        else:
            return (None, None, None)

    mask = (
        np.isfinite(opening)
        & np.isfinite(close)
        & np.isfinite(previous)
        & (opening > 0)
        & (close > 0)
        & (previous > 0)
    )
    if not mask.any():
        return (None, None, None)
    overnight = float(np.log(opening[mask] / previous[mask]).sum())
    intraday = float(np.log(close[mask] / opening[mask]).sum())
    return overnight, intraday, overnight - intraday


def ma_convergence(ma5: Any, ma20: Any, ma60: Any) -> float | None:
    """均线压缩度 ``(max - min) / mean``；任一均线缺失/非正返回 ``None``。"""
    values = [_positive(value) for value in (ma5, ma20, ma60)]
    if any(value is None for value in values):
        return None
    numbers = [value for value in values if value is not None]
    mean = sum(numbers) / len(numbers)
    if mean <= _EPS:
        return None
    return (max(numbers) - min(numbers)) / mean


# ── 族 4：流动性 ──────────────────────────────────────────────────────


def amihud(daily_returns: Iterable[Any], amount: Iterable[Any]) -> float | None:
    """Amihud 非流动性 ``mean(|r| / amount) × 1e9``。

    amount 单位人民币元；非正/非有限成交额与收益成对剔除。
    """
    returns, amounts = _paired_arrays(daily_returns, amount)
    mask = amounts > 0
    if not mask.any():
        return None
    values = np.abs(returns[mask]) / amounts[mask]
    values = values[np.isfinite(values)]
    if len(values) == 0:
        return None
    return float(values.mean()) * AMIHUD_SCALE


def amihud_change(amihud_short: Any, amihud_long: Any) -> float | None:
    """短窗口相对长窗口的 Amihud 变化率；长窗口非正返回 ``None``。"""
    short = _finite(amihud_short)
    long = _positive(amihud_long)
    if short is None or long is None:
        return None
    return short / long - 1.0


# ── 族 3：日内微观结构 ────────────────────────────────────────────────


def _bar_stats_frame(bars: Any) -> tuple[pd.Series, np.ndarray, np.ndarray]:
    """返回 (bar 收益, amount, volume)，均已对齐且过滤到 13:30 前。"""
    frame = _window_frame(bars)
    if frame.empty:
        return pd.Series(dtype="float64"), np.empty(0), np.empty(0)
    returns = bar_returns(frame).to_numpy(dtype="float64")
    amounts = _numpy_column(frame, "amount")
    volumes = _numpy_column(frame, "volume")
    return pd.Series(returns), amounts, volumes


def smart_money_spread(bars: Any) -> float | None:
    """当日大额 bar 平均收益 − 小额 bar 平均收益（主动资金方向代理）。"""
    returns, amounts, _ = _bar_stats_frame(bars)
    values = returns.to_numpy(dtype="float64")
    mask = np.isfinite(values) & np.isfinite(amounts) & (amounts > 0)
    if mask.sum() < 3:
        return None
    values, size = values[mask], amounts[mask]
    threshold = float(np.median(size))
    high = size > threshold
    low = size < threshold
    if not high.any() or not low.any():
        return None
    return float(values[high].mean() - values[low].mean())


def pv_corr(bars: Any) -> float | None:
    """当日 bar 收益与成交额的相关性（量价配合）。"""
    returns, amounts, _ = _bar_stats_frame(bars)
    values = returns.to_numpy(dtype="float64")
    mask = np.isfinite(values) & np.isfinite(amounts) & (amounts > 0)
    if mask.sum() < 3:
        return None
    return _pearson(values[mask], amounts[mask])


def return_skew(returns: Iterable[Any]) -> float | None:
    """收益偏度（总体三阶矩形式）；有效样本 < 3 返回 ``None``。"""
    values = _numeric_array(returns)
    values = values[np.isfinite(values)]
    if len(values) < 3:
        return None
    mean = float(values.mean())
    centered = values - mean
    variance = float(np.mean(centered**2))
    if variance <= _EPS:
        return None
    value = float(np.mean(centered**3) / variance**1.5)
    return value if math.isfinite(value) else None


def down_volume_ratio(bars: Any) -> float | None:
    """下跌 bar 成交量 / 总成交量。"""
    returns, _, volumes = _bar_stats_frame(bars)
    values = returns.to_numpy(dtype="float64")
    mask = np.isfinite(values) & np.isfinite(volumes) & (volumes > 0)
    if not mask.any():
        return None
    total = float(volumes[mask].sum())
    if total <= _EPS:
        return None
    down = float(volumes[mask][values[mask] < 0].sum())
    return down / total


# ── 截面评价工具 ──────────────────────────────────────────────────────


def spearman_ic(feature: Any, label: Any) -> float | None:
    """截面 RankIC（Spearman）：成对剔除 NaN 后对秩求 Pearson。

    有效样本 < 5 或任一序列零方差返回 ``None``。
    """
    left, right = _paired_arrays(feature, label)
    if len(left) < 5:
        return None
    left_rank = pd.Series(left).rank(method="average").to_numpy(dtype="float64")
    right_rank = pd.Series(right).rank(method="average").to_numpy(dtype="float64")
    return _pearson(left_rank, right_rank)


def decile_means(feature: Any, label: Any, n_deciles: int = 10) -> list[float | None]:
    """按特征升序等数量分桶，返回 D1..D10 的标签均值（D1 = 特征最低）。

    桶内无有效标签时该桶为 ``None``。
    """
    if n_deciles <= 0:
        raise ValueError("n_deciles must be positive")
    values = np.asarray(pd.to_numeric(pd.Series(feature), errors="coerce"), dtype="float64")
    labels = np.asarray(pd.to_numeric(pd.Series(label), errors="coerce"), dtype="float64")
    size = min(len(values), len(labels))
    if size == 0:
        return [None] * n_deciles
    values, labels = values[:size], labels[:size]
    mask = np.isfinite(values) & np.isfinite(labels)
    values, labels = values[mask], labels[mask]
    if len(values) == 0:
        return [None] * n_deciles

    order = np.argsort(values, kind="mergesort")
    ranks = np.empty(len(values), dtype="float64")
    ranks[order] = np.arange(len(values), dtype="float64")
    buckets = np.floor(ranks * n_deciles / len(values)).astype(int)
    buckets = np.clip(buckets, 0, n_deciles - 1)

    out: list[float | None] = []
    for bucket in range(n_deciles):
        selected = labels[buckets == bucket]
        out.append(float(selected.mean()) if len(selected) else None)
    return out


def midrank(values: Any) -> pd.Series:
    """截面 midrank 映射到 ``[0, 1]``；并列取平均秩，NaN 保持 NaN。"""
    series = pd.to_numeric(pd.Series(values), errors="coerce")
    rank = series.rank(method="average")
    count = int(series.notna().sum())
    if count < 2:
        return pd.Series(np.nan, index=series.index, dtype="float64")
    return (rank - 1.0) / (count - 1.0)


def winsorized_zscore(
    values: Any, lower: float = 0.01, upper: float = 0.99
) -> pd.Series:
    """截面 1%/99% 缩尾后 Z-Score；NaN 保持 NaN，零方差返回全 0。"""
    series = pd.to_numeric(pd.Series(values), errors="coerce").astype("float64")
    mask = series.notna()
    count = int(mask.sum())
    if count < 2:
        return pd.Series(np.nan, index=series.index, dtype="float64")

    low = float(series[mask].quantile(lower))
    high = float(series[mask].quantile(upper))
    clipped = series.clip(lower=low, upper=high)
    mean = float(clipped[mask].mean())
    std = float(clipped[mask].std(ddof=1))
    if not math.isfinite(std) or std <= _EPS:
        out = pd.Series(np.nan, index=series.index, dtype="float64")
        out[mask] = 0.0
        return out
    return (clipped - mean) / std
