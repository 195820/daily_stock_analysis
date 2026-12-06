#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 全样本复合 / 聚簇基准（离线只读，不切生产）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_FULL_SAMPLE_COMPOSITE_PREREGISTRATION_20261127.md`

回答：单因子全样本面板之外，既有 V3 冻结复合权重与 V3 聚簇在新 Y/S 上是否有效。
- 不重新拟合、不搜索新因子、不调阈值；
- 复用 `node2_weighted_composite_v3.json` 的 reps/weights/intercept/cluster_members；
- 主比较：V3 logit、保留簇等权、rep 等权、c_mom10、b_ma20_slope、e_market_rs_20 vs ma60；
- full 与 2026 段分别 moving-block bootstrap + BH-FDR。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import bh_fdr, block_bootstrap_stats  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import (  # noqa: E402
    OOS_START,
    _blank,
    _fmt,
    _load_data,
    _split_keys,
    _summ,
)
from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

K = 30
COST = 0.002
BLOCK_LEN = 5
N_BOOTSTRAP = 2000
SEED = 42
V3_CACHE = ROOT / "data" / "_replay" / "node2_weighted_composite_v3.json"
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_FULL_SAMPLE_COMPOSITE_PREREGISTRATION_20261127.md"

PRIMARY = (
    "v3_logit",
    "cluster_equal_retained",
    "rep_equal",
    "c_mom10",
    "b_ma20_slope",
    "e_market_rs_20",
)
SECONDARY = ("cluster_equal_all9", "c_mom60", "d_bollinger_score")
SINGLE = ("c_ma60_bias", "c_mom10", "b_ma20_slope", "e_market_rs_20", "c_mom60", "d_bollinger_score")


def _pct(v: Optional[float], ndigits: int = 3) -> Optional[float]:
    if v is None or not np.isfinite(v):
        return None
    return round(float(v) * 100.0, ndigits)


def _eval_score(score: np.ndarray, days: list[dict[str, Any]], ret: np.ndarray, b: np.ndarray, U: np.ndarray) -> dict[str, Any]:
    acc: dict[str, dict[str, Any]] = defaultdict(_blank)
    daily_full: dict[str, list[float]] = {}
    daily_oos: dict[str, list[float]] = {}
    for day in days:
        rows = day["rows"]
        y_set: set[int] = day["y_set"]
        vals = score[rows]
        order = np.argsort(-vals)[:K]
        top = rows[order]
        hits = [int(i) for i in top.tolist() if int(i) in y_set]
        hit = len(hits)
        prec = hit / K
        rec = hit / len(y_set) if y_set else 0.0
        daily_full[day["date"]] = [prec]
        if day["date"] >= OOS_START:
            daily_oos[day["date"]] = [prec]
        ic = None
        ok = np.isfinite(U[rows])
        if int(ok.sum()) >= 3:
            from scipy.stats import spearmanr  # local import keeps module import light
            rho = spearmanr(vals[ok], U[rows][ok]).correlation
            if np.isfinite(rho):
                ic = float(rho)
        ex_vals = [
            float(ret[i] - b[i] - COST)
            for i in top.tolist()
            if np.isfinite(ret[i]) and np.isfinite(b[i])
        ]
        splits = _split_keys(day["date"], day["regime"])
        for split in splits:
            a = acc[split]
            a["prec"].append(prec)
            a["rec"].append(rec)
            a["y_hit"] += hit
            if ic is not None:
                a["ic"].append(ic)
            if ex_vals:
                a["ex_sum"] += float(sum(ex_vals))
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
    return {
        "full": _summ(acc["full"]),
        "year": {y: _summ(acc[y]) for y in ("2024", "2025", "2026")},
        "half": {h: _summ(acc[h]) for h in ("2024H2", "2025H1", "2025H2", "2026H1", "2026H2")},
        "regime": {r: _summ(acc[r]) for r in ("bull", "bear")},
        "phase": {p: _summ(acc[p]) for p in ("train", "oos")},
        "daily_full": daily_full,
        "daily_oos": daily_oos,
    }


