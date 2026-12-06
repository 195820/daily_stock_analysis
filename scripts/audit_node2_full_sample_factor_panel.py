#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 全样本因子面板（离线只读，不切生产）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_FULL_SAMPLE_FACTOR_PANEL_PREREGISTRATION_20261127.md`
上游：`docs/got/archive/node2_node6/GOT_NODE2_YS_TARGET_VALIDATION_20261127.md`
  Y_high = 每日 U5 top30（K=30）
  S      = 板块收阳天数比例 >= 0.8
  T      = 本面板不重跑；104 日联合结果见 node2_s_t_joint_factor.json

输出：
  - 全样本 / 年 / 半年 / regime 的 47 因子 precision30、recall30、rank IC、top30 净超额
  - Y&S 最终 n / 净超额 / OOS / maxDD
  - 年/regime/近端排序稳定性（Spearman + top10 交集）
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime
from itertools import combinations
from pathlib import Path
from statistics import mean
from typing import Any, Optional

import numpy as np
from scipy.stats import spearmanr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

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
from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

K = 30
N = 5
COST = 0.002
S_UP = 0.8
YEARS = ("2024", "2025", "2026")
HALVES = ("2024H2", "2025H1", "2025H2", "2026H1", "2026H2")
REGIMES = ("bull", "bear")
PHASES = ("train", "oos")
CANDIDATES = (
    "c_ma60_bias",
    "b_ma20_slope",
    "c_mom10",
    "e_market_rs_20",
    "c_mom60",
    "d_bollinger_score",
)
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_FULL_SAMPLE_FACTOR_PANEL_PREREGISTRATION_20261127.md"


def _pct(value: Optional[float], ndigits: int = 3) -> Optional[float]:
    if value is None or not np.isfinite(value):
        return None
    return round(float(value) * 100.0, ndigits)


def _mean(values: list[float]) -> Optional[float]:
    vals = [float(v) for v in values if v is not None and np.isfinite(v)]
    return float(mean(vals)) if vals else None


def _spearman(a: np.ndarray, b: np.ndarray) -> Optional[float]:
    ok = np.isfinite(a) & np.isfinite(b)
    if int(ok.sum()) < 3:
        return None
    x = a[ok].astype(float)
    y = b[ok].astype(float)
    if np.std(x) == 0.0 or np.std(y) == 0.0:
        return None
    rho = float(spearmanr(x, y).correlation)
    return round(rho, 3) if np.isfinite(rho) else None


def _half(date: str) -> str:
    return date[:4] + ("H1" if date[5:7] <= "06" else "H2")


def _split_keys(date: str, regime: str) -> tuple[str, ...]:
    return (
        "full",
        date[:4],
        _half(date),
        regime,
        "oos" if date >= OOS_START else "train",
    )


def _blank() -> dict[str, Any]:
    return {
        "prec": [],
        "rec": [],
        "ic": [],
        "ex_sum": 0.0,
        "ex_n": 0,
        "y_hit": 0,
        "ys_n": 0,
        "ys_ex_sum": 0.0,
        "ys_ex_n": 0,
        "ys_oos_sum": 0.0,
        "ys_oos_n": 0,
        "ys_dd_sum": 0.0,
        "ys_dd_n": 0,
    }


def _summ(acc: dict[str, Any]) -> dict[str, Any]:
    y_hit = int(acc["y_hit"])
    return {
        "days": len(acc["prec"]),
        "precision30": _pct(_mean(acc["prec"])),
        "recall30": _pct(_mean(acc["rec"])),
        "rank_ic": round(float(_mean(acc["ic"])), 3) if _mean(acc["ic"]) is not None else None,
        "rank_ic_pos": (
            round(float(sum(1 for v in acc["ic"] if v > 0)) / len(acc["ic"]), 3)
            if acc["ic"] else None
        ),
        "top30_net_excess": _pct(acc["ex_sum"] / acc["ex_n"]) if acc["ex_n"] else None,
        "y_hit_n": y_hit,
        "ys_n": int(acc["ys_n"]),
        "ys_retention": round(float(acc["ys_n"]) / y_hit, 3) if y_hit else None,
        "ys_net_excess": _pct(acc["ys_ex_sum"] / acc["ys_ex_n"]) if acc["ys_ex_n"] else None,
        "ys_oos": _pct(acc["ys_oos_sum"] / acc["ys_oos_n"]) if acc["ys_oos_n"] else None,
        "ys_max_dd": _pct(acc["ys_dd_sum"] / acc["ys_dd_n"], 2) if acc["ys_dd_n"] else None,
    }


