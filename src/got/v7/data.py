# -*- coding: utf-8 -*-
"""GOT v7 面板装配（离线研究，只读固定资产，零网络、零 LLM）。

本模块只负责把 v6 已验证的数据底座装配成 v7 的逐股逐日面板：

- 日线：``stock_ohlcv_cache_all_2024_2026.json`` 的 qfq OHLC + 原始成交额/成交量；
- 30m：``data/_intraday_30m/YYYY-MM.parquet``（OHLC 已前复权，amount/volume 为原始值）；
- PIT 流通股本：``v6_xdxr_events.json`` + ``src.got.v6.xdxr``；
- 行业：静态 ``tdxhy.cfg`` 快照（``src.got.v7.industry``）。

``build_panel`` 不写任何文件；落盘只发生在 ``scripts/build_v7_features.py``。
"""

from __future__ import annotations

import json
import math
from datetime import date, time
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from src.got.v6.xdxr import (
    build_pit_float_shares,
    list_date_from_finance,
    parse_share_events,
)
from src.got.v7.features import (
    ANCHOR_FEATURES,
    V7_A_FEATURES,
    V7_B_FEATURES,
    V7_C_FEATURES,
    V7_FEATURES,
)
from src.got.v7.industry import UNKNOWN_INDUSTRY, load_industry_map

__all__ = [
    "DEFAULT_STORE_DIR",
    "DEFAULT_DAILY_CACHE",
    "DEFAULT_XDXR_CACHE",
    "DEFAULT_INDUSTRY_DIR",
    "DEFAULT_ANALYSIS_START",
    "DEFAULT_PANEL_END",
    "DEFAULT_HORIZONS",
    "PANEL_COLUMNS",
    "build_panel",
    "add_neutralized_columns",
]

DEFAULT_STORE_DIR = "data/_intraday_30m"
DEFAULT_DAILY_CACHE = "data/_replay/stock_ohlcv_cache_all_2024_2026.json"
DEFAULT_XDXR_CACHE = "data/_replay/v6_xdxr_events.json"
DEFAULT_INDUSTRY_DIR = "data/_replay/_v5_tdx_parts"
DEFAULT_ANALYSIS_START = "2024-11-25"
DEFAULT_PANEL_END = "2026-11-09"
DEFAULT_HORIZONS = (10, 15)

CUTOFF = time(13, 30)
ENTRY_START = time(13, 35)
ENTRY_END = time(13, 45)
ENTRY_LAST_BAR = time(14, 0)
MORNING_BARS = 5
FULL_DAY_BARS = 8
WINDOW_BARS = 117
MIN_WINDOW_BARS = 80
MIN_WINDOW_DATES = 10
MIN_LIST_TRADING_DAYS = 60
MIN_CS_ROWS = 30
WINSOR_MIN_OBS = 20
PEER_MIN_PERIODS = 40
PEER_MIN_CORR = 0.30
PEER_TOP_K = 10

DISCLOSURES = [
    "30m 路由没有 13:35-13:45 独立 bar；入场价使用覆盖该窗口的 14:00 bar VWAP 代理",
    "30m Parquet OHLC 已前复权；bar VWAP 由原始 amount/volume × 当日 adj_factor 还原 qfq",
    "行业归属使用静态 tdxhy.cfg 快照，非历史 PIT",
    "日线 ST 名称取自当前快照，非 PIT",
    "筹码成本仅使用 T-1 及更早的换手衰减 VWAP",
    "cost_anchor_cross_60d 为 level_T - level_T1 增量；cost_anchor_level_60d 为诊断辅助列，不在 V7_FEATURES",
    "15 日 30m 窗口 = 14 完整日 ×8 + T 日上午 5 = 117 bar；要求 >=80 bar / >=10 日，否则 NaN",
]

PANEL_COLUMNS = [
    "code",
    "trade_date",
    "industry",
    "name",
    "is_st",
    "limit_pct",
    "prev_close",
    "close_1330",
    "day_open",
    "high_1330",
    "low_1330",
    "morning_volume",
    "morning_amount",
    "n_bars",
    "entry_vwap",
    "entry_adj",
    "entry_source",
    "float_shares",
    "turnover_1330",
    "turnover_full",
    "daily_vwap_adj",
    "ret",
    "amplitude",
    "list_trading_days",
    "masked",
    "peer_traction_1330",
    "ind_leader_spread_1330",
    "res_mom_20_5",
    "squeeze_amp_5_20",
    "squeeze_turn_5_60",
    "ret_surprise_1330",
    "turn_surprise_1330",
    "cost_anchor_cross_60d",
    "cost_anchor_level_60d",
    "smart_money_q_15d",
    "vol_surge_ret_15d",
    "info_discreteness_20d",
    "path_eff_20d",
    "vol_20d",
    "max_ret_20d",
    "ln_float_mv",
    "eligible",
    "tier_amt65",
    "tier_amt130",
]


# ── 基础工具 ──────────────────────────────────────────────────────────


def _norm_date(value: Any) -> str | None:
    """任意日期表示 → ``YYYY-MM-DD``；无法解析返回 None。"""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if len(text) == 8 and text.isdigit():
            text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    elif isinstance(value, (int, np.integer)):
        number = int(value)
        text = f"{number // 10000:04d}-{number // 100 % 100:02d}-{number % 100:02d}"
    else:
        text = str(value)
    stamp = pd.to_datetime(text, errors="coerce")
    if pd.isna(stamp):
        return None
    return stamp.strftime("%Y-%m-%d")


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _positive(value: Any) -> float | None:
    out = _finite(value)
    return out if out is not None and out > 0.0 else None


def _load_json(path: Path | str) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _limit_pct(code: str) -> float:
    core = str(code).strip().upper()
    if core[:2] in ("SH", "SZ", "BJ"):
        core = core[2:]
    core = core.split(".")[0]
    if core.startswith(("688", "689", "300", "301")):
        return 0.20
    if core.startswith(("8", "4", "92")):
        return 0.30
    return 0.10


