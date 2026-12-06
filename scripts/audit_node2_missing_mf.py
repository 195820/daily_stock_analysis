#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 missing-value / max_features / max_iter ablation (offline).

预注册:`docs/got/archive/node2_node6/GOT_NODE2_MISSING_MF_PREREGISTRATION_20261130.md`
- base: NaN -> 0.5, max_features=1.0, 200 trees, coverage 0.8
- fill_mf07: NaN -> 0.5, max_features=0.7
- nan: raw NaN, max_features=1.0
- nan_mf07: raw NaN, max_features=0.7
- nan_mf07_iter120: raw NaN, max_features=0.7, 120 trees
- nan_mf07_cov06: raw NaN, max_features=0.7, coverage 0.6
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
from scripts.audit_node2_full_sample_factor_panel import DATASET_CACHE, _load_data  # noqa: E402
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
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_missing_mf.json"

VARIANTS: dict[str, dict[str, Any]] = {
    "base": {"missing": "fill", "mf": 1.0, "it": 200, "cov": 0.80},
    "fill_mf07": {"missing": "fill", "mf": 0.7, "it": 200, "cov": 0.80},
    "nan": {"missing": "nan", "mf": 1.0, "it": 200, "cov": 0.80},
    "nan_mf07": {"missing": "nan", "mf": 0.7, "it": 200, "cov": 0.80},
    "nan_mf07_iter120": {"missing": "nan", "mf": 0.7, "it": 120, "cov": 0.80},
    "nan_mf07_cov06": {"missing": "nan", "mf": 0.7, "it": 200, "cov": 0.60},
}


def _fit(X: np.ndarray, y: np.ndarray, mf: float, it: int) -> HistGradientBoostingClassifier:
    clf = HistGradientBoostingClassifier(
        max_depth=3,
        learning_rate=0.05,
        max_iter=it,
        l2_regularization=1.0,
        early_stopping=False,
        random_state=42,
        max_features=mf,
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
    cfg: dict[str, Any],
    X: np.ndarray,
    valid: np.ndarray,
    label: np.ndarray,
    dates: np.ndarray,
    fit_days: list[dict[str, Any]],
    oos_days: list[dict[str, Any]],
    bounds: np.ndarray,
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
        clf = _fit(X[tr_rows], y, cfg["mf"], cfg["it"])
        for d in va:
            rr = np.asarray(d["rows"], dtype=int)
            rr = rr[valid[rr]]
            if len(rr):
                oof[rr] = clf.predict_proba(X[rr])[:, 1]

    tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in fit_days])
    tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
    y = label[tr_rows].astype(int)
    clf = _fit(X[tr_rows], y, cfg["mf"], cfg["it"])
    oos = np.full(len(dates), np.nan)
    for d in oos_days:
        rr = np.asarray(d["rows"], dtype=int)
        rr = rr[valid[rr]]
        if len(rr):
            oos[rr] = clf.predict_proba(X[rr])[:, 1]
    return oof, oos, int(len(tr_rows)), int((y == 1).sum()), int((y == 0).sum())


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 missing/max_features/max_iter ablation")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    dedup = json.loads(DEDUP.read_text(encoding="utf-8"))
    units = list(dedup["s3"]["units"])

    z = np.load(DATASET_CACHE, allow_pickle=False)
    x_raw = z["x"].astype(float)
    x_fill = np.where(np.isfinite(x_raw), x_raw, 0.5)

    dates, codes, ret, bench, U, _x_filled, regime, days = _load_data()
    new_raw, new_keys = _build_new_factors(dates, codes)
    factors = list(WEIGHTED_KEYS) + list(new_keys)
    M_fill = np.concatenate([x_fill, new_raw], axis=1)
    M_nan = np.concatenate([x_raw, new_raw], axis=1)
    print(f"rows={len(dates)} factors={len(factors)} units={len(units)}", flush=True)

    print("S_fill ...", flush=True)
    S_fill = _build_group_scores(M_fill, factors, dates, [[k] for k in units])
    print("S_nan ...", flush=True)
    S_nan = _build_group_scores(M_nan, factors, dates, [[k] for k in units])

    v_fill = np.isfinite(S_fill).mean(axis=1) >= 0.80
    v_nan = np.isfinite(S_nan).mean(axis=1) >= 0.80
    v_common = v_fill & v_nan
    v_nan06 = np.isfinite(S_nan).mean(axis=1) >= 0.60
    X_fill = np.where(np.isfinite(S_fill), S_fill, 0.5)
    X_nan = S_nan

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
        X = X_fill if cfg["missing"] == "fill" else X_nan
        valid = v_common if float(cfg["cov"]) >= 0.80 else v_nan06
        oof, oos, n_tr, n_pos, n_neg = _run(cfg, X, valid, label, dates, fit_days, oos_days, bounds)
        d100 = _daily_recall(oos, oos_days, 100, codes, valid)
        d150 = _daily_recall(oos, oos_days, 150, codes, valid)
        o100 = _daily_recall(oof, fit_days, 100, codes, valid)
        o150 = _daily_recall(oof, fit_days, 150, codes, valid)
        results[name] = {
            "config": cfg,
            "train_rows": n_tr,
            "train_pos": n_pos,
            "train_neg": n_neg,
            "x_nan_share_valid": round(float(np.isnan(X[valid]).mean()), 6),
            "oof_days_k100": len(o100),
            "oof_days_k150": len(o150),
            "oof_recall_at_k_top30": {"100": _mean(o100.values()), "150": _mean(o150.values())},
            "oos_recall_at_k_top30": {"100": _mean(d100.values()), "150": _mean(d150.values())},
            "oos_monthly_top30_k100": _monthly(d100),
            "oos_monthly_top30_k150": _monthly(d150),
            "oos_daily_top30_k100": d100,
            "oos_daily_top30_k150": d150,
        }
        print(name, results[name]["oos_recall_at_k_top30"], results[name]["oof_recall_at_k_top30"], flush=True)

    comparisons: dict[str, Any] = {}
    pairs = [
        ("nan", "base"),
        ("fill_mf07", "base"),
        ("nan_mf07", "nan"),
        ("nan_mf07", "base"),
        ("nan_mf07", "fill_mf07"),
        ("nan_mf07_iter120", "nan_mf07"),
        ("nan_mf07_cov06", "nan_mf07"),
    ]
    for a, b in pairs:
        for k in (100, 150):
            comparisons[f"{a}_vs_{b}_k{k}"] = _compare(
                results[a][f"oos_daily_top30_k{k}"],
                results[b][f"oos_daily_top30_k{k}"],
            )

    result = {
        "meta": {
            "status": "missing_mf_ablation",
            "n_units": len(units),
            "n_factors": len(factors),
            "folds": N_FOLDS,
            "embargo_days": EMBARGO,
            "valid_counts": {
                "fill_0.8": int(v_fill.sum()),
                "nan_0.8": int(v_nan.sum()),
                "common": int(v_common.sum()),
                "nan_0.6": int(v_nan06.sum()),
            },
            "nan_share_S_fill": round(float(np.isnan(S_fill).mean()), 6),
            "nan_share_S_nan": round(float(np.isnan(S_nan).mean()), 6),
            "labeled_rows": int((label >= 0).sum()),
            "base_y1_rate": round(float(label[label >= 0].mean()), 4),
            "variants": VARIANTS,
            "note": "daily Top-K only; 2026 diagnostic; no production change",
        },
        "variants": results,
        "comparisons": comparisons,
    }
    Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"written {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
