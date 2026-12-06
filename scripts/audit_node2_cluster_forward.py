#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 ma60 基底 + 非簇6簇分数顺序前向（离线只读）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_CLUSTER_FORWARD_PREREGISTRATION_20261128.md`

- V3 簇6 = ma60 所在簇，排除；候选为其它 8 簇。
- 每簇 PC1 + 训练段 z-score 作为簇分数（簇内去重）。
- 按训练期 top30 与 ma60 重合度从低到高逐个 forward；
- 每步 λ 由 4 折 purged CV 选；CV 增益 >0 且 >=3/4 折为正才接受；
- 否则停止；OOS 只评估一次。

PCA/标准化/顺序在完整 train_days[:-5] 上拟合（transductive 无监督预处理，
不使用验证标签；预注册 §8.9 已登记）。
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
from sklearn.decomposition import PCA

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_full_sample_composite import V3_CACHE  # noqa: E402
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
from scripts.audit_node2_single_ranking_lane import INDEX_CACHE, _bench_maps  # noqa: E402
from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

TRAIN_END = "2025-12-31"
LAMBDA_GRID = (0.05, 0.1, 0.2, 0.3, 0.5)
MIN_POSITIVE_FOLDS = 3
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_CLUSTER_FORWARD_PREREGISTRATION_20261128.md"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_cluster_forward.json"


def _clusters() -> dict[str, list[str]]:
    v3 = _load_json(V3_CACHE)
    members = {
        str(lab): list(keys)
        for lab, keys in v3["final"]["cluster_members"].items()
    }
    # cluster6 = ma60 base; exclude to avoid double count
    return {lab: keys for lab, keys in members.items() if lab != "6"}


def _cluster_scores(
    x: np.ndarray,
    train_rows: np.ndarray,
    members: dict[str, list[str]],
) -> tuple[dict[str, np.ndarray], list[dict[str, Any]]]:
    idx = {k: i for i, k in enumerate(WEIGHTED_KEYS)}
    scores: dict[str, np.ndarray] = {}
    meta: list[dict[str, Any]] = []
    for lab, keys in members.items():
        cols = [idx[k] for k in keys]
        block = x[train_rows][:, cols].astype(float)
        mu = block.mean(axis=0)
        centered = block - mu
        if len(keys) == 1:
            raw_train = centered[:, 0]
            loadings = np.array([1.0])
        else:
            pca = PCA(n_components=1, svd_solver="full")
            pca.fit(centered)
            loadings = pca.components_[0].astype(float)
            raw_train = centered @ loadings
        # sign align to mean member exposure on train
        mean_member = centered.mean(axis=1)
        corr = float(np.corrcoef(raw_train, mean_member)[0, 1]) if len(raw_train) > 1 else 1.0
        sign = 1.0 if not np.isfinite(corr) or corr >= 0 else -1.0
        raw_train = raw_train * sign
        sd = float(np.std(raw_train))
        if not np.isfinite(sd) or sd <= 0:
            sd = 1.0
        scores[lab] = ((x[:, cols] - mu) @ loadings * sign) / sd
        meta.append(
            {
                "cluster": lab,
                "members": keys,
                "n_members": len(keys),
                "sign": sign,
                "train_std": round(sd, 6),
                "top_loadings": [
                    {"factor": WEIGHTED_KEYS[cols[i]], "loading": round(float(loadings[i] * sign), 6)}
                    for i in np.argsort(-np.abs(loadings))[:5]
                ],
            }
        )
    return scores, meta


def _train_overlap(
    score: np.ndarray,
    ma_score: np.ndarray,
    train_days: list[dict[str, Any]],
    codes: np.ndarray,
) -> float:
    vals: list[float] = []
    for day in train_days:
        a = set(_top_rows(score, day, codes).tolist())
        b = set(_top_rows(ma_score, day, codes).tolist())
        vals.append(len(a & b) / float(K))
    return float(mean(vals)) if vals else 0.0


def _fold_precision(score: np.ndarray, folds: list[dict[str, Any]], codes: np.ndarray) -> list[float]:
    return [
        float(_mean_of(_daily_precision(score, f["val_days_list"], codes)))
        for f in folds
    ]


