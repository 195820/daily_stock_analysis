#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Y = 高收益板块目标定义(无因子, 只测标签本身)。

不读 ma60/lane/任何 X; 只从 board OHLCV + 000905 构造候选 Y:
  U_N = (T+1 open→T+N close 收益 - 000905 同窗收益) / (20d 日波动 × √N)
候选:
  abs_k: 原始收益 >= k
  excess_k: 相对 000905 超额 >= k
  z_k: U_N >= k
  topq: 每日 U_N 前 q%
  topK: 每日 U_N 前 K 个
  top20raw / top20excess: 对照
评估 Y 本身(不看预测):
  base rate 年份稳定性、原始收益边界年份漂移、市场 beta(日正例占比 vs 市场同窗收益)、
  日内/日间持续性、horizon 一致性、与 abs8 重叠、选中/未选中收益分离、容量。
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
    TRAIN_END,
    _bench_fwd,
    _bench_maps,
    _vol20,
)
from scripts.backtest_node2_v2 import _load_json  # noqa: E402
from scripts.phase5_extended_audit import _board_indices  # noqa: E402
from scipy.stats import spearmanr  # noqa: E402

COST = 0.002
HORIZONS = (5, 10, 20)
TOPK = (10, 20, 30)
TOPQ = (10, 20, 30)


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    return f"{v:.2f}" if isinstance(v, float) else str(v)


def _ret_n(payload: dict, indices: dict, code: str, date: str, n: int) -> Optional[float]:
    j = indices[code].get(date)
    if j is None:
        return None
    dates = payload[code].get("dates") or []
    if j + n >= len(dates):
        return None
    op = payload[code]["open"][j + 1]
    cl = payload[code]["close"][j + n]
    if not op or cl is None:
        return None
    return cl / op - 1.0


def _bench_n(bench: dict, code: str, payload: dict, indices: dict, date: str, n: int) -> Optional[float]:
    j = indices[code].get(date) if code in indices else None
    if j is None:
        return None
    dates = payload[code].get("dates") or []
    if j + n >= len(dates):
        return None
    return _bench_fwd(bench, "000905.SH", dates[j + 1], dates[j + n])


def _base_years(label: np.ndarray, dates: np.ndarray) -> dict:
    years = np.array([d[:4] for d in dates], dtype=object)
    out = {}
    for y in sorted(set(years.tolist())):
        mask = years == y
        out[y] = {"n": int(mask.sum()), "pos": int(label[mask].sum()),
                  "base": round(float(label[mask].mean()) * 100.0, 2)}
    return out


def _raw_med_years(label: np.ndarray, ret: np.ndarray, dates: np.ndarray) -> dict:
    years = np.array([d[:4] for d in dates], dtype=object)
    out = {}
    for y in sorted(set(years.tolist())):
        mask = (years == y) & label & np.isfinite(ret)
        if mask.any():
            out[y] = round(float(np.median(ret[mask])) * 100.0, 2)
    return out


def _capacity(label: np.ndarray, dates: np.ndarray) -> dict:
    counts = []
    for d in set(dates.tolist()):
        counts.append(int(label[dates == d].sum()))
    if not counts:
        return {}
    return {
        "min": int(min(counts)),
        "median": float(median(counts)),
        "max": int(max(counts)),
        "mean": round(float(mean(counts)), 1),
    }


def _market_beta(label: np.ndarray, dates: np.ndarray, mkt_ret: np.ndarray) -> dict:
    shares = []
    mkt = []
    for d in sorted(set(dates.tolist())):
        mask = dates == d
        if mask.sum() < 5:
            continue
        m = mkt_ret[mask]
        m = m[np.isfinite(m)]
        if len(m) == 0:
            continue
        shares.append(float(label[mask].mean()))
        mkt.append(float(mean(m)))
    if len(shares) < 10 or np.std(shares) == 0 or np.std(mkt) == 0:
        return {"corr": None, "share_std": round(float(np.std(shares)) * 100.0, 2) if shares else None, "n_days": len(shares)}
    corr = float(np.corrcoef(shares, mkt)[0, 1])
    return {"corr": round(corr, 3), "share_std": round(float(np.std(shares)) * 100.0, 2), "n_days": len(shares)}


