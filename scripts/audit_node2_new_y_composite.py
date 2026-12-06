#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 新 Y 复合（离线只读，不切生产）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_NEW_Y_COMPOSITE_PREREGISTRATION_20261127.md`

只复用 V3 的 9 簇成员表；不复用 V3 的 reps/weights/IC/holdout。
- 新 Y = 每日 U5 top30；
- train 2024-07-17~2025-12-31（356 日）；OOS 2026-01-01~2026-11-02（199 日）；
- Primary: 9 簇均值特征；Secondary: 9 个 train-only 新 Y 代表；
- 非负 logistic + L2；λ 只用 train 时间序列 CV 选；OOS 不参与选择。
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
from scipy.stats import spearmanr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import bh_fdr  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import (  # noqa: E402
    OOS_START,
    _fmt,
    _load_data,
)
from scripts.audit_node2_full_sample_composite import (  # noqa: E402
    V3_CACHE,
    _build_scores,
    _compare,
    _eval_score,
)
from scripts.audit_node2_weighted_composite import (  # noqa: E402
    WEIGHTED_KEYS,
    fit_weighted_logistic,
)
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

K = 30
COST = 0.002
TRAIN_END = "2025-12-31"
LAMBDA_GRID = (0.01, 0.1, 1.0, 10.0)
CV_FRACS = (0.40, 0.55, 0.70, 0.85)
CV_VAL_FRAC = 0.15
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_NEW_Y_COMPOSITE_PREREGISTRATION_20261127.md"


def _class_weights(y: np.ndarray) -> np.ndarray:
    y = np.asarray(y, dtype=float)
    pos = float(y.sum())
    neg = float(len(y) - pos)
    w = np.empty(len(y), dtype=float)
    w[y == 1] = 0.5 / pos if pos > 0 else 0.0
    w[y == 0] = 0.5 / neg if neg > 0 else 0.0
    return w


def _rows(days: list[dict[str, Any]]) -> np.ndarray:
    if not days:
        return np.empty(0, dtype=int)
    return np.concatenate([d["rows"] for d in days]).astype(int)


def _labels_for(days: list[dict[str, Any]], total: int) -> np.ndarray:
    y = np.zeros(total, dtype=np.int8)
    for d in days:
        y[list(d["y_set"])] = 1
    return y


def _score_prec(score: np.ndarray, days: list[dict[str, Any]]) -> Optional[float]:
    vals: list[float] = []
    for d in days:
        rows = d["rows"]
        s = score[rows]
        if len(rows) < K:
            continue
        top = rows[np.argsort(-s)[:K]]
        hit = sum(1 for i in top.tolist() if int(i) in d["y_set"])
        vals.append(hit / K)
    return round(float(mean(vals)), 4) if vals else None


