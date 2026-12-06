#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""S∩T 联合 gate + 因子面板(重叠窗口, 只读, 不切生产)。

Y_high = top30 U5; S = up_day_ratio>=0.8; T = stock T_score>=0.4/0.5(20日均额>=1亿)。
先报 Y / Y&S / Y&T / Y&S&T 的留存/净超额/OOS/回撤; 再在同一重叠窗口跑因子面板。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import scripts.audit_node2_board_stock_dilution as l2  # noqa: E402
from scripts.audit_node2_single_ranking_lane import (  # noqa: E402
    BOARD_CACHE,
    DATASET_CACHE,
    INDEX_CACHE,
    OOS_START,
    _bench_fwd,
    _bench_maps,
    _board_indices,
    _vol20,
)
from scripts.audit_node2_s_t_gates import _board_metrics  # noqa: E402
from scripts.audit_node2_stock_t_score import _stock_t_score  # noqa: E402
from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

COST = 0.002
N = 5
K = 30
AMOUNT = 1e8
FACTORS = (
    "c_ma60_bias", "c_mom10", "c_mom60", "b_ma20_slope", "b_ma_order",
    "b_ad_confirm", "a_ad_slope_20", "b_launch_composite_score",
    "d_bollinger_score", "d_macd_score", "e_market_rs_20",
)


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    return f"{v:.2f}" if isinstance(v, float) else str(v)


def _mean_pct(vals: list[float]) -> Optional[float]:
    vals = [v for v in vals if v is not None and np.isfinite(v)]
    return round(float(mean(vals)) * 100.0, 3) if vals else None


