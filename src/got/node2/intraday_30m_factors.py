# -*- coding: utf-8 -*-
"""Node 2 30m 日内因子：15 日 ``vol_surge_ret_15d``（唯一线上实现）。

窗口与特征公式来自 :mod:`src.got.v7.intraday_window`（v7 冻结口径，importlib
按文件加载，**不导入** ``src.got`` 包，避免拉起编排器）：

* 窗口 = 截至 13:30 的最近 ``WINDOW_BARS``（117）根 30m bar；
* 只用截至 13:30 的 bar 作为当日窗口终点，但历史窗口包含往日午后 bar；
* 存储 30m OHLC 已前复权 → 直接使用；VWAP = ``amount / volume * adj_factor``。

数据来源：

1. 主存储 ``data/_intraday_30m/YYYY-MM.parquet``（月度、回补历史）；
2. 当日快照 ``data/_intraday_30m/intraday_1330/YYYY-MM-DD.parquet``（13:30
   采集器当日落盘，优先于月度分区同 (code, datetime) 行）。

三种数据基准：

* ``observed_30m_1330``：当日 13:30 前 bar 覆盖 ≥85% 请求代码；
* ``observed_30m_t1``：当日缺失/覆盖不足，用最近一个完整交易日重算；
* ``missing``：无可用窗口 → 全部 ``None``（**绝不填 0**）。
"""

from __future__ import annotations

import importlib.util
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

__all__ = [
    "BASIS_OBSERVED_1330",
    "BASIS_OBSERVED_T1",
    "BASIS_MISSING",
    "DEFAULT_STORE_DIR",
    "DEFAULT_INTRADAY_DIR",
    "DEFAULT_FACTOR_PATH",
    "PARITY_FACTOR_PATH",
    "compute_vol_surge_ret_15d",
    "load_intraday_window",
]

ROOT = Path(__file__).resolve().parents[3]

DEFAULT_STORE_DIR = ROOT / "data" / "_intraday_30m"
DEFAULT_INTRADAY_DIR = DEFAULT_STORE_DIR / "intraday_1330"
DEFAULT_FACTOR_PATH = ROOT / "data" / "_replay" / "v7_5_adj_factor_live.parquet"
PARITY_FACTOR_PATH = ROOT / "data" / "_replay" / "v7_5_adj_factor.parquet"

BASIS_OBSERVED_1330 = "observed_30m_1330"
BASIS_OBSERVED_T1 = "observed_30m_t1"
BASIS_MISSING = "missing"

# 当日 13:30 bar 覆盖率门槛（观测日基准）
TDAY_MIN_COVERAGE = 0.85
# T-1 回退基准：最近完整交易日的有限值覆盖率门槛
T1_MIN_COVERAGE = 0.5
# 历史窗口回读上限（正常 2 个月已够：约 160 bar/月 > 117 bar 窗口）
MAX_LOOKBACK_MONTHS = 6

_BAR_COLUMNS = ("code", "trade_date", "datetime", "close", "volume", "amount")
_BASE_CUTOFF = time(13, 30)
_WINDOW_MODULE: Any = None
_WINDOW_MODULE_PATH = ROOT / "src" / "got" / "v7" / "intraday_window.py"


def load_intraday_window(path: str | Path | None = None) -> Any:
    """按文件加载冻结窗口模块（不经过 ``src.got`` 包导入）。"""
    global _WINDOW_MODULE
    target = Path(path) if path is not None else _WINDOW_MODULE_PATH
    if _WINDOW_MODULE is not None and Path(_WINDOW_MODULE.__file__) == target:
        return _WINDOW_MODULE
    spec = importlib.util.spec_from_file_location("got_v7_intraday_window", target)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载窗口模块: {target}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _WINDOW_MODULE = module
    return module


# ── 参数归一 ──────────────────────────────────────────────────────────