def _cv_model(features: np.ndarray, y: np.ndarray, train_days: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(train_days)
    results: dict[float, dict[str, Any]] = {}
    for lam in LAMBDA_GRID:
        fold_precs: list[float] = []
        fold_info: list[dict[str, Any]] = []
        for frac in CV_FRACS:
            cut = int(round(n * frac))
            end = min(n, int(round(n * (frac + CV_VAL_FRAC))))
            if cut < 20 or end <= cut:
                continue
            tr_days = train_days[:cut]
            val_days = train_days[cut:end]
            tr_rows = _rows(tr_days)
            val_rows = _rows(val_days)
            if len(tr_rows) == 0 or len(val_rows) == 0:
                continue
            fit = fit_weighted_logistic(
                features[tr_rows], y[tr_rows], _class_weights(y[tr_rows]), lam,
            )
            score = features @ fit["weights"] + fit["intercept"]
            p = _score_prec(score, val_days)
            if p is None:
                continue
            fold_precs.append(p)
            fold_info.append({
                "train_days": len(tr_days),
                "val_days": len(val_days),
                "precision30": round(p * 100.0, 3),
            })
        results[lam] = {
            "mean_precision30": round(float(mean(fold_precs)) * 100.0, 3) if fold_precs else None,
            "folds": fold_info,
        }
    valid = [(lam, r["mean_precision30"]) for lam, r in results.items() if r["mean_precision30"] is not None]
    if not valid:
        chosen = LAMBDA_GRID[0]
    else:
        chosen = max(valid, key=lambda t: (t[1], -t[0]))[0]
    return {"results": {str(k): v for k, v in results.items()}, "chosen_lambda": chosen}


def _select_reps(
    x: np.ndarray,
    U: np.ndarray,
    train_days: list[dict[str, Any]],
    members: dict[str, list[str]],
) -> tuple[dict[str, str], dict[str, Any]]:
    idx = {k: i for i, k in enumerate(WEIGHTED_KEYS)}
    reps: dict[str, str] = {}
    detail: dict[str, Any] = {}
    for cluster, keys in members.items():
        scores: dict[str, list[float]] = defaultdict(list)
        for key in keys:
            fi = idx[key]
            for d in train_days:
                rows = d["rows"]
                ok = np.isfinite(U[rows])
                if int(ok.sum()) < 3:
                    continue
                vals = x[rows, fi][ok]
                u = U[rows][ok]
                if np.std(vals) == 0.0 or np.std(u) == 0.0:
                    continue
                rho = spearmanr(vals, u).correlation
                if np.isfinite(rho):
                    scores[key].append(float(rho))
        means = {k: round(float(mean(v)), 5) for k, v in scores.items() if v}
        if not means:
            reps[cluster] = keys[0]
            detail[cluster] = {"rep": keys[0], "mean_ic": None, "candidates": {}}
            continue
        rep = max(means, key=lambda k: (means[k], k))
        reps[cluster] = rep
        detail[cluster] = {
            "rep": rep,
            "mean_ic": means[rep],
            "candidates": dict(sorted(means.items(), key=lambda kv: (-kv[1], kv[0]))),
        }
    return reps, detail


def _fit_model(
    features: np.ndarray,
    y: np.ndarray,
    train_days: list[dict[str, Any]],
    lam: float,
) -> dict[str, Any]:
    rows = _rows(train_days)
    fit = fit_weighted_logistic(features[rows], y[rows], _class_weights(y[rows]), lam)
    score = features @ fit["weights"] + fit["intercept"]
    return {
        "weights": {k: round(float(v), 6) for k, v in zip(range(features.shape[1]), fit["weights"])},
        "intercept": round(float(fit["intercept"]), 6),
        "score": score,
        "n_train_rows": int(len(rows)),
        "n_pos": int(y[rows].sum()),
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="New-Y cluster composite")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_new_y_composite.json"))
    args = parser.parse_args(argv)

    dates, codes, ret, b, U, x, regime, days = _load_data()
    train_days = [d for d in days if d["date"] <= TRAIN_END]
    oos_days = [d for d in days if d["date"] >= OOS_START]
    y = _labels_for(days, len(dates))
    if not train_days or not oos_days:
        raise SystemExit("no train/oos days")

    v3 = _load_json(V3_CACHE)
    members = {str(k): list(v) for k, v in v3["final"]["cluster_members"].items()}
    labels = sorted(members, key=lambda v: int(v))
    idx = {k: i for i, k in enumerate(WEIGHTED_KEYS)}
    for keys in members.values():
        for key in keys:
            if key not in idx:
                raise SystemExit(f"missing factor {key}")

    # Primary: 9 cluster means
    Z_cluster = np.column_stack([
        x[:, [idx[k] for k in members[lab]]].mean(axis=1)
        for lab in labels
    ]).astype(float)

    # Secondary: 9 train-only new-Y reps
    reps, rep_detail = _select_reps(x, U, train_days, members)
    rep_keys = [reps[lab] for lab in labels]
    Z_rep = x[:, [idx[k] for k in rep_keys]].astype(float)

    models: dict[str, Any] = {}
    for name, features in (("newY_cluster9", Z_cluster), ("newY_rep9", Z_rep)):
        cv = _cv_model(features, y, train_days)
        fit = _fit_model(features, y, train_days, cv["chosen_lambda"])
        models[name] = {
            "features": features,
            "cv": cv,
            "fit": fit,
            "feature_names": labels if name == "newY_cluster9" else rep_keys,
        }

    # reference scores from existing x / V3
    ref_scores, _ = _build_scores(x, v3)
    ref_scores["ma60"] = x[:, idx["c_ma60_bias"]]
    ref_scores["c_mom10"] = x[:, idx["c_mom10"]]
    eval_scores: dict[str, np.ndarray] = {
        "ma60": ref_scores["ma60"],
        "c_mom10": ref_scores["c_mom10"],
        "v3_logit": ref_scores["v3_logit"],
        "cluster_equal_retained": ref_scores["cluster_equal_retained"],
    }
    for name, m in models.items():
        eval_scores[name] = m["fit"]["score"]

    evaluated: dict[str, Any] = {}
    for name, score in eval_scores.items():
        evaluated[name] = _eval_score(score, days, ret, b, U)

    family = ("newY_cluster9", "newY_rep9")
    comparisons: dict[str, Any] = {}
    for name in family:
        comparisons[name] = {
            "full": _compare(evaluated["ma60"]["daily_full"], evaluated[name]["daily_full"]),
            "oos": _compare(evaluated["ma60"]["daily_oos"], evaluated[name]["daily_oos"]),
        }
    full_ps = [comparisons[n]["full"]["p_gt0"] for n in family]
    oos_ps = [comparisons[n]["oos"]["p_gt0"] for n in family]
    full_q = bh_fdr(full_ps)
    oos_q = bh_fdr(oos_ps)
    for name, qf, qo in zip(family, full_q, oos_q):
        comparisons[name]["full"]["q_bh"] = qf
        comparisons[name]["oos"]["q_bh"] = qo

    # reference comparison, descriptive
    for name in ("c_mom10", "v3_logit", "cluster_equal_retained"):
        comparisons[name] = {
            "full": _compare(evaluated["ma60"]["daily_full"], evaluated[name]["daily_full"]),
            "oos": _compare(evaluated["ma60"]["daily_oos"], evaluated[name]["daily_oos"]),
        }
        comparisons[name]["full"]["q_bh"] = None
        comparisons[name]["oos"]["q_bh"] = None

    meta = {
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "preregistration": PREREG,
        "v3_clusters_only": True,
        "v3_cache": str(V3_CACHE),
        "n_rows": int(len(dates)),
        "n_days": len(days),
        "date_start": min(d["date"] for d in days),
        "date_end": max(d["date"] for d in days),
        "train_days": len(train_days),
        "oos_days": len(oos_days),
        "train_start": train_days[0]["date"],
        "train_end": train_days[-1]["date"],
        "oos_start": oos_days[0]["date"],
        "oos_end": oos_days[-1]["date"],
        "k": K,
        "lambda_grid": list(LAMBDA_GRID),
        "cv_fracs": list(CV_FRACS),
        "cv_val_frac": CV_VAL_FRAC,
        "cluster_labels": labels,
        "cluster_sizes": {lab: len(members[lab]) for lab in labels},
        "rep_keys": rep_keys,
        "rep_detail": rep_detail,
        "models": {
            name: {
                "feature_names": m["feature_names"],
                "chosen_lambda": m["cv"]["chosen_lambda"],
                "cv": m["cv"],
                "weights": m["fit"]["weights"],
                "intercept": m["fit"]["intercept"],
                "n_train_rows": m["fit"]["n_train_rows"],
                "n_pos": m["fit"]["n_pos"],
            }
            for name, m in models.items()
        },
        "status": "not_production",
    }
    out = {
        "meta": meta,
        "comparisons": comparisons,
        "scores": {
            name: {k: v for k, v in ev.items() if k not in ("daily_full", "daily_oos")}
            for name, ev in evaluated.items()
        },
        "status": "not_production",
    }

    print("=== New-Y composite (reuse V3 clusters only) ===")
    print(f"days={len(days)} train={len(train_days)} oos={len(oos_days)} range={meta['date_start']}~{meta['date_end']}")
    for name in family:
        m = meta["models"][name]
        print(f"\n[{name}] lambda={m['chosen_lambda']} weights={m['weights']} intercept={m['intercept']}")
        print("CV:", {k: v["mean_precision30"] for k, v in m["cv"]["results"].items()})
        if name == "newY_rep9":
            print("reps:", rep_keys)
    print(f"\n{'score':28s} {'full':>7s} {'train':>7s} {'oos':>7s} {'oos Δ':>8s} {'CI oos':>16s} {'p_lt0':>7s} {'q':>6s} {'Y&S ex':>8s} {'Y&S oos':>8s}")
    for name in family + ("ma60", "c_mom10", "v3_logit", "cluster_equal_retained"):
        s = evaluated[name]
        c = comparisons.get(name)
        if c is None:
            print(f"{name:28s} {_fmt(s['full']['precision30']):>7s} {_fmt(s['phase']['train']['precision30']):>7s} "
                  f"{_fmt(s['phase']['oos']['precision30']):>7s} {'-':>8s} {'-':>16s} {'-':>7s} {'-':>6s} "
                  f"{_fmt(s['full']['ys_net_excess']):>8s} {_fmt(s['full']['ys_oos']):>8s}")
            continue
        print(f"{name:28s} {_fmt(s['full']['precision30']):>7s} {_fmt(s['phase']['train']['precision30']):>7s} "
              f"{_fmt(s['phase']['oos']['precision30']):>7s} {_fmt(c['oos']['mean_pp']):>8s} {str(c['oos']['ci95_pp']):>16s} "
              f"{_fmt(c['oos']['p_lt0']):>7s} {_fmt(c['oos']['q_bh']):>6s} "
              f"{_fmt(s['full']['ys_net_excess']):>8s} {_fmt(s['full']['ys_oos']):>8s}")

    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\njson -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