def _persistence(label: np.ndarray, U: np.ndarray, dates: np.ndarray, codes: np.ndarray) -> dict:
    by_date = {d: np.flatnonzero(dates == d) for d in sorted(set(dates.tolist()))}
    keys = list(by_date)
    rank_corrs = []
    jaccards = []
    for a, b in zip(keys, keys[1:]):
        ia, ib = by_date[a], by_date[b]
        # join by code
        map_a = {str(codes[i]): i for i in ia}
        map_b = {str(codes[i]): i for i in ib}
        common = sorted(set(map_a) & set(map_b))
        if len(common) < 10:
            continue
        ua = np.array([U[map_a[c]] for c in common], dtype=float)
        ub = np.array([U[map_b[c]] for c in common], dtype=float)
        ok = np.isfinite(ua) & np.isfinite(ub)
        if ok.sum() >= 10 and np.std(ua[ok]) > 0 and np.std(ub[ok]) > 0:
            rank_corrs.append(float(spearmanr(ua[ok], ub[ok]).correlation))
        la = {c for c in common if label[map_a[c]]}
        lb = {c for c in common if label[map_b[c]]}
        union = la | lb
        if union:
            jaccards.append(len(la & lb) / len(union))
    return {
        "rank_corr": round(float(mean(rank_corrs)), 3) if rank_corrs else None,
        "jaccard": round(float(mean(jaccards)), 3) if jaccards else None,
        "n_pairs": len(rank_corrs),
    }


