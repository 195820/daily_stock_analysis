#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Y_high 之上的 S(稳健) / T(可执行) 板块层诊断(无因子, 不切生产)。

Y_high = 每日 top30 U5(风险调整超额); S/T 只做 gate, 不写回 Y。
S: 5 日内最大单日涨幅、5 日内最大回撤、收阳天数比例。
T: 板块日成交额分位、T 日极端普涨拥挤、T+1 跳空、持有期极端普跌拥挤。

输出: S/T 指标分布、候选阈值、样本留存率、被踢/保留组的净超额/OOS/回撤。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean, median
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_single_ranking_lane import (  # noqa: E402
    BOARD_CACHE,
    DATASET_CACHE,
    INDEX_CACHE,
    OOS_START,
    _bench_maps,
    _board_indices,
    _vol20,
)
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

COST = 0.002
N = 5
K = 30


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    return f"{v:.2f}" if isinstance(v, float) else str(v)


def _pct(vals: list[float], q: float) -> Optional[float]:
    if not vals:
        return None
    return float(np.percentile(vals, q))


def _board_metrics(payload: dict, indices: dict, code: str, date: str) -> Optional[dict]:
    j = indices[code].get(date)
    if j is None:
        return None
    dates = payload[code].get("dates") or []
    if j + N >= len(dates) or j < 2:
        return None
    o, h, l, c = payload[code]["open"], payload[code]["high"], payload[code]["low"], payload[code]["close"]
    amt = payload[code]["amount"]
    up, down = payload[code]["up_count"], payload[code]["down_count"]
    if any(o[k] is None or c[k] is None for k in range(j, j + N + 1)):
        return None
    ret_t = c[j] / c[j - 1] - 1.0 if c[j - 1] else None
    gap = o[j + 1] / c[j] - 1.0 if c[j] else None
    denom = (up[j] or 0) + (down[j] or 0)
    up_ratio_t = (up[j] or 0) / denom if denom > 0 else None
    gains = []
    dds = []
    up_days = 0
    peak = None
    down_ratios = []
    drops = []
    for k in range(j + 1, j + N + 1):
        if c[k - 1] and c[k]:
            gains.append(c[k] / c[k - 1] - 1.0)
            peak = c[k] if peak is None else max(peak, c[k])
            dds.append(c[k] / peak - 1.0)
        if o[k] is not None and c[k] is not None and c[k] > o[k]:
            up_days += 1
        dd = (up[k] or 0) + (down[k] or 0)
        if dd > 0:
            down_ratios.append((down[k] or 0) / dd)
        if c[k - 1] and c[k]:
            drops.append(c[k] / c[k - 1] - 1.0)
    a5 = [amt[k] for k in range(j + 1, j + N + 1) if amt[k] is not None]
    return {
        "ret_t": ret_t,
        "gap_t1": gap,
        "up_ratio_t": up_ratio_t,
        "amount_5d": float(mean(a5)) if a5 else None,
        "max_gain": max(gains) if gains else None,
        "max_dd": min(dds) if dds else None,
        "up_day_ratio": up_days / N,
        "down_ratio_max": max(down_ratios) if down_ratios else None,
        "day_drop_min": min(drops) if drops else None,
    }


