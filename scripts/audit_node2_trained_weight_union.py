#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 训练期学权重 + union 候选 + K30（离线只读）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_TRAINED_WEIGHT_UNION_PREREGISTRATION_20261128.md`

流程：
1. U_t = 47 因子各自 top30 的并集（只用因子值，不看标签）；
2. 在训练候选域内拟合非负 L2 logistic，权重只用训练期标签；
3. 4 折 purged CV 选 λ；最终权重只在 train_days[:-5] 拟合；
4. OOS 候选域内 score top30；与 ma60 / 等权 47 因子比较。

不切生产、不写 DB/归档。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_full_sample_factor_panel import (  # noqa: E402
    COST,
    DATASET_CACHE,
    OOS_START,
    _load_data,
)
from scripts.audit_node2_ma60_anchored_lambda import (  # noqa: E402
    K,
    PURGE_DAYS,
    _cv_folds,
    _daily_net,
    _daily_precision,
    _daily_rank_ic,
    _guard_oos_boundary,
    _mean_of,
    _oos_stats,
    _pct,
    _sha256_file,
    _sha256_keys,
    _top_rows,
)
from scripts.audit_node2_new_y_composite import _class_weights  # noqa: E402
from scripts.audit_node2_single_ranking_lane import INDEX_CACHE, _bench_maps  # noqa: E402
from scripts.audit_node2_weighted_composite import (  # noqa: E402
    WEIGHTED_KEYS,
    fit_weighted_logistic,
)
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

TRAIN_END = "2025-12-31"
LAMBDA_GRID = (0.01, 0.1, 1.0, 10.0)
CV_FRACS = (0.40, 0.55, 0.70, 0.85)
CV_VAL_FRAC = 0.15
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_TRAINED_WEIGHT_UNION_PREREGISTRATION_20261128.md"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_trained_weight_union.json"


def _labels(days: list[dict[str, Any]], n: int) -> np.ndarray:
    y = np.zeros(n, dtype=np.int8)
    for day in days:
        y[list(day["y_set"])] = 1
    return y


def _union_rows(
    days: list[dict[str, Any]],
    x: np.ndarray,
    codes: np.ndarray,
) -> dict[str, np.ndarray]:
    out: dict[str, np.ndarray] = {}
    for day in days:
        rows: set[int] = set()
        for fi in range(x.shape[1]):
            top = _top_rows(x[:, fi], day, codes)
            rows.update(int(i) for i in top.tolist())
        out[str(day["date"])] = np.asarray(sorted(rows), dtype=int)
    return out


def _rows_for(
    days: list[dict[str, Any]],
    cand: dict[str, np.ndarray],
) -> np.ndarray:
    if not days:
        return np.empty(0, dtype=int)
    return np.concatenate([cand[str(d["date"])] for d in days]).astype(int)


def _eval_candidate(
    score: np.ndarray,
    days: list[dict[str, Any]],
    cand: dict[str, np.ndarray],
    codes: np.ndarray,
) -> dict[str, float]:
    out: dict[str, float] = {}
    for day in days:
        rows = cand[str(day["date"])]
        if len(rows) < K:
            continue
        vals = score[rows]
        order = np.lexsort((codes[rows], -vals))[:K]
        top = rows[order]
        hit = sum(1 for i in top.tolist() if int(i) in day["y_set"])
        out[str(day["date"])] = hit / float(K)
    return out


def _summ(daily: dict[str, float]) -> dict[str, Any]:
    val = _mean_of(daily)
    return {
        "days": len(daily),
        "precision30": _pct(val),
        "recall30": _pct(val),
    }


def _fit(
    x: np.ndarray,
    y: np.ndarray,
    days: list[dict[str, Any]],
    cand: dict[str, np.ndarray],
    lam: float,
) -> dict[str, Any]:
    rows = _rows_for(days, cand)
    yy = y[rows].astype(float)
    if len(rows) == 0 or yy.min() == yy.max():
        raise SystemExit("degenerate training rows")
    fit = fit_weighted_logistic(x[rows], yy, _class_weights(yy), lam)
    if not fit["success"]:
        raise SystemExit(f"logistic did not converge: {fit}")
    score = x @ fit["weights"] + fit["intercept"]
    return {
        "weights": [float(v) for v in fit["weights"]],
        "intercept": float(fit["intercept"]),
        "score": score,
        "n_train_rows": int(len(rows)),
        "n_pos": int(yy.sum()),
        "loss": float(fit["loss"]),
        "iterations": int(fit["iterations"]),
    }


