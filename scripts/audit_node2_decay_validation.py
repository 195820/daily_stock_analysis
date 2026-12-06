#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Node 2 time-decay independent validation (offline).

预注册:`docs/got/archive/node2_node6/GOT_NODE2_DECAY_VALIDATION_PREREGISTRATION_20261130.md`
- base77 / base77_decay / reg_d2_150_decay;
- static OOS + quarterly walk-forward (5-day embargo).
不切生产。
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
from scripts.audit_node2_capacity import _compare, _daily_recall, _fit, _mean, _monthly, _sw  # noqa: E402
from scripts.audit_node2_utility_regression import _fit_reg, _fold, _utility_target  # noqa: E402

warnings.filterwarnings("ignore")
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_decay_validation.json"
REMOVE = ("c_reversal_5", "vwap_dev20", "breadth_price_divergence_5")
BASE_CFG = {"depth": 3, "it": 200, "leaves": 31, "l2": 1.0, "min_leaf": 20}
REG_CFG = {"depth": 2, "it": 150, "leaves": 31, "l2": 1.0, "min_leaf": 20, "lr": 0.05}
HALF_LIFE = 250.0


def _fit_clf_decay(
    X: np.ndarray, y: np.ndarray, w: np.ndarray
) -> HistGradientBoostingClassifier:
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
    clf.fit(X, y, sample_weight=_sw(y) * w)
    return clf


def _fit_reg_decay(
    X: np.ndarray, y: np.ndarray, w: np.ndarray
) -> HistGradientBoostingRegressor:
    reg = HistGradientBoostingRegressor(
        loss="squared_error",
        max_depth=int(REG_CFG["depth"]),
        learning_rate=float(REG_CFG.get("lr", 0.05)),
        max_iter=int(REG_CFG["it"]),
        max_leaf_nodes=REG_CFG["leaves"],
        l2_regularization=float(REG_CFG["l2"]),
        min_samples_leaf=int(REG_CFG["min_leaf"]),
        early_stopping=False,
        random_state=42,
        max_features=1.0,
    )
    reg.fit(X, y, sample_weight=w)
    return reg


def _decay(
    rows: np.ndarray, p_start: int, dates: np.ndarray, date_pos: dict[str, int]
) -> np.ndarray:
    p = np.asarray([date_pos[str(dates[r])] for r in rows], dtype=float)
    return np.power(2.0, -np.abs(p - p_start) / HALF_LIFE)


def _fit_variant(
    X: np.ndarray,
    tr_rows: np.ndarray,
    y_clf: np.ndarray,
    y_reg: np.ndarray,
    model: str,
    decay: bool,
    p_start: int,
    dates: np.ndarray,
    date_pos: dict[str, int],
) -> Any:
    if model == "clf":
        if decay:
            return _fit_clf_decay(X[tr_rows], y_clf, _decay(tr_rows, p_start, dates, date_pos))
        return _fit(X[tr_rows], y_clf, BASE_CFG)
    w = _decay(tr_rows, p_start, dates, date_pos) if decay else np.ones(len(tr_rows), dtype=float)
    return _fit_reg_decay(X[tr_rows], y_reg, w)


def _predict(m: Any, X: np.ndarray, model: str) -> np.ndarray:
    return m.predict_proba(X)[:, 1] if model == "clf" else m.predict(X)


def _run_static(
    X: np.ndarray,
    model: str,
    decay: bool,
    label: np.ndarray,
    util: np.ndarray,
    valid: np.ndarray,
    fit_days: list[dict[str, Any]],
    oos_days: list[dict[str, Any]],
    bounds: np.ndarray,
    dates: np.ndarray,
    date_pos: dict[str, int],
    n: int,
) -> tuple[np.ndarray, np.ndarray, list[dict[str, Any]]]:
    oof = np.full(n, np.nan)
    oof_days: list[dict[str, Any]] = []
    for k in range(N_FOLDS):
        tr_rows, va = _fold(fit_days, bounds, k)
        tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
        if len(tr_rows) == 0 or not va:
            continue
        p_start = date_pos[str(va[0]["date"])]
        m = _fit_variant(
            X, tr_rows, label[tr_rows].astype(int), util[tr_rows],
            model, decay, p_start, dates, date_pos,
        )
        for d in va:
            rows = np.asarray(d["rows"], dtype=int)
            rows = rows[valid[rows]]
            if len(rows):
                oof[rows] = _predict(m, X[rows], model)
        oof_days.extend(va)
    tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in fit_days])
    tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
    p_start = date_pos[str(oos_days[0]["date"])]
    m = _fit_variant(
        X, tr_rows, label[tr_rows].astype(int), util[tr_rows],
        model, decay, p_start, dates, date_pos,
    )
    oos = np.full(n, np.nan)
    for d in oos_days:
        rows = np.asarray(d["rows"], dtype=int)
        rows = rows[valid[rows]]
        if len(rows):
            oos[rows] = _predict(m, X[rows], model)
    return oof, oos, oof_days


