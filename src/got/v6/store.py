# -*- coding: utf-8 -*-
"""GOT v6 5 分钟 Parquet 分区存储（纯离线）。

核心不变量：
- 研究只用 13:30 及之前的价格数据（``truncate_1330``），13:35 之后的行一律丢弃。
- 入场 VWAP 窗口为 13:35–13:45（``vwap_window``），与截断数据严格分离。

分区键：``trade_date`` 的 ``YYYY-MM`` 前缀 → ``YYYY-MM.parquet``。
写入使用同目录临时文件 + ``os.replace``，保证读端不会看到半成品。
"""
from __future__ import annotations

import os
import tempfile
from datetime import time
from pathlib import Path
from typing import Any, Iterable, Mapping

import pandas as pd

__all__ = [
    "CUTOFF",
    "ENTRY_START",
    "ENTRY_END",
    "adjust_bars",
    "truncate_1330",
    "write_month_partitions",
    "read_month_partition",
    "load_1330",
    "vwap_window",
]

CUTOFF = time(13, 30)
ENTRY_START = time(13, 35)
ENTRY_END = time(13, 45)

BAR_COLUMNS = [
    "trade_date",
    "datetime",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
]


def _empty_bars() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "trade_date": pd.Series(dtype="object"),
            "datetime": pd.Series(dtype="datetime64[ns]"),
            "open": pd.Series(dtype="float64"),
            "high": pd.Series(dtype="float64"),
            "low": pd.Series(dtype="float64"),
            "close": pd.Series(dtype="float64"),
            "volume": pd.Series(dtype="float64"),
            "amount": pd.Series(dtype="float64"),
        }
    )


def _normalize_factor_mapping(
    adj_factor_by_date: Mapping[str, float],
) -> dict[str, float]:
    """键统一为 ``YYYY-MM-DD``（兼容 ``date``/``datetime``/``YYYYMMDD`` 键）。"""
    lookup: dict[str, float] = {}
    for key, value in adj_factor_by_date.items():
        if isinstance(key, str):
            text = key.strip()
        elif isinstance(key, int):
            text = str(key)
        else:
            text = pd.Timestamp(key).strftime("%Y-%m-%d")
        if len(text) == 8 and text.isdigit():
            text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
        lookup[text] = float(value)
    return lookup


def adjust_bars(
    rows: Iterable[Mapping[str, Any]],
    adj_factor_by_date: Mapping[str, float],
) -> pd.DataFrame:
    """按日复权因子缩放 OHLC，成交量/成交额保持原始值。

    输入行需含 ``datetime``、``open``、``high``、``low``、``close``、
    ``vol``（或 ``volume``）、``amount``。输出列固定为
    ``trade_date, datetime, open, high, low, close, volume, amount``，
    按 ``datetime`` 升序。
    """
    records: list[dict[str, Any]] = []
    for row in rows:
        volume = row.get("volume", row.get("vol"))
        records.append(
            {
                "datetime": row["datetime"],
                "open": row["open"],
                "high": row["high"],
                "low": row["low"],
                "close": row["close"],
                "volume": volume,
                "amount": row["amount"],
            }
        )

    if not records:
        return _empty_bars()

    frame = pd.DataFrame.from_records(records)
    frame["datetime"] = pd.to_datetime(frame["datetime"])
    frame["trade_date"] = frame["datetime"].dt.strftime("%Y-%m-%d")

    factors = _normalize_factor_mapping(adj_factor_by_date)
    adj = frame["trade_date"].map(factors).fillna(1.0).astype("float64")

    for column in ("open", "high", "low", "close"):
        frame[column] = frame[column].astype("float64") * adj
    frame["volume"] = frame["volume"].astype("float64")
    frame["amount"] = frame["amount"].astype("float64")

    frame = frame.sort_values("datetime", kind="mergesort").reset_index(drop=True)
    return frame[BAR_COLUMNS]


def truncate_1330(frame: pd.DataFrame) -> pd.DataFrame:
    """仅保留 ``time <= 13:30`` 的 bar，按时间升序并重置索引。"""
    if frame.empty:
        return frame.reset_index(drop=True)

    working = frame.copy()
    working["datetime"] = pd.to_datetime(working["datetime"])
    mask = working["datetime"].dt.time <= CUTOFF
    return (
        working.loc[mask]
        .sort_values("datetime", kind="mergesort")
        .reset_index(drop=True)
    )


def _month_key(trade_date: Any) -> str:
    text = str(trade_date).strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}"
    return text[:7]


def write_month_partitions(
    frame: pd.DataFrame,
    out_dir: Path | str,
) -> list[Path]:
    """按月分组写 ``YYYY-MM.parquet``（临时文件 + 原子替换），返回文件路径。"""
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)

    if frame.empty:
        return []

    working = frame.copy()
    working["trade_date"] = working["trade_date"].astype(str)
    working["_month"] = working["trade_date"].map(_month_key)

    paths: list[Path] = []
    for month, group in working.groupby("_month", sort=True):
        target = directory / f"{month}.parquet"
        payload = group.drop(columns="_month").reset_index(drop=True)

        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{month}.", suffix=".parquet.tmp", dir=directory
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            payload.to_parquet(tmp_path, index=False, engine="pyarrow")
            os.replace(tmp_path, target)
        finally:
            if tmp_path.exists():
                tmp_path.unlink()
        paths.append(target)

    return paths


def _resolve_month(month: str) -> str:
    text = str(month).strip()
    if len(text) == 6 and text.isdigit():
        return f"{text[:4]}-{text[4:]}"
    return text


def read_month_partition(month: str, out_dir: Path | str) -> pd.DataFrame:
    """读取 ``YYYY-MM.parquet``。"""
    path = Path(out_dir) / f"{_resolve_month(month)}.parquet"
    if not path.exists():
        raise FileNotFoundError(path)
    frame = pd.read_parquet(path)
    if not frame.empty:
        frame["datetime"] = pd.to_datetime(frame["datetime"])
    return frame


def load_1330(code: str, trade_date: str, out_dir: Path | str) -> pd.DataFrame:
    """读取指定代码/日期的 bar 并做 13:30 截断。"""
    month = _month_key(trade_date)
    frame = read_month_partition(month, out_dir)
    if frame.empty or "code" not in frame.columns:
        return _empty_bars()

    wanted_date = str(trade_date).strip()
    if len(wanted_date) == 8 and wanted_date.isdigit():
        wanted_date = f"{wanted_date[:4]}-{wanted_date[4:6]}-{wanted_date[6:]}"

    selected = frame[
        (frame["code"].astype(str) == str(code))
        & (frame["trade_date"].astype(str) == wanted_date)
    ]
    return truncate_1330(selected)


def vwap_window(
    frame: pd.DataFrame,
    start: time = ENTRY_START,
    end: time = ENTRY_END,
) -> float | None:
    """13:35–13:45（含端点）VWAP = Σamount / Σvolume；零成交量返回 ``None``。"""
    if frame.empty:
        return None

    stamps = pd.to_datetime(frame["datetime"])
    clock = stamps.dt.time
    mask = (clock >= start) & (clock <= end)
    window = frame.loc[mask]
    if window.empty:
        return None

    volume = float(window["volume"].sum())
    if volume <= 0.0:
        return None
    return float(window["amount"].sum()) / volume
