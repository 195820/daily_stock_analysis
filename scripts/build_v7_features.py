#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""构建 GOT v7 13:30 面板并原子写入 Parquet（离线研究专用）。

只读取 ``data/_replay`` / ``data/_intraday_30m`` 固定资产，唯一写入是
``--out`` 指定的 Parquet（默认 ``data/_replay/v7_panel.parquet``）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Sequence

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.v7.data import (  # noqa: E402 - 脚本直跑需先补 sys.path
    DEFAULT_ANALYSIS_START,
    DEFAULT_DAILY_CACHE,
    DEFAULT_HORIZONS,
    DEFAULT_INDUSTRY_DIR,
    DEFAULT_PANEL_END,
    DEFAULT_STORE_DIR,
    DEFAULT_XDXR_CACHE,
    build_panel,
)

__all__ = ["main", "parse_horizons", "write_panel_atomic"]


def parse_horizons(text: str) -> tuple[int, ...]:
    values = [int(item) for item in str(text).replace(" ", "").split(",") if item]
    if not values:
        raise argparse.ArgumentTypeError(" horizons 不能为空")
    return tuple(values)


def write_panel_atomic(panel: pd.DataFrame, path: Path) -> None:
    """临时文件 + ``os.replace``，读端不会看到半成品。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{path.stem}.", suffix=".parquet.tmp", dir=path.parent
    )
    os.close(descriptor)
    temp_path = Path(temp_name)
    try:
        panel.to_parquet(temp_path, index=False, engine="pyarrow")
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build the GOT v7 13:30 intraday panel (offline only)."
    )
    parser.add_argument("--store-dir", default=DEFAULT_STORE_DIR)
    parser.add_argument("--daily-cache", default=DEFAULT_DAILY_CACHE)
    parser.add_argument("--xdxr-cache", default=DEFAULT_XDXR_CACHE)
    parser.add_argument("--industry-dir", default=DEFAULT_INDUSTRY_DIR)
    parser.add_argument("--analysis-start", default=DEFAULT_ANALYSIS_START)
    parser.add_argument("--panel-end", default=DEFAULT_PANEL_END)
    parser.add_argument(
        "--horizons",
        default=",".join(str(value) for value in DEFAULT_HORIZONS),
        type=parse_horizons,
    )
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--out", default="data/_replay/v7_panel.parquet")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    horizons = (
        args.horizons
        if isinstance(args.horizons, tuple)
        else parse_horizons(str(args.horizons))
    )
    panel, meta = build_panel(
        store_dir=args.store_dir,
        daily_cache=args.daily_cache,
        xdxr_cache=args.xdxr_cache,
        industry_dir=args.industry_dir,
        analysis_start=args.analysis_start,
        panel_end=args.panel_end,
        horizons=horizons,
        limit=args.limit,
    )
    out = Path(args.out)
    write_panel_atomic(panel, out)

    print(f"[v7] rows={len(panel)} codes={panel['code'].nunique()} dates={panel['trade_date'].nunique()}")
    print(f"[v7] eligible_rows={int(panel['eligible'].sum())} -> {out}")
    print("[v7] entry_source_counts=", json.dumps(meta["entry_source_counts"], ensure_ascii=False))
    print("[v7] feature_coverage:")
    for name, value in meta["feature_coverage"].items():
        print(f"  {name:26s} {value:7.2%}")
    print("[v7] meta=", json.dumps(meta, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
