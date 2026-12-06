#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v6 Phase 0a：全市场分钟线 / XDXR 数据可行性硬探针。

只读，不写生产归档。输出：
  data/_replay/v6_data_probe_<YYYYMMDD>.json
  data/_replay/_v6_probe_parts/<code>.json   （断点续跑）

口径（与 docs/got/plans/GOT_V6_INTRADAY_1330_PREREGISTRATION_20261203.md 一致）：
- universe：日线缓存 `stock_ohlcv_cache_all_2024_2026.json` 的 5,225 只沪深 A 股；
- 5m：mootdx `frequency=0`，每页 800 根，统计每日 <=13:30 的 bar 数（完整日=30）；
- 30m：mootdx `frequency=2`，完整日 <=13:30 的 bar 数=5；
- 覆盖率分母：当日日线缓存有 bar 且名称不含 ST 的股票（历史 ST 无 PIT 源，显式披露）；
- XDXR：`get_xdxr_info(market, code)` 的 category=5 股本变化，
  `panhouliutong` 单位为万股，×1e4 得原始流通股本；
  `get_finance_info().ipo_date` 作为 list_date。

用法：
  python scripts/probe_v6_intraday_data.py --limit 50 --workers 4
  python scripts/probe_v6_intraday_data.py --workers 16 --timeout 0
  python scripts/probe_v6_intraday_data.py --force --realtime