def _roll_by_code(
    frame: pd.DataFrame,
    column: str,
    window: int,
    kind: str = "mean",
    min_periods: int | None = None,
    shift: int = 1,
) -> pd.Series:
    """按 ``code`` 分组滚动（结果对齐 ``frame.index``），再按组内平移。"""
    periods = int(window if min_periods is None else min_periods)
    grouped = frame.groupby("code", sort=False)[column]
    rolling = grouped.rolling(int(window), min_periods=periods)
    series = getattr(rolling, kind)()
    series.index = series.index.get_level_values(1)
    series = series.reindex(frame.index)
    if shift:
        series = series.groupby(frame["code"], sort=False).shift(shift)
    return series


def _shift_by_code(frame: pd.DataFrame, series: pd.Series, periods: int) -> pd.Series:
    return series.groupby(frame["code"], sort=False).shift(periods)


# ── 日线底座 ──────────────────────────────────────────────────────────


def _daily_frame(symbol: Mapping[str, Any], panel_end: str) -> pd.DataFrame:
    """单票日线 → qfq OHLC + 原始量额 + 完整换手语义。"""
    rows = symbol.get("raw") or []
    factors: dict[str, float] = {}
    for item in symbol.get("adj_factor") or []:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        day = _norm_date(item[0])
        number = _finite(item[1])
        if day is not None and number is not None and number > 0.0:
            factors[day] = number

    records: list[dict[str, Any]] = []
    last_factor = 1.0
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 7:
            continue
        day = _norm_date(row[0])
        if day is None or day > panel_end:
            continue
        try:
            opening, high, low, close = (
                float(row[1]),
                float(row[2]),
                float(row[3]),
                float(row[4]),
            )
            volume, amount = float(row[5]), float(row[6])
        except (TypeError, ValueError):
            continue
        factor = factors.get(day, last_factor)
        if not math.isfinite(factor) or factor <= 0.0:
            factor = last_factor
        last_factor = factor
        records.append(
            {
                "trade_date": day,
                "open": opening * factor,
                "high": high * factor,
                "low": low * factor,
                "close": close * factor,
                "volume": volume,
                "amount": amount,
                "adj_factor": factor,
            }
        )
    if not records:
        return pd.DataFrame()

    frame = pd.DataFrame.from_records(records)
    frame = frame.sort_values("trade_date").reset_index(drop=True)
    frame["prev_close"] = frame["close"].shift(1)
    frame["ret"] = frame["close"] / frame["prev_close"] - 1.0
    frame["amplitude"] = (frame["high"] - frame["low"]) / frame["prev_close"]
    frame["volume_shares"] = frame["volume"] * 100.0
    with np.errstate(divide="ignore", invalid="ignore"):
        frame["daily_vwap_adj"] = (
            frame["amount"] / frame["volume_shares"] * frame["adj_factor"]
        )
    frame["daily_vwap_adj"] = frame["daily_vwap_adj"].replace(
        [np.inf, -np.inf], np.nan
    )
    return frame


def _attach_pit_shares(
    frame: pd.DataFrame, xdxr_entry: Mapping[str, Any] | None
) -> tuple[pd.DataFrame, str | None]:
    """按 XDXR 股本事件向前填充 PIT 流通股本；缺失时用 liutongguben 兜底。"""
    if frame.empty:
        return frame, None
    entry = xdxr_entry or {}
    raw_rows = entry.get("xdxr")
    if raw_rows is None:
        raw_rows = entry.get("cat5")
    events = parse_share_events(raw_rows or [])
    dates = list(frame["trade_date"])
    pit = build_pit_float_shares(events, dates)
    shares = pd.Series([pit.get(day) for day in dates], dtype="float64")
    if not shares.notna().any():
        fallback = _positive(entry.get("liutongguben"))
        if fallback is not None:
            shares = pd.Series(float(fallback), index=shares.index, dtype="float64")
    frame = frame.copy()
    frame["float_shares"] = shares.to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        frame["turnover_full"] = frame["volume_shares"] / frame["float_shares"]
    frame["turnover_full"] = frame["turnover_full"].replace([np.inf, -np.inf], np.nan)
    list_date = list_date_from_finance({"ipo_date": entry.get("ipo_date")})
    return frame, list_date


def _daily_universe(
    symbols: Mapping[str, Any],
    xdxr_codes: Mapping[str, Any],
    codes: Sequence[str],
    panel_end: str,
) -> tuple[pd.DataFrame, dict[str, str | None]]:
    """装配所有目标代码的日线长表（含上市以来全部可用日期）。"""
    frames: list[pd.DataFrame] = []
    list_dates: dict[str, str | None] = {}
    for code in codes:
        symbol = symbols.get(code)
        if not isinstance(symbol, Mapping):
            continue
        daily = _daily_frame(symbol, panel_end)
        if daily.empty:
            continue
        daily, list_date = _attach_pit_shares(daily, xdxr_codes.get(code))
        daily["code"] = code
        frames.append(daily)
        list_dates[code] = list_date
    if not frames:
        return pd.DataFrame(), list_dates

    daily = pd.concat(frames, ignore_index=True)
    daily = daily.sort_values(["code", "trade_date"], kind="mergesort").reset_index(
        drop=True
    )

    calendar = sorted(daily["trade_date"].unique())
    calendar_pos = {day: index for index, day in enumerate(calendar)}
    start_map: dict[str, float] = {}
    for code, list_date in list_dates.items():
        if list_date:
            start_map[code] = float(_bisect_left(calendar, list_date))
        else:
            start_map[code] = np.nan
    starts = daily["code"].map(start_map).to_numpy(dtype="float64")
    positions = daily["trade_date"].map(calendar_pos).to_numpy(dtype="float64")
    daily["list_trading_days"] = np.where(
        np.isfinite(starts), positions - starts + 1.0, np.nan
    )
    return daily, list_dates


def _bisect_left(sequence: Sequence[str], value: str) -> int:
    low, high = 0, len(sequence)
    while low < high:
        middle = (low + high) // 2
        if sequence[middle] < value:
            low = middle + 1
        else:
            high = middle
    return low


