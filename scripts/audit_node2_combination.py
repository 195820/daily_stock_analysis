#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Node 2 combination / information-increment controls (offline).

预注册:`docs/got/archive/node2_node6/GOT_NODE2_COMBINATION_PREREGISTRATION_20261130.md`
- reg_d2_150; reg_d2_150_decay (H=250);
- rank_delta (Fold0 top15, 3d/5d rank delta);
- regime_ctx (dispersion / turnover / momentum concentration, 252d pct).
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
from scipy.stats import spearmanr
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
from scripts.audit_node2_single_ranking_lane import BOARD_CACHE  # noqa: E402
from scripts.audit_node2_utility_regression import _fold, _utility_target  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402
from scripts.phase5_extended_audit import _board_indices  # noqa: E402

warnings.filterwarnings("ignore")
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_combination.json"
REMOVE = ("c_reversal_5", "vwap_dev20", "breadth_price_divergence_5")
BASE_CFG = {"depth": 3, "it": 200, "leaves": 31, "l2": 1.0, "min_leaf": 20}
REG_CFG = {"depth": 2, "it": 150, "leaves": 31, "l2": 1.0, "min_leaf": 20, "lr": 0.05}
HALF_LIFE = 250.0


def _fit_reg(
    X: np.ndarray,
    y: np.ndarray,
    cfg: dict[str, Any],
    sample_weight: Optional[np.ndarray] = None,
) -> HistGradientBoostingRegressor:
    reg = HistGradientBoostingRegressor(
        loss="squared_error",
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
    reg.fit(X, y, sample_weight=sample_weight)
    return reg


def _core_factors(
    S: np.ndarray,
    U: np.ndarray,
    dates: np.ndarray,
    tr_rows: np.ndarray,
) -> list[int]:
    by_date: dict[str, list[int]] = defaultdict(list)
    for r in tr_rows.tolist():
        by_date[str(dates[r])].append(r)
    ics: list[float] = []
    for f in range(S.shape[1]):
        daily: list[float] = []
        for rows in by_date.values():
            rr = np.asarray(rows, dtype=int)
            x = S[rr, f]
            u = U[rr]
            ok = np.isfinite(x) & np.isfinite(u)
            if int(ok.sum()) < 10:
                continue
            rho = spearmanr(x[ok], u[ok]).correlation
            if np.isfinite(rho):
                daily.append(float(rho))
        ics.append(float(np.mean(daily)) if daily else 0.0)
    order = np.argsort(-np.abs(np.asarray(ics)))[:15]
    return order.tolist()


def _rank_delta(
    S: np.ndarray,
    dates: np.ndarray,
    codes: np.ndarray,
    core: list[int],
) -> np.ndarray:
    unique_dates = sorted(set(dates.tolist()))
    date_pos = {d: i for i, d in enumerate(unique_dates)}
    row_lookup = {(str(dates[r]), str(codes[r])): r for r in range(len(dates))}
    out = np.zeros((len(dates), len(core) * 2), dtype=float)
    for j, f in enumerate(core):
        for lag, off in ((3, 0), (5, 1)):
            col = j * 2 + off
            for r in range(len(dates)):
                p = date_pos[str(dates[r])]
                if p < lag:
                    continue
                # lag row by panel trading-date sequence, same code
                lr = row_lookup.get((unique_dates[p - lag], str(codes[r])))
                if lr is None:
                    continue
                a = S[r, f]
                b = S[lr, f]
                if np.isfinite(a) and np.isfinite(b):
                    out[r, col] = float(a - b)
    return out


def _rolling_pct(series: np.ndarray) -> np.ndarray:
    out = np.full(len(series), np.nan, dtype=float)
    for i in range(len(series)):
        if not np.isfinite(series[i]):
            continue
        w = series[max(0, i - 251) : i + 1]
        w = w[np.isfinite(w)]
        if len(w) >= 60:
            out[i] = float((w < series[i]).mean())
    return out


def _regime_context(
    dates: np.ndarray,
    M: np.ndarray,
    factors: list[str],
    payload: dict[str, Any],
    indices: dict[str, dict[str, int]],
) -> np.ndarray:
    unique_dates = sorted(set(dates.tolist()))
    by_date: dict[str, list[int]] = defaultdict(list)
    for r, d in enumerate(dates.tolist()):
        by_date[str(d)].append(r)
    f_tv = factors.index("b_turnover_expansion")
    f_rrg = factors.index("b_rrg_ratio_20")
    disp = np.full(len(unique_dates), np.nan, dtype=float)
    turnover = np.full(len(unique_dates), np.nan, dtype=float)
    conc = np.full(len(unique_dates), np.nan, dtype=float)
    for i, d in enumerate(unique_dates):
        rets: list[float] = []
        for c, idx in indices.items():
            j = idx.get(d)
            if j is None or j < 1:
                continue
            close = payload.get(c, {}).get("close")
            if not close or close[j] is None or close[j - 1] in (None, 0):
                continue
            rets.append(float(close[j] / close[j - 1] - 1.0))
        if len(rets) >= 100:
            disp[i] = float(np.std(rets))
        rows = np.asarray(by_date.get(d, []), dtype=int)
        if len(rows) == 0:
            continue
        tv = M[rows, f_tv]
        tv = tv[np.isfinite(tv)]
        if len(tv) >= 100:
            turnover[i] = float(np.mean(tv))
        rv = M[rows, f_rrg]
        rv = rv[np.isfinite(rv)]
        if len(rv) >= 100:
            top = float(np.percentile(rv, 90))
            head = rv[rv >= top]
            if len(head):
                conc[i] = float(np.mean(head) - np.median(rv))
    cols = np.column_stack([_rolling_pct(disp), _rolling_pct(turnover), _rolling_pct(conc)])
    out = np.full((len(dates), 3), 0.5, dtype=float)
    for i, d in enumerate(unique_dates):
        rows = np.asarray(by_date.get(d, []), dtype=int)
        if len(rows) == 0:
            continue
        row = cols[i]
        for j in range(3):
            if np.isfinite(row[j]):
                out[rows, j] = float(row[j])
    return out


def _run_variant(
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
        y = label[tr_rows].astype(int) if model == "clf" else util[tr_rows]
        sw = None
        if decay:
            p_va = date_pos[str(va[0]["date"])]
            p_tr = np.asarray([date_pos[str(dates[r])] for r in tr_rows], dtype=float)
            sw = np.power(2.0, -np.abs(p_tr - p_va) / HALF_LIFE)
        if model == "clf":
            m = _fit(X[tr_rows], y, BASE_CFG)
        else:
            m = _fit_reg(X[tr_rows], y, REG_CFG, sample_weight=sw)
        for d in va:
            rows = np.asarray(d["rows"], dtype=int)
            rows = rows[valid[rows]]
            if len(rows):
                oof[rows] = m.predict_proba(X[rows])[:, 1] if model == "clf" else m.predict(X[rows])
        oof_days.extend(va)
    tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in fit_days])
    tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
    y = label[tr_rows].astype(int) if model == "clf" else util[tr_rows]
    sw = None
    if decay:
        p_oos = date_pos[str(oos_days[0]["date"])]
        p_tr = np.asarray([date_pos[str(dates[r])] for r in tr_rows], dtype=float)
        sw = np.power(2.0, -np.abs(p_tr - p_oos) / HALF_LIFE)
    m = _fit(X[tr_rows], y, BASE_CFG) if model == "clf" else _fit_reg(X[tr_rows], y, REG_CFG, sample_weight=sw)
    oos = np.full(n, np.nan)
    for d in oos_days:
        rows = np.asarray(d["rows"], dtype=int)
        rows = rows[valid[rows]]
        if len(rows):
            oos[rows] = m.predict_proba(X[rows])[:, 1] if model == "clf" else m.predict(X[rows])
    return oof, oos, oof_days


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
    passed_rank = -1
    for rank, idx in enumerate(order):
        if pvals[idx] <= alpha * (rank + 1) / m:
            passed_rank = rank
    if passed_rank >= 0:
        for rank in range(passed_rank + 1):
            reject[int(order[rank])] = True
    return reject


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 combination controls")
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
    S_feat = S[:, keep]
    X_base = np.where(np.isfinite(S_feat), S_feat, 0.5)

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

    tr0, _ = _fold(fit_days, bounds, 0)
    tr0 = tr0[valid[tr0] & (label[tr0] >= 0)]
    core = _core_factors(S_feat, U, dates, tr0)
    print("core factors", [units[keep[i]] for i in core], flush=True)
    delta = _rank_delta(S_feat, dates, codes, core)
    X_rank = np.concatenate([X_base, delta], axis=1)

    payload = _load_json(BOARD_CACHE)
    indices = _board_indices(payload)
    ctx = _regime_context(dates, M, factors, payload, indices)
    X_regime = np.concatenate([X_base, ctx], axis=1)

    variants = {
        "base77": {"X": X_base, "model": "clf", "decay": False},
        "reg_d2_150": {"X": X_base, "model": "reg", "decay": False},
        "reg_d2_150_decay": {"X": X_base, "model": "reg", "decay": True},
        "rank_delta": {"X": X_rank, "model": "clf", "decay": False},
        "regime_ctx": {"X": X_regime, "model": "clf", "decay": False},
    }
    rows: dict[str, Any] = {}
    for name, cfg in variants.items():
        oof, oos, oof_days = _run_variant(
            cfg["X"], cfg["model"], cfg["decay"], label, util, valid,
            fit_days, oos_days, bounds, dates, date_pos, len(dates),
        )
        o100 = _daily_recall(oof, oof_days, 100, codes, valid)
        o150 = _daily_recall(oof, oof_days, 150, codes, valid)
        d100 = _daily_recall(oos, oos_days, 100, codes, valid)
        d150 = _daily_recall(oos, oos_days, 150, codes, valid)
        rows[name] = {
            "model": cfg["model"],
            "decay": cfg["decay"],
            "n_features": int(cfg["X"].shape[1]),
            "oof_recall_at_k_top30": {"100": _mean(o100.values()), "150": _mean(o150.values())},
            "oos_recall_at_k_top30": {"100": _mean(d100.values()), "150": _mean(d150.values())},
            "oof_daily_k100": o100,
            "oos_daily_k100": d100,
            "oos_daily_k150": d150,
            "oos_monthly_k100": _monthly(d100),
        }
        print(name, rows[name]["oof_recall_at_k_top30"], rows[name]["oos_recall_at_k_top30"], flush=True)

    base = rows["base77"]
    base_k100 = base["oos_recall_at_k_top30"]["100"]
    base_k150 = base["oos_recall_at_k_top30"]["150"]
    tests = ["reg_d2_150", "reg_d2_150_decay", "rank_delta", "regime_ctx"]
    pvals: list[float] = []
    for name in tests:
        row = rows[name]
        row["vs_base_oos_k100"] = _compare(row["oos_daily_k100"], base["oos_daily_k100"])
        row["vs_base_oos_k150"] = _compare(row["oos_daily_k150"], base["oos_daily_k150"])
        dates_ = sorted(set(row["oos_daily_k100"]) & set(base["oos_daily_k100"]))
        diffs = np.asarray([row["oos_daily_k100"][d] - base["oos_daily_k100"][d] for d in dates_])
        p = _one_sided_p(diffs)
        row["p_one_sided_oos_k100"] = round(p, 6)
        pvals.append(p)
    rejects = _bh(pvals, 0.10)
    for name, rej in zip(tests, rejects):
        row = rows[name]
        row["bh_q10_pass"] = bool(rej)
        row["pass"] = bool(
            rej
            and row["oos_recall_at_k_top30"]["100"] > base_k100
            and row["oos_recall_at_k_top30"]["150"] >= base_k150 - 0.005
        )

    out = {
        "meta": {
            "status": "combination_controls",
            "n_features": int(X_base.shape[1]),
            "n_units": len(units),
            "core_factors": [units[keep[i]] for i in core],
            "core_idx": core,
            "base_oos_k100": base_k100,
            "base_oos_k150": base_k150,
            "half_life": HALF_LIFE,
        },
        "variants": rows,
    }
    Path(args.json).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {args.json}", flush=True)
    for name in tests:
        row = rows[name]
        print(
            name,
            "oos", row["oos_recall_at_k_top30"],
            "d100", row["vs_base_oos_k100"]["mean"],
            "p", row["p_one_sided_oos_k100"],
            "bh", row["bh_q10_pass"],
            "pass", row["pass"],
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
