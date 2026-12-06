#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""补全 2024-06~2026-11 strict 成分股 raw 行情(只读研究缓存, 不写生产)。

- 对 4,032 个 strict 成分股用 mootdx 拉 2024-06-01~2026-11-05 raw;
- qfq: 复用已有 stock_ohlcv_cache_strict_raw.json 的 efinance qfq(2026-06~11),
        其余日期用 raw close fallback; 标记 qfq_source;
- 输出 data/_replay/stock_ohlcv_cache_strict_2024_2026.json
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

EXISTING = ROOT / "data" / "_replay" / "stock_ohlcv_cache_strict_raw.json"
OUT = ROOT / "data" / "_replay" / "stock_ohlcv_cache_strict_2024_2026.json"


def fetch_full(code: str, name: str, start: str, end: str, qfq_existing: dict[str, float]) -> dict:
    from data_provider.mootdx_fetcher import MootdxFetcher

    try:
        df = MootdxFetcher().get_daily_data(code, start_date=start, end_date=end)
        raw = _rows(df)
        if not raw:
            return {"name": name, "raw": [], "qfq_close": [], "raw_source": "MootdxFetcher", "qfq_source": "raw_fallback", "errors": ["empty"]}
        qfq = []
        fallback = 0
        for row in raw:
            d, o, h, l, c, vol = row
            q = qfq_existing.get(d)
            if q is None:
                q = c
                fallback += 1
            qfq.append([d, q])
        return {
            "name": name,
            "raw": raw,
            "qfq_close": qfq,
            "raw_source": "MootdxFetcher(未复权)",
            "qfq_source": f"existing_efinance_qfq+raw_fallback({fallback})",
            "errors": [],
        }
    except Exception as exc:  # noqa: BLE001
        return {"name": name, "raw": [], "qfq_close": [], "raw_source": "MootdxFetcher", "qfq_source": "raw_fallback", "errors": [f"{type(exc).__name__}:{exc}"]}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="补全 strict 成分股 2024-2026 raw")
    parser.add_argument("--start", default="2024-06-01")
    parser.add_argument("--end", default="2026-11-05")
    parser.add_argument("--json", default=str(OUT))
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args(argv)

    codes, names, n_boards = _strict_codes()
    existing = json.loads(EXISTING.read_text(encoding="utf-8"))
    existing_symbols = existing.get("symbols") or {}
    qfq_by_code: dict[str, dict[str, float]] = {}
    for code, entry in existing_symbols.items():
        qfq_by_code[code] = {row[0]: float(row[1]) for row in (entry.get("qfq_close") or []) if len(row) >= 2}
    todo = sorted(codes)
    if args.limit:
        todo = todo[: args.limit]
    print(f"strict_boards={n_boards} strict_codes={len(codes)} todo={len(todo)} window={args.start}~{args.end}")

    results: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {
            pool.submit(fetch_full, code, names.get(code, ""), args.start, args.end, qfq_by_code.get(code, {})): code
            for code in todo
        }
        for i, fut in enumerate(as_completed(futures), 1):
            code = futures[fut]
            results[code] = fut.result()
            if i % 50 == 0 or i == len(todo):
                ok = sum(1 for r in results.values() if r["raw"])
                print(f"[{i}/{len(todo)}] raw_ok={ok} last={code}")

    symbols: dict[str, dict] = {}
    for code in sorted(codes):
        if code in results:
            symbols[code] = results[code]
    failed = sorted(c for c, e in symbols.items() if not e.get("raw"))
    fallback_codes = sum(1 for e in symbols.values() if "raw_fallback" in (e.get("qfq_source") or ""))
    payload = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "start": args.start,
            "end": args.end,
            "raw_source": "MootdxFetcher(未复权)",
            "qfq_source": "existing efinance qfq (2026-06~11) + raw close fallback",
            "adjust_policy": "qfq only where existing; otherwise raw close; 5-day windows, dividend noise possible",
            "strict_boards": n_boards,
            "strict_codes": len(codes),
            "symbols": len(symbols),
            "raw_ok": len(symbols) - len(failed),
            "raw_fallback_codes": fallback_codes,
            "failed": failed,
            "todo": len(todo),
        },
        "symbols": symbols,
    }
    out = Path(args.json)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {out} {out.stat().st_size/1024/1024:.1f} MB symbols={len(symbols)} raw_ok={len(symbols)-len(failed)} failed={len(failed)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
