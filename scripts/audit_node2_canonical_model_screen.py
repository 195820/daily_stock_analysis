#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 canonical model screen (offline, exploratory).

预注册:
  docs/got/archive/node2_node6/GOT_NODE2_CANONICAL_MODEL_SCREEN_PREREGISTRATION_20261129.md

家族: l2 / l1 / elasticnet / hist_gbdt / regime_l2 / top-k subset
选择: train purged CV；2026 仅 diagnostic，不参与选择。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import warnings
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression, SGDClassifier

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.audit_node2_canonical_dedup import _build_new_factors  # noqa: E402
from scripts.audit_node2_canonical_supervised import _build_group_scores, _day_precision  # noqa: E402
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
MIN_GROUP_SHARE = 0.80
TOPK_C = 10.0

DEDUP_JSON = ROOT / "data" / "_replay" / "node2_canonical_dedup.json"
DATASET = ROOT / "data" / "_replay" / "node2_single_ranking_dataset.npz"
PREREG = ROOT / "docs" / "got" / "archive" / "node2_node6" / "GOT_NODE2_CANONICAL_MODEL_SCREEN_PREREGISTRATION_20261129.md"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_canonical_model_screen.json"

# 强正则 -> 弱正则（并列时保留更强者）；scale fix 后按标准 C/alpha 扩网格
L2_CS = (0.1, 1.0, 10.0, 100.0)
L1_CS = (0.01, 0.1, 1.0, 10.0, 100.0)
EN_ALPHAS = (1e-2, 1e-3, 1e-4, 1e-5, 1e-6)
REGIME_CS = (1.0, 10.0, 100.0)
TOPK_KS = (10, 20, 40)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sw(y: np.ndarray) -> np.ndarray:
    pos = int(y.sum())
    neg = len(y) - pos
    n = len(y)
    return np.where(y == 1, 0.5 * n / max(pos, 1), 0.5 * n / max(neg, 1))


def _fit_l2(X: np.ndarray, y: np.ndarray, C: float) -> LogisticRegression:
    clf = LogisticRegression(C=C, penalty="l2", solver="lbfgs", max_iter=2000)
    clf.fit(X, y, sample_weight=_sw(y))
    return clf


def _fit_l1(X: np.ndarray, y: np.ndarray, C: float) -> LogisticRegression:
    clf = LogisticRegression(C=C, penalty="l1", solver="liblinear", max_iter=2000)
    clf.fit(X, y, sample_weight=_sw(y))
    return clf


def _fit_en(X: np.ndarray, y: np.ndarray, alpha: float) -> SGDClassifier:
    clf = SGDClassifier(
        loss="log_loss",
        penalty="elasticnet",
        l1_ratio=0.5,
        alpha=alpha,
        max_iter=3000,
        tol=1e-4,
        random_state=SEED,
    )
    clf.fit(X, y, sample_weight=_sw(y))
    return clf


def _fit_gbdt(X: np.ndarray, y: np.ndarray) -> HistGradientBoostingClassifier:
    clf = HistGradientBoostingClassifier(
        max_depth=3,
        learning_rate=0.05,
        max_iter=200,
        l2_regularization=1.0,
        early_stopping=False,
        random_state=SEED,
    )
    clf.fit(X, y, sample_weight=_sw(y))
    return clf


def _score(clf: Any, X: np.ndarray) -> np.ndarray:
    if hasattr(clf, "predict_proba"):
        return clf.predict_proba(X)[:, 1]
    return clf.decision_function(X)


def _nonzero(clf: Any) -> Optional[int]:
    if hasattr(clf, "coef_"):
        return int((np.abs(clf.coef_[0]) > 1e-8).sum())
    return None


def _fold_data(fit_days, bounds, k, valid, label):
    va = fit_days[bounds[k] : bounds[k + 1]]
    tr = [d for i, d in enumerate(fit_days) if i < bounds[k] - EMBARGO or i >= bounds[k + 1] + EMBARGO]
    tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in tr]) if tr else np.array([], dtype=int)
    tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
    return tr_rows, va


