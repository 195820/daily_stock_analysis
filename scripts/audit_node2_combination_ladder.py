#!/usr/bin/env python
# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Node 2 组合搜索阶梯：Stage 0 并集上界 + 6f.1 五经济块等权。

预注册（先于运行冻结）：
- Stage 0: `docs/got/archive/node2_node6/GOT_NODE2_COMBINATION_PREREGISTRATION_20261117.md`
- 6f.1:    `docs/got/archive/node2_node6/GOT_NODE2_COMBINATION_BLOCK_EQUAL_PREREGISTRATION_20261117.md`

Stage 0 只回答：52 因子 top30 并集在 abs_N 容量日是否仍有 >=80% 覆盖率；
这是可行性上界，不是可执行短名单。6f.1 才用 5 个经济块等权各取 top30，
以 OOS 召回配对差 + BH(m=25) 检验 Node 2 召回增量；top5 胜率/收益归 Node 6。

只读离线，不写生产；只消费 `board_ohlcv_cache`，复用 6e 的 52 因子定义
与 `_day_context`，不重定义因子、不调 K、不改方向。

用法：
    python scripts/audit_node2_combination_ladder.py --stage union \
        --json data/_replay/node2_combination_union.json
    python scripts/audit_node2_combination_ladder.py --stage block-equal \
        --json data/_replay/node2_combination_block_equal.json
    # 冒烟：--max-days 5（只验管线，不作读数）
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path
from statistics import mean, median
from typing import Any, Iterable, Optional

import numpy as np
from sklearn.cluster import AgglomerativeClustering

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import bh_fdr  # noqa: E402
from src.got.nodes.aggregator import AggregatorNode  # noqa: E402

from scripts.audit_node2_factor_ceiling import _family_of  # noqa: E402
from scripts.audit_node2_factor_horizon import (  # noqa: E402
    FEATURE_KEYS,
    FEATURE_SPECS,
    HORIZONS,
    K_DEFAULT,
    MIN_UNIVERSE,
    N_BOOTSTRAP_DEFAULT,
    OOS_DEFAULT,
    TOP_K_SELECT,
    TRAIN_DEFAULT,
    _capacity_summary,
    _day_context,
    _delta,
    _excess,
    _prepare_arrays,
    _split_stats,
    block_len_for,
    capacity_ok,
    theta_for,
)
from scripts.backtest_node2_v2 import (  # noqa: E402
    OhlcvCache,
    _archive_days,
    _load_json,
    _parse_window,
)
from scripts.backtest_node2_v2_universe import OHLCV_CACHE  # noqa: E402

UNION_THRESHOLD = 0.80
MIN_COMMON_BOARDS = 20
MIN_PAIR_DAYS = 100
CLUSTER_DISTANCE = 0.30  # |corr| >= 0.70 同簇
SEED = 42

# 6f.1 五经济块（预注册冻结；每个因子只进一块）
BLOCKS: dict[str, tuple[str, ...]] = {
    "trend_momentum": (
        "b_rrg_momentum_5", "b_ma20_slope", "b_high20_dist", "b_ma_order",
        "c_ma5_bias", "c_ma10_bias", "c_ma20_bias", "c_ma60_bias",
        "c_mom10", "c_mom60", "c_accel_5_20", "c_reversal_5",
        "c_new_high_count_20", "d_adx14", "d_macd_score", "b_fast_3d_change",
    ),
    "relative_residual": (
        "e_family_rs_20", "e_family_resid_mom_5", "e_family_lead_5",
        "e_market_rs_20",
    ),
    "breadth": (
        "breadth_ad_slope_20", "breadth_ratio_mom_5", "breadth_ratio_mom_10",
        "breadth_thrust_10", "breadth_persistence_20",
        "breadth_price_divergence_20", "breadth_price_divergence_5",
        "breadth_balance_20", "e_family_breadth", "e_family_breadth_mom_5",
    ),
    "vol_volume": (
        "b_turnover_expansion", "b_vol20", "b_vcv20", "b_ad_confirm",
        "b_ad_slope_20", "b_bb_width_pct", "c_atr14_pct",
        "c_obv_slope_20", "c_pv_corr_20", "d_bollinger_score",
        "d_volume_price_score",
    ),
    "launch_ambush": (
        "b_launch_composite_score", "b_launch_price_position_20",
        "b_launch_breadth_level", "b_launch_volume_ratio",
        "b_launch_volume_expansion_5", "b_launch_trigger",
        "b_ambush_composite_4d", "b_ambush_low_position_60",
        "b_ambush_accumulation_score", "b_ambush_probe_score",
    ),
}
# b_rrg_ratio_20 与 e_market_rs_20 的 top30 每日完全相同（Stage 0: Jaccard=1.0）；
# 块臂保留相对强度口径，52 因子控制臂仍含两者。
DROPPED_EXACT_DUPLICATE = "b_rrg_ratio_20"
BLOCK_ARMS: tuple[str, ...] = tuple(BLOCKS)
BLOCK_FACTOR_KEYS: tuple[str, ...] = tuple(
    key for keys in BLOCKS.values() for key in keys
)
assert len(BLOCK_FACTOR_KEYS) == 51
assert len(set(BLOCK_FACTOR_KEYS)) == 51
assert DROPPED_EXACT_DUPLICATE not in BLOCK_FACTOR_KEYS
assert set(BLOCK_FACTOR_KEYS) | {DROPPED_EXACT_DUPLICATE} == set(FEATURE_KEYS)
CONTROL_ARMS: tuple[str, ...] = ("baseline", "four_factor", "all_52_equal")
BLOCK_GATE_Q = 0.10


