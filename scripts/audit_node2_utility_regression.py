#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Node 2 truncated-utility regression / NaN control (offline).

预注册:`docs/got/archive/node2_node6/GOT_NODE2_UTILITY_REGRESSION_PREREGISTRATION_20261130.md`
- base77 vs clf_nan vs reg_fill05 vs reg_nan;
- target: Top1-10=1.0, 11-30=0.6, 31-60=0.15, rest 0;
- HGBRegressor squared_error, no extra sample weights.
不切生产。
"""
from __future__ import annotations

import argparse
import json
import sys
import warnings
from pathlib import Path
from typing import Any, Optional

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.audit_node2_canonical_dedup import _build_new_factors  # noqa: E402
from scripts.audit_node2_canonical_supervised import _build_group_scores  # noqa: E402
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
from scripts.audit_node2_capacity import _compare, _daily_recall, _mean, _monthly, _sw  # noqa: E402

warnings.filterwarnings("ignore")
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_utility_regression.json"
REMOVE = ("c_reversal_5", "vwap_dev20", "breadth_price_divergence_5")


def _utility_target(days: list[dict[str, Any]], codes: np.ndarray, U: np.ndarray, n: int) -> np.ndarray:
    out = np.zeros(n, dtype=float)
    for d in days:
        rows = np.asarray(d["rows"], dtype=int)
        u = U[rows]
        finite = np.isfinite(u)
        if not finite.any():
            continue
        rr = rows[finite]
        uu = u[finite]
        order = np.lexsort((codes[rr], -uu))
        ranked = rr[order]
        out[ranked[:10]] = 1.0
        out[ranked[10:30]] = 0.6
        out[ranked[30:60]] = 0.15
    return out


def _fit_clf(X: np.ndarray, y: np.ndarray) -> HistGradientBoostingClassifier:
    clf = HistGradientBoostingClassifier(
        max_depth=3,
        learning_rate=0.05,
        max_iter=200,
        max_leaf_nodes=31,
        l2_regularization=1.0,
        min_samples_leaf=20,
        early_stopping=False,
        random_state=42,
        max_features=1.0,
    )
    clf.fit(X, y, sample_weight=_sw(y))
    return clf


def _fit_reg(X: np.ndarray, y: np.ndarray) -> HistGradientBoostingRegressor:
    reg = HistGradientBoostingRegressor(
        loss="squared_error",
        max_depth=3,
        learning_rate=0.05,
        max_iter=200,
        max_leaf_nodes=31,
        l2_regularization=1.0,
        min_samples_leaf=20,
        early_stopping=False,
        random_state=42,
        max_features=1.0,
    )
    reg.fit(X, y)
    return reg


def _fold(
    fit_days: list[dict[str, Any]], bounds: np.ndarray, k: int
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    va = fit_days[bounds[k] : bounds[k + 1]]
    tr = [d for i, d in enumerate(fit_days) if i < bounds[k] - EMBARGO or i >= bounds[k + 1] + EMBARGO]
    tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in tr]) if tr else np.array([], dtype=int)
    return tr_rows, va


def _run_variant(
    X: np.ndarray,
    valid: np.ndarray,
    label: np.ndarray,
    util: np.ndarray,
    fit_days: list[dict[str, Any]],
    oos_days: list[dict[str, Any]],
    bounds: np.ndarray,
    model: str,
    n: int,
) -> tuple[np.ndarray, np.ndarray, list[dict[str, Any]]]:
    oof = np.full(n, np.nan)
    oof_days: list[dict[str, Any]] = []
    for k in range(N_FOLDS):
        tr_rows, va = _fold(fit_days, bounds, k)
        tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
        if len(tr_rows) == 0 or not va:
            continue
        y = label[tr_rows].astype(int) if model == "clf" else util[tr_rows]
        if model == "clf" and len(np.unique(y)) < 2:
            continue
        m = _fit_clf(X[tr_rows], y) if model == "clf" else _fit_reg(X[tr_rows], y)
        for d in va:
            rows = np.asarray(d["rows"], dtype=int)
            rows = rows[valid[rows]]
            if len(rows):
                oof[rows] = m.predict_proba(X[rows])[:, 1] if model == "clf" else m.predict(X[rows])
        oof_days.extend(va)
    tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in fit_days])
    tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
    y = label[tr_rows].astype(int) if model == "clf" else util[tr_rows]
    m = _fit_clf(X[tr_rows], y) if model == "clf" else _fit_reg(X[tr_rows], y)
    oos = np.full(n, np.nan)
    for d in oos_days:
        rows = np.asarray(d["rows"], dtype=int)
        rows = rows[valid[rows]]
        if len(rows):
            oos[rows] = m.predict_proba(X[rows])[:, 1] if model == "clf" else m.predict(X[rows])
    return oof, oos, oof_days


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 utility regression")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    units = list(json.loads(DEDUP.read_text(encoding="utf-8"))["s3"]["units"])
    dates, codes, ret, bench, U, x, regime, days = _load_data()
    new_raw, new_keys = _build_new_factors(dates, codes)
    factors = list(WEIGHTED_KEYS) + list(new_keys)
    M = np.concatenate([x.astype(float), new_raw], axis=1)
    S = _build_group_scores(M, factors, dates, [[k] for k in units])
    valid = np.isfinite(S).mean(axis=1) >= 0.80
    keep = [i for i, u in enumerate(units) if u not in REMOVE]
    S = S[:, keep]
    X_fill = np.where(np.isfinite(S), S, 0.5)
    X_nan = S

    label = np.full(len(dates), -1, dtype=int)
    for d in days:
        rows = np.asarray(d["rows"], dtype=int)
        ys = d["y_set"]
        label[rows] = [1 if int(i) in ys else 0 for i in rows]
    util = _utility_target(days, codes, U, len(dates))

    train_days = [d for d in days if TRAIN_START <= str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if OOS_START <= str(d["date"]) <= OOS_END]
    fit_days = train_days[:-EMBARGO]
    bounds = np.linspace(0, len(fit_days), N_FOLDS + 1).astype(int)

    variants = {
        "base77": {"model": "clf", "X": X_fill},
        "clf_nan": {"model": "clf", "X": X_nan},
        "reg_fill05": {"model": "reg", "X": X_fill},
        "reg_nan": {"model": "reg", "X": X_nan},
    }
    rows: dict[str, Any] = {}
    for name, cfg in variants.items():
        oof, oos, oof_days = _run_variant(
            cfg["X"], valid, label, util, fit_days, oos_days, bounds, cfg["model"], len(dates)
        )
        o100 = _daily_recall(oof, oof_days, 100, codes, valid)
        o150 = _daily_recall(oof, oof_days, 150, codes, valid)
        d100 = _daily_recall(oos, oos_days, 100, codes, valid)
        d150 = _daily_recall(oos, oos_days, 150, codes, valid)
        rows[name] = {
            "model": cfg["model"],
            "missing": "fill0.5" if cfg["X"] is X_fill else "nan",
            "oof_recall_at_k_top30": {"100": _mean(o100.values()), "150": _mean(o150.values())},
            "oos_recall_at_k_top30": {"100": _mean(d100.values()), "150": _mean(d150.values())},
            "oof_daily_k100": o100,
            "oos_daily_k100": d100,
            "oos_daily_k150": d150,
            "oos_monthly_k100": _monthly(d100),
        }
        print(name, rows[name]["oof_recall_at_k_top30"], rows[name]["oos_recall_at_k_top30"], flush=True)

    base = rows["base77"]
    comparisons = {
        "reg_fill05_vs_base77": ("reg_fill05", "base77"),
        "reg_nan_vs_clf_nan": ("reg_nan", "clf_nan"),
        "clf_nan_vs_base77": ("clf_nan", "base77"),
        "reg_nan_vs_reg_fill05": ("reg_nan", "reg_fill05"),
    }
    for label_, (a, b) in comparisons.items():
        rows[a][label_] = {
            "k100": _compare(rows[a]["oos_daily_k100"], rows[b]["oos_daily_k100"]),
            "k150": _compare(rows[a]["oos_daily_k150"], rows[b]["oos_daily_k150"]),
        }

    out = {
        "meta": {
            "status": "utility_regression",
            "n_features": int(S.shape[1]),
            "n_units": len(units),
            "target": "top1-10=1.0,11-30=0.6,31-60=0.15,rest=0",
        },
        "variants": rows,
    }
    Path(args.json).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {args.json}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
