#!/usr/bin/env python
"""GOT v6 Phase 0b：批量构建 5m/30m 分钟线 Parquet 分区（离线研究用）。

流程：
1. 读日线缓存（``data/_replay/stock_ohlcv_cache_all_2024_2026.json``）拿
   ``symbols[code].raw`` 与 ``adj_factor``。
2. 用 mootdx 分页拉取分钟线（5m ``frequency=0``，30m ``frequency=2``），
   逐页解析后按日复权、按起止日期过滤，落单票临时 part：
   ``parts_dir/<code>.parquet``（临时文件 + ``os.replace``）。
3. ``compact_parts`` 逐 part、逐 record batch 追加到按月打开的
   ``ParquetWriter``，最终原子替换为 ``out_dir/YYYY-MM.parquet``。
   每行带 ``freq`` 列，5m/30m 数据同分区也不会冲突。

输出目录按频率默认派生：``data/_intraday_5m`` / ``data/_intraday_30m``
（parts 目录同理加 ``_parts`` 后缀）。
"""
from __future__ import annotations

import argparse
import json
import numbers
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.v6.store import adjust_bars  # noqa: E402 - 脚本直跑需先补 sys.path

__all__ = ["compact_parts", "main", "_symbol_rows"]

DEFAULT_DAILY_CACHE = "data/_replay/stock_ohlcv_cache_all_2024_2026.json"
DEFAULT_START = "2024-11-01"
DEFAULT_END = "2026-11-09"
DEFAULT_WORKERS = 8
PAGE_SIZE = 800

# 单页 800 根：5m 40 页 ≈ 666 个交易日，30m 20 页 ≈ 2000 个交易日。
FREQ_PAGE_LIMITS = {"5m": 40, "30m": 20}
FREQ_TDX_CODES = {"5m": 0, "30m": 2}

# 每个 batch 转换的 pandas 行数，控制 compaction 峰值内存。
COMPACT_BATCH_SIZE = 50_000

PART_COLUMNS = [
    "code",
    "trade_date",
    "datetime",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
]
NUMERIC_COLUMNS = ["open", "high", "low", "close", "volume", "amount"]


def _date_text(value: Any) -> str | None:
    """任意日期表示 → ``YYYY-MM-DD``；无法解析返回 None。"""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if len(text) == 8 and text.isdigit():
            text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    elif isinstance(value, numbers.Integral):
        number = int(value)
        text = f"{number // 10000:04d}-{number // 100 % 100:02d}-{number % 100:02d}"
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
        text = f"{number // 10000:04d}-{number // 100 % 100:02d}-{number % 100:02d}"
    else:
        text = str(value)
    parsed = pd.to_datetime(text, errors="coerce")
    if pd.isna(parsed):
        return None
    return parsed.strftime("%Y-%m-%d")


def _row_fields(row: Any) -> tuple[Any, Any, Any, Any, Any, Any, Any]:
    """兼容 mapping 与 ``[date, o, h, l, c, vol, amount]`` 序列。"""
    if isinstance(row, Mapping):
        stamp = row.get("datetime", row.get("date"))
        return (
            stamp,
            row["open"],
            row["high"],
            row["low"],
            row["close"],
            row.get("volume", row.get("vol")),
            row["amount"],
        )
    return row[0], row[1], row[2], row[3], row[4], row[5], row[6]


def _stamp_text(value: Any) -> str | None:
    """保留分钟线时间戳；纯日期/整数日期走 ``_date_text``。"""
    if isinstance(value, str):
        text = value.strip()
        if len(text) > 10 and text[10] in (" ", "T"):
            return text
    return _date_text(value)


def _symbol_rows(
    raw_rows: Iterable[Any],
    factors: Mapping[Any, float],
    start: str,
    end: str,
) -> pd.DataFrame:
    """日线/分钟线原始行 → 复权 + 日期过滤后的标准 bar DataFrame。

    OHLC 按 ``factors``（日期 → 复权因子）缩放，``volume``/``amount``
    保持原始值；仅保留 ``start <= trade_date <= end`` 的行。分钟线行
    的 ``datetime`` 保留原始时刻，日线行只用日期。
    """
    records: list[dict[str, Any]] = []
    for row in raw_rows:
        stamp, opening, high, low, close, volume, amount = _row_fields(row)
        moment = _stamp_text(stamp)
        if moment is None:
            continue
        records.append(
            {
                "datetime": moment,
                "open": opening,
                "high": high,
                "low": low,
                "close": close,
                "vol": volume,
                "amount": amount,
            }
        )

    frame = adjust_bars(records, factors)
    if frame.empty:
        return frame

    lower = _date_text(start)
    upper = _date_text(end)
    mask = pd.Series(True, index=frame.index)
    trade_dates = frame["trade_date"].astype(str)
    if lower is not None:
        mask &= trade_dates >= lower
    if upper is not None:
        mask &= trade_dates <= upper
    return frame.loc[mask].reset_index(drop=True)