# ── 纯函数（测试覆盖）────────────────────────────────────────────────────

def union_recall(top_sets: dict[str, set[str]], population: Iterable[str]) -> Optional[float]:
    """|∪ top30 ∩ population| / |population|；空 population 返回 None。"""
    pop = set(population)
    if not pop:
        return None
    union: set[str] = set()
    for top in top_sets.values():
        union.update(top)
    return len(union & pop) / len(pop)


def jaccard(left: Iterable[str], right: Iterable[str]) -> Optional[float]:
    """两个集合的 Jaccard；任一为空返回 None。"""
    a, b = set(left), set(right)
    if not a or not b:
        return None
    return len(a & b) / len(a | b)


def rank_percentile_corr(
    left: dict[str, float],
    right: dict[str, float],
    *,
    min_common: int = MIN_COMMON_BOARDS,
) -> Optional[float]:
    """共同板上的方向调整百分位向量 Pearson 相关（rank-based）。"""
    common = sorted(set(left) & set(right))
    if len(common) < min_common:
        return None
    x = np.asarray([left[c] for c in common], dtype=float)
    y = np.asarray([right[c] for c in common], dtype=float)
    if not np.isfinite(x).all() or not np.isfinite(y).all():
        return None
    x = x - x.mean()
    y = y - y.mean()
    denom = float(np.sqrt((x * x).sum() * (y * y).sum()))
    if denom <= 0.0:
        return None
    return float((x * y).sum() / denom)


def effective_factor_count(
    corr: np.ndarray,
    *,
    distance_threshold: float = CLUSTER_DISTANCE,
) -> tuple[int, list[int]]:
    """|corr|>=0.70 同簇的 average-linkage 聚类；返回簇数与标签。"""
    n = int(corr.shape[0])
    if n <= 1:
        return n, [0] * n
    dist = 1.0 - np.abs(np.asarray(corr, dtype=float))
    np.fill_diagonal(dist, 0.0)
    dist = np.clip((dist + dist.T) / 2.0, 0.0, 2.0)
    model = AgglomerativeClustering(
        n_clusters=None,
        distance_threshold=distance_threshold,
        metric="precomputed",
        linkage="average",
    )
    labels = model.fit_predict(dist)
    return len(set(int(x) for x in labels)), [int(x) for x in labels]


def participation_ratio(corr: np.ndarray) -> Optional[float]:
    """相关矩阵正特征值的 participation ratio；无正特征值时 None。"""
    vals = np.linalg.eigvalsh(np.asarray(corr, dtype=float))
    vals = np.clip(vals, 0.0, None)
    denom = float((vals * vals).sum())
    if denom <= 0.0:
        return None
    return float(vals.sum() ** 2 / denom)


def should_continue(oos_recall: Optional[float], threshold: float = UNION_THRESHOLD) -> bool:
    """Stage 0 单 horizon 判定。"""
    return oos_recall is not None and oos_recall >= threshold


def block_scores(
    scores: dict[str, dict[str, float]],
    codes: Iterable[str],
    blocks: dict[str, tuple[str, ...]] = BLOCKS,
) -> dict[str, dict[str, float]]:
    """逐日逐块等权分数；缺失因子不填补，块内全缺失则该板该块缺失。"""
    out: dict[str, dict[str, float]] = {block: {} for block in blocks}
    for block, keys in blocks.items():
        for code in codes:
            vals = [
                scores[key][code]
                for key in keys
                if code in scores.get(key, {})
            ]
            if vals:
                out[block][code] = sum(vals) / len(vals)
    return out


def top_codes(scores: dict[str, float], k: int = K_DEFAULT) -> list[str]:
    """按分数降序、并列按 code 升序取前 k。"""
    valid = [(code, float(score)) for code, score in scores.items() if score is not None]
    valid.sort(key=lambda row: (-row[1], row[0]))
    return [code for code, _ in valid[:k]]


def passes_block_gate(
    q_value: Optional[float],
    delta_ci_low: Optional[float],
    *,
    q_threshold: float = BLOCK_GATE_Q,
) -> bool:
    """Node 2 两条件闸门：BH q<0.10 且召回配对差 CI 下界>0。

    top5 胜率/收益属 Node 6，不作为本闸门条件。
    """
    return bool(
        q_value is not None and q_value < q_threshold
        and delta_ci_low is not None and delta_ci_low > 0
    )


# ── 统计辅助 ─────────────────────────────────────────────────────────────

def _quantile(values: list[float], p: float) -> Optional[float]:
    if not values:
        return None
    vals = sorted(values)
    if len(vals) == 1:
        return vals[0]
    pos = (len(vals) - 1) * p
    lo = int(pos)
    hi = min(lo + 1, len(vals) - 1)
    frac = pos - lo
    return vals[lo] * (1.0 - frac) + vals[hi] * frac


