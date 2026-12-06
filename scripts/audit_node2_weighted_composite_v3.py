#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Node 2 加权多因子复合 V3（预注册 2026-11-26，冻结口径，离线只读）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_WEIGHTED_COMPOSITE_V3_PREREGISTRATION_20261126.md`

V3 = V2 + 定向合并簇 6+7（launch/accel 并入动量/价量），9 簇；其余（47 因子、全局一次
确认、N=5 连续收益 IC 筛选、非负 logistic、K/N/λ、切分、主判据）沿用 V1/V2。
稳定性闸改为**固定 V3 分区**下的簇代表率（≥16/20）；不做逐次重聚类。

本轮为 exploratory；不切生产、不写生产模型卡。

用法：
    python scripts/audit_node2_weighted_composite_v3.py \
        --json data/_replay/node2_weighted_composite_v3.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from statistics import median
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_factor_ceiling import BURST_THRESHOLD, QUIET_THRESHOLD  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402
from scripts.backtest_node2_v2_universe import OHLCV_CACHE  # noqa: E402
from scripts.phase5_extended_audit import _board_indices, _calendar  # noqa: E402

import scripts.audit_node2_weighted_composite as v1  # noqa: E402
from scripts.audit_node2_weighted_composite import (  # noqa: E402
    CLUSTER_MAX,
    CLUSTER_MIN,
    COVERAGE_MIN,
    INDEX_CACHE,
    K_DEFAULT,
    LAMBDA_GRID,
    N_FOLDS,
    N_GRID,
    REGIME_INDEX,
    WEIGHTED_KEYS,
    Dataset,
    _compact,
    _cv_metrics,
    _evaluate_fold,
    _inner_select,
    build_dataset,
    cluster_partition,
    contiguous_blocks,
    factor_coverage,
    jaccard,
    regime_map,
    sha256_file,
    split_holdout,
)
from scripts.audit_node2_weighted_composite_v2 import (  # noqa: E402
    day_corr_cache,
    day_ic_cache,
    mean_ic,
    select_representatives_ic,
)

V3_PROTOCOL = "docs/got/archive/node2_node6/GOT_NODE2_WEIGHTED_COMPOSITE_V3_PREREGISTRATION_20261126.md"
BOOTSTRAP_B = 20
BOOTSTRAP_BLOCK = 20
BOOTSTRAP_SEED = 42
GATE_CLUSTER_REPRESENTATION = 16
FACTOR_IC_N = 5
MERGED_LABEL = 6
EXPECTED_CLUSTERS = 9

MERGE_GROUP_6: tuple[str, ...] = (
    "b_ad_confirm", "b_ad_slope_20", "b_high20_dist", "b_launch_composite_score",
    "b_launch_price_position_20", "b_launch_volume_expansion_5", "b_ma20_slope",
    "b_ma_order", "b_rrg_ratio_20", "b_turnover_expansion", "breadth_ad_slope_20",
    "breadth_balance_20", "breadth_persistence_20", "c_ma10_bias", "c_ma20_bias",
    "c_ma60_bias", "c_mom10", "c_mom60", "c_new_high_count_20", "c_obv_slope_20",
    "d_bollinger_score", "d_macd_score", "e_market_rs_20",
)
MERGE_GROUP_7: tuple[str, ...] = (
    "b_fast_3d_change", "b_launch_volume_ratio", "b_rrg_momentum_5",
    "breadth_thrust_10", "c_accel_5_20", "c_ma5_bias", "d_volume_price_score",
)
MERGE_SOURCE_LABELS = (6, 7)
assert len(MERGE_GROUP_6) == 23
assert len(MERGE_GROUP_7) == 7
assert not (set(MERGE_GROUP_6) & set(MERGE_GROUP_7))
assert set(MERGE_GROUP_6) | set(MERGE_GROUP_7) <= set(WEIGHTED_KEYS)


def merge_labels(labels: dict[str, int]) -> dict[str, int]:
    """把簇 6/7 合并为 6；其余标签不变。"""
    return {
        key: (MERGED_LABEL if lab in MERGE_SOURCE_LABELS else lab)
        for key, lab in labels.items()
    }