def _build_scores(x: np.ndarray, v3: dict[str, Any]) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    idx = {key: i for i, key in enumerate(WEIGHTED_KEYS)}
    final = v3["final"]
    reps = list(final["reps"])
    weights = final["weights"]
    intercept = float(final["intercept"])
    members: dict[str, list[str]] = final["cluster_members"]
    dropped = {str(k) for k in final.get("dropped_clusters", {})}

    for key in SINGLE + tuple(reps):
        if key not in idx:
            raise SystemExit(f"missing factor {key}")
    scores: dict[str, np.ndarray] = {}
    for key in SINGLE:
        scores[key] = x[:, idx[key]]
    scores["ma60"] = x[:, idx["c_ma60_bias"]]
    scores["v3_logit"] = intercept + x[:, [idx[k] for k in reps]] @ np.array([float(weights[k]) for k in reps], dtype=float)
    scores["rep_equal"] = x[:, [idx[k] for k in reps]].mean(axis=1)

    cluster_scores: dict[str, np.ndarray] = {}
    for label, keys in members.items():
        cols = [idx[k] for k in keys]
        cluster_scores[str(label)] = x[:, cols].mean(axis=1)
        scores[f"cluster_{label}"] = cluster_scores[str(label)]
    labels = sorted(cluster_scores, key=lambda v: int(v))
    retained = [str(label) for label in labels if str(label) not in dropped]
    scores["cluster_equal_retained"] = np.mean([cluster_scores[lab] for lab in retained], axis=0)
    scores["cluster_equal_all9"] = np.mean([cluster_scores[lab] for lab in labels], axis=0)

    meta = {
        "reps": reps,
        "weights": {k: float(weights[k]) for k in reps},
        "intercept": intercept,
        "cluster_members": {lab: list(members[lab]) for lab in labels},
        "dropped_clusters": sorted(dropped, key=int),
        "retained_clusters": retained,
    }
    return scores, meta


def _compare(base: dict[str, list[float]], cand: dict[str, list[float]]) -> dict[str, Any]:
    dates = sorted(set(base) & set(cand))
    diffs = {d: [cand[d][0] - base[d][0]] for d in dates}
    stats = block_bootstrap_stats(diffs, block_len=BLOCK_LEN, n_bootstrap=N_BOOTSTRAP, seed=SEED)
    return {
        "mean_pp": _pct(stats["mean"], 2),
        "ci95_pp": [_pct(stats["ci95"][0], 2), _pct(stats["ci95"][1], 2)],
        "p_gt0": stats["p_gt0"],
        "p_lt0": stats["p_lt0"],
        "n_days": stats["n_days"],
        "block_len": stats["block_len"],
    }


