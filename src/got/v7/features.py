# -*- coding: utf-8 -*-
"""GOT v7 特征函数（纯计算、零 IO、零网络、零全局状态）。

口径源：``docs/got/plans/GOT_V7_PREREGISTRATION.md`` §3 与
``local://v7_contract.md`` §3。所有函数只依赖 ``math`` 与 ``numpy``，
输入为普通 Python 序列，返回 ``float`` 或 ``None``。

约定：
- NaN / inf / 空序列 / 长度不一致 / 非法参数一律返回 ``None``；
- 不做异常兜底以外的静默截断（换手率 ``[0, 1]`` 截断是预注册口径）；
- 所有价格、成交额、VWAP 由调用方保证已复权、PIT 且截断在 ``13:30``；
- 因子方向见 ``NEGATIVE_FEATURES``：只有 ``smart_money_q_15d`` 越低越好。
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

__all__ = [
    "V7_A_FEATURES",
    "V7_B_FEATURES",
    "V7_C_FEATURES",
    "V7_FEATURES",
    "ANCHOR_FEATURES",
    "NEGATIVE_FEATURES",
    "peer_traction",
    "industry_leader_spread",
    "residual_momentum",
    "squeeze_ratio",
    "ret_surprise",
    "turn_surprise",
    "chip_cost",
    "cost_anchor_cross",
    "smart_money_quality",
    "vol_surge_return",
    "info_discreteness",
    "path_efficiency",
    "max_ret_20d",
]

# ── 特征清单（冻结 12 维 + 2 个风控锚） ─────────────────────────────

V7_A_FEATURES = ("peer_traction_1330", "ind_leader_spread_1330", "res_mom_20_5")
V7_B_FEATURES = (
    "squeeze_amp_5_20",
    "squeeze_turn_5_60",
    "ret_surprise_1330",
    "turn_surprise_1330",
    "cost_anchor_cross_60d",
)
V7_C_FEATURES = (
    "smart_money_q_15d",
    "vol_surge_ret_15d",
    "info_discreteness_20d",
    "path_eff_20d",
)
V7_FEATURES = V7_A_FEATURES + V7_B_FEATURES + V7_C_FEATURES
ANCHOR_FEATURES = ("vol_20d", "max_ret_20d")
# 仅此特征方向相反（越低越好）；其余特征均为越高越好。
NEGATIVE_FEATURES = ("smart_money_q_15d",)

_EPS = 1e-12
_CEIL_TOL = 1e-12


# ── 基础工具 ────────────────────────────────────────────────────────


def _finite(value: object) -> float | None:
    """转有限浮点；``None`` / bool / NaN / inf / 不可解析统一返回 ``None``。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _finite_array(values: Sequence[float] | None) -> np.ndarray | None:
    """转一维有限浮点数组；非一维或含 NaN/inf/不可解析返回 ``None``。

    空序列返回空数组，由调用方按各自的业务语义判断。
    """
    if values is None:
        return None
    try:
        array = np.asarray(values, dtype="float64")
    except (TypeError, ValueError):
        return None
    if array.ndim != 1:
        return None
    if array.size and not np.isfinite(array).all():
        return None
    return array


def _finite_result(value: float | None) -> float | None:
    """统一出口：非有限结果折叠为 ``None``。"""
    if value is None:
        return None
    return float(value) if math.isfinite(value) else None


# ── Family A：跨标的联动与龙头溢出 ──────────────────────────────────


def peer_traction(
    peer_returns: Sequence[float], weights: Sequence[float], own_return: float
) -> float | None:
    """同僚股加权收益 − 本股收益。

    ``peer_returns`` 与 ``weights`` 必须等长、全部有限，且权重严格为正。
    无同僚股（空序列）返回 ``None``。``corr >= 0.30`` 的同僚筛选属于
    截面构建层，不在本纯函数内。
    """
    peers = _finite_array(peer_returns)
    weight_values = _finite_array(weights)
    own = _finite(own_return)
    if peers is None or weight_values is None or own is None:
        return None
    if peers.size == 0 or peers.size != weight_values.size:
        return None
    if not bool((weight_values > 0.0).all()):
        return None
    weight_sum = float(weight_values.sum())
    if not math.isfinite(weight_sum) or weight_sum <= 0.0:
        return None
    weighted_mean = float(np.dot(peers, weight_values) / weight_sum)
    return _finite_result(weighted_mean - own)