def partition_drift(labels: dict[str, int]) -> dict[str, Any]:
    """校验重算分区的簇 6/7 成员与 V3 冻结清单一致。"""
    actual6 = {k for k, v in labels.items() if v == 6}
    actual7 = {k for k, v in labels.items() if v == 7}
    return {
        "group6_matches": actual6 == set(MERGE_GROUP_6),
        "group7_matches": actual7 == set(MERGE_GROUP_7),
        "only_in_actual6": sorted(actual6 - set(MERGE_GROUP_6)),
        "only_in_frozen6": sorted(set(MERGE_GROUP_6) - actual6),
        "only_in_actual7": sorted(actual7 - set(MERGE_GROUP_7)),
        "only_in_frozen7": sorted(set(MERGE_GROUP_7) - actual7),
    }


def bootstrap_fixed_partition(
    ds: Dataset,
    keys: tuple[str, ...],
    confirm_days: list[str],
    ic_cache: np.ndarray,
    ic_index: dict[str, int],
    labels: dict[str, int],
    ref_reps: list[str],
    *,
    b_times: int = BOOTSTRAP_B,
    block: int = BOOTSTRAP_BLOCK,
    seed: int = BOOTSTRAP_SEED,
) -> dict[str, Any]:
    """固定 V3 分区，只重采样 IC/覆盖率并重选代表。"""
    by_regime = {
        "bull": [d for d in confirm_days if ds.day_meta[d]["regime"] == "bull"],
        "bear": [d for d in confirm_days if ds.day_meta[d]["regime"] == "bear"],
    }
    rng = np.random.default_rng(seed)
    ref_clusters = {labels[rep] for rep in ref_reps}
    represented = {lab: 0 for lab in ref_clusters}
    rep_sets: list[set[str]] = []
    for _ in range(b_times):
        sampled: list[str] = []
        for days in by_regime.values():
            n = len(days)
            if n == 0:
                continue
            n_blocks = int(np.ceil(n / block))
            starts = rng.integers(0, n, size=n_blocks)
            offsets = np.arange(block)
            idx = ((starts[:, None] + offsets[None, :]) % n).reshape(-1)[:n]
            sampled.extend(days[int(i)] for i in idx)
        if len(sampled) < 2:
            continue
        sampled_bull = [d for d in sampled if ds.day_meta[d]["regime"] == "bull"]
        sampled_bear = [d for d in sampled if ds.day_meta[d]["regime"] == "bear"]
        reps, _clusters, _dropped = select_representatives_ic(
            keys,
            labels,
            coverage=factor_coverage(ds, ds.rows(sampled)),
            ic_pooled=mean_ic(ic_cache, ic_index, sampled),
            ic_bull=mean_ic(ic_cache, ic_index, sampled_bull),
            ic_bear=mean_ic(ic_cache, ic_index, sampled_bear),
        )
        rep_sets.append(set(reps))
        rep_clusters = {labels[r] for r in reps}
        for lab in rep_clusters & ref_clusters:
            represented[lab] += 1

    n_eff = max(len(rep_sets), 1)
    rep_values = [
        jaccard(rep_sets[i], rep_sets[j])
        for i in range(len(rep_sets))
        for j in range(i + 1, len(rep_sets))
    ]
    frequencies = {rep: sum(1 for s in rep_sets if rep in s) for rep in ref_reps}
    return {
        "n_days": len(confirm_days),
        "b_times": len(rep_sets),
        "block": block,
        "seed": seed,
        "rep_sets": [sorted(s) for s in rep_sets],
        "cluster_representation": {
            str(lab): {
                "count": represented[lab],
                "share": round(represented[lab] / n_eff, 4),
            }
            for lab in sorted(represented)
        },
        "rep_frequency": {
            rep: {
                "count": frequencies[rep],
                "share": round(frequencies[rep] / n_eff, 4),
            }
            for rep in ref_reps
        },
        "rep_jaccard_median": (
            round(float(median(rep_values)), 4) if rep_values else 0.0
        ),
    }


