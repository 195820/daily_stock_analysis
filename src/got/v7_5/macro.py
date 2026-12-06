# -*- coding: utf-8 -*-
"""GOT v7.5 模块一：13:30 宏观宽度与三档仓位状态机（纯计算、零 IO）。"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

__all__ = [
    "MACRO_DIMENSIONS",
    "build_macro_frame",
    "state_from_score",
]

MACRO_DIMENSIONS = ("trend", "sentiment", "amount", "vol")
_WEIGHT_BY_STATE = {2: 1.0, 1: 0.5, 0: 0.15}
_EPS = 1e-12


def _valid_panel(panel: pd.DataFrame) -> pd.Series:
    """13:30 全市场可交易池。

    不使用 v7 ``eligible``：该列额外排除了 13:30 涨幅 >= 70% 涨停幅度的
    股票（追高过滤），若沿用会把涨停/跌停计数与情绪维度清零。宏观宽度
    只需要非 ST、未停牌、当日 13:30 有有效价量的股票。
    """
    return (
        (~panel["is_st"].fillna(False).astype(bool))
        & (~panel["masked"].fillna(False).astype(bool))
        & (pd.to_numeric(panel["close_1330"], errors="coerce") > 0.0)
        & (pd.to_numeric(panel["prev_close"], errors="coerce") > 0.0)
        & (pd.to_numeric(panel["morning_amount"], errors="coerce") > 0.0)
    )


def _last_percentile(values: np.ndarray, minimum: int) -> float:
    valid = values[np.isfinite(values)]
    if len(valid) < minimum:
        return float("nan")
    return float(np.mean(valid <= valid[-1]))


def _rolling_percentile(series: pd.Series, window: int = 250, minimum: int = 60) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").rolling(
        window, min_periods=minimum
    ).apply(lambda values: _last_percentile(np.asarray(values, dtype="float64"), minimum), raw=True)


def _midrank(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce")
    rank = values.rank(method="average")
    count = int(values.notna().sum())
    if count <= 1:
        return pd.Series(np.nan, index=series.index, dtype="float64")
    return (rank - 1.0) / (count - 1.0)


def state_from_score(
    score: float | None,
    *,
    previous_state: int | None,
    up_streak: int,
    low_streak: int,
    panic: bool,
) -> tuple[int | None, int, int, float]:
    """三档状态机；返回 ``(state, up_streak, low_streak, weight)``。

    ``up_streak``/``low_streak`` 由调用方按当日分数维护；本函数只读。
    """
    if score is None or not math_isfinite(score):
        return previous_state, up_streak, low_streak, float("nan")
    state = previous_state
    if state is None:
        state = 1 if score >= 0.30 else 0
    if panic:
        state = 0
    elif state == 2:
        if low_streak >= 2:
            state = 0
        elif score < 0.40:
            state = 1
    elif state == 1:
        if low_streak >= 2:
            state = 0
        elif up_streak >= 2:
            state = 2
    else:
        if up_streak >= 2:
            state = 2
        elif score >= 0.30:
            state = 1
    return state, up_streak, low_streak, _WEIGHT_BY_STATE[state]


def math_isfinite(value: Any) -> bool:
    try:
        return bool(np.isfinite(float(value)))
    except (TypeError, ValueError):
        return False


def build_macro_frame(panel: pd.DataFrame) -> pd.DataFrame:
    """全市场 13:30 宏观日频表（date 索引）。

    输出列：原始四维、5 日 EMA、百分位、``macro_score``、``state``、
    ``target_weight``、``panic``、``limit_down_ratio``。
    """
    required = {
        "trade_date",
        "code",
        "eligible",
        "is_st",
        "masked",
        "close_1330",
        "prev_close",
        "limit_pct",
        "morning_amount",
        "vol_20d",
    }
    missing = sorted(required.difference(panel.columns))
    if missing:
        raise ValueError(f"macro 缺少列: {missing}")

    frame = panel.copy()
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    frame["close_1330"] = pd.to_numeric(frame["close_1330"], errors="coerce")
    frame["prev_close"] = pd.to_numeric(frame["prev_close"], errors="coerce")
    frame["limit_pct"] = pd.to_numeric(frame["limit_pct"], errors="coerce")
    frame["morning_amount"] = pd.to_numeric(frame["morning_amount"], errors="coerce")
    frame["vol_20d"] = pd.to_numeric(frame["vol_20d"], errors="coerce")
    frame["_valid"] = _valid_panel(frame)
    frame["_pct"] = frame["close_1330"] / frame["prev_close"] - 1.0
    frame["_lu"] = (
        frame["_valid"]
        & (frame["close_1330"] >= frame["prev_close"] * (1.0 + frame["limit_pct"]) - 0.005)
    )
    frame["_ld"] = (
        frame["_valid"]
        & (frame["close_1330"] <= frame["prev_close"] * (1.0 - frame["limit_pct"]) + 0.005)
    )

    close = frame.pivot(index="trade_date", columns="code", values="close_1330")
    valid = (
        frame.pivot(index="trade_date", columns="code", values="_valid")
        .astype("boolean")
        .fillna(False)
        .astype(bool)
    )
    ma20 = close.rolling(20, min_periods=20).mean()
    ma60 = close.rolling(60, min_periods=60).mean()
    valid_count = valid.sum(axis=1).replace(0, np.nan)
    breadth20 = ((close > ma20) & valid).sum(axis=1) / valid_count
    breadth60 = ((close > ma60) & valid).sum(axis=1) / valid_count

    frame = frame.sort_values(["code", "trade_date"], kind="mergesort")
    frame["_prev_lu"] = (
        frame.groupby("code", sort=False)["_lu"]
        .shift(1)
        .astype("boolean")
        .fillna(False)
        .astype(bool)
    )
    prev_premium = (
        frame.loc[
            frame["_prev_lu"].fillna(False)
            & frame["_valid"]
            & np.isfinite(frame["_pct"].to_numpy(dtype="float64")),
        ]
        .groupby("trade_date")["_pct"]
        .mean()
    )

    grouped = frame.loc[frame["_valid"]].groupby("trade_date", sort=True)
    daily = pd.DataFrame(
        {
            "breadth_ma20_1330": breadth20,
            "breadth_ma60_1330": breadth60,
            "lu_count": grouped["_lu"].sum(),
            "ld_count": grouped["_ld"].sum(),
            "n_valid": grouped["_valid"].sum(),
            "mkt_amt_1330": grouped["morning_amount"].sum(),
            "mkt_vol20_med": grouped["vol_20d"].median(),
            "prev_lu_prem_1330": prev_premium,
        }
    ).sort_index()
    daily["lu_strength_1330"] = daily["lu_count"] / (
        daily["lu_count"] + daily["ld_count"] + 1.0
    )
    daily["mkt_amt_pct60_1330"] = _rolling_percentile(
        daily["mkt_amt_1330"], window=60, minimum=20
    )
    daily["limit_down_ratio"] = daily["ld_count"] / daily["n_valid"].replace(0, np.nan)

    raw_columns = [
        "breadth_ma20_1330",
        "breadth_ma60_1330",
        "lu_strength_1330",
        "prev_lu_prem_1330",
        "mkt_amt_pct60_1330",
        "mkt_vol20_med",
    ]
    ema = daily[raw_columns].ewm(span=5, adjust=False).mean()
    pct = pd.DataFrame(index=daily.index)
    for column in raw_columns:
        pct[column] = _rolling_percentile(ema[column])
    pct["mkt_vol20_med"] = 1.0 - pct["mkt_vol20_med"]
    dimensions = pd.DataFrame(
        {
            "trend": pct[["breadth_ma20_1330", "breadth_ma60_1330"]].mean(axis=1),
            "sentiment": pct[["lu_strength_1330", "prev_lu_prem_1330"]].mean(axis=1),
            "amount": pct["mkt_amt_pct60_1330"],
            "vol": pct["mkt_vol20_med"],
        },
        index=daily.index,
    )
    count = dimensions.notna().sum(axis=1)
    score = dimensions.mean(axis=1, skipna=True).where(count >= 3)

    states: list[int | None] = []
    weights: list[float] = []
    panics: list[bool] = []
    state: int | None = None
    up_streak = 0
    low_streak = 0
    for day in daily.index:
        value = score.loc[day]
        finite = math_isfinite(value)
        if finite:
            numeric = float(value)
            up_streak = up_streak + 1 if numeric >= 0.50 else 0
            low_streak = low_streak + 1 if numeric < 0.25 else 0
        panic = bool(
            finite
            and math_isfinite(daily.at[day, "limit_down_ratio"])
            and float(daily.at[day, "limit_down_ratio"]) > 0.03
            and math_isfinite(daily.at[day, "breadth_ma20_1330"])
            and float(daily.at[day, "breadth_ma20_1330"]) < 0.20
        )
        state, up_streak, low_streak, weight = state_from_score(
            float(value) if finite else None,
            previous_state=state,
            up_streak=up_streak,
            low_streak=low_streak,
            panic=panic,
        )
        states.append(state)
        weights.append(weight)
        panics.append(panic)

    out = daily.copy()
    out["macro_score_1330"] = score
    out["state"] = states
    out["target_weight"] = weights
    out["panic"] = panics
    for column in raw_columns:
        out[f"{column}_pct"] = pct[column]
    return out.reset_index()
