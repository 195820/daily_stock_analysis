#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 gap-filter diagnostic (offline).

预注册:`docs/got/archive/node2_node6/GOT_NODE2_GAP_FILTER_PREREGISTRATION_20261130.md`
- nogap: 1=top30, 0=其余
- gap30: 1=top30, 0=bottom50, 剔除 30%-50%
- gap20: 1=top20%, 0=bottom50, 剔除 20%-50%
训练掩码只影响拟合;评估用全部 valid 行。2026 diagnostic,不切生产。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import warnings
from pathlib import Path
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.audit_node2_canonical_dedup import _build_new_factors  # noqa: E402
from scripts.audit_node2_canonical_supervised import _build_group_scores  # noqa: E402
from scripts.audit_node2_canonical_model_screen import _fit_gbdt  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import _load_data  # noqa: E402
from scripts.audit_node2_recall_gate import (  # noqa: E402
    DEDUP,
    EMBARGO,
    MIN_UNIT_SHARE,
    N_FOLDS,
    OOS_END,
    OOS_START,
    TRAIN_END,
    TRAIN_START,
)

warnings.filterwarnings("ignore")
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_gap_filter.json"


def _label(mode: str, days: list[dict[str, Any]], n: int) -> np.ndarray:
    out = np.full(n, -1, dtype=int)
    for d in days:
        rows = np.asarray(d["rows"], dtype=int)
        if mode == "nogap":
            y = d["y_set"]
            out[rows] = [1 if int(i) in y else 0 for i in rows]
        elif mode == "gap30":
            y, b = d["y_set"], d["bottom50"]
            out[rows] = [1 if int(i) in y else (0 if int(i) in b else -1) for i in rows]
        elif mode == "gap20":
            y, b = d["y20"], d["bottom50"]
            out[rows] = [1 if int(i) in y else (0 if int(i) in b else -1) for i in rows]
        else:
            raise ValueError(mode)
    return out


def _gate(prob: np.ndarray, day_list: list[dict[str, Any]], tau: float, target: str) -> dict[str, Any]:
    recs: list[float] = []
    pools: list[int] = []
    precs: list[float] = []
    for d in day_list:
        rows = np.asarray(d["rows"], dtype=int)
        rr = rows[np.isfinite(prob[rows])]
        if len(rr) == 0:
            continue
        y = d["y_set"] if target == "top30" else d["y20"]
        sel = [int(i) for i in rr if prob[i] >= tau]
        hits = sum(1 for i in sel if i in y)
        recs.append(hits / float(len(y)))
        pools.append(len(sel))
        precs.append(hits / float(len(sel)) if sel else 0.0)
    return {
        "recall": round(float(np.mean(recs)), 6) if recs else None,
        "pool_mean": round(float(np.mean(pools)), 1) if pools else None,
        "pool_p10": round(float(np.percentile(pools, 10)), 1) if pools else None,
        "pool_p90": round(float(np.percentile(pools, 90)), 1) if pools else None,
        "precision": round(float(np.mean(precs)), 6) if precs else None,
    }


