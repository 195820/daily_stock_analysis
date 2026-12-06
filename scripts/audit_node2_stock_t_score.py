#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""个股层 T 达标率: Y_high(top30 U5) 板塊 -> 成分股 T+1 可执行性(只读, 不切生产)。

T 条件:
- T+1 有 raw 数据且 volume>0(非停牌);
- T+1 非一字涨停(买不进代理);
- 过去 20 日日均成交额代理(close×volume×100)> 账户门槛(1亿/2亿)。
T_score_all = 达标成分股 / 全部映射成分股(缺失=不达标);
T_score_cov = 达标 / 有行情成分股;
另出 coverage、limit/suspended/low_amount 计数、Y_high 留存/尾部。

用法:
python scripts/audit_node2_stock_t_score.py --json data/_replay/node2_stock_t_score.json
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import mean, median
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
    _bench_maps,
    _board_indices,
    _vol20,
)
from scripts.audit_node2_s_t_gates import _board_metrics  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

COST = 0.002
N = 5
K = 30
AMOUNT_THRESHOLDS = (1e8, 2e8)
T_THRESHOLDS = (0.4, 0.5, 0.6, 0.7)


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    return f"{v:.2f}" if isinstance(v, float) else str(v)


def _stock_t_score(
    codes: list[str],
    names: dict[str, str],
    stock_data: dict[str, dict],
    t_date: str,
    entry_date: str,
    amount_threshold: float,
) -> dict:
    total = len(codes)
    covered = 0
    passed = 0
    status = Counter()
    for sc in codes:
        st = stock_data.get(sc)
        if st is None:
            status["missing"] += 1
            continue
        covered += 1
        raw_e = st["raw"].get(entry_date)
        if raw_e is None or (raw_e[4] or 0) <= 0:
            status["suspended"] += 1
            continue
        is_st = "ST" in (names.get(sc) or "").upper()
        if l2._one_word(st, entry_date, sc, is_st, "up"):
            status["entry_limit_up"] += 1
            continue
        # 20 日日均成交额代理: 截至 T 的最近 20 个有数据交易日
        dates = st["dates"]
        j = None
        for idx in range(len(dates) - 1, -1, -1):
            if dates[idx] <= t_date:
                j = idx
                break
        if j is None or j < 20:
            status["low_amount"] += 1
            continue
        amts = []
        for k in range(j - 19, j + 1):
            row = st["raw"].get(dates[k])
            if row is None:
                continue
            c = row[3]
            vol = row[4]
            if c and vol:
                amts.append(float(c) * float(vol) * 100.0)
        if len(amts) < 10 or mean(amts) < amount_threshold:
            status["low_amount"] += 1
            continue
        passed += 1
    return {
        "total": total,
        "covered": covered,
        "passed": passed,
        "coverage": round(covered / total, 4) if total else None,
        "t_all": round(passed / total, 4) if total else None,
        "t_cov": round(passed / covered, 4) if covered else None,
        "status": dict(status),
    }


