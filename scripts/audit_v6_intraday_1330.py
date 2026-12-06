#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v6 Phase 1/2：13:30 截断特征审计（离线，零 LLM，零生产写入）。

口径源：``docs/got/plans/GOT_V6_INTRADAY_1330_PREREGISTRATION.md``。

研究路由：**30m**（``data/_intraday_30m/YYYY-MM.parquet``）。
- 特征只用 ``datetime.time() <= 13:30`` 的 bar；
- 30m 数据在 13:35–13:45 没有独立 bar，入场价用「截断后第一根且
  结束时间 <= 14:00」的 bar VWAP 代理（该 bar 区间覆盖 13:30–14:00，
  包含 13:35–13:45），代理口径写入输出 meta；
- 若存在 13:35–13:45 的 bar（5m 路由），优先用该窗口 VWAP。

Phase 1：Discovery 单因子体检 + Gate 1。
Phase 2：封存 OOS 扩展窗口 WF（需 ``--phase 2 --allow-oos``）。

硬隔离：
- ``phase == 2`` 且无 ``--allow-oos`` → 退出码 2；
- Phase 1 的选样/标签日期严格 ``< oos_start``，且丢弃发现期最后
  ``max(horizons)`` 个交易日（embargo）。
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import os
import sys
from datetime import date as _date
from datetime import time as dtime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.v6 import features as F  # noqa: E402
from src.got.v6 import nav  # noqa: E402
from src.got.v6.store import CUTOFF, ENTRY_END, ENTRY_START  # noqa: E402
from src.got.v6.xdxr import (  # noqa: E402
    build_pit_float_shares,
    list_date_from_finance,
    parse_share_events,
)

DEFAULT_STORE_DIR = "data/_intraday_30m"
DEFAULT_DAILY_CACHE = "data/_replay/stock_ohlcv_cache_all_2024_2026.json"
DEFAULT_XDXR_CACHE = "data/_replay/v6_xdxr_events.json"
DEFAULT_OUT = "data/_replay/v6_intraday_1330_phase1.json"
DEFAULT_DISCOVERY_END = "2025-12-31"
DEFAULT_OOS_START = "2026-01-01"
DEFAULT_OOS_END = "2026-11-09"
DEFAULT_HORIZONS = "5,10,15"

GATE_IC = 0.025
GATE_COST_MULTIPLE = 1.5
GATE_SUBFOLDS = 3
GATE_SUBFOLD_AGREE = 2
GATE_MAX_ABS_CORR = 0.60
ROUND_TRIP_COST = 0.002
TRADING_DAYS = 252.0
MIN_LIST_TRADING_DAYS = 60

# 特征族冻结清单（预注册 §4）。
FEATURE_FAMILIES: dict[int, list[str]] = {
    1: [
        "ret_overnight",
        "ret_intraday_1330",
        "vol_ratio_1330",
        "vwap_dev_1330",
        "pm_open_strength",
    ],
    2: [
        "dde_proxy_1330",
        "dde_proxy_5d",
        "dde_proxy_10d",
        "dde_price_div_5d",
    ],
    3: [
        "smart_money_spread_5d",
        "smart_money_spread_10d",
        "pv_corr_5m_10d",
        "rskew_5m_10d",
        "down_vol_ratio_10d",
    ],
    4: [
        "turn_1330",
        "abn_turn_5_60",
        "turn_cv_20d",
        "ln_float_mv",
        "vol_20d",
    ],
    5: [
        "chip_cost_dev_1330",
        "chip_profit_ratio_20d",
        "ideal_rev_turn_20d",
        "ideal_rev_amp_20d",
        "roll_overnight_10d",
        "roll_intraday_10d",
        "overnight_intraday_diff_10d",
        "ma_conv_5_20_60",
        "amihud_20d",
        "amihud_chg_5_20",
    ],
}

FEATURE_TO_FAMILY = {
    feature: family for family, items in FEATURE_FAMILIES.items() for feature in items
}
ALL_FEATURES = [feature for family in sorted(FEATURE_FAMILIES) for feature in FEATURE_FAMILIES[family]]


# ── 基础工具 ──────────────────────────────────────────────────────────


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(_clean(payload), ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _clean(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, np.floating):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, Mapping):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, (pd.Timestamp, _date)):
        return str(value)[:10]
    return str(value)


def _resolve(path_text: str) -> Path:
    path = Path(path_text)
    return path if path.is_absolute() else ROOT / path