def _simple_summary(by_date: dict[str, float]) -> dict[str, Any]:
    vals = list(by_date.values())
    if not vals:
        return {"mean": None, "median": None, "p10": None, "p90": None, "n_days": 0}
    return {
        "mean": mean(vals),
        "median": median(vals),
        "p10": _quantile(vals, 0.10),
        "p90": _quantile(vals, 0.90),
        "n_days": len(vals),
    }


def _subset(by_date: dict[str, Any], split: str, train: set[str], oos: set[str]) -> dict[str, Any]:
    keep = train | oos if split == "all" else (train if split == "train" else oos)
    return {d: v for d, v in by_date.items() if d in keep}


def _summary_by_split(
    by_date: dict[str, Any],
    train: set[str],
    oos: set[str],
) -> dict[str, dict[str, Any]]:
    return {
        split: _simple_summary(_subset(by_date, split, train, oos))
        for split in ("all", "train", "oos")
    }


def _recall_by_split(
    by_date: dict[str, float],
    train: set[str],
    oos: set[str],
    *,
    block_len: int,
    n_bootstrap: int,
) -> dict[str, dict[str, Any]]:
    return {
        split: _split_stats(
            by_date, split, train, oos,
            block_len=block_len, n_bootstrap=n_bootstrap,
        )
        for split in ("all", "train", "oos")
    }


def _size_summary(
    by_date: dict[str, int],
    universe_by_date: dict[str, int],
) -> dict[str, Any]:
    vals = list(by_date.values())
    if not vals:
        return {
            "mean": None, "median": None, "p90": None, "max": None,
            "mean_universe_share": None, "n_days": 0,
        }
    shares = [
        by_date[d] / universe_by_date[d]
        for d in by_date
        if universe_by_date.get(d)
    ]
    return {
        "mean": mean(vals),
        "median": median(vals),
        "p90": _quantile([float(v) for v in vals], 0.90),
        "max": max(vals),
        "mean_universe_share": mean(shares) if shares else None,
        "n_days": len(vals),
    }


# ── 主流程 ───────────────────────────────────────────────────────────────

