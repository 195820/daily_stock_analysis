#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 single-model capacity control (offline).

预注册:`docs/got/archive/node2_node6/GOT_NODE2_CAPACITY_PREREGISTRATION_20261130.md`
- 77 units (dedup77); same rows/folds/labels;
- depth 3/5/6, 200/800 trees, explicit max_leaf_nodes, l2/min_samples_leaf controls.
统一每日 Top-K=100/150;不切生产。
"""
from __future__ import annotations

import argparse
import json
import sys
import warnings
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.audit_node2_canonical_dedup import _build_new_factors  # noqa: E402
from scripts.audit_node2_canonical_supervised import _build_group_scores  # noqa: E402
from scripts.audit_node2_canonical_model_screen import _sw  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import _load_data  # noqa: E402
from scripts.audit_node2_recall_gate import (  # noqa: E402
    DEDUP,
    EMBARGO,
    N_FOLDS,
    OOS_END,
    OOS_START,
    TRAIN_END,
    TRAIN_START,
)

warnings.filterwarnings("ignore")
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_capacity.json"
REMOVE = ("c_reversal_5", "vwap_dev20", "breadth_price_divergence_5")

VARIANTS: dict[str, dict[str, Any]] = {
    "base77": {"depth": 3, "it": 200, "leaves": 31, "l2": 1.0, "min_leaf": 20},
    "d5_200": {"depth": 5, "it": 200, "leaves": None, "l2": 1.0, "min_leaf": 20},
    "d5_800": {"depth": 5, "it": 800, "leaves": None, "l2": 1.0, "min_leaf": 20},
    "d6_800": {"depth": 6, "it": 800, "leaves": None, "l2": 1.0, "min_leaf": 20},
    "d3_800": {"depth": 3, "it": 800, "leaves": 31, "l2": 1.0, "min_leaf": 20},
    "d5_800_reg": {"depth": 5, "it": 800, "leaves": None, "l2": 10.0, "min_leaf": 50},
}


def _fit(X: np.ndarray, y: np.ndarray, cfg: dict[str, Any]) -> HistGradientBoostingClassifier:
    clf = HistGradientBoostingClassifier(
        max_depth=int(cfg["depth"]),
        learning_rate=float(cfg.get("lr", 0.05)),
        max_iter=int(cfg["it"]),
        max_leaf_nodes=cfg["leaves"],
        l2_regularization=float(cfg["l2"]),
        min_samples_leaf=int(cfg["min_leaf"]),
        early_stopping=False,
        random_state=42,
        max_features=1.0,
    )
    clf.fit(X, y, sample_weight=_sw(y))
    return clf


def _daily_recall(
    prob: np.ndarray,
    day_list: list[dict[str, Any]],
    k: int,
    codes: np.ndarray,
    valid: np.ndarray,
) -> dict[str, float]:
    out: dict[str, float] = {}
    for d in day_list:
        rows = np.asarray(d["rows"], dtype=int)
        rr = rows[valid[rows] & np.isfinite(prob[rows])]
        if len(rr) < k:
            continue
        top = sorted(rr.tolist(), key=lambda i: (-float(prob[i]), str(codes[i])))[:k]
        y = d["y_set"]
        out[str(d["date"])] = sum(1 for i in top if i in y) / float(len(y))
    return out


def _mean(vals: Any) -> Optional[float]:
    vals = list(vals)
    return round(float(np.mean(vals)), 6) if vals else None


def _monthly(daily: dict[str, float]) -> dict[str, float]:
    buckets: dict[str, list[float]] = defaultdict(list)
    for date, v in daily.items():
        buckets[date[:7]].append(v)
    return {m: round(float(np.mean(vals)), 6) for m, vals in sorted(buckets.items())}


def _compare(a: dict[str, float], b: dict[str, float], block: int = 5, n_boot: int = 2000) -> Optional[dict[str, Any]]:
    dates = sorted(set(a) & set(b))
    if not dates:
        return None
    diffs = np.asarray([a[d] - b[d] for d in dates], dtype=float)
    blocks = [diffs[i : i + block] for i in range(0, len(diffs), block)]
    rng = np.random.default_rng(42)
    means: list[float] = []
    for _ in range(n_boot):
        pick = rng.integers(0, len(blocks), len(blocks))
        means.append(float(np.concatenate([blocks[i] for i in pick]).mean()))
    ma, mb = _monthly(a), _monthly(b)
    months = sorted(set(ma) & set(mb))
    mdiff = np.asarray([ma[m] - mb[m] for m in months], dtype=float)
    return {
        "mean": round(float(diffs.mean()), 6),
        "ci90": [round(float(np.percentile(means, 5)), 6), round(float(np.percentile(means, 95)), 6)],
        "n_days": len(dates),
        "months_positive": int((mdiff > 0).sum()),
        "months_total": len(months),
        "monthly_diff": {m: round(float(ma[m] - mb[m]), 6) for m in months},
    }


def _run(
    X: np.ndarray,
    valid: np.ndarray,
    label: np.ndarray,
    dates: np.ndarray,
    fit_days: list[dict[str, Any]],
    oos_days: list[dict[str, Any]],
    bounds: np.ndarray,
    cfg: dict[str, Any],
) -> tuple[np.ndarray, np.ndarray, int, int, int]:
    def fold(k: int) -> tuple[np.ndarray, list[dict[str, Any]]]:
        va = fit_days[bounds[k] : bounds[k + 1]]
        tr = [d for i, d in enumerate(fit_days) if i < bounds[k] - EMBARGO or i >= bounds[k + 1] + EMBARGO]
        tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in tr]) if tr else np.array([], dtype=int)
        tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
        return tr_rows, va

    oof = np.full(len(dates), np.nan)
    for k in range(N_FOLDS):
        tr_rows, va = fold(k)
        if len(tr_rows) == 0 or not va:
            continue
        y = label[tr_rows].astype(int)
        if len(np.unique(y)) < 2:
            continue
        clf = _fit(X[tr_rows], y, cfg)
        for d in va:
            rr = np.asarray(d["rows"], dtype=int)
            rr = rr[valid[rr]]
            if len(rr):
                oof[rr] = clf.predict_proba(X[rr])[:, 1]

    tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in fit_days])
    tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
    y = label[tr_rows].astype(int)
    clf = _fit(X[tr_rows], y, cfg)
    oos = np.full(len(dates), np.nan)
    for d in oos_days:
        rr = np.asarray(d["rows"], dtype=int)
        rr = rr[valid[rr]]
        if len(rr):
            oos[rr] = clf.predict_proba(X[rr])[:, 1]
    return oof, oos, int(len(tr_rows)), int((y == 1).sum()), int((y == 0).sum())


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 capacity control")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    dedup = json.loads(DEDUP.read_text(encoding="utf-8"))
    units = list(dedup["s3"]["units"])
    dates, codes, ret, bench, U, x, regime, days = _load_data()
    new_raw, new_keys = _build_new_factors(dates, codes)
    factors = list(WEIGHTED_KEYS) + list(new_keys)
    M = np.concatenate([x.astype(float), new_raw], axis=1)
    print(f"rows={len(dates)} units={len(units)} factors={len(factors)}", flush=True)

    print("S ...", flush=True)
    S = _build_group_scores(M, factors, dates, [[k] for k in units])
    valid = np.isfinite(S).mean(axis=1) >= 0.80
    X80 = np.where(np.isfinite(S), S, 0.5)
    keep = [i for i, u in enumerate(units) if u not in REMOVE]
    X = X80[:, keep]

    label = np.full(len(dates), -1, dtype=int)
    for d in days:
        rows = np.asarray(d["rows"], dtype=int)
        ys = d["y_set"]
        label[rows] = [1 if int(i) in ys else 0 for i in rows]

    train_days = [d for d in days if TRAIN_START <= str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if OOS_START <= str(d["date"]) <= OOS_END]
    fit_days = train_days[:-EMBARGO]
    bounds = np.linspace(0, len(fit_days), N_FOLDS + 1).astype(int)

    results: dict[str, Any] = {}
    for name, cfg in VARIANTS.items():
        oof, oos, n_tr, n_pos, n_neg = _run(X, valid, label, dates, fit_days, oos_days, bounds, cfg)
        d100 = _daily_recall(oos, oos_days, 100, codes, valid)
        d150 = _daily_recall(oos, oos_days, 150, codes, valid)
        o100 = _daily_recall(oof, fit_days, 100, codes, valid)
        o150 = _daily_recall(oof, fit_days, 150, codes, valid)
        results[name] = {
            "config": cfg,
            "n_features": int(X.shape[1]),
            "train_rows": n_tr,
            "train_pos": n_pos,
            "train_neg": n_neg,
            "oof_recall_at_k_top30": {"100": _mean(o100.values()), "150": _mean(o150.values())},
            "oos_recall_at_k_top30": {"100": _mean(d100.values()), "150": _mean(d150.values())},
            "oos_monthly_top30_k100": _monthly(d100),
            "oos_monthly_top30_k150": _monthly(d150),
            "oos_daily_top30_k100": d100,
            "oos_daily_top30_k150": d150,
        }
        print(name, results[name]["oof_recall_at_k_top30"], results[name]["oos_recall_at_k_top30"], flush=True)

    comparisons: dict[str, Any] = {}
    for name in VARIANTS:
        if name == "base77":
            continue
        for k in (100, 150):
            comparisons[f"{name}_vs_base77_k{k}"] = _compare(
                results[name][f"oos_daily_top30_k{k}"],
                results["base77"][f"oos_daily_top30_k{k}"],
            )

    result = {
        "meta": {
            "status": "single_model_capacity_control",
            "n_units": len(units),
            "n_features": int(X.shape[1]),
            "folds": N_FOLDS,
            "embargo_days": EMBARGO,
            "valid_rows": int(valid.sum()),
            "labeled_rows": int((label >= 0).sum()),
            "base_y1_rate": round(float(label[label >= 0].mean()), 4),
            "variants": VARIANTS,
            "note": "dedup77; same rows/folds; daily Top-K; 2026 diagnostic; no production change",
        },
        "variants": results,
        "comparisons": comparisons,
    }
    Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"written {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
