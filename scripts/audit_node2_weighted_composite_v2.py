#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Node 2 加权多因子复合 V2（预注册 2026-11-26，冻结口径，离线只读）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_WEIGHTED_COMPOSITE_V2_PREREGISTRATION_20261126.md`

与 V1 的唯一差异：
1. 因子确认**只在完整 80% dev 上做一次**（不逐折重选）；
2. 代表筛选用 **N=5 连续前向收益的日截面 rank IC**（pooled/bull/bear 均 >0），
   不用稀疏 `quiet8` 二分类 AUC；
3. 稳定性闸改为 **dev 内按 regime 的 moving-block bootstrap**（块长 20，B=20，seed 42）：
   20 次重采样代表集两两 Jaccard 中位数 ≥0.60，且每个全 dev 代表被选中 ≥16/20。

其余（47 因子、聚类算法、K=30、N/λ 网格、非负 logistic、样本权重、5 外层折 + 牛/熊各 20%
holdout、主判据与 guardrail）沿用 V1。本轮为探索性复验：不切生产、不写生产模型卡。

用法：
    python scripts/audit_node2_weighted_composite_v2.py \
        --json data/_replay/node2_weighted_composite_v2.json
    python scripts/audit_node2_weighted_composite_v2.py --max-days 160 --bootstrap 200  # 冒烟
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
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_factor_ceiling import (  # noqa: E402
    BURST_THRESHOLD,
    QUIET_THRESHOLD,
)
from scripts.backtest_node2_v2 import _load_json, spearman  # noqa: E402
from scripts.backtest_node2_v2_universe import OHLCV_CACHE  # noqa: E402
from scripts.phase5_extended_audit import (  # noqa: E402
    _board_indices,
    _calendar,
)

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
    SPEC_BY_KEY,
    Dataset,
    _compact,
    _cv_metrics,
    _evaluate_fold,
    _inner_select,
    build_dataset,
    cluster_partition,
    contiguous_blocks,
    factor_coverage,
    formula_cost,
    jaccard,
    purge_around,
    regime_map,
    sha256_file,
    split_holdout,
)

V2_PROTOCOL = "docs/got/archive/node2_node6/GOT_NODE2_WEIGHTED_COMPOSITE_V2_PREREGISTRATION_20261126.md"
BOOTSTRAP_B = 20
BOOTSTRAP_BLOCK = 20
BOOTSTRAP_SEED = 42
GATE_JACCARD_MEDIAN = 0.60
GATE_CLUSTER_REPRESENTATION = 16  # 16/20 = 80%
MIN_UNIVERSE = 20
FACTOR_IC_N = 5


# ── 逐日缓存 ────────────────────────────────────────────────────────────


def day_corr_cache(
    ds: Dataset,
    days: list[str],
    keys: tuple[str, ...] = WEIGHTED_KEYS,
) -> tuple[np.ndarray, dict[str, int]]:
    """逐日 47×47 signed Spearman 矩阵（NaN=该日样本不足/无值）。"""
    key_idx = [WEIGHTED_KEYS.index(k) for k in keys]
    p = len(key_idx)
    out = np.full((len(days), p, p), np.nan, dtype=np.float32)
    index = {d: i for i, d in enumerate(days)}
    for day in days:
        lo, hi = ds.day_slices[day]
        block = ds.x[lo:hi][:, key_idx]
        if block.shape[0] < MIN_UNIVERSE:
            continue
        corr = pd.DataFrame(block).corr(method="spearman", min_periods=10).to_numpy()
        out[index[day]] = corr.astype(np.float32)
    return out, index


