# -*- coding: utf-8 -*-
"""Node 2 防御供数（v5_defensive Stage 1）：个股清洗、板块三分类与只读宏观。

本模块是**纯计算 / 零网络**的旁路供数层：

* ``stock_hygiene_snapshot``：13:30 时点的个股硬过滤 + 三维排雷分；
* ``sector_supply_table``：由本地 PIT 成分股反推板块 ``veto_shell /
  dormant / active_core`` 三分类，以及派发软降权标记；拥挤背离由 Node 6 判定；
* ``macro_context_readonly``：全市场宽度、成交额分位、涨停溢价等只读环境。

所有输出严格使用 ``trade_date <= as_of`` 的行，不读取未来数据。生产 ``v2``
零侵入：本模块只新增文件，不被既有 Node 2 / Node 6 默认路径导入。
"""

from __future__ import annotations

import json
import logging
import math
import re
from dataclasses import dataclass, field
from datetime import date as _date
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

_LOGGER = logging.getLogger(__name__)

__all__ = [
    "DefensiveSupply",
    "prepare_panel",
    "compute_daily_vol_surge_proxy",
    "compute_board_position_ma60",
    "build_stock_hygiene",
    "build_sector_supply_table",
    "build_macro_context_readonly",
    "build_defensive_supply",
    "build_board_turnover_share_history",
    "build_supply_for_date",
    "load_board_members",
    "save_supply_snapshot",
    "load_supply_snapshot",
    "VETO_WEIGHTS",
]

# 冻结口径（与 docs/got/RESEARCH_REDLINES_AND_ASSETS.md 及 v7.5 一致）
VETO_WEIGHTS: dict[str, float] = {
    "vol_20d": 0.50,
    "abn_turn_5_60": 0.25,
    "neg_surge_ret_15d": 0.25,
}
_MIN_VETO_FEATURES = 2
_VETO_RED = 0.80
_HEALTHY_MIN = 3
_DORMANT_QUANTILE = 0.30
_DISTRIBUTION_PCT = 0.75
_DISTRIBUTION_ALERT = 0.35
_DISTRIBUTION_COVERAGE_MIN = 0.85
_DISTRIBUTION_MIN_COVERED = 5
_HARD_MIN_AMOUNT = 1e8
_MIN_LISTED_DAYS = 60
_CHASING_RATIO = 0.70
_MAX_HISTORY_DAYS = 10_000
# 本地 TDX 除权除息缓存（PIT 流通股本兜底）；单位：panhouliutong 为万股。
_DEFAULT_XDXR_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "_replay" / "v6_xdxr_events.json"
)
_XDXR_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

_STOCK_KEYS = (
    "code",
    "name",
    "board_codes",
    "boards",
    "is_st",
    "is_suspended",
    "listed_days",
    "avg_amt_20d",
    "intraday_chasing",
    "ret_1330",
    "limit_pct",
    "vol_20d",
    "abn_turn_5_60",
    "neg_vol_surge_ret_15d",
    "pct_vol_20d",
    "pct_abn_turn",
    "pct_neg_surge",
    "veto_score",
    "veto_red",
    "hard_filter_reasons",
    "is_healthy_tradeable",
    "float_mv",
    "float_shares_basis",
)

# 生产/测试共用的附加列：build_stock_hygiene 额外保留 amount / close，
# 供 build_sector_supply_table 精确计算板块成交额占比；最终 DefensiveSupply
# 的 stocks 仍按契约裁剪为 _STOCK_KEYS。
_HYGIENE_EXTRA_KEYS = ("amount", "close")


@dataclass
class DefensiveSupply:
    """Node 2 防御供数的四通道快照。"""

    as_of: str
    stocks: dict[str, dict] = field(default_factory=dict)
    sectors: dict[str, dict] = field(default_factory=dict)
    macro: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        """返回可直接写盘/比对的普通字典。"""
        return {
            "as_of": _as_of_str(self.as_of),
            "stocks": self.stocks,
            "sectors": self.sectors,
            "macro": self.macro,
            "meta": self.meta,
        }


# ---------------------------------------------------------------------------
# 基础数值 / 日期 / 布尔工具
# ---------------------------------------------------------------------------


def _as_of_str(value: Any) -> str:
    """把 str/date/datetime/Timestamp 统一成 ISO ``YYYY-MM-DD``。"""
    if isinstance(value, pd.Timestamp):
        value = value.date()
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, _date):
        return value.isoformat()
    text = str(value).strip()
    return text[:10]


