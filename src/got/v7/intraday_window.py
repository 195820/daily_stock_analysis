# -*- coding: utf-8 -*-
"""冻结的 13:30 30m 窗口特征（v7 口径，唯一实现）。

本模块从 :mod:`src.got.v7.data` 原样抽出，供离线面板（``build_panel``）与
线上 30m 因子（:mod:`src.got.node2.intraday_30m_factors`）共用，**不存在第二份
公式**。窗口定义：截至 ``CUTOFF``（13:30）的最近 ``WINDOW_BARS``（117）根 30m
bar，至少 ``MIN_WINDOW_BARS``（80）根且覆盖 ``MIN_WINDOW_DATES``（10）个交易日。

口径约定：

* 存储的 30m OHLC 已前复权，直接使用，不再乘 ``adj_factor``；
* ``volume`` / ``amount`` 为原始值，VWAP = ``amount / volume * adj_factor``；
* 同一交易日的午后 bar 不参与该日截面（仅计入 bar 计数游标）。

本模块只依赖标准库 / numpy / pandas，**不导入** ``src.got`` 包，因此脚本可用
importlib 直接按路径加载它，不会拉起编排器。
"""

from __future__ import annotations

import math
from datetime import time
from typing import Any, Mapping

import numpy as np
import pandas as pd

__all__ = [
    "CUTOFF",
    "WINDOW_BARS",
    "MIN_WINDOW_BARS",
    "MIN_WINDOW_DATES",
    "bar_part",
    "intraday_window_features",
]

CUTOFF = time(13, 30)
WINDOW_BARS = 117
MIN_WINDOW_BARS = 80
MIN_WINDOW_DATES = 10


def bar_part(
    frame: pd.DataFrame,
    code_pos: Mapping[str, int],
    factor_frame: pd.DataFrame,
) -> pd.DataFrame:
    """月分区 → 紧凑 bar 数组（qfq close、qfq VWAP、原始 amount）。"""
    part = frame.copy()
    part["trade_date"] = part["trade_date"].astype(str).str.slice(0, 10)
    part["datetime"] = pd.to_datetime(part["datetime"], errors="coerce")
    part = part.dropna(subset=["datetime"])
    part = part[part["code"].astype(str).isin(set(code_pos))]
    if part.empty:
        return pd.DataFrame()

    part["_pos"] = part["code"].astype(str).map(code_pos).astype("int16")
    part["_ts"] = part["datetime"].astype("int64")
    part["_date_int"] = (
        part["trade_date"].str.replace("-", "", regex=False).astype("int32")
    )
    part["_morning"] = part["datetime"].dt.time <= CUTOFF

    factors = factor_frame[["code", "trade_date", "adj_factor"]]
    part = part.merge(factors, on=["code", "trade_date"], how="left")
    part["adj_factor"] = pd.to_numeric(part["adj_factor"], errors="coerce").fillna(1.0)

    close = pd.to_numeric(part["close"], errors="coerce")
    volume = pd.to_numeric(part["volume"], errors="coerce")
    amount = pd.to_numeric(part["amount"], errors="coerce")
    with np.errstate(divide="ignore", invalid="ignore"):
        vwap = amount / volume * part["adj_factor"]
    vwap = vwap.replace([np.inf, -np.inf], np.nan)

    out = pd.DataFrame(
        {
            "_pos": part["_pos"].to_numpy(),
            "_ts": part["_ts"].to_numpy(),
            "_date_int": part["_date_int"].to_numpy(),
            "_morning": part["_morning"].to_numpy(),
            "close": close.to_numpy(dtype="float32"),
            "vwap": vwap.to_numpy(dtype="float32"),
            "amount": amount.to_numpy(dtype="float32"),
        }
    )
    return out