def run(
    *,
    train_window: tuple[date, date],
    oos_window: tuple[date, date],
    k: int = K_DEFAULT,
    n_bootstrap: int = N_BOOTSTRAP_DEFAULT,
    max_days: Optional[int] = None,
) -> dict[str, Any]:
    payload = _load_json(OHLCV_CACHE) or {}
    if not payload:
        raise SystemExit(f"缺少缓存：{OHLCV_CACHE}")

    indices = {
        code: {d: i for i, d in enumerate(entry.get("dates") or [])}
        for code, entry in payload.items()
    }
    calendar = sorted({d for entry in payload.values() for d in (entry.get("dates") or [])})
    calendar_set = set(calendar)
    train_days = {
        datetime.strptime(p.name, "%Y%m%d").date().isoformat()
        for p in _archive_days(train_window)
        if p.name and p.name.isdigit()
    } & calendar_set
    oos_days = {
        d for d in calendar
        if oos_window[0].isoformat() <= d <= oos_window[1].isoformat()
    }
    all_days = sorted(train_days | oos_days)
    if max_days is not None:
        all_days = all_days[-max_days:]

    print("计算逐板因子序列（41 基础 + 11 残余）…", flush=True)
    base_arrays, residual_arrays = _prepare_arrays(payload)
    family_by_code = {
        code: _family_of(str(entry.get("name") or code))
        for code, entry in payload.items()
    }
    node = AggregatorNode(use_mock=True)
    caches = {h: OhlcvCache(payload, forward_days=h) for h in HORIZONS}

    n_factors = len(FEATURE_KEYS)
    index = {key: i for i, key in enumerate(FEATURE_KEYS)}
    pair_jac_sum = np.zeros((n_factors, n_factors), dtype=float)
    pair_jac_count = np.zeros((n_factors, n_factors), dtype=int)
    corr_sum = np.zeros((n_factors, n_factors), dtype=float)
    corr_count = np.zeros((n_factors, n_factors), dtype=int)
    jaccard_days: dict[str, float] = {}

    union_recall_by_h: dict[int, dict[str, float]] = {h: {} for h in HORIZONS}
    union_size_by_h: dict[int, dict[str, int]] = {h: {} for h in HORIZONS}
    universe_by_h: dict[int, dict[str, int]] = {h: {} for h in HORIZONS}
    capacity_rows: dict[int, list[tuple[str, int]]] = {h: [] for h in HORIZONS}
    scanned_days: dict[int, int] = {h: 0 for h in HORIZONS}
    contexts = 0

    print(f"构建 {len(all_days)} 日并集/聚类读数 …", flush=True)
    for pos, iso in enumerate(all_days, 1):
        if pos % 50 == 0 or pos == len(all_days):
            print(f"  days {pos}/{len(all_days)} {iso}", flush=True)
        day = datetime.strptime(iso, "%Y-%m-%d").date()
        ctx = _day_context(
            payload, indices, iso,
            node=node,
            base_arrays=base_arrays,
            residual_arrays=residual_arrays,
            family_by_code=family_by_code,
            k=k,
            include_scores=True,
        )
        if ctx is None:
            continue
        contexts += 1
        top_sets = ctx["top_sets"]
        union: set[str] = set()
        for top in top_sets.values():
            union.update(top)

        # top30 两两 Jaccard（只用两边都非空的因子对）
        active_keys = [key for key in FEATURE_KEYS if top_sets.get(key)]
        day_jac: list[float] = []
        for p, left_key in enumerate(active_keys):
            left = top_sets[left_key]
            i = index[left_key]
            for right_key in active_keys[p + 1:]:
                right = top_sets[right_key]
                value = jaccard(left, right)
                if value is None:
                    continue
                day_jac.append(value)
                j = index[right_key]
                pair_jac_sum[i, j] += value
                pair_jac_count[i, j] += 1
                pair_jac_sum[j, i] += value
                pair_jac_count[j, i] += 1
        if day_jac:
            jaccard_days[iso] = mean(day_jac)

        # 因子 rank 相关（方向调整百分位；共同板 >=20）
        scores = ctx.get("scores") or {}
        active_score_keys = [key for key in FEATURE_KEYS if scores.get(key)]
        for p, left_key in enumerate(active_score_keys):
            i = index[left_key]
            left = scores[left_key]
            for right_key in active_score_keys[p + 1:]:
                value = rank_percentile_corr(left, scores[right_key])
                if value is None:
                    continue
                j = index[right_key]
                corr_sum[i, j] += value
                corr_count[i, j] += 1
                corr_sum[j, i] += value
                corr_count[j, i] += 1

        for h in HORIZONS:
            cache = caches[h]
            returns = {
                c: r for c in ctx["codes"]
                if (r := cache.forward_return(c, day)) is not None
            }
            if len(returns) < MIN_UNIVERSE:
                continue
            scanned_days[h] += 1
            abs_pop = {c for c, r in returns.items() if r >= theta_for(h)}
            pop = len(abs_pop)
            capacity_rows[h].append((iso, pop))
            if capacity_ok(pop, k):
                rec = union_recall(top_sets, abs_pop)
                if rec is not None:
                    union_recall_by_h[h][iso] = rec
                union_size_by_h[h][iso] = len(union)
                universe_by_h[h][iso] = len(returns)

    # 相关矩阵 / 聚类
    avg_corr = np.zeros((n_factors, n_factors), dtype=float)
    np.fill_diagonal(avg_corr, 1.0)
    valid_corr_counts: list[int] = []
    for i in range(n_factors):
        for j in range(i + 1, n_factors):
            count = int(corr_count[i, j])
            if count >= MIN_PAIR_DAYS:
                avg = float(corr_sum[i, j] / count)
                avg_corr[i, j] = avg_corr[j, i] = avg
                valid_corr_counts.append(count)
    cluster_count, labels = effective_factor_count(avg_corr)
    pr = participation_ratio(avg_corr)
    clusters: list[dict[str, Any]] = []
    for label in sorted(set(labels)):
        members = [FEATURE_KEYS[i] for i, x in enumerate(labels) if x == label]
        clusters.append({"cluster": int(label), "size": len(members), "members": members})

    # 平均 Jaccard 的 top pairs
    pair_rows: list[tuple[float, str, str, int]] = []
    for i in range(n_factors):
        for j in range(i + 1, n_factors):
            count = int(pair_jac_count[i, j])
            if count >= MIN_PAIR_DAYS:
                pair_rows.append((
                    float(pair_jac_sum[i, j] / count),
                    FEATURE_KEYS[i],
                    FEATURE_KEYS[j],
                    count,
                ))
    pair_rows.sort(key=lambda row: (-row[0], row[1], row[2]))
    top_pairs = [
        {"left": left, "right": right, "mean_jaccard": value, "pair_days": count}
        for value, left, right, count in pair_rows[:10]
    ]

    # 汇总
    union_summary: dict[str, Any] = {}
    decision_by_h: dict[str, Any] = {}
    for h in HORIZONS:
        rec = union_recall_by_h[h]
        block_len = block_len_for(h)
        recall_stats = _recall_by_split(
            rec, train_days, oos_days,
            block_len=block_len, n_bootstrap=n_bootstrap,
        )
        cap = _capacity_summary(
            capacity_rows[h], train_days=train_days, oos_days=oos_days, k=k,
        )
        union_summary[str(h)] = {
            "horizon": h,
            "theta": theta_for(h),
            "block_len": block_len,
            "scanned_days": scanned_days[h],
            "capacity": cap,
            "recall_union": recall_stats,
            "union_size_on_capacity_days": _size_summary(
                union_size_by_h[h], universe_by_h[h],
            ),
        }
        oos_mean = recall_stats["oos"].get("mean")
        eligible = should_continue(oos_mean)
        decision_by_h[str(h)] = {
            "oos_recall_union_mean": oos_mean,
            "eligible_for_6f1": eligible,
        }

    eligible_horizons = [
        h for h in HORIZONS if decision_by_h[str(h)]["eligible_for_6f1"]
    ]
    action = "proceed_to_6f1" if eligible_horizons else "stop_combination_search"

    jaccard_summary = {
        "day_mean": _summary_by_split(jaccard_days, train_days, oos_days),
        "top_pairs": top_pairs,
        "pair_days_ge_min": len(pair_rows),
    }
    rank_clusters = {
        "definition": (
            "方向调整百分位向量在共同板上的 Pearson 相关；"
            f"共同板>={MIN_COMMON_BOARDS}，跨日均值，pair-days>={MIN_PAIR_DAYS}；"
            f"距离=1-|corr|，average linkage，distance_threshold={CLUSTER_DISTANCE}"
        ),
        "effective_independent_factors": cluster_count,
        "participation_ratio": pr,
        "clusters": clusters,
        "corr_matrix": avg_corr.tolist(),
        "pair_day_count_summary": {
            "min": min(valid_corr_counts) if valid_corr_counts else None,
            "median": median(valid_corr_counts) if valid_corr_counts else None,
            "max": max(valid_corr_counts) if valid_corr_counts else None,
        },
    }

    return {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "stage": "union",
            "preregistration": (
                "docs/got/archive/node2_node6/GOT_NODE2_COMBINATION_PREREGISTRATION_20261117.md"
            ),
            "train_window": f"{train_window[0]}~{train_window[1]}",
            "oos_window": f"{oos_window[0]}~{oos_window[1]}",
            "horizons": list(HORIZONS),
            "theta": {str(h): theta_for(h) for h in HORIZONS},
            "k": k,
            "n_bootstrap": n_bootstrap,
            "seed": SEED,
            "block_len": {str(h): block_len_for(h) for h in HORIZONS},
            "train_days": len(train_days),
            "oos_days": len(oos_days),
            "combined_days": len(train_days | oos_days),
            "scanned_days": len(all_days),
            "context_days": contexts,
            "cache_boards": len(payload),
            "cache_days": len(calendar),
            "max_days": max_days,
            "factor_count": len(FEATURE_SPECS),
            "factor_keys": list(FEATURE_KEYS),
            "union_threshold": UNION_THRESHOLD,
            "min_common_boards": MIN_COMMON_BOARDS,
            "min_pair_days": MIN_PAIR_DAYS,
            "cluster_distance_threshold": CLUSTER_DISTANCE,
            "notes": [
                "U_t=52 因子 top30 并集；只是可行性上界，不是可执行短名单",
                "主读数=OOS 容量日并集召回，日等权；block 长度=N，2000 次 seed=42",
                "Stage 0 不做 BH/FDR；不挑因子、不调 K、不改方向",
                "OOS>=80% 才允许该 horizon 进入 6f.1；全不过则停止组合阶梯",
            ],
        },
        "union": union_summary,
        "jaccard": jaccard_summary,
        "rank_clusters": rank_clusters,
        "decision": {
            "threshold": UNION_THRESHOLD,
            "by_horizon": decision_by_h,
            "eligible_horizons": eligible_horizons,
            "action": action,
        },
    }