def day_ic_cache(
    ds: Dataset,
    days: list[str],
    horizon: int = FACTOR_IC_N,
) -> np.ndarray:
    """逐日每因子 rank IC（factor percentile vs 连续前向收益）。

    只用于因子代表筛选；不参与权重拟合/判定。
    """
    out = np.full((len(days), len(WEIGHTED_KEYS)), np.nan, dtype=np.float32)
    for i, day in enumerate(days):
        lo, hi = ds.day_slices[day]
        ret = ds.labels[horizon]["ret"][lo:hi].astype(float)
        finite = np.isfinite(ret)
        if finite.sum() < MIN_UNIVERSE:
            continue
        for f_idx, _key in enumerate(WEIGHTED_KEYS):
            present = ds.present[lo:hi, f_idx] & finite
            if present.sum() < MIN_UNIVERSE:
                continue
            ic = spearman(
                ds.x[lo:hi][present, f_idx].astype(float).tolist(),
                ret[present].tolist(),
            )
            if ic is not None:
                out[i, f_idx] = float(ic)
    return out


def mean_ic(
    ic_cache: np.ndarray,
    day_index: dict[str, int],
    days: list[str],
) -> dict[str, float]:
    if not days:
        return {key: 0.0 for key in WEIGHTED_KEYS}
    rows = [day_index[d] for d in days if d in day_index]
    if not rows:
        return {key: 0.0 for key in WEIGHTED_KEYS}
    values = np.nanmean(ic_cache[rows], axis=0)
    return {
        key: (float(values[i]) if np.isfinite(values[i]) else -np.inf)
        for i, key in enumerate(WEIGHTED_KEYS)
    }


def select_representatives_ic(
    keys: tuple[str, ...],
    labels: dict[str, int],
    *,
    coverage: dict[str, float],
    ic_pooled: dict[str, float],
    ic_bull: dict[str, float],
    ic_bear: dict[str, float],
) -> tuple[list[str], dict[int, list[str]], dict[int, str]]:
    """每簇选一个代表：覆盖率优先，且 pooled/bull/bear IC 均 >0。"""
    clusters: dict[int, list[str]] = {}
    for key in keys:
        clusters.setdefault(labels[key], []).append(key)
    reps: list[str] = []
    dropped: dict[int, str] = {}
    for lab in sorted(clusters):
        members = sorted(
            clusters[lab],
            key=lambda k: (
                -float(coverage.get(k, 0.0)),
                formula_cost(SPEC_BY_KEY[k]),
                len(SPEC_BY_KEY[k].formula),
                k,
            ),
        )
        picked: Optional[str] = None
        for key in members:
            if not (float(ic_pooled.get(key, -np.inf)) > 0):
                continue
            if not (float(ic_bull.get(key, -np.inf)) > 0):
                continue
            if not (float(ic_bear.get(key, -np.inf)) > 0):
                continue
            picked = key
            break
        if picked is None:
            dropped[lab] = "no_positive_ic_member"
        else:
            reps.append(picked)
    return reps, clusters, dropped


def _match_clusters(
    ref_labels: dict[str, int],
    other_labels: dict[str, int],
) -> tuple[dict[int, int], list[float]]:
    """按成员重叠做 1-1 贪心匹配；返回 (ref→other 映射, 匹配簇 Jaccard 列表)。"""
    ref: dict[int, set[str]] = {}
    other: dict[int, set[str]] = {}
    for key, lab in ref_labels.items():
        ref.setdefault(lab, set()).add(key)
    for key, lab in other_labels.items():
        other.setdefault(lab, set()).add(key)
    pairs: list[tuple[float, int, int]] = []
    for a, sa in ref.items():
        for b, sb in other.items():
            inter = len(sa & sb)
            if inter:
                pairs.append((inter, a, b))
    pairs.sort(key=lambda row: (-row[0], row[1], row[2]))
    used_a: set[int] = set()
    used_b: set[int] = set()
    mapping: dict[int, int] = {}
    values: list[float] = []
    for _inter, a, b in pairs:
        if a in used_a or b in used_b:
            continue
        used_a.add(a)
        used_b.add(b)
        mapping[a] = b
        values.append(jaccard(ref[a], other[b]))
    return mapping, values


