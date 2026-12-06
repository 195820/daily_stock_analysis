# -*- coding: utf-8 -*-
"""GOT v6 H-Tranche 13:35 日度净值（纯计算、零网络）。

口径（预注册 §3.4）：
- 总资金拆成 H 份；每个交易日部署 1 份，持有 H 个交易日；
- 每个 cohort 的日收益按 13:35 价格标记；未部署资金收益为 0；
- 组合日收益 = (1/H) × 当日活跃 cohort 收益之和；
- 成本在 cohort 入场首日扣除：``(1+gross)*(1-cost)-1``；
- 排序统一 ``(-pred, code)``，保证重放确定性。

输入 ``cohort_returns``：第 i 个 cohort 的 H 个日收益（从入场首日起）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping, Sequence

__all__ = [
    "DEFAULT_COST",
    "STRESS_COST",
    "net_return",
    "deterministic_order",
    "tranche_nav",
    "daily_returns",
    "max_drawdown",
    "sharpe",
    "calmar",
]

DEFAULT_COST = 0.002
STRESS_COST = 0.003
TRADING_DAYS = 252.0


def net_return(gross_return: float, cost: float = DEFAULT_COST) -> float:
    """扣除双边综合成本后的净收益。"""
    return (1.0 + float(gross_return)) * (1.0 - float(cost)) - 1.0


def deterministic_order(predictions: Mapping[str, float]) -> list[str]:
    """``(-pred, code)`` 确定性排序；非有限预测值排在最后。"""
    def _key(item: tuple[str, float]) -> tuple[int, float, str]:
        code, value = item
        try:
            number = float(value)
        except (TypeError, ValueError):
            return (1, 0.0, str(code))
        if not math.isfinite(number):
            return (1, 0.0, str(code))
        return (0, -number, str(code))

    return [code for code, _ in sorted(predictions.items(), key=_key)]


def tranche_nav(
    cohort_returns: Sequence[Sequence[float]],
    cost: float = DEFAULT_COST,
) -> list[float]:
    """H-Tranche 日度净值；``H = len(cohort_returns)``。

    第 i 个 cohort 的 ``cohort_returns[i][k]`` 是它入场后第 k 个交易日
    的毛收益。首日收益在函数内扣 ``cost``；后续日不再扣。
    返回长度 ``len(cohort_returns) + H - 1`` 的净值序列（起点 1.0 之后的每日收盘）。
    """
    cohorts = [list(map(float, returns)) for returns in cohort_returns]
    if not cohorts:
        raise ValueError("at least one cohort required")
    horizons = {len(returns) for returns in cohorts}
    if len(horizons) != 1:
        raise ValueError("all cohorts must have the same horizon")
    horizon = horizons.pop()
    if horizon <= 0:
        raise ValueError("horizon must be positive")
    tranches = len(cohorts)
    if tranches != horizon:
        raise ValueError("H-Tranche requires one cohort per trading day: len(cohorts) == H")

    nav = 1.0
    series = [nav]
    total_days = tranches + horizon - 1
    for day in range(total_days):
        active_sum = 0.0
        for i, returns in enumerate(cohorts):
            offset = day - i
            if offset < 0 or offset >= horizon:
                continue
            gross = returns[offset]
            active_sum += net_return(gross, cost) if offset == 0 else gross
        nav *= 1.0 + active_sum / tranches
        series.append(nav)
    return series


def daily_returns(nav: Sequence[float]) -> list[float]:
    """净值序列 → 日收益（``nav[0]`` 是起始净值，不产生首日 0.0）。"""
    if len(nav) < 2:
        return []
    out: list[float] = []
    previous = float(nav[0])
    for value in nav[1:]:
        out.append(float(value) / previous - 1.0 if previous else 0.0)
        previous = float(value)
    return out


def max_drawdown(nav: Sequence[float]) -> float:
    """最大回撤（正数，0.0 表示无回撤）。"""
    peak = -math.inf
    worst = 0.0
    for value in nav:
        peak = max(peak, value)
        if peak > 0:
            worst = max(worst, 1.0 - value / peak)
    return worst


def sharpe(nav: Sequence[float], periods: float = TRADING_DAYS) -> float | None:
    """日度净值 → 年化 Sharpe（无风险利率 0）；样本不足/零波动返回 None。"""
    returns = daily_returns(nav)
    if len(returns) < 2:
        return None
    mean = sum(returns) / len(returns)
    variance = sum((value - mean) ** 2 for value in returns) / (len(returns) - 1)
    if variance <= 0:
        return None
    return mean / math.sqrt(variance) * math.sqrt(periods)


def calmar(nav: Sequence[float], periods: float = TRADING_DAYS) -> float | None:
    """年化收益 / 最大回撤；MDD 为 0 返回 None。"""
    if len(nav) < 2 or nav[0] <= 0:
        return None
    years = (len(nav) - 1) / periods
    if years <= 0:
        return None
    annual = (nav[-1] / nav[0]) ** (1.0 / years) - 1.0
    mdd = max_drawdown(nav)
    if mdd <= 0:
        return None
    return annual / mdd