def _eval_days(score: np.ndarray, days: list[dict[str, Any]], codes: np.ndarray) -> dict[str, float]:
    return _daily_precision(score, days, codes)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="ma60 base sequential cluster forward")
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
    if len(train_fit_days) != len(cv_days):
        raise SystemExit("train_fit/cv mismatch")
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
    ma_cv_folds = _fold_precision(ma_score, folds, codes)
    ma_cv = float(mean(ma_cv_folds)) if ma_cv_folds else None

    # order: training overlap with ma60, low to high
    for item in cluster_meta:
        item["train_overlap_with_ma60"] = round(
            _train_overlap(cluster_scores[item["cluster"]], ma_score, train_fit_days, codes), 4
        )
    order = sorted(
        cluster_meta,
        key=lambda z: (z["train_overlap_with_ma60"], int(z["cluster"])),
    )
    order_labels = [z["cluster"] for z in order]

    current = ma_score.copy()
    current_cv_folds = _fold_precision(current, folds, codes)
    current_cv = float(mean(current_cv_folds)) if current_cv_folds else None
    accepted: list[dict[str, Any]] = []
    steps: list[dict[str, Any]] = []
    for item in order:
        lab = item["cluster"]
        cscore = cluster_scores[lab]
        best: Optional[dict[str, Any]] = None
        for lam in LAMBDA_GRID:
            cand = current + lam * cscore
            fold_means = _fold_precision(cand, folds, codes)
            cand_mean = float(mean(fold_means)) if fold_means else None
            positive_folds = sum(
                1 for c, b in zip(fold_means, current_cv_folds) if c > b + 1e-12
            )
            rec = {
                "cluster": lab,
                "lambda": lam,
                "cv_before": _pct(current_cv),
                "cv_after": _pct(cand_mean),
                "gain_pp": (
                    round(100.0 * (cand_mean - current_cv), 4)
                    if cand_mean is not None and current_cv is not None
                    else None
                ),
                "positive_folds": positive_folds,
                "fold_precision": [_pct(v) for v in fold_means],
            }
            if best is None or (cand_mean is not None and rec["cv_after"] is not None):
                if cand_mean is not None and (
                    best is None or cand_mean > best["_mean"] + 1e-12
                    or (abs(cand_mean - best["_mean"]) <= 1e-12 and lam < best["lambda"])
                ):
                    best = {**rec, "_mean": cand_mean, "_fold_means": fold_means}
        if best is None:
            steps.append({"cluster": lab, "accepted": False, "reason": "no_lambda"})
            break
        accept = bool(
            best["_mean"] is not None
            and current_cv is not None
            and best["_mean"] > current_cv
            and best["positive_folds"] >= MIN_POSITIVE_FOLDS
            and best["lambda"] > 0
        )
        step_out = {k: v for k, v in best.items() if not k.startswith("_")}
        step_out["accepted"] = accept
        steps.append(step_out)
        if not accept:
            break
        current = current + best["lambda"] * cscore
        current_cv = best["_mean"]
        current_cv_folds = best["_fold_means"]
        accepted.append(
            {
                "cluster": lab,
                "lambda": best["lambda"],
                "cv_before": best["cv_before"],
                "cv_after": best["cv_after"],
                "gain_pp": best["gain_pp"],
                "positive_folds": best["positive_folds"],
            }
        )

    model_oos = _daily_precision(current, oos_days, codes)
    model_full = _daily_precision(current, days, codes)
    model_train = _daily_precision(current, train_days, codes)
    ma_full = _daily_precision(ma_score, days, codes)
    ma_train = _daily_precision(ma_score, train_days, codes)
    vs_ma = _oos_stats(model_oos, ma_oos)

    eq_score = np.mean([cluster_scores[lab] for lab in order_labels], axis=0)
    eq_oos = _daily_precision(eq_score, oos_days, codes)
    vs_eq = _oos_stats(model_oos, eq_oos)

    cv_guard = bool(
        current_cv is not None
        and ma_cv is not None
        and current_cv > ma_cv
    )
    passed = bool(
        cv_guard
        and vs_ma["mean_pp"] is not None
        and vs_ma["mean_pp"] > 0
        and vs_ma["ci95_pp"][0] is not None
        and vs_ma["ci95_pp"][0] > 0
        and vs_ma["p_gt0"] is not None
        and vs_ma["p_gt0"] < 0.05
    )

    final_weights = {"c_ma60_bias": 1.0}
    for a in accepted:
        final_weights[f"cluster_{a['cluster']}"] = a["lambda"]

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
            "n_candidate_clusters": len(members),
            "order_rule": "training top30 overlap with ma60, low to high",
            "pca_fit_days": len(train_fit_days),
            "transductive_unsupervised_preprocessing": True,
            "no_production_change": True,
        },
        "boundary": boundary,
        "clusters": sorted(
            [
                {
                    "cluster": z["cluster"],
                    "n_members": z["n_members"],
                    "members": z["members"],
                    "sign": z["sign"],
                    "top_loadings": z["top_loadings"],
                    "train_overlap_with_ma60": z["train_overlap_with_ma60"],
                }
                for z in cluster_meta
            ],
            key=lambda z: int(z["cluster"]),
        ),
        "order": order_labels,
        "cv_folds": [
            {k: v for k, v in f.items() if k not in ("train_days_list", "val_days_list")}
            for f in folds
        ],
        "cv": {
            "ma60_cv_mean_precision30": _pct(ma_cv),
            "final_cv_mean_precision30": _pct(current_cv),
            "ma60_fold_precision": [_pct(v) for v in ma_cv_folds],
            "final_fold_precision": [_pct(v) for v in current_cv_folds],
            "cv_guard_passed": cv_guard,
        },
        "steps": steps,
        "accepted": accepted,
        "final_weights": final_weights,
        "final_score": "ma60 + sum(lambda_cluster * cluster_PC1_z)",
        "baseline": {
            "ma60": {
                "full_precision30": _pct(_mean_of(ma_full)),
                "train_precision30": _pct(_mean_of(ma_train)),
                "oos_precision30": _pct(_mean_of(ma_oos)),
                "oos_recall30": _pct(_mean_of(ma_oos)),
            },
            "equal_weight_8clusters": {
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
                "full_net_pp": _pct(_mean_of(_daily_net(current, days, codes, ret, bench))),
                "oos_net_pp": _pct(_mean_of(_daily_net(current, oos_days, codes, ret, bench))),
                "full_rank_ic": _mean_of(_daily_rank_ic(current, days, U)),
                "oos_rank_ic": _mean_of(_daily_rank_ic(current, oos_days, U)),
            },
            "vs_ma60": vs_ma,
            "equal_weight_8clusters_vs_ma60": _oos_stats(eq_oos, ma_oos),
            "model_vs_equal_weight_8clusters": vs_eq,
        },
        "summary": {
            "accepted_count": len(accepted),
            "cv_guard_passed": cv_guard,
            "pass": passed,
            "decision": (
                "eligible_for_fresh_confirmation_not_production"
                if passed
                else "stop_no_cluster_forward_increment"
            ),
            "note": "one primary; no BH; transductive unsupervised preprocessing; exploratory; no production change",
        },
    }

    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== ma60 base sequential cluster forward ===")
    print(
        f"train={len(train_days)} fit={len(train_fit_days)} cv={boundary['cv_days_n']} "
        f"cv_end={boundary['cv_end']} label_end={boundary['cv_label_end']} oos={len(oos_days)}"
    )
    print("order:", order_labels)
    for z in sorted(cluster_meta, key=lambda q: q["train_overlap_with_ma60"]):
        print(f"  cluster {z['cluster']:>2s} overlap={z['train_overlap_with_ma60']:.4f}")
    print(f"accepted={len(accepted)} weights={final_weights}")
    print(
        f"cv={out['cv']['final_cv_mean_precision30']} "
        f"ma60_cv={out['cv']['ma60_cv_mean_precision30']} guard={cv_guard}"
    )
    print(
        f"ma60_oos={out['baseline']['ma60']['oos_precision30']} "
        f"equal_oos={out['baseline']['equal_weight_8clusters']['oos_precision30']} "
        f"model_oos={out['evaluation']['model']['oos_precision30']}"
    )
    print(
        f"model vs ma60: d={vs_ma['mean_pp']} ci={vs_ma['ci95_pp']} "
        f"p={vs_ma['p_gt0']} pass={passed}"
    )
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
