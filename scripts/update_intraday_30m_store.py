#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""30m Parquet 存储增量维护（回填 / 13:30 快照 / 收盘）。

口径（与 ``data/_intraday_30m/YYYY-MM.parquet`` 既有底座一致）
--------------------------------------------------------------
- OHLC 为前复权（qfq），``volume`` / ``amount`` 保持原始值；
- qfq 因子只来自 TDX XDXR ``category==1`` 事件（``src/got/v6/adj_factor.py``）；
- 新窗口（2026-11-10 起）以 **2026-11-10 为锚**：``adj_factor(2026-11-10)=1``，
  之后每个 cat1 事件把事件日及之后的 bar 乘以 ``1/f``。这样已写入的行不会因
  未来事件而漂移，跨日增量结果可复现；
- 11-09 及更早的行一律不重写（回填只写 ``--start`` 之后）。

模式
----
``--mode backfill --start 2026-11-10 --end 2026-12-10``
    每票拉 ``offset=240`` 根 30m（含 11-09 raw close 作为事件基准），只保留范围内
    完整 8 bar 的交易日；一次算完整因子链后写月分区。
``--mode intraday-1330 --date YYYY-MM-DD``
    拉 ``offset=16``，只写当日 ``time <= 13:30`` 的 bar 到
    ``data/_intraday_30m/intraday_1330/YYYY-MM-DD.parquet``。
``--mode eod --date YYYY-MM-DD``
    拉 ``offset=16``，写当日完整 8 bar 到月分区。

约束：不读 ``.env``、不调用 LLM；mootdx 只在函数内导入，import 本模块不联网。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import time
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.v6.adj_factor import compute_adj_series, normalize_xdxr_events  # noqa: E402
from src.got.v6.store import adjust_bars, truncate_1330, write_month_partitions  # noqa: E402

__all__ = [
    "ANCHOR_DATE",
    "DEFAULT_CACHE",
    "DEFAULT_FACTOR_PATH",
    "DEFAULT_INTRADAY_DIR",
    "DEFAULT_STORE_DIR",
    "FactorError",
    "build_backfill_frame",
    "build_snapshot_frame",
    "factor_for_date",
    "load_codes",
    "main",
    "merge_factor_rows",
    "merge_month_store",
    "parse_args",
]

ANCHOR_DATE = "2026-11-10"
ANCHOR_FACTOR = 1.0
EXPECTED_BARS_PER_DAY = 8
CUTOFF = time(13, 30)

DEFAULT_STORE_DIR = ROOT / "data" / "_intraday_30m"
DEFAULT_INTRADAY_DIR = DEFAULT_STORE_DIR / "intraday_1330"
DEFAULT_FACTOR_PATH = ROOT / "data" / "_replay" / "v7_5_adj_factor_live.parquet"
DEFAULT_CACHE = ROOT / "data" / "_replay" / "stock_ohlcv_cache_all_2024_2026.json"

FACTOR_COLUMNS = ["code", "trade_date", "adj_factor"]
BAR_COLUMNS = [
    "code",
    "trade_date",
    "datetime",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "freq",
]


class FactorError(RuntimeError):
    """因子链无法闭合（缺事件前收盘价等）；该票本次跳过，不写错因子。"""


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def _clean_code(code: Any) -> str:
    text = str(code).strip().upper()
    if text[:2] in ("SH", "SZ", "BJ"):
        text = text[2:]
    text = text.split(".")[0].strip()
    return text


def _iso_date(value: Any) -> str:
    """任意日期表示 → ``YYYY-MM-DD``；失败抛 ValueError。"""
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    stamp = pd.to_datetime(text, errors="coerce")
    if pd.isna(stamp):
        raise ValueError(f"无效日期: {value!r}")
    return stamp.strftime("%Y-%m-%d")


def _atomic_write_parquet(frame: pd.DataFrame, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.stem}.", suffix=".parquet.tmp", dir=target.parent
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        frame.to_parquet(tmp_path, index=False, engine="pyarrow")
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


