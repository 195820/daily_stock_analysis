#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v5 Stage 3：轨 A 零 LLM 四象限回放（离线只读，零生产写入）。

预注册：`docs/got/plans/GOT_V5_ENGINE_PREREGISTRATION_20261202.md` §3（冻结口径）

日集：`node6_v4_recall_r2.json` 的 `days[].date` ∩ 面板标签日 ∩ 当日
`capital.json` 有 `sector_flow_all`。

量（全部复用既有实现，禁止另写第二套解析）：
  - 板块资金 Z：`recall.t2_zscore_nominees(top_k=10000, window=20, min_obs=15)`；
    `t2_mode=="abs"` 的日按缺失处理（不进资金切分），列入 `abs_days`。
  - `ma60_pct`：`recall.ma60_bias_pct(board_cache, date)` 截面分位；高位 = ≥ 0.7（主面板）。
  - `amt_share_pct`：板块当日成交额份额（板块 amount / 当日有数据板块 amount 之和）
    在自身过去 60 个板块-日中的时序分位（min 40）；高位 = ≥ 0.8（次面板）。

四象限：高位 × (Z<0) / 高位 × (Z≥0)；低位两格仅描述。
指标：板块-日 pooled Y 命中率 = |Y ∩ 组| / |组|；4 个连续 fold 各算
Δ = hit(高位,Z≥0) − hit(高位,Z<0)（pp），单 fold 高/低格任一侧 n < 20 → fold 不足。
门禁（主面板 ma60）：Δ ≥ 5pp 且 4 fold 中 ≥3 个 Δ > 0；次面板同规则独立报告。

