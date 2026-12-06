#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""补齐 strict 成分股的 raw 日线(mootdx TCP), 用于 0% cap 真实开盘价复测。

- 不覆盖原 stock_ohlcv_cache.json; 新文件 data/_replay/stock_ohlcv_cache_strict_raw.json
- 原缓存的 365 只保留 (raw+qfq); 新补的 strict 成分股用 mootdx raw, qfq_close=raw close
  (窗口只有 2026-06-01~11-05, 除权影响小; 标记 qfq_source=raw_fallback, 不假装 efinance qfq)
- 只读研究缓存, 不写生产

用法:
python scripts/build_strict_constituent_raw.py --workers 8
python scripts/build_strict_constituent_raw.py --limit 20 --json ...smoke.json
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.build_stock_ohlcv_cache import _rows  # noqa: E402
from scripts.build_strict_constituent_ohlcv import _strict_codes  # noqa: E402

EXISTING = ROOT / "data" / "_replay" / "stock_ohlcv_cache.json"
OUT = ROOT / "data" / "_replay" / "stock_ohlcv_cache_strict_raw.json"


def fetch_raw(code: str, name: str, start: str, end: str) -> dict:
    from data_provider.mootdx_fetcher import MootdxFetcher

    try:
        df = MootdxFetcher().get_daily_data(code, start_date=start, end_date=end)
        rows = _rows(df)
        if not rows:
            return {
                "name": name,
                "raw": [],
                "qfq_close": [],
                "raw_source": "MootdxFetcher",
                "qfq_source": "raw_fallback",
                "errors": ["empty"],
            }
        return {
            "name": name,
            "raw": rows,
            "qfq_close": [[r[0], r[4]] for r in rows],
            "raw_source": "MootdxFetcher(未复权)",
            "qfq_source": "raw_fallback(close)",
            "errors": [],
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "name": name,
            "raw": [],
            "qfq_close": [],
            "raw_source": "MootdxFetcher",
            "qfq_source": "raw_fallback",
            "errors": [f"{type(exc).__name__}:{exc}"],
        }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="补齐 strict 成分股 raw 日线")
    parser.add_argument("--start", default="2026-06-01")
    parser.add_argument("--end", default="2026-11-05")
    parser.add_argument("--json", default=str(OUT))
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    codes, names, n_boards = _strict_codes()
    existing = json.loads(EXISTING.read_text(encoding="utf-8"))
    existing_symbols = existing.get("symbols") or {}
    known = {c for c, e in existing_symbols.items() if e.get("raw")}
    todo = sorted(codes - known)
    if args.limit:
        todo = todo[: args.limit]
    print(
        f"strict_boards={n_boards} strict_codes={len(codes)} "
        f"existing_raw={len(known & codes)} todo={len(todo)} "
        f"window={args.start}~{args.end}"
    )

    results: dict[str, dict] = {}
    if args.force:
        results = {}
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {
            pool.submit(fetch_raw, code, names.get(code, ""), args.start, args.end): code
            for code in todo
        }
        for i, fut in enumerate(as_completed(futures), 1):
            code = futures[fut]
            results[code] = fut.result()
            if i % 50 == 0 or i == len(todo):
                ok = sum(1 for r in results.values() if r["raw"])
                print(f"[{i}/{len(todo)}] raw_ok={ok} last={code}")

    symbols: dict[str, dict] = {}
    for code in codes:
        if code in existing_symbols and existing_symbols[code].get("raw"):
            symbols[code] = existing_symbols[code]
        elif code in results:
            symbols[code] = results[code]
    failed = sorted(c for c, e in symbols.items() if not e.get("raw"))
    raw_fallback = sum(1 for e in symbols.values() if "raw_fallback" in (e.get("qfq_source") or ""))
    payload = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "start": args.start,
            "end": args.end,
            "raw_source": "MootdxFetcher(未复权) + 原缓存",
            "qfq_source": "原缓存 efinance qfq + 新增 raw_fallback",
            "adjust_policy": "新增 strict 成分股无 qfq; qfq_close=raw close",
            "strict_boards": n_boards,
            "strict_codes": len(codes),
            "symbols": len(symbols),
            "raw_ok": len(symbols) - len(failed),
            "raw_fallback": raw_fallback,
            "failed": failed,
            "todo": len(todo),
        },
        "symbols": symbols,
    }
    out = Path(args.json)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print(
        f"wrote {out} {out.stat().st_size/1024/1024:.1f} MB symbols={len(symbols)} "
        f"raw_ok={len(symbols)-len(failed)} failed={len(failed)} raw_fallback={raw_fallback}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
