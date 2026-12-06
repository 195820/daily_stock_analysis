#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""冻结 Y_high=top30_U(N=5) 后, S(无暴涨) / T(可交易) 的增量单测(只读, 不切生产)。

- Y_high: 每日 U5 前 30 (U5=(T+1→T+5 收益-000905同窗)/(20d波动√5))
- S: 板块 T+1..T+5 无单日 close-to-close >=4% 暴涨
- T: 真实成分股 basket, T+1 raw open 复权 + 20bp 滑点, T+5 qfq close; 剔除一字涨停/跌停/停牌
- 分别测 baseline, +S, +T, +S+T; 不叠加模型/因子。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import scripts.audit_node2_board_stock_dilution as l2  # noqa: E402
import scripts.audit_node2_gap_cap_real_fill as real  # noqa: E402
import scripts.audit_node2_sector_entry_proxy as proxy  # noqa: E402
from scripts.audit_node2_single_ranking_lane import (  # noqa: E402
    BOARD_CACHE,
    DATASET_CACHE,
    INDEX_CACHE,
    _bench_fwd,
    _bench_maps,
    _vol20,
)
from scripts.backtest_node2_v2 import _load_json  # noqa: E402
from scripts.phase5_extended_audit import _board_indices  # noqa: E402

STOCK_CACHE = ROOT / "data" / "_replay" / "stock_ohlcv_cache_strict_raw.json"
SLIP = 0.002
COST = 0.002
K = 30


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    return f"{v:.2f}" if isinstance(v, float) else str(v)


def _burst(entry: dict, j: int, n: int = 5) -> bool:
    closes = entry["close"]
    for k in range(j + 1, min(j + n, len(closes) - 1) + 1):
        a, b = closes[k - 1], closes[k]
        if a and b and b / a - 1.0 >= 0.04:
            return True
    return False