def _gate_metrics(rows: list[dict], mask: np.ndarray) -> dict:
    kept = [r for r, m in zip(rows, mask) if m]
    dropped = [r for r, m in zip(rows, mask) if not m]
    def oos(rs: list[dict]) -> Optional[float]:
        vals = [r["excess"] - COST for r in rs if r["date"] >= OOS_START and np.isfinite(r["excess"])]
        return round(float(mean(vals)) * 100.0, 3) if vals else None
    def dd(rs: list[dict]) -> Optional[float]:
        vals = [r["max_dd"] for r in rs if r["max_dd"] is not None]
        return round(float(mean(vals)) * 100.0, 2) if vals else None
    return {
        "n": len(kept),
        "retention": round(len(kept) / len(rows), 3) if rows else None,
        "kept_excess": _mean_pct([r["excess"] for r in kept]),
        "dropped_excess": _mean_pct([r["excess"] for r in dropped]),
        "kept_oos": oos(kept),
        "dropped_oos": oos(dropped),
        "kept_dd": dd(kept),
        "dropped_dd": dd(dropped),
        "kept_gap": _mean_pct([r["gap_t1"] for r in kept]),
        "dropped_gap": _mean_pct([r["gap_t1"] for r in dropped]),
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="S/T joint gate + factor panel")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_s_t_joint_factor.json"))
    parser.add_argument("--stock-cache", default=str(ROOT / "data" / "_replay" / "stock_ohlcv_cache_strict_raw.json"))
    parser.add_argument("--t-threshold", type=float, default=0.4)
    args = parser.parse_args(argv)

    z = np.load(DATASET_CACHE, allow_pickle=False)
    dates = z["dates"].astype(str)
    codes = z["codes"].astype(str)
    ret = z["ret5"].astype(float)
    x = z["x"].astype(float)
    payload = _load_json(BOARD_CACHE)
    index_payload = _load_json(INDEX_CACHE)
    indices = _board_indices(payload)
    bench = _bench_maps(index_payload)
    vol = np.array([_vol20(payload, indices, c, d) or np.nan for c, d in zip(codes, dates)], dtype=float)
    b = np.full(len(ret), np.nan, dtype=float)
    for i, (c, d) in enumerate(zip(codes, dates)):
        j = indices[c].get(d) if c in indices else None
        if j is None:
            continue
        ds = payload[c].get("dates") or []
        if j + N >= len(ds):
            continue
        v = _bench_fwd(bench, "000905.SH", ds[j + 1], ds[j + N])
        if v is not None:
            b[i] = v
    excess = ret - b
    U = excess / (vol * np.sqrt(N))

    top30 = np.zeros(len(U), dtype=bool)
    for d in set(dates.tolist()):
        rows = np.flatnonzero(dates == d)
        vals = U[rows]
        ok = np.isfinite(vals)
        if ok.sum() < K:
            continue
        order = np.argsort(-vals[ok])[:K]
        top30[rows[ok][order]] = True

    l2.STOCK_CACHE = Path(args.stock_cache)
    stock_data, stock_meta = l2.load_stock_data()
    start, end = stock_meta.get("start"), stock_meta.get("end")
    em = l2.load_em_boards()
    aliases = l2.load_aliases()
    mapping = l2.mapping_coverage(payload, {c: {} for c in stock_data}, em, aliases, start, end)
    mapping_by_code = {
        m["code"]: m for m in mapping["boards"] if m.get("usable") and m.get("codes")
    }

    rows = []
    for i, (c, d) in enumerate(zip(codes, dates)):
        if not top30[i] or not (start <= d <= end):
            continue
        m = mapping_by_code.get(c)
        if not m:
            continue
        j = indices[c].get(d)
        if j is None:
            continue
        ds = payload[c].get("dates") or []
        if j + N >= len(ds):
            continue
        bm = _board_metrics(payload, indices, c, d) or {}
        t = _stock_t_score(m["codes"], m.get("names") or {}, stock_data, d, ds[j + 1], AMOUNT)
        rows.append({
            "code": c, "date": d, "ret": ret[i], "excess": excess[i], "U": U[i],
            "gap_t1": bm.get("gap_t1"), "max_dd": bm.get("max_dd"),
            "up_day_ratio": bm.get("up_day_ratio"),
            "t_score": t["t_all"], "t_cov": t["t_cov"],
        })

    y = np.ones(len(rows), dtype=bool)
    s = np.array([(r["up_day_ratio"] or 0) >= 0.8 for r in rows], dtype=bool)
    t = np.array([(r["t_score"] or 0) >= args.t_threshold for r in rows], dtype=bool)
    gates = {
        "Y_high": y,
        "Y&S_up0.8": y & s,
        "Y&T_score0.4": y & t,
        "Y&S&T": y & s & t,
    }
    print(f"overlap rows={len(rows)} dates={len(set(r['date'] for r in rows))} "
          f"T_score>={args.t_threshold} amount>=1亿")
    print(f"{'gate':16s} {'n':>4s} {'ret%':>6s} {'kept_ex':>8s} {'drop_ex':>8s} "
          f"{'kept_oos':>8s} {'drop_oos':>8s} {'kept_dd':>8s} {'drop_dd':>8s}")
    gate_metrics = {}
    for name, mask in gates.items():
        m = _gate_metrics(rows, mask)
        gate_metrics[name] = m
        print(
            f"{name:16s} {m['n']:4d} {_fmt(m['retention']):>6s} {_fmt(m['kept_excess']):>8s} "
            f"{_fmt(m['dropped_excess']):>8s} {_fmt(m['kept_oos']):>8s} {_fmt(m['dropped_oos']):>8s} "
            f"{_fmt(m['kept_dd']):>8s} {_fmt(m['dropped_dd']):>8s}"
        )

    # factor panel on overlap: top30 by each factor, Y_high precision/recall, then S/T gate
    x = np.nan_to_num(x, nan=0.5)
    panel = []
    for key in FACTORS:
        if key not in WEIGHTED_KEYS:
            continue
        idx = WEIGHTED_KEYS.index(key)
        score = x[:, idx]
        prec = []
        rec = []
        kept_rows = []
        for d in set(dates.tolist()):
            day_rows = np.flatnonzero(dates == d)
            y_rows = [i for i in day_rows if top30[i] and start <= dates[i] <= end]
            if len(y_rows) < 5:
                continue
            # rank all boards that day by factor; top30
            all_rows = day_rows
            order = all_rows[np.argsort(-score[all_rows])[:K]]
            hit = [i for i in order if i in set(y_rows)]
            prec.append(len(hit) / max(1, len(order)))
            rec.append(len(hit) / max(1, len(y_rows)))
            for i in hit:
                if i in {r_i for r_i, r in enumerate(rows) if r["date"] == dates[i] and r["code"] == codes[i]}:
                    # find row by date/code
                    pass
            # final gate on hit rows
            for i in hit:
                for r in rows:
                    if r["date"] == dates[i] and r["code"] == codes[i]:
                        if (r["up_day_ratio"] or 0) >= 0.8 and (r["t_score"] or 0) >= args.t_threshold:
                            kept_rows.append(r)
                        break
        panel.append({
            "factor": key,
            "precision_at_30": round(mean(prec) * 100.0, 2) if prec else None,
            "recall_at_30": round(mean(rec) * 100.0, 2) if rec else None,
            "final_n": len(kept_rows),
            "final_excess": _mean_pct([r["excess"] for r in kept_rows]),
            "final_oos": _mean_pct([r["excess"] - COST for r in kept_rows if r["date"] >= OOS_START]),
            "final_dd": _mean_pct([r["max_dd"] for r in kept_rows]),
        })

    print("\n=== Factor panel (overlap, top30, final S&T gate) ===")
    print(f"{'factor':26s} {'prec30%':>8s} {'rec30%':>8s} {'final_n':>8s} {'final_ex':>8s} {'final_oos':>9s} {'final_dd':>8s}")
    for p in panel:
        print(
            f"{p['factor']:26s} {_fmt(p['precision_at_30']):>8s} {_fmt(p['recall_at_30']):>8s} "
            f"{p['final_n']:8d} {_fmt(p['final_excess']):>8s} {_fmt(p['final_oos']):>9s} "
            f"{_fmt(p['final_dd']):>8s}"
        )
    print("random precision@30 ~", round(100 * K / len(set(codes)), 2), "% (全板块口径)")

    out = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "stock_cache": str(args.stock_cache),
            "stock_window": {"start": start, "end": end},
            "cost": COST,
            "t_threshold": args.t_threshold,
            "amount": AMOUNT,
            "n_rows": len(rows),
        },
        "gates": gate_metrics,
        "factor_panel": panel,
        "status": "not_production",
    }
    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\njson -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
