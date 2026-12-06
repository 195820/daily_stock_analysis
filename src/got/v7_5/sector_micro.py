# -*- coding: utf-8 -*-
"""GOT v7.5 模块三：板块微观聚合与 T3 触发（纯计算、零 IO）。"""

from __future__ import annotations

import math
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

__all__ = [
    "attach_adj_factor",
    "build_stock_features",
    "aggregate_sector_micro",
    "add_sector_time_features",
    "add_labels",
    "t3_rank",
    "ma60_rank",
    "top_codes",
    "recall_at_k",
    "hybrid_selection",
    "overlap_rate",
    "style_switch_days",
]

_MIN_SECTOR_SIZE = 5
_MIN_SECTOR_XS = 5
_MIN_Z_DAYS = 10
_MIN_MA_DAYS = 60
_MIN_LABEL_DAYS = 20


def _num(frame: pd.DataFrame, column: str) -> pd.Series:
    return pd.to_numeric(frame[column], errors="coerce")


def attach_adj_factor(panel: pd.DataFrame, adj_factor: pd.DataFrame) -> pd.DataFrame:
    """按 ``(code, trade_date)`` 精确合并日线复权因子；不向前填充。"""
    factors = adj_factor.copy()
    factors["code"] = factors["code"].astype(str)
    factors["trade_date"] = factors["trade_date"].astype(str).str.slice(0, 10)
    factors = factors.drop_duplicates(["code", "trade_date"], keep="last")
    frame = panel.copy()
    frame["code"] = frame["code"].astype(str)
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    return frame.merge(
        factors[["code", "trade_date", "adj_factor"]],
        on=["code", "trade_date"],
        how="left",
    )


def build_stock_features(panel: pd.DataFrame) -> pd.DataFrame:
    """13:30 个股快照：收益、涨跌停、ma60_bias、13:30 qfq VWAP。"""
    required = {
        "trade_date",
        "code",
        "industry",
        "eligible",
        "is_st",
        "masked",
        "close_1330",
        "prev_close",
        "limit_pct",
        "morning_amount",
        "morning_volume",
        "turnover_1330",
        "float_shares",
        "adj_factor",
    }
    missing = sorted(required.difference(panel.columns))
    if missing:
        raise ValueError(f"sector micro 缺少列: {missing}")
    frame = panel.copy()
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    frame["code"] = frame["code"].astype(str)
    frame["industry"] = frame["industry"].astype(object).fillna("其他").astype(str)
    frame = frame.sort_values(["code", "trade_date"], kind="mergesort")
    frame["close_1330"] = _num(frame, "close_1330")
    frame["prev_close"] = _num(frame, "prev_close")
    frame["limit_pct"] = _num(frame, "limit_pct")
    frame["morning_amount"] = _num(frame, "morning_amount")
    frame["morning_volume"] = _num(frame, "morning_volume")
    frame["turnover_1330"] = _num(frame, "turnover_1330")
    frame["float_shares"] = _num(frame, "float_shares")
    frame["adj_factor"] = _num(frame, "adj_factor")
    frame["pct_1330"] = frame["close_1330"] / frame["prev_close"] - 1.0
    frame["limit_up"] = frame["close_1330"] >= (
        frame["prev_close"] * (1.0 + frame["limit_pct"]) - 0.005
    )
    frame["pioneer"] = frame["limit_up"] | (
        frame["pct_1330"] >= 0.7 * frame["limit_pct"]
    )
    frame["ma60"] = frame.groupby("code", sort=False)["close_1330"].transform(
        lambda values: values.rolling(_MIN_MA_DAYS, min_periods=_MIN_MA_DAYS).mean()
    )
    frame["ma60_bias"] = frame["close_1330"] / frame["ma60"] - 1.0
    frame["float_mv"] = frame["float_shares"] * frame["close_1330"]
    with np.errstate(divide="ignore", invalid="ignore"):
        frame["vwap_1330_qfq"] = (
            frame["morning_amount"] / frame["morning_volume"] * frame["adj_factor"]
        )
    frame["vwap_1330_qfq"] = frame["vwap_1330_qfq"].replace([np.inf, -np.inf], np.nan)
    # 微观特征池 = 13:30 可交易（非 ST / 未停牌 / 有效价量）。
    # 不能沿用 v7 ``eligible``：它额外排除涨幅 >= 70% 涨停幅度的股票，
    # 会把 ``pioneer_density`` 与龙头识别直接清零。
    frame["_valid"] = (
        (~frame["is_st"].fillna(False).astype(bool))
        & (~frame["masked"].fillna(False).astype(bool))
        & (frame["close_1330"] > 0.0)
        & (frame["prev_close"] > 0.0)
        & (frame["morning_amount"] > 0.0)
        & (frame["morning_volume"] > 0.0)
    )
    frame["_eligible"] = frame["_valid"] & frame["eligible"].fillna(False).astype(bool)
    # 市场 ma60_bias 前 15% 拥挤标记（仅用当日可交易股截面）。
    frame["_ma60_rank"] = frame.loc[frame["_valid"]].groupby("trade_date")[
        "ma60_bias"
    ].rank(method="average", pct=True)
    frame["_crowded"] = frame["_ma60_rank"] >= 0.85
    return frame


