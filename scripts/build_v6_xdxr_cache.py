#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v6 Phase 0b：批量抓取 TDX XDXR 股本事件 + 上市/流通股本。

产物（研究缓存，不写生产归档）::

    data/_replay/v6_xdxr_events.json
    {"codes": {"600519": {"xdxr": [...], "ipo_date": 20010827,
                          "liutongguben": 1256197800.0}}}

口径（预注册 §3.3）：
- ``get_xdxr_info(market, code)`` 原始行全部落到 ``xdxr``（不做 category 过滤，
  解析侧按 2/3/5/9 过滤；旧缓存可能仍带 ``cat5`` 键，按 legacy 读取）；
- ``get_finance_info(market, code).ipo_date``（整数 YYYYMMDD）作为 list_date 来源；
- ``liutongguben`` 原样保留，作为股本事件缺失时的兜底流通股本；
- 每只股票在一次连接内完成两个请求，失败旋转 TDX 主站后重试。

断点续跑：默认跳过输出中已存在的 code；``--force`` 全量重抓。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_OUT = "data/_replay/v6_xdxr_events.json"
DEFAULT_WORKERS = 12
CHUNK_SIZE = 10
WRITE_EVERY_CHUNKS = 20


def _jsonable(value: Any) -> Any:
    """numpy / 非有限浮点 / 未知对象 → 可 JSON 序列化值。"""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if hasattr(value, "item"):
        try:
            return _jsonable(value.item())
        except (TypeError, ValueError):
            return None
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return str(value)


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _load_codes(daily_cache: Path) -> list[str]:
    payload = json.loads(daily_cache.read_text(encoding="utf-8"))
    symbols = payload.get("symbols") or {}
    return sorted(str(code) for code in symbols)