def run_block_equal(
    *,
    train_window: tuple[date, date],
    oos_window: tuple[date, date],
    k: int = K_DEFAULT,
    n_bootstrap: int = N_BOOTSTRAP_DEFAULT,
    max_days: Optional[int] = None,
) -> dict[str, Any]:
    """6f.1：五经济块等权，25 臂 BH；控制臂仅描述。"""
    payload = _load_json(OHLCV_CACHE) or {}
    if not payload:
        raise SystemExit(f"缺少缓存：{OHLCV_CACHE}")

    indices = {
        code: {d: i for i, d in enumerate(entry.get("dates") or [])}
        for code, entry in payload.items()
    }
    calendar = sorted({d for entry in payload.values() for d in (entry.get("dates") or [])})
    calendar_set = set(calendar)
    train_days = {
        datetime.strptime(p.name, "%Y%m%d").date().isoformat()
        for p in _archive_days(train_window)
        if p.name and p.name.isdigit()
    } & calendar_set
    oos_days = {
        d for d in calendar
        if oos_window[0].isoformat() <= d <= oos_window[1].isoformat()
    }
    all_days = sorted(train_days | oos_days)
    if max_days is not None:
        all_days = all_days[-max_days:]

    print("计算逐板因子序列（41 基础 + 11 残余）…", flush=True)
    base_arrays, residual_arrays = _prepare_arrays(payload)
    family_by_code = {
        code: _family_of(str(entry.get("name") or code))
        for code, entry in payload.items()
    }
    node = AggregatorNode(use_mock=True)
    caches = {h: OhlcvCache(payload, forward_days=h) for h in HORIZONS}

    arms = (*BLOCK_ARMS, *CONTROL_ARMS)
    recall_abs: dict[int, dict[str, dict[str, float]]] = {
        h: {arm: {} for arm in arms} for h in HORIZONS
    }
    top5_excess: dict[int, dict[str, dict[str, float]]] = {
        h: {arm: {} for arm in arms} for h in HORIZONS
    }
    capacity_rows: dict[int, list[tuple[str, int]]] = {h: [] for h in HORIZONS}
    scanned_days: dict[int, int] = {h: 0 for h in HORIZONS}
    block_board_counts: dict[str, list[int]] = {block: [] for block in BLOCK_ARMS}
    contexts = 0

    print(f"构建 {len(all_days)} 日五块等权读数 …", flush=True)
    for pos, iso in enumerate(all_days, 1):
        if pos % 50 == 0 or pos == len(all_days):
            print(f"  days {pos}/{len(all_days)} {iso}", flush=True)
        day = datetime.strptime(iso, "%Y-%m-%d").date()
        ctx = _day_context(
            payload, indices, iso,
            node=node,
            base_arrays=base_arrays,
            residual_arrays=residual_arrays,
            family_by_code=family_by_code,
            k=k,
            include_scores=True,
        )
        if ctx is None:
            continue
        contexts += 1
        scores = ctx.get("scores") or {}
        codes = ctx["codes"]
        blocks = block_scores(scores, codes)
        for block, values in blocks.items():
            block_board_counts[block].append(len(values))

        # 控制臂：52 因子全等权、4 因子强度
        all_scores: dict[str, float] = {}
        for code in codes:
            vals = [
                scores[key][code]
                for key in FEATURE_KEYS
                if code in scores.get(key, {})
            ]
            if vals:
                all_scores[code] = sum(vals) / len(vals)
        four_scores = {
            feature.code: float(feature.strength_score)
            for feature in ctx["features"]
        }
        tops: dict[str, list[str]] = {
            block: top_codes(values, k) for block, values in blocks.items()
        }
        tops["all_52_equal"] = top_codes(all_scores, k)
        tops["four_factor"] = top_codes(four_scores, k)
        baseline_set = ctx["baseline"]
        baseline_top5 = ctx["baseline_top5"]

        for h in HORIZONS:
            cache = caches[h]
            returns = {
                c: r for c in codes
                if (r := cache.forward_return(c, day)) is not None
            }
            if len(returns) < MIN_UNIVERSE:
                continue
            scanned_days[h] += 1
            abs_pop = {c for c, r in returns.items() if r >= theta_for(h)}
            pop = len(abs_pop)
            capacity_rows[h].append((iso, pop))
            bench = mean(returns.values())

            if capacity_ok(pop, k):
                recall_abs[h]["baseline"][iso] = (
                    len(abs_pop & baseline_set) / pop
                )
                for arm in arms:
                    if arm == "baseline":
                        continue
                    top = tops.get(arm) or []
                    if not top:
                        continue
                    recall_abs[h][arm][iso] = (
                        len(abs_pop & set(top)) / pop
                    )

            baseline_ex = _excess(baseline_top5, returns, bench)
            if baseline_ex is not None:
                top5_excess[h]["baseline"][iso] = baseline_ex
            for arm in arms:
                if arm == "baseline":
                    continue
                top5 = (tops.get(arm) or [])[:TOP_K_SELECT]
                ex = _excess(top5, returns, bench)
                if ex is not None:
                    top5_excess[h][arm][iso] = ex

    block_coverage = {}
    for block, counts in block_board_counts.items():
        block_coverage[block] = {
            "factor_count": len(BLOCKS[block]),
            "factors": list(BLOCKS[block]),
            "days": len(counts),
            "mean_boards": mean(counts) if counts else None,
            "min_boards": min(counts) if counts else None,
            "max_boards": max(counts) if counts else None,
        }

    # 统计：控制臂 + 25 个块臂
    controls: dict[str, Any] = {}
    block_results: dict[str, Any] = {}
    capacity_summary: dict[str, Any] = {}
    for h in HORIZONS:
        block_len = block_len_for(h)
        capacity_summary[str(h)] = {
            "horizon": h,
            "theta": theta_for(h),
            "block_len": block_len,
            "scanned_days": scanned_days[h],
            "capacity": _capacity_summary(
                capacity_rows[h], train_days=train_days, oos_days=oos_days, k=k,
            ),
        }
        control_cells: dict[str, Any] = {}
        baseline_recall = recall_abs[h]["baseline"]
        for arm in CONTROL_ARMS:
            control_cells[arm] = {
                "recall_abs": _recall_by_split(
                    recall_abs[h][arm], train_days, oos_days,
                    block_len=block_len, n_bootstrap=n_bootstrap,
                ),
                "top5_excess": {
                    split: _split_stats(
                        top5_excess[h][arm], split, train_days, oos_days,
                        block_len=block_len, n_bootstrap=n_bootstrap,
                    )
                    for split in ("all", "train", "oos")
                },
            }
            if arm != "baseline":
                control_cells[arm]["delta_abs_vs_baseline"] = {
                    split: _split_stats(
                        _delta(recall_abs[h][arm], baseline_recall),
                        split, train_days, oos_days,
                        block_len=block_len, n_bootstrap=n_bootstrap,
                    )
                    for split in ("all", "train", "oos")
                }
        controls[str(h)] = control_cells

        horizon_blocks: dict[str, Any] = {}
        for block in BLOCK_ARMS:
            horizon_blocks[block] = {
                "recall_abs": _recall_by_split(
                    recall_abs[h][block], train_days, oos_days,
                    block_len=block_len, n_bootstrap=n_bootstrap,
                ),
                "delta_abs_vs_baseline": {
                    split: _split_stats(
                        _delta(recall_abs[h][block], baseline_recall),
                        split, train_days, oos_days,
                        block_len=block_len, n_bootstrap=n_bootstrap,
                    )
                    for split in ("all", "train", "oos")
                },
                "top5_excess": {
                    split: _split_stats(
                        top5_excess[h][block], split, train_days, oos_days,
                        block_len=block_len, n_bootstrap=n_bootstrap,
                    )
                    for split in ("all", "train", "oos")
                },
            }
        block_results[str(h)] = horizon_blocks

    # BH：5 块 × 5 N = 25 个块臂，一次校正
    cells: list[tuple[str, int, Optional[float]]] = []
    for block in BLOCK_ARMS:
        for h in HORIZONS:
            cell = block_results[str(h)][block]
            p = cell["delta_abs_vs_baseline"]["oos"].get("p_gt0")
            cells.append((block, h, p))
    q_values = bh_fdr([p for _, _, p in cells])
    passed: list[str] = []
    gate_by_horizon: dict[str, list[str]] = {str(h): [] for h in HORIZONS}
    for (block, h, _p), q in zip(cells, q_values):
        cell = block_results[str(h)][block]
        delta = cell["delta_abs_vs_baseline"]["oos"]
        excess = cell["top5_excess"]["oos"]
        delta_lo = (delta.get("ci95") or [None, None])[0]
        excess_hi = (excess.get("ci95") or [None, None])[1]
        hit = passes_block_gate(q, delta_lo)
        cell["gate"] = {
            "q_oos": q,
            "delta_ci_low": delta_lo,
            "pass": hit,
            "top5_excess_ci_high": excess_hi,
        }
        if hit:
            passed.append(f"{block}:N{h}")
            gate_by_horizon[str(h)].append(block)

    action = "proceed_to_6f2" if passed else "stop_6f1"
    return {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "stage": "block-equal",
            "preregistration": (
                "docs/got/archive/node2_node6/GOT_NODE2_COMBINATION_BLOCK_EQUAL_PREREGISTRATION_20261117.md"
            ),
            "train_window": f"{train_window[0]}~{train_window[1]}",
            "oos_window": f"{oos_window[0]}~{oos_window[1]}",
            "horizons": list(HORIZONS),
            "theta": {str(h): theta_for(h) for h in HORIZONS},
            "k": k,
            "top_k_select": TOP_K_SELECT,
            "n_bootstrap": n_bootstrap,
            "seed": SEED,
            "block_len": {str(h): block_len_for(h) for h in HORIZONS},
            "train_days": len(train_days),
            "oos_days": len(oos_days),
            "combined_days": len(train_days | oos_days),
            "scanned_days": len(all_days),
            "context_days": contexts,
            "cache_boards": len(payload),
            "cache_days": len(calendar),
            "max_days": max_days,
            "factor_count": len(FEATURE_SPECS),
            "block_factor_count": len(BLOCK_FACTOR_KEYS),
            "dropped_exact_duplicate": DROPPED_EXACT_DUPLICATE,
            "blocks": {block: list(keys) for block, keys in BLOCKS.items()},
            "block_arms": list(BLOCK_ARMS),
            "control_arms": list(CONTROL_ARMS),
            "block_gate_q": BLOCK_GATE_Q,
            "notes": [
                "块分数=方向调整百分位的块内可用因子等权；缺失不填补",
                "块臂排除 b_rrg_ratio_20（与 e_market_rs_20 top30 完全相同）；52 等权控制保留两者",
                "主家族=5 块×5 N=25；控制臂不进 BH",
                "闸门=q<0.10 且 OOS 召回配对差 CI 下界>0 且 OOS top5 超额 CI 上界>=0",
            ],
        },
        "block_coverage": block_coverage,
        "capacity": capacity_summary,
        "controls": controls,
        "block_results": block_results,
        "gate": {
            "family_size": len(cells),
            "passed": passed,
            "passed_count": len(passed),
            "by_horizon": gate_by_horizon,
            "cells": {
                f"{block}:N{h}": {
                    "p_oos": p,
                    "q_oos": q,
                    "pass": block_results[str(h)][block]["gate"]["pass"],
                }
                for (block, h, p), q in zip(cells, q_values)
            },
        },
        "decision": {
            "action": action,
            "passed_arms": passed,
            "note": (
                "6f.1 只放行 6f.2 约束权重；不是转正/生产接线"
                if passed else
                "无块臂过闸；停止 6f.2，结论限定为五块等权无可提取召回增益"
            ),
        },
    }