"""

from __future__ import annotations

import argparse
import bisect
import json
import os
import sys
import time
import traceback
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time as dtime
from pathlib import Path
from typing import Any, Optional

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

REPLAY = ROOT / "data" / "_replay"
DEFAULT_CACHE = REPLAY / "stock_ohlcv_cache_all_2024_2026.json"
PARTS = REPLAY / "_v6_probe_parts"
DEFAULT_START = "2024-06-18"
DEFAULT_END = "2026-11-09"
DISCOVERY_END = "2025-12-31"
OOS_START = "2026-01-01"

FREQS: dict[str, dict[str, Any]] = {
    "5m": {"frequency": 0, "full_bars_1330": 30, "max_pages": 40},
    "30m": {"frequency": 2, "full_bars_1330": 5, "max_pages": 20},
}
PAGE = 800
_CUTOFF = dtime(13, 30)


def _atomic_write(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def _market_of(code: str) -> int:
    return 1 if code.startswith(("6", "9")) else 0


def _is_st(name: str) -> bool:
    return "ST" in (name or "").upper()


def _load_universe(cache_path: Path) -> tuple[list[str], dict[str, str], list[str], dict[str, list[str]]]:
    payload = json.loads(cache_path.read_text(encoding="utf-8"))
    symbols: dict[str, dict] = payload.get("symbols") or {}
    codes = sorted(symbols)
    names = {code: str(symbols[code].get("name") or "") for code in codes}
    calendar: set[str] = set()
    universe: dict[str, list[str]] = defaultdict(list)
    for code in codes:
        for row in symbols[code].get("raw") or []:
            if not row:
                continue
            day = str(row[0])[:10]
            if not day:
                continue
            calendar.add(day)
            universe[day].append(code)
    return codes, names, sorted(calendar), dict(universe)


def _page(client, code: str, frequency: int, start: int) -> list[tuple[pd.Timestamp, float, float, float, float, float, float]]:
    df = client.bars(symbol=code, frequency=frequency, start=start, offset=PAGE)
    if df is None or getattr(df, "empty", True):
        return []
    rows: list[tuple[pd.Timestamp, float, float, float, float, float, float]] = []
    for _, row in df.iterrows():
        raw_dt = row.get("datetime")
        if raw_dt is None:
            continue
        ts = pd.Timestamp(raw_dt)
        try:
            rows.append(
                (
                    ts,
                    float(row.get("open")),
                    float(row.get("high")),
                    float(row.get("low")),
                    float(row.get("close")),
                    float(row.get("vol")),
                    float(row.get("amount")),
                )
            )
        except (TypeError, ValueError):
            continue
    rows.sort(key=lambda item: item[0])
    return rows


def _probe_freq(client, code: str, spec: dict[str, Any], start_date: str, end_date: str) -> dict:
    frequency = int(spec["frequency"])
    max_pages = int(spec["max_pages"])
    days: dict[str, int] = {}
    n_total = 0
    pages = 0
    earliest: Optional[str] = None
    latest: Optional[str] = None
    stop = False
    for page_idx in range(max_pages):
        start = page_idx * PAGE
        try:
            rows = _page(client, code, frequency, start)
        except Exception as exc:  # noqa: BLE001
            return {"error": f"{type(exc).__name__}: {exc}", "pages": pages, "days": days}
        if not rows:
            break
        pages += 1
        page_first = rows[0][0]
        page_last = rows[-1][0]
        if earliest is None or page_first.date().isoformat() < earliest:
            earliest = page_first.date().isoformat()
        if latest is None or page_last.date().isoformat() > latest:
            latest = page_last.date().isoformat()
        for ts, _o, _h, _l, _c, _v, _a in rows:
            day = ts.date().isoformat()
            if day < start_date or day > end_date:
                continue
            n_total += 1
            if ts.time() <= _CUTOFF:
                days[day] = days.get(day, 0) + 1
        # 页面不足一页通常意味着已到最早；继续一页用于确认
        if len(rows) < PAGE:
            stop = True
        if page_first.date().isoformat() < start_date:
            break
        if stop:
            break
    return {
        "pages": pages,
        "earliest": earliest,
        "latest": latest,
        "bars_total": n_total,
        "days": days,
    }


def _probe_xdxr(client, code: str, calendar: list[str]) -> dict:
    market = _market_of(code)
    out: dict[str, Any] = {"market": market}
    try:
        rows = client.client.get_xdxr_info(market, code) or []
    except Exception as exc:  # noqa: BLE001
        out["xdxr_error"] = f"{type(exc).__name__}: {exc}"
        return out
    cat5 = [r for r in rows if int(r.get("category") or 0) == 5 and r.get("panhouliutong") is not None]
    out["xdxr_rows"] = len(rows)
    out["cat5_rows"] = len(cat5)
    if cat5:
        events = sorted(
            (
                f"{int(r.get('year')):04d}-{int(r.get('month')):02d}-{int(r.get('day')):02d}",
                float(r.get("panhouliutong") or 0.0) * 10_000.0,
            )
            for r in cat5
        )
        out["first_event"] = events[0][0]
        out["last_event"] = events[-1][0]
        out["last_float_shares"] = events[-1][1]
        event_dates = [item[0] for item in events]
        covered = 0
        for day in calendar:
            idx = bisect.bisect_right(event_dates, day) - 1
            if idx >= 0 and events[idx][1] > 0:
                covered += 1
        out["pit_float_days"] = covered
        out["pit_float_ratio"] = covered / len(calendar) if calendar else 0.0
    try:
        fi = client.client.get_finance_info(market, code) or {}
        ipo = int(fi.get("ipo_date") or 0)
        out["ipo_date"] = ipo
        out["list_date"] = f"{ipo // 10000:04d}-{ipo // 100 % 100:02d}-{ipo % 100:02d}" if ipo > 0 else None
        out["current_liutong_shares"] = float(fi.get("liutongguben") or 0.0)
        last = out.get("last_float_shares")
        if last and out["current_liutong_shares"]:
            out["last_vs_current_ratio"] = last / out["current_liutong_shares"]
    except Exception as exc:  # noqa: BLE001
        out["finance_error"] = f"{type(exc).__name__}: {exc}"
    return out


def _probe_symbol(code: str, name: str, calendar: list[str], start_date: str, end_date: str) -> dict:
    from data_provider.mootdx_fetcher import MootdxFetcher

    part: dict[str, Any] = {"code": code, "name": name, "freqs": {}}
    try:
        with MootdxFetcher()._mootdx_session() as client:
            for freq_name, spec in FREQS.items():
                part["freqs"][freq_name] = _probe_freq(client, code, spec, start_date, end_date)
            part["xdxr"] = _probe_xdxr(client, code, calendar)
    except Exception as exc:  # noqa: BLE001
        part["error"] = f"{type(exc).__name__}: {exc}"
        part["trace"] = traceback.format_exc(limit=2)
    return part


def _open_tdx_client(server: tuple[str, int]):
    """直接连接指定 TDX 主站；协议补丁由 mootdx_fetcher 导入时完成。"""
    from data_provider.mootdx_fetcher import _DEFAULT_HQ_SERVERS  # noqa: F401
    from mootdx.quotes import Quotes

    return Quotes.factory(market="std", server=server, timeout=5)


def _probe_chunk(
    codes: list[str],
    names: dict[str, str],
    calendar: list[str],
    start_date: str,
    end_date: str,
    servers: list[tuple[str, int]],
    server_index: int,
) -> int:
    """一个 worker 复用一条连接处理一批股票，避免逐股重连/验活。"""
    client = None
    position = server_index
    written = 0
    for code in codes:
        if client is None:
            for _ in range(len(servers)):
                server = servers[position % len(servers)]
                position += 1
                try:
                    client = _open_tdx_client(server)
                    break
                except Exception:  # noqa: BLE001
                    client = None
            if client is None:
                _atomic_write(
                    PARTS / f"{code}.json",
                    {"code": code, "name": names.get(code, ""), "freqs": {},
                     "error": "no tdx server available"},
                )
                written += 1
                continue

        part: dict[str, Any] = {"code": code, "name": names.get(code, ""), "freqs": {}}
        failed = False
        for freq_name, spec in FREQS.items():
            result = _probe_freq(client, code, spec, start_date, end_date)
            part["freqs"][freq_name] = result
            if result.get("error"):
                failed = True
                break
        if failed:
            part["error"] = part["freqs"].get(next(iter(FREQS), ""), {}).get("error", "probe failed")
            client = None
        else:
            part["xdxr"] = _probe_xdxr(client, code, calendar)
        _atomic_write(PARTS / f"{code}.json", part)
        written += 1
    return written


def _load_parts(codes: list[str]) -> dict[str, dict]:
    parts: dict[str, dict] = {}
    for code in codes:
        path = PARTS / f"{code}.json"
        if not path.exists():
            continue
        try:
            parts[code] = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
    return parts


def _agg_coverage(
    codes: list[str],
    names: dict[str, str],
    calendar: list[str],
    universe: dict[str, list[str]],
    parts: dict[str, dict],
    specs: dict[str, dict[str, Any]],
) -> list[dict]:
    rows: list[dict] = []
    for day in calendar:
        base = universe.get(day) or []
        non_st = [code for code in base if not _is_st(names.get(code, ""))]
        row: dict[str, Any] = {
            "date": day,
            "universe": len(base),
            "universe_non_st": len(non_st),
        }
        for freq_name, spec in specs.items():
            needed = int(spec["full_bars_1330"])
            covered_all = 0
            covered_non_st = 0
            partial_non_st = 0
            for code in base:
                days = (parts.get(code, {}).get("freqs", {}).get(freq_name, {}) or {}).get("days") or {}
                n = int(days.get(day) or 0)
                if n >= needed:
                    covered_all += 1
                    if code in non_st:
                        covered_non_st += 1
                elif n > 0 and code in non_st:
                    partial_non_st += 1
            row[f"{freq_name}_covered"] = covered_all
            row[f"{freq_name}_covered_non_st"] = covered_non_st
            row[f"{freq_name}_partial_non_st"] = partial_non_st
            row[f"{freq_name}_cov"] = (covered_non_st / len(non_st)) if non_st else None
        rows.append(row)
    return rows


def _window_stats(rows: list[dict], freq_name: str, start: str, end: str) -> dict:
    selected = [row for row in rows if start <= row["date"] <= end]
    covs = [row[f"{freq_name}_cov"] for row in selected if row.get(f"{freq_name}_cov") is not None]
    valid = [row for row in selected if (row.get(f"{freq_name}_cov") or 0.0) >= 0.9]
    return {
        "start": start,
        "end": end,
        "trading_days": len(selected),
        "valid_days": len(valid),
        "mean_cov": (sum(covs) / len(covs)) if covs else None,
        "first_valid": valid[0]["date"] if valid else None,
        "last_valid": valid[-1]["date"] if valid else None,
    }


def _summarise(rows: list[dict], parts: dict[str, dict], codes: list[str], calendar: list[str]) -> dict:
    out: dict[str, Any] = {"freqs": {}, "symbols": {}}
    for freq_name in FREQS:
        covs = [row[f"{freq_name}_cov"] for row in rows if row.get(f"{freq_name}_cov") is not None]
        valid = [row for row in rows if (row.get(f"{freq_name}_cov") or 0.0) >= 0.9]
        first_valid = valid[0]["date"] if valid else None
        last_valid = valid[-1]["date"] if valid else None
        full = _window_stats(rows, freq_name, first_valid or DEFAULT_START, last_valid or DEFAULT_END)
        discovery = _window_stats(rows, freq_name, max(DEFAULT_START, first_valid or DEFAULT_START), DISCOVERY_END)
        oos = _window_stats(rows, freq_name, OOS_START, DEFAULT_END)
        out["freqs"][freq_name] = {
            "mean_cov": (sum(covs) / len(covs)) if covs else None,
            "first_valid": first_valid,
            "last_valid": last_valid,
            "valid_days": len(valid),
            "full": full,
            "discovery": discovery,
            "oos": oos,
            "pass_400_90": bool(full["valid_days"] >= 400 and (full["mean_cov"] or 0.0) >= 0.9),
        }
    with_5m = 0
    with_30m = 0
    earliest_5m: list[str] = []
    latest_5m: list[str] = []
    earliest_30m: list[str] = []
    latest_30m: list[str] = []
    xdxr_cat5 = 0
    xdxr_ratio = []
    ipo_ok = 0
    for code in codes:
        part = parts.get(code) or {}
        freqs = part.get("freqs") or {}
        f5 = freqs.get("5m") or {}
        f30 = freqs.get("30m") or {}
        if f5.get("days"):
            with_5m += 1
            if f5.get("earliest"):
                earliest_5m.append(str(f5["earliest"]))
            if f5.get("latest"):
                latest_5m.append(str(f5["latest"]))
        if f30.get("days"):
            with_30m += 1
            if f30.get("earliest"):
                earliest_30m.append(str(f30["earliest"]))
            if f30.get("latest"):
                latest_30m.append(str(f30["latest"]))
        x = part.get("xdxr") or {}
        if (x.get("cat5_rows") or 0) > 0:
            xdxr_cat5 += 1
        if x.get("last_vs_current_ratio") is not None:
            xdxr_ratio.append(float(x["last_vs_current_ratio"]))
        if x.get("list_date"):
            ipo_ok += 1
    out["symbols"] = {
        "n": len(codes),
        "with_5m": with_5m,
        "with_30m": with_30m,
        "earliest_5m": min(earliest_5m) if earliest_5m else None,
        "latest_5m": max(latest_5m) if latest_5m else None,
        "earliest_30m": min(earliest_30m) if earliest_30m else None,
        "latest_30m": max(latest_30m) if latest_30m else None,
        "xdxr_cat5": xdxr_cat5,
        "xdxr_last_vs_current_mean": (sum(xdxr_ratio) / len(xdxr_ratio)) if xdxr_ratio else None,
        "xdxr_last_vs_current_min": min(xdxr_ratio) if xdxr_ratio else None,
        "xdxr_last_vs_current_max": max(xdxr_ratio) if xdxr_ratio else None,
        "list_date_ok": ipo_ok,
    }
    gate_5 = out["freqs"]["5m"]["pass_400_90"]
    gate_30 = out["freqs"]["30m"]["pass_400_90"]
    if gate_5:
        gate = "5m"
    elif gate_30:
        gate = "30m"
    else:
        gate = "daily_only"
    out["gate"] = {"route": gate, "pass_5m": gate_5, "pass_30m": gate_30}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="GOT v6 Phase 0a 全市场分钟线/XDXR 探针")
    ap.add_argument("--cache", default=str(DEFAULT_CACHE))
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--end", default=DEFAULT_END)
    ap.add_argument("--limit", type=int, default=0, help="仅探测前 N 只（0=全市场）")
    ap.add_argument("--code", action="append", default=[], help="指定代码，可重复")
    ap.add_argument("--workers", type=int, default=18)
    ap.add_argument("--force", action="store_true", help="忽略断点")
    ap.add_argument("--realtime", action="store_true", help="探测当日最新 5m 与 13:30 截断")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    codes, names, calendar, universe = _load_universe(Path(args.cache))
    if args.code:
        codes = [code for code in codes if code in set(args.code)]
    elif args.limit:
        codes = codes[: args.limit]
    print(f"universe={len(codes)} calendar={len(calendar)} {calendar[0]}..{calendar[-1]}", flush=True)

    PARTS.mkdir(parents=True, exist_ok=True)
    pending: list[str] = []
    for code in codes:
        path = PARTS / f"{code}.json"
        if not args.force and path.exists():
            try:
                old = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                old = {}
            freqs = old.get("freqs") or {}
            if not old.get("error") and all(freqs.get(name) for name in FREQS):
                continue
        pending.append(code)
    print(f"pending={len(pending)} resume={len(codes) - len(pending)}", flush=True)

    done = 0
    started = time.time()
    if pending:
        from data_provider.mootdx_fetcher import _DEFAULT_HQ_SERVERS

        servers = list(_DEFAULT_HQ_SERVERS)
        n_workers = min(max(1, args.workers), len(pending))
        chunks = [pending[i::n_workers] for i in range(n_workers)]
        with ThreadPoolExecutor(max_workers=n_workers) as pool:
            futures = {
                pool.submit(
                    _probe_chunk,
                    chunk,
                    names,
                    calendar,
                    args.start,
                    args.end,
                    servers,
                    i % len(servers),
                ): (i, chunk)
                for i, chunk in enumerate(chunks)
            }
            for fut in as_completed(futures):
                i, chunk = futures[fut]
                try:
                    written = fut.result()
                except Exception as exc:  # noqa: BLE001
                    written = 0
                    print(f"  chunk {i} failed: {type(exc).__name__}: {exc}", flush=True)
                done += written
                elapsed = time.time() - started
                print(
                    f"  chunk {i} written={written} total={done}/{len(pending)} elapsed={elapsed:.0f}s",
                    flush=True,
                )

    # 失败分片/股票重试一次（走已验证的 MootdxFetcher 单股路径）。
    retry_codes = []
    for code in pending:
        path = PARTS / f"{code}.json"
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            old = {}
        if old.get("error") or not all((old.get("freqs") or {}).get(name) for name in FREQS):
            retry_codes.append(code)
    if retry_codes:
        print(f"retry_codes={len(retry_codes)}", flush=True)
        with ThreadPoolExecutor(max_workers=min(4, len(retry_codes))) as pool:
            futures = {
                pool.submit(_probe_symbol, code, names.get(code, ""), calendar, args.start, args.end): code
                for code in retry_codes
            }
            for fut in as_completed(futures):
                code = futures[fut]
                try:
                    part = fut.result()
                except Exception as exc:  # noqa: BLE001
                    part = {"code": code, "error": f"{type(exc).__name__}: {exc}"}
                _atomic_write(PARTS / f"{code}.json", part)

    parts = _load_parts(codes)
    coverage = _agg_coverage(codes, names, calendar, universe, parts, FREQS)
    summary = _summarise(coverage, parts, codes, calendar)
    summary["meta"] = {
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "cache": str(Path(args.cache)),
        "start": args.start,
        "end": args.end,
        "n_symbols": len(codes),
        "n_parts": len(parts),
        "st_rule": "current name contains ST; historical ST not PIT-available",
        "xdxr_unit": "panhouliutong × 1e4 = raw float shares",
    }

    realtime: dict[str, Any] = {}
    if args.realtime:
        try:
            from data_provider.mootdx_fetcher import MootdxFetcher

            with MootdxFetcher()._mootdx_session() as client:
                rows = _page(client, "600000", 0, 0)
            if rows:
                today = date.today().isoformat()
                today_rows = [row for row in rows if row[0].date().isoformat() == today]
                realtime = {
                    "last_bar": rows[-1][0].isoformat(),
                    "today_bars": len(today_rows),
                    "today_bars_1330": sum(1 for row in today_rows if row[0].time() <= _CUTOFF),
                    "last_today_bar": today_rows[-1][0].isoformat() if today_rows else None,
                }
        except Exception as exc:  # noqa: BLE001
            realtime = {"error": f"{type(exc).__name__}: {exc}"}
    summary["realtime"] = realtime

    out = Path(args.out) if args.out else REPLAY / f"v6_data_probe_{datetime.now():%Y%m%d}.json"
    _atomic_write(out, {"summary": summary, "coverage": coverage})
    print(json.dumps(summary["gate"], ensure_ascii=False), flush=True)
    for freq_name, info in summary["freqs"].items():
        print(
            f"{freq_name}: valid={info['valid_days']} mean_cov={info['mean_cov']} "
            f"discovery={info['discovery']['start']}..{info['discovery']['end']} "
            f"d={info['discovery']['valid_days']}/{info['discovery']['trading_days']} "
            f"oos={info['oos']['valid_days']}/{info['oos']['trading_days']}",
            flush=True,
        )
    print(f"[out] {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
