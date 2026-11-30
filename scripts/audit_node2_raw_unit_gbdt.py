#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 raw-unit GBDT diagnostic (offline).

同 GBDT 配置；特征从 71 个组分数换成 80 个 canonical 单元原始 rank。
只回答：组内平均是否稀释了信号。2026 diagnostic only。
"""
from __future__ import annotations

import argparse
import json
import sys
import warnings
from pathlib import Path
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.audit_node2_canonical_dedup import _build_new_factors  # noqa: E402
from scripts.audit_node2_canonical_supervised import _build_group_scores, _day_precision  # noqa: E402
from scripts.audit_node2_canonical_model_screen import _fit_gbdt  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import _load_data  # noqa: E402
from src.got.backtest_discipline import block_bootstrap_stats  # noqa: E402

warnings.filterwarnings("ignore")

TRAIN_START = "2024-07-17"
TRAIN_END = "2025-12-31"
OOS_START = "2026-01-05"
OOS_END = "2026-11-02"
K = 30
N_FOLDS = 4
EMBARGO = 5
SEED = 42
MIN_DAY_ROWS = 30
MIN_UNIT_SHARE = 0.80
DEDUP = ROOT / "data" / "_replay" / "node2_canonical_dedup.json"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_raw_unit_gbdt.json"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Raw-unit GBDT diagnostic")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    dedup = json.loads(DEDUP.read_text(encoding="utf-8"))
    units = list(dedup["s3"]["units"])
    assert len(units) == 80, len(units)

    dates, codes, ret, bench, U, x, regime, days = _load_data()
    new_raw, new_keys = _build_new_factors(dates, codes)
    factors = list(WEIGHTED_KEYS) + list(new_keys)
    M = np.concatenate([x.astype(float), new_raw], axis=1)
    print(f"rows={len(dates)} units={len(units)}", flush=True)

    print("unit ranks ...", flush=True)
    S = _build_group_scores(M, factors, dates, [[k] for k in units])
    valid = np.isfinite(S).mean(axis=1) >= MIN_UNIT_SHARE
    X = np.where(np.isfinite(S), S, 0.5)
    print(f"avg available units={np.mean(np.isfinite(S).sum(1)):.1f}/{len(units)}", flush=True)

    label = np.full(len(dates), -1, dtype=int)
    for d in days:
        rows = np.asarray(d["rows"], dtype=int)
        yset = set(int(c) for c in d["y_set"])
        label[rows] = [1 if int(i) in yset else 0 for i in rows]

    train_days = [d for d in days if TRAIN_START <= str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if OOS_START <= str(d["date"]) <= OOS_END]
    fit_days = train_days[:-EMBARGO]
    bounds = np.linspace(0, len(fit_days), N_FOLDS + 1).astype(int)

    def fold_rows(k):
        va = fit_days[bounds[k] : bounds[k + 1]]
        tr = [d for i, d in enumerate(fit_days) if i < bounds[k] - EMBARGO or i >= bounds[k + 1] + EMBARGO]
        tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in tr]) if tr else np.array([], dtype=int)
        return tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)], va

    def prec(score, d):
        return _day_precision(score, np.asarray(d["rows"], dtype=int), codes,
                              set(int(c) for c in d["y_set"]), valid)

    ma_col = factors.index("c_ma60_bias")
    ma = np.where(valid, M[:, ma_col], np.nan)
    eq = np.where(valid, X.mean(axis=1), np.nan)

    cv_ps: list[float] = []
    cv_ma: list[float] = []
    cv_eq: list[float] = []
    for k in range(N_FOLDS):
        tr_rows, va = fold_rows(k)
        if len(tr_rows) == 0 or not va:
            continue
        clf = _fit_gbdt(X[tr_rows], label[tr_rows].astype(int))
        for d in va:
            rows = np.asarray(d["rows"], dtype=int)
            sc = np.full(len(dates), np.nan)
            rr = rows[valid[rows]]
            if len(rr):
                sc[rr] = clf.predict_proba(X[rr])[:, 1]
            p = prec(sc, d)
            if p is not None:
                cv_ps.append(p)
            for score, acc in ((ma, cv_ma), (eq, cv_eq)):
                q = prec(score, d)
                if q is not None:
                    acc.append(q)

    tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in fit_days])
    tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
    clf = _fit_gbdt(X[tr_rows], label[tr_rows].astype(int))

    def eval_days(day_list):
        out = {}
        for d in day_list:
            rows = np.asarray(d["rows"], dtype=int)
            sc = np.full(len(dates), np.nan)
            rr = rows[valid[rows]]
            if len(rr):
                sc[rr] = clf.predict_proba(X[rr])[:, 1]
            p = prec(sc, d)
            if p is not None:
                out[str(d["date"])] = p
        return out

    oos = eval_days(oos_days)
    oos_ma = {}
    oos_eq = {}
    for d in oos_days:
        key = str(d["date"])
        qm = prec(ma, d)
        qe = prec(eq, d)
        if qm is not None:
            oos_ma[key] = qm
        if qe is not None:
            oos_eq[key] = qe
    keys = sorted(set(oos) & set(oos_ma))
    diff = {d: oos[d] - oos_ma[d] for d in keys}
    st = block_bootstrap_stats({d: [v] for d, v in diff.items()}, block_len=5, n_bootstrap=2000, seed=SEED) if diff else None

    result = {
        "meta": {
            "status": "raw_unit_gbdt_diagnostic",
            "n_units": len(units),
            "folds": N_FOLDS,
            "embargo_days": EMBARGO,
            "note": "same GBDT config as group-score run; 2026 diagnostic only",
        },
        "cv": {
            "gbdt_units": round(float(np.mean(cv_ps)), 6) if cv_ps else None,
            "ma60": round(float(np.mean(cv_ma)), 6) if cv_ma else None,
            "equal_units": round(float(np.mean(cv_eq)), 6) if cv_eq else None,
            "reference_group_gbdt": 0.129060,
        },
        "oos": {
            "gbdt_units": round(float(np.mean(list(oos.values()))), 6) if oos else None,
            "ma60": round(float(np.mean(list(oos_ma.values()))), 6) if oos_ma else None,
            "equal_units": round(float(np.mean(list(oos_eq.values()))), 6) if oos_eq else None,
            "delta_vs_ma60_pp": round(100.0 * float(st["mean"]), 4) if st else None,
            "ci95_pp": [round(100.0 * v, 4) for v in st["ci95"]] if st else None,
            "p_gt0": round(float(st["p_gt0"]), 6) if st else None,
            "n_days": len(oos),
            "reference_group_gbdt": 0.186935,
        },
    }
    Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