def _fmt(value: Optional[float], pct: bool = True) -> str:
    if value is None:
        return "NA"
    return f"{value:.2%}" if pct else f"{value:.4f}"


def _print_report(report: dict[str, Any]) -> None:
    meta = report["meta"]
    print("\n" + "=" * 78)
    print("Node 2 combination Stage 0: union upper bound")
    print(f"生成：{meta['generated_at']}  K={meta['k']}  因子={meta['factor_count']}")
    print(f"train={meta['train_window']} ({meta['train_days']}d)  "
          f"OOS={meta['oos_window']} ({meta['oos_days']}d)")
    print("=" * 78)
    for h in HORIZONS:
        cell = report["union"][str(h)]
        cap = cell["capacity"]
        rec = cell["recall_union"]["oos"]
        size = cell["union_size_on_capacity_days"]
        decision = report["decision"]["by_horizon"][str(h)]
        print(f"\nN={h}  θ={cell['theta']:.2%}  block={cell['block_len']}")
        print(f"  abs 容量日: {cap['capacity_days']} / 扫描 {cell['scanned_days']}  "
              f"零pop={cap['zero_days']} 溢出={cap['overflow_days']}  "
              f"OOS容量={cap['oos_capacity_days']}")
        print(f"  OOS 并集召回={_fmt(rec['mean'])} "
              f"CI={_fmt(rec['ci95'][0])}..{_fmt(rec['ci95'][1])}  "
              f"并集中位={_fmt(size['median'], pct=False)} "
              f"最大={_fmt(size['max'], pct=False)}  "
              f"平均占宇宙={_fmt(size['mean_universe_share'])}")
        print(f"  进入 6f.1: {'YES' if decision['eligible_for_6f1'] else 'NO'}")
    jac = report["jaccard"]["day_mean"]["oos"]
    print(f"\nOOS top30 日 Jaccard 均值={_fmt(jac['mean'])} "
          f"中位={_fmt(jac['median'])}")
    rc = report["rank_clusters"]
    print(f"rank 聚类: 有效独立因子={rc['effective_independent_factors']} / "
          f"{meta['factor_count']}  participation_ratio={_fmt(rc['participation_ratio'], pct=False)}")
    print(f"\nStage 0 决策: {report['decision']['action']}  "
          f"eligible={report['decision']['eligible_horizons'] or '无'}")