def _factors_from_payload(payload: Mapping[str, Any]) -> dict[str, float]:
    """``adj_factor: [[date, factor], ...]`` → ``{YYYY-MM-DD: factor}``。"""
    factors: dict[str, float] = {}
    for item in payload.get("adj_factor") or []:
        if not item:
            continue
        day = _date_text(item[0])
        if day is None or len(item) < 2:
            continue
        try:
            factors[day] = float(item[1])
        except (TypeError, ValueError):
            continue
    return factors


def _page_records(frame: Any) -> list[dict[str, Any]]:
    """mootdx 单页 DataFrame → 标准行 dict（整页向量化解析时间）。"""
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
    for (
        stamp,
        opening,
        high,
        low,
        close,
        volume,
        amount,
    ) in zip(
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
                "datetime": stamp.strftime("%Y-%m-%d %H:%M:%S"),
                "date": stamp.strftime("%Y-%m-%d"),
                "open": float(opening),
                "high": float(high),
                "low": float(low),
                "close": float(close),
                "vol": float(volume),
                "amount": float(amount),
            }
        )
    return records


def _fetch_pages_with_client(
    client: Any,
    code: str,
    freq: str,
    max_pages: int,
    page_size: int = PAGE_SIZE,
    start: str | None = None,
) -> list[dict[str, Any]]:
    """复用外部 client，从 ``start=0`` 向旧分页，直到空页/短页/页数上限。

    分页按时间升序，``start`` 给出下界：整页解析入 ``records`` 后，若该页
    最早日期已早于 ``start``，即停止翻页（与 ``probe_v6_intraday_data``
    的 ``_probe_freq`` 同语义），避免为研究窗口之外的远古历史白跑页。
    """
    frequency = FREQ_TDX_CODES[freq]
    records: list[dict[str, Any]] = []
    for page in range(max_pages):
        frame = client.bars(
            symbol=code,
            frequency=frequency,
            start=page * page_size,
            offset=page_size,
        )
        if frame is None or len(frame) == 0:
            break
        page_records = _page_records(frame)
        records.extend(page_records)
        if start and page_records and page_records[0]["date"] < start:
            break
        if len(frame) < page_size:
            break
    return records


def _write_part(frame: pd.DataFrame, code: str, part_path: Path) -> None:
    """写单票 part（同目录临时文件 + 原子替换）。"""
    part_path.parent.mkdir(parents=True, exist_ok=True)
    payload = frame.copy()
    payload.insert(0, "code", code)
    payload = payload[PART_COLUMNS]

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{part_path.stem}.", suffix=".parquet.tmp", dir=part_path.parent
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        payload.to_parquet(tmp_path, index=False, engine="pyarrow")
        os.replace(tmp_path, part_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def _part_ready(path: Path) -> bool:
    try:
        return path.exists() and path.stat().st_size > 0
    except OSError:
        return False


def _month_of(trade_date: Any) -> str:
    text = str(trade_date).strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}"
    return text[:7]


def _parquet_schema(pa: Any) -> Any:
    return pa.schema(
        [
            pa.field("code", pa.string()),
            pa.field("trade_date", pa.string()),
            pa.field("datetime", pa.timestamp("ns")),
            pa.field("open", pa.float64()),
            pa.field("high", pa.float64()),
            pa.field("low", pa.float64()),
            pa.field("close", pa.float64()),
            pa.field("volume", pa.float64()),
            pa.field("amount", pa.float64()),
            pa.field("freq", pa.string()),
        ]
    )


def _align_output_frame(frame: pd.DataFrame, freq: str) -> pd.DataFrame:
    """把任意 part 的 batch 对齐到统一输出列/类型。"""
    working = frame.copy()
    if "code" not in working.columns:
        working["code"] = ""
    if "trade_date" not in working.columns:
        if "datetime" not in working.columns:
            raise ValueError("part 缺少 trade_date 与 datetime 列")
        working["trade_date"] = pd.to_datetime(
            working["datetime"], errors="coerce"
        ).dt.strftime("%Y-%m-%d")
    working["code"] = working["code"].astype(str)
    working["trade_date"] = working["trade_date"].astype(str)
    if "datetime" in working.columns:
        working["datetime"] = pd.to_datetime(working["datetime"], errors="coerce")
    else:
        working["datetime"] = pd.to_datetime(
            working["trade_date"], errors="coerce"
        )
    for column in NUMERIC_COLUMNS:
        working[column] = pd.to_numeric(
            working[column], errors="coerce"
        ).astype("float64")
    if "freq" in working.columns:
        working["freq"] = working["freq"].fillna(freq).astype(str)
    else:
        working["freq"] = freq
    working["_month"] = working["trade_date"].map(_month_of)
    return working