def _main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Full-sample composite / cluster benchmark")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_full_sample_composite.json"))
    args = parser.parse_args(argv)

    dates, codes, ret, b, U, x, regime, days = _load_data()
    v3 = _load_json(V3_CACHE)
    scores, model_meta = _build_scores(x, v3)

    evaluated: dict[str, Any] = {}
    for key, score in scores.items():
        evaluated[key] = _eval_score(score, days, ret, b, U)

    # primary + secondary comparisons vs ma60
    comparisons: dict[str, Any] = {}
    for key in PRIMARY + SECONDARY:
        comparisons[key] = {
            "full": _compare(evaluated["ma60"]["daily_full"], evaluated[key]["daily_full"]),
            "oos": _compare(evaluated["ma60"]["daily_oos"], evaluated[key]["daily_oos"]),
        }
    full_ps = [comparisons[k]["full"]["p_gt0"] for k in PRIMARY]
    oos_ps = [comparisons[k]["oos"]["p_gt0"] for k in PRIMARY]
    full_q = bh_fdr(full_ps)
    oos_q = bh_fdr(oos_ps)
    for key, qf, qo in zip(PRIMARY, full_q, oos_q):
        comparisons[key]["full"]["q_bh"] = qf
        comparisons[key]["oos"]["q_bh"] = qo
    for key in SECONDARY:
        comparisons[key]["full"]["q_bh"] = None
        comparisons[key]["oos"]["q_bh"] = None

    clusters = {
        str(label): {
            "retained": str(label) not in set(model_meta["dropped_clusters"]),
            "n_members": len(model_meta["cluster_members"][str(label)]),
            "members": model_meta["cluster_members"][str(label)],
            "summary": {
                "full": evaluated[f"cluster_{label}"]["full"],
                "2026": evaluated[f"cluster_{label}"]["year"]["2026"],
            },
        }
        for label in sorted(model_meta["cluster_members"], key=int)
    }

    meta = {
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "preregistration": PREREG,
        "v3_cache": str(V3_CACHE),
        "v3_verdict": v3.get("verdict"),
        "n_rows": int(len(dates)),
        "n_days": len(days),
        "date_start": min(d["date"] for d in days),
        "date_end": max(d["date"] for d in days),
        "k": K,
        "cost": COST,
        "block_len": BLOCK_LEN,
        "n_bootstrap": N_BOOTSTRAP,
        "seed": SEED,
        "primary": list(PRIMARY),
        "secondary": list(SECONDARY),
        "factor_count": len(WEIGHTED_KEYS),
        "model": model_meta,
        "status": "not_production",
    }
    # strip daily series from JSON but keep summaries
    scores_out = {
        key: {k: v for k, v in ev.items() if k not in ("daily_full", "daily_oos")}
        for key, ev in evaluated.items()
        if key in (("ma60",) + PRIMARY + SECONDARY + tuple(f"cluster_{lab}" for lab in model_meta["cluster_members"]))
    }
    out = {
        "meta": meta,
        "comparisons": comparisons,
        "scores": scores_out,
        "clusters": clusters,
        "status": "not_production",
    }

    print("=== Full-sample composite / cluster benchmark ===")
    print(f"rows={len(dates)} days={len(days)} range={meta['date_start']}~{meta['date_end']} "
          f"V3_verdict={v3.get('verdict', {}).get('passed')}")
    print("\n=== Primary family vs ma60 (full | 2026) ===")
    print(f"{'score':28s} {'full prec':>9s} {'2026 prec':>9s} {'diff full':>9s} {'CI full':>16s} {'p':>6s} {'q':>6s} "
          f"{'diff 2026':>9s} {'CI 2026':>16s} {'p':>6s} {'q':>6s} {'Y&S ex':>8s} {'Y&S oos':>8s}")
    for key in PRIMARY:
        s = evaluated[key]
        c = comparisons[key]
        print(
            f"{key:28s} {_fmt(s['full']['precision30']):>9s} {_fmt(s['year']['2026']['precision30']):>9s} "
            f"{_fmt(c['full']['mean_pp']):>9s} {str(c['full']['ci95_pp']):>16s} {_fmt(c['full']['p_gt0']):>6s} {_fmt(c['full']['q_bh']):>6s} "
            f"{_fmt(c['oos']['mean_pp']):>9s} {str(c['oos']['ci95_pp']):>16s} {_fmt(c['oos']['p_gt0']):>6s} {_fmt(c['oos']['q_bh']):>6s} "
            f"{_fmt(s['full']['ys_net_excess']):>8s} {_fmt(s['full']['ys_oos']):>8s}"
        )

    print("\n=== Secondary ===")
    for key in SECONDARY:
        s = evaluated[key]
        c = comparisons[key]
        print(
            f"{key:28s} full={_fmt(s['full']['precision30'])} 2026={_fmt(s['year']['2026']['precision30'])} "
            f"diff={_fmt(c['full']['mean_pp'])} CI={c['full']['ci95_pp']} p={_fmt(c['full']['p_gt0'])}"
        )

    print("\n=== Clusters (full | 2026) ===")
    print(f"{'cluster':8s} {'ret':4s} {'n':>3s} {'full prec':>9s} {'2026 prec':>9s} {'rankIC':>7s} {'Y&S ex':>8s} {'Y&S oos':>8s}")
    for label in sorted(clusters, key=int):
        c = clusters[label]
        s = c["summary"]["full"]
        y = c["summary"]["2026"]
        print(
            f"{label:8s} {str(c['retained']):4s} {c['n_members']:3d} {_fmt(s['precision30']):>9s} {_fmt(y['precision30']):>9s} "
            f"{_fmt(s['rank_ic']):>7s} {_fmt(s['ys_net_excess']):>8s} {_fmt(s['ys_oos']):>8s}"
        )

    print("\nV3 verdict:", v3.get("verdict"))
    print("2026 for v3_logit is post-hoc (V3 holdout reuse), not fresh OOS.")
    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\njson -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
