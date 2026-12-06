#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Node 2 reverse capacity grid (offline).

预注册:`docs/got/archive/node2_node6/GOT_NODE2_SHRINKAGE_PREREGISTRATION_20261130.md`
- dedup77; same rows/folds/labels;
- depth 2/3 + early iterations; no new capacity.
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
from scripts.audit_node2_capacity import _compare, _daily_recall, _mean, _monthly, _run  # noqa: E402

warnings.filterwarnings("ignore")
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_shallow_grid.json"
REMOVE = ("c_reversal_5", "vwap_dev20", "breadth_price_divergence_5")

VARIANTS: dict[str, dict[str, Any]] = {
    "d2_100": {"depth": 2, "it": 100, "leaves": 31, "l2": 1.0, "min_leaf": 20, "lr": 0.05},
    "d2_150": {"depth": 2, "it": 150, "leaves": 31, "l2": 1.0, "min_leaf": 20, "lr": 0.05},
    "d2_200": {"depth": 2, "it": 200, "leaves": 31, "l2": 1.0, "min_leaf": 20, "lr": 0.05},
    "d3_50": {"depth": 3, "it": 50, "leaves": 31, "l2": 1.0, "min_leaf": 20, "lr": 0.05},
    "d3_80": {"depth": 3, "it": 80, "leaves": 31, "l2": 1.0, "min_leaf": 20, "lr": 0.05},
    "d3_120": {"depth": 3, "it": 120, "leaves": 31, "l2": 1.0, "min_leaf": 20, "lr": 0.05},
    "d3_150": {"depth": 3, "it": 150, "leaves": 31, "l2": 1.0, "min_leaf": 20, "lr": 0.05},
    "d3_lr03_150": {"depth": 3, "it": 150, "leaves": 31, "l2": 1.0, "min_leaf": 20, "lr": 0.03},
}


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
    parser = argparse.ArgumentParser(description="Node 2 reverse capacity grid")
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

    train_days = [d for d in days if TRAIN_START <= str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if OOS_START <= str(d["date"]) <= OOS_END]
    fit_days = train_days[:-EMBARGO]
    bounds = np.linspace(0, len(fit_days), N_FOLDS + 1).astype(int)

    rows: dict[str, Any] = {}
    for name, cfg in VARIANTS.items():
        oof, oos, n_tr, n_pos, n_neg = _run(
            X, valid, label, dates, fit_days, oos_days, bounds, cfg
        )
        o100 = _daily_recall(oof, fit_days, 100, codes, valid)
        o150 = _daily_recall(oof, fit_days, 150, codes, valid)
        d100 = _daily_recall(oos, oos_days, 100, codes, valid)
        d150 = _daily_recall(oos, oos_days, 150, codes, valid)
        rows[name] = {
            "config": cfg,
            "train_rows": n_tr,
            "train_pos": n_pos,
            "train_neg": n_neg,
            "oof_recall_at_k_top30": {"100": _mean(o100.values()), "150": _mean(o150.values())},
            "oos_recall_at_k_top30": {"100": _mean(d100.values()), "150": _mean(d150.values())},
            "oof_daily_k100": o100,
            "oos_daily_k100": d100,
            "oos_daily_k150": d150,
            "oos_monthly_k100": _monthly(d100),
        }
        print(name, rows[name]["oof_recall_at_k_top30"], rows[name]["oos_recall_at_k_top30"], flush=True)

    base = json.loads((ROOT / "data" / "_replay" / "node2_capacity.json").read_text(encoding="utf-8"))["variants"]["base77"]
    base_o100 = base["oos_daily_top30_k100"]
    base_o150 = base["oos_daily_top30_k150"]
    # Convert base aggregates to K-specific means
    base_k100 = float(base["oos_recall_at_k_top30"]["100"])
    base_k150 = float(base["oos_recall_at_k_top30"]["150"])

    pvals: list[float] = []
    order: list[str] = []
    for name, row in rows.items():
        c100 = _compare(row["oos_daily_k100"], base_o100)
        c150 = _compare(row["oos_daily_k150"], base_o150)
        dates_ = sorted(set(row["oos_daily_k100"]) & set(base_o100))
        diffs = np.asarray([row["oos_daily_k100"][d] - base_o100[d] for d in dates_])
        p = _one_sided_p(diffs)
        pvals.append(p)
        order.append(name)
        row["vs_base_oos_k100"] = c100
        row["vs_base_oos_k150"] = c150
        row["p_one_sided_oos_k100"] = round(p, 6)

    rejects = _bh(pvals, 0.10)
    for name, rej in zip(order, rejects):
        rows[name]["bh_q10_pass"] = bool(rej)
        rows[name]["pass"] = bool(
            rej
            and rows[name]["oos_recall_at_k_top30"]["100"] > base_k100
            and rows[name]["oos_recall_at_k_top30"]["150"] >= base_k150 - 0.005
        )

    out = {
        "meta": {
            "status": "reverse_capacity_grid",
            "n_features": int(X.shape[1]),
            "n_units": len(units),
            "base_oos_k100": base_k100,
            "base_oos_k150": base_k150,
        },
        "variants": rows,
    }
    Path(args.json).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {args.json}", flush=True)
    for name in order:
        r = rows[name]
        print(
            name,
            "oof", r["oof_recall_at_k_top30"],
            "oos", r["oos_recall_at_k_top30"],
            "delta", r["vs_base_oos_k100"]["mean"],
            "p", r["p_one_sided_oos_k100"],
            "bh", r["bh_q10_pass"],
            "pass", r["pass"],
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