def compact_parts(
    parts_dir: Path | str,
    out_dir: Path | str,
    freq: str = "5m",
) -> list[Path]:
    """把单票 part 合并为 ``YYYY-MM.parquet`` 月度分区。

    逐 part 读取 record batch，逐 batch 追加写入按月打开的
    ``ParquetWriter``（``COMPACT_BATCH_SIZE`` 行/批），不会一次性把全部
    行载入内存。每个分区先写同目录临时文件，全部成功后再原子替换。
    """
    import pyarrow as pa
    import pyarrow.parquet as pq

    source = Path(parts_dir)
    target_dir = Path(out_dir)
    parts = sorted(source.glob("*.parquet")) if source.exists() else []
    parts = [part for part in parts if part.stat().st_size > 0]
    if not parts:
        return []
    target_dir.mkdir(parents=True, exist_ok=True)

    schema = _parquet_schema(pa)
    writers: dict[str, Any] = {}
    temps: dict[str, Path] = {}

    try:
        for part in parts:
            parquet_file = pq.ParquetFile(part)
            for batch in parquet_file.iter_batches(batch_size=COMPACT_BATCH_SIZE):
                frame = _align_output_frame(batch.to_pandas(), freq)
                if frame.empty:
                    continue
                for month, group in frame.groupby("_month", sort=True):
                    payload = group.drop(columns="_month").reset_index(drop=True)
                    table = pa.Table.from_pandas(
                        payload, schema=schema, preserve_index=False, safe=False
                    )
                    if month not in writers:
                        fd, tmp_name = tempfile.mkstemp(
                            prefix=f".{month}.",
                            suffix=".parquet.tmp",
                            dir=target_dir,
                        )
                        os.close(fd)
                        tmp_path = Path(tmp_name)
                        writers[month] = pq.ParquetWriter(
                            tmp_path, schema, compression="snappy"
                        )
                        temps[month] = tmp_path
                    writers[month].write_table(table)

        for writer in writers.values():
            writer.close()
        writers.clear()

        paths: list[Path] = []
        for month, tmp_path in sorted(temps.items()):
            target = target_dir / f"{month}.parquet"
            os.replace(tmp_path, target)
            paths.append(target)
        temps.clear()
        return paths
    finally:
        for writer in writers.values():
            try:
                writer.close()
            except Exception:  # noqa: BLE001 - 清理阶段不掩盖原始异常
                pass
        for tmp_path in temps.values():
            if tmp_path.exists():
                tmp_path.unlink()