def run(*, n_bootstrap: int, max_days: Optional[int] = None) -> dict[str, Any]:
    v1.N_BOOTSTRAP = int(n_bootstrap)
    started = time.time()
    payload = _load_json(OHLCV_CACHE) or {}
    if not payload:
        raise SystemExit(f"缺少缓存：{OHLCV_CACHE}")
    index_payload = _load_json(INDEX_CACHE) or {}
    if REGIME_INDEX not in index_payload:
        raise SystemExit(f"缺少指数缓存：{REGIME_INDEX}")
    regimes = regime_map(index_payload[REGIME_INDEX])
    calendar = _calendar(payload)
    indices = _board_indices(payload)

    ds = build_dataset(payload, indices, calendar, regimes, max_days=max_days)
    model_days = sorted(ds.day_slices)
    calendar_pos = {d: i for i, d in enumerate(ds.calendar)}
    dev_bull, hold_bull = split_holdout(
        [d for d in model_days if ds.day_meta[d]["regime"] == "bull"]
    )
    dev_bear, hold_bear = split_holdout(
        [d for d in model_days if ds.day_meta[d]["regime"] == "bear"]
    )
    dev_days = sorted(dev_bull + dev_bear)
    first_holdout = min(min(hold_bull), min(hold_bear))
    confirm_cutoff = calendar_pos[first_holdout] - FACTOR_IC_N
    confirm_days = [d for d in dev_days if calendar_pos[d] < confirm_cutoff]
    print(
        f"dev bull/bear={len(dev_bull)}/{len(dev_bear)} "
        f"holdout bull/bear={len(hold_bull)}/{len(hold_bear)} "
        f"confirm={len(confirm_days)}",
        flush=True,
    )

    print("\n=== V3 confirmation (10-cluster drift check) ===", flush=True)
    rows = ds.rows(confirm_days)
    coverage = factor_coverage(ds, rows)
    keys = tuple(k for k in WEIGHTED_KEYS if coverage.get(k, 0.0) >= COVERAGE_MIN)
    corr_cache, _corr_index = day_corr_cache(ds, confirm_days, keys)
    ic_cache = day_ic_cache(ds, confirm_days)
    ic_index = {d: i for i, d in enumerate(confirm_days)}
    global_corr = np.nan_to_num(np.nanmean(corr_cache, axis=0), nan=0.0)
    labels10, n_clusters10 = cluster_partition(global_corr, keys)
    drift = partition_drift(labels10)
    print(
        f"  coverage≥{COVERAGE_MIN:.0%}: {len(keys)}/47 clusters={n_clusters10} "
        f"drift6={drift['group6_matches']} drift7={drift['group7_matches']}",
        flush=True,
    )
    if not (drift["group6_matches"] and drift["group7_matches"]):
        return _finish(
            ds, payload, index_payload, max_days, started,
            keys, coverage, labels10, {}, [], {}, drift, {},
            stability={}, gate={}, fold_selection=[],
            cv_scores=np.full(len(ds.codes), np.nan), final=None,
            stop_reasons=["partition_drift"], passed=False,
        )

    labels = merge_labels(labels10)
    n_clusters = len(set(labels.values()))
    assert n_clusters == EXPECTED_CLUSTERS, n_clusters
    ic_pooled = mean_ic(ic_cache, ic_index, confirm_days)
    ic_bull = mean_ic(
        ic_cache, ic_index,
        [d for d in confirm_days if ds.day_meta[d]["regime"] == "bull"],
    )
    ic_bear = mean_ic(
        ic_cache, ic_index,
        [d for d in confirm_days if ds.day_meta[d]["regime"] == "bear"],
    )
    reps, clusters, dropped = select_representatives_ic(
        keys, labels,
        coverage=coverage,
        ic_pooled=ic_pooled,
        ic_bull=ic_bull,
        ic_bear=ic_bear,
    )
    print(
        f"  merged clusters={n_clusters} reps={len(reps)} dropped={len(dropped)}",
        flush=True,
    )

    print("\n=== V3 stability (fixed partition) ===", flush=True)
    stability = bootstrap_fixed_partition(
        ds, keys, confirm_days, ic_cache, ic_index, labels, reps
    )
    rep_clusters = {labels[rep] for rep in reps}
    cluster_ok = bool(reps) and all(
        item["count"] >= GATE_CLUSTER_REPRESENTATION
        for item in stability["cluster_representation"].values()
    )
    gate = {
        "cluster_representation": stability["cluster_representation"],
        "cluster_representation_passes": cluster_ok,
        "rep_frequency": stability["rep_frequency"],
        "rep_jaccard_median": stability["rep_jaccard_median"],
        "n_clusters": n_clusters,
        "cluster_count_passes": bool(CLUSTER_MIN <= n_clusters <= CLUSTER_MAX),
        "rep_clusters": sorted(rep_clusters),
    }
    print(
        f"  cluster_rep={ {k:v['count'] for k,v in gate['cluster_representation'].items()} } "
        f"rep_jaccard={gate['rep_jaccard_median']}",
        flush=True,
    )
    if not (cluster_ok and gate["cluster_count_passes"]):
        reasons = []
        if not cluster_ok:
            reasons.append(f"cluster_representation < {GATE_CLUSTER_REPRESENTATION}/{BOOTSTRAP_B}")
        if not gate["cluster_count_passes"]:
            reasons.append("cluster_count_out_of_range")
        return _finish(
            ds, payload, index_payload, max_days, started,
            keys, coverage, labels10, labels, reps, dropped, drift,
            {"pooled": ic_pooled, "bull": ic_bull, "bear": ic_bear},
            stability=stability, gate=gate,
            fold_selection=[], cv_scores=np.full(len(ds.codes), np.nan),
            final=None, stop_reasons=reasons, passed=False,
        )

    print("\n=== V3 outer folds ===", flush=True)
    blocks_bull = contiguous_blocks(dev_bull, N_FOLDS)
    blocks_bear = contiguous_blocks(dev_bear, N_FOLDS)
    folds = v1.build_folds(blocks_bull, blocks_bear)
    fold_selection: list[dict[str, Any]] = []
    cv_scores = np.full(len(ds.codes), np.nan, dtype=float)
    for spec in folds:
        inner = _inner_select(
            ds, reps, spec.bull_train_blocks, spec.bear_train_blocks, calendar_pos
        )
        best = inner["selected"]
        val_days = sorted(set(spec.bull_val) | set(spec.bear_val))
        evaluated = _evaluate_fold(
            ds,
            best["n"],
            reps,
            v1._fold_train_days(spec),
            val_days,
            best["lambda"],
            calendar_pos,
            [spec.bull_val, spec.bear_val],
        )
        if evaluated.get("ok"):
            cv_scores = np.where(
                np.isfinite(evaluated["scores"]), evaluated["scores"], cv_scores
            )
        fold_selection.append({
            "fold": spec.index,
            "ok": bool(evaluated.get("ok")),
            "reps": reps,
            "selected": best,
            "inner_top5": inner["candidates"][:5],
            "cv": (
                {
                    "quiet": _compact(evaluated["metrics"]["quiet"]["diff"]),
                    "quiet_model": _compact(evaluated["metrics"]["quiet"]["model"]),
                    "quiet_baseline": _compact(evaluated["metrics"]["quiet"]["baseline"]),
                    "abs8_diff": _compact(evaluated["metrics"]["abs8"]["diff"]),
                    "top5_alpha": _compact(evaluated["metrics"]["top5"]["model_alpha"]),
                    "auc": evaluated["metrics"]["auc"],
                    "logloss": evaluated["metrics"]["logloss"],
                }
                if evaluated.get("ok") else None
            ),
            "train_auc": evaluated.get("train_auc") if evaluated.get("ok") else None,
            "train_logloss": evaluated.get("train_logloss") if evaluated.get("ok") else None,
            "weights": evaluated.get("weights") if evaluated.get("ok") else None,
        })

    selection_ok = [s for s in fold_selection if s.get("ok")]
    n_modes: dict[int, int] = {}
    lam_modes: dict[float, int] = {}
    for item in selection_ok:
        best = item["selected"]
        n_modes[best["n"]] = n_modes.get(best["n"], 0) + 1
        lam_modes[best["lambda"]] = lam_modes.get(best["lambda"], 0) + 1
    n_mode = max(n_modes, key=n_modes.get) if n_modes else None
    lam_mode = max(lam_modes, key=lam_modes.get) if lam_modes else None
    n_lambda_stable = (
        bool(n_modes) and n_modes[n_mode] >= 3
        and bool(lam_modes) and lam_modes[lam_mode] >= 3
    )
    gate["n_lambda_modes"] = {
        "n": {str(k): v for k, v in n_modes.items()},
        "lambda": {str(k): v for k, v in lam_modes.items()},
    }
    gate["n_lambda_passes"] = bool(n_lambda_stable)
    if not n_lambda_stable:
        return _finish(
            ds, payload, index_payload, max_days, started,
            keys, coverage, labels10, labels, reps, dropped, drift,
            {"pooled": ic_pooled, "bull": ic_bull, "bear": ic_bear},
            stability=stability, gate=gate,
            fold_selection=fold_selection, cv_scores=cv_scores,
            final=None, stop_reasons=["n_lambda_selection_unstable"], passed=False,
        )

    print("\n=== V3 final model + holdout (one read) ===", flush=True)
    inner80_bull = contiguous_blocks(dev_bull, v1.INNER_FOLDS)
    inner80_bear = contiguous_blocks(dev_bear, v1.INNER_FOLDS)
    inner = _inner_select(ds, reps, inner80_bull, inner80_bear, calendar_pos)
    best = inner["selected"]
    rep_idx = [WEIGHTED_KEYS.index(k) for k in reps]
    cutoff_pos = calendar_pos[first_holdout] - int(best["n"])
    fit_days = [d for d in dev_days if calendar_pos[d] < cutoff_pos]
    fit = v1.fit_on_days(ds, best["n"], rep_idx, fit_days, best["lambda"])
    if not fit.get("ok"):
        return _finish(
            ds, payload, index_payload, max_days, started,
            keys, coverage, labels10, labels, reps, dropped, drift,
            {"pooled": ic_pooled, "bull": ic_bull, "bear": ic_bear},
            stability=stability, gate=gate,
            fold_selection=fold_selection, cv_scores=cv_scores,
            final=None, stop_reasons=["final_fit_degenerate"], passed=False,
        )

    fit_rows = ds.rows(fit_days)
    in_scores = np.full(len(ds.codes), np.nan, dtype=float)
    in_scores[fit_rows] = v1.predict_on_days(ds, fit_rows, rep_idx, fit)
    hold_days = sorted(hold_bull + hold_bear)
    hold_rows = ds.rows(hold_days)
    hold_scores = np.full(len(ds.codes), np.nan, dtype=float)
    hold_scores[hold_rows] = v1.predict_on_days(ds, hold_rows, rep_idx, fit)

    in_metrics = v1.daily_metrics(ds, best["n"], fit_days, in_scores)
    hold_metrics = v1.daily_metrics(ds, best["n"], hold_days, hold_scores)
    bull_metrics = v1.daily_metrics(
        ds, best["n"],
        [d for d in hold_days if ds.day_meta[d]["regime"] == "bull"],
        hold_scores,
    )
    bear_metrics = v1.daily_metrics(
        ds, best["n"],
        [d for d in hold_days if ds.day_meta[d]["regime"] == "bear"],
        hold_scores,
    )
    cv_metrics = _cv_metrics(ds, best["n"], cv_scores)
    main_ci = hold_metrics["quiet"]["diff"]["ci95"]
    bull_ci = bull_metrics["quiet"]["diff"]["ci95"]
    bear_ci = bear_metrics["quiet"]["diff"]["ci95"]
    top5_ci = hold_metrics["top5"]["model_alpha"]["ci95"]
    gates = {
        "main_ci_lower_gt0": bool(main_ci[0] is not None and main_ci[0] > 0),
        "bull_not_negative": bool(bull_ci[1] is None or bull_ci[1] >= 0),
        "bear_not_negative": bool(bear_ci[1] is None or bear_ci[1] >= 0),
        "top5_not_negative": bool(top5_ci[1] is None or top5_ci[1] >= 0),
    }
    passed = all(gates.values())
    final = {
        "reps": reps,
        "clusters": {k: int(v) for k, v in labels.items()},
        "cluster_members": {
            str(lab): sorted(k for k, v in labels.items() if v == lab)
            for lab in sorted(set(labels.values()))
        },
        "dropped_clusters": {str(k): v for k, v in dropped.items()},
        "coverage": {k: round(float(v), 4) for k, v in coverage.items()},
        "ic": {
            "pooled": {k: round(float(v), 6) for k, v in ic_pooled.items()},
            "bull": {k: round(float(v), 6) for k, v in ic_bull.items()},
            "bear": {k: round(float(v), 6) for k, v in ic_bear.items()},
        },
        "n_clusters": n_clusters,
        "selected": best,
        "inner_top5": inner["candidates"][:5],
        "fit_days": len(fit_days),
        "train_days_cutoff": first_holdout,
        "weights": dict(zip(reps, fit["weights"].tolist())),
        "intercept": fit["intercept"],
        "train_auc": fit["train_auc"],
        "train_logloss": fit["train_logloss"],
        "in_sample": {
            "quiet_diff": _compact(in_metrics["quiet"]["diff"]),
            "quiet_model": _compact(in_metrics["quiet"]["model"]),
            "abs8_diff": _compact(in_metrics["abs8"]["diff"]),
            "top5_alpha": _compact(in_metrics["top5"]["model_alpha"]),
            "auc": in_metrics["auc"],
            "logloss": in_metrics["logloss"],
        },
        "cv": cv_metrics,
        "holdout": {
            "quiet": {
                "model": _compact(hold_metrics["quiet"]["model"]),
                "baseline": _compact(hold_metrics["quiet"]["baseline"]),
                "diff": _compact(hold_metrics["quiet"]["diff"]),
            },
            "bull": {
                "model": _compact(bull_metrics["quiet"]["model"]),
                "baseline": _compact(bull_metrics["quiet"]["baseline"]),
                "diff": _compact(bull_metrics["quiet"]["diff"]),
            },
            "bear": {
                "model": _compact(bear_metrics["quiet"]["model"]),
                "baseline": _compact(bear_metrics["quiet"]["baseline"]),
                "diff": _compact(bear_metrics["quiet"]["diff"]),
            },
            "abs8": {
                "model": _compact(hold_metrics["abs8"]["model"]),
                "baseline": _compact(hold_metrics["abs8"]["baseline"]),
                "diff": _compact(hold_metrics["abs8"]["diff"]),
            },
            "top5": {
                "model_alpha": _compact(hold_metrics["top5"]["model_alpha"]),
                "baseline_alpha": _compact(hold_metrics["top5"]["baseline_alpha"]),
                "diff": _compact(hold_metrics["top5"]["diff"]),
            },
            "auc": hold_metrics["auc"],
            "logloss": hold_metrics["logloss"],
            "days": {
                day: {
                    "model": hold_metrics["quiet"]["days"]["model"].get(day),
                    "baseline": hold_metrics["quiet"]["days"]["baseline"].get(day),
                    "diff": hold_metrics["quiet"]["days"]["diff"].get(day),
                    "abs8_model": hold_metrics["abs8"]["days"]["model"].get(day),
                    "abs8_baseline": hold_metrics["abs8"]["days"]["baseline"].get(day),
                    "top5_alpha": hold_metrics["top5"]["days"]["model"].get(day),
                    "regime": ds.day_meta[day]["regime"],
                }
                for day in sorted(hold_metrics["quiet"]["days"]["model"])
            },
        },
        "gates": gates,
    }
    return _finish(
        ds, payload, index_payload, max_days, started,
        keys, coverage, labels10, labels, reps, dropped, drift,
        {"pooled": ic_pooled, "bull": ic_bull, "bear": ic_bear},
        stability=stability, gate=gate,
        fold_selection=fold_selection, cv_scores=cv_scores, final=final,
        stop_reasons=[] if passed else [k for k, ok in gates.items() if not ok],
        passed=passed,
    )


