#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 canonical supervised layer (offline, train-fit).

预注册:
  docs/got/archive/node2_node6/GOT_NODE2_CANONICAL_SUPERVISED_PREREGISTRATION_20261129.md

- 特征: 71 组 canonical 分数（结构冻结自 node2_canonical_dedup.json）
- 模型: 有符号 L2 logistic, class-balanced(0.5/0.5), λ via 4-fold purged daily CV
- 基线: ma60 / 71 组等权
- 2026: diagnostic_only；确认窗口在 2026-11-09 之后
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import warnings
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

import numpy as np
from scipy.stats import rankdata
from sklearn.linear_model import LogisticRegression

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.audit_node2_canonical_dedup import _build_new_factors  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import _load_data  # noqa: E402
from src.got.backtest_discipline import block_bootstrap_stats  # noqa: E402

warnings.filterwarnings("ignore", category=RuntimeWarning)

TRAIN_START = "2024-07-17"
TRAIN_END = "2025-12-31"
OOS_START = "2026-01-05"
OOS_END = "2026-11-02"
K = 30
N_FOLDS = 4
EMBARGO = 5
LAMBDAS = (0.01, 0.1, 1.0, 10.0)
SEED = 42
MIN_DAY_ROWS = 30
MIN_GROUP_SHARE = 0.80

DEDUP_JSON = ROOT / "data" / "_replay" / "node2_canonical_dedup.json"
DATASET = ROOT / "data" / "_replay" / "node2_single_ranking_dataset.npz"
PREREG = ROOT / "docs" / "got" / "archive" / "node2_node6" / "GOT_NODE2_CANONICAL_SUPERVISED_PREREGISTRATION_20261129.md"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_canonical_supervised.json"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _build_group_scores(
    M: np.ndarray,
    factors: list[str],
    dates: np.ndarray,
    group_cores: list[list[str]],
) -> np.ndarray:
    col_of = {k: i for i, k in enumerate(factors)}
    by_date: dict[str, list[int]] = defaultdict(list)
    for i, d in enumerate(dates.tolist()):
        by_date[d].append(i)
    N, G = len(dates), len(group_cores)
    S = np.full((N, G), np.nan, dtype=float)
    for gi, core in enumerate(group_cores):
        cols = [col_of[k] for k in core]
        need = int(np.ceil(len(cols) / 2.0))
        for rows in by_date.values():
            V = M[np.ix_(rows, cols)]
            R = np.full_like(V, np.nan, dtype=float)
            for j in range(len(cols)):
                col = V[:, j]
                ok = np.isfinite(col)
                if int(ok.sum()) == 0:
                    continue
                R[ok, j] = rankdata(col[ok], method="average") / float(ok.sum())
            avail = np.isfinite(R).sum(axis=1)
            ok = avail >= need
            if not ok.any():
                continue
            S[np.asarray(rows)[ok], gi] = np.nanmean(R[ok], axis=1)
    return S


def _day_precision(score: np.ndarray, rows: np.ndarray, codes: np.ndarray, yset: set[int], valid: np.ndarray) -> Optional[float]:
    rr = np.asarray(rows, dtype=int)
    rr = rr[valid[rr] & np.isfinite(score[rr])]
    if len(rr) < MIN_DAY_ROWS:
        return None
    order = sorted(rr.tolist(), key=lambda i: (-float(score[i]), str(codes[i])))[:K]
    return sum(1 for i in order if i in yset) / float(K)