def _retention(rows: list[dict], key: str, th: float) -> dict:
    kept = [r for r in rows if r[key] is not None and r[key] >= th]
    dropped = [r for r in rows if not (r[key] is not None and r[key] >= th)]
    def m(rs: list[dict], k: str) -> Optional[float]:
        vals = [r[k] for r in rs if r.get(k) is not None and np.isfinite(r[k])]
        return round(float(mean(vals)) * 100.0, 3) if vals else None
    def oos(rs: list[dict]) -> Optional[float]:
        vals = [r["excess"] - COST for r in rs if r["date"] >= OOS_START and np.isfinite(r["excess"])]
        return round(float(mean(vals)) * 100.0, 3) if vals else None
    def dd(rs: list[dict]) -> Optional[float]:
        vals = [r["max_dd"] for r in rs if r["max_dd"] is not None]
        return round(float(mean(vals)) * 100.0, 2) if vals else None
    return {
        "threshold": th,
        "n_top": len(rows),
        "n_kept": len(kept),
        "retention": round(len(kept) / len(rows), 3) if rows else None,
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
    parser = argparse.ArgumentParser(description="Stock-level T score for Y_high")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_stock_t_score.json"))
    parser.add_argument("--stock-cache", default=str(ROOT / "data" / "_replay" / "stock_ohlcv_cache_strict_raw.json"))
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

    l2.STOCK_CACHE = Path(args.stock_cache)
    stock_data, stock_meta = l2.load_stock_data()
    start = stock_meta.get("start")
    end = stock_meta.get("end")
    em = l2.load_em_boards()
    aliases = l2.load_aliases()
    mapping = l2.mapping_coverage(
        payload, {c: {} for c in stock_data}, em, aliases, start, end
    )
    mapping_by_code = {
        x["code"]: x for x in mapping["boards"] if x.get("usable") and x.get("codes")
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
        t_date = d
        entry_date = ds[j + 1]
        bm = _board_metrics(payload, indices, c, d) or {}
        scores = {}
        for amt in AMOUNT_THRESHOLDS:
            scores[amt] = _stock_t_score(
                m["codes"], m.get("names") or {}, stock_data, t_date, entry_date, amt
            )
        rows.append({
            "code": c, "date": d, "ret": ret[i], "excess": excess[i], "U": U[i],
            "gap_t1": bm.get("gap_t1"), "max_dd": bm.get("max_dd"),
            "t_scores": scores,
        })

    print(f"Y_high window rows={len(rows)} dates={len(set(r['date'] for r in rows))} "
          f"stock_window={start}~{end} strict_boards={len(mapping_by_code)}")
    for amt in AMOUNT_THRESHOLDS:
        vals = [r["t_scores"][amt]["t_all"] for r in rows if r["t_scores"][amt]["t_all"] is not None]
        cov = [r["t_scores"][amt]["coverage"] for r in rows if r["t_scores"][amt]["coverage"] is not None]
        print(f"\namount>={amt/1e8:.0f}亿 n={len(vals)} "
              f"t_all p10/p25/p50/p75/p90={np.percentile(vals,[10,25,50,75,90]).round(3).tolist()} "
              f"coverage p50={np.percentile(cov,50):.3f}")

    # retention at amount 1e8
    amt = AMOUNT_THRESHOLDS[0]
    print("\n=== T_score retention (amount>=1亿) ===")
    print(f"{'threshold':>9s} {'top':>4s} {'kept':>4s} {'ret%':>6s} {'kept_ex':>8s} {'drop_ex':>8s} {'kept_oos':>8s} {'drop_oos':>8s} {'kept_dd':>8s} {'drop_dd':>8s}")
    ret_rows = []
    for th in T_THRESHOLDS:
        # use t_all; need temp rows with key
        rr = [dict(r, t_score=r["t_scores"][amt]["t_all"]) for r in rows]
        m = _retention(rr, "t_score", th)
        ret_rows.append({"amount": amt, **m})
        print(
            f"{th:9.1f} {m['n_top']:4d} {m['n_kept']:4d} {_fmt(m['retention']):>6s} "
            f"{_fmt(m['kept_excess']):>8s} {_fmt(m['dropped_excess']):>8s} "
            f"{_fmt(m['kept_oos']):>8s} {_fmt(m['dropped_oos']):>8s} "
            f"{_fmt(m['kept_dd']):>8s} {_fmt(m['dropped_dd']):>8s}"
        )
    # amount comparison at t>=0.6
    print("\n=== amount threshold @ t_score>=0.6 ===")
    for amt2 in AMOUNT_THRESHOLDS:
        rr = [dict(r, t_score=r["t_scores"][amt2]["t_all"]) for r in rows]
        m = _retention(rr, "t_score", 0.6)
        print(amt2, m)
    # aggregate status
    status = Counter()
    for r in rows:
        status.update(r["t_scores"][AMOUNT_THRESHOLDS[0]]["status"])
    print("status", dict(status))

    out = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "stock_cache": str(args.stock_cache),
            "stock_window": {"start": start, "end": end},
            "label": "Y_high=top30 U5; T+1 non-suspended/non-one-word-limit-up; 20d amount proxy>threshold",
            "cost": COST,
            "amount_thresholds": list(AMOUNT_THRESHOLDS),
            "t_thresholds": list(T_THRESHOLDS),
        },
        "n_rows": len(rows),
        "amount_summary": {
            str(int(a)): {
                "t_all": [r["t_scores"][a]["t_all"] for r in rows],
                "coverage": [r["t_scores"][a]["coverage"] for r in rows],
            } for a in AMOUNT_THRESHOLDS
        },
        "retention": ret_rows,
        "status": dict(status),
    }
    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\njson -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
