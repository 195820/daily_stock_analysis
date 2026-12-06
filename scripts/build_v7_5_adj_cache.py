#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""从日线缓存一次性生成 v7.5 PIT 复权因子长表（离线，零网络）。

输入：``data/_replay/stock_ohlcv_cache_all_2024_2026.json`` 中每只股票的
``adj_factor`` 列表。输出：``data/_replay/v7_5_adj_factor.parquet``，
列 ``code, trade_date, adj_factor``。

复权因子只来自公司行为，不使用任何 13:30 之后的盘中价格，因此可作为
模块三 13:30 qfq VWAP 的无泄漏输入。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_SOURCE = "data/_replay/stock_ohlcv_cache_all_2024_2026.json"
DEFAULT_OUT = "data/_replay/v7_5_adj_factor.parquet"


def build_factor_table(source: Path) -> pd.DataFrame:
    payload = json.loads(source.read_text(encoding="utf-8"))
    symbols = payload.get("symbols") or {}
    rows: list[tuple[str, str, float]] = []
    for code, symbol in symbols.items():
        if not isinstance(symbol, dict):
            continue
        for item in symbol.get("adj_factor") or []:
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                continue
            day, factor = item[0], item[1]
            try:
                value = float(factor)
            except (TypeError, ValueError):
                continue
            if value > 0.0:
                rows.append((str(code), str(day)[:10], value))
    return pd.DataFrame(rows, columns=["code", "trade_date", "adj_factor"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build v7.5 PIT adj-factor cache.")
    parser.add_argument("--source", default=DEFAULT_SOURCE)
    parser.add_argument("--out", default=DEFAULT_OUT)
    args = parser.parse_args(argv)

    source = Path(args.source)
    out = Path(args.out)
    table = build_factor_table(source)
    if table.empty:
        raise SystemExit("no adj_factor rows found")
    table = table.drop_duplicates(["code", "trade_date"], keep="last")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    table.to_parquet(tmp, index=False, engine="pyarrow")
    os.replace(tmp, out)
    print(
        f"[v7.5] adj rows={len(table)} codes={table['code'].nunique()} "
        f"dates={table['trade_date'].nunique()} -> {out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