def _horizon_overlap(label_a: np.ndarray, label_b: np.ndarray) -> Optional[float]:
    inter = np.sum(label_a & label_b)
    union = np.sum(label_a | label_b)
    return round(float(inter / union), 3) if union else None


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Y target definition (no factor)")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_target_definition.json"))
    args = parser.parse_args(argv)

    z = np.load(DATASET_CACHE, allow_pickle=False)
    dates = z["dates"].astype(str)
    codes = z["codes"].astype(str)
    ret5 = z["ret5"].astype(float)
    abs5 = z["abs5"] == 1
    quiet5 = z["quiet5"] == 1
    payload = _load_json(BOARD_CACHE)
    index_payload = _load_json(INDEX_CACHE)
    indices = _board_indices(payload)
    bench = _bench_maps(index_payload)

    vol20 = np.full(len(ret5), np.nan, dtype=float)
    for i, (c, d) in enumerate(zip(codes, dates)):
        vol20[i] = _vol20(payload, indices, c, d) or np.nan

    data: dict[int, dict] = {}
    for n in HORIZONS:
        ret = ret5.copy() if n == 5 else np.array(
            [_ret_n(payload, indices, c, d, n) if _ret_n(payload, indices, c, d, n) is not None else np.nan
             for c, d in zip(codes, dates)], dtype=float
        )
        b = np.array(
            [_bench_n(bench, c, payload, indices, d, n) if _bench_n(bench, c, payload, indices, d, n) is not None else np.nan
             for c, d in zip(codes, dates)], dtype=float
        )
        excess = ret - b
        U = excess / (vol20 * np.sqrt(n))
        data[n] = {"ret": ret, "bench": b, "excess": excess, "U": U, "abs8": ret >= 0.08}

    # candidate labels at N=5
    n = 5
    ret = data[n]["ret"]
    excess = data[n]["excess"]
    U = data[n]["U"]
    labels: dict[str, np.ndarray] = {
        "abs8": abs5 == 1,
        "quiet8": quiet5 == 1,
        "abs5": ret >= 0.05,
        "abs10": ret >= 0.10,
        "excess3": excess >= 0.03,
        "z1": U >= 1.0,
    }
    for q in TOPQ:
        label = np.zeros(len(U), dtype=bool)
        for d in set(dates.tolist()):
            rows = np.flatnonzero(dates == d)
            vals = U[rows]
            ok = np.isfinite(vals)
            if ok.sum() < 5:
                continue
            thr = np.nanpercentile(vals[ok], 100 - q)
            label[rows[ok]] = vals[ok] >= thr
        labels[f"top{q}pct_U"] = label
    for k in TOPK:
        label = np.zeros(len(U), dtype=bool)
        for d in set(dates.tolist()):
            rows = np.flatnonzero(dates == d)
            vals = U[rows]
            ok = np.isfinite(vals)
            if ok.sum() < k:
                continue
            order = np.argsort(-vals[ok])[:k]
            label[rows[ok][order]] = True
        labels[f"top{k}_U"] = label
    for name, src in (("top20pct_raw", ret), ("top20pct_excess", excess)):
        label = np.zeros(len(U), dtype=bool)
        for d in set(dates.tolist()):
            rows = np.flatnonzero(dates == d)
            vals = src[rows]
            ok = np.isfinite(vals)
            if ok.sum() < 5:
                continue
            thr = np.nanpercentile(vals[ok], 80)
            label[rows[ok]] = vals[ok] >= thr
        labels[name] = label

    rows = []
    for name, label in labels.items():
        base = _base_years(label, dates)
        raw_y = _raw_med_years(label, ret, dates)
        cap = _capacity(label, dates)
        beta = _market_beta(label, dates, data[n]["bench"])
        pers = _persistence(label, U, dates, codes)
        sel = label & np.isfinite(ret) & np.isfinite(excess)
        rest = (~label) & np.isfinite(ret) & np.isfinite(excess)
        net_ex = float(np.nanmean(excess[sel]) - COST) if sel.any() else None
        sep = (float(np.nanmedian(ret[sel]) - np.nanmedian(ret[rest]))
               if sel.any() and rest.any() else None)
        rows.append({
            "name": name,
            "base_pct": round(float(label.mean()) * 100.0, 2),
            "raw_med_pct": round(float(np.nanmedian(ret[sel])) * 100.0, 2) if sel.any() else None,
            "year_base": base,
            "year_raw_med": raw_y,
            "capacity": cap,
            "market_beta": beta,
            "persistence": pers,
            "overlap_abs8": _horizon_overlap(label, abs5),
            "net_excess_pct": round(net_ex * 100.0, 3) if net_ex is not None else None,
            "sep_raw_pp": round(sep * 100.0, 2) if sep is not None else None,
        })

    # horizon consistency for top20pct_U
    horizon = {}
    for n2 in (10, 20):
        U2 = data[n2]["U"]
        # rank corr per date
        corrs = []
        for d in set(dates.tolist()):
            rows_d = np.flatnonzero(dates == d)
            a, b = U[rows_d], U2[rows_d]
            ok = np.isfinite(a) & np.isfinite(b)
            if ok.sum() >= 10 and np.std(a[ok]) > 0 and np.std(b[ok]) > 0:
                corrs.append(float(spearmanr(a[ok], b[ok]).correlation))
        # top20 overlap
        label2 = np.zeros(len(U), dtype=bool)
        for d in set(dates.tolist()):
            rows_d = np.flatnonzero(dates == d)
            vals = U2[rows_d]
            ok = np.isfinite(vals)
            if ok.sum() < 5:
                continue
            thr = np.nanpercentile(vals[ok], 80)
            label2[rows_d[ok]] = vals[ok] >= thr
        horizon[str(n2)] = {
            "u_rank_corr_vs_5": round(float(mean(corrs)), 3) if corrs else None,
            "top20pct_overlap_vs_5": _horizon_overlap(labels["top20pct_U"], label2),
        }

    print("\n=== Y candidates (N=5, no factor) ===")
    print(
        f"{'label':16s} {'base%':>7s} {'raw_med%':>9s} {'beta_corr':>9s} {'share_std':>9s} "
        f"{'rank_ac':>8s} {'jaccard':>8s} {'overlap8':>8s} {'net_ex%':>8s} {'sep_pp':>7s} {'cap_med':>8s}"
    )
    for r in rows:
        b = r["market_beta"]
        p = r["persistence"]
        c = r["capacity"]
        print(
            f"{r['name']:16s} {r['base_pct']:7.2f} {_fmt(r['raw_med_pct']):>9s} "
            f"{_fmt(b['corr']):>9s} {_fmt(b['share_std']):>9s} {_fmt(p['rank_corr']):>8s} "
            f"{_fmt(p['jaccard']):>8s} {_fmt(r['overlap_abs8']):>8s} "
            f"{_fmt(r['net_excess_pct']):>8s} {_fmt(r['sep_raw_pp']):>7s} "
            f"{_fmt(c.get('median')):>8s}"
        )

    print("\n=== year base / raw median (selected) ===")
    for r in rows:
        print(r["name"], "base", r["year_base"], "raw", r["year_raw_med"], "cap", r["capacity"])
    print("\n=== horizon consistency (top20pct_U) ===", horizon)

    out = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "dataset_cache": str(DATASET_CACHE),
            "label": "U_N=(ret_N - 000905_N)/(20d vol×sqrt(N))",
            "cost": COST,
            "horizons": list(HORIZONS),
            "train_end": TRAIN_END,
            "oos_start": OOS_START,
        },
        "rows": rows,
        "horizon": horizon,
    }
    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\njson -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