def _daily_features(daily: pd.DataFrame) -> pd.DataFrame:
    """单票按日期升序的 B/C 日线特征 + 筹码成本递推。"""
    frame = daily.sort_values(["code", "trade_date"], kind="mergesort").reset_index(
        drop=True
    )

    amp5 = _roll_by_code(frame, "amplitude", 5, "mean", 5, 1)
    amp20 = _roll_by_code(frame, "amplitude", 20, "mean", 20, 1)
    turn5 = _roll_by_code(frame, "turnover_full", 5, "mean", 5, 1)
    turn60 = _roll_by_code(frame, "turnover_full", 60, "mean", 60, 1)

    frame["squeeze_amp_5_20"] = _safe_ratio(amp5, amp20)
    frame["squeeze_turn_5_60"] = _safe_ratio(turn5, turn60)

    ret = pd.to_numeric(frame["ret"], errors="coerce")
    frame["vol_20d"] = _roll_by_code(frame, "ret", 20, "std", 20, 1)

    two_day = (1.0 + ret) * (1.0 + _shift_by_code(frame, ret, -1)) - 1.0
    frame["_two_day"] = two_day
    frame["max_ret_20d"] = _roll_by_code(frame, "_two_day", 19, "max", 19, 2)

    window_sum = _roll_by_code(frame, "ret", 20, "sum", 20, 1)
    frame["_up"] = (ret > 0.0).astype("float64")
    frame["_down"] = (ret < 0.0).astype("float64")
    up_ratio = _roll_by_code(frame, "_up", 20, "sum", 20, 1)
    down_ratio = _roll_by_code(frame, "_down", 20, "sum", 20, 1)
    sign = np.sign(window_sum.to_numpy(dtype="float64"))
    frame["info_discreteness_20d"] = sign * (
        down_ratio.to_numpy(dtype="float64") / 20.0
        - up_ratio.to_numpy(dtype="float64") / 20.0
    )

    absolute = ret.abs()
    frame["_abs_ret"] = absolute
    path = _roll_by_code(frame, "_abs_ret", 20, "sum", 20, 1)
    close_prev = _shift_by_code(frame, frame["close"], 1)
    close_prev21 = _shift_by_code(frame, frame["close"], 21)
    numerator = (close_prev / close_prev21 - 1.0).abs()
    frame["path_eff_20d"] = numerator / (path + 1e-12)

    # 筹码成本递推：逐票、仅用当日及更早可见的 VWAP/换手。
    cost = np.full(len(frame), np.nan, dtype="float64")
    vwaps = pd.to_numeric(frame["daily_vwap_adj"], errors="coerce").to_numpy(
        dtype="float64"
    )
    turnovers = pd.to_numeric(frame["turnover_full"], errors="coerce").to_numpy(
        dtype="float64"
    )
    previous: float | None = None
    for _, group in frame.groupby("code", sort=False):
        previous = None
        for index in group.index:
            value = vwaps[index]
            if math.isfinite(value) and value > 0.0:
                if previous is None:
                    previous = value
                else:
                    tau = turnovers[index]
                    if math.isfinite(tau):
                        tau = min(1.0, max(0.0, float(tau)))
                        previous = (1.0 - tau) * previous + tau * value
            cost[index] = previous if previous is not None else np.nan
    frame["_cost"] = cost
    frame["_cost_prev"] = _shift_by_code(
        frame, pd.Series(cost, index=frame.index), 1
    )
    frame["_cost_prev2"] = _shift_by_code(
        frame, pd.Series(cost, index=frame.index), 2
    )
    frame["_prev_day_close"] = _shift_by_code(frame, frame["close"], 1)

    for column in (
        "squeeze_amp_5_20",
        "squeeze_turn_5_60",
        "vol_20d",
        "max_ret_20d",
        "info_discreteness_20d",
        "path_eff_20d",
    ):
        frame[column] = pd.to_numeric(frame[column], errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
    return frame


def _safe_ratio(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    num = pd.to_numeric(numerator, errors="coerce").to_numpy(dtype="float64")
    den = pd.to_numeric(denominator, errors="coerce").to_numpy(dtype="float64")
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where(den > 0.0, num / den, np.nan)
    return pd.Series(out, index=numerator.index, dtype="float64")


# ── 30m 摘要与 15 日窗口 ─────────────────────────────────────────────


def _month_paths(store_dir: Path, panel_end: str) -> list[Path]:
    if not store_dir.exists():
        raise FileNotFoundError(f"30m 存储目录不存在: {store_dir}")
    end_month = panel_end[:7]
    months: list[Path] = []
    for path in store_dir.glob("*.parquet"):
        stem = path.stem
        if len(stem) == 7 and stem[4] == "-" and stem[:4].isdigit() and stem <= end_month:
            months.append(path)
    if not months:
        raise FileNotFoundError(f"没有 <= {panel_end} 的月度分区: {store_dir}")
    return sorted(months)


def _summarize_month(frame: pd.DataFrame) -> pd.DataFrame:
    """一个月分区 → 每 (code, trade_date) 的 13:30 前统计 + 入场代理。"""
    if frame.empty:
        return pd.DataFrame()
    working = frame.copy()
    working["trade_date"] = working["trade_date"].astype(str).str.slice(0, 10)
    working["datetime"] = pd.to_datetime(working["datetime"], errors="coerce")
    working = working.dropna(subset=["datetime"])
    if "freq" in working.columns:
        working = working[working["freq"].astype(str).str.lower() == "30m"]
    if working.empty:
        return pd.DataFrame()

    clock = working["datetime"].dt.time
    morning = working.loc[clock <= CUTOFF].copy()
    if morning.empty:
        return pd.DataFrame()
    keys = ["code", "trade_date"]
    morning = morning.sort_values(keys + ["datetime"], kind="mergesort")

    base = morning.groupby(keys, sort=True).agg(
        n_bars=("close", "size"),
        day_open=("open", "first"),
        high_1330=("high", "max"),
        low_1330=("low", "min"),
        close_1330=("close", "last"),
        morning_volume=("volume", "sum"),
        morning_amount=("amount", "sum"),
    )
    with np.errstate(divide="ignore", invalid="ignore"):
        base["vwap_1330"] = base["morning_amount"] / base["morning_volume"]
    base["vwap_1330"] = base["vwap_1330"].replace([np.inf, -np.inf], np.nan)

    after = working.loc[clock > CUTOFF].copy()
    if after.empty:
        base["entry_vwap"] = base["close_1330"]
        base["entry_source"] = "close_1330"
        return base.reset_index()

    after["_time"] = after["datetime"].dt.time
    after = after.sort_values(keys + ["datetime"], kind="mergesort")
    exact = after[
        (after["_time"] >= ENTRY_START) & (after["_time"] <= ENTRY_END)
    ]
    if exact.empty:
        exact_vwap = pd.Series(dtype="float64")
    else:
        exact_group = exact.groupby(keys, sort=True).agg(
            amt=("amount", "sum"), vol=("volume", "sum")
        )
        with np.errstate(divide="ignore", invalid="ignore"):
            exact_vwap = (exact_group["amt"] / exact_group["vol"]).replace(
                [np.inf, -np.inf], np.nan
            )

    covering = after[after["_time"] <= ENTRY_LAST_BAR]
    if covering.empty:
        cover_vwap = pd.Series(dtype="float64")
    else:
        first = covering.groupby(keys, sort=True).first()
        with np.errstate(divide="ignore", invalid="ignore"):
            cover_vwap = (first["amount"] / first["volume"]).replace(
                [np.inf, -np.inf], np.nan
            )

    entry = exact_vwap.reindex(base.index)
    fallback = cover_vwap.reindex(base.index)
    base["entry_vwap"] = entry.fillna(fallback).fillna(base["close_1330"])
    source = pd.Series("close_1330", index=base.index, dtype="object")
    source.loc[fallback.notna()] = "first_bar_le_1400_vwap"
    source.loc[entry.notna()] = "window_1335_1345_vwap"
    base["entry_source"] = source
    base.loc[base["entry_vwap"] <= 0.0, "entry_vwap"] = np.nan
    return base.reset_index()


def _bar_part(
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


def _intraday_window_features(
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


def _load_30m(
    store_dir: Path,
    panel_end: str,
    phase1_oos_guard: str | None,
    code_pos: Mapping[str, int],
    factor_frame: pd.DataFrame,
    n_codes: int,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    summaries: list[pd.DataFrame] = []
    bar_parts: list[pd.DataFrame] = []
    for path in _month_paths(store_dir, panel_end):
        frame = pd.read_parquet(path)
        if frame.empty:
            continue
        frame = frame.copy()
        frame["code"] = frame["code"].astype(str)
        frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
        keep = frame["trade_date"] <= panel_end
        if phase1_oos_guard is not None:
            keep &= frame["trade_date"] < phase1_oos_guard
        if "freq" in frame.columns:
            keep &= frame["freq"].astype(str).str.lower() == "30m"
        frame = frame.loc[keep]
        if frame.empty:
            continue
        frame = frame[frame["code"].astype(str).isin(set(code_pos))]
        summary = _summarize_month(frame)
        if not summary.empty:
            summaries.append(summary)
        bars = _bar_part(frame, code_pos, factor_frame)
        if not bars.empty:
            bar_parts.append(bars)

    summary_frame = (
        pd.concat(summaries, ignore_index=True) if summaries else pd.DataFrame()
    )
    bars = pd.concat(bar_parts, ignore_index=True) if bar_parts else pd.DataFrame()
    windows = _intraday_window_features(bars, n_codes)
    return summary_frame, windows


# ── 截面特征块 ────────────────────────────────────────────────────────


def _matrix(
    values: np.ndarray,
    date_pos: np.ndarray,
    code_pos: np.ndarray,
    shape: tuple[int, int],
) -> np.ndarray:
    out = np.full(shape, np.nan, dtype="float64")
    out[date_pos, code_pos] = values
    return out


def _row_nanmean(matrix: np.ndarray) -> np.ndarray:
    valid = np.isfinite(matrix)
    count = valid.sum(axis=1)
    total = np.where(valid, matrix, 0.0).sum(axis=1)
    return np.divide(
        total, count, out=np.full(matrix.shape[0], np.nan), where=count > 0
    )


def _shift_matrix(matrix: np.ndarray, periods: int) -> np.ndarray:
    out = np.full_like(matrix, np.nan)
    if periods > 0 and periods < matrix.shape[0]:
        out[periods:] = matrix[:-periods]
    elif periods < 0 and -periods < matrix.shape[0]:
        out[:periods] = matrix[-periods:]
    return out


def _peer_matrix(
    returns: np.ndarray,
    close: np.ndarray,
    close_1330: np.ndarray,
    dates: Sequence[str],
) -> np.ndarray:
    """同僚牵引：逐日向量化相关矩阵 + Top-10 加权 2 日收益差。"""
    n_dates, n_codes = returns.shape
    out = np.full((n_dates, n_codes), np.nan, dtype="float64")
    close_two_back = _shift_matrix(close, 2)
    row_returns = close_1330 / close_two_back - 1.0
    top_k = min(PEER_TOP_K, max(n_codes - 1, 1))

    for position in range(60, n_dates):
        window = returns[position - 60 : position].astype("float32", copy=False)
        finite = np.isfinite(window)
        count = finite.sum(axis=0)
        if not (count >= 1).any():
            continue
        total = np.where(finite, window, 0.0).sum(axis=0)
        means = np.divide(
            total, count, out=np.zeros(n_codes), where=count > 0
        )
        centred = np.where(finite, window - means, 0.0)
        variance = (centred * centred).sum(axis=0) / np.maximum(count, 1)
        std = np.sqrt(variance)
        z = np.divide(
            centred,
            std,
            out=np.zeros_like(centred),
            where=np.isfinite(std) & (std > 0.0),
        ).astype("float32", copy=False)

        overlap = (finite.astype("float32").T @ finite.astype("float32"))
        product = z.T @ z
        with np.errstate(divide="ignore", invalid="ignore"):
            corr = product / overlap
        corr = np.where(np.isfinite(corr), corr, 0.0)
        np.fill_diagonal(corr, 1.0)
        valid = (overlap >= PEER_MIN_PERIODS) & (corr >= PEER_MIN_CORR)
        np.fill_diagonal(valid, False)
        corr = np.where(valid, corr, -np.inf)

        if top_k <= 0:
            continue
        top_index = np.argpartition(-corr, top_k - 1, axis=1)[:, :top_k]
        weights = np.take_along_axis(corr, top_index, axis=1)
        weights = np.where(np.isfinite(weights) & (weights > 0.0), weights, 0.0)
        peer_return = row_returns[position][top_index]
        usable = np.isfinite(peer_return) & (weights > 0.0)
        weight_sum = np.where(usable, weights, 0.0).sum(axis=1)
        weighted = np.where(usable, weights * peer_return, 0.0).sum(axis=1)
        peer_mean = np.divide(
            weighted, weight_sum, out=np.full(n_codes, np.nan), where=weight_sum > 0
        )
        values = peer_mean - row_returns[position]
        out[position] = np.where(
            np.isfinite(row_returns[position]) & np.isfinite(values), values, np.nan
        )
    return out


def _industry_leader_matrix(
    excess: np.ndarray,
    amount5: np.ndarray,
    return3: np.ndarray,
    eligible: np.ndarray,
    industry_codes: np.ndarray,
    dates: Sequence[str],
) -> np.ndarray:
    """行业龙头溢出：组内 >=5 只可交易股，Top3 成交额 ∪ Top3 3 日涨幅。"""
    n_dates, n_codes = excess.shape
    out = np.full((n_dates, n_codes), np.nan, dtype="float64")
    groups: dict[int, np.ndarray] = {}
    for label in np.unique(industry_codes[industry_codes >= 0]):
        groups[int(label)] = np.flatnonzero(industry_codes == label)

    for position in range(n_dates):
        row_excess = excess[position]
        row_amount = amount5[position]
        row_return = return3[position]
        row_eligible = eligible[position]
        for indices in groups.values():
            if indices.size < 5:
                continue
            valid = (
                row_eligible[indices]
                & np.isfinite(row_excess[indices])
            )
            if valid.sum() < 5:
                continue
            group_mean = float(np.nanmean(row_excess[indices][valid]))
            group_excess = row_excess[indices] - group_mean

            amount_valid = valid & np.isfinite(row_amount[indices])
            return_valid = valid & np.isfinite(row_return[indices])
            leaders: list[int] = []
            if amount_valid.any():
                order = np.argsort(-row_amount[indices][amount_valid], kind="stable")
                leaders.extend(indices[amount_valid][order[:3]].tolist())
            if return_valid.any():
                order = np.argsort(-row_return[indices][return_valid], kind="stable")
                leaders.extend(indices[return_valid][order[:3]].tolist())
            if not leaders:
                continue
            leader_idx = np.unique(np.array(leaders, dtype="int64"))
            leader_excess = group_excess[np.searchsorted(indices, leader_idx)]
            leader_excess = leader_excess[np.isfinite(leader_excess)]
            if leader_excess.size == 0:
                continue
            spread = float(leader_excess.mean()) - group_excess
            out[position, indices] = np.where(
                np.isfinite(group_excess), spread, np.nan
            )
    return out


def _residual_matrix(
    returns: np.ndarray,
    industry_codes: np.ndarray,
    dates: Sequence[str],
) -> np.ndarray:
    """60 日 OLS（截距 + 市场 EW + 行业 EW）残差在 [T-20, T-5] 的累计。"""
    n_dates, n_codes = returns.shape
    out = np.full((n_dates, n_codes), np.nan, dtype="float64")

    frame = pd.DataFrame(returns, index=pd.Index(dates), columns=range(n_codes))
    market = pd.Series(_row_nanmean(returns), index=frame.index)

    industry_ew = np.full_like(returns, np.nan)
    groups: dict[int, np.ndarray] = {}
    for label in np.unique(industry_codes[industry_codes >= 0]):
        groups[int(label)] = np.flatnonzero(industry_codes == label)
    for indices in groups.values():
        industry_ew[:, indices] = _row_nanmean(returns[:, indices])[:, None]

    sum_60 = frame.rolling(60, min_periods=60).sum().shift(1)
    sum_60_market = (
        frame.mul(market, axis=0).rolling(60, min_periods=60).sum().shift(1)
    )
    sum_60_industry = (
        frame.mul(pd.DataFrame(industry_ew, index=frame.index), axis=0)
        .rolling(60, min_periods=60)
        .sum()
        .shift(1)
    )

    sum_16 = frame.rolling(16, min_periods=16).sum().shift(5)
    market_16 = market.rolling(16, min_periods=16).sum().shift(5)

    sum_60 = sum_60.to_numpy(dtype="float64")
    sum_60_market = sum_60_market.to_numpy(dtype="float64")
    sum_60_industry = sum_60_industry.to_numpy(dtype="float64")
    sum_16 = sum_16.to_numpy(dtype="float64")
    market_16 = market_16.to_numpy(dtype="float64")

    for indices in groups.values():
        if indices.size == 0:
            continue
        g = industry_ew[:, indices[0]]
        g_series = pd.Series(g, index=frame.index)
        sm = market.rolling(60, min_periods=60).sum().shift(1).to_numpy()
        sg = g_series.rolling(60, min_periods=60).sum().shift(1).to_numpy()
        smm = (market * market).rolling(60, min_periods=60).sum().shift(1).to_numpy()
        sgg = (g_series * g_series).rolling(60, min_periods=60).sum().shift(1).to_numpy()
        smg = (market * g_series).rolling(60, min_periods=60).sum().shift(1).to_numpy()

        design = np.full((n_dates, 3, 3), np.nan, dtype="float64")
        design[:, 0, 0] = 60.0
        design[:, 0, 1] = design[:, 1, 0] = sm
        design[:, 0, 2] = design[:, 2, 0] = sg
        design[:, 1, 1] = smm
        design[:, 1, 2] = design[:, 2, 1] = smg
        design[:, 2, 2] = sgg

        xtx_inv = np.full((n_dates, 3, 3), np.nan, dtype="float64")
        for position in range(n_dates):
            matrix = design[position]
            if not np.isfinite(matrix).all():
                continue
            try:
                xtx_inv[position] = np.linalg.inv(matrix)
            except np.linalg.LinAlgError:
                continue

        xty = np.stack(
            [
                sum_60[:, indices],
                sum_60_market[:, indices],
                sum_60_industry[:, indices],
            ],
            axis=2,
        )
        if not np.isfinite(xty).any():
            continue
        beta = np.einsum("pij,pkj->pki", xtx_inv, xty)
        residual = (
            sum_16[:, indices]
            - beta[:, :, 0] * 16.0
            - beta[:, :, 1] * market_16[:, None]
            - beta[:, :, 2] * g_series.rolling(16, min_periods=16).sum().shift(5).to_numpy()[:, None]
        )
        out[:, indices] = np.where(np.isfinite(residual), residual, np.nan)
    return out


# ── 标签与中性化 ──────────────────────────────────────────────────────


def _winsorize(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce").dropna()
    if len(values) < WINSOR_MIN_OBS:
        return series
    lower = float(values.quantile(0.01))
    upper = float(values.quantile(0.99))
    if not (np.isfinite(lower) and np.isfinite(upper)) or lower >= upper:
        return series
    return series.clip(lower, upper)


def _zscore(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce")
    mask = values.notna()
    count = int(mask.sum())
    if count < 2:
        return pd.Series(np.nan, index=series.index, dtype="float64")
    mean = float(values[mask].mean())
    std = float(values[mask].std(ddof=1))
    if not math.isfinite(std) or std <= 1e-12:
        out = pd.Series(np.nan, index=series.index, dtype="float64")
        out[mask] = 0.0
        return out
    return (values - mean) / std


def _midrank(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce")
    count = int(values.notna().sum())
    if count < 2:
        return pd.Series(np.nan, index=series.index, dtype="float64")
    rank = values.rank(method="average")
    return (rank - 1.0) / (count - 1.0)


def _add_labels(panel: pd.DataFrame, horizons: Sequence[int]) -> pd.DataFrame:
    panel = panel.copy()
    for horizon in horizons:
        exit_adj = panel.groupby("code", sort=False)["entry_adj"].shift(-horizon)
        raw = exit_adj / panel["entry_adj"] - 1.0
        raw = raw.where(np.isfinite(raw) & (raw <= 10.0) & (raw >= -0.999))
        panel[f"r_{horizon}"] = raw

        excess = raw.where(panel["eligible"])
        mean = excess.groupby(panel["trade_date"]).transform("mean")
        excess = excess - mean
        excess = excess.groupby(panel["trade_date"]).transform(_winsorize)
        panel[f"r_ex_{horizon}"] = excess
        panel[f"L_zscore_excess_{horizon}"] = excess.groupby(
            panel["trade_date"]
        ).transform(_zscore)
        panel[f"L_rank_{horizon}"] = excess.groupby(panel["trade_date"]).transform(
            _midrank
        )
    return panel


def add_neutralized_columns(
    panel: pd.DataFrame,
    features: Sequence[str] | None = None,
    size_col: str = "ln_float_mv",
    industry_col: str = "industry",
    vol_col: str = "vol_20d",
) -> pd.DataFrame:
    """逐日截面 OLS 残差化：``[1, ln_float_mv, 行业哑变量, vol_20d]``。

    仅追加 ``{feature}_orth`` 列，不改写原始特征；有效行 <30 或矩阵退化时保持 NaN。
    """
    out = panel.copy()
    names = list(features) if features is not None else [
        name for name in V7_FEATURES if name in out.columns
    ]
    for name in names:
        out[f"{name}_orth"] = np.nan

    if out.empty or not names:
        return out
    if size_col not in out.columns or vol_col not in out.columns:
        return out

    for _, index in out.groupby("trade_date", sort=False).groups.items():
        block = out.loc[index]
        size = pd.to_numeric(block[size_col], errors="coerce").to_numpy(dtype="float64")
        vol = pd.to_numeric(block[vol_col], errors="coerce").to_numpy(dtype="float64")
        industry = block[industry_col].astype(str) if industry_col in block else pd.Series(
            UNKNOWN_INDUSTRY, index=block.index
        )
        dummies = pd.get_dummies(industry, drop_first=True, dtype="float64")
        base = np.column_stack(
            [np.ones(len(block)), size, vol, dummies.to_numpy(dtype="float64")]
        )
        base_valid = np.isfinite(base).all(axis=1)
        if base_valid.sum() < MIN_CS_ROWS:
            continue

        for name in names:
            values = pd.to_numeric(block[name], errors="coerce").to_numpy(
                dtype="float64"
            )
            mask = base_valid & np.isfinite(values)
            if int(mask.sum()) < MIN_CS_ROWS:
                continue
            matrix = base[mask]
            try:
                beta, *_ = np.linalg.lstsq(matrix, values[mask], rcond=None)
            except np.linalg.LinAlgError:
                continue
            residual = np.full(len(block), np.nan, dtype="float64")
            residual[mask] = values[mask] - matrix @ beta
            out.loc[index, f"{name}_orth"] = residual
    return out


# ── 面板装配 ──────────────────────────────────────────────────────────


def build_panel(
    store_dir: str | Path = DEFAULT_STORE_DIR,
    daily_cache: str | Path = DEFAULT_DAILY_CACHE,
    xdxr_cache: str | Path = DEFAULT_XDXR_CACHE,
    industry_dir: str | Path = DEFAULT_INDUSTRY_DIR,
    analysis_start: str = DEFAULT_ANALYSIS_START,
    panel_end: str = DEFAULT_PANEL_END,
    horizons: Sequence[int] = DEFAULT_HORIZONS,
    limit: int = 0,
    phase1_oos_guard: str | None = None,
    include_cross_sectional: bool = True,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """装配 v7 逐股逐日面板；只读固定资产，不写文件。"""
    daily_path = Path(daily_cache)
    xdxr_path = Path(xdxr_cache)
    store_path = Path(store_dir)
    start = _norm_date(analysis_start) or analysis_start
    end = _norm_date(panel_end) or panel_end
    guard = _norm_date(phase1_oos_guard) if phase1_oos_guard is not None else None

    payload = _load_json(daily_path)
    symbols: Mapping[str, Any] = payload.get("symbols") or {}
    masks_raw: Mapping[str, Any] = payload.get("masks") or {}
    xdxr_codes: Mapping[str, Any] = (
        (_load_json(xdxr_path).get("codes") or {})
        if xdxr_path.exists()
        else {}
    )

    codes = sorted(str(code) for code in symbols)
    if limit and limit > 0:
        codes = codes[: int(limit)]
    if not codes:
        raise ValueError("日线缓存没有可用 symbols")

    daily, list_dates = _daily_universe(symbols, xdxr_codes, codes, end)
    if daily.empty:
        raise ValueError("没有可用的日线序列")

    daily = _daily_features(daily)
    codes_all = sorted(daily["code"].unique())
    code_pos = {code: index for index, code in enumerate(codes_all)}

    try:
        industry_map = load_industry_map(industry_dir)
        code_to_industry = dict(industry_map.code_to_name)
        industry_source = industry_map.source
        industry_pit_note = industry_map.pit_note
    except (FileNotFoundError, OSError):
        code_to_industry = {}
        industry_source = "unavailable"
        industry_pit_note = "行业快照缺失；行业相关特征记为 NaN"

    summary, windows = _load_30m(
        store_path,
        end,
        guard,
        code_pos,
        daily[["code", "trade_date", "adj_factor"]],
        len(codes_all),
    )

    window = daily[(daily["trade_date"] >= start) & (daily["trade_date"] <= end)].copy()
    if guard is not None:
        window = window[window["trade_date"] < guard].copy()
    if window.empty:
        raise ValueError("分析窗口内没有日线行")
    if not summary.empty:
        window = window.merge(summary, on=["code", "trade_date"], how="left")
    else:
        for column in (
            "n_bars",
            "day_open",
            "high_1330",
            "low_1330",
            "close_1330",
            "morning_volume",
            "morning_amount",
            "entry_vwap",
            "entry_source",
        ):
            window[column] = np.nan

    window = window.sort_values(["code", "trade_date"], kind="mergesort").reset_index(
        drop=True
    )

    window["industry"] = window["code"].map(code_to_industry).fillna(UNKNOWN_INDUSTRY)
    window["name"] = window["code"].map(
        {code: str((symbols.get(code) or {}).get("name") or "") for code in codes_all}
    )
    window["is_st"] = window["name"].str.upper().str.contains("ST", regex=False)
    window["limit_pct"] = window["code"].map(_limit_pct).astype("float64")

    mask_sets: dict[str, set[str]] = {}
    for code, payload_entry in masks_raw.items():
        if not isinstance(payload_entry, Mapping):
            continue
        dates = {_norm_date(item) for item in payload_entry.get("dates") or []}
        mask_sets[str(code)] = {day for day in dates if day}
    masked_values = np.zeros(len(window), dtype=bool)
    code_values = window["code"].to_numpy()
    date_values = window["trade_date"].to_numpy()
    for code, dates in mask_sets.items():
        if not dates:
            continue
        selected = (code_values == code) & np.isin(date_values, list(dates))
        masked_values |= selected
    window["masked"] = masked_values

    adj = pd.to_numeric(window["adj_factor"], errors="coerce").fillna(1.0)
    entry = pd.to_numeric(window["entry_vwap"], errors="coerce")
    entry_adj = entry * adj
    from_close = window["entry_source"].eq("close_1330")
    entry_adj = entry_adj.where(~from_close, window["close_1330"])
    window["entry_adj"] = entry_adj.where(entry_adj >= 0.01)

    with np.errstate(divide="ignore", invalid="ignore"):
        window["turnover_1330"] = window["morning_volume"] / window["float_shares"]
        window["pct_1330"] = window["close_1330"] / window["prev_close"] - 1.0
        window["ln_float_mv"] = np.log(
            window["close_1330"] * window["float_shares"]
        )
    window["turnover_1330"] = window["turnover_1330"].replace(
        [np.inf, -np.inf], np.nan
    )
    window["ln_float_mv"] = window["ln_float_mv"].replace(
        [np.inf, -np.inf], np.nan
    )

    eligible = (
        (~window["is_st"].fillna(False))
        & (~window["masked"].fillna(False))
        & (pd.to_numeric(window["morning_amount"], errors="coerce").fillna(0.0) > 0.0)
        & (pd.to_numeric(window["n_bars"], errors="coerce").fillna(0.0) >= 3.0)
        & (pd.to_numeric(window["entry_vwap"], errors="coerce") >= 0.01)
        & (pd.to_numeric(window["prev_close"], errors="coerce") > 0.0)
        & (pd.to_numeric(window["list_trading_days"], errors="coerce") >= MIN_LIST_TRADING_DAYS)
        & (
            pd.to_numeric(window["pct_1330"], errors="coerce")
            < 0.7 * pd.to_numeric(window["limit_pct"], errors="coerce")
        )
    )
    window["eligible"] = eligible.fillna(False)
    window["tier_amt65"] = window["eligible"] & (
        pd.to_numeric(window["morning_amount"], errors="coerce") >= 65_000_000.0
    )
    window["tier_amt130"] = window["eligible"] & (
        pd.to_numeric(window["morning_amount"], errors="coerce") >= 130_000_000.0
    )

    # B: 13:30 收益异动（分母下限为当日可交易股的截面 P10 波动）。
    p10 = (
        window.loc[window["eligible"]]
        .groupby("trade_date")["vol_20d"]
        .quantile(0.10)
    )
    window["_p10_sigma"] = window["trade_date"].map(p10)
    denominator = np.maximum(
        pd.to_numeric(window["vol_20d"], errors="coerce").to_numpy(dtype="float64"),
        pd.to_numeric(window["_p10_sigma"], errors="coerce").to_numpy(dtype="float64"),
    )
    ret_1330 = pd.to_numeric(window["pct_1330"], errors="coerce").to_numpy(
        dtype="float64"
    )
    with np.errstate(divide="ignore", invalid="ignore"):
        surprise = np.where(denominator > 0.0, ret_1330 / denominator, np.nan)
    window["ret_surprise_1330"] = np.where(
        np.isfinite(surprise), surprise, np.nan
    )

    # B: 13:30 换手异常（同一股票过去 20 日 09:30-13:30 换手）。
    mean_turn = _roll_by_code(window, "turnover_1330", 20, "mean", 20, 1)
    std_turn = _roll_by_code(window, "turnover_1330", 20, "std", 20, 1)
    window["turn_surprise_1330"] = _safe_ratio(
        pd.to_numeric(window["turnover_1330"], errors="coerce")
        - pd.to_numeric(mean_turn, errors="coerce"),
        pd.to_numeric(std_turn, errors="coerce"),
    )

    # A: 筹码成本线（仅 T-1 及更早成本）。
    with np.errstate(divide="ignore", invalid="ignore"):
        level = window["close_1330"] / window["_cost_prev"] - 1.0
        level_t1 = window["_prev_day_close"] / window["_cost_prev2"] - 1.0
    window["cost_anchor_level_60d"] = level
    window["cost_anchor_cross_60d"] = level - level_t1

    # C: 15 日 30m 窗口。
    for name in ("smart_money_q_15d", "vol_surge_ret_15d"):
        window[name] = np.nan
    if windows["dates"].size:
        date_to_row = {
            int(value): index for index, value in enumerate(windows["dates"])
        }
        panel_dates = (
            window["trade_date"].str.replace("-", "", regex=False).astype("int64")
        )
        rows = panel_dates.map(date_to_row).to_numpy(dtype="float64")
        columns = pd.Index(window["code"]).map(code_pos).to_numpy(dtype="float64")
        valid = np.isfinite(rows) & np.isfinite(columns)
        row_index = np.where(valid, rows, 0).astype("int64")
        column_index = np.where(valid, columns, 0).astype("int64")
        for name in ("smart_money_q_15d", "vol_surge_ret_15d"):
            matrix = windows[name]
            values = matrix[row_index, column_index]
            window[name] = np.where(valid, values, np.nan)

    # A: 截面联动块。
    for name in V7_A_FEATURES:
        window[name] = np.nan
    if include_cross_sectional and len(codes_all) >= 2:
        dates_all = sorted(daily["trade_date"].unique())
        date_index = {day: index for index, day in enumerate(dates_all)}
        daily_dates = daily["trade_date"].to_numpy()
        daily_codes = daily["code"].to_numpy()
        daily_date_pos = np.array([date_index[day] for day in daily_dates], dtype="int64")
        daily_code_pos = pd.Index(daily_codes).map(code_pos).to_numpy(dtype="int64")
        shape = (len(dates_all), len(codes_all))

        returns = _matrix(
            pd.to_numeric(daily["ret"], errors="coerce").to_numpy(dtype="float64"),
            daily_date_pos,
            daily_code_pos,
            shape,
        )
        close = _matrix(
            pd.to_numeric(daily["close"], errors="coerce").to_numpy(dtype="float64"),
            daily_date_pos,
            daily_code_pos,
            shape,
        )
        amount = _matrix(
            pd.to_numeric(daily["amount"], errors="coerce").to_numpy(dtype="float64"),
            daily_date_pos,
            daily_code_pos,
            shape,
        )

        panel_date_pos = np.array(
            [date_index[day] for day in window["trade_date"]], dtype="int64"
        )
        panel_code_pos = pd.Index(window["code"]).map(code_pos).to_numpy(dtype="int64")
        close_1330 = _matrix(
            pd.to_numeric(window["close_1330"], errors="coerce").to_numpy(
                dtype="float64"
            ),
            panel_date_pos,
            panel_code_pos,
            shape,
        )
        eligible_matrix = np.zeros(shape, dtype=bool)
        eligible_matrix[panel_date_pos, panel_code_pos] = window["eligible"].to_numpy()

        # 稳定整数标签（不依赖 dict 顺序，便于重复运行）。
        industry_names = pd.Series(
            [code_to_industry.get(code, UNKNOWN_INDUSTRY) for code in codes_all]
        )
        industry_codes = pd.factorize(industry_names, sort=True)[0].astype("int64")

        peer = _peer_matrix(returns, close, close_1330, dates_all)

        close_two_back = _shift_matrix(close, 2)
        close_one = _shift_matrix(close, 1)
        close_four = _shift_matrix(close, 4)
        with np.errstate(divide="ignore", invalid="ignore"):
            excess = close_1330 / close_two_back - 1.0
            return3 = close_one / close_four - 1.0
        amount5_frame = pd.DataFrame(amount, index=pd.Index(dates_all))
        amount5 = (
            amount5_frame.rolling(5, min_periods=5).mean().shift(1).to_numpy()
        )
        leader = _industry_leader_matrix(
            excess, amount5, return3, eligible_matrix, industry_codes, dates_all
        )
        residual = _residual_matrix(returns, industry_codes, dates_all)

        window["peer_traction_1330"] = peer[panel_date_pos, panel_code_pos]
        window["ind_leader_spread_1330"] = leader[panel_date_pos, panel_code_pos]
        window["res_mom_20_5"] = residual[panel_date_pos, panel_code_pos]

    window = _add_labels(window, horizons)

    for name in V7_FEATURES + ANCHOR_FEATURES:
        window[name] = pd.to_numeric(window.get(name), errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )

    ordered = [column for column in PANEL_COLUMNS if column in window.columns]
    extra_labels = [
        column
        for horizon in horizons
        for column in (
            f"r_{horizon}",
            f"r_ex_{horizon}",
            f"L_zscore_excess_{horizon}",
            f"L_rank_{horizon}",
        )
        if column in window.columns
    ]
    panel = window[ordered + extra_labels].copy()

    coverage = {}
    eligible_mask = panel["eligible"].fillna(False)
    denominator_rows = int(eligible_mask.sum())
    for name in V7_FEATURES + ANCHOR_FEATURES:
        if denominator_rows:
            coverage[name] = float(panel.loc[eligible_mask, name].notna().mean())
        else:
            coverage[name] = 0.0

    entry_counts = (
        panel["entry_source"].fillna("missing").value_counts().to_dict()
        if "entry_source" in panel.columns
        else {}
    )
    meta: dict[str, Any] = {
        "route": "30m",
        "store_dir": str(store_path),
        "daily_cache": str(daily_path),
        "xdxr_cache": str(xdxr_path),
        "industry_dir": str(industry_dir),
        "industry_source": industry_source,
        "industry_pit_note": industry_pit_note,
        "analysis_start": start,
        "panel_end": end,
        "phase1_oos_guard": guard,
        "limit": int(limit),
        "horizons": [int(value) for value in horizons],
        "n_codes": int(panel["code"].nunique()),
        "n_rows": int(len(panel)),
        "n_dates": int(panel["trade_date"].nunique()),
        "eligible_rows": denominator_rows,
        "entry_source_counts": {str(key): int(value) for key, value in entry_counts.items()},
        "entry_proxy": "13:35-13:45 VWAP if present else first bar <=14:00 VWAP else 13:30 close",
        "n_eligible": denominator_rows,
        "feature_coverage": coverage,
        "disclosures": DISCLOSURES,
    }
    return panel.reset_index(drop=True), meta