def _top_keys(prec: dict[str, Optional[float]], n: int = 10) -> list[str]:
    keys = [k for k, v in prec.items() if v is not None]
    keys.sort(key=lambda k: (-float(prec[k]), k))
    return keys[:n]


def _overlap(a: list[str], b: list[str]) -> dict[str, Any]:
    sa, sb = set(a), set(b)
    union = sa | sb
    return {
        "intersection": len(sa & sb),
        "jaccard": round(len(sa & sb) / len(union), 3) if union else None,
        "shared": sorted(sa & sb),
    }


def _stability(prec: dict[str, dict[str, Optional[float]]], groups: tuple[str, ...]) -> dict[str, Any]:
    top10 = {g: _top_keys(prec[g]) for g in groups}
    matrix: dict[str, dict[str, Optional[float]]] = {}
    pair_spearman: list[float] = []
    pair_overlap: dict[str, dict[str, Any]] = {}
    for a, b in combinations(groups, 2):
        keys = [k for k in WEIGHTED_KEYS if prec[a].get(k) is not None and prec[b].get(k) is not None]
        rho = None
        if len(keys) >= 3:
            av = np.array([float(prec[a][k]) for k in keys], dtype=float)
            bv = np.array([float(prec[b][k]) for k in keys], dtype=float)
            rho = _spearman(av, bv)
        matrix.setdefault(a, {})[b] = rho
        matrix.setdefault(b, {})[a] = rho
        if rho is not None:
            pair_spearman.append(rho)
        pair_overlap[f"{a}__{b}"] = _overlap(top10[a], top10[b])
    return {
        "top10": top10,
        "spearman_matrix": matrix,
        "mean_pair_spearman": round(float(mean(pair_spearman)), 3) if pair_spearman else None,
        "pair_overlap": pair_overlap,
    }


def _build_days(dates: np.ndarray, codes: np.ndarray, U: np.ndarray, regime: np.ndarray, payload: dict, indices: dict) -> list[dict[str, Any]]:
    by_date = {d: np.flatnonzero(dates == d) for d in sorted(set(dates.tolist()))}
    days: list[dict[str, Any]] = []
    for d in sorted(by_date):
        rows = by_date[d]
        ok = np.isfinite(U[rows])
        if int(ok.sum()) < K:
            continue
        rank_rows = rows[ok]
        order = np.argsort(-U[rank_rows])[:K]
        y_rows = rank_rows[order]
        s_map: dict[int, tuple[bool, Optional[float]]] = {}
        for i in y_rows.tolist():
            bm = _board_metrics(payload, indices, str(codes[i]), d)
            s_ok = bool(bm and bm.get("up_day_ratio") is not None and bm["up_day_ratio"] >= S_UP)
            s_map[int(i)] = (s_ok, (bm or {}).get("max_dd"))
        days.append({
            "date": d,
            "rows": rank_rows,
            "y_rows": y_rows,
            "y_set": set(int(i) for i in y_rows.tolist()),
            "s": s_map,
            "regime": str(regime[rows[0]]),
        })
    return days


def _load_data() -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[dict[str, Any]]]:
    z = np.load(DATASET_CACHE, allow_pickle=False)
    dates = z["dates"].astype(str)
    codes = z["codes"].astype(str)
    ret = z["ret5"].astype(float)
    x = z["x"].astype(float)
    regime = z["regime"].astype(str)
    payload = _load_json(BOARD_CACHE)
    index_payload = _load_json(INDEX_CACHE)
    indices = _board_indices(payload)
    bench = _bench_maps(index_payload)

    vol = np.full(len(ret), np.nan, dtype=float)
    for i, (c, d) in enumerate(zip(codes, dates)):
        v = _vol20(payload, indices, c, d)
        if v is not None:
            vol[i] = v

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

    U = (ret - b) / (vol * np.sqrt(N))
    x = np.where(np.isfinite(x), x, 0.5)
    days = _build_days(dates, codes, U, regime, payload, indices)
    return dates, codes, ret, b, U, x, regime, days