# --------------------------------------------------------------------------- #
# 抓取（网络只在函数内）
# --------------------------------------------------------------------------- #
def _records_from_frame(frame: Any) -> list[dict[str, Any]]:
    """mootdx 30m DataFrame → 原始 bar 行（datetime/OHLC/vol/amount）。"""
    if frame is None or len(frame) == 0:
        return []
    working = frame
    if "datetime" not in working.columns:
        working = working.reset_index()
        if "datetime" not in working.columns and len(working.columns) > 0:
            working = working.rename(columns={working.columns[0]: "datetime"})
    working = working.reset_index(drop=True).copy()
    stamps = pd.to_datetime(working["datetime"], errors="coerce")
    keep = stamps.notna()
    working = working.loc[keep].reset_index(drop=True)
    stamps = stamps.loc[keep].reset_index(drop=True)
    volume_column = "vol" if "vol" in working.columns else "volume"

    records: list[dict[str, Any]] = []
    for stamp, opening, high, low, close, volume, amount in zip(
        stamps,
        working["open"],
        working["high"],
        working["low"],
        working["close"],
        working[volume_column],
        working["amount"],
    ):
        records.append(
            {
                "datetime": stamp.to_pydatetime(),
                "date": stamp.strftime("%Y-%m-%d"),
                "open": float(opening),
                "high": float(high),
                "low": float(low),
                "close": float(close),
                "volume": float(volume),
                "amount": float(amount),
            }
        )
    records.sort(key=lambda row: row["datetime"])
    return records


_THREAD_STATE = threading.local()


def _thread_client() -> Any:
    """每个 worker 线程复用一个已验活的 mootdx client（避免逐票重连）。"""
    client = getattr(_THREAD_STATE, "client", None)
    if client is not None:
        return client
    from data_provider.mootdx_fetcher import MootdxFetcher  # 局部导入：import 不联网

    session = MootdxFetcher()._mootdx_session()
    client = session.__enter__()
    _THREAD_STATE.session = session
    _THREAD_STATE.client = client
    return client


def _drop_thread_client() -> None:
    session = getattr(_THREAD_STATE, "session", None)
    if session is not None:
        try:
            session.__exit__(None, None, None)
        except Exception:  # noqa: BLE001 - 清理失败不阻断流程
            pass
    _THREAD_STATE.session = None
    _THREAD_STATE.client = None


def _fetch_symbol(code: str, offset: int) -> tuple[list[dict[str, Any]], list[dict]]:
    """拉取单票 30m 原始 bar + XDXR 原始事件（worker 内复用 TCP 会话）。"""
    from src.got.v6.xdxr import tdx_market_of

    try:
        client = _thread_client()
        frame = client.bars(symbol=code, frequency=2, start=0, offset=int(offset))
        events = client.client.get_xdxr_info(tdx_market_of(code), code) or []
    except Exception:
        _drop_thread_client()
        raise
    return _records_from_frame(frame), list(events)