def _print_block_report(report: dict[str, Any]) -> None:
    meta = report["meta"]
    print("\n" + "=" * 78)
    print("Node 2 combination Stage 6f.1: five-block equal weight")
    print(f"生成：{meta['generated_at']}  K={meta['k']}  "
          f"因子={meta['block_factor_count']}/{meta['factor_count']}  "
          f"块臂={len(meta['block_arms'])}")
    print(f"train={meta['train_window']} ({meta['train_days']}d)  "
          f"OOS={meta['oos_window']} ({meta['oos_days']}d)")
    print("=" * 78)
    for h in HORIZONS:
        hkey = str(h)
        cap = report["capacity"][hkey]["capacity"]
        print(f"\nN={h}  θ={meta['theta'][hkey]:.2%}  "
              f"block={meta['block_len'][hkey]}  "
              f"容量日={cap['capacity_days']}  OOS={cap['oos_capacity_days']}")
        for arm in CONTROL_ARMS:
            ctrl = report["controls"][hkey][arm]["recall_abs"]["oos"]
            ex = report["controls"][hkey][arm]["top5_excess"]["oos"]
            print(f"  control {arm:12s} recall={_fmt(ctrl['mean'])} "
                  f"CI={_fmt(ctrl['ci95'][0])}..{_fmt(ctrl['ci95'][1])} "
                  f"top5={_fmt(ex['mean'])}")
        rows = []
        for block in BLOCK_ARMS:
            cell = report["block_results"][hkey][block]
            delta = cell["delta_abs_vs_baseline"]["oos"]
            ex = cell["top5_excess"]["oos"]
            rows.append((
                delta.get("mean"), block, delta.get("ci95"), ex.get("mean"),
                ex.get("ci95"), cell.get("gate") or {},
            ))
        rows.sort(key=lambda row: (-(row[0] if row[0] is not None else -9), row[1]))
        for mean_d, block, ci, ex_mean, ex_ci, gate in rows[:5]:
            print(f"  {block:18s} Δ={_fmt(mean_d):>8s} "
                  f"CI={_fmt(ci[0])}..{_fmt(ci[1])} "
                  f"top5={_fmt(ex_mean)} q={gate.get('q_oos')} "
                  f"pass={'Y' if gate.get('pass') else 'n'}")
        passed = report["gate"]["by_horizon"][hkey]
        print(f"  过闸: {passed or '无'}")
    print(f"\n块覆盖：")
    for block, cov in report["block_coverage"].items():
        print(f"  {block:18s} factors={cov['factor_count']:2d} "
              f"boards mean={_fmt(cov['mean_boards'], pct=False)} "
              f"min={cov['min_boards']} max={cov['max_boards']}")
    print(f"\n6f.1 决策: {report['decision']['action']}  "
          f"passed={report['decision']['passed_arms'] or '无'}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage",
        default="union",
        choices=("union", "block-equal"),
        help="union=Stage 0 并集上界；block-equal=6f.1 五块等权",
    )
    parser.add_argument(
        "--json",
        default=None,
        help="读数输出路径（缺省按 stage 选择）",
    )
    parser.add_argument("--train-window", default=TRAIN_DEFAULT)
    parser.add_argument("--oos-window", default=OOS_DEFAULT)
    parser.add_argument("--max-days", type=int, default=None)
    parser.add_argument(
        "--n-bootstrap",
        type=int,
        default=N_BOOTSTRAP_DEFAULT,
        help="block bootstrap 次数（预注册默认 2000）",
    )
    args = parser.parse_args(argv)
    if args.stage == "union":
        report = run(
            train_window=_parse_window(args.train_window),
            oos_window=_parse_window(args.oos_window),
            n_bootstrap=args.n_bootstrap,
            max_days=args.max_days,
        )
        default_json = "data/_replay/node2_combination_union.json"
        printer = _print_report
    else:
        report = run_block_equal(
            train_window=_parse_window(args.train_window),
            oos_window=_parse_window(args.oos_window),
            n_bootstrap=args.n_bootstrap,
            max_days=args.max_days,
        )
        default_json = "data/_replay/node2_combination_block_equal.json"
        printer = _print_block_report
    out_path = Path(args.json or default_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    printer(report)
    print(f"\n读数已写入：{out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