def _run_chunk(
    codes: Sequence[str],
    payload_map: Mapping[str, Mapping[str, Any]],
    args: argparse.Namespace,
    parts_dir: Path,
    servers: Sequence[tuple[str, int]],
    server_index: int,
) -> tuple[int, int, list[str]]:
    """单 worker 复用一条 mootdx 连接处理一批 symbol。

    连接失败时轮换主站；单票异常只作废当前 client，下一票重新建连。
    返回 ``(ok, empty, failures)``。
    """
    # 导入即执行 apply_tdx_protocol_patch()，必须先于任何 mootdx 会话。
    from data_provider.mootdx_fetcher import _DEFAULT_HQ_SERVERS

    from mootdx.quotes import Quotes

    pool = list(servers) or list(_DEFAULT_HQ_SERVERS)
    pos = server_index % len(pool)
    client: Any = None
    ok = 0
    empty = 0
    rows = 0
    failures: list[str] = []

    def _connect() -> Any:
        nonlocal pos
        for _ in range(len(pool)):
            server = pool[pos]
            try:
                opened = Quotes.factory(market="std", server=server, timeout=5)
            except Exception as exc:  # noqa: BLE001 - 节点连接失败即轮换
                print(f"  [chunk {server_index}] 连接 {server[0]}:{server[1]} 失败: {exc}")
            else:
                if opened is not None:
                    return opened
            pos = (pos + 1) % len(pool)
        return None

    for index, code in enumerate(codes, 1):
        part_path = parts_dir / f"{code}.parquet"
        if not args.force and _part_ready(part_path):
            continue

        if client is None:
            client = _connect()
            if client is None:
                reason = f"无可用的通达信节点（{len(pool)} 台均连接失败）"
                failures.extend(f"{rest}: {reason}" for rest in codes[index - 1 :])
                break

        try:
            factors = _factors_from_payload(payload_map.get(code) or {})
            records = _fetch_pages_with_client(
                client,
                code,
                args.freq,
                FREQ_PAGE_LIMITS[args.freq],
                start=args.start,
            )
            frame = _symbol_rows(records, factors, args.start, args.end)
            if frame.empty:
                if part_path.exists() and part_path.stat().st_size == 0:
                    part_path.unlink()
                empty += 1
            else:
                frame = (
                    frame.drop_duplicates(subset="datetime", keep="last")
                    .sort_values("datetime", kind="mergesort")
                    .reset_index(drop=True)
                )
                _write_part(frame, code, part_path)
                ok += 1
                rows += len(frame)
        except Exception as exc:  # noqa: BLE001 - 单票失败不阻断整批
            failures.append(f"{code}: {exc}")
            client = None
            pos = (pos + 1) % len(pool)

        if index % 20 == 0 or index == len(codes):
            print(
                f"  [chunk {server_index}] {index}/{len(codes)} "
                f"ok={ok} empty={empty} fail={len(failures)} rows={rows}"
            )

    return ok, empty, failures


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="构建 GOT v6 5m/30m 分钟线 Parquet 分区"
    )
    parser.add_argument(
        "--daily-cache",
        default=DEFAULT_DAILY_CACHE,
        help=f"日线缓存 JSON（默认 {DEFAULT_DAILY_CACHE}）",
    )
    parser.add_argument(
        "--out-dir",
        default=None,
        help="月度分区输出目录（默认按频率 data/_intraday_<freq>）",
    )
    parser.add_argument(
        "--parts-dir",
        default=None,
        help="单票临时 part 目录（默认 data/_intraday_<freq>_parts）",
    )
    parser.add_argument(
        "--freq", choices=sorted(FREQ_PAGE_LIMITS), default="5m"
    )
    parser.add_argument("--start", default=DEFAULT_START)
    parser.add_argument("--end", default=DEFAULT_END)
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument(
        "--force", action="store_true", help="忽略已有 part 重新抓取"
    )
    args = parser.parse_args(argv)
    if args.out_dir is None:
        args.out_dir = f"data/_intraday_{args.freq}"
    if args.parts_dir is None:
        args.parts_dir = f"data/_intraday_{args.freq}_parts"
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    cache_path = Path(args.daily_cache)
    parts_dir = Path(args.parts_dir)
    out_dir = Path(args.out_dir)
    parts_dir.mkdir(parents=True, exist_ok=True)

    payload = json.loads(cache_path.read_text(encoding="utf-8"))
    symbols = payload.get("symbols", payload) if isinstance(payload, dict) else {}
    codes = sorted(str(code) for code in symbols)
    if args.limit and args.limit > 0:
        codes = codes[: args.limit]

    todo: list[tuple[str, Path]] = []
    skipped = 0
    for code in codes:
        part_path = parts_dir / f"{code}.parquet"
        if not args.force and _part_ready(part_path):
            skipped += 1
            continue
        todo.append((code, part_path))

    print(
        f"[v6-intraday] freq={args.freq} symbols={len(codes)} "
        f"todo={len(todo)} skip={skipped} workers={args.workers} "
        f"range={args.start}..{args.end}"
    )

    from data_provider.mootdx_fetcher import _DEFAULT_HQ_SERVERS

    worker_count = max(1, args.workers)
    servers = list(_DEFAULT_HQ_SERVERS)
    payload_map = {code: symbols.get(code) or {} for code, _ in todo}
    chunks = [todo[index::worker_count] for index in range(worker_count)]
    chunks = [chunk for chunk in chunks if chunk]

    ok = 0
    empty = 0
    failed: list[str] = []

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        futures = {
            pool.submit(
                _run_chunk,
                [code for code, _ in chunk],
                payload_map,
                args,
                parts_dir,
                servers,
                index % len(servers),
            ): index
            for index, chunk in enumerate(chunks)
        }
        for future in as_completed(futures):
            chunk_index = futures[future]
            try:
                chunk_ok, chunk_empty, chunk_failures = future.result()
            except Exception as exc:  # noqa: BLE001 - 单 chunk 失败不阻断其它 worker
                failed.extend(
                    f"{code}: {exc}" for code, _ in chunks[chunk_index]
                )
            else:
                ok += chunk_ok
                empty += chunk_empty
                failed.extend(chunk_failures)
            print(
                f"  chunk {chunk_index + 1}/{len(chunks)} done "
                f"ok={ok} empty={empty} fail={len(failed)}"
            )

    compacted = compact_parts(parts_dir, out_dir, args.freq)
    print(
        f"[v6-intraday] done ok={ok} empty={empty} fail={len(failed)} "
        f"skip={skipped} partitions={len(compacted)}"
    )
    if failed:
        print("  失败样例:", failed[:10])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