def _quarter_key(date: str) -> str:
    return f"{date[:4]}Q{(int(date[5:7]) - 1) // 3 + 1}"


def _run_wf(
    X: np.ndarray,
    model: str,
    decay: bool,
    label: np.ndarray,
    util: np.ndarray,
    valid: np.ndarray,
    days: list[dict[str, Any]],
    oos_days: list[dict[str, Any]],
    dates: np.ndarray,
    unique_dates: list[str],
    date_pos: dict[str, int],
    n: int,
) -> np.ndarray:
    by_q: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in oos_days:
        by_q[_quarter_key(str(d["date"]))].append(d)
    oos = np.full(n, np.nan)
    for q in sorted(by_q):
        q_days = by_q[q]
        first = str(q_days[0]["date"])
        p_start = date_pos[first]
        cutoff = unique_dates[max(0, p_start - 6)]  # 5 trading-day embargo
        tr_days = [d for d in days if TRAIN_START <= str(d["date"]) <= cutoff]
        tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in tr_days]) if tr_days else np.array([], dtype=int)
        tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
        if len(tr_rows) == 0:
            continue
        m = _fit_variant(
            X, tr_rows, label[tr_rows].astype(int), util[tr_rows],
            model, decay, p_start, dates, date_pos,
        )
        for d in q_days:
            rows = np.asarray(d["rows"], dtype=int)
            rows = rows[valid[rows]]
            if len(rows):
                oos[rows] = _predict(m, X[rows], model)
        print(f"  wf {q} {model} decay={decay} cutoff={cutoff}", flush=True)
    return oos


def _one_sided_p(diffs: np.ndarray, block: int = 5, n_boot: int = 2000) -> float:
    blocks = [diffs[i : i + block] for i in range(0, len(diffs), block)]
    rng = np.random.default_rng(42)
    means = []
    for _ in range(n_boot):
        pick = rng.integers(0, len(blocks), len(blocks))
        means.append(float(np.concatenate([blocks[i] for i in pick]).mean()))
    return float((np.asarray(means) <= 0).mean())