def matched_cluster_jaccard(
    ref_labels: dict[str, int],
    other_labels: dict[str, int],
) -> Optional[float]:
    """按成员重叠做 1-1 贪心匹配后的簇级 Jaccard 中位数（诊断）。"""
    _mapping, values = _match_clusters(ref_labels, other_labels)
    return float(median(values)) if values else None


def bootstrap_stability(
    ds: Dataset,
    keys: tuple[str, ...],
    confirm_days: list[str],
    corr_cache: np.ndarray,
    corr_index: dict[str, int],
    ic_cache: np.ndarray,
    ic_index: dict[str, int],
    ref_reps: list[str],
    ref_labels: dict[str, int],
    *,
    b_times: int = BOOTSTRAP_B,
    block: int = BOOTSTRAP_BLOCK,
    seed: int = BOOTSTRAP_SEED,
) -> dict[str, Any]:
    """dev 内按 regime 的 moving-block bootstrap，重做聚类 + 代表选择。"""
    by_regime = {
        "bull": [d for d in confirm_days if ds.day_meta[d]["regime"] == "bull"],
        "bear": [d for d in confirm_days if ds.day_meta[d]["regime"] == "bear"],
    }
    rng = np.random.default_rng(seed)
    ref_rep_clusters = {ref_labels[rep] for rep in ref_reps}
    cluster_represented = {lab: 0 for lab in ref_rep_clusters}
    rep_sets: list[set[str]] = []
    content_sets: list[set[str]] = []
    cluster_scores: list[Optional[float]] = []
    cluster_counts: list[int] = []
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
        corr_rows = [corr_index[d] for d in sampled if d in corr_index]
        if len(corr_rows) < 2:
            continue
        corr = np.nan_to_num(np.nanmean(corr_cache[corr_rows], axis=0), nan=0.0)
        labels_map, n_clusters = cluster_partition(corr, keys)
        sampled_bull = [d for d in sampled if ds.day_meta[d]["regime"] == "bull"]
        sampled_bear = [d for d in sampled if ds.day_meta[d]["regime"] == "bear"]
        ic_pooled = mean_ic(ic_cache, ic_index, sampled)
        ic_bull = mean_ic(ic_cache, ic_index, sampled_bull)
        ic_bear = mean_ic(ic_cache, ic_index, sampled_bear)
        coverage = factor_coverage(
            ds, ds.rows(sampled)
        )
        reps, clusters_res, _dropped = select_representatives_ic(
            keys,
            labels_map,
            coverage=coverage,
            ic_pooled=ic_pooled,
            ic_bull=ic_bull,
            ic_bear=ic_bear,
        )
        rep_sets.append(set(reps))
        rep_clusters = {labels_map[r] for r in reps}
        content_sets.append({
            k for k, lab in labels_map.items() if lab in rep_clusters
        })
        mapping, matched_values = _match_clusters(ref_labels, labels_map)
        represented = {r for r, o in mapping.items() if o in rep_clusters}
        for lab in represented & ref_rep_clusters:
            cluster_represented[lab] += 1
        cluster_counts.append(n_clusters)
        if matched_values:
            cluster_scores.append(float(median(matched_values)))

    frequencies = {
        rep: sum(1 for s in rep_sets if rep in s) for rep in ref_reps
    }
    rep_values = [
        jaccard(rep_sets[i], rep_sets[j])
        for i in range(len(rep_sets))
        for j in range(i + 1, len(rep_sets))
    ]
    content_values = [
        jaccard(content_sets[i], content_sets[j])
        for i in range(len(content_sets))
        for j in range(i + 1, len(content_sets))
    ]
    n_eff = max(len(rep_sets), 1)
    return {
        "n_days": len(confirm_days),
        "b_times": len(rep_sets),
        "block": block,
        "seed": seed,
        "rep_sets": [sorted(s) for s in rep_sets],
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
        "content_jaccard_median": (
            round(float(median(content_values)), 4) if content_values else 0.0
        ),
        "cluster_representation": {
            str(lab): {
                "count": cluster_represented[lab],
                "share": round(cluster_represented[lab] / n_eff, 4),
            }
            for lab in sorted(cluster_represented)
        },
        "matched_cluster_jaccard_median": (
            round(float(median(cluster_scores)), 4) if cluster_scores else None
        ),
        "cluster_counts": cluster_counts,
    }