def _norm_date(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    stamp = pd.to_datetime(text, errors="coerce")
    if pd.isna(stamp):
        return None
    return stamp.strftime("%Y-%m-%d")


def _shift_date(day: str, delta_days: int) -> str:
    stamp = pd.Timestamp(day) + pd.Timedelta(days=delta_days)
    return stamp.strftime("%Y-%m-%d")


def _limit_pct(code: str) -> float:
    core = str(code).strip().upper()
    if core[:2] in ("SH", "SZ", "BJ"):
        core = core[2:]
    core = core.split(".")[0]
    if core.startswith(("688", "689")):
        return 0.20
    if core.startswith(("300", "301")):
        return 0.20
    if core.startswith(("8", "4", "92")):
        return 0.30
    return 0.10


def _mean_or_none(values: Sequence[float | None]) -> float | None:
    numbers = [value for value in values if value is not None and math.isfinite(value)]
    if not numbers:
        return None
    return float(sum(numbers) / len(numbers))


# ── 日线 / XDXR 载入 ─────────────────────────────────────────────────


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _daily_frame(symbol: Mapping[str, Any], panel_end: str) -> pd.DataFrame:
    """日线缓存单票 → 同口径复权日线（不晚于 ``panel_end``）。"""
    rows = symbol.get("raw") or []
    factors: dict[str, float] = {}
    for item in symbol.get("adj_factor") or []:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        day = _norm_date(item[0])
        number = F._finite(item[1])
        if day is not None and number is not None and number > 0:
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
            opening, high, low, close = (float(row[1]), float(row[2]), float(row[3]), float(row[4]))
            volume, amount = float(row[5]), float(row[6])
        except (TypeError, ValueError):
            continue
        factor = factors.get(day, last_factor)
        if not math.isfinite(factor) or factor <= 0:
            factor = last_factor
        last_factor = factor
        records.append(
            {
                "trade_date": day,
                "open_raw": opening,
                "high_raw": high,
                "low_raw": low,
                "close_raw": close,
                "volume": volume,
                "amount": amount,
                "adj_factor": factor,
                "open": opening * factor,
                "high": high * factor,
                "low": low * factor,
                "close": close * factor,
            }
        )
    if not records:
        return pd.DataFrame()
    frame = pd.DataFrame.from_records(records).sort_values("trade_date").reset_index(drop=True)
    frame["prev_close"] = frame["close"].shift(1)
    frame["ret"] = frame["close"] / frame["prev_close"] - 1.0
    frame["amplitude"] = (frame["high"] - frame["low"]) / frame["prev_close"]
    # 日线缓存 volume 单位为「手」（100 股）；分钟 bar 的 volume 已是股。
    frame["volume_shares"] = frame["volume"] * 100.0
    with np.errstate(divide="ignore", invalid="ignore"):
        frame["daily_vwap_adj"] = (
            frame["amount"] / frame["volume_shares"] * frame["adj_factor"]
        )
    frame.loc[~np.isfinite(frame["daily_vwap_adj"]), "daily_vwap_adj"] = np.nan
    return frame


def _attach_pit_shares(
    frame: pd.DataFrame,
    code: str,
    xdxr_entry: Mapping[str, Any] | None,
) -> tuple[pd.DataFrame, str | None]:
    """按 XDXR 股本事件（2/3/5/9）向前填充 PIT 流通股本。"""
    if frame.empty:
        return frame, None
    entry = xdxr_entry or {}
    # 新缓存写 "xdxr"（全量原始行）；旧缓存只有 "cat5"，按 legacy 兼容读取。
    raw_rows = entry.get("xdxr")
    if raw_rows is None:
        raw_rows = entry.get("cat5")
    events = parse_share_events(raw_rows or [])
    dates = list(frame["trade_date"])
    pit = build_pit_float_shares(events, dates)
    shares = pd.Series([pit.get(day) for day in dates], dtype="float64")
    if not shares.notna().any():
        # get_finance_info().liutongguben 与 XDXR 事件同为「股」，仅作兜底。
        fallback = F._positive(entry.get("liutongguben"))
        if fallback is not None:
            shares = pd.Series(float(fallback), index=shares.index, dtype="float64")
    frame = frame.copy()
    frame["float_shares"] = shares.to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        frame["turnover_full"] = frame["volume_shares"] / frame["float_shares"]
    list_date = list_date_from_finance({"ipo_date": entry.get("ipo_date")})
    return frame, list_date


# ── 分钟 bar 聚合（唯一读取 Parquet 的地方） ─────────────────────────


def _group_keys() -> list[str]:
    return ["code", "trade_date"]


def _summarize_bars(frame: pd.DataFrame) -> pd.DataFrame:
    """一个月度分区 → 每 (code, trade_date) 的 13:30 前统计 + 入场代理价。"""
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
    morning["_time"] = morning["datetime"].dt.time
    morning = morning.sort_values(["code", "trade_date", "datetime"], kind="mergesort").reset_index(drop=True)
    keys = _group_keys()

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
    base.loc[~np.isfinite(base["vwap_1330"]), "vwap_1330"] = np.nan

    # bar 内前收：首根用 open 兜底。
    previous = morning.groupby(keys, sort=False)["close"].shift(1)
    previous = previous.where(previous.notna(), morning["open"])
    high = morning["high"].astype("float64")
    low = morning["low"].astype("float64")
    close = morning["close"].astype("float64")
    amount = morning["amount"].astype("float64")
    volume = morning["volume"].astype("float64")

    span = high - low
    with np.errstate(divide="ignore", invalid="ignore"):
        shape = np.where(
            span.to_numpy() > 0,
            (2.0 * close - high - low).to_numpy() / span.to_numpy(),
            np.sign((close - previous).to_numpy()),
        )
    shape = np.where(np.isfinite(shape), shape, np.nan)
    valid = (
        high.notna()
        & low.notna()
        & close.notna()
        & previous.notna()
        & (high >= low)
        & amount.notna()
        & (amount > 0)
        & np.isfinite(shape)
    )

    with np.errstate(divide="ignore", invalid="ignore"):
        bar_return = np.log(close / previous)
    valid = valid & np.isfinite(bar_return)

    morning["_dde_num"] = np.where(valid, shape * amount.to_numpy(), 0.0)
    morning["_dde_den"] = np.where(valid, amount.to_numpy(), 0.0)
    dde = morning.groupby(keys, sort=True).agg(
        dde_num=("_dde_num", "sum"), dde_den=("_dde_den", "sum")
    )
    with np.errstate(divide="ignore", invalid="ignore"):
        base["dde_proxy_1330"] = dde["dde_num"] / dde["dde_den"].replace(0.0, np.nan)
    base.loc[~np.isfinite(base["dde_proxy_1330"]), "dde_proxy_1330"] = np.nan

    ret = bar_return.where(valid)
    positive_amount = amount.where(valid & (amount > 0))
    positive_volume = volume.where(valid & (volume > 0))
    morning["_x"] = ret
    morning["_x2"] = ret**2
    morning["_x3"] = ret**3
    morning["_y"] = positive_amount
    morning["_xy"] = ret * positive_amount
    morning["_x2y"] = (ret**2) * positive_amount
    morning["_y2"] = positive_amount**2
    morning["_vol"] = positive_volume
    morning["_down_vol"] = positive_volume.where(ret < 0, 0.0)

    median_amount = morning.groupby(keys, sort=False)["amount"].transform("median")
    high_mask = valid & (amount > median_amount)
    low_mask = valid & (amount < median_amount)
    morning["_hi_ret"] = ret.where(high_mask)
    morning["_lo_ret"] = ret.where(low_mask)

    moments = morning.groupby(keys, sort=True).agg(
        x_sum=("_x", "sum"),
        x2_sum=("_x2", "sum"),
        x3_sum=("_x3", "sum"),
        y_sum=("_y", "sum"),
        xy_sum=("_xy", "sum"),
        x2y_sum=("_x2y", "sum"),
        y2_sum=("_y2", "sum"),
        ret_n=("_x", "count"),
        vol_sum=("_vol", "sum"),
        down_vol=("_down_vol", "sum"),
        hi_sum=("_hi_ret", "sum"),
        hi_n=("_hi_ret", "count"),
        lo_sum=("_lo_ret", "sum"),
        lo_n=("_lo_ret", "count"),
    )
    n = moments["ret_n"].astype("float64")
    with np.errstate(divide="ignore", invalid="ignore"):
        x_mean = moments["x_sum"] / n
        var_pop = moments["x2_sum"] / n - x_mean**2
        m3 = (
            moments["x3_sum"] / n
            - 3.0 * x_mean * moments["x2_sum"] / n
            + 3.0 * x_mean**2 * moments["x_sum"] / n
            - x_mean**3
        )
        skew = m3 / var_pop**1.5
        numerator = n * moments["xy_sum"] - moments["x_sum"] * moments["y_sum"]
        denominator = np.sqrt(
            (n * moments["x2_sum"] - moments["x_sum"] ** 2)
            * (n * moments["y2_sum"] - moments["y_sum"] ** 2)
        )
        corr = numerator / denominator
    skew = skew.where((n >= 3) & (var_pop > 0))
    corr = corr.where((n >= 3) & (denominator > 0))

    base["rskew"] = skew
    base["pv_corr"] = corr
    with np.errstate(divide="ignore", invalid="ignore"):
        spread = moments["hi_sum"] / moments["hi_n"] - moments["lo_sum"] / moments["lo_n"]
        down_ratio = moments["down_vol"] / moments["vol_sum"]
    base["smart_money_spread"] = spread.where((moments["hi_n"] > 0) & (moments["lo_n"] > 0))
    base["down_vol_ratio"] = down_ratio.where(moments["vol_sum"] > 0)
    base["_down_volume"] = moments["down_vol"]
    base["_vol_valid"] = moments["vol_sum"]

    # 13:00 开盘强度（仅 30m 路由：13:30 bar 的 open vs 11:30 bar 的 close）。
    bar_1330 = morning.loc[morning["_time"] == dtime(13, 30)].groupby(keys, sort=True)["open"].first()
    bar_1130 = morning.loc[morning["_time"] == dtime(11, 30)].groupby(keys, sort=True)["close"].last()
    with np.errstate(divide="ignore", invalid="ignore"):
        base["pm_open_strength"] = bar_1330 / bar_1130 - 1.0
    base.loc[~np.isfinite(base["pm_open_strength"]), "pm_open_strength"] = np.nan

    # 入场代理：优先 13:35–13:45；30m 用 14:00 前第一根 bar；最后退回 13:30 收盘。
    after = working.loc[clock > CUTOFF].copy()
    if after.empty:
        base["entry_vwap"] = base["close_1330"]
        base["entry_source"] = "close_1330"
    else:
        after["_time"] = after["datetime"].dt.time
        after = after.sort_values(["code", "trade_date", "datetime"], kind="mergesort")
        exact = after[(after["_time"] >= ENTRY_START) & (after["_time"] <= ENTRY_END)]
        if exact.empty:
            exact_vwap = pd.Series(dtype="float64")
        else:
            exact_g = exact.groupby(keys, sort=True).agg(
                amt=("amount", "sum"), vol=("volume", "sum")
            )
            with np.errstate(divide="ignore", invalid="ignore"):
                exact_vwap = (exact_g["amt"] / exact_g["vol"]).replace([np.inf, -np.inf], np.nan)

        covering = after[after["_time"] <= dtime(14, 0)]
        if covering.empty:
            cover_vwap = pd.Series(dtype="float64")
        else:
            first = covering.groupby(keys, sort=True).first()
            with np.errstate(divide="ignore", invalid="ignore"):
                cover_vwap = (first["amount"] / first["volume"]).replace([np.inf, -np.inf], np.nan)

        entry = exact_vwap.reindex(base.index)
        fallback = cover_vwap.reindex(base.index)
        base["entry_vwap"] = entry.fillna(fallback).fillna(base["close_1330"])
        source = pd.Series("close_1330", index=base.index, dtype="object")
        source.loc[fallback.notna()] = "first_bar_le_1400_vwap"
        source.loc[entry.notna()] = "window_1335_1345_vwap"
        base["entry_source"] = source
        base.loc[base["entry_vwap"] <= 0, "entry_vwap"] = np.nan

    return base.reset_index()


def _load_bars_summary(
    store_dir: Path,
    panel_end: str,
    phase1_oos_guard: str | None,
) -> pd.DataFrame:
    if not store_dir.exists():
        raise FileNotFoundError(f"分钟 Parquet 目录不存在: {store_dir}")
    months: list[str] = []
    for path in store_dir.glob("*.parquet"):
        month = path.stem
        if len(month) == 7 and month[4] == "-" and month[:4].isdigit():
            months.append(month)
    end_month = panel_end[:7]
    months = sorted(month for month in months if month <= end_month)
    if not months:
        raise FileNotFoundError(f"没有 <= {panel_end} 的月度分区: {store_dir}")

    parts: list[pd.DataFrame] = []
    for month in months:
        frame = pd.read_parquet(store_dir / f"{month}.parquet")
        if frame.empty:
            continue
        frame = frame.copy()
        frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
        keep = frame["trade_date"] <= panel_end
        if phase1_oos_guard is not None:
            keep &= frame["trade_date"] < phase1_oos_guard
        frame = frame.loc[keep]
        if frame.empty:
            continue
        summary = _summarize_bars(frame)
        if not summary.empty:
            parts.append(summary)
    if not parts:
        raise ValueError("分钟 bar 聚合为空；请检查 store 与日期窗口")
    return pd.concat(parts, ignore_index=True)


# ── 逐票特征 / 标签 ──────────────────────────────────────────────────


def _rolling_ratio(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    with np.errstate(divide="ignore", invalid="ignore"):
        out = numerator / denominator.replace(0.0, np.nan)
    return out.replace([np.inf, -np.inf], np.nan)


def _compute_features(frame: pd.DataFrame) -> pd.DataFrame:
    """在单票（按日期升序）面板上计算族 1–5 特征。"""
    close_1330 = pd.to_numeric(frame["close_1330"], errors="coerce")
    day_open = pd.to_numeric(frame["day_open"], errors="coerce")
    prev_close = pd.to_numeric(frame["prev_close"], errors="coerce")
    morning_amount = pd.to_numeric(frame["morning_amount"], errors="coerce")
    turnover = pd.to_numeric(frame["turnover_full"], errors="coerce")
    turnover_1330 = pd.to_numeric(frame["turnover_1330"], errors="coerce")
    float_shares = pd.to_numeric(frame["float_shares"], errors="coerce")
    ret_1330 = pd.to_numeric(frame["ret_1330"], errors="coerce")
    amplitude_1330 = pd.to_numeric(frame["amplitude_1330"], errors="coerce")

    out = pd.DataFrame(index=frame.index)

    # 族 1
    with np.errstate(divide="ignore", invalid="ignore"):
        out["ret_overnight"] = np.log(day_open / prev_close)
        out["ret_intraday_1330"] = np.log(close_1330 / day_open)
    prior_amount = morning_amount.rolling(5, min_periods=3).mean().shift(1)
    out["vol_ratio_1330"] = _rolling_ratio(morning_amount, prior_amount)
    out["vwap_dev_1330"] = _rolling_ratio(close_1330, frame["vwap_1330"]) - 1.0
    out["pm_open_strength"] = frame["pm_open_strength"]

    # 族 2
    dde = pd.to_numeric(frame["dde_proxy_1330"], errors="coerce")
    out["dde_proxy_1330"] = dde
    out["dde_proxy_5d"] = dde.rolling(5, min_periods=4).mean()
    out["dde_proxy_10d"] = dde.rolling(10, min_periods=8).mean()
    out["dde_price_div_5d"] = dde.rolling(5, min_periods=4).corr(out["ret_intraday_1330"])

    # 族 3
    spread = pd.to_numeric(frame["smart_money_spread"], errors="coerce")
    out["smart_money_spread_5d"] = spread.rolling(5, min_periods=4).mean()
    out["smart_money_spread_10d"] = spread.rolling(10, min_periods=8).mean()
    out["pv_corr_5m_10d"] = (
        pd.to_numeric(frame["pv_corr"], errors="coerce").rolling(10, min_periods=8).mean()
    )
    out["rskew_5m_10d"] = (
        pd.to_numeric(frame["rskew"], errors="coerce").rolling(10, min_periods=8).mean()
    )
    down_volume = pd.to_numeric(frame["_down_volume"], errors="coerce").rolling(10, min_periods=8).sum()
    valid_volume = pd.to_numeric(frame["_vol_valid"], errors="coerce").rolling(10, min_periods=8).sum()
    out["down_vol_ratio_10d"] = _rolling_ratio(down_volume, valid_volume)

    # 族 4
    out["turn_1330"] = turnover_1330
    out["abn_turn_5_60"] = _rolling_ratio(
        turnover_1330.rolling(5, min_periods=4).mean(),
        turnover_1330.rolling(60, min_periods=45).mean(),
    ) - 1.0
    out["turn_cv_20d"] = _rolling_ratio(
        turnover_1330.rolling(20, min_periods=15).std(),
        turnover_1330.rolling(20, min_periods=15).mean(),
    )
    with np.errstate(divide="ignore", invalid="ignore"):
        out["ln_float_mv"] = np.log(close_1330 * float_shares)
    out["vol_20d"] = ret_1330.rolling(20, min_periods=15).std()

    # 族 5：筹码成本递推
    costs = np.full(len(frame), np.nan, dtype="float64")
    vwap_values = pd.to_numeric(frame["daily_vwap_adj"], errors="coerce").to_numpy(dtype="float64")
    turnover_values = turnover.to_numpy(dtype="float64")
    previous_cost: float | None = None
    for idx in range(len(frame)):
        previous_cost = F.chip_cost(previous_cost, vwap_values[idx], turnover_values[idx])
        costs[idx] = previous_cost if previous_cost is not None else np.nan
    cost_series = pd.Series(costs, index=frame.index)
    with np.errstate(divide="ignore", invalid="ignore"):
        out["chip_cost_dev_1330"] = close_1330 / cost_series.shift(1) - 1.0

    profit_ratio = np.full(len(frame), np.nan, dtype="float64")
    close_values = close_1330.to_numpy(dtype="float64")
    for idx in range(len(frame)):
        # 只用 T-1 及更早的筹码成本（T 日全 VWAP 收盘后才知道）。
        start = max(0, idx - 20)
        ratio = F.chip_profit_ratio_20d(
            costs[start:idx],
            close_values[idx],
            turnover_values[start:idx],
        )
        profit_ratio[idx] = ratio if ratio is not None else np.nan
    out["chip_profit_ratio_20d"] = profit_ratio

    return_values = ret_1330.to_numpy(dtype="float64")
    amplitude_values = amplitude_1330.to_numpy(dtype="float64")
    turnover_1330_values = turnover_1330.to_numpy(dtype="float64")
    ideal_turn = np.full(len(frame), np.nan, dtype="float64")
    ideal_amp = np.full(len(frame), np.nan, dtype="float64")
    for idx in range(len(frame)):
        if idx < 10:
            continue
        start = max(0, idx - 19)
        window_returns = return_values[start : idx + 1]
        ideal_turn[idx] = _nan_or_none(
            F.ideal_reversal(window_returns, turnover_1330_values[start : idx + 1])
        )
        ideal_amp[idx] = _nan_or_none(
            F.ideal_reversal(window_returns, amplitude_values[start : idx + 1])
        )
    out["ideal_rev_turn_20d"] = ideal_turn
    out["ideal_rev_amp_20d"] = ideal_amp

    # 隔夜（09:30 已可见）与 13:30 前日内收益；不含 T 日收盘。
    overnight_series = np.log(
        pd.to_numeric(frame["open"], errors="coerce") / prev_close
    )
    intraday_series = np.log(close_1330 / day_open)
    out["roll_overnight_10d"] = overnight_series.rolling(10, min_periods=8).sum()
    out["roll_intraday_10d"] = intraday_series.rolling(10, min_periods=8).sum()
    out["overnight_intraday_diff_10d"] = out["roll_overnight_10d"] - out["roll_intraday_10d"]

    ma5 = close_1330.rolling(5, min_periods=5).mean()
    ma20 = close_1330.rolling(20, min_periods=15).mean()
    ma60 = close_1330.rolling(60, min_periods=45).mean()
    stacked = pd.concat([ma5, ma20, ma60], axis=1)
    spread_ma = stacked.max(axis=1) - stacked.min(axis=1)
    out["ma_conv_5_20_60"] = _rolling_ratio(spread_ma, stacked.mean(axis=1))

    illiquidity = (
        np.abs(ret_1330) / morning_amount.replace(0.0, np.nan) * F.AMIHUD_SCALE
    )
    out["amihud_20d"] = illiquidity.rolling(20, min_periods=15).mean()
    amihud_5 = illiquidity.rolling(5, min_periods=4).mean()
    out["amihud_chg_5_20"] = _rolling_ratio(amihud_5, out["amihud_20d"]) - 1.0

    for column in out.columns:
        out[column] = pd.to_numeric(out[column], errors="coerce").replace([np.inf, -np.inf], np.nan)
    return out


def _nan_or_none(value: float | None) -> float:
    return np.nan if value is None else float(value)


def _prepare_code(
    code: str,
    daily: pd.DataFrame,
    summary: pd.DataFrame,
    masked_dates: set[str],
    horizons: Sequence[int],
) -> pd.DataFrame:
    if daily.empty:
        return pd.DataFrame()
    intraday_columns = [
        "trade_date",
        "n_bars",
        "day_open",
        "high_1330",
        "low_1330",
        "close_1330",
        "morning_volume",
        "morning_amount",
        "vwap_1330",
        "dde_proxy_1330",
        "pm_open_strength",
        "smart_money_spread",
        "pv_corr",
        "rskew",
        "down_vol_ratio",
        "_down_volume",
        "_vol_valid",
        "entry_vwap",
        "entry_source",
    ]
    available = [column for column in intraday_columns if column in summary.columns]
    merged = daily.merge(summary[available], on="trade_date", how="left")
    merged = merged.sort_values("trade_date").reset_index(drop=True)

    merged["turnover_1330"] = merged["morning_volume"] / merged["float_shares"]
    merged["masked"] = merged["trade_date"].isin(masked_dates)
    # 13:30 已知收益/振幅（族 5 严禁使用 T 日收盘后才可见的量）。
    merged["ret_1330"] = merged["close_1330"] / merged["prev_close"] - 1.0
    merged["amplitude_1330"] = (
        (merged["high_1330"] - merged["low_1330"]) / merged["prev_close"]
    )

    feature_frame = _compute_features(merged)
    # 复权入场价：分钟 bar 的 amount/volume 是原始价；close_1330 已是复权价。
    entry = pd.to_numeric(merged["entry_vwap"], errors="coerce")
    adj = pd.to_numeric(merged["adj_factor"], errors="coerce").fillna(1.0)
    entry_adj = entry * adj
    from_close = merged["entry_source"].eq("close_1330")
    if from_close.any():
        close_entry = pd.to_numeric(merged["close_1330"], errors="coerce")
        entry_adj = entry_adj.where(~from_close, close_entry)
    entry_adj = entry_adj.where(entry_adj >= 0.01)
    merged["entry_adj"] = entry_adj

    output = pd.concat(
        [
            merged[
                [
                    "trade_date",
                    "prev_close",
                    "close_1330",
                    "day_open",
                    "morning_amount",
                    "n_bars",
                    "entry_vwap",
                    "entry_adj",
                    "entry_source",
                    "float_shares",
                    "turnover_1330",
                    "list_trading_days",
                    "masked",
                ]
            ],
            feature_frame,
        ],
        axis=1,
    )
    output["code"] = code

    entry = pd.to_numeric(merged["entry_vwap"], errors="coerce")
    adj = pd.to_numeric(merged["adj_factor"], errors="coerce").fillna(1.0)
    entry_adj = entry * adj
    # 13:30 收盘来源已是复权价（分钟 bar 与日线同口径），不再重复乘因子。
    from_close = merged["entry_source"].eq("close_1330")
    if from_close.any():
        close_entry = pd.to_numeric(merged["close_1330"], errors="coerce")
        entry_adj = entry_adj.where(~from_close, close_entry)
    entry_adj = entry_adj.where(entry_adj >= 0.01)
    for horizon in horizons:
        exit_adj = entry_adj.shift(-horizon)
        with np.errstate(divide="ignore", invalid="ignore"):
            r = exit_adj / entry_adj - 1.0
        # A 股 H<=15 的入场到入场收益不可能超过 +-1000%；超出即价格口径损坏。
        r = r.where(np.isfinite(r) & (r.abs() <= 10.0))
        output[f"r_{horizon}"] = r
    return output


# ── 面板装配 ────────────────────────────────────────────────────────


def _trading_days_since(list_date: str | None, day: str, calendar: Sequence[str], index: Mapping[str, int]) -> int | None:
    if not list_date:
        return None
    start = index.get(list_date)
    if start is None:
        start = bisect.bisect_left(calendar, list_date)
    end = index.get(day)
    if end is None:
        position = bisect.bisect_left(calendar, day)
        if position >= len(calendar) or calendar[position] != day:
            return None
        end = position
    if start is None or end < start:
        return None
    return end - start + 1


def build_panel(
    store_dir: Path,
    daily_cache: Path,
    xdxr_cache: Path,
    analysis_start: str,
    panel_end: str,
    horizons: Sequence[int],
    limit: int = 0,
    phase1_oos_guard: str | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    daily_payload = _load_json(daily_cache)
    symbols: Mapping[str, Any] = daily_payload.get("symbols") or {}
    masks_raw = daily_payload.get("masks") or {}
    xdxr_payload = _load_json(xdxr_cache)
    xdxr_codes: Mapping[str, Any] = xdxr_payload.get("codes") or {}

    summary = _load_bars_summary(store_dir, panel_end, phase1_oos_guard)
    summary_codes = sorted(summary["code"].astype(str).unique())
    if limit and limit > 0:
        summary_codes = summary_codes[:limit]
    summary = summary[summary["code"].astype(str).isin(summary_codes)]

    calendars: set[str] = set()
    frames: dict[str, pd.DataFrame] = {}
    list_dates: dict[str, str | None] = {}
    for code in summary_codes:
        symbol = symbols.get(code)
        if not isinstance(symbol, Mapping):
            continue
        daily = _daily_frame(symbol, panel_end)
        if daily.empty:
            continue
        daily, list_date = _attach_pit_shares(daily, code, xdxr_codes.get(code))
        frames[code] = daily
        list_dates[code] = list_date
        calendars.update(daily["trade_date"].tolist())
    if not frames:
        raise ValueError("没有可用的日线/分钟交集股票")

    calendar = sorted(calendars)
    calendar_index = {day: idx for idx, day in enumerate(calendar)}
    for code, daily in frames.items():
        days = [_trading_days_since(list_dates.get(code), day, calendar, calendar_index) for day in daily["trade_date"]]
        daily["list_trading_days"] = days
        frames[code] = daily

    grouped = {
        code: group.drop(columns="code")
        for code, group in summary.groupby(summary["code"].astype(str), sort=False)
    }
    mask_sets: dict[str, set[str]] = {}
    for code, payload in masks_raw.items():
        if not isinstance(payload, Mapping):
            continue
        dates = {_norm_date(item) for item in payload.get("dates") or []}
        mask_sets[str(code)] = {day for day in dates if day}

    parts: list[pd.DataFrame] = []
    for code in summary_codes:
        if code not in frames:
            continue
        part = _prepare_code(
            code,
            frames[code],
            grouped.get(code, pd.DataFrame()),
            mask_sets.get(code, set()),
            horizons,
        )
        if part.empty:
            continue
        part = part[part["trade_date"] >= analysis_start]
        if phase1_oos_guard is not None:
            part = part[part["trade_date"] < phase1_oos_guard]
        if not part.empty:
            parts.append(part)
    if not parts:
        raise ValueError("面板为空；检查 --discovery-start 与分钟存储覆盖")

    panel = pd.concat(parts, ignore_index=True)
    panel["code"] = panel["code"].astype(str)
    panel["trade_date"] = panel["trade_date"].astype(str).str.slice(0, 10)
    panel["is_st"] = panel["code"].map(
        {
            code: "ST" in str((symbols.get(code) or {}).get("name") or "").upper()
            for code in panel["code"].unique()
        }
    )

    meta = {
        "store_dir": str(store_dir),
        "daily_cache": str(daily_cache),
        "xdxr_cache": str(xdxr_cache),
        "route": "30m",
        "analysis_start": analysis_start,
        "panel_end": panel_end,
        "phase1_oos_guard": phase1_oos_guard,
        "n_codes": int(panel["code"].nunique()),
        "n_rows": int(len(panel)),
        "n_dates": int(panel["trade_date"].nunique()),
        "entry_proxy": "13:35-13:45 VWAP if present else first bar <=14:00 VWAP else 13:30 close",
        "entry_source_counts": panel["entry_source"].fillna("missing").value_counts().to_dict(),
        "disclosures": [
            "30m 路由没有 13:35-13:45 独立 bar；入场价使用覆盖该窗口的 14:00 bar VWAP 代理",
            "日线缓存 volume 单位为手（×100 转股），分钟 bar volume 为股；VWAP/换手已统一为股",
            "历史 ST 无 PIT 源，按当前名称剔除并在报告披露",
            "族 5 只用 T 日 13:30 前已知量：13:30 收益/振幅、上午成交额、T-1 及更早筹码成本",
            "行业中性化缺少 PIT 行业表，仅对 ln(float_mv) 做截面残差化",
            "停牌/涨跌停顺延以逐票 shift 近似（按股票自身可用交易日滚动）",
        ],
    }
    return panel, meta


def apply_eligibility(panel: pd.DataFrame) -> pd.DataFrame:
    panel = panel.copy()
    if "is_st" not in panel.columns:
        panel["is_st"] = False
    if "limit_pct" not in panel.columns:
        panel["limit_pct"] = panel["code"].map(_limit_pct)
    if "pct_1330" not in panel.columns:
        with np.errstate(divide="ignore", invalid="ignore"):
            panel["pct_1330"] = panel["close_1330"] / panel["prev_close"] - 1.0
    base = (
        (~panel["is_st"].fillna(False))
        & (~panel["masked"].fillna(False))
        & (panel["morning_amount"].fillna(0) > 0)
        & (panel["n_bars"].fillna(0) >= 3)
        & panel["entry_vwap"].notna()
        & (panel["entry_vwap"] >= 0.01)
        & (panel["prev_close"] > 0)
        & (
            panel["list_trading_days"].isna()
            | (panel["list_trading_days"] >= MIN_LIST_TRADING_DAYS)
        )
        & (panel["pct_1330"] < 0.7 * panel["limit_pct"])
    )
    panel["eligible"] = base.fillna(False)
    panel["tier_amt65"] = panel["eligible"] & (panel["morning_amount"] >= 65_000_000.0)
    panel["tier_amt130"] = panel["eligible"] & (panel["morning_amount"] >= 130_000_000.0)
    return panel


def _winsorize_excess(series: pd.Series) -> pd.Series:
    """逐日截面超额收益去极值：样本 >=20 时按 1%/99% 分位截尾，否则原样返回。"""
    values = pd.to_numeric(series, errors="coerce").dropna()
    if len(values) < 20:
        return series
    lower = float(values.quantile(0.01))
    upper = float(values.quantile(0.99))
    if not (np.isfinite(lower) and np.isfinite(upper)) or lower >= upper:
        return series
    return series.clip(lower, upper)


def add_labels(panel: pd.DataFrame, horizons: Sequence[int], label_cutoff: str | None) -> pd.DataFrame:
    panel = panel.copy()
    if label_cutoff is not None:
        panel.loc[panel["trade_date"] > label_cutoff, [f"r_{h}" for h in horizons]] = np.nan

    for horizon in horizons:
        raw = panel[f"r_{horizon}"].where(panel["eligible"])
        raw = raw.where(np.isfinite(raw))
        mean = raw.groupby(panel["trade_date"]).transform("mean")
        excess = raw - mean
        panel[f"r_ex_{horizon}"] = np.nan
        panel[f"L_zscore_excess_{horizon}"] = np.nan
        panel[f"L_rank_{horizon}"] = np.nan
        for _, index in panel.groupby("trade_date").groups.items():
            series = _winsorize_excess(excess.loc[index])
            panel.loc[index, f"r_ex_{horizon}"] = series
            panel.loc[index, f"L_zscore_excess_{horizon}"] = F.winsorized_zscore(series)
            panel.loc[index, f"L_rank_{horizon}"] = F.midrank(series)
    return panel


def _neutralize(panel: pd.DataFrame, feature_columns: Sequence[str]) -> pd.DataFrame:
    """逐日截面 OLS 残差化（仅 ln_float_mv，行业表缺失）。"""
    features = [column for column in feature_columns if column != "ln_float_mv"]
    for _, index in panel.groupby("trade_date").groups.items():
        size = pd.to_numeric(panel.loc[index, "ln_float_mv"], errors="coerce").to_numpy(dtype="float64")
        valid_x = np.isfinite(size)
        if valid_x.sum() < 30:
            continue
        design = np.column_stack([np.ones(valid_x.sum()), size[valid_x]])
        for column in features:
            values = pd.to_numeric(panel.loc[index, column], errors="coerce").to_numpy(dtype="float64")
            mask = valid_x & np.isfinite(values)
            if mask.sum() < 30:
                continue
            matrix = np.column_stack([np.ones(mask.sum()), size[mask]])
            try:
                beta, *_ = np.linalg.lstsq(matrix, values[mask], rcond=None)
            except np.linalg.LinAlgError:
                continue
            residual = values.copy()
            residual[mask] = values[mask] - matrix @ beta
            panel.loc[index, column] = residual
    return panel


# ── Phase 1 统计 ────────────────────────────────────────────────────


def _date_groups(panel: pd.DataFrame) -> list[tuple[str, pd.Index]]:
    return [(str(day), index) for day, index in panel.groupby("trade_date").groups.items()]


def _feature_horizon_stats(
    panel: pd.DataFrame,
    feature: str,
    horizon: int,
    groups: Sequence[tuple[str, pd.Index]],
    subfold_dates: Sequence[Sequence[str]],
) -> dict[str, Any]:
    label_column = f"L_zscore_excess_{horizon}"
    excess_column = f"r_ex_{horizon}"
    ic_by_date: dict[str, float] = {}
    decile_values: list[list[float | None]] = []
    coverage_hits = 0
    coverage_total = 0

    for day, index in groups:
        coverage_total += len(index)
        coverage_hits += int(panel.loc[index, feature].notna().sum())
        block = panel.loc[index, [feature, label_column, excess_column]]
        usable = block.dropna(subset=[feature])
        if len(usable) < 5:
            continue
        ic = F.spearman_ic(usable[feature], usable[label_column])
        if ic is not None:
            ic_by_date[day] = ic
        deciles = F.decile_means(usable[feature], usable[excess_column])
        decile_values.append(deciles)

    ic_values = list(ic_by_date.values())
    mean_ic = float(np.mean(ic_values)) if ic_values else None
    ic_std = float(np.std(ic_values, ddof=1)) if len(ic_values) > 1 else None
    positive_ratio = float(np.mean([value > 0 for value in ic_values])) if ic_values else None
    ic_ir = None
    if mean_ic is not None and ic_std and ic_std > 0:
        ic_ir = mean_ic / ic_std * math.sqrt(len(ic_values))

    decile_means: list[float | None] = []
    for bucket in range(10):
        values = [row[bucket] for row in decile_values if bucket < len(row) and row[bucket] is not None]
        decile_means.append(_mean_or_none(values))

    leg = None
    leg_mean = None
    annualized = None
    if mean_ic is not None and decile_means[0] is not None and decile_means[9] is not None:
        if mean_ic >= 0:
            leg = "D10"
            leg_mean = decile_means[9]
        else:
            leg = "D1"
            leg_mean = -decile_means[0]
        annualized = leg_mean * TRADING_DAYS

    fold_ics: list[float | None] = []
    for fold in subfold_dates:
        fold_set = set(fold)
        values = [ic_by_date[day] for day in fold if day in ic_by_date]
        fold_ics.append(float(np.mean(values)) if values else None)
    same_sign = 0
    if mean_ic is not None:
        for value in fold_ics:
            if value is not None and value != 0 and (value > 0) == (mean_ic > 0):
                same_sign += 1

    required_excess = GATE_COST_MULTIPLE * ROUND_TRIP_COST * TRADING_DAYS / float(horizon)
    passes = (
        mean_ic is not None
        and abs(mean_ic) >= GATE_IC
        and annualized is not None
        and annualized >= required_excess
        and same_sign >= GATE_SUBFOLD_AGREE
    )
    return {
        "mean_rank_ic": mean_ic,
        "rank_ic_ir": ic_ir,
        "ic_days": len(ic_values),
        "ic_positive_ratio": positive_ratio,
        "decile_mean_excess": decile_means,
        "leg": leg,
        "leg_mean_excess": leg_mean,
        "leg_annualized_gross_excess": annualized,
        "required_annual_excess": required_excess,
        "subfold_mean_rank_ic": fold_ics,
        "subfold_same_sign": same_sign,
        "coverage": (coverage_hits / coverage_total) if coverage_total else None,
        "passes": bool(passes),
    }


def _correlation_matrix(
    panel: pd.DataFrame,
    feature_columns: Sequence[str],
    groups: Sequence[tuple[str, pd.Index]],
    stride: int = 3,
) -> dict[str, Any]:
    ranked_parts: list[pd.DataFrame] = []
    for position, (_, index) in enumerate(groups):
        if position % stride != 0:
            continue
        block = panel.loc[index, list(feature_columns)]
        if len(block) < 5:
            continue
        ranked_parts.append(block.rank(method="average"))
    if not ranked_parts:
        return {"features": list(feature_columns), "matrix": []}
    pooled = pd.concat(ranked_parts, ignore_index=True)
    corr = pooled.corr(method="pearson")
    matrix = []
    for row in feature_columns:
        matrix.append(
            [
                float(corr.loc[row, column]) if math.isfinite(float(corr.loc[row, column])) else None
                for column in feature_columns
            ]
        )
    return {"features": list(feature_columns), "matrix": matrix}


def _subfold_dates(dates: Sequence[str], n_folds: int = GATE_SUBFOLDS) -> list[list[str]]:
    ordered = list(dates)
    if not ordered:
        return []
    size = max(1, len(ordered) // n_folds)
    folds: list[list[str]] = []
    for position in range(n_folds):
        start = position * size
        end = len(ordered) if position == n_folds - 1 else (position + 1) * size
        folds.append(ordered[start:end])
    return [fold for fold in folds if fold]


def run_phase1(panel: pd.DataFrame, meta: Mapping[str, Any], horizons: Sequence[int]) -> dict[str, Any]:
    groups = _date_groups(panel)
    dates = [day for day, _ in groups]
    folds = _subfold_dates(dates)

    feature_stats: dict[str, Any] = {}
    for feature in ALL_FEATURES:
        horizons_block: dict[str, Any] = {}
        for horizon in horizons:
            horizons_block[str(horizon)] = _feature_horizon_stats(
                panel, feature, horizon, groups, folds
            )
        feature_stats[feature] = {
            "family": FEATURE_TO_FAMILY.get(feature),
            "horizons": horizons_block,
        }

    correlation = _correlation_matrix(panel, ALL_FEATURES, groups)

    candidates: list[dict[str, Any]] = []
    for feature, stats in feature_stats.items():
        best: dict[str, Any] | None = None
        for horizon in (10, 15):
            if str(horizon) not in stats["horizons"]:
                continue
            entry = stats["horizons"][str(horizon)]
            if not entry.get("passes"):
                continue
            if best is None or abs(entry["mean_rank_ic"]) > abs(best["mean_rank_ic"]):
                best = {"feature": feature, "horizon": horizon, **entry}
        if best is not None:
            candidates.append(best)

    correlation_lookup = correlation["matrix"]
    features_index = {feature: idx for idx, feature in enumerate(correlation["features"])}

    def _abs_corr(left: str, right: str) -> float:
        if left not in features_index or right not in features_index:
            return 0.0
        value = correlation_lookup[features_index[left]][features_index[right]]
        return abs(value) if value is not None else 0.0

    selected: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    for candidate in sorted(candidates, key=lambda item: -abs(item["mean_rank_ic"])):
        family = FEATURE_TO_FAMILY.get(candidate["feature"])
        if any(FEATURE_TO_FAMILY.get(item["feature"]) == family for item in selected):
            blocked.append({**candidate, "blocked_by": "same_family"})
            continue
        conflict = next(
            (
                item
                for item in selected
                if _abs_corr(candidate["feature"], item["feature"]) >= GATE_MAX_ABS_CORR
            ),
            None,
        )
        if conflict is not None:
            blocked.append(
                {
                    **candidate,
                    "blocked_by": "correlation",
                    "conflict": conflict["feature"],
                    "abs_corr": _abs_corr(candidate["feature"], conflict["feature"]),
                }
            )
            continue
        selected.append(candidate)
        if len(selected) >= 2:
            break

    gate1 = {
        "pass": len(selected) >= 2,
        "ic_threshold": GATE_IC,
        "checked_horizons": [10, 15],
        "cost_multiple": GATE_COST_MULTIPLE,
        "round_trip_cost": ROUND_TRIP_COST,
        "required_annual_excess_by_horizon": {
            str(horizon): GATE_COST_MULTIPLE * ROUND_TRIP_COST * TRADING_DAYS / float(horizon)
            for horizon in (10, 15)
        },
        "subfold_required": f">={GATE_SUBFOLD_AGREE}/{GATE_SUBFOLDS} same sign",
        "max_abs_corr": GATE_MAX_ABS_CORR,
        "selected": selected,
        "blocked": blocked,
        "candidate_count": len(candidates),
    }
    return {
        "phase": 1,
        "meta": dict(meta),
        "features": feature_stats,
        "correlation": correlation,
        "gate1": gate1,
        "pass": bool(gate1["pass"]),
    }


# ── Phase 2：封存 OOS 扩展窗口 WF ───────────────────────────────────


def _split_folds(dates: Sequence[str], n_folds: int = 6) -> list[list[str]]:
    ordered = list(dates)
    if not ordered:
        return []
    count = min(n_folds, len(ordered))
    size = max(1, len(ordered) // count)
    folds: list[list[str]] = []
    for position in range(count):
        start = position * size
        end = len(ordered) if position == count - 1 else (position + 1) * size
        folds.append(ordered[start:end])
    return [fold for fold in folds if fold]


def _walk_forward(
    panel: pd.DataFrame,
    feature_columns: Sequence[str],
    label_column: str,
    horizon: int,
    oos_dates: Sequence[str],
) -> pd.Series:
    from sklearn.ensemble import HistGradientBoostingRegressor

    calendar = sorted(panel["trade_date"].unique())
    position = {day: idx for idx, day in enumerate(calendar)}
    predictions = pd.Series(np.nan, index=panel.index, dtype="float64")
    folds = _split_folds(oos_dates, 6)
    for fold in folds:
        if not fold:
            continue
        start_pos = position.get(fold[0])
        if start_pos is None:
            continue
        cutoff_pos = start_pos - horizon - 1
        if cutoff_pos < 0:
            continue
        cutoff = calendar[cutoff_pos]
        train = panel[(panel["trade_date"] <= cutoff) & panel[label_column].notna()]
        if len(train) < 200:
            continue
        model = HistGradientBoostingRegressor(
            max_depth=3,
            max_iter=200,
            learning_rate=0.05,
            l2_regularization=1.0,
            random_state=0,
        )
        model.fit(train[list(feature_columns)].to_numpy(dtype="float64"), train[label_column].to_numpy(dtype="float64"))
        test_mask = panel["trade_date"].isin(fold)
        if not test_mask.any():
            continue
        predictions.loc[test_mask] = model.predict(
            panel.loc[test_mask, list(feature_columns)].to_numpy(dtype="float64")
        )
    return predictions


def _cohort_daily_returns(
    selected: Mapping[str, Sequence[str]],
    calendar: Sequence[str],
    position: Mapping[str, int],
    values: np.ndarray,
    column_of: Mapping[str, int],
    horizon: int,
) -> dict[int, list[float]]:
    out: dict[int, list[float]] = {}
    for day, codes in selected.items():
        pos = position.get(day)
        if pos is None or pos + horizon >= len(calendar):
            continue
        columns = np.array([column_of[code] for code in codes if code in column_of], dtype=int)
        if len(columns) == 0:
            continue
        returns: list[float] = []
        ok = True
        for step in range(1, horizon + 1):
            previous = values[pos + step - 1, columns]
            current = values[pos + step, columns]
            valid = np.isfinite(previous) & np.isfinite(current) & (previous > 0)
            if not valid.any():
                ok = False
                break
            returns.append(float(np.mean(current[valid] / previous[valid] - 1.0)))
        if ok:
            out[pos] = returns
    return out


def _style_matched_returns(
    panel: pd.DataFrame,
    eligible_column: str,
    calendar: Sequence[str],
    position: Mapping[str, int],
    values: np.ndarray,
    column_of: Mapping[str, int],
    horizon: int,
) -> dict[int, list[float]]:
    """市值三档等权再等权平均（行业表缺失披露）。"""
    out: dict[int, list[float]] = {}
    rows = panel[panel[eligible_column] & panel["entry_adj"].notna()].copy()
    for day, block in rows.groupby("trade_date"):
        pos = position.get(day)
        if pos is None or pos + horizon >= len(calendar):
            continue
        block = block[np.isfinite(block["ln_float_mv"])].copy()
        if len(block) < 30:
            continue
        try:
            block["_bucket"] = pd.qcut(block["ln_float_mv"], 3, labels=False, duplicates="drop")
        except ValueError:
            continue
        bucket_returns: list[list[float]] = []
        for _, bucket_block in block.groupby("_bucket"):
            columns = np.array(
                [column_of[str(code)] for code in bucket_block["code"] if str(code) in column_of],
                dtype=int,
            )
            if len(columns) == 0:
                continue
            returns: list[float] = []
            ok = True
            for step in range(1, horizon + 1):
                previous = values[pos + step - 1, columns]
                current = values[pos + step, columns]
                valid = np.isfinite(previous) & np.isfinite(current) & (previous > 0)
                if not valid.any():
                    ok = False
                    break
                returns.append(float(np.mean(current[valid] / previous[valid] - 1.0)))
            if ok:
                bucket_returns.append(returns)
        if bucket_returns:
            out[pos] = list(np.mean(np.asarray(bucket_returns, dtype="float64"), axis=0))
    return out


def _nav_from_cohorts(cohorts: Mapping[int, Sequence[float]], horizon: int, cost: float) -> list[float]:
    """连续 H-Tranche 净值：每日部署 1/H 资金，持有 H 个交易日。

    首段（前 H 个连续入场日）直接调用 :func:`nav.tranche_nav`；之后按同一
    递推公式延展（未部署资金收益为 0，入场首日扣成本）。避免非重叠分块
    拼接造成的日历重叠与重复计复利。
    """
    positions = sorted(cohorts)
    if not positions:
        return [1.0]
    start = positions[0]
    first = positions[:horizon]
    consecutive = first == list(range(first[0], first[0] + horizon))
    if len(first) == horizon and consecutive:
        series = nav.tranche_nav([list(cohorts[position]) for position in first], cost=cost)
        value = series[-1]
        next_day = first[-1] + horizon + 1
    else:
        series = [1.0]
        value = 1.0
        next_day = start + 1

    last_exit = positions[-1] + horizon
    for day in range(next_day, last_exit + 1):
        total = 0.0
        for position in positions:
            step = day - position
            if step < 1 or step > horizon:
                continue
            gross = float(cohorts[position][step - 1])
            total += nav.net_return(gross, cost) if step == 1 else gross
        value *= 1.0 + total / horizon
        series.append(value)
    return series


def _nav_metrics(series: Sequence[float]) -> dict[str, Any]:
    if len(series) < 3:
        return {"sharpe": None, "calmar": None, "max_drawdown": None, "annualized_return": None}
    annual = None
    if series[0] > 0 and series[-1] > 0:
        years = (len(series) - 1) / TRADING_DAYS
        if years > 0:
            annual = series[-1] ** (1.0 / years) - 1.0
    return {
        "sharpe": nav.sharpe(series),
        "calmar": nav.calmar(series),
        "max_drawdown": nav.max_drawdown(series),
        "annualized_return": annual,
    }


def run_phase2(
    panel: pd.DataFrame,
    meta: Mapping[str, Any],
    horizons: Sequence[int],
    discovery_end: str,
    oos_start: str,
    oos_end: str,
) -> dict[str, Any]:
    discovery_rows = panel[panel["trade_date"] <= discovery_end]
    feature_columns = [
        feature
        for feature in ALL_FEATURES
        if discovery_rows[feature].notna().mean() >= 0.5
        and float(discovery_rows[feature].std(skipna=True) or 0.0) > 0.0
    ]
    if len(feature_columns) < 2:
        raise ValueError("Phase 2 可用特征不足 2 个；检查发现期覆盖与中性化结果")

    calendar = sorted(panel["trade_date"].unique())
    position = {day: idx for idx, day in enumerate(calendar)}
    pivot = panel.pivot_table(
        index="trade_date", columns="code", values="entry_adj", aggfunc="first"
    ).sort_index()
    pivot = pivot.reindex(calendar).ffill()
    values = pivot.to_numpy(dtype="float64")
    column_of = {str(code): idx for idx, code in enumerate(pivot.columns)}

    oos_dates = sorted(day for day in calendar if oos_start <= day <= oos_end)
    results: dict[str, Any] = {}
    fold_wins: dict[str, int] = {}

    for horizon in horizons:
        horizon_block: dict[str, Any] = {}
        for label_name, label_column in (
            ("L_zscore_excess", f"L_zscore_excess_{horizon}"),
            ("L_rank", f"L_rank_{horizon}"),
        ):
            predictions = _walk_forward(panel, feature_columns, label_column, horizon, oos_dates)
            scoped = panel[panel["trade_date"].isin(oos_dates)].copy()
            scoped["_prediction"] = predictions.loc[scoped.index]
            scoped = scoped[scoped["_prediction"].notna()]

            selected_by_tier: dict[str, dict[str, list[str]]] = {"amt65": {}, "amt130": {}}
            for tier in ("amt65", "amt130"):
                tier_rows = scoped[scoped[f"tier_{tier}"]]
                for day, block in tier_rows.groupby("trade_date"):
                    ordered = block.sort_values(["_prediction", "code"], ascending=[False, True])
                    selected_by_tier[tier][str(day)] = ordered["code"].tolist()

            pool_by_tier: dict[str, dict[str, list[str]]] = {"amt65": {}, "amt130": {}}
            for tier in ("amt65", "amt130"):
                tier_rows = scoped[scoped[f"tier_{tier}"]]
                for day, block in tier_rows.groupby("trade_date"):
                    pool_by_tier[tier][str(day)] = block["code"].tolist()

            label_block: dict[str, Any] = {}
            for tier in ("amt65", "amt130"):
                tier_block: dict[str, Any] = {}
                for top_k in (50, 100):
                    selected = {
                        day: codes[:top_k] for day, codes in selected_by_tier[tier].items()
                    }
                    strategy_cohorts = _cohort_daily_returns(
                        selected, calendar, position, values, column_of, horizon
                    )
                    pool_cohorts = _cohort_daily_returns(
                        pool_by_tier[tier], calendar, position, values, column_of, horizon
                    )
                    style_cohorts = _style_matched_returns(
                        scoped, f"tier_{tier}", calendar, position, values, column_of, horizon
                    )
                    cost_block: dict[str, Any] = {}
                    for cost in (0.002, 0.003):
                        strategy_nav = _nav_from_cohorts(strategy_cohorts, horizon, cost)
                        pool_nav = _nav_from_cohorts(pool_cohorts, horizon, cost)
                        style_nav = _nav_from_cohorts(style_cohorts, horizon, cost)
                        strategy_metrics = _nav_metrics(strategy_nav)
                        pool_metrics = _nav_metrics(pool_nav)
                        style_metrics = _nav_metrics(style_nav)
                        excess_pool = None
                        excess_style = None
                        if strategy_metrics["annualized_return"] is not None:
                            if pool_metrics["annualized_return"] is not None:
                                excess_pool = strategy_metrics["annualized_return"] - pool_metrics["annualized_return"]
                            if style_metrics["annualized_return"] is not None:
                                excess_style = strategy_metrics["annualized_return"] - style_metrics["annualized_return"]
                        cost_block[str(cost)] = {
                            "strategy": strategy_metrics,
                            "pool_ew": pool_metrics,
                            "style_matched_ew": style_metrics,
                            "excess_vs_pool": excess_pool,
                            "excess_vs_style": excess_style,
                        }
                    tier_block[str(top_k)] = cost_block
                label_block[tier] = tier_block
            horizon_block[label_name] = label_block

            # 折叠胜率（Top-50，0.20% 成本，以池等权为基准的日均 cohort 收益差）。
            folds = _split_folds(oos_dates, 6)
            wins = 0
            for fold in folds:
                fold_set = set(fold)
                strategy = {
                    day: codes[:50]
                    for day, codes in selected_by_tier["amt65"].items()
                    if day in fold_set
                }
                pool = {day: codes for day, codes in pool_by_tier["amt65"].items() if day in fold_set}
                strat_cohorts = _cohort_daily_returns(strategy, calendar, position, values, column_of, horizon)
                pool_cohorts = _cohort_daily_returns(pool, calendar, position, values, column_of, horizon)
                common = sorted(set(strat_cohorts) & set(pool_cohorts))
                if not common:
                    continue
                strat_mean = float(np.mean([np.mean(strat_cohorts[pos]) for pos in common]))
                pool_mean = float(np.mean([np.mean(pool_cohorts[pos]) for pos in common]))
                if strat_mean > pool_mean:
                    wins += 1
            fold_wins[f"{horizon}:{label_name}"] = wins

        results[str(horizon)] = horizon_block

    return {
        "phase": 2,
        "meta": dict(meta),
        "features": feature_columns,
        "folds": _split_folds(oos_dates, 6),
        "fold_wins": fold_wins,
        "horizons": results,
        "notes": [
            "模型固定 HistGradientBoostingRegressor(max_depth=3, max_iter=200, lr=0.05, l2=1.0)，OOS 不做网格调参",
            "每个 fold 只用 fold 起点前 H 个交易日之外的数据训练（embargo=H）",
            "净值用 nav.tranche_nav 按 H 个入场日一块拼接；成本 0.20%/0.30% 分别报告",
            "Style-Matched EW 仅按市值三档匹配；PIT 行业表缺失，未做行业匹配",
        ],
    }


# ── CLI ─────────────────────────────────────────────────────────────


def _parse_horizons(text: str) -> list[int]:
    values: list[int] = []
    for item in str(text).replace(";", ",").split(","):
        item = item.strip()
        if not item:
            continue
        number = int(item)
        if number <= 0:
            raise argparse.ArgumentTypeError("horizons 必须为正整数")
        values.append(number)
    if not values:
        raise argparse.ArgumentTypeError("至少需要一个 horizon")
    return sorted(set(values))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="GOT v6 13:30 截断特征审计（Phase 1 Discovery / Phase 2 封存 OOS）"
    )
    parser.add_argument("--store-dir", default=DEFAULT_STORE_DIR)
    parser.add_argument("--daily-cache", required=True)
    parser.add_argument("--xdxr-cache", default=DEFAULT_XDXR_CACHE)
    parser.add_argument("--discovery-start", required=True)
    parser.add_argument("--discovery-end", default=DEFAULT_DISCOVERY_END)
    parser.add_argument("--oos-start", default=DEFAULT_OOS_START)
    parser.add_argument("--oos-end", default=DEFAULT_OOS_END)
    parser.add_argument("--phase", type=int, choices=(1, 2), default=1)
    parser.add_argument("--allow-oos", action="store_true")
    parser.add_argument("--horizons", default=DEFAULT_HORIZONS)
    parser.add_argument("--out", default=DEFAULT_OUT)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args(argv)

    if args.phase == 2 and not args.allow_oos:
        print(
            "[ERROR] Phase 2 会读取封存 OOS；必须显式传入 --allow-oos",
            file=sys.stderr,
        )
        return 2

    discovery_start = _norm_date(args.discovery_start)
    discovery_end = _norm_date(args.discovery_end)
    oos_start = _norm_date(args.oos_start)
    oos_end = _norm_date(args.oos_end)
    if not all((discovery_start, discovery_end, oos_start, oos_end)):
        print("[ERROR] 日期参数无法解析", file=sys.stderr)
        return 2
    if discovery_start > discovery_end:
        print("[ERROR] --discovery-start 晚于 --discovery-end", file=sys.stderr)
        return 2
    if oos_start > oos_end:
        print("[ERROR] --oos-start 晚于 --oos-end", file=sys.stderr)
        return 2

    try:
        horizons = _parse_horizons(args.horizons)
    except (ValueError, argparse.ArgumentTypeError) as exc:
        print(f"[ERROR] --horizons 无效: {exc}", file=sys.stderr)
        return 2
    store_dir = _resolve(args.store_dir)
    daily_cache = _resolve(args.daily_cache)
    xdxr_cache = _resolve(args.xdxr_cache)
    out_path = _resolve(args.out)

    if not daily_cache.exists():
        print(f"[ERROR] 日线缓存不存在: {daily_cache}", file=sys.stderr)
        return 2
    if not xdxr_cache.exists():
        print(f"[ERROR] XDXR 缓存不存在: {xdxr_cache}", file=sys.stderr)
        return 2

    try:
        if args.phase == 1:
            if discovery_start >= oos_start:
                print("[ERROR] Phase 1 发现期必须早于 OOS 起点", file=sys.stderr)
                return 2
            panel_end = min(discovery_end, _shift_date(oos_start, -1))
            panel, meta = build_panel(
                store_dir=store_dir,
                daily_cache=daily_cache,
                xdxr_cache=xdxr_cache,
                analysis_start=discovery_start,
                panel_end=panel_end,
                horizons=horizons,
                limit=args.limit,
                phase1_oos_guard=oos_start,
            )
            panel = apply_eligibility(panel)
            dates = sorted(panel["trade_date"].unique())
            if len(dates) <= max(horizons):
                print("[ERROR] 发现期交易日不足以满足 embargo", file=sys.stderr)
                return 2
            label_cutoff = dates[-1 - max(horizons)]
            panel = add_labels(panel, horizons, label_cutoff)
            panel = panel[panel["trade_date"] <= label_cutoff].copy()
            panel = _neutralize(panel, ALL_FEATURES)
            meta["n_rows"] = int(len(panel))
            meta["n_dates"] = int(panel["trade_date"].nunique())
            meta["n_codes"] = int(panel["code"].nunique())
            payload = run_phase1(panel, meta, horizons)
            payload["meta"]["label_cutoff"] = label_cutoff
            payload["meta"]["eligible_rows"] = int(panel["eligible"].sum())
            payload["meta"]["tier_rows"] = {
                "amt65": int(panel["tier_amt65"].sum()),
                "amt130": int(panel["tier_amt130"].sum()),
            }
            payload["meta"]["horizons"] = horizons
            _atomic_write_json(out_path, payload)
            print(
                f"Phase 1 完成：{meta['n_codes']} 只 / {meta['n_dates']} 日 / "
                f"Gate 1 {'PASS' if payload['pass'] else 'FAIL'} → {out_path}",
                flush=True,
            )
            return 0

        # Phase 2（已通过 --allow-oos 守卫）
        panel_end = oos_end
        panel, meta = build_panel(
            store_dir=store_dir,
            daily_cache=daily_cache,
            xdxr_cache=xdxr_cache,
            analysis_start=discovery_start,
            panel_end=panel_end,
            horizons=horizons,
            limit=args.limit,
            phase1_oos_guard=None,
        )
        panel = apply_eligibility(panel)
        dates = sorted(panel["trade_date"].unique())
        if len(dates) <= max(horizons):
            print("[ERROR] 样本不足以满足 embargo", file=sys.stderr)
            return 2
        label_cutoff = dates[-1 - max(horizons)]
        panel = add_labels(panel, horizons, label_cutoff)
        panel = _neutralize(panel, ALL_FEATURES)
        payload = run_phase2(
            panel,
            meta,
            horizons,
            discovery_end=discovery_end,
            oos_start=oos_start,
            oos_end=oos_end,
        )
        payload["meta"]["label_cutoff"] = label_cutoff
        payload["meta"]["horizons"] = horizons
        _atomic_write_json(out_path, payload)
        print(f"Phase 2 完成：{meta['n_codes']} 只 / {meta['n_dates']} 日 → {out_path}", flush=True)
        return 0
    except FileNotFoundError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        print(f"[ERROR] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