def industry_leader_spread(
    leader_excesses: Sequence[float], own_excess: float
) -> float | None:
    """行业龙头组平均超额 − 本股超额。空序列返回 ``None``。"""
    leaders = _finite_array(leader_excesses)
    own = _finite(own_excess)
    if leaders is None or own is None or leaders.size == 0:
        return None
    return _finite_result(float(leaders.mean()) - own)


def residual_momentum(residual_returns: Sequence[float]) -> float | None:
    """特质残差累计收益（调用方传入 ``[T-20, T-5]`` 的 16 个残差）。"""
    residuals = _finite_array(residual_returns)
    if residuals is None or residuals.size == 0:
        return None
    return _finite_result(math.fsum(float(x) for x in residuals))


# ── Family B：压缩 × 13:30 冲击 ──────────────────────────────────────


def squeeze_ratio(short_values: Sequence[float], long_values: Sequence[float]) -> float | None:
    """短期均值 / 长期均值（振幅压缩、换手压缩共用）。

    长期均值为 0 或非有限时返回 ``None``。
    """
    short = _finite_array(short_values)
    long = _finite_array(long_values)
    if short is None or long is None or short.size == 0 or long.size == 0:
        return None
    long_mean = float(long.mean())
    if not math.isfinite(long_mean) or long_mean == 0.0:
        return None
    short_mean = float(short.mean())
    return _finite_result(short_mean / long_mean)


def ret_surprise(ret_1330: float, sigma20: float, cs_p10_sigma: float) -> float | None:
    """13:30 收益 / max(个股 20 日波动, 截面 P10 波动)。分母 <= 0 返回 ``None``。"""
    ret = _finite(ret_1330)
    sigma = _finite(sigma20)
    floor = _finite(cs_p10_sigma)
    if ret is None or sigma is None or floor is None:
        return None
    denominator = max(sigma, floor)
    if denominator <= 0.0:
        return None
    return _finite_result(ret / denominator)


def turn_surprise(today_turnover: float, prior_turnovers: Sequence[float]) -> float | None:
    """当日 13:30 换手相对过去同期换手的 Z-Score（样本标准差，``ddof=1``）。

    历史样本少于 2 个或标准差为 0 时返回 ``None``。
    """
    today = _finite(today_turnover)
    prior = _finite_array(prior_turnovers)
    if today is None or prior is None or prior.size < 2:
        return None
    mean = float(prior.mean())
    std = float(prior.std(ddof=1))
    if not math.isfinite(std) or std <= 0.0:
        return None
    return _finite_result((today - mean) / std)


def chip_cost(prev_cost: float | None, vwap: float, turnover: float) -> float | None:
    """筹码成本递推 ``(1-τ)·C_{t-1} + τ·VWAP``。

    ``prev_cost is None``（窗口首日）直接用当日 VWAP 初始化；``τ`` 截断到
    ``[0, 1]``。``vwap`` 非有限或 ``prev_cost`` 为 NaN/inf 时返回 ``None``。
    """
    current_vwap = _finite(vwap)
    if current_vwap is None:
        return None
    if prev_cost is None:
        return current_vwap
    previous = _finite(prev_cost)
    if previous is None:
        return None
    tau = _finite(turnover)
    if tau is None:
        return None
    tau = min(1.0, max(0.0, tau))
    return _finite_result((1.0 - tau) * previous + tau * current_vwap)


def cost_anchor_cross(level: float, previous_level: float) -> float | None:
    """筹码成本线穿越增量 ``level_T - level_T1``。"""
    current = _finite(level)
    previous = _finite(previous_level)
    if current is None or previous is None:
        return None
    return _finite_result(current - previous)


# ── Family C：路径质量与多日 30m 聪明钱 ─────────────────────────────


