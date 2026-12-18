# -*- coding: utf-8 -*-
"""13:30 同口径全市场成交额历史（Node 2 宏观分位供数）。

纯 stdlib + pandas 实现，不 import ``src.got.*``：collector 可用
``importlib.util`` 直接 file-load 本模块，避免触发 GOT 包初始化。

数据口径：
- 30m 库：仅累加 ``datetime.time <= 13:30`` 的 bar 成交额，按 ``trade_date``
  汇总（与 13:30 同刻，不是全天收盘口径）；
- 13:30 快照：按快照 ``trade_date`` 汇总 ``morning_amount``（缺失时回退
  ``amount``）；
- 合并时快照值覆盖同日 30m 值，最终仅保留最近 ``max_days`` 个日期。

全部失败 fail-open：返回空映射并在 ``warnings`` 中显式记录，不抛异常。
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

_CUTOFF_SECONDS = 13 * 3600 + 30 * 60
_REQUIRED_30M_COLUMNS = ("trade_date", "datetime", "amount")


def _as_of_iso(value: Any) -> str:
    if isinstance(value, pd.Timestamp):
        value = value.date()
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip()[:10]


def _month_keys(as_of: str, lookback_calendar_days: int) -> list[str]:
    end = date.fromisoformat(as_of[:10])
    start = end - timedelta(days=max(0, int(lookback_calendar_days)))
    keys: list[str] = []
    year, month = start.year, start.month
    end_pair = (end.year, end.month)
    while (year, month) <= end_pair:
        keys.append(f"{year:04d}-{month:02d}")
        month += 1
        if month > 12:
            month = 1
            year += 1
    return keys


def _aggregate_30m(
    store_dir: Path,
    as_of: str,
    lookback_calendar_days: int,
    warnings: list[str] | None,
) -> dict[str, float]:
    out: dict[str, float] = {}
    root = Path(store_dir)
    if not root.is_dir():
        if warnings is not None:
            warnings.append(f"30m store dir missing: {root}")
        return out
    try:
        months = _month_keys(as_of, lookback_calendar_days)
    except Exception as exc:  # noqa: BLE001 - fail-open
        if warnings is not None:
            warnings.append(f"30m month range failed: {type(exc).__name__}: {exc}")
        return out
    for month_key in months:
        path = root / f"{month_key}.parquet"
        if not path.exists():
            continue
        try:
            try:
                frame = pd.read_parquet(path, columns=list(_REQUIRED_30M_COLUMNS))
            except Exception:  # noqa: BLE001 - schema fallback
                frame = pd.read_parquet(path)
            missing = [c for c in _REQUIRED_30M_COLUMNS if c not in frame.columns]
            if missing:
                raise ValueError(f"missing columns: {missing}")
            if frame.empty:
                continue
            dates = frame["trade_date"].astype(str).str.slice(0, 10)
            stamps = pd.to_datetime(frame["datetime"], errors="coerce")
            seconds = (
                stamps.dt.hour * 3600 + stamps.dt.minute * 60 + stamps.dt.second
            )
            amounts = pd.to_numeric(frame["amount"], errors="coerce")
            mask = (
                stamps.notna()
                & (seconds <= _CUTOFF_SECONDS)
                & dates.notna()
                & (dates <= as_of)
                & amounts.notna()
            )
            if not bool(mask.any()):
                continue
            sub = pd.DataFrame(
                {"date": dates[mask], "amount": amounts[mask]}
            )
            sums = sub.groupby("date", sort=True)["amount"].sum()
            for day, value in sums.items():
                number = float(value)
                if math.isfinite(number):
                    out[str(day)] = number
        except Exception as exc:  # noqa: BLE001 - fail-open per file
            if warnings is not None:
                warnings.append(
                    f"30m read failed {path}: {type(exc).__name__}: {exc}"
                )
    return out


def _aggregate_snapshots(
    snapshot_dir: Path,
    as_of: str,
    warnings: list[str] | None,
) -> dict[str, float]:
    out: dict[str, float] = {}
    root = Path(snapshot_dir)
    if not root.is_dir():
        if warnings is not None:
            warnings.append(f"snapshot dir missing: {root}")
        return out
    try:
        paths = sorted(root.glob("*.parquet"))
    except Exception as exc:  # noqa: BLE001 - fail-open
        if warnings is not None:
            warnings.append(f"snapshot glob failed: {type(exc).__name__}: {exc}")
        return out
    for path in paths:
        day_label = path.stem[:10]
        try:
            date.fromisoformat(day_label)
        except ValueError:
            continue
        if day_label > as_of:
            continue
        try:
            frame = pd.read_parquet(path)
            if frame.empty:
                continue
            if "trade_date" in frame.columns:
                dates = frame["trade_date"].astype(str).str.slice(0, 10)
            else:
                dates = pd.Series(
                    [day_label] * len(frame), index=frame.index, dtype="object"
                )
            if "morning_amount" in frame.columns:
                values = pd.to_numeric(frame["morning_amount"], errors="coerce")
                if "amount" in frame.columns:
                    values = values.where(
                        values.notna(),
                        pd.to_numeric(frame["amount"], errors="coerce"),
                    )
            elif "amount" in frame.columns:
                values = pd.to_numeric(frame["amount"], errors="coerce")
            else:
                continue
            sub = pd.DataFrame({"date": dates, "amount": values})
            sub = sub[(sub["date"] <= as_of) & sub["amount"].notna()]
            if sub.empty:
                continue
            sums = sub.groupby("date", sort=True)["amount"].sum()
            for day, value in sums.items():
                number = float(value)
                if math.isfinite(number):
                    out[str(day)] = number
        except Exception as exc:  # noqa: BLE001 - fail-open per file
            if warnings is not None:
                warnings.append(
                    f"snapshot read failed {path}: {type(exc).__name__}: {exc}"
                )
    return out


def _aggregate_bootstrap_panel(
    panel_path: str | Path,
    as_of: str,
    warnings: list[str] | None,
) -> dict[str, float]:
    """汇总 v7 面板的 13:30 同刻早盘成交额：``{trade_date: amount}``。

    仅读取 ``trade_date`` / ``morning_amount``（缺失时回退 ``amount``）列；
    文件缺失或不可读时 fail-open 记录 warning。
    """
    out: dict[str, float] = {}
    path = Path(panel_path)
    if not path.is_file():
        if warnings is not None:
            warnings.append(f"bootstrap panel missing: {path}")
        return out
    try:
        columns: list[str] | None = None
        try:
            import pyarrow.parquet as pq

            schema_names = set(pq.ParquetFile(path).schema.names)
            keep = [
                name
                for name in ("trade_date", "morning_amount", "amount")
                if name in schema_names
            ]
            if "trade_date" in keep:
                columns = keep
        except Exception:  # noqa: BLE001 - schema probe is optional
            columns = None
        if columns is not None:
            frame = pd.read_parquet(path, columns=columns)
        else:
            try:
                frame = pd.read_parquet(
                    path, columns=["trade_date", "morning_amount"]
                )
            except Exception:  # noqa: BLE001 - schema fallback
                frame = pd.read_parquet(path, columns=["trade_date", "amount"])
        if "trade_date" not in frame.columns:
            raise ValueError("missing column: trade_date")
        dates = frame["trade_date"].astype(str).str.slice(0, 10)
        if "morning_amount" in frame.columns:
            values = pd.to_numeric(frame["morning_amount"], errors="coerce")
            if "amount" in frame.columns:
                values = values.where(
                    values.notna(),
                    pd.to_numeric(frame["amount"], errors="coerce"),
                )
        elif "amount" in frame.columns:
            values = pd.to_numeric(frame["amount"], errors="coerce")
        else:
            raise ValueError("missing column: morning_amount/amount")
        finite_cap = float("inf")
        values = values.where(values.abs() < finite_cap)
        sub = pd.DataFrame({"date": dates, "amount": values})
        sub = sub[(sub["date"] <= as_of) & sub["amount"].notna()]
        if sub.empty:
            return out
        sums = sub.groupby("date", sort=True)["amount"].sum()
        for day, value in sums.items():
            number = float(value)
            if math.isfinite(number):
                out[str(day)] = number
    except Exception as exc:  # noqa: BLE001 - fail-open
        if warnings is not None:
            warnings.append(
                f"bootstrap panel read failed {path}: {type(exc).__name__}: {exc}"
            )
    return out


def aggregate_1330_amounts_from_30m(
    store_dir: str | Path,
    as_of: str | date,
    lookback_calendar_days: int = 150,
) -> dict[str, float]:
    """按 13:30 同刻口径汇总 30m 库成交额：``{trade_date: amount}``。"""
    try:
        as_of_iso = _as_of_iso(as_of)
        return _aggregate_30m(
            Path(store_dir), as_of_iso, int(lookback_calendar_days), None
        )
    except Exception:  # noqa: BLE001 - fail-open
        return {}


def aggregate_snapshot_morning_amounts(
    snapshot_dir: str | Path,
    as_of: str | date,
) -> dict[str, float]:
    """汇总 ``<= as_of`` 的 13:30 快照早盘成交额：``{trade_date: amount}``。"""
    try:
        as_of_iso = _as_of_iso(as_of)
        return _aggregate_snapshots(Path(snapshot_dir), as_of_iso, None)
    except Exception:  # noqa: BLE001 - fail-open
        return {}


def build_1330_amount_history(
    as_of: str | date,
    *,
    store_dir: str | Path,
    snapshot_dir: str | Path,
    bootstrap_panel: str | Path | None = None,
    max_days: int = 60,
    lookback_calendar_days: int = 150,
) -> tuple[dict[str, float], dict[str, Any]]:
    """合并 30m 库、13:30 快照与 bootstrap 面板的 13:30 同刻成交额历史。

    合并优先级：13:30 快照 > 30m 库 > bootstrap 面板（后者仅补缺失日期）。
    返回 ``(amounts, meta)``；任一源失败或缺失都 fail-open 并在
    ``meta["warnings"]`` 记录，不抛异常。
    """
    as_of_iso = _as_of_iso(as_of)
    warnings: list[str] = []
    amounts_30m: dict[str, float] = {}
    snapshots: dict[str, float] = {}
    bootstrap: dict[str, float] = {}
    try:
        amounts_30m = _aggregate_30m(
            Path(store_dir),
            as_of_iso,
            int(lookback_calendar_days),
            warnings,
        )
    except Exception as exc:  # noqa: BLE001 - fail-open
        warnings.append(f"30m aggregate failed: {type(exc).__name__}: {exc}")
    try:
        snapshots = _aggregate_snapshots(Path(snapshot_dir), as_of_iso, warnings)
    except Exception as exc:  # noqa: BLE001 - fail-open
        warnings.append(f"snapshot aggregate failed: {type(exc).__name__}: {exc}")
    if bootstrap_panel is not None:
        try:
            bootstrap = _aggregate_bootstrap_panel(
                Path(bootstrap_panel), as_of_iso, warnings
            )
        except Exception as exc:  # noqa: BLE001 - fail-open
            warnings.append(
                f"bootstrap panel aggregate failed: {type(exc).__name__}: {exc}"
            )

    combined = dict(bootstrap)
    for day, value in amounts_30m.items():
        combined[str(day)] = value
    for day, value in snapshots.items():
        combined[str(day)] = value

    clean: dict[str, float] = {}
    for day, value in combined.items():
        day_text = str(day)[:10]
        if not day_text or day_text > as_of_iso:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            clean[day_text] = number

    overlap_dates = sorted(set(amounts_30m) & set(snapshots))
    overlap_latest: dict[str, Any] | None = None
    if overlap_dates:
        overlap_day = overlap_dates[-1]
        amount_30m = float(amounts_30m[overlap_day])
        amount_snapshot = float(snapshots[overlap_day])
        ratio: float | None = None
        if math.isfinite(amount_30m) and math.isfinite(amount_snapshot) and amount_30m != 0.0:
            candidate = amount_snapshot / amount_30m
            if math.isfinite(candidate):
                ratio = candidate
        overlap_latest = {
            "date": overlap_day,
            "amount_30m": amount_30m,
            "amount_snapshot": amount_snapshot,
            "snapshot_to_30m_ratio": ratio,
        }
    if overlap_latest is not None and overlap_latest.get("snapshot_to_30m_ratio") is not None:
        coverage_note = (
            "30m store and 13:30 snapshot cover different universes/sources; "
            f"latest overlap {overlap_latest['date']} snapshot_to_30m_ratio="
            f"{overlap_latest['snapshot_to_30m_ratio']:.4f} reflects coverage "
            "differences, not market volume change"
        )
    elif overlap_latest is not None:
        coverage_note = (
            "30m store and 13:30 snapshot cover different universes/sources; "
            "overlap ratio unavailable (non-finite or zero 30m total); "
            "differences reflect coverage, not market volume change"
        )
    else:
        coverage_note = (
            "no overlapping 30m store and 13:30 snapshot dates to quantify "
            "universe/coverage differences; totals are not directly comparable "
            "as market volume change"
        )

    all_dates = sorted(clean)
    try:
        limit = max(0, int(max_days))
    except (TypeError, ValueError):
        limit = 60
    selected = all_dates[-limit:] if limit > 0 else []
    amounts = {day: float(clean[day]) for day in selected}
    meta: dict[str, Any] = {
        "basis": "intraday_1330_same_time",
        "dates": selected,
        "sources": {
            "intraday_30m": len(amounts_30m),
            "intraday_1330_snapshots": len(snapshots),
            "bootstrap_v7_panel": len(bootstrap),
        },
        "bootstrap_panel": str(bootstrap_panel) if bootstrap_panel is not None else None,
        "store_dir": str(store_dir),
        "snapshot_dir": str(snapshot_dir),
        "overlap_dates": overlap_dates,
        "overlap_latest": overlap_latest,
        "coverage_note": coverage_note,
        "warnings": warnings,
    }
    return amounts, meta