def aggregate_sector_micro(stock: pd.DataFrame) -> pd.DataFrame:
    """逐日行业聚合；只用 13:30 快照列（向量化实现）。

    微观特征使用全可交易池；``sector_ret``（Y_high 标签的行业收益）按冻结
    口径使用 ``eligible`` 子集，避免把不可买的追高涨停股计入未来收益基准。
    """
    if stock.empty:
        return pd.DataFrame()
    frame = stock.loc[stock["_valid"]].copy()
    if frame.empty:
        return pd.DataFrame()
    keys = ["trade_date", "industry"]
    frame["_above_vwap"] = np.where(
        np.isfinite(frame["vwap_1330_qfq"]),
        (frame["close_1330"] > frame["vwap_1330_qfq"]).astype("float64"),
        np.nan,
    )
    frame["_eligible_ret"] = frame["pct_1330"].where(frame["_eligible"])
    weight = pd.to_numeric(frame["float_mv"], errors="coerce")
    turnover = pd.to_numeric(frame["turnover_1330"], errors="coerce")
    good = np.isfinite(weight.to_numpy(dtype="float64")) & np.isfinite(
        turnover.to_numpy(dtype="float64")
    )
    frame["_turn_num"] = np.where(good, turnover.to_numpy() * weight.to_numpy(), np.nan)
    frame["_turn_den"] = np.where(good, weight.to_numpy(), np.nan)

    grouped = frame.groupby(keys, sort=True)
    sector = grouped.agg(
        n_stocks=("code", "size"),
        pioneer_density=("pioneer", "mean"),
        sector_vwap_breadth=("_above_vwap", "mean"),
        crowded_penalty=("_crowded", "mean"),
        ma60_bias=("ma60_bias", "median"),
        sector_ret_micro=("pct_1330", "mean"),
        sector_ret_eligible=("_eligible_ret", "mean"),
        turn_num=("_turn_num", "sum"),
        turn_den=("_turn_den", "sum"),
    )
    eligible_counts = (
        frame.loc[frame["_eligible"]].groupby(keys).size().rename("n_eligible")
    )
    sector = sector.join(eligible_counts).fillna({"n_eligible": 0})
    sector["n_eligible"] = sector["n_eligible"].astype(int)
    sector["sector_ret"] = sector["sector_ret_eligible"].fillna(
        sector["sector_ret_micro"]
    )
    with np.errstate(divide="ignore", invalid="ignore"):
        sector["sector_turn"] = sector["turn_num"] / sector["turn_den"].replace(
            0.0, np.nan
        )

    market_micro = frame.groupby("trade_date")["pct_1330"].mean()
    market_eligible = (
        frame.loc[frame["_eligible"]].groupby("trade_date")["pct_1330"].mean()
    )
    sector["market_ret"] = sector.index.get_level_values("trade_date").map(
        market_eligible
    )
    sector["market_ret_micro"] = sector.index.get_level_values("trade_date").map(
        market_micro
    )

    leader_keys = keys + ["code"]
    top_ret = (
        frame.sort_values(keys + ["pct_1330"], ascending=[True, True, False])
        .groupby(keys, sort=False)
        .head(2)
    )
    top_amt = (
        frame.sort_values(keys + ["morning_amount"], ascending=[True, True, False])
        .groupby(keys, sort=False)
        .head(2)
    )
    leaders = (
        pd.concat([top_ret[leader_keys + ["pct_1330"]], top_amt[leader_keys + ["pct_1330"]]])
        .drop_duplicates(leader_keys)
        .groupby(keys)["pct_1330"]
        .mean()
    )
    sector["leader_top2_excess"] = leaders.reindex(sector.index) - sector[
        "market_ret_micro"
    ]

    sector = sector.loc[sector["n_stocks"] >= _MIN_SECTOR_SIZE].reset_index()
    sector["trade_date"] = sector["trade_date"].astype(str)
    sector["industry"] = sector["industry"].astype(str)
    return sector[
        [
            "trade_date",
            "industry",
            "n_stocks",
            "n_eligible",
            "sector_ret",
            "market_ret",
            "market_ret_micro",
            "pioneer_density",
            "leader_top2_excess",
            "sector_turn",
            "sector_vwap_breadth",
            "crowded_penalty",
            "ma60_bias",
        ]
    ]


