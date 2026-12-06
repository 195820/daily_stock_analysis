#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""补齐全成分股行情: strict TDX→EM 映射板块的成分股日线(只读研究缓存)。

数据源: Tushare Pro 按 trade_date 批量拉取
- `daily` → raw OHLCV(未复权, 用于成交/涨跌停/停牌)
- `adj_factor` → qfq close = close × adj_factor / 最新 adj_factor
输出:
- data/_replay/stock_ohlcv_cache_strict.json
  {symbol: {name, raw:[[date,o,h,l,c,vol],...], qfq_close:[[date,qfq],...], ...}}

不覆盖原 stock_ohlcv_cache.json, 不写生产。
用法:
python scripts/build_strict_constituent_ohlcv.py --start 20260101 --end 20261105
python scripts/build_strict_constituent_ohlcv.py --start 20261101 --end 20261105 --dry-run
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import scripts.audit_node2_board_stock_dilution as l2  # noqa: E402

BOARD_CACHE = l2.BOARD_CACHE
OUT = ROOT / "data" / "_replay" / "stock_ohlcv_cache_strict.json"


def _load_board_dates(start: str, end: str) -> list[str]:
    payload = l2._load_json(BOARD_CACHE)
    dates = sorted(
        {
            d
            for v in payload.values()
            for d in (v.get("dates") or [])
            if start <= d <= end
        }
    )
    return dates


def _strict_codes() -> tuple[set[str], dict[str, str], int]:
    payload = l2._load_json(BOARD_CACHE)
    em = l2.load_em_boards()
    aliases = l2.load_aliases()
    em_names = sorted(em)
    codes: set[str] = set()
    names: dict[str, str] = {}
    n_boards = 0
    for entry in payload.values():
        name = l2.clean_board_name(entry.get("name", ""))
        m = l2.match_board(name, em, em_names, aliases)
        if not m.get("usable"):
            continue
        n_boards += 1
        for code in m.get("codes") or []:
            codes.add(code)
            if code not in names:
                names[code] = (m.get("names") or {}).get(code, "")
    return codes, names, n_boards


def _call(fetcher, api: str, date: str, fields: str):
    return fetcher._call_api_with_rate_limit(
        api, trade_date=date, fields=fields
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="补齐 strict 成分股日线(Tushare 批量)")
    parser.add_argument("--start", default="20260101")
    parser.add_argument("--end", default="20261105")
    parser.add_argument("--json", default=str(OUT))
    parser.add_argument("--rate-limit", type=int, default=80)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max-dates", type=int, default=0)
    args = parser.parse_args(argv)

    start = datetime.strptime(args.start, "%Y%m%d").date().isoformat()
    end = datetime.strptime(args.end, "%Y%m%d").date().isoformat()
    dates = _load_board_dates(start, end)
    if args.max_dates:
        dates = dates[: args.max_dates]
    codes, names, n_boards = _strict_codes()
    print(
        f"strict_boards={n_boards} strict_codes={len(codes)} dates={len(dates)} "
        f"window={start}~{end}"
    )
    if args.dry_run:
        print("dry-run: no fetch")
        return 0

    from data_provider.tushare_fetcher import TushareFetcher

    fetcher = TushareFetcher(rate_limit_per_minute=args.rate_limit)
    if not fetcher.is_available():
        raise SystemExit("Tushare 不可用：检查 TUSHARE_TOKEN")

    raw_by_code: dict[str, list[list]] = defaultdict(list)
    adj_by_code: dict[str, dict[str, float]] = defaultdict(dict)
    failed_dates: list[dict] = []
    n_daily_rows = 0
    n_adj_rows = 0
    for i, iso in enumerate(dates, 1):
        ts_date = iso.replace("-", "")
        try:
            df = _call(
                fetcher,
                "daily",
                ts_date,
                "ts_code,trade_date,open,high,low,close,vol",
            )
            if df is not None and not df.empty:
                n_daily_rows += len(df)
                for row in df.itertuples(index=False):
                    code = str(getattr(row, "ts_code", "")).split(".")[0]
                    if code not in codes:
                        continue
                    try:
                        o = float(row.open)
                        h = float(row.high)
                        l = float(row.low)
                        c = float(row.close)
                        vol = float(row.vol)
                    except (TypeError, ValueError):
                        continue
                    raw_by_code[code].append([iso, o, h, l, c, vol])
            else:
                failed_dates.append({"date": iso, "api": "daily", "error": "empty"})
        except Exception as exc:  # noqa: BLE001
            failed_dates.append({"date": iso, "api": "daily", "error": f"{type(exc).__name__}:{exc}"})
        try:
            adf = _call(
                fetcher,
                "adj_factor",
                ts_date,
                "ts_code,trade_date,adj_factor",
            )
            if adf is not None and not adf.empty:
                n_adj_rows += len(adf)
                for row in adf.itertuples(index=False):
                    code = str(getattr(row, "ts_code", "")).split(".")[0]
                    if code not in codes:
                        continue
                    try:
                        adj_by_code[code][iso] = float(row.adj_factor)
                    except (TypeError, ValueError):
                        continue
            else:
                failed_dates.append({"date": iso, "api": "adj_factor", "error": "empty"})
        except Exception as exc:  # noqa: BLE001
            failed_dates.append({"date": iso, "api": "adj_factor", "error": f"{type(exc).__name__}:{exc}"})
        if i % 10 == 0 or i == len(dates):
            print(
                f"[{i}/{len(dates)}] {iso} raw_codes={len(raw_by_code)} "
                f"adj_codes={len(adj_by_code)} failed={len(failed_dates)}"
            )

    symbols: dict[str, dict] = {}
    codes_with_raw = 0
    codes_with_qfq = 0
    for code in sorted(codes):
        raw = sorted(raw_by_code.get(code) or [], key=lambda r: r[0])
        if not raw:
            continue
        codes_with_raw += 1
        adj = adj_by_code.get(code) or {}
        qfq: list[list] = []
        if adj:
            latest_date = max(adj)
            latest_adj = adj[latest_date]
            if latest_adj:
                for row in raw:
                    d, o, h, l, c, vol = row
                    a = adj.get(d)
                    if a is None:
                        continue
                    qfq.append([d, round(c * a / latest_adj, 6)])
        if qfq:
            codes_with_qfq += 1
        symbols[code] = {
            "name": names.get(code, ""),
            "raw": raw,
            "qfq_close": qfq,
            "raw_source": "TusharePro.daily",
            "qfq_source": "TusharePro.adj_factor",
            "errors": [] if qfq else ["qfq_empty"],
        }

    payload = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "start": start,
            "end": end,
            "raw_source": "TusharePro.daily(未复权)",
            "qfq_source": "TusharePro.adj_factor(前复权close)",
            "adjust_policy": "raw=成交/涨跌停；qfq=close×adj_factor/最新adj_factor",
            "strict_boards": n_boards,
            "strict_codes": len(codes),
            "symbols": len(symbols),
            "codes_with_raw": codes_with_raw,
            "codes_with_qfq": codes_with_qfq,
            "dates_requested": len(dates),
            "daily_rows": n_daily_rows,
            "adj_rows": n_adj_rows,
            "failed_dates": failed_dates,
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
        f"wrote {out} {out.stat().st_size/1024/1024:.1f} MB "
        f"symbols={len(symbols)} raw={codes_with_raw} qfq={codes_with_qfq} "
        f"failed_dates={len(failed_dates)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