def _finish(
    ds: Dataset,
    payload: dict[str, dict],
    index_payload: dict,
    max_days: Optional[int],
    started: float,
    keys: tuple[str, ...],
    coverage: dict[str, float],
    labels10: dict[str, int],
    labels_v3: dict[str, int],
    reps: list[str],
    dropped: dict[int, str],
    drift: dict[str, Any],
    ic: dict[str, Any],
    *,
    stability: dict[str, Any],
    gate: dict[str, Any],
    fold_selection: list[dict[str, Any]],
    cv_scores: np.ndarray,
    final: Optional[dict[str, Any]],
    stop_reasons: list[str],
    passed: bool,
) -> dict[str, Any]:
    baseline_matches = sum(
        1 for meta in ds.day_meta.values() if meta["baseline_matches_ma60"]
    )
    return {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "protocol": V3_PROTOCOL,
            "previous": (
                "docs/got/archive/node2_node6/GOT_NODE2_WEIGHTED_COMPOSITE_V2_REPORT_20261126.md"
            ),
            "exploratory": True,
            "production_switch": False,
            "merge": {
                "source_labels": list(MERGE_SOURCE_LABELS),
                "merged_label": MERGED_LABEL,
                "group6": list(MERGE_GROUP_6),
                "group7": list(MERGE_GROUP_7),
                "drift": drift,
            },
            "constants": {
                "k": K_DEFAULT,
                "n_grid": list(N_GRID),
                "lambda_grid": list(LAMBDA_GRID),
                "n_folds": N_FOLDS,
                "inner_folds": v1.INNER_FOLDS,
                "coverage_min": COVERAGE_MIN,
                "factor_ic_n": FACTOR_IC_N,
                "bootstrap_b": BOOTSTRAP_B,
                "bootstrap_block": BOOTSTRAP_BLOCK,
                "bootstrap_seed": BOOTSTRAP_SEED,
                "gate_cluster_representation": (
                    f"{GATE_CLUSTER_REPRESENTATION}/{BOOTSTRAP_B}"
                ),
                "bootstrap_n": int(v1.N_BOOTSTRAP),
                "burst_threshold": BURST_THRESHOLD,
                "quiet_threshold": QUIET_THRESHOLD,
                "expected_clusters": EXPECTED_CLUSTERS,
            },
            "data": {
                "boards": len(payload),
                "days": len(ds.day_slices),
                "rows": int(len(ds.codes)),
                "confirm_days": stability.get("n_days"),
                "quiet_counts": {
                    str(n): int(np.sum(ds.labels[n]["quiet"] == 1)) for n in N_GRID
                },
                "regime_counts": {
                    group: sum(
                        1 for m in ds.day_meta.values() if m["regime"] == group
                    )
                    for group in ("bull", "bear")
                },
                "max_days": max_days,
                "sha256": {
                    "board_ohlcv_cache": sha256_file(OHLCV_CACHE),
                    "index_ohlcv_cache": sha256_file(INDEX_CACHE),
                },
            },
            "baseline": {
                "path": "AggregatorNode._pre_rank_features (ma60_bias primary)",
                "days_checked": len(ds.day_meta),
                "days_all_have_ma60": sum(
                    1 for m in ds.day_meta.values() if m["all_have_ma60"]
                ),
                "days_match_ma60_order": baseline_matches,
                "all_ma60_days_match": (
                    baseline_matches
                    == sum(1 for m in ds.day_meta.values() if m["all_have_ma60"])
                ),
            },
            "runtime_seconds": round(time.time() - started, 1),
        },
        "confirmation": {
            "eligible_factors": list(keys),
            "coverage": {k: round(float(v), 4) for k, v in coverage.items()},
            "clusters_v1_10": {k: int(v) for k, v in labels10.items()},
            "clusters": {k: int(v) for k, v in labels_v3.items()},
            "cluster_members": {
                str(lab): sorted(k for k, v in labels_v3.items() if v == lab)
                for lab in sorted(set(labels_v3.values()))
            },
            "n_clusters": len(set(labels_v3.values())) if labels_v3 else 0,
            "reps": reps,
            "dropped_clusters": {str(k): v for k, v in dropped.items()},
            "ic": ic,
        },
        "stability": stability,
        "gate": gate,
        "fold_selection": fold_selection,
        "final": final,
        "verdict": {
            "passed": bool(passed),
            "stop_reasons": stop_reasons,
            "gates": (final or {}).get("gates", {}),
            "exploratory": True,
            "production_switch": False,
        },
    }


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, np.ndarray):
        return [_jsonable(v) for v in value.tolist()]
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        return float(value)
    if isinstance(value, np.bool_):
        return bool(value)
    return value