def _load_existing(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    codes = payload.get("codes") if isinstance(payload, Mapping) else None
    return dict(codes) if isinstance(codes, Mapping) else {}


def _market_of(code: str) -> int:
    from src.got.v6.xdxr import tdx_market_of

    return tdx_market_of(code)


def _xdxr_rows(rows: Any) -> list[dict[str, Any]]:
    """全部原始 XDXR 行，仅做 JSON 归一化（category 过滤留给解析侧）。"""
    out: list[dict[str, Any]] = []
    for row in rows or ():
        if not isinstance(row, Mapping):
            continue
        out.append({str(key): _jsonable(value) for key, value in row.items()})
    return out


class _WorkerState:
    """一个 worker 复用一个 TDX 连接；失败时旋转主站。"""

    def __init__(self, servers: tuple[tuple[str, int], ...], slot: int) -> None:
        self._servers = servers or (("127.0.0.1", 7709),)
        self._index = slot % len(self._servers)
        self._client: Any = None

    def _connect(self) -> Any:
        from data_provider.mootdx_fetcher import _DEFAULT_HQ_SERVERS  # noqa: F401  协议补丁
        from mootdx.quotes import Quotes

        errors: list[str] = []
        for _ in range(len(self._servers)):
            server = self._servers[self._index % len(self._servers)]
            self._index += 1
            try:
                client = Quotes.factory(market="std", server=server, timeout=5)
                if client is not None:
                    return client
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{server[0]}:{server[1]} {type(exc).__name__}: {exc}")
        raise RuntimeError("no TDX server available: " + " | ".join(errors[-3:]))

    def client(self) -> Any:
        if self._client is None:
            self._client = self._connect()
        return self._client

    def rotate(self) -> None:
        client, self._client = self._client, None
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass


def _fetch_one(state: _WorkerState, code: str) -> tuple[dict[str, Any] | None, str]:
    market = _market_of(code)
    last_error = ""
    for _ in range(3):
        try:
            client = state.client()
            api = getattr(client, "client", client)
            rows = api.get_xdxr_info(market, code) or []
            finance = api.get_finance_info(market, code) or {}
            payload = {
                "xdxr": _xdxr_rows(rows),
                "ipo_date": _jsonable(finance.get("ipo_date")),
                "liutongguben": _jsonable(finance.get("liutongguben")),
            }
            return payload, ""
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {exc}"
            state.rotate()
    return None, last_error


def _thread_state(servers: tuple[tuple[str, int], ...], slot: int) -> _WorkerState:
    local = getattr(_thread_state, "_local", None)
    if local is None:
        local = threading.local()
        _thread_state._local = local  # type: ignore[attr-defined]
    state = getattr(local, "state", None)
    if state is None:
        state = _WorkerState(servers, slot)
        local.state = state
    return state


def _process_chunk(
    codes: list[str],
    servers: tuple[tuple[str, int], ...],
    slot: int,
) -> dict[str, Any]:
    state = _thread_state(servers, slot)
    out: dict[str, Any] = {}
    for code in codes:
        payload, error = _fetch_one(state, code)
        if payload is not None:
            out[code] = payload
        elif error:
            print(f"[WARN] {code} 抓取失败: {error}", flush=True)
    return out


def _chunks(items: list[str], size: int) -> list[list[str]]:
    return [items[offset : offset + size] for offset in range(0, len(items), size)]


def run(
    daily_cache: Path,
    out_path: Path,
    workers: int,
    limit: int,
    force: bool,
) -> int:
    try:
        from data_provider.mootdx_fetcher import _DEFAULT_HQ_SERVERS
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] mootdx 数据源不可用: {exc}", file=sys.stderr)
        return 2

    codes = _load_codes(daily_cache)
    existing = {} if force else _load_existing(out_path)
    pending = [code for code in codes if code not in existing]
    if limit and limit > 0:
        pending = pending[:limit]

    print(
        f"日线缓存 {len(codes)} 只；已有 {len(existing)}；待抓 {len(pending)}；"
        f"workers={workers} out={out_path}",
        flush=True,
    )
    if not pending:
        _atomic_write_json(out_path, {"codes": existing})
        return 0

    servers = tuple(_DEFAULT_HQ_SERVERS)
    chunks = _chunks(pending, CHUNK_SIZE)
    started = time.time()
    completed = 0

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {
            pool.submit(_process_chunk, chunk, servers, index): chunk
            for index, chunk in enumerate(chunks)
        }
        for chunk_index, future in enumerate(as_completed(futures), start=1):
            chunk = futures[future]
            try:
                result = future.result()
            except Exception as exc:  # noqa: BLE001
                print(
                    f"[WARN] chunk {chunk[0]}..{chunk[-1]} 失败: "
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )
                result = {}
            existing.update(result)
            completed += len(chunk)
            if chunk_index % WRITE_EVERY_CHUNKS == 0 or chunk_index == len(chunks):
                _atomic_write_json(out_path, {"codes": existing})
                elapsed = time.time() - started
                rate = completed / elapsed if elapsed > 0 else 0.0
                print(
                    f"进度 {completed}/{len(pending)} codes "
                    f"({rate:.1f}/s)，已写入 {len(existing)}",
                    flush=True,
                )

    missing = [code for code in pending if code not in existing]
    print(
        f"完成：成功 {len(pending) - len(missing)}，失败 {len(missing)}，"
        f"缓存共 {len(existing)} 只 → {out_path}",
        flush=True,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="构建 GOT v6 XDXR 股本事件缓存（TDX 实时抓取，研究用）"
    )
    parser.add_argument("--daily-cache", required=True, help="日线缓存 JSON（symbols 键）")
    parser.add_argument("--out", default=DEFAULT_OUT, help="输出 JSON")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    parser.add_argument("--limit", type=int, default=0, help="只抓前 N 只（0=全部）")
    parser.add_argument("--force", action="store_true", help="忽略已存在 code，全量重抓")
    args = parser.parse_args(argv)

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    daily_cache = Path(args.daily_cache)
    if not daily_cache.is_absolute():
        daily_cache = ROOT / daily_cache
    if not daily_cache.exists():
        print(f"[ERROR] 日线缓存不存在: {daily_cache}", file=sys.stderr)
        return 2

    try:
        return run(
            daily_cache=daily_cache,
            out_path=out_path,
            workers=args.workers,
            limit=args.limit,
            force=args.force,
        )
    except KeyboardInterrupt:
        print("[WARN] 中断；已完成的 code 已原子写入，可直接续跑", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        print(f"[ERROR] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