def _retention(rows: list[dict], gate, label: str) -> dict:
    top = [r for r in rows if r["top30"]]
    kept = [r for r in top if gate(r)]
    dropped = [r for r in top if not gate(r)]
    def m(rs: list[dict], key: str) -> Optional[float]:
        vals = [r[key] for r in rs if r.get(key) is not None and np.isfinite(r[key])]
        return round(float(mean(vals)) * 100.0, 3) if vals else None
    def oos(rs: list[dict]) -> Optional[float]:
        vals = [r["excess"] - COST for r in rs if r["date"] >= OOS_START and np.isfinite(r["excess"])]
        return round(float(mean(vals)) * 100.0, 3) if vals else None
    def dd(rs: list[dict]) -> Optional[float]:
        vals = [r["max_dd"] for r in rs if r["max_dd"] is not None]
        return round(float(mean(vals)) * 100.0, 2) if vals else None
    return {
        "gate": label,
        "n_top": len(top),
        "n_kept": len(kept),
        "retention": round(len(kept) / len(top), 3) if top else None,
        "kept_excess": m(kept, "excess"),
        "dropped_excess": m(dropped, "excess"),
        "kept_oos": oos(kept),
        "dropped_oos": oos(dropped),
        "kept_dd": dd(kept),
        "dropped_dd": dd(dropped),
        "kept_gap": m(kept, "gap_t1"),
        "dropped_gap": m(dropped, "gap_t1"),
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="S/T board-level gates on Y_high")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_s_t_gates.json"))
    args = parser.parse_args(argv)

    z = np.load(DATASET_CACHE, allow_pickle=False)
    dates = z["dates"].astype(str)
    codes = z["codes"].astype(str)
    ret = z["ret5"].astype(float)
    payload = _load_json(BOARD_CACHE)
    index_payload = _load_json(INDEX_CACHE)
    indices = _board_indices(payload)
    bench = _bench_maps(index_payload)
    vol = np.array([_vol20(payload, indices, c, d) or np.nan for c, d in zip(codes, dates)], dtype=float)
    # U5 using cached ret5 + 000905 forward
    b = np.full(len(ret), np.nan, dtype=float)
    for i, (c, d) in enumerate(zip(codes, dates)):
        j = indices[c].get(d) if c in indices else None
        if j is None:
            continue
        ds = payload[c].get("dates") or []
        if j + N >= len(ds):
            continue
        from scripts.audit_node2_single_ranking_lane import _bench_fwd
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

    # board metrics + amount percentile per day
    recs = []
    for i, (c, d) in enumerate(zip(codes, dates)):
        if not top30[i]:
            continue
        m = _board_metrics(payload, indices, c, d)
        if not m:
            continue
        recs.append({
            "code": c, "date": d, "top30": True,
            "ret": ret[i], "excess": excess[i], "U": U[i],
            "max_gain": m["max_gain"], "max_dd": m["max_dd"],
            "up_day_ratio": m["up_day_ratio"], "amount_5d": m["amount_5d"],
            "gap_t1": m["gap_t1"], "up_ratio_t": m["up_ratio_t"],
            "down_ratio_max": m["down_ratio_max"], "day_drop_min": m["day_drop_min"],
            "ret_t": m["ret_t"],
        })
    # amount percentile among all boards that day (not only top30)
    for d in set(r["date"] for r in recs):
        all_amt = []
        for c, ds in indices.items():
            j = ds.get(d)
            if j is None or j + N >= len(payload[c].get("dates") or []):
                continue
            a = [payload[c]["amount"][k] for k in range(j + 1, j + N + 1) if payload[c]["amount"][k] is not None]
            if a:
                all_amt.append((c, float(mean(a))))
        if not all_amt:
            continue
        vals = np.array([x[1] for x in all_amt], dtype=float)
        for r in recs:
            if r["date"] != d or r["amount_5d"] is None:
                continue
            r["amount_pct"] = float(np.mean(vals <= r["amount_5d"]))
            r["amount_share"] = float(r["amount_5d"] / vals.sum()) if vals.sum() else None

    def dist(key: str) -> dict:
        vals = [r[key] for r in recs if r.get(key) is not None and np.isfinite(r[key])]
        return {
            "n": len(vals),
            "p10": _pct(vals, 10), "p25": _pct(vals, 25), "p50": _pct(vals, 50),
            "p75": _pct(vals, 75), "p80": _pct(vals, 80), "p85": _pct(vals, 85),
            "p90": _pct(vals, 90),
        }

    print(f"Y_high top30 rows={len(recs)} dates={len(set(r['date'] for r in recs))}")
    print("\n=== S distributions (Y_high top30) ===")
    for key in ("max_gain", "max_dd", "up_day_ratio"):
        d = dist(key)
        print(key, {k: (round(v * 100, 2) if isinstance(v, float) and k not in ("n",) else v) for k, v in d.items()})
    print("\n=== T distributions ===")
    for key in ("amount_pct", "amount_share", "gap_t1", "up_ratio_t", "down_ratio_max", "day_drop_min", "ret_t"):
        d = dist(key)
        print(key, {k: (round(v * 100, 2) if isinstance(v, float) and k not in ("n",) else v) for k, v in d.items()})

    gates = []
    for th in (0.03, 0.035, 0.04, 0.05, None):
        if th is None:
            gate = lambda r: True
            label = "S_gain:none"
        else:
            gate = lambda r, t=th: r["max_gain"] is not None and r["max_gain"] <= t
            label = f"S_gain<={th*100:.1f}%"
        gates.append(_retention(recs, gate, label))
    for th in (-0.05, -0.07, -0.10, None):
        if th is None:
            gate = lambda r: True
            label = "S_dd:none"
        else:
            gate = lambda r, t=th: r["max_dd"] is not None and r["max_dd"] >= t
            label = f"S_dd>={th*100:.1f}%"
        gates.append(_retention(recs, gate, label))
    for th in (0.4, 0.6, 0.8, None):
        if th is None:
            gate = lambda r: True
            label = "S_up:none"
        else:
            gate = lambda r, t=th: r["up_day_ratio"] >= t
            label = f"S_up>={th:.1f}"
        gates.append(_retention(recs, gate, label))
    for th in (0.10, 0.15, 0.20, None):
        if th is None:
            gate = lambda r: True
            label = "T_amt:none"
        else:
            gate = lambda r, t=th: r.get("amount_pct") is not None and r["amount_pct"] >= t
            label = f"T_amt>={th:.0%}"
        gates.append(_retention(recs, gate, label))
    for th in (0.02, 0.03, 0.04, None):
        if th is None:
            gate = lambda r: True
            label = "T_gap:none"
        else:
            gate = lambda r, t=th: r["gap_t1"] is not None and r["gap_t1"] <= t
            label = f"T_gap<={th*100:.1f}%"
        gates.append(_retention(recs, gate, label))
    gates.append(_retention(recs, lambda r: not (r["up_ratio_t"] is not None and r["ret_t"] is not None and r["up_ratio_t"] > 0.90 and r["ret_t"] > 0.05), "T_crowd:up>0.9&ret>5%"))
    gates.append(_retention(recs, lambda r: not (r["down_ratio_max"] is not None and r["day_drop_min"] is not None and r["down_ratio_max"] > 0.90 and r["day_drop_min"] < -0.05), "T_sell:down>0.9&drop<-5%"))

    print("\n=== Retention / tail (Y_high top30) ===")
    print(f"{'gate':26s} {'top':>4s} {'kept':>4s} {'ret%':>6s} {'kept_ex':>8s} {'drop_ex':>8s} {'kept_oos':>8s} {'drop_oos':>8s} {'kept_dd':>8s} {'drop_dd':>8s}")
    for g in gates:
        print(
            f"{g['gate']:26s} {g['n_top']:4d} {g['n_kept']:4d} {_fmt(g['retention']):>6s} "
            f"{_fmt(g['kept_excess']):>8s} {_fmt(g['dropped_excess']):>8s} "
            f"{_fmt(g['kept_oos']):>8s} {_fmt(g['dropped_oos']):>8s} "
            f"{_fmt(g['kept_dd']):>8s} {_fmt(g['dropped_dd']):>8s}"
        )

    out = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "dataset_cache": str(DATASET_CACHE),
            "label": "Y_high = top30 U5",
            "cost": COST,
            "n": N,
            "k": K,
        },
        "distributions": {
            "max_gain": dist("max_gain"),
            "max_dd": dist("max_dd"),
            "up_day_ratio": dist("up_day_ratio"),
            "amount_pct": dist("amount_pct"),
            "amount_share": dist("amount_share"),
            "gap_t1": dist("gap_t1"),
            "up_ratio_t": dist("up_ratio_t"),
            "down_ratio_max": dist("down_ratio_max"),
            "day_drop_min": dist("day_drop_min"),
            "ret_t": dist("ret_t"),
        },
        "gates": gates,
    }
    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\njson -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