def _cv_select(
    x: np.ndarray,
    y: np.ndarray,
    folds: list[dict[str, Any]],
    cand: dict[str, np.ndarray],
    codes: np.ndarray,
) -> tuple[float, dict[str, Any], Optional[float]]:
    grid: dict[str, Any] = {}
    for lam in LAMBDA_GRID:
        fold_records: list[dict[str, Any]] = []
        daily_all: list[float] = []
        for fold in folds:
            tr_days = fold["train_days_list"]
            val_days = fold["val_days_list"]
            fit = _fit(x, y, tr_days, cand, lam)
            daily = _eval_candidate(fit["score"], val_days, cand, codes)
            vals = list(daily.values())
            daily_all.extend(vals)
            fold_records.append(
                {
                    "train_start": fold["train_start"],
                    "train_end": fold["train_end"],
                    "train_days": fold["train_days"],
                    "val_start": fold["val_start"],
                    "val_end": fold["val_end_date"],
                    "val_days": fold["val_days"],
                    "precision30": _pct(_mean_of(daily)),
                }
            )
        grid[str(lam)] = {
            "mean_precision30": _pct(_mean_of({str(i): v for i, v in enumerate(daily_all)})),
            "folds": fold_records,
        }
    valid = [
        (float(lam), rec["mean_precision30"])
        for lam, rec in grid.items()
        if rec["mean_precision30"] is not None
    ]
    if not valid:
        raise SystemExit("no valid CV lambda")
    # max precision; tie larger lambda (stronger regularization)
    chosen, chosen_mean = max(valid, key=lambda t: (t[1], t[0]))
    return chosen, grid, chosen_mean


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="trained-weight union model")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    if len(WEIGHTED_KEYS) != 47 or len(set(WEIGHTED_KEYS)) != 47:
        raise SystemExit("expected 47 unique factors")
    if "c_ma60_bias" not in WEIGHTED_KEYS:
        raise SystemExit("missing c_ma60_bias")

    dates, codes, ret, bench, U, x, _regime, days = _load_data()
    if x.shape[1] != len(WEIGHTED_KEYS):
        raise SystemExit(f"factor shape mismatch: {x.shape[1]}")

    train_days = [d for d in days if str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if str(d["date"]) >= OOS_START]
    if not train_days or not oos_days:
        raise SystemExit("empty train/oos")
    cv_days = train_days[:-PURGE_DAYS]
    train_fit_days = train_days[:-PURGE_DAYS]
    all_dates = sorted(str(d["date"]) for d in days)
    index_payload = _load_json(INDEX_CACHE)
    calendar_dates = list(_bench_maps(index_payload)["000905.SH"]["dates"])
    boundary = _guard_oos_boundary(
        train_days, cv_days, oos_days, all_dates, calendar_dates
    )
    folds = _cv_folds(cv_days, all_dates, calendar_dates)

    y = _labels(days, len(x))
    cand = _union_rows(days, x, codes)
    union_sizes = [len(cand[str(d["date"])]) for d in days]
    oos_union_sizes = [len(cand[str(d["date"])]) for d in oos_days]
    train_union_sizes = [len(cand[str(d["date"])]) for d in train_days]

    # ma60 baseline (all rows; candidate union contains its top30)
    ma_score = x[:, WEIGHTED_KEYS.index("c_ma60_bias")] - 0.5
    ma_full = _daily_precision(ma_score, days, codes)
    ma_train = _daily_precision(ma_score, train_days, codes)
    ma_oos = _daily_precision(ma_score, oos_days, codes)

    # ma60 CV precision on the same validation days
    ma_cv_daily: list[float] = []
    for fold in folds:
        d = _daily_precision(ma_score, fold["val_days_list"], codes)
        ma_cv_daily.extend(d.values())
    ma_cv = _mean_of({str(i): v for i, v in enumerate(ma_cv_daily)})

    # equal-weight 47 factors inside candidate union
    eq_score = x.mean(axis=1)
    eq_full = _eval_candidate(eq_score, days, cand, codes)
    eq_train = _eval_candidate(eq_score, train_days, cand, codes)
    eq_oos = _eval_candidate(eq_score, oos_days, cand, codes)

    chosen_lam, cv_grid, cv_mean = _cv_select(x, y, folds, cand, codes)

    final = _fit(x, y, train_fit_days, cand, chosen_lam)
    model_score = final["score"]
    model_full = _eval_candidate(model_score, days, cand, codes)
    model_train = _eval_candidate(model_score, train_days, cand, codes)
    model_oos = _eval_candidate(model_score, oos_days, cand, codes)

    model_vs_ma = _oos_stats(model_oos, ma_oos)
    eq_vs_ma = _oos_stats(eq_oos, ma_oos)
    model_vs_eq = _oos_stats(model_oos, eq_oos)

    ma_cv_pct = _pct(ma_cv)
    cv_guard = bool(
        cv_mean is not None and ma_cv_pct is not None and cv_mean > ma_cv_pct
    )
    passed = bool(
        cv_guard
        and model_vs_ma["mean_pp"] is not None
        and model_vs_ma["mean_pp"] > 0
        and model_vs_ma["ci95_pp"][0] is not None
        and model_vs_ma["ci95_pp"][0] > 0
        and model_vs_ma["p_gt0"] is not None
        and model_vs_ma["p_gt0"] < 0.05
    )

    weights = {
        key: round(float(w), 6)
        for key, w in zip(WEIGHTED_KEYS, final["weights"])
    }
    nonzero = {k: v for k, v in weights.items() if abs(v) > 1e-12}
    top_weights = sorted(nonzero.items(), key=lambda kv: -kv[1])[:15]

    out = {
        "meta": {
            "status": "executed_exploratory",
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": PREREG,
            "dataset": str(DATASET_CACHE),
            "dataset_sha256": _sha256_file(DATASET_CACHE),
            "factors_sha256": _sha256_keys(list(WEIGHTED_KEYS)),
            "k": K,
            "purge_days": PURGE_DAYS,
            "train_start": str(train_days[0]["date"]),
            "train_end": str(train_days[-1]["date"]),
            "train_days_n": len(train_days),
            "train_fit_days_n": len(train_fit_days),
            "oos_start": str(oos_days[0]["date"]),
            "oos_end": str(oos_days[-1]["date"]),
            "oos_days_n": len(oos_days),
            **boundary,
            "lambda_grid": list(LAMBDA_GRID),
            "lambda_selected": chosen_lam,
            "model": "nonnegative L2 logistic; candidate union; K30",
            "n_features": len(WEIGHTED_KEYS),
            "no_production_change": True,
        },
        "boundary": boundary,
        "candidate_union": {
            "definition": "union of top30 per each of 47 factors; no labels",
            "full_mean": round(float(mean(union_sizes)), 2),
            "full_min": int(min(union_sizes)),
            "full_max": int(max(union_sizes)),
            "train_mean": round(float(mean(train_union_sizes)), 2),
            "oos_mean": round(float(mean(oos_union_sizes)), 2),
        },
        "cv": {
            "lambda_selected": chosen_lam,
            "cv_mean_precision30": cv_mean,
            "ma60_cv_mean_precision30": _pct(ma_cv),
            "cv_guard_passed": cv_guard,
            "grid": cv_grid,
        },
        "weights": weights,
        "nonzero_count": len(nonzero),
        "top_weights": [{"factor": k, "weight": v} for k, v in top_weights],
        "intercept": round(float(final["intercept"]), 6),
        "train_fit": {
            "n_rows": final["n_train_rows"],
            "n_pos": final["n_pos"],
            "loss": final["loss"],
            "iterations": final["iterations"],
        },
        "baseline": {
            "ma60": {
                "full_precision30": _pct(_mean_of(ma_full)),
                "train_precision30": _pct(_mean_of(ma_train)),
                "oos_precision30": _pct(_mean_of(ma_oos)),
                "oos_recall30": _pct(_mean_of(ma_oos)),
            },
            "equal_weight_47": {
                "full_precision30": _pct(_mean_of(eq_full)),
                "train_precision30": _pct(_mean_of(eq_train)),
                "oos_precision30": _pct(_mean_of(eq_oos)),
                "oos_recall30": _pct(_mean_of(eq_oos)),
            },
        },
        "evaluation": {
            "model": {
                "full_precision30": _pct(_mean_of(model_full)),
                "train_precision30": _pct(_mean_of(model_train)),
                "oos_precision30": _pct(_mean_of(model_oos)),
                "oos_recall30": _pct(_mean_of(model_oos)),
                "full_net_pp": _pct(
                    _mean_of(_daily_net(model_score, days, codes, ret, bench))
                ),
                "oos_net_pp": _pct(
                    _mean_of(_daily_net(model_score, oos_days, codes, ret, bench))
                ),
                "full_rank_ic": _mean_of(_daily_rank_ic(model_score, days, U)),
                "oos_rank_ic": _mean_of(_daily_rank_ic(model_score, oos_days, U)),
            },
            "vs_ma60": model_vs_ma,
            "equal_weight_vs_ma60": eq_vs_ma,
            "model_vs_equal_weight": model_vs_eq,
        },
        "summary": {
            "cv_guard_passed": cv_guard,
            "pass": passed,
            "decision": (
                "eligible_for_fresh_confirmation_not_production"
                if passed
                else "stop_no_trained_weight_increment"
            ),
            "note": "one primary; no BH; exploratory; 2026 already observed; no production change",
        },
    }

    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== trained-weight union model ===")
    print(
        f"train={len(train_days)} fit={len(train_fit_days)} cv={boundary['cv_days_n']} "
        f"cv_end={boundary['cv_end']} label_end={boundary['cv_label_end']} oos={len(oos_days)}"
    )
    print(
        f"union mean={out['candidate_union']['full_mean']} "
        f"min={out['candidate_union']['full_min']} max={out['candidate_union']['full_max']}"
    )
    print(
        f"lambda={chosen_lam} cv={out['cv']['cv_mean_precision30']} "
        f"ma60_cv={out['cv']['ma60_cv_mean_precision30']} guard={cv_guard}"
    )
    print(
        f"ma60 oos={out['baseline']['ma60']['oos_precision30']} | "
        f"equal oos={out['baseline']['equal_weight_47']['oos_precision30']} | "
        f"model oos={out['evaluation']['model']['oos_precision30']}"
    )
    print(
        f"model vs ma60: d={model_vs_ma['mean_pp']} ci={model_vs_ma['ci95_pp']} "
        f"p={model_vs_ma['p_gt0']} pass={passed}"
    )
    print(f"nonzero_weights={len(nonzero)} top={top_weights[:5]}")
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