def _panel_for_factor(
    fi: int,
    key: str,
    x: np.ndarray,
    U: np.ndarray,
    ret: np.ndarray,
    b: np.ndarray,
    days: list[dict[str, Any]],
) -> dict[str, Any]:
    acc: dict[str, dict[str, Any]] = defaultdict(_blank)
    for day in days:
        rows = day["rows"]
        y_set: set[int] = day["y_set"]
        score = x[rows, fi]
        order = np.argsort(-score)[:K]
        top = rows[order]
        hits = [int(i) for i in top.tolist() if int(i) in y_set]
        hit = len(hits)
        ic = _spearman(score, U[rows])
        ex_vals = [
            float(ret[i] - b[i] - COST)
            for i in top.tolist()
            if np.isfinite(ret[i]) and np.isfinite(b[i])
        ]
        ex_sum = float(sum(ex_vals))
        splits = _split_keys(day["date"], day["regime"])
        for split in splits:
            a = acc[split]
            a["prec"].append(hit / K)
            a["rec"].append(hit / len(y_set) if y_set else 0.0)
            a["y_hit"] += hit
            if ic is not None:
                a["ic"].append(ic)
            if ex_vals:
                a["ex_sum"] += ex_sum
                a["ex_n"] += len(ex_vals)
            for i in hits:
                s_ok, dd = day["s"].get(i, (False, None))
                if not s_ok:
                    continue
                a["ys_n"] += 1
                v = float(ret[i] - b[i] - COST)
                if np.isfinite(v):
                    a["ys_ex_sum"] += v
                    a["ys_ex_n"] += 1
                    if day["date"] >= OOS_START:
                        a["ys_oos_sum"] += v
                        a["ys_oos_n"] += 1
                if dd is not None and np.isfinite(dd):
                    a["ys_dd_sum"] += float(dd)
                    a["ys_dd_n"] += 1
    out = {
        "full": _summ(acc["full"]),
        "year": {y: _summ(acc[y]) for y in YEARS},
        "half": {h: _summ(acc[h]) for h in HALVES},
        "regime": {r: _summ(acc[r]) for r in REGIMES},
        "phase": {p: _summ(acc[p]) for p in PHASES},
    }
    return out


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 full-sample factor panel")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_full_sample_factor_panel.json"))
    args = parser.parse_args(argv)

    dates, codes, ret, b, U, x, regime, days = _load_data()
    if not days:
        raise SystemExit("no valid days")
    if len(WEIGHTED_KEYS) != x.shape[1]:
        raise SystemExit(f"factor count mismatch: {len(WEIGHTED_KEYS)} vs {x.shape[1]}")

    results: dict[str, Any] = {}
    for fi, key in enumerate(WEIGHTED_KEYS):
        results[key] = _panel_for_factor(fi, key, x, U, ret, b, days)

    full_prec = {k: results[k]["full"]["precision30"] for k in WEIGHTED_KEYS}
    full_rank = {k: i + 1 for i, k in enumerate(_top_keys(full_prec, len(WEIGHTED_KEYS)))}
    year_prec = {y: {k: results[k]["year"][y]["precision30"] for k in WEIGHTED_KEYS} for y in YEARS}
    half_prec = {h: {k: results[k]["half"][h]["precision30"] for k in WEIGHTED_KEYS} for h in HALVES}
    regime_prec = {r: {k: results[k]["regime"][r]["precision30"] for k in WEIGHTED_KEYS} for r in REGIMES}

    stability = {
        "year": _stability(year_prec, YEARS),
        "regime": _stability(regime_prec, REGIMES),
        "recent_2025H2_2026H2": {
            "spearman": _spearman(
                np.array([half_prec["2025H2"].get(k) if half_prec["2025H2"].get(k) is not None else np.nan for k in WEIGHTED_KEYS], dtype=float),
                np.array([half_prec["2026H2"].get(k) if half_prec["2026H2"].get(k) is not None else np.nan for k in WEIGHTED_KEYS], dtype=float),
            ),
            "top10_overlap": _overlap(
                _top_keys(half_prec["2025H2"]),
                _top_keys(half_prec["2026H2"]),
            ),
        },
    }

    rankings = {
        "full": _top_keys(full_prec, len(WEIGHTED_KEYS)),
        "year": {y: _top_keys(year_prec[y]) for y in YEARS},
        "half": {h: _top_keys(half_prec[h]) for h in HALVES},
        "regime": {r: _top_keys(regime_prec[r]) for r in REGIMES},
        "full_precision": full_prec,
        "full_rank": full_rank,
    }
    candidates = {
        key: {
            "full": results[key]["full"],
            "year": results[key]["year"],
            "half": results[key]["half"],
            "regime": results[key]["regime"],
            "full_rank": full_rank.get(key),
        }
        for key in CANDIDATES
        if key in results
    }

    split_counts = {
        "full": len(days),
        "year": {y: sum(1 for d in days if d["date"][:4] == y) for y in YEARS},
        "half": {h: sum(1 for d in days if _half(d["date"]) == h) for h in HALVES},
        "regime": {r: sum(1 for d in days if d["regime"] == r) for r in REGIMES},
        "phase": {p: sum(1 for d in days if ("oos" if d["date"] >= OOS_START else "train") == p) for p in PHASES},
    }
    random_prec = _pct(_mean([K / len(d["rows"]) for d in days]))
    meta = {
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "preregistration": PREREG,
        "dataset_cache": str(DATASET_CACHE),
        "board_cache": str(BOARD_CACHE),
        "index_cache": str(INDEX_CACHE),
        "n_rows": int(len(dates)),
        "n_days": len(days),
        "date_start": min(d["date"] for d in days),
        "date_end": max(d["date"] for d in days),
        "k": K,
        "n": N,
        "cost": COST,
        "s_up": S_UP,
        "oos_start": OOS_START,
        "missing_fill": 0.5,
        "factor_count": len(WEIGHTED_KEYS),
        "random_precision30": random_prec,
        "split_counts": split_counts,
    }
    out = {
        "meta": meta,
        "splits": split_counts,
        "stability": stability,
        "candidates": candidates,
        "rankings": rankings,
        "factors": results,
        "status": "not_production",
    }

    print("=== Full-sample factor panel (Node 2) ===")
    print(f"rows={len(dates)} days={len(days)} range={meta['date_start']}~{meta['date_end']} "
          f"random precision@30~{random_prec:.2f}%")
    print(f"{'rank':>4s} {'factor':28s} {'prec30%':>8s} {'rec30%':>8s} {'rankIC':>7s} {'top30ex%':>9s} "
          f"{'Y&S n':>7s} {'Y&S ex%':>8s} {'Y&S oos%':>9s}")
    for i, key in enumerate(_top_keys(full_prec, 15), 1):
        s = results[key]["full"]
        print(
            f"{i:4d} {key:28s} {_fmt(s['precision30']):>8s} {_fmt(s['recall30']):>8s} "
            f"{_fmt(s['rank_ic']):>7s} {_fmt(s['top30_net_excess']):>9s} "
            f"{s['ys_n']:7d} {_fmt(s['ys_net_excess']):>8s} {_fmt(s['ys_oos']):>9s}"
        )

    print("\n=== Candidates (precision30: full | 2024 | 2025 | 2026 | bull | bear) ===")
    for key in CANDIDATES:
        if key not in results:
            continue
        r = results[key]
        vals = [
            r["full"]["precision30"],
            r["year"]["2024"]["precision30"],
            r["year"]["2025"]["precision30"],
            r["year"]["2026"]["precision30"],
            r["regime"]["bull"]["precision30"],
            r["regime"]["bear"]["precision30"],
        ]
        print(
            f"{key:28s} " + " ".join(f"{_fmt(v):>7s}" for v in vals)
            + f"  rank={full_rank.get(key)}"
        )

    print("\n=== Year top10 ===")
    for y in YEARS:
        print(f"{y}: " + ", ".join(_top_keys(year_prec[y])))
    print("\n=== Regime top10 ===")
    for r in REGIMES:
        print(f"{r}: " + ", ".join(_top_keys(regime_prec[r])))
    print("\n=== Stability ===")
    print(f"year mean spearman={_fmt(stability['year']['mean_pair_spearman'])} "
          f"matrix={ {a: {b: v for b, v in row.items()} for a, row in stability['year']['spearman_matrix'].items()} }")
    print(f"year top10 overlap={ {k: v['intersection'] for k, v in stability['year']['pair_overlap'].items()} }")
    print(f"regime spearman={stability['regime']['spearman_matrix'].get('bull', {}).get('bear')} "
          f"top10 intersection={stability['regime']['pair_overlap'].get('bull__bear', {}).get('intersection')}")
    print(f"2025H2 vs 2026H2 spearman={stability['recent_2025H2_2026H2']['spearman']} "
          f"top10 intersection={stability['recent_2025H2_2026H2']['top10_overlap']['intersection']}")

    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\njson -> {out_path}")
    return 0


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


if __name__ == "__main__":
    raise SystemExit(main())
