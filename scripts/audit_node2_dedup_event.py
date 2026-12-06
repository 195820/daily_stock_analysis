#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 dedup77 + event trigger/intensity ablation (offline).

预注册:`docs/got/archive/node2_node6/GOT_NODE2_DEDUP_EVENT_PREREGISTRATION_20261130.md`
- base80: 80 units, midrank + fillna(0.5)
- dedup77: drop c_reversal_5 / vwap_dev20 / breadth_price_divergence_5
- event86: 6 sparse event factors -> trigger + intensity rank
- both83: dedup77 + event representation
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
from scipy.stats import rankdata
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
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_dedup_event.json"

REMOVE = ("c_reversal_5", "vwap_dev20", "breadth_price_divergence_5")
EVENT_DIR = {
    "z_zs_break_up": +1,
    "z_third_buy": +1,
    "z_div_bottom": +1,
    "z_div_top": -1,
    "v_golden_cross": +1,
    "v_bottom_volume": +1,
}


def _fit(X: np.ndarray, y: np.ndarray) -> HistGradientBoostingClassifier:
    clf = HistGradientBoostingClassifier(
        max_depth=3,
        learning_rate=0.05,
        max_iter=200,
        l2_regularization=1.0,
        early_stopping=False,
        random_state=42,
        max_features=1.0,
    )
    clf.fit(X, y, sample_weight=_sw(y))
    return clf


def _event_block(
    raw: np.ndarray,
    direction: int,
    dates: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    trig = np.where(np.isfinite(raw) & (raw > 0), 1.0, 0.0)
    inten = np.full(len(raw), np.nan, dtype=float)
    by_date: dict[str, list[int]] = defaultdict(list)
    for i, d in enumerate(dates.tolist()):
        by_date[d].append(i)
    for rows in by_date.values():
        idx = np.asarray(rows, dtype=int)
        m = (trig[idx] > 0.5) & np.isfinite(raw[idx])
        if not m.any():
            continue
        vals = raw[idx[m]] * float(direction)
        if len(vals) == 0:
            continue
        inten[idx[m]] = rankdata(vals, method="average") / float(len(vals))
    return trig, inten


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
        clf = _fit(X[tr_rows], y)
        for d in va:
            rr = np.asarray(d["rows"], dtype=int)
            rr = rr[valid[rr]]
            if len(rr):
                oof[rr] = clf.predict_proba(X[rr])[:, 1]

    tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in fit_days])
    tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
    y = label[tr_rows].astype(int)
    clf = _fit(X[tr_rows], y)
    oos = np.full(len(dates), np.nan)
    for d in oos_days:
        rr = np.asarray(d["rows"], dtype=int)
        rr = rr[valid[rr]]
        if len(rr):
            oos[rr] = clf.predict_proba(X[rr])[:, 1]
    return oof, oos, int(len(tr_rows)), int((y == 1).sum()), int((y == 0).sum())


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 dedup/event ablation")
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
    X_base = np.where(np.isfinite(S), S, 0.5)

    keep_dedup = [i for i, u in enumerate(units) if u not in REMOVE]
    X_dedup = X_base[:, keep_dedup]

    keep_event = [i for i, u in enumerate(units) if u not in EVENT_DIR]
    trig_cols: list[np.ndarray] = []
    inten_cols: list[np.ndarray] = []
    event_names: list[str] = []
    for name, direction in EVENT_DIR.items():
        raw = M[:, factors.index(name)]
        trig, inten = _event_block(raw, direction, dates)
        trig_cols.append(trig)
        inten_cols.append(inten)
        event_names.append(f"evt_{name}_trigger")
        event_names.append(f"evt_{name}_intensity")
    E = np.column_stack(trig_cols + inten_cols)
    X_event = np.concatenate([X_base[:, keep_event], E], axis=1)

    keep_both = [i for i, u in enumerate(units) if u not in REMOVE and u not in EVENT_DIR]
    X_both = np.concatenate([X_base[:, keep_both], E], axis=1)

    label = np.full(len(dates), -1, dtype=int)
    for d in days:
        rows = np.asarray(d["rows"], dtype=int)
        ys = d["y_set"]
        label[rows] = [1 if int(i) in ys else 0 for i in rows]

    train_days = [d for d in days if TRAIN_START <= str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if OOS_START <= str(d["date"]) <= OOS_END]
    fit_days = train_days[:-EMBARGO]
    bounds = np.linspace(0, len(fit_days), N_FOLDS + 1).astype(int)

    variants = {
        "base80": X_base,
        "dedup77": X_dedup,
        "event86": X_event,
        "both83": X_both,
    }
    results: dict[str, Any] = {}
    for name, X in variants.items():
        oof, oos, n_tr, n_pos, n_neg = _run(X, valid, label, dates, fit_days, oos_days, bounds)
        d100 = _daily_recall(oos, oos_days, 100, codes, valid)
        d150 = _daily_recall(oos, oos_days, 150, codes, valid)
        o100 = _daily_recall(oof, fit_days, 100, codes, valid)
        o150 = _daily_recall(oof, fit_days, 150, codes, valid)
        results[name] = {
            "n_features": int(X.shape[1]),
            "train_rows": n_tr,
            "train_pos": n_pos,
            "train_neg": n_neg,
            "x_nan_share_valid": round(float(np.isnan(X[valid]).mean()), 6),
            "oof_recall_at_k_top30": {"100": _mean(o100.values()), "150": _mean(o150.values())},
            "oos_recall_at_k_top30": {"100": _mean(d100.values()), "150": _mean(d150.values())},
            "oos_monthly_top30_k100": _monthly(d100),
            "oos_monthly_top30_k150": _monthly(d150),
            "oos_daily_top30_k100": d100,
            "oos_daily_top30_k150": d150,
        }
        print(name, results[name]["n_features"], results[name]["oof_recall_at_k_top30"], results[name]["oos_recall_at_k_top30"], flush=True)

    comparisons: dict[str, Any] = {}
    pairs = [
        ("dedup77", "base80"),
        ("event86", "base80"),
        ("both83", "base80"),
        ("both83", "event86"),
        ("event86", "dedup77"),
        ("both83", "dedup77"),
    ]
    for a, b in pairs:
        for k in (100, 150):
            comparisons[f"{a}_vs_{b}_k{k}"] = _compare(
                results[a][f"oos_daily_top30_k{k}"],
                results[b][f"oos_daily_top30_k{k}"],
            )

    result = {
        "meta": {
            "status": "dedup_event_ablation",
            "n_units": len(units),
            "n_factors": len(factors),
            "folds": N_FOLDS,
            "embargo_days": EMBARGO,
            "valid_rows": int(valid.sum()),
            "labeled_rows": int((label >= 0).sum()),
            "base_y1_rate": round(float(label[label >= 0].mean()), 4),
            "remove": list(REMOVE),
            "event_factors": list(EVENT_DIR),
            "event_directions": EVENT_DIR,
            "event_feature_names": event_names,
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