def _norm_date(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    stamp = pd.to_datetime(text, errors="coerce")
    if pd.isna(stamp):
        raise ValueError(f"无法解析 as_of: {value!r}")
    return stamp.strftime("%Y-%m-%d")


def _norm_code(value: Any) -> str:
    text = str(value).strip()
    if "." in text:
        head, _, _tail = text.partition(".")
        if head.isdigit():
            text = head
    if text.isdigit() and len(text) < 6:
        text = text.zfill(6)
    return text


def _norm_codes(codes: Iterable[Any] | None) -> list[str]:
    seen: dict[str, None] = {}
    if codes is None:
        return []
    for item in codes:
        code = _norm_code(item)
        if code:
            seen.setdefault(code, None)
    return list(seen)


def _parse_cutoff(value: Any, fallback: time) -> time:
    if isinstance(value, time):
        return value
    if value is None:
        return fallback
    text = str(value).strip()
    for parser in (
        lambda raw: time.fromisoformat(raw),
        lambda raw: datetime.strptime(raw, "%H:%M").time(),
    ):
        try:
            return parser(text)
        except ValueError:
            continue
    raise ValueError(f"无法解析 cutoff: {value!r}")


# ── 数据读取 ──────────────────────────────────────────────────────────


def _read_frame(path: Path) -> pd.DataFrame:
    try:
        frame = pd.read_parquet(path, columns=list(_BAR_COLUMNS))
    except Exception:  # pragma: no cover - 列缺失时退回整表
        frame = pd.read_parquet(path)
    return frame


def _normalize_bars(frame: pd.DataFrame, default_date: str | None = None) -> pd.DataFrame:
    """统一 bar 结构：code / trade_date / datetime / ohlc 数值列。"""
    if frame is None or frame.empty:
        return pd.DataFrame(columns=list(_BAR_COLUMNS))

    if "datetime" in frame.columns:
        stamps = pd.to_datetime(frame["datetime"], errors="coerce")
    elif {"trade_date", "time"} <= set(frame.columns):
        stamps = pd.to_datetime(
            frame["trade_date"].astype(str).str.slice(0, 10)
            + " "
            + frame["time"].astype(str),
            errors="coerce",
        )
    elif "trade_date" in frame.columns:
        stamps = pd.to_datetime(frame["trade_date"], errors="coerce")
    else:
        raise ValueError("30m bar 缺少 datetime / trade_date 列")

    if "trade_date" in frame.columns:
        dates = frame["trade_date"].astype(str).str.slice(0, 10)
    elif default_date is not None:
        dates = pd.Series(str(default_date), index=frame.index, dtype="object")
    else:
        dates = stamps.dt.strftime("%Y-%m-%d")
    dates = dates.where(dates.str.len() == 10, stamps.dt.strftime("%Y-%m-%d"))

    out = pd.DataFrame(
        {
            "code": frame["code"].map(_norm_code),
            "trade_date": dates,
            "datetime": stamps,
        },
        index=frame.index,
    )
    for column in ("close", "volume", "amount"):
        if column in frame.columns:
            out[column] = pd.to_numeric(frame[column], errors="coerce")
        else:
            out[column] = np.nan

    keep = stamps.notna().to_numpy()
    if "freq" in frame.columns:
        keep &= (frame["freq"].astype(str).str.lower().to_numpy() == "30m")
    out = out.loc[keep]
    return out.reset_index(drop=True)


def _month_paths(store_dir: Path, as_of: str) -> list[tuple[str, Path]]:
    months: list[tuple[str, Path]] = []
    if not store_dir.exists():
        return months
    end_month = as_of[:7]
    for path in store_dir.glob("*.parquet"):
        stem = path.stem
        if (
            len(stem) == 7
            and stem[4] == "-"
            and stem[:4].isdigit()
            and stem <= end_month
        ):
            months.append((stem, path))
    return sorted(months)


def _snapshot_files(intraday_dir: Path, as_of: str, earliest: str | None) -> list[tuple[str, Path]]:
    files: list[tuple[str, Path]] = []
    if not intraday_dir.exists():
        return files
    for path in sorted(intraday_dir.glob("*.parquet")):
        stem = path.stem
        try:
            day = _norm_date(stem)
        except ValueError:
            continue
        if day > as_of:
            continue
        if earliest is not None and day[:7] < earliest:
            continue
        files.append((day, path))
    return files


def _load_bars_frame(
    as_of: str,
    code_set: set[str],
    cutoff: time,
    store_dir: Path,
    intraday_dir: Path,
    window_bars: int,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """读主存储（降序回读至窗口填满）+ 当日/近期 13:30 快照。"""
    months = _month_paths(store_dir, as_of)
    frames: list[pd.DataFrame] = []
    used_months: list[str] = []
    earliest_month: str | None = None
    counts = pd.Series(dtype="int64")

    for month, path in reversed(months[-MAX_LOOKBACK_MONTHS:]):
        frame = _normalize_bars(_read_frame(path))
        frame = frame[frame["code"].isin(code_set)]
        frame = frame[frame["trade_date"] <= as_of]
        used_months.append(month)
        if frame.empty:
            continue
        frames.append(frame)
        earliest_month = month
        counts = counts.add(
            frame.groupby("code", sort=False).size(), fill_value=0
        ).astype("int64")
        if bool((counts >= window_bars).all()):
            break

    snapshots = _snapshot_files(intraday_dir, as_of, earliest_month)
    snapshot_frames: list[pd.DataFrame] = []
    snapshot_dates: list[str] = []
    for day, path in snapshots:
        frame = _normalize_bars(_read_frame(path), default_date=day)
        frame = frame[frame["code"].isin(code_set)]
        if frame.empty:
            continue
        snapshot_frames.append(frame)
        snapshot_dates.append(day)

    # 快照（当日最新）优先于月度分区同 (code, datetime) 行
    ordered = snapshot_frames + frames
    if ordered:
        combined = pd.concat(ordered, ignore_index=True)
        combined = combined.sort_values(
            ["code", "datetime"], kind="mergesort"
        ).drop_duplicates(subset=["code", "datetime"], keep="first")
        combined = combined.sort_values(
            ["code", "datetime"], kind="mergesort"
        ).reset_index(drop=True)
    else:
        combined = pd.DataFrame(columns=list(_BAR_COLUMNS))

    if cutoff != _BASE_CUTOFF:
        keep = combined["datetime"].dt.time <= cutoff
        combined = combined.loc[keep].reset_index(drop=True)

    source = {
        "store_months": used_months,
        "snapshot_dates": snapshot_dates,
        "n_bars": int(len(combined)),
    }
    return combined, source


def _load_factor_frame(
    factor_path: str | Path | None,
    code_set: set[str],
) -> tuple[pd.DataFrame, str | None]:
    candidates: list[Path] = []
    if factor_path is not None:
        candidates.append(Path(factor_path))
    else:
        candidates.extend([DEFAULT_FACTOR_PATH, PARITY_FACTOR_PATH])
    for path in candidates:
        if not path.exists():
            continue
        frame = pd.read_parquet(path, columns=["code", "trade_date", "adj_factor"])
        if frame.empty:
            continue
        frame = frame.copy()
        frame["code"] = frame["code"].map(_norm_code)
        frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
        frame["adj_factor"] = pd.to_numeric(frame["adj_factor"], errors="coerce")
        frame = frame[frame["code"].isin(code_set)]
        return frame, str(path)
    return pd.DataFrame(columns=["code", "trade_date", "adj_factor"]), None


# ── 主入口 ────────────────────────────────────────────────────────────


def _window_values(
    frame: pd.DataFrame,
    codes: Sequence[str],
    factor_frame: pd.DataFrame,
    module: Any,
) -> tuple[Mapping[str, Any], int]:
    code_pos = {code: index for index, code in enumerate(codes)}
    bars = module.bar_part(frame, code_pos, factor_frame)
    windows = module.intraday_window_features(bars, len(codes))
    return windows, int(len(bars))


def _column_values(
    windows: Mapping[str, Any], column: int, codes: Sequence[str]
) -> dict[str, float | None]:
    matrix = windows.get("vol_surge_ret_15d")
    if matrix is None or len(matrix) == 0:
        return {code: None for code in codes}
    row = matrix[column]
    out: dict[str, float | None] = {}
    for index, code in enumerate(codes):
        value = float(row[index])
        out[code] = value if np.isfinite(value) else None
    return out


def _coverage(values: Mapping[str, float | None]) -> float:
    if not values:
        return 0.0
    finite = sum(1 for value in values.values() if value is not None)
    return finite / len(values)


def _date_label(value: int) -> str:
    text = f"{int(value):08d}"
    return f"{text[:4]}-{text[4:6]}-{text[6:]}"


def compute_vol_surge_ret_15d(
    as_of: str | date,
    codes: Iterable[Any],
    *,
    cutoff: str = "13:30:00",
    allow_t1_fallback: bool = True,
    factor_path: str | Path | None = None,
    store_dir: str | Path = DEFAULT_STORE_DIR,
    intraday_dir: str | Path = DEFAULT_INTRADAY_DIR,
) -> tuple[dict[str, float | None], dict[str, Any]]:
    """返回 ``{code: vol_surge_ret_15d}``（缺失为 ``None``）与元信息。

    Parameters
    ----------
    as_of:
        观测日（``YYYY-MM-DD`` / ``date``）。
    codes:
        请求代码全集；返回值键与之一一对应。
    cutoff:
        当日窗口截断时刻，默认 ``13:30:00``（与 v7 冻结口径一致）。
    allow_t1_fallback:
        当日 bar 缺失/覆盖不足时，是否用最近完整交易日重算。
    factor_path:
        复权因子 parquet；默认 ``v7_5_adj_factor_live.parquet``，历史对拍可传
        ``v7_5_adj_factor.parquet``。
    """
    as_of_str = _norm_date(as_of)
    code_list = _norm_codes(codes)
    n_codes = len(code_list)
    module = load_intraday_window()
    cutoff_time = _parse_cutoff(cutoff, module.CUTOFF)

    meta: dict[str, Any] = {
        "as_of": as_of_str,
        "cutoff": cutoff_time.strftime("%H:%M:%S"),
        "basis": BASIS_MISSING,
        "coverage": 0.0,
        "n_codes": n_codes,
        "n_values": 0,
        "tday_coverage": 0.0,
        "value_date": None,
        "factor_path": None,
    }
    if n_codes == 0:
        return {}, meta

    code_set = set(code_list)
    frame, source = _load_bars_frame(
        as_of_str,
        code_set,
        cutoff_time,
        Path(store_dir),
        Path(intraday_dir),
        int(module.WINDOW_BARS),
    )
    factor_frame, factor_source = _load_factor_frame(factor_path, code_set)
    meta["factor_path"] = factor_source
    meta["store_months"] = source["store_months"]
    meta["snapshot_dates"] = source["snapshot_dates"]
    meta["n_bars"] = source["n_bars"]

    if frame.empty:
        return {code: None for code in code_list}, meta

    tday = frame[frame["trade_date"] == as_of_str]
    if not tday.empty:
        tday_morning = tday[tday["datetime"].dt.time <= cutoff_time]
        tday_present = set(tday_morning["code"].tolist()) & code_set
        meta["tday_coverage"] = round(len(tday_present) / n_codes, 6)

    values: dict[str, float | None]
    if meta["tday_coverage"] >= TDAY_MIN_COVERAGE:
        windows, n_bars = _window_values(frame, code_list, factor_frame, module)
        meta["n_bars"] = n_bars
        meta["basis"] = BASIS_OBSERVED_1330
        dates = np.asarray(windows.get("dates", np.array([], dtype="int64")))
        target = int(as_of_str.replace("-", ""))
        matches = np.flatnonzero(dates == target)
        if matches.size:
            column = int(matches[-1])
            values = _column_values(windows, column, code_list)
            meta["value_date"] = _date_label(dates[column])
        else:
            values = {code: None for code in code_list}
    elif allow_t1_fallback:
        prior = frame[frame["trade_date"] < as_of_str]
        if prior.empty:
            return {code: None for code in code_list}, meta
        windows, n_bars = _window_values(prior, code_list, factor_frame, module)
        meta["n_bars"] = n_bars
        meta["basis"] = BASIS_OBSERVED_T1
        dates = np.asarray(windows.get("dates", np.array([], dtype="int64")))
        values = {code: None for code in code_list}
        for column in range(len(dates) - 1, -1, -1):
            candidate = _column_values(windows, column, code_list)
            if _coverage(candidate) >= T1_MIN_COVERAGE:
                values = candidate
                meta["value_date"] = _date_label(dates[column])
                break
    else:
        return {code: None for code in code_list}, meta

    n_values = sum(1 for value in values.values() if value is not None)
    meta["n_values"] = n_values
    meta["coverage"] = round(n_values / n_codes, 6)

    if n_values <= 0:
        meta["basis"] = BASIS_MISSING
        meta["value_date"] = None
        return {code: None for code in code_list}, meta
    return values, meta
