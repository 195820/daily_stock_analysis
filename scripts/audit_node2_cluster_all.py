#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 非簇6簇全试：独立单簇叠加（离线只读）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_CLUSTER_ALL_INDEPENDENT_PREREGISTRATION_20261128.md`

8 个非簇6簇；每簇单独以 ma60 为基底，CV 选 λ，OOS 各评估一次；
8 个 p 一次 BH。不组合、不顺序 forward。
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

from src.got.backtest_discipline import bh_fdr  # noqa: E402
from scripts.audit_node2_cluster_forward import (  # noqa: E402
    _cluster_scores,
    _clusters,
    _fold_precision,
)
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
)
from scripts.audit_node2_single_ranking_lane import INDEX_CACHE, _bench_maps  # noqa: E402
from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

TRAIN_END = "2025-12-31"
LAMBDA_GRID = (0.05, 0.1, 0.2, 0.3, 0.5)
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_CLUSTER_ALL_INDEPENDENT_PREREGISTRATION_20261128.md"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_cluster_all.json"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="all non-cluster6 independent arms")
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
    train_fit_days = train_days[:-PURGE_DAYS]
    cv_days = train_days[:-PURGE_DAYS]
    all_dates = sorted(str(d["date"]) for d in days)
    index_payload = _load_json(INDEX_CACHE)
    calendar_dates = list(_bench_maps(index_payload)["000905.SH"]["dates"])
    boundary = _guard_oos_boundary(
        train_days, cv_days, oos_days, all_dates, calendar_dates
    )
    folds = _cv_folds(cv_days, all_dates, calendar_dates)

    members = _clusters()
    if len(members) != 8:
        raise SystemExit(f"expected 8 non-cluster6 clusters, got {len(members)}")
    train_rows = np.concatenate([d["rows"] for d in train_fit_days]).astype(int)
    cluster_scores, cluster_meta = _cluster_scores(x, train_rows, members)

    ma_score = x[:, WEIGHTED_KEYS.index("c_ma60_bias")] - 0.5
    ma_oos = _daily_precision(ma_score, oos_days, codes)
    ma_full = _daily_precision(ma_score, days, codes)
    ma_train = _daily_precision(ma_score, train_days, codes)
    ma_fold = _fold_precision(ma_score, folds, codes)
    ma_cv = float(mean(ma_fold)) if ma_fold else None

    meta_by_cluster = {m["cluster"]: m for m in cluster_meta}
    arms: list[dict[str, Any]] = []
    for lab in sorted(members, key=int):
        cscore = cluster_scores[lab]
        best: Optional[dict[str, Any]] = None
        for lam in LAMBDA_GRID:
            cand = ma_score + lam * cscore
            fold_means = _fold_precision(cand, folds, codes)
            cand_mean = float(mean(fold_means)) if fold_means else None
            positive_folds = sum(
                1 for c, b in zip(fold_means, ma_fold) if c > b + 1e-12
            )
            rec = {
                "cluster": lab,
                "lambda": lam,
                "cv_before": _pct(ma_cv),
                "cv_after": _pct(cand_mean),
                "cv_gain_pp": (
                    round(100.0 * (cand_mean - ma_cv), 4)
                    if cand_mean is not None and ma_cv is not None
                    else None
                ),
                "positive_folds": positive_folds,
                "fold_precision": [_pct(v) for v in fold_means],
                "_mean": cand_mean,
                "_fold": fold_means,
            }
            if cand_mean is not None and (
                best is None
                or cand_mean > best["_mean"] + 1e-12
                or (abs(cand_mean - best["_mean"]) <= 1e-12 and lam < best["lambda"])
            ):
                best = rec
        if best is None:
            raise SystemExit(f"no lambda for cluster {lab}")
        lam = float(best["lambda"])
        score = ma_score + lam * cscore
        model_oos = _daily_precision(score, oos_days, codes)
        model_full = _daily_precision(score, days, codes)
        model_train = _daily_precision(score, train_days, codes)
        stats = _oos_stats(model_oos, ma_oos)
        arms.append(
            {
                "cluster": lab,
                "members": members[lab],
                "sign": meta_by_cluster[lab]["sign"],
                "top_loadings": meta_by_cluster[lab]["top_loadings"],
                "lambda_selected": lam,
                "cv_before": _pct(ma_cv),
                "cv_after": _pct(best["_mean"]),
                "cv_gain_pp": best["cv_gain_pp"],
                "positive_folds": best["positive_folds"],
                "fold_precision": best["fold_precision"],
                "full_precision30": _pct(_mean_of(model_full)),
                "train_precision30": _pct(_mean_of(model_train)),
                "oos_precision30": _pct(_mean_of(model_oos)),
                "delta_oos_pp": stats["mean_pp"],
                "ci95_pp": stats["ci95_pp"],
                "p_gt0": stats["p_gt0"],
                "p_lt0": stats["p_lt0"],
                "n_oos_days": stats["n_days"],
                "full_net_pp": _pct(
                    _mean_of(_daily_net(score, days, codes, ret, bench))
                ),
                "oos_net_pp": _pct(
                    _mean_of(_daily_net(score, oos_days, codes, ret, bench))
                ),
                "full_rank_ic": _mean_of(_daily_rank_ic(score, days, U)),
                "oos_rank_ic": _mean_of(_daily_rank_ic(score, oos_days, U)),
            }
        )

    qs = bh_fdr([a["p_gt0"] for a in arms])
    for a, q in zip(arms, qs):
        a["q_bh"] = q
        a["cv_guard"] = bool(
            a["cv_after"] is not None
            and a["cv_before"] is not None
            and a["cv_after"] > a["cv_before"]
        )
        a["pass"] = bool(
            a["lambda_selected"] > 0
            and a["cv_guard"]
            and a["delta_oos_pp"] is not None
            and a["delta_oos_pp"] > 0
            and a["ci95_pp"][0] is not None
            and a["ci95_pp"][0] > 0
            and q is not None
            and q < 0.10
        )

    eq_score = np.mean([cluster_scores[lab] for lab in sorted(members, key=int)], axis=0)
    eq_oos = _daily_precision(eq_score, oos_days, codes)

    passed = [a["cluster"] for a in arms if a["pass"]]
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
            "n_candidates": len(arms),
            "pca_fit_days": len(train_fit_days),
            "transductive_unsupervised_preprocessing": True,
            "no_production_change": True,
        },
        "boundary": boundary,
        "clusters": sorted(
            [
                {
                    "cluster": m["cluster"],
                    "n_members": m["n_members"],
                    "members": m["members"],
                    "sign": m["sign"],
                    "top_loadings": m["top_loadings"],
                }
                for m in cluster_meta
            ],
            key=lambda z: int(z["cluster"]),
        ),
        "cv_folds": [
            {k: v for k, v in f.items() if k not in ("train_days_list", "val_days_list")}
            for f in folds
        ],
        "baseline": {
            "ma60": {
                "full_precision30": _pct(_mean_of(ma_full)),
                "train_precision30": _pct(_mean_of(ma_train)),
                "oos_precision30": _pct(_mean_of(ma_oos)),
                "oos_recall30": _pct(_mean_of(ma_oos)),
                "cv_mean_precision30": _pct(ma_cv),
                "cv_fold_precision": [_pct(v) for v in ma_fold],
            },
            "equal_weight_8clusters": {
                "oos_precision30": _pct(_mean_of(eq_oos)),
                "oos_recall30": _pct(_mean_of(eq_oos)),
            },
        },
        "arms": arms,
        "summary": {
            "tested": len(arms),
            "pass_count": len(passed),
            "pass_clusters": passed,
            "decision": (
                "eligible_for_fresh_confirmation_not_production"
                if passed
                else "stop_no_cluster_increment"
            ),
            "note": "independent arms; 8 p BH; transductive unsupervised preprocessing; exploratory; no production change",
        },
    }

    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== all non-cluster6 independent arms ===")
    print(
        f"train={len(train_days)} fit={len(train_fit_days)} cv={boundary['cv_days_n']} "
        f"cv_end={boundary['cv_end']} label_end={boundary['cv_label_end']} oos={len(oos_days)}"
    )
    print(f"ma60 cv={out['baseline']['ma60']['cv_mean_precision30']} oos={out['baseline']['ma60']['oos_precision30']}")
    for a in arms:
        print(
            f"cluster {a['cluster']:>2s} lam={a['lambda_selected']:<5g} "
            f"cv={a['cv_after']} gain={a['cv_gain_pp']} oos={a['oos_precision30']} "
            f"d={a['delta_oos_pp']} ci={a['ci95_pp']} p={a['p_gt0']} q={a['q_bh']} pass={a['pass']}"
        )
    print(f"pass={passed} tested={len(arms)}")
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
