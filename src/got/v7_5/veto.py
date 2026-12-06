# -*- coding: utf-8 -*-
"""GOT v7.5 模块二：三维排雷、底仓池与选股（纯计算、零 IO）。"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

__all__ = [
    "VETO_WEIGHTS",
    "add_veto_features",
    "assign_pools",
    "veto_score",
    "select_kept",
    "build_selection",
    "cohort_returns",
]

VETO_WEIGHTS = {
    "vol_20d": 0.50,
    "abn_turn_5_60": 0.25,
    "negative_surge_ret_15d": 0.25,
}
_MIN_FEATURES = 2
_DROP_FRACTION = 0.20


def _numeric(frame: pd.DataFrame, column: str) -> pd.Series:
    return pd.to_numeric(frame[column], errors="coerce")


def _midrank(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce")
    rank = values.rank(method="average")
    count = int(values.notna().sum())
    if count <= 1:
        return pd.Series(np.nan, index=series.index, dtype="float64")
    return (rank - 1.0) / (count - 1.0)


def add_veto_features(panel: pd.DataFrame) -> pd.DataFrame:
    """添加 ``abn_turn_5_60`` 与 ``negative_surge_ret_15d``。

    只使用 T 日 13:30 前数据：``turnover_1330`` 与 v7 的
    ``vol_surge_ret_15d``（15 日 30m 窗口，窗口内均为 13:30 前 bar）。
    """
    required = {"trade_date", "code", "turnover_1330", "vol_surge_ret_15d"}
    missing = sorted(required.difference(panel.columns))
    if missing:
        raise ValueError(f"veto 缺少列: {missing}")
    frame = panel.copy()
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    frame["turnover_1330"] = _numeric(frame, "turnover_1330")
    frame["vol_surge_ret_15d"] = _numeric(frame, "vol_surge_ret_15d")
    frame = frame.sort_values(["code", "trade_date"], kind="mergesort")
    grouped = frame.groupby("code", sort=False)["turnover_1330"]
    turn5 = grouped.transform(lambda values: values.rolling(5, min_periods=3).mean())
    turn60 = grouped.transform(lambda values: values.rolling(60, min_periods=20).mean())
    denominator = turn60.to_numpy(dtype="float64")
    numerator = turn5.to_numpy(dtype="float64")
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = np.where(denominator > 0.0, numerator / denominator, np.nan)
    frame["abn_turn_5_60"] = ratio
    frame["negative_surge_ret_15d"] = -frame["vol_surge_ret_15d"]
    return frame


def _rank_pool_per_day(frame: pd.DataFrame, column: str, top_n: int) -> pd.Series:
    values = _numeric(frame, column)
    rank = values.groupby(frame["trade_date"]).rank(method="first", ascending=False)
    return rank <= float(top_n)


def assign_pools(
    panel: pd.DataFrame,
    active_top_n: int = 300,
    midlarge_top_n: int = 500,
) -> pd.DataFrame:
    """添加三类底仓池标记；TopN 排名只用 T-1 及以前。"""
    required = {
        "trade_date",
        "code",
        "eligible",
        "is_st",
        "tier_amt65",
        "morning_amount",
        "float_shares",
        "close_1330",
    }
    missing = sorted(required.difference(panel.columns))
    if missing:
        raise ValueError(f"pools 缺少列: {missing}")
    frame = panel.copy()
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    frame = frame.sort_values(["code", "trade_date"], kind="mergesort")
    eligible = frame["eligible"].fillna(False).astype(bool)
    not_st = ~frame["is_st"].fillna(False).astype(bool)

    amount = _numeric(frame, "morning_amount")
    frame["_amount20_lag"] = amount.groupby(frame["code"]).transform(
        lambda values: values.rolling(20, min_periods=10).mean().shift(1)
    )
    frame["_mv_lag"] = (
        _numeric(frame, "float_shares") * _numeric(frame, "close_1330")
    ).groupby(frame["code"]).shift(1)

    frame["pool_amt65"] = eligible & frame["tier_amt65"].fillna(False).astype(bool)
    active = eligible & not_st & _numeric(frame, "_amount20_lag").notna()
    active_rank = _numeric(frame, "_amount20_lag").groupby(frame["trade_date"]).rank(
        method="first", ascending=False
    )
    frame["pool_active300"] = active & (active_rank <= float(active_top_n))

    mid = eligible & not_st & _numeric(frame, "_mv_lag").notna()
    mv_rank = _numeric(frame, "_mv_lag").groupby(frame["trade_date"]).rank(
        method="first", ascending=False
    )
    frame["pool_midlarge500"] = mid & (mv_rank <= float(midlarge_top_n))
    return frame.drop(columns=["_amount20_lag", "_mv_lag"])


def veto_score(block: pd.DataFrame) -> pd.Series:
    """三维加权 Midrank；至少 2 项有效才给分，缺失项按有效权重归一。"""
    columns = list(VETO_WEIGHTS)
    ranks = pd.DataFrame({column: _midrank(block[column]) for column in columns})
    weights = pd.Series(VETO_WEIGHTS, dtype="float64")
    available = ranks.notna()
    weight_sum = available.mul(weights, axis=1).sum(axis=1)
    weighted = ranks.fillna(0.0).mul(weights, axis=1).sum(axis=1)
    out = weighted / weight_sum.where(weight_sum > 0.0)
    out = out.where(available.sum(axis=1) >= _MIN_FEATURES)
    return out


def select_kept(block: pd.DataFrame, drop_fraction: float = _DROP_FRACTION) -> list[str]:
    """剔除 ``veto_score`` 最高 ``drop_fraction``；无分数股票 fail-open。"""
    if block.empty:
        return []
    scores = veto_score(block)
    valid = scores.dropna()
    codes = block["code"].astype(str).to_list()
    if len(valid) < 10:
        return codes
    threshold = float(valid.quantile(1.0 - float(drop_fraction)))
    keep_mask = scores.isna() | (scores <= threshold)
    return block.loc[keep_mask, "code"].astype(str).to_list()


def build_selection(
    panel: pd.DataFrame,
    pool_column: str,
    drop_fraction: float = _DROP_FRACTION,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, list[str]]:
    """按日构建池内排雷后的代码集合。"""
    frame = panel.copy()
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    mask = frame[pool_column].fillna(False).astype(bool)
    if start is not None:
        mask &= frame["trade_date"] >= start
    if end is not None:
        mask &= frame["trade_date"] <= end
    frame = frame.loc[mask]
    selection: dict[str, list[str]] = {}
    for day, block in frame.groupby("trade_date", sort=True):
        kept = select_kept(block, drop_fraction=drop_fraction)
        if kept:
            selection[str(day)] = kept
    return selection


def cohort_returns(
    selection: Mapping[str, Sequence[str]],
    prices: pd.DataFrame,
    horizon: int,
) -> dict[int, list[float]]:
    """把每日代码集合转成 H-Tranche cohort 收益（入场日到 +H）。"""
    calendar = list(prices.index)
    position = {day: idx for idx, day in enumerate(calendar)}
    values = prices.to_numpy(dtype="float64")
    column_of = {str(code): idx for idx, code in enumerate(prices.columns)}
    out: dict[int, list[float]] = {}
    for day, codes in selection.items():
        pos = position.get(str(day))
        if pos is None or pos + horizon >= len(calendar):
            continue
        columns = np.array(
            [column_of[str(code)] for code in codes if str(code) in column_of],
            dtype=int,
        )
        if len(columns) == 0:
            continue
        series: list[float] = []
        ok = True
        for step in range(1, horizon + 1):
            previous = values[pos + step - 1, columns]
            current = values[pos + step, columns]
            valid = np.isfinite(previous) & np.isfinite(current) & (previous > 0.0)
            if not valid.any():
                ok = False
                break
            series.append(float(np.mean(current[valid] / previous[valid] - 1.0)))
        if ok:
            out[pos] = series
    return out