def smart_money_quality(
    bar_returns: Sequence[float],
    bar_amounts: Sequence[float],
    bar_vwaps: Sequence[float],
    top_fraction: float = 0.2,
) -> float | None:
    """聪明钱 VWAP 比值：``VWAP(top S bars) / VWAP(all bars)``（越低越好）。

    ``S_k = |r_k| / sqrt(max(amount_k, 1))``；按 ``S`` 降序取
    ``ceil(top_fraction * n)`` 根 bar，两端都用原始成交额加权 qfq VWAP。
    要求三个序列等长、至少 2 根有限 bar、成交额非负且总量为正。
    """
    returns = _finite_array(bar_returns)
    amounts = _finite_array(bar_amounts)
    vwaps = _finite_array(bar_vwaps)
    fraction = _finite(top_fraction)
    if returns is None or amounts is None or vwaps is None or fraction is None:
        return None
    if returns.size != amounts.size or returns.size != vwaps.size:
        return None
    if returns.size < 2:
        return None
    if bool((amounts < 0.0).any()):
        return None
    total_amount = float(amounts.sum())
    if not math.isfinite(total_amount) or total_amount <= 0.0:
        return None

    scores = np.abs(returns) / np.sqrt(np.maximum(amounts, 1.0))
    top_count = int(math.ceil(fraction * returns.size - _CEIL_TOL))
    if top_count <= 0:
        return None
    top_count = min(top_count, returns.size)
    # 稳定排序：S 并列时按 bar 时间顺序取靠前者，保证可重放。
    selected = np.argsort(-scores, kind="stable")[:top_count]
    selected_amount = float(amounts[selected].sum())
    if not math.isfinite(selected_amount) or selected_amount <= 0.0:
        return None

    all_vwap = float(np.dot(amounts, vwaps) / total_amount)
    selected_vwap = float(np.dot(amounts[selected], vwaps[selected]) / selected_amount)
    if not math.isfinite(all_vwap) or all_vwap <= 0.0:
        return None
    return _finite_result(selected_vwap / all_vwap)


def vol_surge_return(
    bar_returns: Sequence[float], bar_amounts: Sequence[float]
) -> float | None:
    """放量激增 bar 及其后一根 bar 的收益均值。

    阈值为 ``mean(amount) + std(amount, ddof=1)``，事件为 ``amount > 阈值``；
    窗口内最后一根 bar 没有 ``k+1``，不参与也不越过窗口；无有效事件返回 ``None``。
    """
    returns = _finite_array(bar_returns)
    amounts = _finite_array(bar_amounts)
    if returns is None or amounts is None:
        return None
    if returns.size != amounts.size or returns.size < 2:
        return None
    if bool((amounts < 0.0).any()):
        return None

    mean_amount = float(amounts.mean())
    std_amount = float(amounts.std(ddof=1))
    if not math.isfinite(std_amount):
        return None
    threshold = mean_amount + std_amount

    event_returns: list[float] = []
    for index in range(returns.size - 1):
        if amounts[index] > threshold:
            event_returns.append(0.5 * (float(returns[index]) + float(returns[index + 1])))
    if not event_returns:
        return None
    return _finite_result(math.fsum(event_returns) / len(event_returns))


def info_discreteness(daily_returns: Sequence[float]) -> float | None:
    """信息离散度 ``sign(sum(r)) * (下跌日占比 - 上涨日占比)``。

    零收益日既不计入上涨也不计入下跌，但计入总天数分母。
    """
    returns = _finite_array(daily_returns)
    if returns is None or returns.size == 0:
        return None
    total = float(returns.sum())
    if total > 0.0:
        sign = 1.0
    elif total < 0.0:
        sign = -1.0
    else:
        sign = 0.0
    count = float(returns.size)
    up_ratio = float((returns > 0.0).sum()) / count
    down_ratio = float((returns < 0.0).sum()) / count
    return _finite_result(sign * (down_ratio - up_ratio))


def path_efficiency(closes: Sequence[float]) -> float | None:
    """趋势路径效率 ``|P_last / P_first - 1| / (Σ|r_d| + 1e-12)``。

    ``closes`` 为 qfq 收盘价（``[T-21, T-1]``）；少于 2 个价格返回 ``None``。
    """
    prices = _finite_array(closes)
    if prices is None or prices.size < 2:
        return None
    if float(prices[0]) <= 0.0 or bool((prices <= 0.0).any()):
        return None
    returns = prices[1:] / prices[:-1] - 1.0
    if not bool(np.isfinite(returns).all()):
        return None
    path = math.fsum(float(abs(x)) for x in returns)
    numerator = abs(float(prices[-1] / prices[0]) - 1.0)
    return _finite_result(numerator / (path + _EPS))


def max_ret_20d(daily_returns: Sequence[float]) -> float | None:
    """过去 20 日最大滚动 2 日收益（复利口径）。

    相邻两日收益按 ``(1+r_t)(1+r_{t+1}) - 1`` 复合；样本少于 2 日返回 ``None``。
    """
    returns = _finite_array(daily_returns)
    if returns is None or returns.size < 2:
        return None
    two_day = (1.0 + returns[:-1]) * (1.0 + returns[1:]) - 1.0
    if not bool(np.isfinite(two_day).all()):
        return None
    return _finite_result(float(two_day.max()))
