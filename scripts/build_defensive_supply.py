#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""构建 Node 2 v5-defensive 供数快照（Stage 1/3 影子旁路）。

输入（全部本地只读）：
- 13:30 面板 parquet（默认 `data/_replay/v7_panel.parquet`）；
- TDX 原生成分表（默认 `data/_replay/tdx_board_constituents.json`）。

`flow_metrics` 恒为 `None`：拥挤背离由 Node 6 直读 Node 3
`layer3_netflow.zscore_20d` + Node 2 `turnover_share_pct60` 判定，回放供数
不得注入盘后 `capital.json` 的资金指标。

输出：`data/defensive_supply/YYYY-MM-DD.json`，由 Node 2 `run()` 在
`GOT_DEFENSIVE_SUPPLY_DATE`（缺省今天）匹配时只读挂载到
`SectorContext.defensive_supply`；不改变 v2 任何决策。

用法：
    python scripts/build_defensive_supply.py --date 2026-11-09
    python scripts/build_defensive_supply.py --date 2026-11-09 --json-out data/defensive_supply/2026-11-09.json

纪律：零 LLM、零网络、只读；只用 `trade_date <= --date` 的行，防未来函数。
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path
from typing import Optional

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_PANEL = ROOT / "data" / "_replay" / "v7_panel.parquet"
DEFAULT_CONSTITUENTS = ROOT / "data" / "_replay" / "tdx_board_constituents.json"
DEFAULT_OUT_DIR = ROOT / "data" / "defensive_supply"
DEFAULT_INTRADAY_30M = ROOT / "data" / "_intraday_30m"
DEFAULT_SNAPSHOT_DIR = ROOT / "data" / "intraday_1330"

PANEL_COLUMNS = [
    "code", "name", "trade_date", "is_st", "limit_pct", "prev_close",
    "close_1330", "morning_amount", "turnover_1330", "float_shares",
    "turnover_full", "vol_20d", "vol_surge_ret_15d", "list_trading_days",
    "eligible", "masked",
]


def _panel_columns(path: Path) -> set[str]:
    try:
        import pyarrow.parquet as pq

        return set(pq.ParquetFile(path).schema.names)
    except Exception:  # noqa: BLE001 — 仅用于列裁剪，失败时退回空集
        return set()


def _load_panel(path: Path, as_of: str, history_days: int) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"panel 不存在: {path}")
    available = _panel_columns(path)
    columns = [c for c in PANEL_COLUMNS if not available or c in available]
    frame = pd.read_parquet(path, columns=columns or None)
    frame = frame.rename(columns={"list_trading_days": "listed_days"})
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    frame = frame.loc[frame["trade_date"] <= as_of].copy()
    if frame.empty:
        raise SystemExit(f"panel 在 {as_of} 之前无数据")
    # 只保留最近 history_days 个交易日，避免把整库读进内存。
    dates = sorted(frame["trade_date"].unique())[-int(history_days):]
    return frame.loc[frame["trade_date"].isin(dates)].reset_index(drop=True)


def build_snapshot(
    *,
    as_of: str,
    panel_path: Path = DEFAULT_PANEL,
    constituents_path: Path = DEFAULT_CONSTITUENTS,
    history_days: int = 120,
    store_dir: Path = DEFAULT_INTRADAY_30M,
    snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
):
    from src.got.node2.defensive_supply import build_supply_for_date, load_board_members

    members = load_board_members(constituents_path)
    if not members:
        raise SystemExit(f"成分表为空: {constituents_path}")
    panel = _load_panel(panel_path, as_of, history_days)
    trade_dates = set(panel["trade_date"].astype(str).str.slice(0, 10))
    if as_of not in trade_dates:
        latest = max(trade_dates) if trade_dates else "无"
        raise SystemExit(
            f"panel 无 {as_of} 当日 13:30 行（最新 {latest}）："
            "请等当日 13:30 面板生成后重跑，禁止用旧面板冒充当日供数"
        )
    amount_history = None
    amount_history_meta = None
    try:
        from src.got.node2.amount_history import build_1330_amount_history

        history, meta = build_1330_amount_history(
            as_of,
            store_dir=Path(store_dir),
            snapshot_dir=Path(snapshot_dir),
            bootstrap_panel=panel_path,
        )
    except Exception:  # noqa: BLE001 - optional history; fallback basis applies
        history, meta = {}, None
    if history:
        amount_history = history
        amount_history_meta = meta
    supply = build_supply_for_date(
        panel,
        members,
        as_of,
        history_days=history_days,
        flow_metrics=None,
        amount_1330_history=amount_history,
    )
    if amount_history_meta is not None:
        supply.meta["amount_1330_history_meta"] = amount_history_meta
    if not supply.stocks:
        raise SystemExit(
            f"{as_of} 供数 stocks=0：panel 行存在但卫生快照为空，拒绝写盘"
        )
    supply.meta["input_panel"] = str(panel_path)
    supply.meta["input_constituents"] = str(constituents_path)
    supply.meta["flow_metrics_source"] = None
    return supply


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="构建 Node 2 v5-defensive 供数快照")
    parser.add_argument("--date", default=date.today().isoformat(), help="快照交易日 YYYY-MM-DD")
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL, help="13:30 面板 parquet")
    parser.add_argument("--constituents", type=Path, default=DEFAULT_CONSTITUENTS, help="TDX 成分表 JSON")
    parser.add_argument("--history-days", type=int, default=120, help="回看交易日数（默认 120）")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="快照输出目录")
    parser.add_argument("--json-out", type=Path, default=None, help="直接指定输出 JSON 文件")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    as_of = str(args.date)[:10]
    supply = build_snapshot(
        as_of=as_of,
        panel_path=args.panel,
        constituents_path=args.constituents,
        history_days=args.history_days,
    )
    from src.got.node2.defensive_supply import save_supply_snapshot

    target = args.json_out or args.out_dir
    path = save_supply_snapshot(supply, target)
    tiers = supply.meta.get("tier_counts", {})
    print(
        f"[defensive_supply] {as_of} → {path} | stocks={len(supply.stocks)} "
        f"sectors={len(supply.sectors)} tiers={tiers} "
        f"ice_point={supply.macro.get('ice_point')} "
        f"amount_pct60_basis={supply.macro.get('amount_pct60_basis')}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