def intraday_window_features(
    bars: pd.DataFrame, n_codes: int
) -> dict[str, Any]:
    """15 日 30m 窗口特征矩阵（dates × codes）；无窗口处为 NaN。"""
    if bars.empty:
        return {
            "dates": np.array([], dtype="int64"),
            "smart_money_q_15d": np.empty((0, n_codes), dtype="float32"),
            "vol_surge_ret_15d": np.empty((0, n_codes), dtype="float32"),
        }

    bars = bars.sort_values(["_pos", "_ts"], kind="mergesort").reset_index(drop=True)
    previous = bars.groupby("_pos", sort=False)["close"].shift(1)
    bars["ret"] = bars["close"] / previous - 1.0
    if not bool(bars["_morning"].any()):
        return {
            "dates": np.array([], dtype="int64"),
            "smart_money_q_15d": np.empty((0, n_codes), dtype="float32"),
            "vol_surge_ret_15d": np.empty((0, n_codes), dtype="float32"),
        }

    close = bars["close"].to_numpy(dtype="float32")
    vwap = bars["vwap"].to_numpy(dtype="float32")
    amount = bars["amount"].to_numpy(dtype="float32")
    returns = bars["ret"].to_numpy(dtype="float32")
    dates = bars["_date_int"].to_numpy(dtype="int64")

    counts_all = (
        bars.groupby(["_pos", "_date_int"], sort=True)
        .size()
        .unstack(fill_value=0)
        .reindex(range(n_codes), fill_value=0)
    )
    date_columns = counts_all.columns.to_numpy(dtype="int64")
    counts_all.columns = date_columns
    cumulative_all = counts_all.cumsum(axis=1).to_numpy(dtype="int64")
    counts_morning = (
        bars.loc[bars["_morning"]]
        .groupby(["_pos", "_date_int"], sort=True)
        .size()
        .unstack(fill_value=0)
    )
    counts_morning.columns = counts_morning.columns.to_numpy(dtype="int64")
    counts_morning = counts_morning.reindex(
        index=range(n_codes), columns=date_columns, fill_value=0
    )
    day_morning = counts_morning.to_numpy(dtype="int64")
    totals = cumulative_all[:, -1]
    offsets = np.concatenate([[0], np.cumsum(totals)])

    smart = np.full((len(date_columns), n_codes), np.nan, dtype="float32")
    surge = np.full((len(date_columns), n_codes), np.nan, dtype="float32")
    positions = np.arange(-(WINDOW_BARS - 1), 1)
    top_limit = int(math.ceil(0.2 * WINDOW_BARS))
    top_ranks = np.arange(top_limit)
    zeros = np.zeros(n_codes, dtype="int64")

    for column, date_value in enumerate(date_columns):
        prior_all = cumulative_all[:, column - 1] if column > 0 else zeros
        end = offsets[:-1] + prior_all + day_morning[:, column] - 1
        present = day_morning[:, column] > 0
        raw_index = end[:, None] + positions[None, :]
        in_range = (
            present[:, None]
            & (raw_index >= offsets[:-1, None])
            & (raw_index < (offsets[:-1] + totals)[:, None])
            & (raw_index <= end[:, None])
        )
        if not in_range.any():
            continue
        index = np.clip(raw_index, 0, len(bars) - 1)
        bar_close = close[index]
        bar_vwap = vwap[index]
        bar_amount = amount[index]
        bar_return = returns[index]
        bar_date = dates[index]

        good = (
            in_range
            & np.isfinite(bar_close)
            & np.isfinite(bar_amount)
            & (bar_amount >= 0.0)
            & np.isfinite(bar_vwap)
            & (bar_vwap > 0.0)
            & np.isfinite(bar_return)
        )
        n_good = good.sum(axis=1)
        n_bars = in_range.sum(axis=1)

        valid_date = np.where(in_range, bar_date, -1)
        distinct = ((valid_date[:, 1:] != valid_date[:, :-1]) & in_range[:, 1:]).sum(
            axis=1
        ) + in_range[:, 0]

        amounts = np.where(good, bar_amount, 0.0)
        total_amount = amounts.sum(axis=1)
        all_vwap = np.divide(
            (amounts * np.where(good, bar_vwap, 0.0)).sum(axis=1),
            total_amount,
            out=np.full(total_amount.shape, np.nan, dtype="float64"),
            where=total_amount > 0.0,
        )

        scores = np.where(
            good,
            np.abs(np.where(good, bar_return, 0.0))
            / np.sqrt(np.maximum(np.where(good, bar_amount, 0.0), 1.0)),
            -np.inf,
        )

        if WINDOW_BARS > top_limit:
            top_index = np.argpartition(-scores, top_limit, axis=1)[:, :top_limit]
        else:
            top_index = np.argsort(-scores, axis=1)[:, :top_limit]
        top_scores = np.take_along_axis(scores, top_index, axis=1)
        order = np.argsort(-top_scores, axis=1, kind="stable")
        top_index = np.take_along_axis(top_index, order, axis=1)

        k = np.ceil(0.2 * n_good - 1e-12).astype("int64")
        rank_mask = top_ranks[None, :] < k[:, None]
        top_good = np.take_along_axis(good, top_index, axis=1) & rank_mask
        top_amount = np.where(
            top_good, np.take_along_axis(bar_amount, top_index, axis=1), 0.0
        )
        top_vwap = np.where(
            top_good, np.take_along_axis(bar_vwap, top_index, axis=1), 0.0
        )
        selected_total = top_amount.sum(axis=1)
        selected_vwap = np.divide(
            (top_amount * top_vwap).sum(axis=1),
            selected_total,
            out=np.full(selected_total.shape, np.nan, dtype="float64"),
            where=selected_total > 0.0,
        )
        smart_values = np.where(
            (n_good >= 2) & (selected_total > 0.0) & (total_amount > 0.0),
            selected_vwap / all_vwap,
            np.nan,
        )
        smart_values = np.where(
            (n_bars >= MIN_WINDOW_BARS)
            & (distinct >= MIN_WINDOW_DATES)
            & np.isfinite(smart_values),
            smart_values,
            np.nan,
        )
        smart[column] = smart_values.astype("float32")

        mean_amount = np.where(
            n_good > 0.0, amounts.sum(axis=1) / np.maximum(n_good, 1), np.nan
        )
        variance = np.where(
            n_good > 1.0,
            (np.where(good, (bar_amount - mean_amount[:, None]) ** 2, 0.0)).sum(
                axis=1
            )
            / np.maximum(n_good - 1, 1),
            np.nan,
        )
        threshold = mean_amount + np.sqrt(variance)

        event = (
            good[:, :-1]
            & good[:, 1:]
            & np.isfinite(threshold[:, None])
            & (bar_amount[:, :-1] > threshold[:, None])
        )
        pair = 0.5 * (
            np.where(good[:, :-1], bar_return[:, :-1], 0.0)
            + np.where(good[:, 1:], bar_return[:, 1:], 0.0)
        )
        event_count = event.sum(axis=1)
        surge_values = np.where(
            event_count > 0,
            np.where(event, pair, 0.0).sum(axis=1) / np.maximum(event_count, 1),
            np.nan,
        )
        surge_values = np.where(
            (n_bars >= MIN_WINDOW_BARS)
            & (distinct >= MIN_WINDOW_DATES)
            & np.isfinite(surge_values),
            surge_values,
            np.nan,
        )
        surge[column] = surge_values.astype("float32")

    return {
        "dates": date_columns,
        "smart_money_q_15d": smart,
        "vol_surge_ret_15d": surge,
    }
