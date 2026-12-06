# -*- coding: utf-8 -*-
"""GOT v7.5 H-Tranche 净值与宏观仓位 overlay（纯计算、零 IO）。"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from src.got.v6 import nav as nav_lib

__all__ = [
    "daily_returns_from_cohorts",
    "nav_from_returns",
    "metrics",
    "apply_macro_overlay",
    "count_weight_changes",
]


def daily_returns_from_cohorts(
    cohorts: Mapping[int, Sequence[float]],
    calendar: Sequence[str],
    horizon: int,
    cost: float,
) -> pd.Series:
    """H-Tranche 日收益序列（按交易日索引，成本在每个 cohort 首日扣除）。"""
    daily: dict[int, float] = {}
    positions = sorted(int(pos) for pos in cohorts)
    if not positions:
        return pd.Series(dtype="float64")
    for position in positions:
        series = cohorts[position]
        for step in range(min(horizon, len(series))):
            gross = float(series[step])
            contribution = nav_lib.net_return(gross, cost) if step == 0 else gross
            # series[0] 是入场日收盘到下一交易日收盘的收益，必须记在 T+1；
            # 记在 T 会把收益与 T-1 的宏观仓位错配一天（前视）。
            key = position + step + 1
            daily[key] = daily.get(key, 0.0) + contribution
    start = positions[0] + 1
    end = positions[-1] + horizon
    dates: list[str] = []
    values: list[float] = []
    for pos in range(start, min(end, len(calendar) - 1) + 1):
        dates.append(str(calendar[pos]))
        values.append(daily.get(pos, 0.0) / float(horizon))
    return pd.Series(values, index=dates, dtype="float64")


def nav_from_returns(returns: pd.Series) -> list[float]:
    """日收益 → 净值；``nav[0] = 1.0``。"""
    nav = [1.0]
    value = 1.0
    for item in returns.to_numpy(dtype="float64"):
        value *= 1.0 + float(item)
        nav.append(value)
    return nav


def metrics(returns: pd.Series) -> dict[str, Any]:
    """净值指标；收益为空/过短返回 None。"""
    if len(returns) < 3:
        return {
            "sharpe": None,
            "calmar": None,
            "max_drawdown": None,
            "annualized_return": None,
        }
    nav = nav_from_returns(returns)
    annual: float | None = None
    if nav[0] > 0 and nav[-1] > 0:
        years = (len(nav) - 1) / 252.0
        if years > 0:
            annual = nav[-1] ** (1.0 / years) - 1.0
    return {
        "sharpe": nav_lib.sharpe(nav),
        "calmar": nav_lib.calmar(nav),
        "max_drawdown": nav_lib.max_drawdown(nav),
        "annualized_return": annual,
    }


def apply_macro_overlay(
    base_returns: pd.Series,
    target_weight: pd.Series,
    cost: float = 0.002,
) -> pd.Series:
    """把宏观目标仓位作用在基础日收益上。

    ``W_t`` 是 T 日 13:30 后的目标仓位，只作用于 T 之后的收益；
    因此在收益日 t 使用 ``W_{t-1}``，并对 ``|W_{t-1} - W_{t-2}|`` 扣成本。
    """
    if base_returns.empty:
        return base_returns.copy()
    union = target_weight.index.union(base_returns.index).sort_values()
    weights = target_weight.reindex(union).ffill().astype("float64")
    exposure = weights.shift(1).reindex(base_returns.index)
    changes = exposure.diff().abs().fillna(0.0)
    out = exposure.fillna(0.0) * base_returns.astype("float64")
    out = out - changes * float(cost)
    return out.astype("float64")


def count_weight_changes(target_weight: pd.Series) -> int:
    """仓位单边切换次数（相邻有效值变化计数）。"""
    values = pd.to_numeric(target_weight, errors="coerce").dropna().to_numpy()
    if len(values) < 2:
        return 0
    return int(np.sum(np.abs(np.diff(values)) > 1e-12))