def _zscore_cs(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce")
    if int(values.notna().sum()) < _MIN_SECTOR_XS:
        return pd.Series(np.nan, index=series.index, dtype="float64")
    mean = float(values.mean())
    std = float(values.std(ddof=1))
    if not math.isfinite(std) or std <= 0.0:
        return pd.Series(np.nan, index=series.index, dtype="float64")
    return (values - mean) / std


def add_sector_time_features(sector: pd.DataFrame) -> pd.DataFrame:
    """行业时间序列：pioneer_z20、换手 surprise、行业 ma60_bias、T3。"""
    if sector.empty:
        return sector.copy()
    frame = sector.copy()
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    frame = frame.sort_values(["industry", "trade_date"], kind="mergesort")
    grouped = frame.groupby("industry", sort=False)
    density = pd.to_numeric(frame["pioneer_density"], errors="coerce")
    mean20 = grouped["pioneer_density"].transform(
        lambda values: values.rolling(20, min_periods=_MIN_Z_DAYS).mean().shift(1)
    )
    std20 = grouped["pioneer_density"].transform(
        lambda values: values.rolling(20, min_periods=_MIN_Z_DAYS).std().shift(1)
    )
    frame["pioneer_z20"] = (density - mean20) / std20.replace(0.0, np.nan)
    turn = pd.to_numeric(frame["sector_turn"], errors="coerce")
    turn_mean = grouped["sector_turn"].transform(
        lambda values: values.rolling(20, min_periods=_MIN_Z_DAYS).mean().shift(1)
    )
    frame["sector_turn_surprise"] = turn / turn_mean.replace(0.0, np.nan)
    index = grouped["sector_ret"].transform(lambda values: (1.0 + values).cumprod())
    frame["sector_index"] = index
    frame["ma60_bias_sector"] = index / grouped["sector_index"].transform(
        lambda values: values.rolling(60, min_periods=60).mean()
    ) - 1.0

    for column in (
        "pioneer_z20",
        "leader_top2_excess",
        "sector_turn_surprise",
        "sector_vwap_breadth",
        "crowded_penalty",
    ):
        frame[f"_z_{column}"] = frame.groupby("trade_date")[column].transform(_zscore_cs)
    frame["t3_score"] = (
        frame[
            [
                "_z_pioneer_z20",
                "_z_leader_top2_excess",
                "_z_sector_turn_surprise",
                "_z_sector_vwap_breadth",
            ]
        ].mean(axis=1, skipna=True)
        - 0.25 * frame["_z_crowded_penalty"].fillna(0.0)
    )
    available = (
        frame[
            [
                "_z_pioneer_z20",
                "_z_leader_top2_excess",
                "_z_sector_turn_surprise",
                "_z_sector_vwap_breadth",
            ]
        ]
        .notna()
        .sum(axis=1)
    )
    frame.loc[available < 3, "t3_score"] = np.nan
    return frame.drop(columns=[column for column in frame.columns if column.startswith("_z_")])


def add_labels(sector: pd.DataFrame) -> pd.DataFrame:
    """未来 5 日波动率调整超额；``Y_high`` = 截面前 15%。"""
    if sector.empty:
        return sector.copy()
    frame = sector.copy()
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    frame = frame.sort_values(["industry", "trade_date"], kind="mergesort")
    grouped = frame.groupby("industry", sort=False)
    index = grouped["sector_ret"].transform(lambda values: (1.0 + values).cumprod())
    frame["_sector_index"] = index
    frame["_fwd5"] = grouped["_sector_index"].transform(
        lambda values: values.shift(-5) / values - 1.0
    )
    frame["_sigma20"] = grouped["sector_ret"].transform(
        lambda values: values.rolling(20, min_periods=20).std(ddof=1)
    )
    market = frame.drop_duplicates("trade_date").set_index("trade_date")["market_ret"]
    market_index = (1.0 + market).cumprod()
    bench5 = market_index.shift(-5) / market_index - 1.0
    frame["_bench5"] = frame["trade_date"].map(bench5)
    denominator = frame["_sigma20"] * math.sqrt(5.0)
    frame["u5"] = (frame["_fwd5"] - frame["_bench5"]) / denominator.replace(0.0, np.nan)
    def _label(values: pd.Series) -> pd.Series:
        if int(values.notna().sum()) < _MIN_SECTOR_XS:
            return pd.Series(False, index=values.index)
        return values.rank(method="average", pct=True) >= 0.85

    frame["Y_high"] = frame.groupby("trade_date")["u5"].transform(_label)
    return frame.drop(columns=["_sector_index", "_fwd5", "_sigma20", "_bench5"])


def top_codes(block: pd.DataFrame, column: str, k: int) -> list[str]:
    usable = block.dropna(subset=[column])
    if usable.empty:
        return []
    return usable.nlargest(int(k), column)["industry"].astype(str).to_list()


def ma60_rank(block: pd.DataFrame) -> pd.Series:
    return pd.to_numeric(block["ma60_bias_sector"], errors="coerce").rank(
        method="first", ascending=False
    )


def t3_rank(block: pd.DataFrame) -> pd.Series:
    return pd.to_numeric(block["t3_score"], errors="coerce").rank(
        method="first", ascending=False
    )


def hybrid_selection(
    block: pd.DataFrame, k: int = 10, ma_keep: int | None = None
) -> list[str]:
    """等容量替换：保留 ma60 Top ``ma_keep``，其余用 T3 外部最高补齐。"""
    ma_keep = max(1, k // 2) if ma_keep is None else int(ma_keep)
    ma_order = top_codes(block, "ma60_bias_sector", k)
    kept = ma_order[:ma_keep]
    # 冻结口径：T3 补位必须来自 ma60 Top-K 之外，不能把 6..K 名当作
    # “新主线补盲”。
    ma_top = set(ma_order)
    for code in top_codes(block, "t3_score", len(block)):
        if len(kept) >= k:
            break
        if code not in ma_top and code not in kept:
            kept.append(code)
    return kept[:k]


def recall_at_k(selected: Sequence[str], labels: Iterable[str]) -> float | None:
    label_set = {str(item) for item in labels}
    if not label_set:
        return None
    return len({str(item) for item in selected} & label_set) / len(label_set)


def overlap_rate(left: Sequence[str], right: Sequence[str]) -> float | None:
    left_set = {str(item) for item in left}
    right_set = {str(item) for item in right}
    denominator = min(len(left_set), len(right_set))
    if denominator == 0:
        return None
    return len(left_set & right_set) / denominator


def style_switch_days(sector: pd.DataFrame, fraction: float = 0.20) -> list[str]:
    """行业收益排名与 5 日前 Spearman 相关最低的 ``fraction`` 交易日。"""
    pivot = sector.pivot_table(
        index="trade_date", columns="industry", values="sector_ret", aggfunc="first"
    ).sort_index()
    if len(pivot) <= 5:
        return []
    ranks = pivot.rank(axis=1)
    values: list[tuple[str, float]] = []
    for position in range(5, len(pivot)):
        today = ranks.iloc[position]
        past = ranks.iloc[position - 5]
        valid = today.notna() & past.notna()
        if int(valid.sum()) < _MIN_SECTOR_XS:
            continue
        corr = float(today[valid].corr(past[valid], method="spearman"))
        if math.isfinite(corr):
            values.append((str(pivot.index[position]), corr))
    if len(values) < _MIN_LABEL_DAYS:
        return []
    values.sort(key=lambda item: item[1])
    count = max(1, int(math.ceil(len(values) * float(fraction))))
    return [day for day, _ in values[:count]]