产物：`data/_replay/v5_stage3_quadrant.json`（默认 `--json` 路径）。
"""

from __future__ import annotations

import argparse
import json
import sys
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_full_sample_factor_panel import _load_data  # noqa: E402
from scripts.audit_node6_v4_recall import load_flow_history  # noqa: E402
from src.got.node6.recall import (  # noqa: E402
    _pct_rank,
    build_universe,
    ma60_bias_pct,
    t2_zscore_nominees,
)

PREREG_PATH = ROOT / "docs" / "got" / "plans" / "GOT_V5_ENGINE_PREREGISTRATION_20261202.md"
R2_PATH = ROOT / "data" / "_replay" / "node6_v4_recall_r2.json"
BOARD_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
DEFAULT_OUT = ROOT / "data" / "_replay" / "v5_stage3_quadrant.json"

CELLS = ("high_z_pos", "high_z_neg", "low_z_pos", "low_z_neg")


# ----------------------------------------------------------------------
# 基础工具
# ----------------------------------------------------------------------
def _as_float(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out or out in (float("inf"), float("-inf")):
        return None
    return out


def _cell_of(high: bool, z_pos: bool) -> str:
    return ("high" if high else "low") + ("_z_pos" if z_pos else "_z_neg")


def _cell_stats(rows: list[dict], panel_key: str, limit: float) -> dict[str, dict]:
    """单面板四象限：每格 n / hits / hit_rate（缺失量不计入）。"""
    acc = {cell: [0, 0] for cell in CELLS}
    for row in rows:
        value = row.get(panel_key)
        if value is None:
            continue
        cell = _cell_of(value >= limit, row["z"] >= 0.0)
        acc[cell][0] += 1
        acc[cell][1] += 1 if row["in_y"] else 0
    return {
        cell: {
            "n": n,
            "hits": hits,
            "hit_rate": round(hits / n, 4) if n else None,
        }
        for cell, (n, hits) in acc.items()
    }


def _delta_pp(cells: dict[str, dict]) -> Optional[float]:
    pos, neg = cells["high_z_pos"]["hit_rate"], cells["high_z_neg"]["hit_rate"]
    if pos is None or neg is None:
        return None
    return round((pos - neg) * 100.0, 2)


def _split_blocks(dates: list[str], n_folds: int) -> list[list[str]]:
    """连续等分（余数分给前几块），dates 已升序。"""
    total = len(dates)
    if total < n_folds:
        return [dates] if dates else []
    base, extra = divmod(total, n_folds)
    out: list[list[str]] = []
    start = 0
    for index in range(n_folds):
        size = base + (1 if index < extra else 0)
        out.append(dates[start:start + size])
        start += size
    return out


def _panel_gate(
    rows: list[dict],
    dates: list[str],
    panel_key: str,
    *,
    limit: float,
    n_folds: int,
    min_cell: int,
    gate_pp: float,
    gate_folds: int,
) -> tuple[dict[str, dict], dict]:
    """池化四象限 + 逐 fold Δ + 门禁判定。"""
    quadrants = _cell_stats(rows, panel_key, limit)
    delta_pp = _delta_pp(quadrants)

    folds: dict[str, dict] = {}
    folds_pos = 0
    folds_insufficient = 0
    for index, block in enumerate(_split_blocks(dates, n_folds), start=1):
        block_set = set(block)
        block_rows = [row for row in rows if row["date"] in block_set]
        cells = _cell_stats(block_rows, panel_key, limit)
        block_delta = _delta_pp(cells)
        n_pos = cells["high_z_pos"]["n"]
        n_neg = cells["high_z_neg"]["n"]
        insufficient = n_pos < min_cell or n_neg < min_cell
        if insufficient:
            folds_insufficient += 1
        elif block_delta is not None and block_delta > 0:
            folds_pos += 1
        folds[f"fold_{index}"] = {
            "dates": block,
            "n_dates": len(block),
            "n": len(block_rows),
            "n_high_z_pos": n_pos,
            "n_high_z_neg": n_neg,
            "hit_high_z_pos": cells["high_z_pos"]["hit_rate"],
            "hit_high_z_neg": cells["high_z_neg"]["hit_rate"],
            "delta_pp": block_delta,
            "insufficient": insufficient,
            "cells": cells,
        }

    gate = {
        "delta_pp": delta_pp,
        "folds_pos": folds_pos,
        "folds_insufficient": folds_insufficient,
        "delta_threshold_pp": float(gate_pp),
        "folds_required": int(gate_folds),
        "pass": bool(
            delta_pp is not None and delta_pp >= float(gate_pp) and folds_pos >= int(gate_folds)
        ),
    }
    return quadrants, {"folds": folds, "gate": gate}


# ----------------------------------------------------------------------
# 成交额份额时序分位
# ----------------------------------------------------------------------
def load_amt_share_series(board_cache: dict) -> dict[str, list[tuple[str, float]]]:
    """每板块升序 `[(iso, 当日成交额占比)]`；占比分母 = 当日有 amount 的板块之和。"""
    raw: dict[str, dict[str, float]] = {}
    totals: dict[str, float] = defaultdict(float)
    for raw_code, entry in (board_cache or {}).items():
        if not isinstance(entry, dict):
            continue
        dates = entry.get("dates") or []
        amounts = entry.get("amount") or []
        series: dict[str, float] = {}
        for index, iso in enumerate(dates):
            if index >= len(amounts):
                break
            amount = _as_float(amounts[index])
            if amount is None:
                continue
            key = str(iso)
            series[key] = amount
            totals[key] += amount
        if series:
            raw[str(raw_code)] = series

    out: dict[str, list[tuple[str, float]]] = {}
    for code, series in raw.items():
        pairs = [
            (iso, amount / totals[iso])
            for iso, amount in series.items()
            if totals.get(iso, 0.0) > 0.0
        ]
        pairs.sort(key=lambda item: item[0])
        out[code] = pairs
    return out


def amt_share_pct(
    series: list[tuple[str, float]],
    iso: str,
    *,
    window: int = 60,
    min_obs: int = 40,
) -> Optional[float]:
    """当日成交额份额在自身 trailing-`window` 板块-日中的时序分位（中点口径）。"""
    if not series:
        return None
    iso_dates = [item[0] for item in series]
    index = bisect_left(iso_dates, iso)
    if index >= len(iso_dates) or iso_dates[index] != iso:
        return None
    start = max(0, index - int(window) + 1)
    values = [value for _iso, value in series[start:index + 1]]
    if len(values) < int(min_obs):
        return None
    ranked = _pct_rank({str(i): value for i, value in enumerate(values)})
    return ranked[str(len(values) - 1)]


# ----------------------------------------------------------------------
# 日集与逐日样本
# ----------------------------------------------------------------------
def build_day_rows(
    iso: str,
    *,
    z_scores: dict[str, float],
    panel_rows: set[str],
    y_codes: set[str],
    ma60_pct: dict[str, float],
    amt_series: dict[str, list[tuple[str, float]]],
) -> tuple[list[dict], dict]:
    """当日可用板块-日（有 Z + 面板标签定义）；量缺失留 None 由面板各自过滤。"""
    rows: list[dict] = []
    for code in sorted(z_scores):
        if code not in panel_rows:
            continue
        rows.append({
            "date": iso,
            "code": code,
            "in_y": code in y_codes,
            "z": float(z_scores[code]),
            "ma60_pct": ma60_pct.get(code),
            "amt_share_pct": amt_share_pct(amt_series.get(code) or [], iso),
        })
    meta = {
        "date": iso,
        "n_z": len(z_scores),
        "n_labeled": len(rows),
        "n_ma60": sum(1 for row in rows if row["ma60_pct"] is not None),
        "n_amt": sum(1 for row in rows if row["amt_share_pct"] is not None),
    }
    return rows, meta


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="GOT v5 Stage 3 quadrant replay (offline)")
    parser.add_argument("--json", default=str(DEFAULT_OUT), help="输出 JSON 路径")
    parser.add_argument("--ma60-high", type=float, default=0.7, help="ma60 截面分位高位阈值")
    parser.add_argument("--amt-high", type=float, default=0.8, help="成交额份额时序分位高位阈值")
    parser.add_argument("--z-window", type=int, default=20)
    parser.add_argument("--z-min-obs", type=int, default=15)
    parser.add_argument("--amt-window", type=int, default=60)
    parser.add_argument("--amt-min-obs", type=int, default=40)
    parser.add_argument("--folds", type=int, default=4)
    parser.add_argument("--min-cell", type=int, default=20, help="单 fold 高/低格最小 n")
    parser.add_argument("--gate-pp", type=float, default=5.0)
    parser.add_argument("--gate-folds", type=int, default=3)
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    out_path = Path(args.json)

    r2 = json.loads(R2_PATH.read_text(encoding="utf-8"))
    r2_days = [str(day["date"]) for day in r2.get("days") or []]
    board_cache = json.loads(BOARD_CACHE.read_text(encoding="utf-8"))
    universe = build_universe(board_cache)
    flow_hist = load_flow_history()

    dates_raw, codes_raw, _ret, _b, _U, _x, _regime, days = _load_data()
    dates = dates_raw.astype(str)
    codes = codes_raw.astype(str)
    row_index: dict[tuple[str, str], int] = {
        (str(dates[i]), str(codes[i])): i for i in range(len(dates))
    }
    panel: dict[str, tuple[set[str], set[str]]] = {}
    for day in days:
        iso = str(day["date"])
        panel[iso] = (
            {str(codes[i]) for i in day["rows"].tolist()},
            {str(codes[i]) for i in day["y_set"]},
        )

    in_set = set(r2_days) & set(panel) & set(flow_hist)
    day_list = [d for d in r2_days if d in in_set]
    no_flow_days = [d for d in r2_days if d not in flow_hist]

    amt_series = load_amt_share_series(board_cache)

    rows_all: list[dict] = []
    per_day: list[dict] = []
    abs_days: list[str] = []
    abs_days_detail: list[dict] = []
    usable_dates: list[str] = []
    for iso in day_list:
        today_flow = flow_hist.get(iso) or {}
        history = [flow_hist[d] for d in sorted(flow_hist) if d < iso][-int(args.z_window):]
        z_scores, counters = t2_zscore_nominees(
            today_flow,
            history,
            universe,
            top_k=10000,
            window=int(args.z_window),
            min_obs=int(args.z_min_obs),
        )
        if counters.get("t2_mode") != "zscore":
            abs_days.append(iso)
            abs_days_detail.append({
                "date": iso,
                "n_history_days": counters.get("n_history_days"),
                "n_flow_codes": len(z_scores),
            })
            continue
        panel_rows, y_codes = panel.get(iso, (set(), set()))
        ma60_pct = ma60_bias_pct(board_cache, iso)
        day_rows, meta = build_day_rows(
            iso,
            z_scores=z_scores,
            panel_rows=panel_rows,
            y_codes=y_codes,
            ma60_pct=ma60_pct,
            amt_series=amt_series,
        )
        meta["ma60_high_n"] = sum(
            1 for row in day_rows
            if row["ma60_pct"] is not None and row["ma60_pct"] >= args.ma60_high
        )
        meta["amt_high_n"] = sum(
            1 for row in day_rows
            if row["amt_share_pct"] is not None and row["amt_share_pct"] >= args.amt_high
        )
        meta["n_y"] = sum(1 for row in day_rows if row["in_y"])
        per_day.append(meta)
        if day_rows:
            usable_dates.append(iso)
        rows_all.extend(day_rows)

    if not usable_dates:
        raise SystemExit("no usable days (Z-Score mode × labels) found")

    quadrants: dict[str, dict] = {}
    folds: dict[str, dict] = {}
    gates: dict[str, dict] = {}
    n_board_days: dict[str, int] = {}
    for panel_key, limit, gate_name in (
        ("ma60_pct", args.ma60_high, "ma60"),
        ("amt_share_pct", args.amt_high, "amt_share"),
    ):
        quadrants[gate_name], result = _panel_gate(
            rows_all,
            usable_dates,
            panel_key,
            limit=limit,
            n_folds=int(args.folds),
            min_cell=int(args.min_cell),
            gate_pp=args.gate_pp,
            gate_folds=args.gate_folds,
        )
        folds[gate_name] = result["folds"]
        gates[gate_name] = result["gate"]
        n_board_days[gate_name] = sum(
            1 for row in rows_all if row[panel_key] is not None
        )

    payload = {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "prereg": str(PREREG_PATH),
            "r2_source": str(R2_PATH),
            "board_cache": str(BOARD_CACHE),
            "panel_note": "Y = node2_single_ranking_dataset 当日 U5 Top30（y_set）",
        },
        "parameters": {
            "json": str(out_path),
            "ma60_high": args.ma60_high,
            "amt_high": args.amt_high,
            "z_top_k": 10000,
            "z_window": int(args.z_window),
            "z_min_obs": int(args.z_min_obs),
            "amt_window": int(args.amt_window),
            "amt_min_obs": int(args.amt_min_obs),
            "folds": int(args.folds),
            "min_cell": int(args.min_cell),
            "gate_pp": float(args.gate_pp),
            "gate_folds": int(args.gate_folds),
        },
        "n_days": len(day_list),
        "n_universe": len(universe),
        "n_usable_days": len(usable_dates),
        "usable_dates": usable_dates,
        "n_board_days": n_board_days,
        "abs_days": abs_days,
        "abs_days_detail": abs_days_detail,
        "days_no_flow": no_flow_days,
        "quadrants": quadrants,
        "folds": folds,
        "gate_ma60": gates["ma60"],
        "gate_amt_share": gates["amt_share"],
        "per_day": per_day,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"[stage3] days={len(day_list)} usable={len(usable_dates)} "
          f"abs={len(abs_days)} no_flow={len(no_flow_days)}")
    for name in ("ma60", "amt_share"):
        gate = gates[name]
        print(f"[stage3] {name}: delta_pp={gate['delta_pp']} "
              f"folds_pos={gate['folds_pos']} pass={gate['pass']}")
    print(f"[stage3] out={out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