def _finite_float(value: Any) -> float | None:
    """任意值 -> 有限 float；非有限/不可转换返回 ``None``。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return out


def _clean_number(value: Any) -> float | None:
    """输出侧数值清洗：numpy 标量转 Python，NaN/inf 转 None。"""
    if isinstance(value, (np.integer, np.floating, np.bool_)):
        value = value.item()
    return _finite_float(value)


def _json_safe(value: Any) -> Any:
    """把快照递归转成 JSON-safe：NaN/inf -> None，numpy -> Python 标量。"""
    if isinstance(value, (_date, datetime)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (np.integer, np.floating, np.bool_)):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _norm_code(value: Any) -> str:
    """股票/板块代码归一：六位数字补零，带后缀代码提取前六位。"""
    if isinstance(value, (float, np.floating)) and math.isfinite(value) and float(value).is_integer():
        value = int(value)
    text = str(value).strip()
    if not text:
        return text
    if text.isdigit():
        return text.zfill(6)
    match = re.search(r"(\d{6})", text)
    return match.group(1) if match else text


def _numeric(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame.columns:
        return pd.Series(np.nan, index=frame.index, dtype="float64")
    return pd.to_numeric(frame[column], errors="coerce")


def _first_column(frame: pd.DataFrame, names: Iterable[str]) -> pd.Series | None:
    for name in names:
        if name in frame.columns:
            return frame[name]
    return None


def _coerce_bool(series: pd.Series) -> pd.Series:
    """稳健布尔转换：字符串 ``true/1/yes/y`` 为真，NaN 为假。"""
    if series is None:
        return pd.Series(False, index=pd.RangeIndex(0), dtype=bool)
    if pd.api.types.is_bool_dtype(series):
        return series.fillna(False).astype(bool)
    if pd.api.types.is_numeric_dtype(series):
        return series.fillna(0).astype("float64") != 0.0
    text = series.astype(str).str.strip().str.lower()
    return text.isin({"true", "1", "yes", "y", "t"})


def _st_series(frame: pd.DataFrame) -> pd.Series:
    if "is_st" in frame.columns:
        return _coerce_bool(frame["is_st"])
    if "name" in frame.columns:
        return frame["name"].astype(str).str.contains("ST", case=False, na=False)
    return pd.Series(False, index=frame.index, dtype=bool)


def _inferred_limit_pct(frame: pd.DataFrame) -> pd.Series:
    """按代码前缀推断涨跌停比例（ST 优先 5%）。"""
    codes = frame["code"].astype(str) if "code" in frame.columns else pd.Series("", index=frame.index)
    pct = pd.Series(0.10, index=frame.index, dtype="float64")
    pct.loc[codes.str.startswith(("688", "689", "300", "301"), na=False)] = 0.20
    pct.loc[codes.str.startswith(("8", "4"), na=False)] = 0.30
    pct.loc[_st_series(frame).to_numpy(dtype=bool)] = 0.05
    return pct


def _midrank(series: pd.Series) -> pd.Series:
    """截面 midrank： ``(rank - 1) / (n - 1)``，单样本返回 NaN。"""
    values = pd.to_numeric(series, errors="coerce")
    rank = values.rank(method="average")
    count = int(values.notna().sum())
    if count <= 1:
        return pd.Series(np.nan, index=series.index, dtype="float64")
    return (rank - 1.0) / (count - 1.0)


def _slice_as_of(panel: pd.DataFrame, as_of: str) -> pd.DataFrame:
    """仅保留 ``trade_date <= as_of`` 的行（不修改调用方）。"""
    if panel is None or not isinstance(panel, pd.DataFrame):
        raise ValueError("panel 必须是 pandas.DataFrame")
    if panel.empty:
        return panel.copy()
    frame = panel.copy()
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    return frame.loc[frame["trade_date"] <= as_of].reset_index(drop=True)


def _load_xdxr_payload(path: Path) -> dict[str, Any]:
    """读取 ``v6_xdxr_events.json`` 的 ``codes`` 段（按路径+mtime 缓存）。"""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    key = str(path.resolve())
    cached = _XDXR_CACHE.get(key)
    if cached is not None and cached[0] == mtime:
        return cached[1]
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError, TypeError, UnicodeDecodeError):
        return {}
    codes = payload.get("codes") if isinstance(payload, Mapping) else None
    events = dict(codes) if isinstance(codes, Mapping) else {}
    _XDXR_CACHE[key] = (mtime, events)
    return events


def _xdxr_float_shares(
    events: Mapping[str, Any], code: str, as_of: str
) -> float | None:
    """按 ``date <= as_of`` 的最新非空 ``panhouliutong`` 取 PIT 流通股本（股）。

    单位由万股换算为股（×1e4）。category 15 为不可信哨兵行（如 000691
    的 5.0），显式排除；其余携带非零 ``panhouliutong`` 的股本事件
    （送配/增发/可转债上市等）均参与，避免只认 {2,3,5,9} 时漏掉更近的
    增发上市导致股本倒退。
    """
    payload = events.get(code)
    if not isinstance(payload, Mapping):
        return None
    rows = payload.get("xdxr")
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        return None
    best_date: str | None = None
    best_shares: float | None = None
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        try:
            category = int(float(row.get("category")))
        except (TypeError, ValueError):
            category = None
        if category == 15:
            continue
        shares_wan = _finite_float(row.get("panhouliutong"))
        if shares_wan is None or shares_wan <= 0.0:
            continue
        try:
            iso = _date(
                int(row.get("year")), int(row.get("month")), int(row.get("day"))
            ).isoformat()
        except (TypeError, ValueError, OverflowError):
            continue
        if iso > as_of:
            continue
        if best_date is None or iso >= best_date:
            best_date = iso
            best_shares = shares_wan * 10_000.0
    return best_shares


def _fill_float_shares_from_xdxr(
    frame: pd.DataFrame,
    *,
    as_of: str,
    xdxr_path: str | Path | None = None,
) -> tuple[pd.DataFrame, dict[str, str]]:
    """为 ``as_of`` 当日缺 ``float_shares`` 的行补 PIT 流通股本。

    只覆盖当日行（历史行保持原值，避免用当日 PIT 股本回填历史）；未覆盖
    标的（如北交所 920）显式保持缺失。返回 ``(frame, code->basis)``，
    ``basis`` ∈ ``{snapshot, xdxr, missing}``。当 ``turnover`` 缺失时用
    ``morning_volume / float_shares`` 现算；不静默前向填充。
    """
    if (
        frame is None
        or frame.empty
        or "code" not in frame.columns
        or "trade_date" not in frame.columns
    ):
        return frame, {}
    out = frame.copy()
    if "float_shares" not in out.columns:
        out["float_shares"] = np.nan
    if "turnover" not in out.columns:
        # 保留 prepare_panel 的列名回退语义：有 turnover_1330 时先沿用它。
        if "turnover_1330" in out.columns:
            out["turnover"] = out["turnover_1330"]
        else:
            out["turnover"] = np.nan
    out["float_shares"] = pd.to_numeric(out["float_shares"], errors="coerce")
    out["turnover"] = pd.to_numeric(out["turnover"], errors="coerce")
    if "turnover_1330" in out.columns:
        out["turnover"] = out["turnover"].where(
            out["turnover"].notna(),
            pd.to_numeric(out["turnover_1330"], errors="coerce"),
        )
    volume = (
        pd.to_numeric(out["morning_volume"], errors="coerce")
        if "morning_volume" in out.columns
        else pd.Series(np.nan, index=out.index, dtype="float64")
    )

    codes = out["code"].map(_norm_code)
    trade_dates = out["trade_date"].astype(str).str.slice(0, 10)
    is_as_of = trade_dates == as_of
    shares_ok = out["float_shares"].notna() & (out["float_shares"] > 0.0)
    missing = is_as_of & ~shares_ok

    basis: dict[str, str] = {}
    for index in out.index[is_as_of.to_numpy(dtype=bool)]:
        code = codes.loc[index]
        basis[str(code)] = "snapshot" if bool(shares_ok.loc[index]) else "missing"

    if bool(missing.any()):
        path = Path(xdxr_path) if xdxr_path is not None else _DEFAULT_XDXR_PATH
        events = _load_xdxr_payload(path)
        for index in out.index[missing.to_numpy(dtype=bool)]:
            code = str(codes.loc[index])
            shares = _xdxr_float_shares(events, code, as_of)
            if shares is None or not math.isfinite(shares) or shares <= 0.0:
                continue
            out.at[index, "float_shares"] = shares
            basis[code] = "xdxr"

    turnover_ok = out["turnover"].notna() & (out["turnover"] > 0.0)
    shares_ok = out["float_shares"].notna() & (out["float_shares"] > 0.0)
    derivable = (~turnover_ok) & shares_ok & volume.notna()
    if bool(derivable.any()):
        out.loc[derivable, "turnover"] = (
            volume.loc[derivable] / out.loc[derivable, "float_shares"]
        )
    return out, basis


def _detect_panel_trading_gaps(
    panel: pd.DataFrame,
    *,
    is_trading_day: Any = None,
) -> list[str]:
    """检测面板首尾交易日之间缺失的交易日，返回升序 ISO 日期列表。

    周末硬性跳过；默认用真实交易日历 ``is_market_open('cn', d)``，日历不可用
    时按「仅周末休市」fail-open。``is_trading_day`` 可注入用于确定性单测，
    接收 ``datetime.date`` 返回布尔值。
    """
    if panel is None or not isinstance(panel, pd.DataFrame) or panel.empty:
        return []
    if "trade_date" not in panel.columns:
        return []
    parsed: set[_date] = set()
    for raw in panel["trade_date"].dropna():
        text = str(raw).strip()[:10]
        try:
            parsed.add(datetime.strptime(text, "%Y-%m-%d").date())
        except ValueError:
            continue
    if len(parsed) < 2:
        return []
    ordered = sorted(parsed)
    first, last = ordered[0], ordered[-1]

    calendar_fn = None
    if is_trading_day is None:
        try:
            from src.core.trading_calendar import is_market_open

            calendar_fn = is_market_open
        except Exception:
            calendar_fn = None

    missing: list[str] = []
    current = first
    one_day = pd.Timedelta(days=1)
    while current <= last:
        if current not in parsed and current.weekday() < 5:
            if is_trading_day is not None:
                try:
                    is_open = bool(is_trading_day(current))
                except Exception:
                    is_open = True
            elif calendar_fn is not None:
                try:
                    is_open = bool(calendar_fn("cn", current))
                except Exception:
                    is_open = True
            else:
                is_open = True
            if is_open:
                missing.append(current.isoformat())
        current = (pd.Timestamp(current) + one_day).date()
    return missing


def _trim_panel_lookback(panel: pd.DataFrame, history_days: int) -> pd.DataFrame:
    """按交易日截取最近 ``history_days`` 个自然交易日（不看未来）。"""
    if panel is None or panel.empty:
        return panel
    gaps = _detect_panel_trading_gaps(panel)
    if gaps:
        _LOGGER.warning(
            "面板 trade_date 存在 %d 个缺失交易日且无停牌标记: %s",
            len(gaps),
            ", ".join(gaps[:20]),
        )
    if history_days <= 0:
        return panel
    dates = sorted(set(panel["trade_date"].astype(str).str.slice(0, 10)))
    if len(dates) <= history_days:
        return panel
    keep = set(dates[-history_days:])
    return panel.loc[panel["trade_date"].astype(str).str.slice(0, 10).isin(keep)].copy()


# ---------------------------------------------------------------------------
# 面板预处理
# ---------------------------------------------------------------------------


def prepare_panel(panel: pd.DataFrame, *, history_days: int = 60) -> pd.DataFrame:
    """规范化面板并补算冻结特征列；返回副本，绝不修改调用方。

    ``history_days`` 只用于调用方对齐回看深度，本函数不做截断（截断会改变
    滚动窗口口径；截断应在 ``build_supply_for_date`` 等入口完成）。
    """
    if panel is None or not isinstance(panel, pd.DataFrame):
        raise ValueError("panel 必须是 pandas.DataFrame")
    missing = [column for column in ("trade_date", "code") if column not in panel.columns]
    if missing:
        raise ValueError(f"prepare_panel 缺少列: {missing}")

    frame = panel.copy()
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    frame["code"] = frame["code"].map(_norm_code)

    numeric_columns = (
        "close",
        "prev_close",
        "close_1330",
        "amount",
        "morning_amount",
        "amount_1330",
        "turnover",
        "turnover_1330",
        "turnover_full",
        "float_shares",
        "float_mv",
        "vol_20d",
        "vol_surge_ret_15d",
        "abn_turn_5_60",
        "neg_vol_surge_ret_15d",
        "avg_amt_20d",
        "limit_pct",
        "ret_1330",
        "listed_days",
    )
    for column in numeric_columns:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")

    # 同一 (code, date) 只保留最后一条，防止滚动窗口重复计数。
    frame = frame.sort_values(["code", "trade_date"], kind="mergesort")
    frame = frame.drop_duplicates(["code", "trade_date"], keep="last").reset_index(drop=True)

    # 成交额统一列名：优先 amount，其次 13:30 / 早盘口径。
    if "amount" not in frame.columns:
        for alias in ("morning_amount", "amount_1330"):
            if alias in frame.columns:
                frame["amount"] = pd.to_numeric(frame[alias], errors="coerce")
                break
        else:
            frame["amount"] = np.nan

    # 收盘价统一列名：v7 面板只有 `close_1330`，卫生快照/市值必须以它为准。
    if "close" not in frame.columns:
        for alias in ("close_1330", "daily_vwap_adj", "prev_close"):
            if alias in frame.columns:
                frame["close"] = pd.to_numeric(frame[alias], errors="coerce")
                break
        else:
            frame["close"] = np.nan
    elif "close_1330" in frame.columns:
        frame["close"] = frame["close"].where(
            frame["close"].notna(),
            pd.to_numeric(frame["close_1330"], errors="coerce"),
        )
    # 停牌占位零价/负价不参与收益与波动率计算，避免历史快照里的 0 在
    # 复牌日被 pct_change 放大成 inf 或 -100%。
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame["close"] = frame["close"].where(frame["close"] > 0.0)
    if "ret_1330" in frame.columns:
        frame["ret_1330"] = pd.to_numeric(frame["ret_1330"], errors="coerce").where(
            frame["close"] > 0.0
        )

    # 涨跌停比例：显式列优先，缺失行用代码前缀 + ST 推断补齐。
    inferred = _inferred_limit_pct(frame)
    if "limit_pct" in frame.columns:
        frame["limit_pct"] = frame["limit_pct"].where(
            frame["limit_pct"].notna(), inferred
        )
    else:
        frame["limit_pct"] = inferred

    # 20 日均额（当前包含在窗口内）。
    if "avg_amt_20d" not in frame.columns:
        frame["avg_amt_20d"] = frame.groupby("code", sort=False)["amount"].transform(
            lambda values: values.rolling(20, min_periods=1).mean()
        )

    # 20 日波动率（若调用方未提供）：日收益滚动标准差。
    if "vol_20d" not in frame.columns:
        close = _numeric(frame, "close")
        returns = close.groupby(frame["code"], sort=False).pct_change(fill_method=None)
        frame["vol_20d"] = returns.groupby(frame["code"], sort=False).transform(
            lambda values: values.rolling(20, min_periods=10).std()
        )

    # 异常换手比：5 日均换手 / 60 日均换手（分母 > 0）。
    if "abn_turn_5_60" not in frame.columns:
        turnover = _first_column(frame, ("turnover", "turnover_1330"))
        if turnover is None:
            turnover = pd.Series(np.nan, index=frame.index, dtype="float64")
        else:
            turnover = pd.to_numeric(turnover, errors="coerce")
        grouped = turnover.groupby(frame["code"], sort=False)
        turn5 = grouped.transform(lambda values: values.rolling(5, min_periods=3).mean())
        turn60 = grouped.transform(lambda values: values.rolling(60, min_periods=20).mean())
        denominator = turn60.to_numpy(dtype="float64")
        numerator = turn5.to_numpy(dtype="float64")
        with np.errstate(divide="ignore", invalid="ignore"):
            ratio = np.where(denominator > 0.0, numerator / denominator, np.nan)
        frame["abn_turn_5_60"] = ratio

    # 负向放量收益：``-vol_surge_ret_15d``；源缺失则保留 NaN。
    if "neg_vol_surge_ret_15d" not in frame.columns:
        if "vol_surge_ret_15d" in frame.columns:
            frame["neg_vol_surge_ret_15d"] = -frame["vol_surge_ret_15d"]
        else:
            frame["neg_vol_surge_ret_15d"] = np.nan

    return frame


def compute_daily_vol_surge_proxy(
    panel: pd.DataFrame,
    as_of: str | _date,
    *,
    lookback_days: int = 15,
    min_days: int = 10,
    top_fraction: float = 0.2,
) -> tuple[dict[str, float | None], dict[str, Any]]:
    """用日线 + 13:30 快照代理 ``vol_surge_ret_15d``（方案 B，不依赖 30m 库）。

    口径：只取 ``trade_date <= as_of`` 的最近 ``lookback_days`` 个交易日；
    单日收益优先 ``close_1330 / prev_close - 1``（``close_1330`` 缺失回退
    ``close``；``prev_close`` 缺失/非正时回退按日排序的收盘 ``pct_change``）；
    成交额优先 ``amount``（行内缺失回退 ``morning_amount``）。每只股票要求
    至少 ``min_days`` 个有效日，取成交额最高的
    ``max(1, ceil(top_fraction * n))`` 日收益均值。历史不足返回 ``None``，
    绝不伪造 0。
    """
    asof = _as_of_str(as_of)
    meta: dict[str, Any] = {
        "basis": "missing",
        "method": "top20_amount_days_mean_return_15d",
        "lookback_days": int(lookback_days),
        "min_days": int(min_days),
        "n_codes": 0,
        "resolved": 0,
        "coverage": 0.0,
        "value_date": asof,
    }
    if panel is None or not isinstance(panel, pd.DataFrame) or panel.empty:
        return {}, meta
    if "trade_date" not in panel.columns or "code" not in panel.columns:
        raise ValueError("panel 缺少 trade_date/code 列")

    frame = panel.copy()
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    frame["code"] = frame["code"].map(_norm_code)
    frame = frame.loc[frame["trade_date"] <= asof]
    if frame.empty or lookback_days <= 0:
        return {}, meta
    keep_dates = sorted(frame["trade_date"].unique())[-int(lookback_days):]
    frame = frame.loc[frame["trade_date"].isin(keep_dates)].copy()
    frame = (
        frame.sort_values(["code", "trade_date"], kind="mergesort")
        .drop_duplicates(["code", "trade_date"], keep="last")
        .reset_index(drop=True)
    )
    codes = sorted(frame["code"].astype(str).unique())
    values: dict[str, float | None] = {code: None for code in codes}
    meta["n_codes"] = len(codes)
    if not codes:
        return values, meta

    price = _numeric(frame, "close_1330")
    price = price.where(price.notna(), _numeric(frame, "close"))
    price = price.where(price > 0.0)
    amount = _numeric(frame, "amount")
    amount = amount.where(amount.notna(), _numeric(frame, "morning_amount"))
    prev_close = _numeric(frame, "prev_close")
    explicit_mask = prev_close > 0.0
    with np.errstate(divide="ignore", invalid="ignore"):
        explicit = price / prev_close.where(prev_close > 0.0) - 1.0
        pct = price.groupby(frame["code"], sort=False).pct_change(fill_method=None)
        ret = explicit.where(explicit_mask, pct)
    frame = frame.assign(
        _ret=pd.to_numeric(ret, errors="coerce"),
        _amount=pd.to_numeric(amount, errors="coerce"),
    )

    resolved = 0
    for code in codes:
        sub = frame.loc[frame["code"] == code, ["trade_date", "_ret", "_amount"]]
        ret_values = sub["_ret"].to_numpy(dtype="float64")
        amt_values = sub["_amount"].to_numpy(dtype="float64")
        finite = np.isfinite(ret_values) & np.isfinite(amt_values)
        valid = sub.loc[finite]
        if len(valid) < int(min_days) or valid["trade_date"].nunique() < int(min_days):
            continue
        top_k = max(1, int(math.ceil(float(top_fraction) * len(valid))))
        top = valid.sort_values("_amount", ascending=False, kind="mergesort").head(top_k)
        value = float(top["_ret"].mean())
        if not math.isfinite(value):
            continue
        values[code] = value
        resolved += 1
    meta["resolved"] = resolved
    meta["coverage"] = float(resolved / len(codes)) if codes else 0.0
    if resolved > 0:
        meta["basis"] = "daily_proxy_1330"
    return values, meta


# ---------------------------------------------------------------------------
# 个股卫生快照
# ---------------------------------------------------------------------------


def _veto_score_frame(frame: pd.DataFrame) -> pd.Series:
    """按冻结权重计算三维 midrank 排雷分；至少 2 项有效才给分。"""
    ranks = pd.DataFrame(
        {
            "vol_20d": _midrank(frame["vol_20d"]),
            "abn_turn_5_60": _midrank(frame["abn_turn_5_60"]),
            "neg_surge_ret_15d": _midrank(frame["neg_vol_surge_ret_15d"]),
        },
        index=frame.index,
    )
    weights = pd.Series(VETO_WEIGHTS, dtype="float64")
    available = ranks.notna()
    weight_sum = available.mul(weights, axis=1).sum(axis=1)
    weighted = ranks.fillna(0.0).mul(weights, axis=1).sum(axis=1)
    score = weighted / weight_sum.where(weight_sum > 0.0)
    return score.where(available.sum(axis=1) >= _MIN_VETO_FEATURES)


def build_stock_hygiene(
    panel: pd.DataFrame,
    *,
    as_of: str | _date,
    xdxr_path: str | Path | None = None,
) -> pd.DataFrame:
    """输出 ``as_of`` 当日每只个股的确定性卫生快照（一行一码）。

    只使用 ``trade_date <= as_of`` 的行；所有截面分位在当日截面内计算。
    当日缺 ``float_shares`` 时按本地 XDXR 缓存（``v6_xdxr_events.json``）做
    PIT 兜底，并输出 ``float_shares_basis`` ∈ ``{snapshot, xdxr, missing}``。
    额外保留 ``amount`` / ``close`` 两列供板块占比精确计算，最终
    :class:`DefensiveSupply` 会按契约裁剪。
    """
    asof = _as_of_str(as_of)
    sliced = _slice_as_of(panel, asof)
    if sliced.empty:
        return pd.DataFrame(columns=list(_STOCK_KEYS) + list(_HYGIENE_EXTRA_KEYS))
    filled, basis = _fill_float_shares_from_xdxr(sliced, as_of=asof, xdxr_path=xdxr_path)
    frame = prepare_panel(filled)
    # 方案 B：当日缺失的 vol_surge_ret_15d 用日线 + 13:30 快照代理补齐，
    # 已显式提供的观测值保持不变。
    if not frame.empty:
        if "vol_surge_ret_15d" not in frame.columns:
            frame["vol_surge_ret_15d"] = np.nan
        asof_mask = frame["trade_date"] == asof
        vol_surge_values = _numeric(frame, "vol_surge_ret_15d").to_numpy(dtype="float64")
        missing_mask = asof_mask & pd.Series(
            ~np.isfinite(vol_surge_values), index=frame.index
        )
        if bool(missing_mask.any()):
            proxy_values, _proxy_meta = compute_daily_vol_surge_proxy(frame, asof)
            if "neg_vol_surge_ret_15d" not in frame.columns:
                frame["neg_vol_surge_ret_15d"] = np.nan
            fill_codes = frame.loc[missing_mask, "code"].astype(str)
            filled_values = pd.Series(
                [proxy_values.get(code) for code in fill_codes],
                index=frame.index[missing_mask],
                dtype="float64",
            )
            frame.loc[missing_mask, "vol_surge_ret_15d"] = filled_values
            neg_values = _numeric(frame, "neg_vol_surge_ret_15d").to_numpy(
                dtype="float64"
            )
            neg_missing = missing_mask & pd.Series(
                ~np.isfinite(neg_values), index=frame.index
            )
            if bool(neg_missing.any()):
                frame.loc[neg_missing, "neg_vol_surge_ret_15d"] = -frame.loc[
                    neg_missing, "vol_surge_ret_15d"
                ]
    snapshot = frame.loc[frame["trade_date"] == asof].copy()
    if snapshot.empty:
        return pd.DataFrame(columns=list(_STOCK_KEYS) + list(_HYGIENE_EXTRA_KEYS))
    snapshot = snapshot.sort_values("code", kind="mergesort").reset_index(drop=True)
    snapshot["float_shares_basis"] = [
        basis.get(str(code), "missing") for code in snapshot["code"]
    ]

    close = _numeric(snapshot, "close")
    eligible = (
        _coerce_bool(snapshot["eligible"])
        if "eligible" in snapshot.columns
        else pd.Series(True, index=snapshot.index, dtype=bool)
    )
    explicit_suspended = (
        _coerce_bool(snapshot["is_suspended"])
        if "is_suspended" in snapshot.columns
        else None
    )
    is_st = _st_series(snapshot)
    is_suspended = (
        explicit_suspended
        if explicit_suspended is not None
        else ((~eligible) | (close <= 0.0)).fillna(False)
    )

    list_date = _first_column(
        snapshot, ("list_date", "listed_date", "ipo_date", "listing_date")
    )
    computed_listed: pd.Series | None = None
    if list_date is not None:
        parsed = pd.to_datetime(list_date, errors="coerce")
        computed_listed = (pd.Timestamp(asof) - parsed).dt.days.astype("float64")
    if "listed_days" in snapshot.columns:
        listed_days = _numeric(snapshot, "listed_days")
        if computed_listed is not None:
            listed_days = listed_days.where(listed_days.notna(), computed_listed)
    elif computed_listed is not None:
        listed_days = computed_listed
    else:
        listed_days = pd.Series(np.nan, index=snapshot.index, dtype="float64")

    avg_amt_20d = _numeric(snapshot, "avg_amt_20d")
    limit_pct = _numeric(snapshot, "limit_pct")
    if "ret_1330" in snapshot.columns:
        ret_1330 = _numeric(snapshot, "ret_1330")
    elif "close_1330" in snapshot.columns and "prev_close" in snapshot.columns:
        prev_close = _numeric(snapshot, "prev_close")
        ret_1330 = close / prev_close.where(prev_close > 0.0) - 1.0
    else:
        ret_1330 = pd.Series(np.nan, index=snapshot.index, dtype="float64")

    intraday_chasing = (ret_1330 >= _CHASING_RATIO * limit_pct).fillna(False)
    vol_20d = _numeric(snapshot, "vol_20d")
    abn_turn = _numeric(snapshot, "abn_turn_5_60")
    neg_surge = _numeric(snapshot, "neg_vol_surge_ret_15d")

    pct_vol = _midrank(vol_20d)
    pct_abn = _midrank(abn_turn)
    pct_neg = _midrank(neg_surge)
    veto = _veto_score_frame(
        pd.DataFrame(
            {
                "vol_20d": vol_20d,
                "abn_turn_5_60": abn_turn,
                "neg_vol_surge_ret_15d": neg_surge,
            },
            index=snapshot.index,
        )
    )
    veto_red = (veto >= _VETO_RED).fillna(False)

    float_shares = _numeric(snapshot, "float_shares")
    computed_mv = float_shares * close
    if "float_mv" in snapshot.columns:
        computed_mv = computed_mv.where(computed_mv.notna(), _numeric(snapshot, "float_mv"))
    float_mv = computed_mv

    records: list[dict[str, Any]] = []
    for index, row in snapshot.iterrows():
        reasons: list[str] = []
        if bool(is_st.iloc[index]):
            reasons.append("is_st")
        if bool(is_suspended.iloc[index]):
            reasons.append("is_suspended")
        listed = _finite_float(listed_days.iloc[index])
        if listed is not None and listed < _MIN_LISTED_DAYS:
            reasons.append("listed_days_lt_60")
        avg_amount = _finite_float(avg_amt_20d.iloc[index])
        if avg_amount is not None and avg_amount < _HARD_MIN_AMOUNT:
            reasons.append("avg_amt_20d_lt_1e8")
        if bool(intraday_chasing.iloc[index]):
            reasons.append("intraday_chasing")

        red = bool(veto_red.iloc[index])
        record = {
            "code": row["code"],
            "name": str(row.get("name", row["code"])),
            "board_codes": [],
            "boards": [],
            "is_st": bool(is_st.iloc[index]),
            "is_suspended": bool(is_suspended.iloc[index]),
            "listed_days": _clean_number(listed_days.iloc[index]),
            "avg_amt_20d": _clean_number(avg_amt_20d.iloc[index]),
            "intraday_chasing": bool(intraday_chasing.iloc[index]),
            "ret_1330": _clean_number(ret_1330.iloc[index]),
            "limit_pct": _clean_number(limit_pct.iloc[index]),
            "vol_20d": _clean_number(vol_20d.iloc[index]),
            "abn_turn_5_60": _clean_number(abn_turn.iloc[index]),
            "neg_vol_surge_ret_15d": _clean_number(neg_surge.iloc[index]),
            "pct_vol_20d": _clean_number(pct_vol.iloc[index]),
            "pct_abn_turn": _clean_number(pct_abn.iloc[index]),
            "pct_neg_surge": _clean_number(pct_neg.iloc[index]),
            "veto_score": _clean_number(veto.iloc[index]),
            "veto_red": red,
            "hard_filter_reasons": reasons,
            "is_healthy_tradeable": bool(not reasons and not red),
            "float_mv": _clean_number(float_mv.iloc[index]),
            "float_shares_basis": str(
                snapshot["float_shares_basis"].iloc[index] or "missing"
            ),
            # 供板块表精确计算占比；不进入最终 DefensiveSupply.stocks。
            "amount": _clean_number(_numeric(snapshot, "amount").iloc[index]),
            "close": _clean_number(close.iloc[index]),
        }
        records.append(record)
    return pd.DataFrame(records)


# ---------------------------------------------------------------------------
# 板块供数表
# ---------------------------------------------------------------------------


def _normalise_board_members(
    board_members: Mapping[str, Any] | None,
) -> dict[str, dict]:
    """统一成分股映射为 ``{board_code: {code,name,type,codes}}``。"""
    if not isinstance(board_members, Mapping):
        return {}
    out: dict[str, dict] = {}
    for key, payload in board_members.items():
        board_code = _norm_code(key)
        if isinstance(payload, Mapping):
            name = str(payload.get("name") or payload.get("board_name") or key)
            raw_codes = (
                payload.get("codes")
                or payload.get("constituents")
                or payload.get("members")
                or []
            )
            board_type = str(payload.get("type") or payload.get("type_code") or "")
        elif isinstance(payload, Sequence) and not isinstance(payload, (str, bytes)):
            name = str(key)
            raw_codes = list(payload)
            board_type = ""
        else:
            continue
        codes = list(
            dict.fromkeys(
                _norm_code(code)
                for code in raw_codes
                if code is not None and str(code).strip()
            )
        )
        out[board_code] = {
            "code": board_code,
            "name": name,
            "type": board_type,
            "codes": codes,
        }
    return out


def compute_board_position_ma60(
    panel: pd.DataFrame,
    board_members: Mapping[str, Any] | None,
    *,
    as_of: str | _date,
    lookback_days: int = 60,
) -> dict[str, dict[str, float]]:
    """由日线/13:30 快照现算板块 MA60 位置（纯计算、不看未来）。

    对每个板块的每个成分股取 ``trade_date <= as_of`` 最近 ``lookback_days``
    个交易日，收盘优先 ``close``（缺失回退 ``close_1330``），至少 20 个有限
    收盘价才计算 ``bias = close / mean - 1``；板块偏差取成分股中位数，再对
    全部有效板块用 :func:`_midrank` 求截面分位 ``ma60_bias_pct`` (0..1)。
    数据不足的板块直接省略。
    """
    asof = _as_of_str(as_of)
    if panel is None or not isinstance(panel, pd.DataFrame) or panel.empty:
        return {}
    if "trade_date" not in panel.columns or "code" not in panel.columns:
        raise ValueError("panel 缺少 trade_date/code 列")
    frame = panel.copy()
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    frame["code"] = frame["code"].map(_norm_code)
    frame = frame.loc[frame["trade_date"] <= asof]
    if frame.empty or lookback_days <= 0:
        return {}
    price = _numeric(frame, "close")
    price = price.where(price.notna(), _numeric(frame, "close_1330"))
    frame = (
        frame.assign(_price=price)
        .sort_values(["code", "trade_date"], kind="mergesort")
        .drop_duplicates(["code", "trade_date"], keep="last")
    )
    members = _normalise_board_members(board_members)
    if not members:
        return {}
    price_by_code = {
        str(code): group for code, group in frame.groupby("code", sort=False)
    }
    board_bias: dict[str, float] = {}
    for board_code in sorted(members):
        member_codes = members[board_code]["codes"]
        biases: list[float] = []
        for member in member_codes:
            history = price_by_code.get(member)
            if history is None:
                continue
            tail = history["_price"].iloc[-int(lookback_days):]
            closes = pd.to_numeric(tail, errors="coerce").to_numpy(dtype="float64")
            closes = closes[np.isfinite(closes) & (closes > 0.0)]
            if closes.size < 20:
                continue
            mean = float(closes.mean())
            if not math.isfinite(mean) or mean <= 0.0:
                continue
            bias = float(closes[-1]) / mean - 1.0
            if math.isfinite(bias):
                biases.append(bias)
        if not biases:
            continue
        median_bias = float(np.median(np.asarray(biases, dtype="float64")))
        if math.isfinite(median_bias):
            board_bias[board_code] = median_bias
    if not board_bias:
        return {}
    series = pd.Series(board_bias, dtype="float64")
    if len(series) == 1:
        percentile = pd.Series(0.5, index=series.index, dtype="float64")
    else:
        percentile = _midrank(series)
    out: dict[str, dict[str, float]] = {}
    for board_code, bias in board_bias.items():
        pct = _finite_float(percentile.get(board_code))
        if pct is None:
            continue
        out[board_code] = {
            "ma60_bias": float(bias),
            "ma60_bias_pct": float(min(max(pct, 0.0), 1.0)),
        }
    return out


def _code_to_boards(members: Mapping[str, dict]) -> dict[str, list[dict]]:
    """``code -> [{code: board_code, name: board_name}, ...]``。"""
    mapping: dict[str, list[dict]] = {}
    for board_code, payload in sorted(members.items()):
        for code in payload.get("codes", []):
            mapping.setdefault(code, []).append(
                {"code": board_code, "name": payload.get("name", board_code)}
            )
    return mapping


def _stocks_as_records(stocks: pd.DataFrame | Mapping[str, Mapping]) -> list[dict]:
    if isinstance(stocks, pd.DataFrame):
        records = stocks.to_dict("records")
    elif isinstance(stocks, Mapping):
        records = []
        for key, value in stocks.items():
            if not isinstance(value, Mapping):
                continue
            record = dict(value)
            record.setdefault("code", key)
            records.append(record)
    else:
        raise ValueError("stocks 必须是 DataFrame 或 code->dict 映射")
    for record in records:
        record["code"] = _norm_code(record.get("code", ""))
    return sorted(records, key=lambda item: str(item["code"]))


def _amount_of(record: Mapping[str, Any]) -> float:
    amount = _finite_float(record.get("amount"))
    if amount is not None:
        return amount
    avg = _finite_float(record.get("avg_amt_20d"))
    return avg if avg is not None else 0.0


def _normalise_board_history(history: Any) -> dict[str, dict[str, float]]:
    """统一板均/板块占比历史为 ``{board: {date: share}}``。

    支持 ``{board: {date: value}}``，以及 DataFrame（index=board,
    columns=date）。缺少日期的序列不做臆测，直接忽略。
    """
    if history is None:
        return {}
    if isinstance(history, pd.DataFrame):
        out: dict[str, dict[str, float]] = {}
        for board, row in history.iterrows():
            values: dict[str, float] = {}
            for key, value in row.items():
                number = _finite_float(value)
                if number is not None:
                    values[_as_of_str(key)] = number
            out[_norm_code(board)] = values
        return out
    if not isinstance(history, Mapping):
        return {}
    out = {}
    for board, series in history.items():
        if not isinstance(series, Mapping):
            continue
        board_code = _norm_code(board)
        values = {}
        for key, value in series.items():
            number = _finite_float(value)
            if number is not None:
                values[_as_of_str(key)] = number
        out[board_code] = values
    return out


def _history_for(
    history: Mapping[str, dict[str, float]], board_code: str, board_name: str
) -> dict[str, float]:
    for key in (board_code, board_name):
        if key in history:
            return history[key]
        if _norm_code(key) in history:
            return history[_norm_code(key)]
    return {}


def _trim_history(
    history: Mapping[str, dict[str, float]], history_days: int, as_of: str
) -> dict[str, dict[str, float]]:
    """先按 ``as_of`` 截断，再保留最近 ``history_days`` 个日期。"""
    if not history:
        return {}
    dates = sorted(
        {
            date
            for values in history.values()
            for date in values
            if str(date) <= as_of
        }
    )
    if history_days <= 0:
        keep = set(dates)
    else:
        keep = set(dates[-history_days:])
    return {
        key: {
            date: value
            for date, value in values.items()
            if date in keep and str(date) <= as_of
        }
        for key, values in history.items()
    }


def _resolve_board_position(
    board_position: Any,
) -> tuple[str, float | None, float | None]:
    """共享位置解析：返回 ``(标签, ma60_bias, ma60_bias_pct)``。

    支持映射（``ma60_position`` / ``ma60_bias`` / ``ma60_bias_pct``）或
    标量分位（0..1 或 0..100）；非有限值归一为 ``None``。缺失标签固定为
    ``NA``，供既有 ``semantic_card`` 保持原口径。
    """
    if board_position is None:
        return "NA", None, None
    if isinstance(board_position, Mapping):
        bias = _finite_float(board_position.get("ma60_bias"))
        percentile = None
        for key in ("ma60_bias_pct", "pct60", "percentile", "ma60_percentile"):
            percentile = _finite_float(board_position.get(key))
            if percentile is not None:
                break
        if percentile is not None:
            if 1.0 < percentile <= 100.0:
                percentile = percentile / 100.0
            percentile = min(max(percentile, 0.0), 1.0)
        for key in ("ma60_position", "label", "position"):
            text = board_position.get(key)
            if text is not None and str(text).strip():
                return str(text).strip(), bias, percentile
        if percentile is not None:
            if percentile <= 0.33:
                band = "低位"
            elif percentile >= 0.67:
                band = "高位"
            else:
                band = "中位"
            return f"{band}(P{round(percentile * 100):d})", bias, percentile
        if bias is not None:
            return f"{bias:+.1%}", bias, None
        return "NA", None, None
    percentile = _finite_float(board_position)
    if percentile is None:
        return "NA", None, None
    if 1.0 < percentile <= 100.0:
        percentile = percentile / 100.0
    percentile = min(max(percentile, 0.0), 1.0)
    band = "低位" if percentile <= 0.33 else ("高位" if percentile >= 0.67 else "中位")
    return f"{band}(P{round(percentile * 100):d})", None, percentile


def _position_label(board_position: Any) -> str:
    """把板块位置映射转成 ``中位(P52)`` 形式的短标签；缺失返回 ``NA``。"""
    label, _, _ = _resolve_board_position(board_position)
    return label


def _flow_lookup(
    flow_metrics: Any, board_code: str, board_name: str
) -> tuple[Mapping[str, Any] | None, bool]:
    """返回 ``(flow_record, capital_missing)``。

    ``flow_metrics is None`` 时全市场都标记 ``capital_missing=True``；
    提供映射但该板块缺席时同样标记 True（不硬否决，仅天气提示）。
    """
    if flow_metrics is None:
        return None, True
    if isinstance(flow_metrics, pd.DataFrame):
        for key in (board_code, board_name):
            if key in flow_metrics.index:
                record = flow_metrics.loc[key]
                return (record.to_dict() if hasattr(record, "to_dict") else {"zscore_20d": record}), False
        return None, True
    if not isinstance(flow_metrics, Mapping):
        return None, True
    for key in (board_code, board_name):
        record = flow_metrics.get(key)
        if record is None:
            continue
        if isinstance(record, Mapping):
            return record, False
        return {"zscore_20d": record}, False
    return None, True


def build_sector_supply_table(
    stocks: pd.DataFrame | Mapping[str, Mapping],
    board_members: Mapping[str, Any],
    *,
    as_of: str | _date,
    flow_metrics: Any = None,
    board_flow_history: Any = None,
    board_position: Any = None,
) -> dict[str, dict]:
    """由个股快照 + PIT 成分股反推板块三分类与软降权标记。"""
    asof = _as_of_str(as_of)
    records = _stocks_as_records(stocks)
    lookup = {record["code"]: record for record in records}
    members = _normalise_board_members(board_members)
    # 无论调用方给不给 history_days，都必须先按 as_of 截断，杜绝未来函数。
    history = _trim_history(
        _normalise_board_history(board_flow_history), _MAX_HISTORY_DAYS, asof
    )

    market_amount = sum(_amount_of(record) for record in records)
    position_lookup = board_position if isinstance(board_position, Mapping) else {}

    table: dict[str, dict] = {}
    for board_code, payload in members.items():
        member_codes = payload["codes"]
        board_name = payload["name"]
        n_members = len(member_codes)
        member_records = [lookup[code] for code in member_codes if code in lookup]

        valid_close_count = 0
        healthy_count = 0
        numerator_mv = 0.0
        denominator_mv = 0.0
        denominator_count = 0
        day_change_numerator = 0.0
        day_change_covered_mv = 0.0
        covered_mv = 0.0
        covered_count = 0
        board_amount = 0.0
        for record in member_records:
            board_amount += _amount_of(record)
            close = _finite_float(record.get("close"))
            float_mv = _finite_float(record.get("float_mv"))
            valid_close = (close is not None and close > 0.0) or (
                float_mv is not None and float_mv > 0.0
            )
            if not valid_close:
                continue
            valid_close_count += 1
            if bool(record.get("is_healthy_tradeable")):
                healthy_count += 1
            if float_mv is None or float_mv <= 0.0:
                continue
            denominator_mv += float_mv
            denominator_count += 1
            ret_1330 = _finite_float(record.get("ret_1330"))
            if ret_1330 is not None:
                day_change_numerator += float_mv * ret_1330
                day_change_covered_mv += float_mv
            pct_abn = _finite_float(record.get("pct_abn_turn"))
            pct_neg = _finite_float(record.get("pct_neg_surge"))
            if pct_abn is None or pct_neg is None:
                continue
            covered_count += 1
            covered_mv += float_mv
            if pct_abn >= _DISTRIBUTION_PCT and pct_neg >= _DISTRIBUTION_PCT:
                numerator_mv += float_mv

        # 派发占比是「显式 NA」口径：按已覆盖成分（两个分位输入均有效）计算；
        # 市值覆盖率或覆盖家数不足时返回 None，严禁置 0.0 伪装成「0%(安全)」。
        if denominator_mv <= 0.0 or denominator_count == 0:
            distribution_risk = None
            distribution_risk_basis = "missing"
        else:
            coverage = covered_mv / denominator_mv
            min_covered = min(_DISTRIBUTION_MIN_COVERED, n_members)
            if coverage < _DISTRIBUTION_COVERAGE_MIN or covered_count < min_covered:
                distribution_risk = None
                distribution_risk_basis = "partial" if covered_count > 0 else "missing"
            else:
                distribution_risk = numerator_mv / covered_mv
                distribution_risk_basis = "observed"
        if denominator_mv > 0.0 and day_change_covered_mv > 0.0:
            board_day_change_pct = round(
                float(day_change_numerator / denominator_mv * 100.0), 4
            )
        else:
            board_day_change_pct = None
        board_day_change_coverage = (
            round(float(day_change_covered_mv / denominator_mv), 4)
            if denominator_mv > 0.0
            else 0.0
        )
        invalid_data = bool(n_members == 0 or valid_close_count == 0)
        if invalid_data or healthy_count < _HEALTHY_MIN:
            tier = "veto_shell"
        else:
            tier = "active_core"

        current_share = board_amount / market_amount if market_amount > 0.0 else 0.0
        board_history = dict(_history_for(history, board_code, board_name))
        board_history[asof] = current_share
        ordered_dates = sorted(board_history)
        ordered_values = [board_history[date] for date in ordered_dates]
        last20 = ordered_values[-20:]
        share_20d = float(np.mean(last20)) if last20 else current_share
        history_days_used = len(last20)
        last60 = ordered_values[-60:]
        if len(last60) >= 2:
            pct_series = _midrank(pd.Series(last60, dtype="float64"))
            share_pct60 = _finite_float(pct_series.iloc[-1])
        else:
            share_pct60 = None

        flow_record, capital_missing = _flow_lookup(
            flow_metrics, board_code, board_name
        )
        zscore = None
        streak_days = None
        if flow_record is not None:
            zscore = _finite_float(
                flow_record.get("zscore_20d", flow_record.get("zscore"))
            )
            streak_days = _finite_float(
                flow_record.get("streak_days", flow_record.get("streak"))
            )

        # 拥挤背离归属 Node 6（Node 3 layer3_netflow.zscore_20d + Node 2
        # turnover_share_pct60 双输入），供给侧不再产出该信号。
        crowded_divergence = None

        hard_reasons: list[str] = []
        if invalid_data:
            hard_reasons.append("invalid_data")
        if healthy_count < _HEALTHY_MIN:
            hard_reasons.append("healthy_lt_3")
        semantic_reasons: list[str] = []
        if distribution_risk is not None and distribution_risk >= _DISTRIBUTION_ALERT:
            semantic_reasons.append("distribution_risk")

        table[board_code] = {
            "code": board_code,
            "name": board_name,
            "type": payload.get("type", ""),
            "n_members": n_members,
            "valid_close_count": valid_close_count,
            "healthy_tradeable_count": healthy_count,
            "tier": tier,
            "invalid_data": invalid_data,
            "turnover_share": round(float(current_share), 6),
            "turnover_share_20d": round(float(share_20d), 6),
            "turnover_share_history_days": int(history_days_used),
            "turnover_share_pct60": (
                None if share_pct60 is None else round(float(share_pct60), 4)
            ),
            "distribution_risk": (
                None if distribution_risk is None else round(float(distribution_risk), 4)
            ),
            "distribution_risk_weighted": (
                None if distribution_risk is None else round(float(distribution_risk), 4)
            ),
            "distribution_risk_basis": distribution_risk_basis,
            "board_day_change_pct": board_day_change_pct,
            "board_day_change_coverage": board_day_change_coverage,
            "soft_downgrade": bool(
                distribution_risk is not None
                and distribution_risk >= _DISTRIBUTION_ALERT
            ),
            "crowded_divergence": crowded_divergence,
            "capital_missing": bool(capital_missing),
            "zscore_20d": None if zscore is None else round(float(zscore), 4),
            "streak_days": (
                None if streak_days is None else int(streak_days)
            ),
            "semantic_card": "",
            "hard_reasons": hard_reasons,
            "semantic_reasons": semantic_reasons,
        }

    # 冷门休眠：非空壳板块的 20 日成交占比落入全市场后 30%。
    candidates = [
        (code, row["turnover_share_20d"])
        for code, row in table.items()
        if row["tier"] != "veto_shell"
    ]
    values = np.asarray([value for _, value in candidates], dtype="float64")
    values = values[np.isfinite(values)]
    if values.size > 0:
        threshold = float(np.quantile(values, _DORMANT_QUANTILE))
        for board_code, share in candidates:
            if np.isfinite(share) and share <= threshold:
                table[board_code]["tier"] = "dormant"

    for board_code, row in table.items():
        risk = row["distribution_risk"]
        if risk is None:
            risk_text = "派发占比:NA(缺失)"
        else:
            risk_label = "警戒" if risk >= _DISTRIBUTION_ALERT else "安全"
            risk_text = f"派发占比:{risk:.0%}({risk_label})"
        key = board_code if board_code in position_lookup else row["name"]
        position = position_lookup.get(key) if isinstance(position_lookup, Mapping) else None
        position_text, position_bias, position_pct = _resolve_board_position(position)
        row["ma60_position"] = None if position_text == "NA" else position_text
        row["ma60_bias"] = _clean_number(position_bias)
        row["ma60_bias_pct"] = _clean_number(position_pct)
        # 双卡并列职责正交：技术/供给卡只保留状态/位置/健康股/派发，
        # 资金状态与 Z-Score 归口 Node 3 资金卡（避免同屏矛盾）。
        row["semantic_card"] = (
            f"状态:{row['tier']} | 位置:MA60{position_text} | "
            f"健康股:{row['healthy_tradeable_count']}/{row['n_members']} | "
            f"{risk_text}"
        )
    return table


# ---------------------------------------------------------------------------
# 全市场只读宏观上下文
# ---------------------------------------------------------------------------


def _normalise_amount_history(
    history: Mapping[str, float] | None, as_of: str
) -> dict[str, float]:
    """规范化 13:30 成交额历史：ISO 日期键、有限浮点、仅保留 ``<= as_of``。"""
    if not isinstance(history, Mapping):
        return {}
    out: dict[str, float] = {}
    for key, value in history.items():
        try:
            day = _as_of_str(key)
        except Exception:  # noqa: BLE001 - 非日期键忽略
            continue
        if len(day) != 10 or day[4] != "-" or day[7] != "-" or day > as_of:
            continue
        if len(day) == 10:
            try:
                datetime.strptime(day, "%Y-%m-%d")
            except ValueError:
                continue
        number = _finite_float(value)
        if number is None:
            continue
        out[day] = number
    return out


def build_macro_context_readonly(
    panel: pd.DataFrame,
    *,
    as_of: str | _date,
    amount_1330_history: Mapping[str, float] | None = None,
) -> dict:
    """13:30 / 15:05 全市场只读环境上下文（不参与硬否决）。

    ``ice_point`` 是工程规则，不是收益回测调参：
    ``above_ma20_ratio <= 0.30 and amount_pct60 <= 0.30``。
    """
    asof = _as_of_str(as_of)
    sliced = _slice_as_of(panel, asof)
    defaults = {
        "readonly_context_only": True,
        "breadth": None,
        "up_count": 0,
        "down_count": 0,
        "limit_up_count": 0,
        "limit_down_count": 0,
        "limit_up_down_ratio": None,
        "yesterday_limit_up_premium": None,
        "amount_total": 0.0,
        "amount_pct60": None,
        "amount_pct60_basis": "missing",
        "amount_pct60_days": 0,
        "amount_pct60_window_start": None,
        "amount_pct60_window_end": None,
        "amount_pct60_includes_as_of": None,
        "amount_pct60_note": None,
        "above_ma20_ratio": None,
        "above_ma20_ratio_basis": (
            "current_close_vs_rolling_ma20_available_panel_dates"
        ),
        "ice_point": False,
        "allow_zero_actionable": False,
        "notes": [],
    }
    if sliced.empty:
        defaults["notes"] = ["empty_panel"]
        return defaults

    frame = prepare_panel(sliced)
    frame = frame.loc[frame["trade_date"] <= asof].copy()
    if frame.empty:
        defaults["notes"] = ["empty_panel"]
        return defaults
    if "close" not in frame.columns:
        defaults["notes"] = ["missing_close"]
        return defaults

    close = _numeric(frame, "close")
    if "prev_close" in frame.columns:
        prev_close = _numeric(frame, "prev_close")
    else:
        prev_close = close.groupby(frame["code"], sort=False).shift(1)
    ret = close / prev_close.where(prev_close > 0.0) - 1.0
    frame = frame.assign(_prev_close=prev_close, _ret=ret)

    current = frame.loc[frame["trade_date"] == asof].copy()
    valid = current["_prev_close"].notna() & (current["_prev_close"] > 0.0) & (
        current["close"] > 0.0
    )
    valid_count = int(valid.sum())
    up_count = int(((current["close"] > current["_prev_close"]) & valid).sum())
    down_count = int(((current["close"] < current["_prev_close"]) & valid).sum())

    limit_pct = _numeric(current, "limit_pct")
    limit_up_mask = valid & (
        current["close"] >= current["_prev_close"] * (1.0 + 0.98 * limit_pct)
    )
    limit_down_mask = valid & (
        current["close"] <= current["_prev_close"] * (1.0 - 0.98 * limit_pct)
    )
    limit_up_count = int(limit_up_mask.fillna(False).sum())
    limit_down_count = int(limit_down_mask.fillna(False).sum())

    breadth = (up_count / valid_count) if valid_count > 0 else None

    dates = sorted(set(frame["trade_date"].astype(str)))
    prior_dates = [date for date in dates if date < asof]
    premium = None
    if prior_dates:
        prior = frame.loc[frame["trade_date"] == prior_dates[-1]].copy()
        prior_prev = (
            _numeric(prior, "prev_close")
            if "prev_close" in prior.columns
            else frame.loc[prior.index, "_prev_close"]
        )
        prior_limit = _numeric(prior, "limit_pct")
        prior_limit_up = prior.loc[
            prior_prev.notna()
            & (prior_prev > 0.0)
            & (prior["close"] >= prior_prev * (1.0 + 0.98 * prior_limit))
        ]
        prior_codes = set(prior_limit_up["code"].astype(str))
        current_returns = current.loc[
            current["code"].isin(prior_codes), "_ret"
        ].dropna()
        if len(current_returns) > 0:
            premium = float(current_returns.mean())

    amount_by_date = (
        frame.groupby("trade_date", sort=True)["amount"].sum().astype("float64")
    )
    amount_total = float(amount_by_date.loc[asof]) if asof in amount_by_date.index else 0.0
    has_amount = bool(_numeric(frame, "amount").notna().any())

    amount_pct60 = None
    amount_pct60_basis = "missing"
    amount_pct60_days = 0
    amount_pct60_window_start = None
    amount_pct60_window_end = None
    amount_pct60_includes_as_of = None
    amount_pct60_note = None

    panel_current_amount = None
    if has_amount and asof in amount_by_date.index:
        panel_current_amount = _finite_float(amount_by_date.loc[asof])
    history_values = _normalise_amount_history(amount_1330_history, asof)
    current_amount = (
        panel_current_amount
        if panel_current_amount is not None
        else history_values.get(asof)
    )

    # 主路径：13:30 同刻历史（30m <=13:30 + 快照），as_of 为最新评估点。
    if history_values and current_amount is not None:
        same_time = dict(history_values)
        same_time[asof] = current_amount
        requested_dates = sorted(day for day in same_time if day <= asof)
        if asof in same_time and requested_dates and requested_dates[-1] == asof:
            selected_dates = requested_dates[-60:]
            if len(selected_dates) >= 2:
                series = pd.Series(
                    [same_time[day] for day in selected_dates],
                    index=selected_dates,
                    dtype="float64",
                )
                pct = _finite_float(_midrank(series).iloc[-1])
                if pct is not None:
                    amount_pct60 = pct
                    amount_pct60_basis = "intraday_1330_same_time"
                    amount_pct60_days = len(selected_dates)
                    amount_pct60_window_start = selected_dates[0]
                    amount_pct60_window_end = selected_dates[-1]
                    amount_pct60_includes_as_of = True
                    amount_pct60_note = (
                        "same_time: intraday_1330 window "
                        f"{selected_dates[0]}..{selected_dates[-1]} "
                        f"days={len(selected_dates)}; as_of included as evaluation point"
                    )

    # 显式回退：仅用已完成面板日 `< as_of`（最近 59 日），append as_of 作为评估点。
    if amount_pct60 is None:
        prior_pairs: list[tuple[str, float]] = []
        if has_amount:
            for day in amount_by_date.index:
                day_text = _as_of_str(day)
                if day_text >= asof:
                    continue
                value = _finite_float(amount_by_date.loc[day])
                if value is not None:
                    prior_pairs.append((day_text, value))
        prior_pairs.sort(key=lambda item: item[0])
        prior_pairs = prior_pairs[-59:]
        if current_amount is not None and prior_pairs:
            fallback_dates = [day for day, _ in prior_pairs] + [asof]
            if len(fallback_dates) >= 2:
                series = pd.Series(
                    [value for _, value in prior_pairs] + [current_amount],
                    index=fallback_dates,
                    dtype="float64",
                )
                pct = _finite_float(_midrank(series).iloc[-1])
                if pct is not None:
                    amount_pct60 = pct
                    amount_pct60_basis = "completed_days_lagged"
                    amount_pct60_days = len(fallback_dates)
                    amount_pct60_window_start = fallback_dates[0]
                    amount_pct60_window_end = fallback_dates[-1]
                    amount_pct60_includes_as_of = False
                    amount_pct60_note = (
                        "T-1 lagged baseline: prior completed panel dates "
                        f"{prior_pairs[0][0]}..{prior_pairs[-1][0]} "
                        f"(prior_days={len(prior_pairs)}) + as_of evaluation "
                        f"point {asof}; series_days={len(fallback_dates)}; "
                        "amount_pct60_includes_as_of=false "
                        "(as_of not counted in historical baseline)"
                    )
        if amount_pct60 is None:
            amount_pct60_basis = "missing"
            amount_pct60_days = 0
            amount_pct60_window_start = None
            amount_pct60_window_end = None
            amount_pct60_includes_as_of = None
            amount_pct60_note = (
                "insufficient amount history: need current as_of amount and "
                "at least one prior date"
            )

    ma20 = close.groupby(frame["code"], sort=False).transform(
        lambda values: values.rolling(20, min_periods=20).mean()
    )
    current_ma20 = ma20.loc[current.index]
    valid_ma = current_ma20.notna() & (current_ma20 > 0.0) & (current["close"] > 0.0)
    ma_valid_count = int(valid_ma.sum())
    above_ma20_ratio = None
    if ma_valid_count > 0:
        above = (current["close"] > current_ma20) & valid_ma
        above_ma20_ratio = float(int(above.fillna(False).sum()) / ma_valid_count)

    ice_point = bool(
        above_ma20_ratio is not None
        and amount_pct60 is not None
        and above_ma20_ratio <= 0.30
        and amount_pct60 <= 0.30
    )

    notes = [
        "engineering_rule: ice_point = above_ma20_ratio<=0.30 and amount_pct60<=0.30",
        "readonly_context_only: 仅供 Node 6 抬高新开仓证据门槛，不参与硬否决",
    ]
    if amount_pct60_note is not None:
        notes.append(amount_pct60_note)
    if amount_pct60_basis == "missing":
        notes.append("amount_pct60_basis=missing")
    elif amount_pct60_days < 60:
        notes.append(f"amount_history_days={amount_pct60_days}<60")

    return {
        "readonly_context_only": True,
        "breadth": None if breadth is None else round(float(breadth), 4),
        "up_count": up_count,
        "down_count": down_count,
        "limit_up_count": limit_up_count,
        "limit_down_count": limit_down_count,
        "limit_up_down_ratio": (
            round(float(up_count / down_count), 4) if down_count > 0 else None
        ),
        "yesterday_limit_up_premium": (
            None if premium is None else round(float(premium), 6)
        ),
        "amount_total": round(float(amount_total), 2),
        "amount_pct60": (
            None if amount_pct60 is None else round(float(amount_pct60), 4)
        ),
        "amount_pct60_basis": amount_pct60_basis,
        "amount_pct60_days": int(amount_pct60_days),
        "amount_pct60_window_start": amount_pct60_window_start,
        "amount_pct60_window_end": amount_pct60_window_end,
        "amount_pct60_includes_as_of": amount_pct60_includes_as_of,
        "amount_pct60_note": amount_pct60_note,
        "above_ma20_ratio": (
            None if above_ma20_ratio is None else round(float(above_ma20_ratio), 4)
        ),
        "above_ma20_ratio_basis": (
            "current_close_vs_rolling_ma20_available_panel_dates"
        ),
        "ice_point": ice_point,
        "allow_zero_actionable": ice_point,
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# 板块占比历史
# ---------------------------------------------------------------------------


def build_board_turnover_share_history(
    panel: pd.DataFrame,
    board_members: Mapping[str, Any],
) -> dict[str, dict[str, float]]:
    """构建 ``board_code -> {date: 全市场成交额占比}`` 历史。"""
    if panel is None or panel.empty:
        return {}
    frame = prepare_panel(panel)
    if "amount" not in frame.columns:
        return {}
    totals = frame.groupby("trade_date", sort=True)["amount"].sum()
    totals = totals.loc[totals > 0.0]
    if totals.empty:
        return {}
    members = _normalise_board_members(board_members)
    out: dict[str, dict[str, float]] = {}
    for board_code, payload in members.items():
        codes = set(payload["codes"])
        if not codes:
            out[board_code] = {}
            continue
        member_amount = (
            frame.loc[frame["code"].isin(codes)]
            .groupby("trade_date", sort=True)["amount"]
            .sum()
        )
        shares = (member_amount / totals).dropna()
        out[board_code] = {
            str(date): round(float(value), 6)
            for date, value in shares.items()
            if np.isfinite(value)
        }
    return out


# ---------------------------------------------------------------------------
# 总装、快照 IO
# ---------------------------------------------------------------------------


def _final_stock_record(record: Mapping[str, Any], boards: list[dict]) -> dict:
    out: dict[str, Any] = {key: record.get(key) for key in _STOCK_KEYS}
    out["code"] = str(record.get("code", ""))
    out["name"] = str(record.get("name", out["code"]))
    out["board_codes"] = [item["code"] for item in boards]
    out["boards"] = [item["name"] for item in boards]
    out["hard_filter_reasons"] = list(record.get("hard_filter_reasons") or [])
    out["is_st"] = bool(record.get("is_st", False))
    out["is_suspended"] = bool(record.get("is_suspended", False))
    out["intraday_chasing"] = bool(record.get("intraday_chasing", False))
    out["veto_red"] = bool(record.get("veto_red", False))
    out["is_healthy_tradeable"] = bool(record.get("is_healthy_tradeable", False))
    for key in _STOCK_KEYS:
        if key in ("code", "name", "board_codes", "boards", "hard_filter_reasons"):
            continue
        value = out[key]
        if isinstance(value, (np.integer, np.floating, np.bool_)):
            value = value.item()
        if isinstance(value, float) and not math.isfinite(value):
            value = None
        out[key] = value
    return out


def build_defensive_supply(
    panel: pd.DataFrame,
    board_members: Mapping[str, Any],
    *,
    as_of: str | _date,
    history_days: int = 60,
    flow_metrics: Any = None,
    board_flow_history: Any = None,
    board_position: Any = None,
    xdxr_path: str | Path | None = None,
    vol_surge_meta: Mapping[str, Any] | None = None,
    amount_1330_history: Mapping[str, float] | None = None,
) -> DefensiveSupply:
    """总装四通道：个股卫生 + 板块三分类 + 只读宏观。"""
    asof = _as_of_str(as_of)
    sliced = _slice_as_of(panel, asof)
    sliced = _trim_panel_lookback(sliced, history_days)
    prepared = prepare_panel(sliced) if not sliced.empty else sliced

    members = _normalise_board_members(board_members)
    if board_flow_history is None:
        history = build_board_turnover_share_history(prepared, members)
        history_source = "panel"
    else:
        history = _normalise_board_history(board_flow_history)
        history_source = "caller"
    history = _trim_history(history, history_days, asof)

    hygiene = build_stock_hygiene(sliced, as_of=asof, xdxr_path=xdxr_path)
    if board_position is None:
        board_position = (
            compute_board_position_ma60(prepared, members, as_of=asof)
            if prepared is not None and not prepared.empty
            else {}
        )
        board_position_source = "daily_ma60" if board_position else "missing"
    else:
        board_position_source = "caller"
    sector_table = build_sector_supply_table(
        hygiene,
        members,
        as_of=asof,
        flow_metrics=flow_metrics,
        board_flow_history=history,
        board_position=board_position,
    )
    macro = build_macro_context_readonly(
        sliced, as_of=asof, amount_1330_history=amount_1330_history
    )

    code_boards = _code_to_boards(members)
    records = _stocks_as_records(hygiene) if not hygiene.empty else []
    stocks: dict[str, dict] = {}
    for record in records:
        code = str(record["code"])
        stocks[code] = _final_stock_record(record, code_boards.get(code, []))

    tier_counts = {"veto_shell": 0, "dormant": 0, "active_core": 0}
    for row in sector_table.values():
        tier_counts[row["tier"]] = tier_counts.get(row["tier"], 0) + 1

    if not hygiene.empty and "neg_vol_surge_ret_15d" in hygiene.columns:
        neg_values = pd.to_numeric(
            hygiene["neg_vol_surge_ret_15d"], errors="coerce"
        ).to_numpy(dtype="float64")
        vol_surge_resolved = int(np.isfinite(neg_values).sum())
    else:
        vol_surge_resolved = 0

    if sector_table:
        ma60_position_resolved = int(
            sum(
                1
                for row in sector_table.values()
                if row.get("ma60_bias_pct") is not None
            )
        )
        ma60_position_coverage = ma60_position_resolved / len(sector_table)
        board_day_change_resolved = int(
            sum(
                1
                for row in sector_table.values()
                if row.get("board_day_change_pct") is not None
            )
        )
        board_day_change_coverage = board_day_change_resolved / len(sector_table)
    else:
        ma60_position_resolved = 0
        ma60_position_coverage = 0.0
        board_day_change_resolved = 0
        board_day_change_coverage = 0.0
    missing_trading_days = _detect_panel_trading_gaps(sliced)

    meta = {
        "as_of": asof,
        "module": "defensive_supply",
        "version": "v5_defensive_stage1",
        "status": "ok",
        "history_days": int(history_days),
        "n_stocks": len(stocks),
        "n_sectors": len(sector_table),
        "n_boards": len(members),
        "tier_counts": tier_counts,
        "flow_metrics_missing": flow_metrics is None,
        "flow_metrics_note": (
            "flow_metrics 缺失：全部板块 capital_missing=True，不做硬否决"
            if flow_metrics is None
            else "flow_metrics 已提供：缺席板块仍标记 capital_missing=True"
        ),
        "board_flow_history_source": history_source,
        "board_position_source": board_position_source,
        "ma60_position_resolved": ma60_position_resolved,
        "ma60_position_coverage": ma60_position_coverage,
        "board_day_change_resolved": board_day_change_resolved,
        "board_day_change_coverage": board_day_change_coverage,
        "panel_gap_detected": bool(missing_trading_days),
        "panel_missing_trading_day_count": len(missing_trading_days),
        "panel_missing_trading_days": missing_trading_days[:20],
        "vol_surge_basis": (
            "daily_proxy_1330" if vol_surge_resolved > 0 else "missing"
        ),
        "vol_surge_resolved": vol_surge_resolved,
        "amount_pct60_basis": macro.get("amount_pct60_basis"),
        "amount_pct60_days": macro.get("amount_pct60_days"),
        "amount_pct60_window_start": macro.get("amount_pct60_window_start"),
        "amount_pct60_window_end": macro.get("amount_pct60_window_end"),
    }
    if isinstance(vol_surge_meta, Mapping):
        for out_key, in_key in (
            ("vol_surge_method", "method"),
            ("vol_surge_lookback_days", "lookback_days"),
            ("vol_surge_min_days", "min_days"),
            ("vol_surge_coverage", "coverage"),
            ("vol_surge_value_date", "value_date"),
        ):
            value = vol_surge_meta.get(in_key)
            if value is not None:
                meta[out_key] = _clean_number(value) if isinstance(value, float) else value
    if prepared is not None and not prepared.empty and "trade_date" in prepared:
        meta["panel_rows"] = int(len(prepared))
    return DefensiveSupply(
        as_of=asof,
        stocks=stocks,
        sectors=sector_table,
        macro=macro,
        meta=meta,
    )


def build_supply_for_date(
    panel: pd.DataFrame,
    board_members: Mapping[str, Any],
    date: str | _date,
    *,
    history_days: int = 120,
    flow_metrics: Any = None,
    board_position: Any = None,
    xdxr_path: str | Path | None = None,
    vol_surge_meta: Mapping[str, Any] | None = None,
    amount_1330_history: Mapping[str, float] | None = None,
) -> DefensiveSupply:
    """按指定日期切片回看并总装（防未来函数入口）。"""
    asof = _as_of_str(date)
    sliced = _slice_as_of(panel, asof)
    sliced = _trim_panel_lookback(sliced, history_days)
    return build_defensive_supply(
        sliced,
        board_members,
        as_of=asof,
        history_days=history_days,
        flow_metrics=flow_metrics,
        board_position=board_position,
        xdxr_path=xdxr_path,
        vol_surge_meta=vol_surge_meta,
        amount_1330_history=amount_1330_history,
    )


# ---------------------------------------------------------------------------
# 本地成分股 / 快照 IO
# ---------------------------------------------------------------------------


def load_board_members(
    path: str | Path = "data/_replay/tdx_board_constituents.json",
) -> dict[str, dict]:
    """读取 TDX 本地成分股映射（``boards`` 段，键为 880xxx）。"""
    source = Path(path)
    if not source.exists():
        return {}
    with source.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    boards = payload.get("boards", payload) if isinstance(payload, Mapping) else {}
    if not isinstance(boards, Mapping):
        return {}
    out: dict[str, dict] = {}
    for key, value in boards.items():
        if not isinstance(value, Mapping):
            continue
        codes = value.get("codes") or value.get("constituents") or []
        out[_norm_code(key)] = {
            "name": value.get("name", str(key)),
            "codes": [_norm_code(code) for code in codes],
            "type": value.get("type", ""),
        }
    return out


def save_supply_snapshot(supply: DefensiveSupply, path: str | Path) -> str:
    """写快照；``path`` 为目录时使用 ``<as_of>.json``，返回实际文件路径。"""
    target = Path(path)
    if target.suffix.lower() == ".json":
        file_path = target
    else:
        file_path = target / f"{_as_of_str(supply.as_of)}.json"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    payload = _json_safe(supply.to_dict())
    with file_path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, allow_nan=False, indent=2)
    return str(file_path)


def load_supply_snapshot(
    run_date: str | _date | Path,
    base_dir: str | Path = "data/defensive_supply",
) -> DefensiveSupply | None:
    """读取 ``<base_dir>/YYYY-MM-DD.json``；不存在返回 ``None``。"""
    base = Path(base_dir)
    if base.suffix.lower() == ".json":
        file_path = base
    else:
        file_path = base / f"{_as_of_str(run_date)}.json"
    if not file_path.exists():
        return None
    with file_path.open("r", encoding="utf-8") as handle:
        payload = _json_safe(json.load(handle))
    return DefensiveSupply(
        as_of=_as_of_str(payload.get("as_of", run_date)),
        stocks=payload.get("stocks", {}) or {},
        sectors=payload.get("sectors", {}) or {},
        macro=payload.get("macro", {}) or {},
        meta=payload.get("meta", {}) or {},
    )
