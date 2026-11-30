#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 二分召回门控诊断（offline）.

Node 2 的职责：用 P(top30) 的二分门控产生高召回候选池；最终排序/胜率归 Node 6。
- 在 train OOF 概率上选阈值 tau（目标 recall 70/80/90%）
- 2026 诊断：recall、候选池大小、precision
- 对照：同一候选池大小 K 下 ma60 / 80 单元等权 的 recall@K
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

warnings.filterwarnings("ignore")

TRAIN_START = "2024-07-17"
TRAIN_END = "2025-12-31"
OOS_START = "2026-01-05"
OOS_END = "2026-11-02"
N_FOLDS = 4
EMBARGO = 5
MIN_UNIT_SHARE = 0.80
TARGETS = (0.70, 0.80, 0.90)
DEDUP = ROOT / "data" / "_replay" / "node2_canonical_dedup.json"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_recall_gate.json"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Binary recall gate diagnostic")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    dedup = json.loads(DEDUP.read_text(encoding="utf-8"))
    units = list(dedup["s3"]["units"])

    dates, codes, ret, bench, U, x, regime, days = _load_data()
    new_raw, new_keys = _build_new_factors(dates, codes)
    factors = list(WEIGHTED_KEYS) + list(new_keys)
    M = np.concatenate([x.astype(float), new_raw], axis=1)
    S = _build_group_scores(M, factors, dates, [[k] for k in units])
    valid = np.isfinite(S).mean(axis=1) >= MIN_UNIT_SHARE
    X = np.where(np.isfinite(S), S, 0.5)
    print(f"rows={len(dates)} units={len(units)} valid={int(valid.sum())}", flush=True)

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

    # OOF 概率
    oof = np.full(len(dates), np.nan)
    for k in range(N_FOLDS):
        tr_rows, va = fold_rows(k)
        if len(tr_rows) == 0 or not va:
            continue
        clf = _fit_gbdt(X[tr_rows], label[tr_rows].astype(int))
        for d in va:
            rows = np.asarray(d["rows"], dtype=int)
            rr = rows[valid[rows]]
            if len(rr):
                oof[rr] = clf.predict_proba(X[rr])[:, 1]
    print("OOF done", flush=True)

    fit_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in fit_days])
    fit_rows = fit_rows[valid[fit_rows] & (label[fit_rows] >= 0) & np.isfinite(oof[fit_rows])]
    y_fit = label[fit_rows].astype(int)
    p_fit = oof[fit_rows]
    order = np.argsort(-p_fit)
    y_sorted = y_fit[order]
    total_pos = int(y_sorted.sum())
    cum = np.cumsum(y_sorted)

    def choose_tau(target: float) -> float:
        need = int(np.ceil(target * total_pos))
        idx = int(np.searchsorted(cum, need))
        idx = min(idx, len(order) - 1)
        return float(p_fit[order[idx]])

    def gate_stats(prob: np.ndarray, day_list: list[dict[str, Any]], tau: float) -> dict[str, Any]:
        recs = []
        pools = []
        precs = []
        for d in day_list:
            rows = np.asarray(d["rows"], dtype=int)
            rr = rows[valid[rows] & np.isfinite(prob[rows])]
            if len(rr) == 0:
                continue
            y = set(int(v) for v in d["y_set"])
            sel = [i for i in rr if prob[i] >= tau]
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

    def recall_at_k(score: np.ndarray, day_list: list[dict[str, Any]], K: int) -> float:
        recs = []
        for d in day_list:
            rows = np.asarray(d["rows"], dtype=int)
            rr = rows[valid[rows] & np.isfinite(score[rows])]
            if len(rr) < K:
                continue
            top = sorted(rr.tolist(), key=lambda i: (-float(score[i]), str(codes[i])))[:K]
            y = set(int(v) for v in d["y_set"])
            recs.append(sum(1 for i in top if i in y) / float(len(y)))
        return float(np.mean(recs)) if recs else float("nan")

    ma_col = factors.index("c_ma60_bias")
    ma = np.where(valid, M[:, ma_col], np.nan)
    eq = np.where(valid, X.mean(axis=1), np.nan)

    # 最终模型（train 全部 fit_days）预测 2026
    tr_rows = fit_rows
    clf = _fit_gbdt(X[tr_rows], label[tr_rows].astype(int))
    oos_prob = np.full(len(dates), np.nan)
    for d in oos_days:
        rows = np.asarray(d["rows"], dtype=int)
        rr = rows[valid[rows]]
        if len(rr):
            oos_prob[rr] = clf.predict_proba(X[rr])[:, 1]

    out: dict[str, Any] = {}
    for target in TARGETS:
        tau = choose_tau(target)
        tr = gate_stats(oof, fit_days, tau)
        oo = gate_stats(oos_prob, oos_days, tau)
        K = int(round(oo["pool_mean"] or 0))
        out[f"recall_{int(target*100)}"] = {
            "tau": round(tau, 6),
            "train": tr,
            "oos": oo,
            "baseline_same_K": {
                "K": K,
                "ma60_recall_at_K": round(recall_at_k(ma, oos_days, K), 6) if K else None,
                "equal_unit_recall_at_K": round(recall_at_k(eq, oos_days, K), 6) if K else None,
            },
        }
        print(f"target={target} tau={tau:.4f} train={tr} oos={oo}", flush=True)

    # 固定 τ=0.5（自然二分类边界）
    tau5 = 0.5
    tr5 = gate_stats(oof, fit_days, tau5)
    oo5 = gate_stats(oos_prob, oos_days, tau5)
    K5 = int(round(oo5["pool_mean"] or 0))
    d0 = oos_days[0]
    rows0 = np.asarray(d0["rows"], dtype=int)
    rr0 = rows0[valid[rows0] & np.isfinite(oos_prob[rows0])]
    sel0 = [i for i in rr0 if oos_prob[i] >= tau5]
    y0 = set(int(v) for v in d0["y_set"])
    hits0 = sum(1 for i in sel0 if i in y0)
    sample = {
        "date": str(d0["date"]),
        "boards": int(len(rr0)),
        "K": int(len(sel0)),
        "hits": int(hits0),
        "recall": round(hits0 / float(len(y0)), 6),
        "precision": round(hits0 / float(len(sel0)), 6) if sel0 else None,
    }
    fixed5 = {
        "tau": tau5,
        "train": tr5,
        "oos": oo5,
        "baseline_same_K": {
            "K": K5,
            "ma60_recall_at_K": round(recall_at_k(ma, oos_days, K5), 6) if K5 else None,
            "equal_unit_recall_at_K": round(recall_at_k(eq, oos_days, K5), 6) if K5 else None,
        },
        "sample_day": sample,
    }
    print(f"tau=0.5 train={tr5} oos={oo5} sample={sample}", flush=True)

    # 排序基线：recall@K
    ks = [50, 100, 150, 200]
    rank = {}
    for K in ks:
        rank[str(K)] = {
            "gbdt": round(recall_at_k(np.where(valid, oos_prob, np.nan), oos_days, K), 6),
            "ma60": round(recall_at_k(ma, oos_days, K), 6),
            "equal_unit": round(recall_at_k(eq, oos_days, K), 6),
        }
    result = {
        "meta": {
            "status": "binary_recall_gate_diagnostic",
            "n_units": len(units),
            "folds": N_FOLDS,
            "embargo_days": EMBARGO,
            "targets": list(TARGETS),
            "note": "Node 2 = recall gate; Node 6 = final ranking/win rate; 2026 diagnostic",
        },
        "gate": out,
        "fixed_tau_0.5": fixed5,
        "recall_at_k": rank,
    }
    Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"written {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