def _recall_at_k(
    prob: np.ndarray,
    day_list: list[dict[str, Any]],
    k: int,
    target: str,
    codes: np.ndarray,
) -> Optional[float]:
    recs: list[float] = []
    for d in day_list:
        rows = np.asarray(d["rows"], dtype=int)
        rr = rows[np.isfinite(prob[rows])]
        if len(rr) < k:
            continue
        top = sorted(rr.tolist(), key=lambda i: (-float(prob[i]), str(codes[i])))[:k]
        y = d["y_set"] if target == "top30" else d["y20"]
        recs.append(sum(1 for i in top if i in y) / float(len(y)))
    return round(float(np.mean(recs)), 6) if recs else None


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Gap-filter diagnostic")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    dedup = json.loads(DEDUP.read_text(encoding="utf-8"))
    units = list(dedup["s3"]["units"])
    dates, codes, ret, bench, U, x, regime, days = _load_data()

    for d in days:
        rows = np.asarray(d["rows"], dtype=int)
        order = rows[np.argsort(-U[rows])]
        n = len(order)
        d["y20"] = set(int(i) for i in order[: int(math.ceil(0.20 * n))])
        d["bottom50"] = set(int(i) for i in order[int(math.floor(0.50 * n)) :])

    new_raw, new_keys = _build_new_factors(dates, codes)
    factors = list(WEIGHTED_KEYS) + list(new_keys)
    M = np.concatenate([x.astype(float), new_raw], axis=1)
    S = _build_group_scores(M, factors, dates, [[k] for k in units])
    valid = np.isfinite(S).mean(axis=1) >= MIN_UNIT_SHARE
    X = np.where(np.isfinite(S), S, 0.5)
    print(f"rows={len(dates)} units={len(units)} valid={int(valid.sum())}", flush=True)

    train_days = [d for d in days if TRAIN_START <= str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if OOS_START <= str(d["date"]) <= OOS_END]
    fit_days = train_days[:-EMBARGO]
    bounds = np.linspace(0, len(fit_days), N_FOLDS + 1).astype(int)
    fit_rows_all = np.concatenate([np.asarray(d["rows"], dtype=int) for d in fit_days])
    fit_rows_all = fit_rows_all[valid[fit_rows_all]]

    def fold(k: int, label: np.ndarray) -> tuple[np.ndarray, list[dict[str, Any]]]:
        va = fit_days[bounds[k] : bounds[k + 1]]
        tr = [
            d
            for i, d in enumerate(fit_days)
            if i < bounds[k] - EMBARGO or i >= bounds[k + 1] + EMBARGO
        ]
        tr_rows = (
            np.concatenate([np.asarray(d["rows"], dtype=int) for d in tr])
            if tr
            else np.array([], dtype=int)
        )
        tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
        return tr_rows, va

    def oof(label: np.ndarray) -> np.ndarray:
        out = np.full(len(dates), np.nan)
        for k in range(N_FOLDS):
            tr_rows, va = fold(k, label)
            if len(tr_rows) == 0 or not va:
                continue
            y = label[tr_rows]
            if len(np.unique(y)) < 2:
                continue
            clf = _fit_gbdt(X[tr_rows], y.astype(int))
            for d in va:
                rr = np.asarray(d["rows"], dtype=int)
                rr = rr[valid[rr]]
                if len(rr):
                    out[rr] = clf.predict_proba(X[rr])[:, 1]
        return out

    def final(label: np.ndarray) -> tuple[np.ndarray, int, int, int]:
        tr_rows = fit_rows_all[label[fit_rows_all] >= 0]
        y = label[tr_rows]
        clf = _fit_gbdt(X[tr_rows], y.astype(int))
        out = np.full(len(dates), np.nan)
        for d in oos_days:
            rr = np.asarray(d["rows"], dtype=int)
            rr = rr[valid[rr]]
            if len(rr):
                out[rr] = clf.predict_proba(X[rr])[:, 1]
        return out, int(len(tr_rows)), int((y == 1).sum()), int((y == 0).sum())

    ma_col = factors.index("c_ma60_bias")
    ma = np.where(valid, M[:, ma_col], np.nan)

    variants: dict[str, Any] = {}
    for mode in ("nogap", "gap30", "gap20"):
        label = _label(mode, days, len(dates))
        p_oof = oof(label)
        p_oos, n_tr, n_pos, n_neg = final(label)
        entry = {
            "train_rows": n_tr,
            "train_pos": n_pos,
            "train_neg": n_neg,
            "train_gate_top30": _gate(p_oof, fit_days, 0.5, "top30"),
            "oos_gate_top30": _gate(p_oos, oos_days, 0.5, "top30"),
            "oos_gate_top20": _gate(p_oos, oos_days, 0.5, "top20"),
            "oos_recall_at_k_top30": {
                str(k): _recall_at_k(p_oos, oos_days, k, "top30", codes) for k in (100, 150)
            },
            "oos_recall_at_k_top20": {
                str(k): _recall_at_k(p_oos, oos_days, k, "top20", codes) for k in (100, 150)
            },
        }
        variants[mode] = entry
        print(mode, entry, flush=True)

    result = {
        "meta": {
            "status": "gap_filter_diagnostic",
            "n_units": len(units),
            "folds": N_FOLDS,
            "embargo_days": EMBARGO,
            "note": "training mask only; evaluation on all valid rows; 2026 diagnostic",
        },
        "variants": variants,
        "ma60": {str(k): _recall_at_k(ma, oos_days, k, "top30", codes) for k in (100, 150)},
    }
    Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"written {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