def _cv_family(
    name: str,
    fit_predict: Callable[[np.ndarray, np.ndarray, np.ndarray, Any], tuple[Any, Any]],
    configs: tuple[Any, ...],
    X: np.ndarray,
    label: np.ndarray,
    valid: np.ndarray,
    codes: np.ndarray,
    fit_days: list[dict[str, Any]],
    bounds: np.ndarray,
) -> dict[str, Any]:
    rows_out: list[dict[str, Any]] = []
    for cfg in configs:
        ps: list[float] = []
        nz: list[int] = []
        for k in range(N_FOLDS):
            tr_rows, va = _fold_data(fit_days, bounds, k, valid, label)
            if len(tr_rows) == 0 or not va:
                continue
            state, Xuse = fit_predict(X, label[tr_rows].astype(int), tr_rows, cfg)
            nzv = _nonzero(state)
            if nzv is not None:
                nz.append(nzv)
            for d in va:
                rows = np.asarray(d["rows"], dtype=int)
                sc = np.full(len(codes), np.nan)
                rr = rows[valid[rows]]
                if len(rr):
                    sc[rr] = Xuse(rr)
                p = _day_precision(sc, rows, codes, set(int(c) for c in d["y_set"]), valid)
                if p is not None:
                    ps.append(p)
        rows_out.append({
            "config": cfg,
            "cv": round(float(np.mean(ps)), 6) if ps else None,
            "nonzero": (round(float(np.mean(nz)), 1) if nz else None),
        })
    best = None
    best_v = -1.0
    for r in rows_out:  # configs 已按“强->弱”排列，严格大于才替换
        v = r["cv"] if r["cv"] is not None else -1.0
        if v > best_v + 1e-12:
            best_v = v
            best = r
    return {"name": name, "configs": rows_out, "best": best}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 canonical model screen (offline)")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    parser.add_argument("--families", default="all",
                        help="comma list: l2_logistic,l1_logistic,elasticnet,hist_gbdt,regime_l2,topk_l2 or all")
    args = parser.parse_args(argv)

    prereg_sha = _sha256(PREREG)
    dedup = json.loads(DEDUP_JSON.read_text(encoding="utf-8"))
    clusters = [c for c in dedup["s4"]["clusters"] if not c["polarity_conflict"]]
    group_cores = [list(c["core"]) for c in clusters]
    group_keys = [c["core"] for c in clusters]
    assert len(group_cores) == 71

    dates, codes, ret, bench, U, x, regime, days = _load_data()
    new_raw, new_keys = _build_new_factors(dates, codes)
    factors = list(WEIGHTED_KEYS) + list(new_keys)
    M = np.concatenate([x.astype(float), new_raw], axis=1)
    print(f"rows={len(dates)} factors={len(factors)} groups={len(group_cores)}")

    print("group scores ...", flush=True)
    S = _build_group_scores(M, factors, dates, group_cores)
    valid = np.isfinite(S).mean(axis=1) >= MIN_GROUP_SHARE
    X = np.where(np.isfinite(S), S, 0.5)
    bear = (np.asarray(regime).astype(str) == "bear")
    Xaug = np.hstack([X, X * bear[:, None]])
    print(f"valid rows={int(valid.sum())} bear={int(bear.sum())}")

    label = np.full(len(dates), -1, dtype=int)
    for d in days:
        rows = np.asarray(d["rows"], dtype=int)
        yset = set(int(c) for c in d["y_set"])
        label[rows] = [1 if int(i) in yset else 0 for i in rows]

    train_days = [d for d in days if TRAIN_START <= str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if OOS_START <= str(d["date"]) <= OOS_END]
    fit_days = train_days[:-EMBARGO]
    bounds = np.linspace(0, len(fit_days), N_FOLDS + 1).astype(int)
    print(f"fit_days={len(fit_days)} oos_days={len(oos_days)}")

    ma_col = factors.index("c_ma60_bias")
    ma_score = np.where(valid, M[:, ma_col], np.nan)
    eq_score = np.where(valid, X.mean(axis=1), np.nan)

    def fp_l2(Xm, y, tr_rows, C):
        clf = _fit_l2(Xm[tr_rows], y, C)
        return clf, lambda rr: _score(clf, Xm[rr])

    def fp_l1(Xm, y, tr_rows, C):
        clf = _fit_l1(Xm[tr_rows], y, C)
        return clf, lambda rr: _score(clf, Xm[rr])

    def fp_en(Xm, y, tr_rows, alpha):
        clf = _fit_en(Xm[tr_rows], y, alpha)
        return clf, lambda rr: _score(clf, Xm[rr])

    def fp_gbdt(Xm, y, tr_rows, _cfg):
        clf = _fit_gbdt(Xm[tr_rows], y)
        return clf, lambda rr: _score(clf, Xm[rr])

    def fp_topk(Xm, y, tr_rows, k):
        full = _fit_l2(Xm[tr_rows], y, TOPK_C)
        sel = np.argsort(-np.abs(full.coef_[0]))[: int(k)]
        clf = _fit_l2(Xm[tr_rows][:, sel], y, TOPK_C)
        return clf, lambda rr: _score(clf, Xm[np.ix_(rr, sel)])

    fams = set(str(args.families).split(",")) if args.families != "all" else None
    want = lambda name: fams is None or name in fams

    print("CV: l2 ...", flush=True)
    res_l2 = _cv_family("l2_logistic", fp_l2, L2_CS, X, label, valid, codes, fit_days, bounds) if want("l2_logistic") else None
    print("CV: l1 ...", flush=True)
    res_l1 = _cv_family("l1_logistic", fp_l1, L1_CS, X, label, valid, codes, fit_days, bounds) if want("l1_logistic") else None
    print("CV: elasticnet ...", flush=True)
    res_en = _cv_family("elasticnet", fp_en, EN_ALPHAS, X, label, valid, codes, fit_days, bounds) if want("elasticnet") else None
    print("CV: gbdt ...", flush=True)
    res_gb = _cv_family("hist_gbdt", fp_gbdt, ("fixed",), X, label, valid, codes, fit_days, bounds) if want("hist_gbdt") else None
    print("CV: regime ...", flush=True)
    res_rg = _cv_family("regime_l2", fp_l2, REGIME_CS, Xaug, label, valid, codes, fit_days, bounds) if want("regime_l2") else None
    print("CV: topk ...", flush=True)
    res_tk = _cv_family("topk_l2", fp_topk, TOPK_KS, X, label, valid, codes, fit_days, bounds) if want("topk_l2") else None

    families = [f for f in (res_l2, res_l1, res_en, res_gb, res_rg, res_tk) if f is not None]
    for f in families:
        print(f"  {f['name']:14s} best={f['best']}")

    # CV baselines
    cv_ma: list[float] = []
    cv_eq: list[float] = []
    for k in range(N_FOLDS):
        _, va = _fold_data(fit_days, bounds, k, valid, label)
        for d in va:
            for score, acc in ((ma_score, cv_ma), (eq_score, cv_eq)):
                p = _day_precision(score, np.asarray(d["rows"], dtype=int), codes,
                                   set(int(c) for c in d["y_set"]), valid)
                if p is not None:
                    acc.append(p)
    cv_ma_m = float(np.mean(cv_ma))
    cv_eq_m = float(np.mean(cv_eq))
    print(f"CV baselines: ma60={cv_ma_m:.6f} equal={cv_eq_m:.6f}")

    # 最终拟合 + 2026 诊断
    def final_eval(family: dict[str, Any]) -> dict[str, Any]:
        cfg = family["best"]["config"]
        tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in fit_days])
        tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
        y = label[tr_rows].astype(int)
        name = family["name"]
        if name == "hist_gbdt":
            clf = _fit_gbdt(X[tr_rows], y)
            score_fn = lambda rr: _score(clf, X[rr])
            nz = None
            sel = None
        elif name == "regime_l2":
            clf = _fit_l2(Xaug[tr_rows], y, cfg)
            score_fn = lambda rr: _score(clf, Xaug[rr])
            nz = _nonzero(clf)
            sel = None
        elif name == "topk_l2":
            full = _fit_l2(X[tr_rows], y, TOPK_C)
            sel = np.argsort(-np.abs(full.coef_[0]))[: int(cfg)]
            clf = _fit_l2(X[tr_rows][:, sel], y, TOPK_C)
            score_fn = lambda rr: _score(clf, X[np.ix_(rr, sel)])
            nz = int(len(sel))
        else:
            fit_fn = {"l2_logistic": _fit_l2, "l1_logistic": _fit_l1, "elasticnet": _fit_en}[name]
            clf = fit_fn(X[tr_rows], y, cfg)
            score_fn = lambda rr: _score(clf, X[rr])
            nz = _nonzero(clf)
            sel = None
        ps: dict[str, float] = {}
        for d in oos_days:
            rows = np.asarray(d["rows"], dtype=int)
            sc = np.full(len(dates), np.nan)
            rr = rows[valid[rows]]
            if len(rr):
                sc[rr] = score_fn(rr)
            p = _day_precision(sc, rows, codes, set(int(c) for c in d["y_set"]), valid)
            if p is not None:
                ps[str(d["date"])] = float(p)
        selected = [group_keys[i] for i in sel] if sel is not None and len(sel) <= 45 else None
        return {
            "family": name,
            "config": cfg,
            "nonzero": nz,
            "oos_precision30": round(float(np.mean(list(ps.values()))), 6) if ps else None,
            "selected_groups": selected,
            "oos": ps,
        }

    finals = [final_eval(f) for f in families]
    oos_ma = {}
    oos_eq = {}
    for d in oos_days:
        rows = np.asarray(d["rows"], dtype=int)
        yset = set(int(c) for c in d["y_set"])
        for score, acc in ((ma_score, oos_ma), (eq_score, oos_eq)):
            p = _day_precision(score, rows, codes, yset, valid)
            if p is not None:
                acc[str(d["date"])] = float(p)

    for f in finals:
        keys = sorted(set(f["oos"]) & set(oos_ma))
        if keys:
            diff = {d: f["oos"][d] - oos_ma[d] for d in keys}
            st = block_bootstrap_stats({d: [v] for d, v in diff.items()},
                                       block_len=5, n_bootstrap=2000, seed=SEED)
            f["delta_vs_ma60_pp"] = round(100.0 * float(st["mean"]), 4)
            f["ci95_vs_ma60_pp"] = [round(100.0 * v, 4) for v in st["ci95"]]
            f["p_vs_ma60"] = round(float(st["p_gt0"]), 6)
        else:
            f["delta_vs_ma60_pp"] = None
            f["ci95_vs_ma60_pp"] = None
            f["p_vs_ma60"] = None
        k2 = sorted(set(f["oos"]) & set(oos_eq))
        if k2:
            d2 = {d: f["oos"][d] - oos_eq[d] for d in k2}
            st2 = block_bootstrap_stats({d: [v] for d, v in d2.items()},
                                        block_len=5, n_bootstrap=2000, seed=SEED)
            f["delta_vs_equal_pp"] = round(100.0 * float(st2["mean"]), 4)
            f["ci95_vs_equal_pp"] = [round(100.0 * v, 4) for v in st2["ci95"]]
        else:
            f["delta_vs_equal_pp"] = None
            f["ci95_vs_equal_pp"] = None
        f.pop("oos", None)

    cv_best = max(families, key=lambda f: f["best"]["cv"] if f["best"] else -1.0)
    cv_candidates = [f["name"] for f in families
                     if f["best"] and f["best"]["cv"] > max(cv_ma_m, cv_eq_m)]
    status = "cv_candidate_found" if cv_candidates else "no_cv_candidate"

    result = {
        "meta": {
            "status": status,
            "prereg_sha256": prereg_sha,
            "structure_sha256": _sha256(DEDUP_JSON),
            "dataset_sha256": _sha256(DATASET),
            "n_groups": len(group_cores),
            "folds": N_FOLDS,
            "embargo_days": EMBARGO,
            "fit_days": len(fit_days),
            "oos_days": len(oos_days),
            "selection": "train purged CV only; 2026 diagnostic only",
        },
        "cv": {
            "families": families,
            "ma60": round(cv_ma_m, 6),
            "equal_weight": round(cv_eq_m, 6),
            "best_family": cv_best["name"] if cv_best["best"] else None,
            "candidates_above_baselines": cv_candidates,
        },
        "oos_diagnostic": {
            "families": finals,
            "ma60": round(float(np.mean(list(oos_ma.values()))), 6) if oos_ma else None,
            "equal_weight": round(float(np.mean(list(oos_eq.values()))), 6) if oos_eq else None,
            "note": "2026 仅诊断；跨家族 max 有选择偏差；不得据此重选",
        },
        "decision": {
            "confirmed": False,
            "next": "fresh window after 2026-11-09 (>=60 trading days) for any candidate",
        },
    }
    Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"written {args.json}")
    print(f"status={status} cv_best={cv_best['name']} "
          f"cv={cv_best['best']['cv'] if cv_best['best'] else None}")
    return 0 if cv_candidates else 3


if __name__ == "__main__":
    raise SystemExit(main())
