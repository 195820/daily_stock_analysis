#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 新 Y 复合 v2：修正 CV purge + Y 口径（离线只读）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_NEW_Y_COMPOSITE_V2_PREREGISTRATION_20261127.md`

与原 `audit_node2_new_y_composite.py` 的差异：
- 目标显式化：`u5_top30`（primary）、`quiet5`、`abs5`；
- CV/最终训练 purge/embargo = 5 个交易日；
- rep9 的代表在每折训练段内重选（嵌套），最终代表只用 purge 后的 train；
- 每个 target 独立评估同 target 的 ma60；不把不同 target 的 ma60 混读。

不切生产、不写 DB/归档、不搜索新因子/簇/阈值。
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

from scripts.audit_node2_full_sample_factor_panel import (  # noqa: E402
    OOS_START,
    _blank,
    _fmt,
    _load_data,
    _split_keys,
    _summ,
)
from scripts.audit_node2_full_sample_composite import (  # noqa: E402
    V3_CACHE,
    _build_scores,
    _compare,
)
from scripts.audit_node2_new_y_composite import (  # noqa: E402
    _class_weights,
    _fit_model,
    _rows,
    _score_prec,
    _select_reps,
)
from scripts.audit_node2_single_ranking_lane import DATASET_CACHE  # noqa: E402
from scripts.audit_node2_weighted_composite import (  # noqa: E402
    WEIGHTED_KEYS,
    fit_weighted_logistic,
)
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

K = 30
COST = 0.002
TRAIN_END = "2025-12-31"
PURGE_DAYS = 5
LAMBDA_GRID = (0.01, 0.1, 1.0, 10.0)
CV_FRACS = (0.40, 0.55, 0.70, 0.85)
CV_VAL_FRAC = 0.15
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_NEW_Y_COMPOSITE_V2_PREREGISTRATION_20261127.md"
TARGETS = ("u5_top30", "quiet5", "abs5")


def _target_days(
    days: list[dict[str, Any]],
    target: str,
    labels: dict[str, np.ndarray],
) -> list[dict[str, Any]]:
    """按 target 重写 y_set；u5_top30 直接复用 full panel 的 days。"""
    if target == "u5_top30":
        return days
    arr = labels[target]
    out: list[dict[str, Any]] = []
    for day in days:
        rows = day["rows"]
        # controls: -1 是缺失，不能当负例；只保留有标签的行。
        valid_rows = rows[arr[rows] >= 0]
        positive = set(int(i) for i in valid_rows if int(arr[i]) == 1)
        if not positive:
            continue
        d = dict(day)
        d["rows"] = valid_rows
        d["y_set"] = positive
        d["y_rows"] = np.asarray(sorted(positive), dtype=int)
        # controls 不重算 S；避免把 U5 的 S 冒充为 control 的 S。
        d["s"] = {}
        out.append(d)
    return out


def _fit_score(features: np.ndarray, y: np.ndarray, rows: np.ndarray, lam: float) -> np.ndarray:
    fit = fit_weighted_logistic(features[rows], y[rows], _class_weights(y[rows]), lam)
    return features @ fit["weights"] + fit["intercept"]


def _cv_fixed(
    features: np.ndarray,
    y: np.ndarray,
    train_days: list[dict[str, Any]],
    *,
    purge: int,
) -> dict[str, Any]:
    """cluster9 的嵌套 λ CV；每折训练段末端 purge。"""
    n = len(train_days)
    results: dict[float, dict[str, Any]] = {}
    for lam in LAMBDA_GRID:
        fold_precs: list[float] = []
        folds: list[dict[str, Any]] = []
        for frac in CV_FRACS:
            cut = int(round(n * frac))
            end = min(n, int(round(n * (frac + CV_VAL_FRAC))))
            tr_end = max(0, cut - purge)
            tr_days = train_days[:tr_end]
            val_days = train_days[cut:end]
            if len(tr_days) < 20 or not val_days:
                continue
            tr_rows = _rows(tr_days)
            val_rows = _rows(val_days)
            if len(tr_rows) == 0 or len(val_rows) == 0:
                continue
            score = _fit_score(features, y, tr_rows, lam)
            p = _score_prec(score, val_days)
            if p is None:
                continue
            fold_precs.append(p)
            folds.append({"train_days": len(tr_days), "val_days": len(val_days), "precision30": round(p * 100.0, 3)})
        results[lam] = {
            "mean_precision30": round(float(mean(fold_precs)) * 100.0, 3) if fold_precs else None,
            "folds": folds,
        }
    valid = [(lam, r["mean_precision30"]) for lam, r in results.items() if r["mean_precision30"] is not None]
    chosen = max(valid, key=lambda t: (t[1], -t[0]))[0] if valid else LAMBDA_GRID[0]
    return {"results": {str(k): v for k, v in results.items()}, "chosen_lambda": chosen}