def _bh(pvals: list[float], alpha: float = 0.10) -> list[bool]:
    m = len(pvals)
    order = np.argsort(pvals)
    reject = [False] * m
    passed = -1
    for rank, idx in enumerate(order):
        if pvals[idx] <= alpha * (rank + 1) / m:
            passed = rank
    if passed >= 0:
        for rank in range(passed + 1):
            reject[int(order[rank])] = True
    return reject


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 decay validation")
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
    X = np.where(np.isfinite(S), S, 0.5)[:, keep]

    label = np.full(len(dates), -1, dtype=int)
    for d in days:
        rows = np.asarray(d["rows"], dtype=int)
        ys = d["y_set"]
        label[rows] = [1 if int(i) in ys else 0 for i in rows]
    util = _utility_target(days, codes, U, len(dates))
    unique_dates = sorted(set(dates.tolist()))
    date_pos = {d: i for i, d in enumerate(unique_dates)}

    train_days = [d for d in days if TRAIN_START <= str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if OOS_START <= str(d["date"]) <= OOS_END]
    fit_days = train_days[:-EMBARGO]
    bounds = np.linspace(0, len(fit_days), N_FOLDS + 1).astype(int)

    variants = {
        "base77": ("clf", False),
        "base77_decay": ("clf", True),
        "reg_d2_150_decay": ("reg", True),
    }
    out: dict[str, Any] = {
        "meta": {"status": "decay_validation", "n_features": int(X.shape[1]), "half_life": HALF_LIFE},
        "variants": {},
    }
    for name, (model, decay) in variants.items():
        oof, oos, oof_days = _run_static(
            X, model, decay, label, util, valid, fit_days, oos_days, bounds,
            dates, date_pos, len(dates),
        )
        o100 = _daily_recall(oof, oof_days, 100, codes, valid)
        o150 = _daily_recall(oof, oof_days, 150, codes, valid)
        d100 = _daily_recall(oos, oos_days, 100, codes, valid)
        d150 = _daily_recall(oos, oos_days, 150, codes, valid)
        out["variants"][f"{name}_static"] = {
            "model": model,
            "decay": decay,
            "oof_recall_at_k_top30": {"100": _mean(o100.values()), "150": _mean(o150.values())},
            "oos_recall_at_k_top30": {"100": _mean(d100.values()), "150": _mean(d150.values())},
            "oof_daily_k100": o100,
            "oos_daily_k100": d100,
            "oos_daily_k150": d150,
            "oos_monthly_k100": _monthly(d100),
        }
        print(name, "static", out["variants"][f"{name}_static"]["oos_recall_at_k_top30"], flush=True)

    for name, (model, decay) in variants.items():
        oos = _run_wf(
            X, model, decay, label, util, valid, days, oos_days,
            dates, unique_dates, date_pos, len(dates),
        )
        d100 = _daily_recall(oos, oos_days, 100, codes, valid)
        d150 = _daily_recall(oos, oos_days, 150, codes, valid)
        out["variants"][f"{name}_wf"] = {
            "model": model,
            "decay": decay,
            "oos_recall_at_k_top30": {"100": _mean(d100.values()), "150": _mean(d150.values())},
            "oos_daily_k100": d100,
            "oos_daily_k150": d150,
            "oos_monthly_k100": _monthly(d100),
        }
        print(name, "wf", out["variants"][f"{name}_wf"]["oos_recall_at_k_top30"], flush=True)

    base_wf = out["variants"]["base77_wf"]
    base_wf_k100 = base_wf["oos_recall_at_k_top30"]["100"]
    base_wf_k150 = base_wf["oos_recall_at_k_top30"]["150"]
    tests = ["base77_decay_wf", "reg_d2_150_decay_wf"]
    pvals: list[float] = []
    for name in tests:
        row = out["variants"][name]
        row["vs_base_wf_k100"] = _compare(row["oos_daily_k100"], base_wf["oos_daily_k100"])
        row["vs_base_wf_k150"] = _compare(row["oos_daily_k150"], base_wf["oos_daily_k150"])
        ds = sorted(set(row["oos_daily_k100"]) & set(base_wf["oos_daily_k100"]))
        diffs = np.asarray([row["oos_daily_k100"][d] - base_wf["oos_daily_k100"][d] for d in ds])
        p = _one_sided_p(diffs)
        row["p_one_sided_oos_k100"] = round(p, 6)
        pvals.append(p)
    rejects = _bh(pvals, 0.10)
    for name, rej in zip(tests, rejects):
        row = out["variants"][name]
        row["bh_q10_pass"] = bool(rej)
        row["pass"] = bool(
            rej
            and row["oos_recall_at_k_top30"]["100"] > base_wf_k100
            and row["oos_recall_at_k_top30"]["150"] >= base_wf_k150 - 0.005
        )

    # static comparisons
    base_s = out["variants"]["base77_static"]
    for name in ["base77_decay_static", "reg_d2_150_decay_static"]:
        row = out["variants"][name]
        row["vs_base_static_k100"] = _compare(row["oos_daily_k100"], base_s["oos_daily_k100"])
        row["vs_base_static_k150"] = _compare(row["oos_daily_k150"], base_s["oos_daily_k150"])

    out["meta"]["base_static_k100"] = base_s["oos_recall_at_k_top30"]["100"]
    out["meta"]["base_static_k150"] = base_s["oos_recall_at_k_top30"]["150"]
    out["meta"]["base_wf_k100"] = base_wf_k100
    out["meta"]["base_wf_k150"] = base_wf_k150
    Path(args.json).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {args.json}", flush=True)
    for name in tests:
        row = out["variants"][name]
        print(
            name,
            "wf", row["oos_recall_at_k_top30"],
            "d100", row["vs_base_wf_k100"]["mean"],
            "p", row["p_one_sided_oos_k100"],
            "bh", row["bh_q10_pass"],
            "pass", row["pass"],
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