# ── 主流程 ──────────────────────────────────────────────────────────────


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

    # 1) 全局一次因子确认
    print("\n=== V2 global factor confirmation ===", flush=True)
    rows = ds.rows(confirm_days)
    coverage = factor_coverage(ds, rows)
    keys = tuple(k for k in WEIGHTED_KEYS if coverage.get(k, 0.0) >= COVERAGE_MIN)
    print(f"  coverage≥{COVERAGE_MIN:.0%}: {len(keys)}/47", flush=True)
    corr_cache, corr_index = day_corr_cache(ds, confirm_days, keys)
    ic_cache = day_ic_cache(ds, confirm_days)
    ic_index = {d: i for i, d in enumerate(confirm_days)}
    global_corr = np.nan_to_num(np.nanmean(corr_cache, axis=0), nan=0.0)
    labels_map, n_clusters = cluster_partition(global_corr, keys)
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
        keys,
        labels_map,
        coverage=coverage,
        ic_pooled=ic_pooled,
        ic_bull=ic_bull,
        ic_bear=ic_bear,
    )
    print(f"  clusters={n_clusters} reps={len(reps)} dropped={len(dropped)}", flush=True)

    # 2) bootstrap 稳定性闸
    print("\n=== V2 bootstrap stability ===", flush=True)
    stability = bootstrap_stability(
        ds, keys, confirm_days, corr_cache, corr_index, ic_cache, ic_index,
        reps, labels_map,
    )
    content_ok = bool(stability["content_jaccard_median"] >= GATE_JACCARD_MEDIAN)
    cluster_ok = bool(reps) and all(
        item["count"] >= GATE_CLUSTER_REPRESENTATION
        for item in stability["cluster_representation"].values()
    )
    gate = {
        "content_jaccard_median": stability["content_jaccard_median"],
        "content_jaccard_passes": content_ok,
        "cluster_representation_passes": cluster_ok,
        "cluster_representation": stability["cluster_representation"],
        "rep_jaccard_median": stability["rep_jaccard_median"],
        "rep_frequency": stability["rep_frequency"],
        "matched_cluster_jaccard_median": stability["matched_cluster_jaccard_median"],
        "cluster_counts": stability["cluster_counts"],
        "cluster_count_passes": bool(CLUSTER_MIN <= n_clusters <= CLUSTER_MAX),
    }
    print(
        f"  content_jaccard={gate['content_jaccard_median']} "
        f"cluster_rep={ {k:v['count'] for k,v in gate['cluster_representation'].items()} } "
        f"rep_jaccard={gate['rep_jaccard_median']} "
        f"matched_cluster={gate['matched_cluster_jaccard_median']}",
        flush=True,
    )
    if not (
        gate["content_jaccard_passes"]
        and gate["cluster_representation_passes"]
        and gate["cluster_count_passes"]
    ):
        reasons = []
        if not gate["content_jaccard_passes"]:
            reasons.append(
                f"content_jaccard_median={gate['content_jaccard_median']:.4f} < {GATE_JACCARD_MEDIAN}"
            )
        if not gate["cluster_representation_passes"]:
            reasons.append(f"cluster_representation < {GATE_CLUSTER_REPRESENTATION}/{BOOTSTRAP_B}")
        if not gate["cluster_count_passes"]:
            reasons.append("cluster_count_out_of_range")
        return _finish(
            ds, payload, index_payload, max_days, started,
            keys, coverage, labels_map, n_clusters, reps, dropped,
            ic_pooled, ic_bull, ic_bear, gate, stability,
            fold_selection=[], cv_scores=np.full(len(ds.codes), np.nan),
            final=None, stop_reasons=reasons, passed=False,
        )

    # 3) 外层折：固定全局代表，选 N/λ，CV 读数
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
            keys, coverage, labels_map, n_clusters, reps, dropped,
            ic_pooled, ic_bull, ic_bear, gate, stability,
            fold_selection=fold_selection, cv_scores=cv_scores,
            final=None, stop_reasons=["n_lambda_selection_unstable"], passed=False,
        )

    # 4) 最终模型 + holdout（只读一次）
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
            keys, coverage, labels_map, n_clusters, reps, dropped,
            ic_pooled, ic_bull, ic_bear, gate, stability,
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
        "clusters": {k: int(v) for k, v in labels_map.items()},
        "cluster_members": {
            str(lab): sorted(k for k, v in labels_map.items() if v == lab)
            for lab in sorted(set(labels_map.values()))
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
        keys, coverage, labels_map, n_clusters, reps, dropped,
        ic_pooled, ic_bull, ic_bear, gate, stability,
        fold_selection=fold_selection, cv_scores=cv_scores,
        final=final, stop_reasons=[] if passed else [k for k, ok in gates.items() if not ok],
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
    labels_map: dict[str, int],
    n_clusters: int,
    reps: list[str],
    dropped: dict[int, str],
    ic_pooled: dict[str, float],
    ic_bull: dict[str, float],
    ic_bear: dict[str, float],
    gate: dict[str, Any],
    stability: dict[str, Any],
    *,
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
            "protocol": V2_PROTOCOL,
            "previous": (
                "docs/got/archive/node2_node6/GOT_NODE2_WEIGHTED_COMPOSITE_REPORT_20261126.md"
            ),
            "exploratory": True,
            "production_switch": False,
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
                "gate_content_jaccard_median": GATE_JACCARD_MEDIAN,
                "gate_cluster_representation": f"{GATE_CLUSTER_REPRESENTATION}/{BOOTSTRAP_B}",
                "bootstrap_n": int(v1.N_BOOTSTRAP),
                "burst_threshold": BURST_THRESHOLD,
                "quiet_threshold": QUIET_THRESHOLD,
            },
            "data": {
                "boards": len(payload),
                "days": len(ds.day_slices),
                "rows": int(len(ds.codes)),
                "confirm_days": stability["n_days"],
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
            "clusters": {k: int(v) for k, v in labels_map.items()},
            "cluster_members": {
                str(lab): sorted(k for k, v in labels_map.items() if v == lab)
                for lab in sorted(set(labels_map.values()))
            },
            "n_clusters": n_clusters,
            "reps": reps,
            "dropped_clusters": {str(k): v for k, v in dropped.items()},
            "ic": {
                "pooled": {k: round(float(v), 6) for k, v in ic_pooled.items()},
                "bull": {k: round(float(v), 6) for k, v in ic_bull.items()},
                "bear": {k: round(float(v), 6) for k, v in ic_bear.items()},
            },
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
    print("\n=== Node 2 加权多因子复合 V2（quiet8 主判据 / exploratory）===")
    conf = result["confirmation"]
    print(f"eligible={len(conf['eligible_factors'])} clusters={conf['n_clusters']} reps={len(conf['reps'])}")
    print(f"reps={conf['reps']}")
    gate = result["gate"]
    print(
        f"bootstrap: content_jaccard={gate['content_jaccard_median']} "
        f"cluster_rep={ {k: v['count'] for k, v in gate['cluster_representation'].items()} } "
        f"rep_jaccard={gate['rep_jaccard_median']} "
        f"matched_cluster={gate['matched_cluster_jaccard_median']}"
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
    parser = argparse.ArgumentParser(description="Node 2 weighted composite V2")
    parser.add_argument(
        "--json",
        default=str(ROOT / "data" / "_replay" / "node2_weighted_composite_v2.json"),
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