def _cv_rep(
    x: np.ndarray,
    y: np.ndarray,
    U_sel: np.ndarray,
    members: dict[str, list[str]],
    train_days: list[dict[str, Any]],
    *,
    purge: int,
) -> dict[str, Any]:
    """rep9 的嵌套 CV：每折用该折训练段重选代表，再选 λ。"""
    idx = {k: i for i, k in enumerate(WEIGHTED_KEYS)}
    labels = sorted(members, key=lambda v: int(v))
    n = len(train_days)
    results: dict[float, dict[str, Any]] = {}
    for lam in LAMBDA_GRID:
        fold_precs: list[float] = []
        folds: list[dict[str, Any]] = []
        for frac in CV_FRACS:
            cut = int(round(n * frac))
            end = min(n, int(round(n * (frac + CV_VAL_FRAC))))
            tr_end = max(0, cut - purge)
            tr_days = train_days[:tr_end]
            val_days = train_days[cut:end]
            if len(tr_days) < 20 or not val_days:
                continue
            reps, _ = _select_reps(x, U_sel, tr_days, members)
            keys = [reps[lab] for lab in labels]
            features = x[:, [idx[k] for k in keys]].astype(float)
            tr_rows = _rows(tr_days)
            val_rows = _rows(val_days)
            if len(tr_rows) == 0 or len(val_rows) == 0:
                continue
            score = _fit_score(features, y, tr_rows, lam)
            p = _score_prec(score, val_days)
            if p is None:
                continue
            fold_precs.append(p)
            folds.append({
                "train_days": len(tr_days),
                "val_days": len(val_days),
                "precision30": round(p * 100.0, 3),
                "reps": keys,
            })
        results[lam] = {
            "mean_precision30": round(float(mean(fold_precs)) * 100.0, 3) if fold_precs else None,
            "folds": folds,
        }
    valid = [(lam, r["mean_precision30"]) for lam, r in results.items() if r["mean_precision30"] is not None]
    chosen = max(valid, key=lambda t: (t[1], -t[0]))[0] if valid else LAMBDA_GRID[0]
    return {"results": {str(k): v for k, v in results.items()}, "chosen_lambda": chosen}


def _eval_target(
    score: np.ndarray,
    days: list[dict[str, Any]],
    ret: np.ndarray,
    b: np.ndarray,
    U_sel: np.ndarray,
    *,
    include_ys: bool,
) -> dict[str, Any]:
    """target-specific evaluation；controls 不报 Y&S/IC 时保持 None。"""
    acc: dict[str, dict[str, Any]] = defaultdict(_blank)
    daily_full: dict[str, list[float]] = {}
    daily_oos: dict[str, list[float]] = {}
    for day in days:
        rows = day["rows"]
        y_set: set[int] = day["y_set"]
        if not y_set:
            continue
        vals = score[rows]
        order = np.argsort(-vals)[:K]
        top = rows[order]
        hits = [int(i) for i in top.tolist() if int(i) in y_set]
        hit = len(hits)
        prec = hit / K
        rec = hit / len(y_set)
        daily_full[day["date"]] = [prec]
        if day["date"] >= OOS_START:
            daily_oos[day["date"]] = [prec]
        ic = None
        ok = np.isfinite(U_sel[rows])
        if int(ok.sum()) >= 3:
            from scipy.stats import spearmanr
            rho = spearmanr(vals[ok], U_sel[rows][ok]).correlation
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
            if include_ys:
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