# --------------------------------------------------------------------------- #
# 因子
# --------------------------------------------------------------------------- #
def _dedup_records(records: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """按 ``datetime`` 去重（后者覆盖前者）并升序。"""
    by_stamp: dict[pd.Timestamp, dict[str, Any]] = {}
    for row in records:
        stamp = pd.to_datetime(row.get("datetime"), errors="coerce")
        if pd.isna(stamp):
            continue
        by_stamp[stamp] = {
            "datetime": stamp,
            "date": stamp.strftime("%Y-%m-%d"),
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
            "volume": float(row.get("volume", row.get("vol"))),
            "amount": float(row["amount"]),
        }
    return [by_stamp[key] for key in sorted(by_stamp)]


def _daily_last_closes(records: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """每个交易日最后一根 bar 的原始收盘价。"""
    daily: dict[str, float] = {}
    for row in records:
        daily[str(row["date"])] = float(row["close"])
    return daily


def _complete_dates(
    records: Sequence[Mapping[str, Any]],
    start: str,
    end: str,
    *,
    required: int = EXPECTED_BARS_PER_DAY,
) -> set[str]:
    """范围内 bar 数恰为 ``required`` 的交易日集合。"""
    counts: dict[str, int] = {}
    for row in records:
        day = str(row["date"])
        if start <= day <= end:
            counts[day] = counts.get(day, 0) + 1
    return {day for day, count in counts.items() if count == required}


def _anchor_factor_for_series(
    dates: Sequence[str],
    factors: Sequence[float],
    anchor_date: str = ANCHOR_DATE,
) -> float:
    """后缀因子链在锚点日的取值；锚点不可见时退化为最早可见日。"""
    before: float | None = None
    for day, factor in zip(dates, factors):
        if day <= anchor_date:
            before = float(factor)
        else:
            break
    if before is not None:
        return before
    if factors:
        return float(factors[0])
    return ANCHOR_FACTOR


def _factor_by_date(
    dates: Sequence[str],
    factors: Sequence[float],
    anchor_factor: float,
) -> dict[str, float]:
    out: dict[str, float] = {}
    for day, factor in zip(dates, factors):
        value = float(factor) / anchor_factor if anchor_factor else float(factor)
        out[str(day)] = value
    return out


def _event_factor(
    prev_close: float,
    event: Mapping[str, Any],
) -> float | None:
    """与 ``compute_adj_series`` 同口径：无效/零/负系数返回 None（跳过）。"""
    fenhong = float(event["fenhong"])
    song = float(event["songzhuangu"])
    peigu = float(event["peigu"])
    peigujia = float(event["peigujia"])
    denom = prev_close * (1.0 + song / 10.0 + peigu / 10.0)
    if denom <= 0:
        return None
    factor = (prev_close - fenhong / 10.0 + (peigu / 10.0) * peigujia) / denom
    if not (0.0 < factor < 100.0):
        return None
    return factor


def _prev_close_before(
    daily_closes: Mapping[str, float],
    event_date: str,
) -> float:
    previous = [day for day in daily_closes if day < event_date]
    if not previous:
        raise FactorError(f"事件 {event_date} 缺少前收盘")
    day = max(previous)
    close = float(daily_closes[day])
    if close <= 0:
        raise FactorError(f"事件 {event_date} 前收盘非正")
    return close


def _last_stored_factor(
    factor_frame: pd.DataFrame | None,
    code: str,
    date: str,
) -> tuple[str, float] | None:
    if factor_frame is None or factor_frame.empty:
        return None
    subset = factor_frame[
        (factor_frame["code"].astype(str) == str(code))
        & (factor_frame["trade_date"].astype(str) < date)
    ]
    if subset.empty:
        return None
    row = subset.sort_values("trade_date", kind="mergesort").iloc[-1]
    try:
        value = float(row["adj_factor"])
    except (TypeError, ValueError):
        return None
    return str(row["trade_date"]), value


def factor_for_date(
    code: str,
    records: Sequence[Mapping[str, Any]],
    events: Sequence[Mapping[str, Any]],
    date: str,
    *,
    factor_frame: pd.DataFrame | None = None,
    anchor_date: str = ANCHOR_DATE,
) -> float:
    """单日锚定因子：从锚点（或已存上一因子）链式乘到 ``date``。"""
    day = _iso_date(date)
    if day <= anchor_date:
        return ANCHOR_FACTOR

    base = _last_stored_factor(factor_frame, code, day)
    if base is None or base[0] < anchor_date:
        base_date, base_factor = anchor_date, ANCHOR_FACTOR
    else:
        base_date, base_factor = base

    daily = _daily_last_closes(_dedup_records(records))
    normalized = normalize_xdxr_events(list(events))
    factor = float(base_factor)
    for event in normalized:
        if not (base_date < event["date"] <= day):
            continue
        prev_close = _prev_close_before(daily, event["date"])
        event_factor = _event_factor(prev_close, event)
        if event_factor is None:
            continue
        factor /= event_factor
    if not (0.0 < factor < 100.0):
        raise FactorError(f"{code} {day} 因子越界: {factor}")
    return factor


# --------------------------------------------------------------------------- #
# 帧构建
# --------------------------------------------------------------------------- #
def _raw_rows(
    code: str,
    records: Sequence[Mapping[str, Any]],
    keep_dates: set[str] | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row in records:
        if keep_dates is not None and str(row["date"]) not in keep_dates:
            continue
        rows.append(
            {
                "datetime": row["datetime"],
                "open": row["open"],
                "high": row["high"],
                "low": row["low"],
                "close": row["close"],
                "vol": row["volume"],
                "amount": row["amount"],
            }
        )
    return rows


def _finish_frame(code: str, frame: pd.DataFrame) -> pd.DataFrame:
    """把 ``adjust_bars`` 输出补上 code / freq / trade_date（不重复乘因子）。"""
    if frame.empty:
        return frame
    out = frame.copy()
    out.insert(0, "code", str(code))
    out["freq"] = "30m"
    out["trade_date"] = out["trade_date"].astype(str)
    out["datetime"] = pd.to_datetime(out["datetime"])
    return out[BAR_COLUMNS].sort_values(["code", "datetime"], kind="mergesort").reset_index(drop=True)


def build_backfill_frame(
    code: str,
    records: Sequence[Mapping[str, Any]],
    events: Sequence[Mapping[str, Any]],
    *,
    start: str,
    end: str,
    anchor_date: str = ANCHOR_DATE,
) -> tuple[pd.DataFrame, list[dict[str, Any]], dict[str, Any]]:
    """回填：整段因子链 → 范围内完整 8 bar 日的 qfq 行 + 因子行 + 统计。"""
    start_day = _iso_date(start)
    end_day = _iso_date(end)
    clean = _dedup_records(records)
    if not clean:
        return pd.DataFrame(columns=BAR_COLUMNS), [], {"status": "empty", "bars": 0}

    dates = [row["date"] for row in clean]
    closes = [row["close"] for row in clean]
    factors, fstats = compute_adj_series(dates, closes, normalize_xdxr_events(list(events)))
    anchor_factor = _anchor_factor_for_series(dates, factors, anchor_date)
    by_date = _factor_by_date(dates, factors, anchor_factor)

    keep = _complete_dates(clean, start_day, end_day)
    if not keep:
        return (
            pd.DataFrame(columns=BAR_COLUMNS),
            [],
            {"status": "no_complete_days", "bars": len(clean), **fstats},
        )

    missing = sorted(keep - set(by_date))
    if missing:
        raise FactorError(f"{code} 缺因子日期: {missing[:3]}")

    frame = adjust_bars(_raw_rows(code, clean, keep), {day: by_date[day] for day in keep})
    frame = _finish_frame(code, frame)
    factor_rows = [
        {"code": str(code), "trade_date": day, "adj_factor": float(by_date[day])}
        for day in sorted(keep)
    ]
    stats = {
        "status": "ok",
        "bars": len(clean),
        "days": len(keep),
        "rows": int(len(frame)),
        "anchor_factor": round(anchor_factor, 10),
        **fstats,
    }
    return frame, factor_rows, stats


def build_snapshot_frame(
    code: str,
    records: Sequence[Mapping[str, Any]],
    events: Sequence[Mapping[str, Any]],
    *,
    date: str,
    factor_frame: pd.DataFrame | None = None,
    cutoff: time | None = None,
    require_complete: bool = False,
    anchor_date: str = ANCHOR_DATE,
) -> tuple[pd.DataFrame, dict[str, Any], dict[str, Any]]:
    """13:30 快照 / 收盘：单日 qfq 行 + 因子行 + 统计。"""
    day = _iso_date(date)
    clean = [row for row in _dedup_records(records) if row["date"] == day]
    if cutoff is not None:
        clean = [row for row in clean if row["datetime"].time() <= cutoff]
    if require_complete and len(clean) != EXPECTED_BARS_PER_DAY:
        return (
            pd.DataFrame(columns=BAR_COLUMNS),
            {},
            {"status": "incomplete", "bars": len(clean)},
        )
    if not clean:
        return pd.DataFrame(columns=BAR_COLUMNS), {}, {"status": "empty", "bars": 0}

    factor = factor_for_date(
        code,
        records,
        events,
        day,
        factor_frame=factor_frame,
        anchor_date=anchor_date,
    )
    frame = adjust_bars(_raw_rows(code, clean), {day: factor})
    frame = _finish_frame(code, frame)
    if cutoff is not None:
        frame = truncate_1330(frame).reset_index(drop=True)
    factor_rows = {"code": str(code), "trade_date": day, "adj_factor": float(factor)}
    stats = {"status": "ok", "bars": len(clean), "rows": int(len(frame)), "factor": round(factor, 10)}
    return frame, factor_rows, stats


# --------------------------------------------------------------------------- #
# 合并 / 落盘
# --------------------------------------------------------------------------- #
def _read_parquet(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    frame = pd.read_parquet(path)
    if not frame.empty and "datetime" in frame.columns:
        frame["datetime"] = pd.to_datetime(frame["datetime"])
    return frame


def merge_month_store(frame: pd.DataFrame, store_dir: Path | str) -> list[Path]:
    """按 ``(code, datetime)`` 合并进月分区；新行覆盖旧行，其余行原样保留。"""
    if frame.empty:
        return []
    directory = Path(store_dir)
    directory.mkdir(parents=True, exist_ok=True)
    working = frame.copy()
    working["trade_date"] = working["trade_date"].astype(str)
    working["datetime"] = pd.to_datetime(working["datetime"])

    written: list[Path] = []
    for month, group in working.groupby(working["trade_date"].str[:7], sort=True):
        target = directory / f"{month}.parquet"
        existing = _read_parquet(target)
        combined = pd.concat([existing, group], ignore_index=True) if not existing.empty else group
        combined = combined.drop_duplicates(subset=["code", "datetime"], keep="last")
        combined = combined.sort_values(["code", "datetime"], kind="mergesort").reset_index(drop=True)
        write_month_partitions(combined, directory)
        written.append(target)
    return written


def merge_intraday_file(frame: pd.DataFrame, path: Path | str) -> Path | None:
    """合并进单日 intraday 文件（``(code, datetime)`` 去重，新行优先）。"""
    if frame.empty:
        return None
    target = Path(path)
    existing = _read_parquet(target)
    combined = pd.concat([existing, frame], ignore_index=True) if not existing.empty else frame
    combined = combined.drop_duplicates(subset=["code", "datetime"], keep="last")
    combined = combined.sort_values(["code", "datetime"], kind="mergesort").reset_index(drop=True)
    _atomic_write_parquet(combined, target)
    return target


def merge_factor_rows(
    rows: Iterable[Mapping[str, Any]],
    factor_path: Path | str,
) -> int:
    """把 ``(code, trade_date, adj_factor)`` 合并进 live 因子 sidecar。"""
    records = [dict(row) for row in rows if row]
    if not records:
        return 0
    target = Path(factor_path)
    new = pd.DataFrame.from_records(records)[FACTOR_COLUMNS]
    new["code"] = new["code"].astype(str)
    new["trade_date"] = new["trade_date"].astype(str)
    new["adj_factor"] = pd.to_numeric(new["adj_factor"], errors="coerce").astype("float64")
    existing = _read_parquet(target)
    if not existing.empty:
        existing = existing[FACTOR_COLUMNS]
        combined = pd.concat([existing, new], ignore_index=True)
    else:
        combined = new
    combined = combined.drop_duplicates(subset=["code", "trade_date"], keep="last")
    combined = combined.sort_values(["code", "trade_date"], kind="mergesort").reset_index(drop=True)
    _atomic_write_parquet(combined, target)
    return int(len(new))


# --------------------------------------------------------------------------- #
# 标的列表 / CLI
# --------------------------------------------------------------------------- #
def load_codes(
    cache_path: Path | str = DEFAULT_CACHE,
    codes_file: Path | str | None = None,
    limit: int = 0,
) -> list[str]:
    """默认读日线缓存的 ``symbols`` 键；支持 JSON / 纯文本 codes 文件。"""
    if codes_file:
        path = Path(codes_file)
        text = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".json":
            payload = json.loads(text)
            if isinstance(payload, dict):
                payload = payload.get("symbols", payload.get("codes", payload))
            if isinstance(payload, dict):
                raw = list(payload.keys())
            elif isinstance(payload, list):
                raw = [
                    item.get("code") if isinstance(item, dict) else item
                    for item in payload
                ]
            else:
                raise ValueError(f"codes 文件结构不支持: {path}")
        else:
            raw = [line.strip() for line in text.splitlines() if line.strip()]
    else:
        payload = json.loads(Path(cache_path).read_text(encoding="utf-8"))
        symbols = payload.get("symbols") or payload
        if isinstance(symbols, dict):
            raw = list(symbols.keys())
        elif isinstance(symbols, list):
            raw = [item.get("code") if isinstance(item, dict) else item for item in symbols]
        else:
            raise ValueError(f"缓存结构不支持: {cache_path}")

    codes: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if item is None:
            continue
        code = _clean_code(item)
        if not code or code in seen:
            continue
        seen.add(code)
        codes.append(code)
    codes.sort()
    if limit and limit > 0:
        codes = codes[: int(limit)]
    return codes


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="30m Parquet 存储增量维护（backfill / intraday-1330 / eod）"
    )
    parser.add_argument(
        "--mode",
        required=True,
        choices=("backfill", "intraday-1330", "eod"),
        help="backfill=区间回填；intraday-1330=当日 13:30 前快照；eod=当日收盘",
    )
    parser.add_argument("--start", default="2026-11-10", help="backfill 起始日 YYYY-MM-DD")
    parser.add_argument("--end", default="2026-12-10", help="backfill 结束日 YYYY-MM-DD")
    parser.add_argument("--date", default=None, help="intraday-1330/eod 目标日 YYYY-MM-DD")
    parser.add_argument("--codes-file", default=None, help="JSON 或逐行代码文件")
    parser.add_argument("--limit", type=int, default=0, help="仅处理前 N 只（测试用）")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--dry-run", action="store_true", help="只抓取/计算，不落盘")
    parser.add_argument("--store-dir", default=str(DEFAULT_STORE_DIR))
    parser.add_argument("--intraday-dir", default=None)
    parser.add_argument("--factor-path", default=str(DEFAULT_FACTOR_PATH))
    parser.add_argument("--cache", default=str(DEFAULT_CACHE))
    return parser.parse_args(argv)


def _process_code(
    code: str,
    *,
    mode: str,
    start: str,
    end: str,
    date: str | None,
    factor_frame: pd.DataFrame | None,
) -> tuple[pd.DataFrame, list[dict] | dict, dict[str, Any]]:
    offset = 240 if mode == "backfill" else 16
    try:
        records, events = _fetch_symbol(code, offset)
    except Exception as exc:  # noqa: BLE001
        return pd.DataFrame(columns=BAR_COLUMNS), {}, {"status": "fetch_error", "error": f"{type(exc).__name__}: {exc}"}
    try:
        if mode == "backfill":
            return build_backfill_frame(code, records, events, start=start, end=end)
        if mode == "intraday-1330":
            return build_snapshot_frame(
                code,
                records,
                events,
                date=str(date),
                factor_frame=factor_frame,
                cutoff=CUTOFF,
            )
        return build_snapshot_frame(
            code,
            records,
            events,
            date=str(date),
            factor_frame=factor_frame,
            require_complete=True,
        )
    except FactorError as exc:
        return pd.DataFrame(columns=BAR_COLUMNS), {}, {"status": "factor_error", "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return pd.DataFrame(columns=BAR_COLUMNS), {}, {"status": "error", "error": f"{type(exc).__name__}: {exc}"}


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    mode = args.mode
    if mode == "backfill":
        start = _iso_date(args.start)
        end = _iso_date(args.end)
        if start > end:
            raise SystemExit("--start 不能晚于 --end")
        date = None
    else:
        if not args.date:
            raise SystemExit("--mode intraday-1330/eod 需要 --date")
        date = _iso_date(args.date)
        start = end = date

    codes = load_codes(args.cache, args.codes_file, args.limit)
    store_dir = Path(args.store_dir)
    intraday_dir = Path(args.intraday_dir) if args.intraday_dir else store_dir / "intraday_1330"
    factor_path = Path(args.factor_path)
    factor_frame = _read_parquet(factor_path)
    if not factor_frame.empty:
        factor_frame["code"] = factor_frame["code"].astype(str)
        factor_frame["trade_date"] = factor_frame["trade_date"].astype(str)

    frames: list[pd.DataFrame] = []
    factor_rows: list[dict] = []
    statuses: dict[str, int] = {}
    samples: list[dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=max(1, int(args.workers))) as pool:
        futures = {
            pool.submit(
                _process_code,
                code,
                mode=mode,
                start=start,
                end=end,
                date=date,
                factor_frame=factor_frame,
            ): code
            for code in codes
        }
        for future in as_completed(futures):
            code = futures[future]
            try:
                frame, factors, stats = future.result()
            except Exception as exc:  # noqa: BLE001
                statuses["error"] = statuses.get("error", 0) + 1
                if len(samples) < 10:
                    samples.append({"code": code, "status": "error", "error": str(exc)})
                continue
            status = str(stats.get("status", "unknown"))
            statuses[status] = statuses.get(status, 0) + 1
            if status not in ("ok",) and len(samples) < 10:
                samples.append({"code": code, **stats})
            if not frame.empty:
                frames.append(frame)
            if isinstance(factors, list):
                factor_rows.extend(factors)
            elif isinstance(factors, dict) and factors:
                factor_rows.append(factors)

    new_rows = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=BAR_COLUMNS)
    written: list[str] = []
    if not args.dry_run:
        if mode == "intraday-1330":
            path = intraday_dir / f"{date}.parquet"
            if merge_intraday_file(new_rows, path) is not None:
                written.append(str(path))
        else:
            for path in merge_month_store(new_rows, store_dir):
                written.append(str(path))
        if factor_rows:
            merge_factor_rows(factor_rows, factor_path)

    summary = {
        "mode": mode,
        "start": start,
        "end": end,
        "codes": len(codes),
        "status": statuses,
        "bars_written": int(len(new_rows)),
        "factor_rows": len(factor_rows),
        "written": written,
        "dry_run": bool(args.dry_run),
        "samples": samples,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