def _fit(X: np.ndarray, y: np.ndarray, lam: float) -> LogisticRegression:
    pos = int(y.sum())
    neg = len(y) - pos
    n = len(y)
    sw = np.where(y == 1, 0.5 * n / max(pos, 1), 0.5 * n / max(neg, 1))
    clf = LogisticRegression(
        C=1.0 / lam,
        penalty="l2",
        solver="lbfgs",
        max_iter=2000,
    )
    clf.fit(X, y, sample_weight=sw)
    return clf


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 canonical supervised layer (offline)")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    prereg_sha = _sha256(PREREG)
    dedup = json.loads(DEDUP_JSON.read_text(encoding="utf-8"))
    clusters = [c for c in dedup["s4"]["clusters"] if not c["polarity_conflict"]]
    group_cores = [list(c["core"]) for c in clusters]
    assert len(group_cores) == 71, f"expected 71 groups, got {len(group_cores)}"

    dates, codes, ret, bench, U, x, regime, days = _load_data()
    new_raw, new_keys = _build_new_factors(dates, codes)
    factors = list(WEIGHTED_KEYS) + list(new_keys)
    M = np.concatenate([x.astype(float), new_raw], axis=1)
    print(f"rows={len(dates)} factors={len(factors)} groups={len(group_cores)}")

    print("group scores ...", flush=True)
    S = _build_group_scores(M, factors, dates, group_cores)
    avail_share = np.isfinite(S).mean(axis=1)
    valid = avail_share >= MIN_GROUP_SHARE
    X = np.where(np.isfinite(S), S, 0.5)
    print(f"avg available groups={np.mean(np.isfinite(S).sum(1)):.1f}/71")

    label = np.full(len(dates), -1, dtype=int)
    for d in days:
        rows = np.asarray(d["rows"], dtype=int)
        yset = set(int(c) for c in d["y_set"])
        label[rows] = [1 if int(i) in yset else 0 for i in rows]

    train_days = [d for d in days if TRAIN_START <= str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if OOS_START <= str(d["date"]) <= OOS_END]
    fit_days = train_days[:-EMBARGO]
    print(f"train_days={len(train_days)} fit_days={len(fit_days)} oos_days={len(oos_days)}")

    ma_col = factors.index("c_ma60_bias")
    ma_score = np.where(valid, M[:, ma_col], np.nan)
    eq_score = np.where(valid, X.mean(axis=1), np.nan)

    bounds = np.linspace(0, len(fit_days), N_FOLDS + 1).astype(int)
    cv = {lam: [] for lam in LAMBDAS}
    cv_ma: list[float] = []
    cv_eq: list[float] = []
    folds: list[dict[str, Any]] = []
    for k in range(N_FOLDS):
        va = fit_days[bounds[k] : bounds[k + 1]]
        tr = [
            d for i, d in enumerate(fit_days)
            if i < bounds[k] - EMBARGO or i >= bounds[k + 1] + EMBARGO
        ]
        tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in tr]) if tr else np.array([], dtype=int)
        tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
        if len(tr_rows) == 0 or not va:
            continue
        y = label[tr_rows].astype(int)
        fold = {"fold": k, "val_days": len(va), "train_rows": int(len(tr_rows)),
                "pos": int(y.sum())}
        for lam in LAMBDAS:
            clf = _fit(X[tr_rows], y, lam)
            ps = []
            for d in va:
                rows = np.asarray(d["rows"], dtype=int)
                sc = np.full(len(dates), np.nan)
                rr = rows[valid[rows]]
                if len(rr):
                    sc[rr] = clf.decision_function(X[rr])
                p = _day_precision(sc, rows, codes, set(int(c) for c in d["y_set"]), valid)
                if p is not None:
                    ps.append(p)
            cv[lam].append(float(np.mean(ps)) if ps else np.nan)
            fold[f"lam_{lam}"] = round(float(np.mean(ps)), 6) if ps else None
        for d in va:
            for name, sc in (("ma60", ma_score), ("equal", eq_score)):
                p = _day_precision(sc, np.asarray(d["rows"], dtype=int), codes,
                                   set(int(c) for c in d["y_set"]), valid)
                if p is not None:
                    (cv_ma if name == "ma60" else cv_eq).append(p)
        folds.append(fold)

    cv_means = {lam: float(np.nanmean(v)) for lam, v in cv.items()}
    best_lam = max(LAMBDAS, key=lambda lam: (cv_means[lam], lam))
    cv_primary = cv_means[best_lam]
    cv_ma_mean = float(np.mean(cv_ma)) if cv_ma else float("nan")
    cv_eq_mean = float(np.mean(cv_eq)) if cv_eq else float("nan")
    cv_pass = cv_primary > max(cv_ma_mean, cv_eq_mean)
    print(f"CV primary={cv_primary:.4f} (lam={best_lam}) ma60={cv_ma_mean:.4f} equal={cv_eq_mean:.4f} pass={cv_pass}")

    tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in fit_days])
    tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
    clf = _fit(X[tr_rows], label[tr_rows].astype(int), best_lam)

    def _score_days(day_list: list[dict[str, Any]]) -> dict[str, float]:
        out: dict[str, float] = {}
        for d in day_list:
            rows = np.asarray(d["rows"], dtype=int)
            sc = np.full(len(dates), np.nan)
            rr = rows[valid[rows]]
            if len(rr):
                sc[rr] = clf.decision_function(X[rr])
            p = _day_precision(sc, rows, codes, set(int(c) for c in d["y_set"]), valid)
            if p is not None:
                out[str(d["date"])] = float(p)
        return out

    train_p = _score_days(fit_days)
    oos_p = _score_days(oos_days)

    def _baseline(day_list: list[dict[str, Any]], score: np.ndarray) -> dict[str, float]:
        out: dict[str, float] = {}
        for d in day_list:
            p = _day_precision(score, np.asarray(d["rows"], dtype=int), codes,
                               set(int(c) for c in d["y_set"]), valid)
            if p is not None:
                out[str(d["date"])] = float(p)
        return out

    oos_ma = _baseline(oos_days, ma_score)
    oos_eq = _baseline(oos_days, eq_score)
    keys = sorted(set(oos_p) & set(oos_ma))
    diff = {d: oos_p[d] - oos_ma[d] for d in keys}
    st = block_bootstrap_stats({d: [v] for d, v in diff.items()}, block_len=5, n_bootstrap=2000, seed=SEED) if diff else None
    keys_eq = sorted(set(oos_p) & set(oos_eq))
    diff_eq = {d: oos_p[d] - oos_eq[d] for d in keys_eq}
    st_eq = block_bootstrap_stats({d: [v] for d, v in diff_eq.items()}, block_len=5, n_bootstrap=2000, seed=SEED) if diff_eq else None

    coef = clf.coef_[0]
    order = np.argsort(-np.abs(coef))[:15]
    top = [{"group": int(clusters[i]["cluster"]),
            "keys": list(clusters[i]["core"]),
            "w": round(float(coef[i]), 6)} for i in order]

    status = "supervised_cv_pass_unconfirmed" if cv_pass else "stop_no_supervised_increment"
    result = {
        "meta": {
            "status": status,
            "prereg_sha256": prereg_sha,
            "structure_sha256": _sha256(DEDUP_JSON),
            "dataset_sha256": _sha256(DATASET),
            "model": "signed_l2_logistic",
            "lam": best_lam,
            "n_groups": len(group_cores),
            "folds": N_FOLDS,
            "embargo_days": EMBARGO,
            "train": [TRAIN_START, TRAIN_END],
            "fit_days": len(fit_days),
            "oos": [OOS_START, OOS_END],
            "oos_days": len(oos_days),
            "confirm_window": "after 2026-11-09 >=60 trading days",
        },
        "cv": {
            "lambda_grid": list(LAMBDAS),
            "mean": {str(k): round(v, 6) for k, v in cv_means.items()},
            "ma60": round(cv_ma_mean, 6),
            "equal_weight": round(cv_eq_mean, 6),
            "folds": folds,
            "pass_vs_baselines": bool(cv_pass),
        },
        "weights": {
            "intercept": round(float(clf.intercept_[0]), 6),
            "nonzero": int((np.abs(coef) > 1e-8).sum()),
            "max_abs": round(float(np.abs(coef).max()), 6),
            "top": top,
        },
        "eval": {
            "train_precision30": round(float(np.mean(list(train_p.values()))), 6) if train_p else None,
            "oos_precision30": round(float(np.mean(list(oos_p.values()))), 6) if oos_p else None,
            "oos_ma60": round(float(np.mean(list(oos_ma.values()))), 6) if oos_ma else None,
            "oos_equal_weight": round(float(np.mean(list(oos_eq.values()))), 6) if oos_eq else None,
            "oos_delta_vs_ma60_pp": round(100.0 * float(st["mean"]), 4) if st else None,
            "oos_ci95_pp": [round(100.0 * x, 4) for x in st["ci95"]] if st else None,
            "oos_p_gt0": round(float(st["p_gt0"]), 6) if st else None,
            "oos_delta_vs_equal_pp": round(100.0 * float(st_eq["mean"]), 4) if st_eq else None,
            "oos_ci95_vs_equal_pp": [round(100.0 * x, 4) for x in st_eq["ci95"]] if st_eq else None,
            "n_oos_days": len(oos_p),
            "diagnostic_only": True,
        },
    }
    Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"written {args.json}")
    print(f"status={status} oos={result['eval']['oos_precision30']} "
          f"d_ma={result['eval']['oos_delta_vs_ma60_pp']}pp")
    return 0 if cv_pass else 3


if __name__ == "__main__":
    raise SystemExit(main())