def _print_summary(result: dict[str, Any]) -> None:
    print("\n=== Node 2 加权多因子复合 V3（合并簇 6+7 / exploratory）===")
    conf = result["confirmation"]
    print(
        f"clusters={conf['n_clusters']} reps={len(conf['reps'])} "
        f"reps={conf['reps']}"
    )
    gate = result["gate"]
    print(
        f"cluster_rep={ {k: v['count'] for k, v in gate.get('cluster_representation', {}).items()} } "
        f"rep_jaccard={gate.get('rep_jaccard_median')}"
    )
    for item in result["fold_selection"]:
        if not item.get("ok"):
            print(f"  fold {item['fold']}: FAILED")
            continue
        cv = item["cv"]
        print(
            f"  fold {item['fold']}: N={item['selected']['n']} λ={item['selected']['lambda']} "
            f"cv_recall={item['selected']['cv_recall']:.4f} Δ={cv['quiet']['mean']:.4f} "
            f"CI={cv['quiet']['ci95']}"
        )
    final = result["final"]
    if final:
        ho = final["holdout"]
        print(
            f"holdout quiet8: model={ho['quiet']['model']['mean']} "
            f"baseline={ho['quiet']['baseline']['mean']} Δ={ho['quiet']['diff']['mean']} "
            f"CI={ho['quiet']['diff']['ci95']}"
        )
        print(
            f"  bull Δ={ho['bull']['diff']['mean']} CI={ho['bull']['diff']['ci95']} | "
            f"bear Δ={ho['bear']['diff']['mean']} CI={ho['bear']['diff']['ci95']}"
        )
        print(
            f"  abs8 Δ={ho['abs8']['diff']['mean']} CI={ho['abs8']['diff']['ci95']} | "
            f"top5 alpha={ho['top5']['model_alpha']['mean']} CI={ho['top5']['model_alpha']['ci95']}"
        )
        print(
            f"  in-sample quiet={final['in_sample']['quiet_model']['mean']} "
            f"CV quiet={final['cv']['quiet']['model']['mean']} "
            f"OOS quiet={ho['quiet']['model']['mean']}"
        )
    print(
        f"verdict: {'PASS' if result['verdict']['passed'] else 'STOP'} "
        f"{result['verdict']['stop_reasons']} (exploratory, no production switch)"
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 weighted composite V3")
    parser.add_argument(
        "--json",
        default=str(ROOT / "data" / "_replay" / "node2_weighted_composite_v3.json"),
    )
    parser.add_argument("--bootstrap", type=int, default=2000)
    parser.add_argument("--max-days", type=int, default=None)
    args = parser.parse_args(argv)
    result = run(n_bootstrap=args.bootstrap, max_days=args.max_days)
    out = Path(args.json)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(_jsonable(result), ensure_ascii=False, indent=2)
    out.write_text(payload, encoding="utf-8")
    _print_summary(result)
    print(f"json → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
