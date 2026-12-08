# -*- coding: utf-8 -*-
"""SSE 两融明细的 T-1 本地缓存（Node 3 v2.0 Phase 0）。

SSE 接口（``ak.stock_margin_detail_sse``）在 13:30 主链上曾出现 60s 级超时，
因此物理剥离出同步主流程：

* 盘后/早盘前由 CLI 独立刷新 → ``data/node3_cache/sse_margin/YYYYMMDD.json``；
* 13:30 跑 Node 3 时 ``capital_position.compute_position_block`` 只读本地缓存，
  缺失时标 ``sse_margin_missing = True``，不阻塞 SZSE 两融与龙虎榜聚合。

缓存行口径与 ``capital_position._merge_margin_frames`` 完全一致：
``{code: {"name", "balance", "buy", "repay"}}``，金额单位 **元**。
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

ENV_CACHE_DIR = "GOT_NODE3_SSE_MARGIN_CACHE_DIR"
DEFAULT_CACHE_DIR = "data/node3_cache/sse_margin"
DEFAULT_TIMEOUT = 15.0
DEFAULT_RETRIES = 2


# =============================================================================
# 路径 / 日期工具
# =============================================================================

def cache_dir() -> Path:
    """缓存目录：``GOT_NODE3_SSE_MARGIN_CACHE_DIR`` 优先，缺省 ``data/node3_cache/sse_margin``。"""
    raw = os.getenv(ENV_CACHE_DIR, "").strip()
    return Path(raw) if raw else Path(DEFAULT_CACHE_DIR)


def _day_ymd(day: Any) -> Optional[str]:
    """date/datetime/``YYYY-MM-DD``/``YYYYMMDD`` → ``YYYYMMDD``；无法识别返回 None。"""
    if day is None:
        return None
    if isinstance(day, datetime):
        return day.strftime("%Y%m%d")
    if isinstance(day, date):
        return day.strftime("%Y%m%d")
    text = str(day).strip().replace("-", "")
    if len(text) == 8 and text.isdigit():
        return text
    return None


def _ymd_to_iso(ymd: str) -> str:
    return f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}"


def _num(value: Any) -> Optional[float]:
    """有限浮点；NaN/Infinity/不可解析 → None（落盘与消费均不出现 NaN）。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _cache_path(ymd: str) -> Path:
    return cache_dir() / f"{ymd}.json"


# =============================================================================
# 读写
# =============================================================================

def _sanitize_rows(raw: Any) -> Optional[dict[str, dict]]:
    if not isinstance(raw, dict):
        return None
    rows: dict[str, dict] = {}
    for code, row in raw.items():
        if not isinstance(row, dict):
            continue
        key = str(code).strip()
        if not key:
            continue
        rows[key] = {
            "name": str(row.get("name") or "").strip(),
            "balance": _num(row.get("balance")),
            "buy": _num(row.get("buy")),
            "repay": _num(row.get("repay")),
        }
    return rows


def load_sse_margin(day: Any) -> Optional[dict[str, dict]]:
    """读取当日 SSE 两融缓存；文件缺失/损坏返回 None（区分「没跑过」与「跑过但空」）。"""
    ymd = _day_ymd(day)
    if ymd is None:
        return None
    path = _cache_path(ymd)
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(f"[Node3 margin_cache] 缓存读取失败（{path.name}）: {exc}")
        return None
    if not isinstance(payload, dict):
        logger.warning(f"[Node3 margin_cache] 缓存结构非法（{path.name}）")
        return None
    rows = _sanitize_rows(payload.get("rows"))
    if rows is None:
        logger.warning(f"[Node3 margin_cache] 缓存缺 rows 字典（{path.name}）")
        return None
    return rows


def _atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, default=str)
    os.replace(tmp_path, path)


# =============================================================================
# 抓取（独立进程/CLI 使用，不进 13:30 主链）
# =============================================================================

def _fetch_sse_frame(ymd: str) -> Any:
    """akshare SSE 两融明细（按日）。抽成模块级函数便于单测替换。"""
    import akshare as ak

    return ak.stock_margin_detail_sse(date=ymd)


def _fetch_with_timeout(ymd: str, timeout: float) -> Any:
    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(_fetch_sse_frame, ymd)
    try:
        return future.result(timeout=timeout)
    finally:
        future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)


def _normalize_frame(frame: Any) -> dict[str, dict]:
    if frame is None:
        return {}
    from src.got.capital_position import _merge_margin_frames

    return _merge_margin_frames([("sse", frame)])


def refresh_sse_margin(
    day: Any,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
) -> dict[str, dict]:
    """抓取指定交易日 SSE 两融并原子落盘；全部尝试失败返回空 dict（不抛异常）。"""
    ymd = _day_ymd(day)
    if ymd is None:
        logger.warning(f"[Node3 margin_cache] 非法日期: {day!r}")
        return {}

    attempts = max(0, int(retries)) + 1
    last_error: Optional[BaseException] = None
    for attempt in range(attempts):
        if attempt:
            time.sleep(1.0 * attempt)
        try:
            frame = _fetch_with_timeout(ymd, timeout)
        except Exception as exc:  # noqa: BLE001 —— 网络/超时统一重试
            last_error = exc
            logger.warning(
                f"[Node3 margin_cache] SSE 两融抓取失败（{ymd}，第 {attempt + 1}/{attempts} 次）: {exc}"
            )
            continue
        rows = _normalize_frame(frame)
        if not rows:
            logger.warning(f"[Node3 margin_cache] SSE 两融返回空表（{ymd}），不写缓存")
            return {}
        _atomic_write(
            _cache_path(ymd),
            {
                "as_of": _ymd_to_iso(ymd),
                "fetched_at": datetime.now().isoformat(timespec="seconds"),
                "rows": rows,
            },
        )
        logger.info(f"[Node3 margin_cache] SSE 两融缓存已更新（{ymd}，{len(rows)} 行）")
        return rows

    logger.warning(f"[Node3 margin_cache] SSE 两融抓取最终失败（{ymd}）: {last_error}")
    return {}


# =============================================================================
# CLI
# =============================================================================

def main(argv: Optional[list[str]] = None) -> int:
    """``python -m src.got.node3.margin_cache --date 2026-12-08 [--days-back 3]``。"""
    parser = argparse.ArgumentParser(description="刷新 SSE 两融 T-1 本地缓存")
    parser.add_argument("--date", default=None, help="基准日 YYYY-MM-DD（默认今天）")
    parser.add_argument(
        "--days-back",
        type=int,
        default=1,
        help="从基准日的上一交易日起，连续刷新 N 个交易日（默认 1）",
    )
    args = parser.parse_args(argv)

    if args.date:
        try:
            base = date.fromisoformat(args.date)
        except ValueError:
            parser.error(f"非法 --date: {args.date!r}（需 YYYY-MM-DD）")
            return 2
    else:
        base = date.today()

    from src.got.capital_position import prev_trading_day

    cursor = prev_trading_day(base)
    if cursor is None:
        logger.error(f"[Node3 margin_cache] 无法从 {base.isoformat()} 回溯上一交易日")
        return 1

    wanted = max(1, args.days_back)
    refreshed = 0
    for index in range(wanted):
        rows = refresh_sse_margin(cursor)
        print(f"{cursor.isoformat()}  {len(rows)} rows")
        if rows:
            refreshed += 1
        cursor = prev_trading_day(cursor)
        if cursor is None:
            break

    print(f"done: {refreshed}/{wanted} trading day(s) cached -> {cache_dir()}")
    return 0 if refreshed else 1


if __name__ == "__main__":
    raise SystemExit(main())