def _metrics(rows: list[dict], payload: dict, label: str) -> dict:
    if not rows:
        return {"layer": label, "n": 0}
    net_ex = [r["excess"] - COST for r in rows]
    proxy.PAYLOAD = payload
    dd = proxy._max_dd(payload, rows) or {}
    return {
        "layer": label,
        "n": len(rows),
        "days": len({r["date"] for r in rows}),
        "ret_pct": round(mean(r["ret"] for r in rows) * 100.0, 3),
        "net_ex_pct": round(mean(net_ex) * 100.0, 3),
        "u_pct": round(mean(r["U"] for r in rows) * 100.0, 3),
        "abs8_pct": round(mean(1.0 if r["abs8"] else 0.0 for r in rows) * 100.0, 2),
        "quiet8_pct": round(mean(1.0 if r["quiet8"] else 0.0 for r in rows) * 100.0, 2),
        "max_dd_pct": dd.get("max_dd_pct"),
        "t_basket_pct": round(mean(r["t_basket"] for r in rows if r.get("t_basket") is not None) * 100.0, 3)
        if any(r.get("t_basket") is not None for r in rows) else None,
        "t_board_pct": round(mean(r["t_board"] for r in rows if r.get("t_board") is not None) * 100.0, 3)
        if any(r.get("t_board") is not None for r in rows) else None,
        "t_cost_pct": round(mean(r["t_basket"] - r["t_board"] for r in rows if r.get("t_basket") is not None and r.get("t_board") is not None) * 100.0, 3)
        if any(r.get("t_basket") is not None for r in rows) else None,
        "t_pass_pct": round(mean(1.0 if r.get("t_pass") else 0.0 for r in rows) * 100.0, 2),
        "removed_net_ex_pct": round(mean(net_ex) * 100.0, 3),
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Y_high + S/T incremental test")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_steady_tradability_increment.json"))
    parser.add_argument("--stock-cache", default=str(STOCK_CACHE))
    args = parser.parse_args(argv)
    stock_cache = Path(args.stock_cache)

    z = np.load(DATASET_CACHE, allow_pickle=False)
    dates = z["dates"].astype(str)
    codes = z["codes"].astype(str)
    ret5 = z["ret5"].astype(float)
    abs5 = z["abs5"].astype(bool)
    quiet5 = z["quiet5"].astype(bool)
    payload = _load_json(BOARD_CACHE)
    index_payload = _load_json(INDEX_CACHE)
    indices = _board_indices(payload)
    bench = _bench_maps(index_payload)

    vol20 = np.full(len(ret5), np.nan, dtype=float)
    for i, (c, d) in enumerate(zip(codes, dates)):
        vol20[i] = _vol20(payload, indices, c, d) or np.nan
    b = np.full(len(ret5), np.nan, dtype=float)
    for i, (c, d) in enumerate(zip(codes, dates)):
        j = indices[c].get(d)
        if j is None or j + 5 >= len(payload[c]["dates"]):
            continue
        b[i] = _bench_fwd(bench, "000905.SH", payload[c]["dates"][j + 1], payload[c]["dates"][j + 5])
    excess = ret5 - b
    U = excess / (vol20 * np.sqrt(5.0))

    selected: list[dict] = []
    for d in set(dates.tolist()):
        rows = np.flatnonzero(dates == d)
        vals = U[rows]
        ok = np.isfinite(vals)
        if ok.sum() < K:
            continue
        order = np.argsort(-vals[ok])[:K]
        for pos in rows[ok][order]:
            c = codes[pos]
            j = indices[c][dates[pos]]
            sel = {
                "code": c,
                "date": dates[pos],
                "j": j,
                "ret": ret5[pos],
                "excess": excess[pos],
                "U": U[pos],
                "abs8": bool(abs5[pos]),
                "quiet8": bool(quiet5[pos]),
                "entry_date": payload[c]["dates"][j + 1],
                "exit_date": payload[c]["dates"][j + 5],
                "burst": _burst(payload[c], j),
                "gross": payload[c]["close"][j + 5] / payload[c]["open"][j + 1] - 1.0,
            }
            sel["net"] = sel["gross"] - COST
            selected.append(sel)

    l2.STOCK_CACHE = stock_cache
    stock_payload = l2._load_json(l2.STOCK_CACHE)
    stock_symbols = stock_payload.get("symbols") or {}
    stock_meta = stock_payload.get("meta") or {}
    stock_data, _ = l2.load_stock_data()
    em = l2.load_em_boards()
    aliases = l2.load_aliases()
    mapping = l2.mapping_coverage(payload, stock_symbols, em, aliases, stock_meta.get("start"), stock_meta.get("end"))
    mapping_by_code = {x["code"]: x for x in mapping["boards"] if x.get("usable") and x.get("codes")}

    status = Counter()
    for r in selected:
        m = mapping_by_code.get(r["code"])
        r["t_pass"] = False
        r["t_basket"] = None
        r["t_board"] = None
        if m is None:
            status["no_mapping"] += 1
            continue
        vals = []
        for sc in m["codes"]:
            stock = stock_data.get(sc)
            if stock is None:
                status["no_stock_cache"] += 1
                continue
            st = "ST" in (m.get("names") or {}).get(sc, "").upper()
            s, res = real._stock_fill(stock, sc, r["entry_date"], r["exit_date"], st, SLIP)
            status[s] += 1
            if res is not None:
                vals.append(res["net"])
        if vals:
            r["t_pass"] = True
            r["t_basket"] = float(mean(vals))
            r["t_board"] = r["gross"] - real.FEE - 2.0 * SLIP
        else:
            status["no_basket"] += 1

    base = selected
    s_pass = [r for r in selected if not r["burst"]]
    t_pass = [r for r in selected if r["t_pass"]]
    st_pass = [r for r in selected if (not r["burst"]) and r["t_pass"]]
    removed_s = [r for r in selected if r["burst"]]
    removed_t = [r for r in selected if not r["t_pass"]]

    rows = [
        _metrics(base, payload, "Y_high"),
        _metrics(s_pass, payload, "Y_high + S"),
        _metrics(t_pass, payload, "Y_high + T"),
        _metrics(st_pass, payload, "Y_high + S + T"),
    ]
    print("\n=== Y_high=top30_U, S/T incremental (N=5) ===")
    print(
        f"{'layer':16s} {'n':>6s} {'days':>5s} {'ret%':>7s} {'net_ex%':>8s} {'U%':>7s} "
        f"{'abs8%':>7s} {'q8%':>6s} {'maxDD%':>7s} {'T_basket%':>9s} {'T_cost%':>8s} {'T_pass%':>8s}"
    )
    for r in rows:
        print(
            f"{r['layer']:16s} {r['n']:6d} {r.get('days', 0):5d} {_fmt(r.get('ret_pct')):>7s} "
            f"{_fmt(r.get('net_ex_pct')):>8s} {_fmt(r.get('u_pct')):>7s} {_fmt(r.get('abs8_pct')):>7s} "
            f"{_fmt(r.get('quiet8_pct')):>6s} {_fmt(r.get('max_dd_pct')):>7s} "
            f"{_fmt(r.get('t_basket_pct')):>9s} {_fmt(r.get('t_cost_pct')):>8s} "
            f"{_fmt(r.get('t_pass_pct')):>8s}"
        )
    print("\nS removed", len(removed_s), "net_ex", round(mean([x["excess"] - COST for x in removed_s]) * 100.0, 3) if removed_s else None)
    print("T blocked", len(removed_t), "status", dict(status))
    print("S retention", round(len(s_pass) / len(base) * 100.0, 2), "T retention", round(len(t_pass) / len(base) * 100.0, 2))

    out = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "dataset_cache": str(DATASET_CACHE),
            "stock_cache": str(stock_cache),
            "Y": "top30_U_N5",
            "cost": COST,
            "slip": SLIP,
            "K": K,
        },
        "rows": rows,
        "status": dict(status),
        "s_removed_n": len(removed_s),
        "t_blocked_n": len(removed_t),
        "s_retention_pct": round(len(s_pass) / len(base) * 100.0, 2) if base else None,
        "t_retention_pct": round(len(t_pass) / len(base) * 100.0, 2) if base else None,
    }
    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\njson -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