def _run_target(
    target: str,
    days: list[dict[str, Any]],
    x: np.ndarray,
    ret: np.ndarray,
    b: np.ndarray,
    U: np.ndarray,
    v3: dict[str, Any],
    members: dict[str, list[str]],
    *,
    purge: int,
) -> dict[str, Any]:
    labels = sorted(members, key=lambda v: int(v))
    idx = {k: i for i, k in enumerate(WEIGHTED_KEYS)}
    y = np.zeros(len(x), dtype=np.int8)
    for d in days:
        y[list(d["y_set"])] = 1

    train_days = [d for d in days if d["date"] <= TRAIN_END]
    oos_days = [d for d in days if d["date"] >= OOS_START]
    if not train_days or not oos_days:
        raise SystemExit(f"{target}: no train/oos days")
    train_fit_days = train_days[:-purge] if len(train_days) > purge else train_days
    if not train_fit_days:
        raise SystemExit(f"{target}: empty purged train")
    U_sel = U if target == "u5_top30" else y.astype(float)

    Z_cluster = np.column_stack([
        x[:, [idx[k] for k in members[lab]]].mean(axis=1)
        for lab in labels
    ]).astype(float)

    cv_cluster = _cv_fixed(Z_cluster, y, train_days, purge=purge)
    fit_cluster = _fit_model(Z_cluster, y, train_fit_days, cv_cluster["chosen_lambda"])

    cv_rep = _cv_rep(x, y, U_sel, members, train_days, purge=purge)
    reps_final, rep_detail = _select_reps(x, U_sel, train_fit_days, members)
    rep_keys = [reps_final[lab] for lab in labels]
    Z_rep = x[:, [idx[k] for k in rep_keys]].astype(float)
    fit_rep = _fit_model(Z_rep, y, train_fit_days, cv_rep["chosen_lambda"])

    ref_scores, _ = _build_scores(x, v3)
    ref_scores["ma60"] = x[:, idx["c_ma60_bias"]]
    eval_scores: dict[str, np.ndarray] = {
        "ma60": ref_scores["ma60"],
        "c_mom10": ref_scores["c_mom10"],
        "v3_logit": ref_scores["v3_logit"],
        "cluster_equal_retained": ref_scores["cluster_equal_retained"],
        "cluster9": fit_cluster["score"],
        "rep9": fit_rep["score"],
    }
    include_ys = target == "u5_top30"
    evaluated: dict[str, Any] = {}
    for name, score in eval_scores.items():
        evaluated[name] = _eval_target(
            score, days, ret, b, U_sel, include_ys=include_ys,
        )

    family = ("cluster9", "rep9")
    comparisons: dict[str, Any] = {}
    for name in family:
        comparisons[name] = {
            "full": _compare(evaluated["ma60"]["daily_full"], evaluated[name]["daily_full"]),
            "oos": _compare(evaluated["ma60"]["daily_oos"], evaluated[name]["daily_oos"]),
        }
    return {
        "meta": {
            "target": target,
            "target_definition": {
                "u5_top30": "daily U5 top30 (U5 = 5d excess / 20d vol / sqrt5)",
                "quiet5": "T+5 abs return >=8% and no single-day close-to-close >=4% in T+1..T+5",
                "abs5": "T+5 abs return >=8%",
            }[target],
            "purge_days": purge,
            "train_days": len(train_days),
            "train_fit_days": len(train_fit_days),
            "oos_days": len(oos_days),
            "train_start": train_days[0]["date"],
            "train_end": train_days[-1]["date"],
            "oos_start": oos_days[0]["date"],
            "oos_end": oos_days[-1]["date"],
            "cluster_labels": labels,
            "cluster_sizes": {lab: len(members[lab]) for lab in labels},
            "rep_keys": rep_keys,
            "rep_detail": rep_detail,
            "cv_cluster": {"chosen_lambda": cv_cluster["chosen_lambda"], "results": cv_cluster["results"]},
            "cv_rep": {"chosen_lambda": cv_rep["chosen_lambda"], "results": cv_rep["results"]},
            "include_ys": include_ys,
            "status": "not_production",
        },
        "models": {
            "cluster9": {
                "chosen_lambda": cv_cluster["chosen_lambda"],
                "weights": fit_cluster["weights"],
                "intercept": fit_cluster["intercept"],
                "n_train_rows": fit_cluster["n_train_rows"],
                "n_pos": fit_cluster["n_pos"],
            },
            "rep9": {
                "chosen_lambda": cv_rep["chosen_lambda"],
                "weights": fit_rep["weights"],
                "intercept": fit_rep["intercept"],
                "n_train_rows": fit_rep["n_train_rows"],
                "n_pos": fit_rep["n_pos"],
            },
        },
        "evaluated": {
            name: {k: v for k, v in ev.items() if k not in ("daily_full", "daily_oos")}
            for name, ev in evaluated.items()
        },
        "comparisons": comparisons,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 new-Y composite v2 (purged CV + explicit targets)")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_new_y_composite_v2.json"))
    parser.add_argument("--targets", default="u5_top30,quiet5,abs5")
    parser.add_argument("--purge-days", type=int, default=PURGE_DAYS)
    args = parser.parse_args(argv)

    targets = [t.strip() for t in args.targets.split(",") if t.strip()]
    bad = [t for t in targets if t not in TARGETS]
    if bad:
        raise SystemExit(f"invalid targets: {bad}")
    if args.purge_days < 0:
        raise SystemExit("purge-days must be >= 0")

    dates, codes, ret, b, U, x, regime, days = _load_data()
    z = np.load(DATASET_CACHE, allow_pickle=False)
    labels = {
        "quiet5": z["quiet5"].astype(int),
        "abs5": z["abs5"].astype(int),
    }
    if len(labels["quiet5"]) != len(x) or len(labels["abs5"]) != len(x):
        raise SystemExit("label length mismatch")

    v3 = _load_json(V3_CACHE)
    members = {str(k): list(v) for k, v in v3["final"]["cluster_members"].items()}

    out: dict[str, Any] = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": PREREG,
            "n_rows": int(len(x)),
            "n_days_full": len(days),
            "k": K,
            "purge_days": int(args.purge_days),
            "v3_clusters_only": True,
            "v3_cache": str(V3_CACHE),
            "dataset_cache": str(DATASET_CACHE),
            "status": "not_production",
        },
        "targets": {},
    }

    for target in targets:
        target_days = _target_days(days, target, labels)
        if not target_days:
            raise SystemExit(f"{target}: no target days")
        # u5 y_set must remain exactly K; control can be variable.
        if target == "u5_top30" and any(len(d["y_set"]) != K for d in target_days):
            raise SystemExit("u5_top30 target is not exactly K per day")
        result = _run_target(
            target, target_days, x, ret, b, U, v3, members,
            purge=int(args.purge_days),
        )
        result["meta"]["n_days_full"] = len(target_days)
        out["targets"][target] = result

    Path(args.json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.json).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== Node 2 new-Y composite v2 (purged CV) ===")
    for target, res in out["targets"].items():
        m = res["meta"]
        print(f"\n[{target}] days={m['n_days_full']} train={m['train_days']} fit={m['train_fit_days']} oos={m['oos_days']} purge={m['purge_days']}")
        print(f"  lambda cluster={m['cv_cluster']['chosen_lambda']} rep={m['cv_rep']['chosen_lambda']}")
        for name in ("cluster9", "rep9", "ma60", "c_mom10", "v3_logit", "cluster_equal_retained"):
            e = res["evaluated"][name]
            c = res["comparisons"].get(name)
            delta = f"{c['oos']['mean_pp']:+.2f}pp CI[{c['oos']['ci95_pp'][0]:+.2f},{c['oos']['ci95_pp'][1]:+.2f}]" if c else "-"
            print(
                f"  {name:26s} full={_fmt(e['full']['precision30']):>7s} "
                f"oos={_fmt(e['phase']['oos']['precision30']):>7s} "
                f"full_rec={_fmt(e['full']['recall30']):>7s} "
                f"oos_rec={_fmt(e['phase']['oos']['recall30']):>7s} "
                f"oosΔ={delta}"
            )
    print(f"\nwrote {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
