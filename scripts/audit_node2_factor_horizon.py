#!/usr/bin/env python
# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Node 2 factor × horizon 联合探针：52 因子 × N∈{5,10,15,20,40}。

预注册（先于运行冻结）：
`docs/got/archive/node2_node6/GOT_NODE2_FACTOR_HORIZON_PREREGISTRATION_20261117.md`

关键约束：
- 只读离线，不写生产；只消费 `board_ohlcv_cache`（OHLCV + 逐日涨跌家数 + 家族映射）；
- 52 个因子复用 `audit_node2_factor_ceiling` 的 41 个与 `audit_node2_b_residual`
  的 11 个；方向/公式不重定义；
- 每个 `(factor,N)` 独立排序（原始值 → 截面百分位 → top30），零拟合；
- 主标签 `abs_N`：T+1 open→T+N close 收益 >= θ_N，θ_N=8%×sqrt(N/5)；
- 次标签 `quiet_N`：abs_N 且 T+1..T+N 无单日 >=4%（只作诊断，不进 BH/FDR）；
- 主闸门：OOS 配对差 block CI95 下界>0 + OOS top5 超额 CI95 下界>0 +
  `(factor,N)` 联合 260 假设 BH-FDR q<0.10；
- 块长=N；缺失值不填补；因子只用 <=t 数据。

用法：
    python scripts/audit_node2_factor_horizon.py \
        --json data/_replay/node2_factor_horizon.json
    python scripts/audit_node2_factor_horizon.py --max-days 5   # 冒烟
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from statistics import mean, median
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import bh_fdr, block_bootstrap_stats  # noqa: E402
from src.got.nodes.aggregator import PRE_RANK_K, AggregatorNode  # noqa: E402

from scripts.audit_node2_b_residual import (  # noqa: E402
    RESIDUAL_KEYS,
    RESIDUAL_SPECS,
    _daily_value,
    compute_board_residual,
)
from scripts.audit_node2_factor_ceiling import (  # noqa: E402
    BURST_THRESHOLD,
    FACTOR_KEYS,
    FACTOR_SPECS,
    MIN_FAMILY_MEMBERS,
    _adjusted_pct,
    _family_of,
    _has_burst,
    _midrank_pct,
    _top_codes,
    compute_board_factors,
)
from scripts.backtest_node2_v2 import (  # noqa: E402
    OhlcvCache,
    _archive_days,
    _load_json,
    _parse_window,
)
from scripts.backtest_node2_v2_universe import OHLCV_CACHE  # noqa: E402
from scripts.phase5_extended_audit import _features_at  # noqa: E402

TRAIN_DEFAULT = "2026-08-01~2026-11-14"
OOS_DEFAULT = "2024-06-18~2026-07-31"
HORIZONS: tuple[int, ...] = (5, 10, 15, 20, 40)
THETA_BASE = 0.08
THETA_BASE_HORIZON = 5
K_DEFAULT = PRE_RANK_K
TOP_K_SELECT = 5
MIN_UNIVERSE = 20
N_BOOTSTRAP_DEFAULT = 2000
SEED = 42

FEATURE_SPECS = tuple(FACTOR_SPECS) + tuple(RESIDUAL_SPECS)
FEATURE_KEYS = tuple(spec.key for spec in FEATURE_SPECS)
FEATURE_INDEX = {key: i for i, key in enumerate(FEATURE_KEYS)}
E_KEYS = tuple(key for key in FACTOR_KEYS if key.startswith("e_"))
assert len(FACTOR_KEYS) == 41
assert len(RESIDUAL_KEYS) == 11
assert len(FEATURE_KEYS) == 52
assert len(set(FEATURE_KEYS)) == 52
assert not set(FACTOR_KEYS) & set(RESIDUAL_KEYS)


def theta_for(horizon: int) -> float:
    """冻结的 θ_N = 8% × sqrt(N/5)，保留 4 位小数。"""
    return round(THETA_BASE * math.sqrt(horizon / THETA_BASE_HORIZON), 4)


def block_len_for(horizon: int) -> int:
    """持有期自相关：块长=N。"""
    return int(horizon)


def gate_family() -> tuple[tuple[int, str], ...]:
    """BH 主家族的冻结顺序：先 horizon 后因子。"""
    return tuple((h, spec.key) for h in HORIZONS for spec in FEATURE_SPECS)


def capacity_ok(population: int, k: int = K_DEFAULT) -> bool:
    """容量充足日：1 ≤ pop ≤ K；0 与溢出日都不进召回。"""
    return 1 <= int(population) <= int(k)


# ── 基础统计 ────────────────────────────────────────────────────────────

def _stats(
    by_date: dict[str, float],
    *,
    block_len: int,
    n_bootstrap: int = N_BOOTSTRAP_DEFAULT,
) -> dict[str, Any]:
    if not by_date:
        return {
            "mean": None,
            "ci95": [None, None],
            "p_gt0": None,
            "p_lt0": None,
            "n_days": 0,
            "n_blocks": 0,
            "effective_days": 0.0,
            "block_len": int(block_len),
        }
    block = block_bootstrap_stats(
        {d: [v] for d, v in by_date.items()},
        block_len=block_len,
        n_bootstrap=n_bootstrap,
        seed=SEED,
    )
    return {
        "mean": block["mean"],
        "ci95": block["ci95"],
        "p_gt0": block["p_gt0"],
        "p_lt0": block["p_lt0"],
        "n_days": block["n_days"],
        "n_blocks": block["n_blocks"],
        "effective_days": block["effective_days"],
        "block_len": block["block_len"],
    }


def _subset(
    by_date: dict[str, Any],
    split: str,
    train_days: set[str],
    oos_days: set[str],
) -> dict[str, Any]:
    keep = train_days | oos_days if split == "all" else (
        train_days if split == "train" else oos_days
    )
    return {d: v for d, v in by_date.items() if d in keep}


def _split_stats(
    by_date: dict[str, float],
    split: str,
    train_days: set[str],
    oos_days: set[str],
    *,
    block_len: int,
    n_bootstrap: int = N_BOOTSTRAP_DEFAULT,
) -> dict[str, Any]:
    return _stats(
        _subset(by_date, split, train_days, oos_days),
        block_len=block_len,
        n_bootstrap=n_bootstrap,
    )


def _delta(
    left: dict[str, float],
    right: dict[str, float],
) -> dict[str, float]:
    return {
        d: left[d] - right[d]
        for d in left
        if d in right
    }


def _excess(
    codes: list[str],
    returns: dict[str, float],
    bench: float,
) -> Optional[float]:
    vals = [returns[c] for c in codes if c in returns]
    if not vals:
        return None
    return mean(vals) - bench


# ── 数据准备 ────────────────────────────────────────────────────────────

def _prepare_arrays(
    payload: dict[str, dict],
) -> tuple[dict[str, dict[str, np.ndarray]], dict[str, dict[str, np.ndarray]]]:
    """逐板计算 41 个基础因子 + 11 个残余因子序列。"""
    base_arrays: dict[str, dict[str, np.ndarray]] = {}
    residual_arrays: dict[str, dict[str, np.ndarray]] = {}
    for pos, (code, entry) in enumerate(payload.items(), 1):
        base = compute_board_factors(entry)
        base_arrays[code] = base
        residual_arrays[code] = compute_board_residual(entry, base)
        if pos % 50 == 0 or pos == len(payload):
            print(f"  boards {pos}/{len(payload)}", flush=True)
    return base_arrays, residual_arrays


def _family_raw_at(
    payload: dict[str, dict],
    indices: dict[str, dict[str, int]],
    iso: str,
    codes: list[str],
    family_by_code: dict[str, str],
) -> dict[str, dict[str, float]]:
    """当日 E 族截面源值（只用 <=t 数据；同族<3 不计算）。"""
    out: dict[str, dict[str, float]] = {key: {} for key in E_KEYS}
    mom5: dict[str, float] = {}
    mom20: dict[str, float] = {}
    ur: dict[str, float] = {}
    ur5: dict[str, float] = {}
    for code in codes:
        j = indices[code].get(iso)
        if j is None:
            continue
        entry = payload[code]
        close = entry.get("close") or []
        up = entry.get("up_count") or []
        down = entry.get("down_count") or []
        try:
            if j >= 5 and close[j] and close[j - 5]:
                mom5[code] = float(close[j]) / float(close[j - 5]) - 1.0
            if j >= 20 and close[j] and close[j - 20]:
                mom20[code] = float(close[j]) / float(close[j - 20]) - 1.0
            if j >= 5:
                u_t, d_t = float(up[j]), float(down[j])
                u_p, d_p = float(up[j - 5]), float(down[j - 5])
                tot_t, tot_p = u_t + d_t, u_p + d_p
                if tot_t > 0 and tot_p > 0:
                    ur[code] = u_t / tot_t
                    ur5[code] = (u_t / tot_t) - (u_p / tot_p)
        except (IndexError, TypeError, ValueError, ZeroDivisionError):
            continue

    by_family: dict[str, list[str]] = {}
    for code in codes:
        fam = family_by_code.get(code, "其他")
        if fam != "其他":
            by_family.setdefault(fam, []).append(code)
    for members in by_family.values():
        if len(members) < MIN_FAMILY_MEMBERS:
            continue
        m20 = {c: mom20[c] for c in members if c in mom20}
        m5 = {c: mom5[c] for c in members if c in mom5}
        ub = {c: ur[c] for c in members if c in ur}
        u5 = {c: ur5[c] for c in members if c in ur5}
        if m20:
            avg = mean(m20.values())
            for c, v in m20.items():
                out["e_family_rs_20"][c] = v - avg
        if m5:
            avg = mean(m5.values())
            for c, v in m5.items():
                out["e_family_resid_mom_5"][c] = v - avg
        if ub:
            avg = mean(ub.values())
            for c, v in ub.items():
                out["e_family_breadth"][c] = v - avg
        if u5:
            avg = mean(u5.values())
            for c, v in u5.items():
                out["e_family_breadth_mom_5"][c] = v - avg
        if m5:
            top = max(m5.values())
            for c, v in m5.items():
                out["e_family_lead_5"][c] = v - top
    if mom20:
        avg = mean(mom20.values())
        for c, v in mom20.items():
            out["e_market_rs_20"][c] = v - avg
    return out


def _day_context(
    payload: dict[str, dict],
    indices: dict[str, dict[str, int]],
    iso: str,
    *,
    node: AggregatorNode,
    base_arrays: dict[str, dict[str, np.ndarray]],
    residual_arrays: dict[str, dict[str, np.ndarray]],
    family_by_code: dict[str, str],
    k: int,
    include_scores: bool = False,
) -> Optional[dict[str, Any]]:
    """当日截面：因子原始值、topK/top5、基线短名单。

    ``include_scores=True`` 时额外返回每个因子的方向调整后截面百分位，
    供组合阶梯 Stage 0 的因子 rank 相关聚类使用；默认不返回，避免历史
    全样本上下文驻留 52×N 分数矩阵。
    """
    features, ranked_by_code, _ = _features_at(payload, indices, iso, gate=False)
    if not features:
        return None
    codes = [f.code for f in features]
    family_raw = _family_raw_at(payload, indices, iso, codes, family_by_code)
    tops: dict[str, list[str]] = {}
    top_sets: dict[str, set[str]] = {}
    top5: dict[str, list[str]] = {}
    coverage: dict[str, int] = {}
    scores: dict[str, dict[str, float]] = {}
    for spec in FEATURE_SPECS:
        raw: dict[str, float] = {}
        for code in codes:
            j = indices[code].get(iso)
            if j is None:
                continue
            value: Optional[float]
            if spec.key in RESIDUAL_KEYS:
                value = _daily_value(
                    spec.key,
                    residual_arrays[code],
                    j,
                    ranked_by_code.get(code) or {},
                )
            elif spec.key.startswith("e_"):
                value = family_raw.get(spec.key, {}).get(code)
            else:
                arr = base_arrays[code].get(spec.key)
                value = float(arr[j]) if arr is not None and j < len(arr) else None
            if value is not None and np.isfinite(float(value)):
                raw[code] = float(value)
        coverage[spec.key] = len(raw)
        if not raw:
            continue
        adjusted = _adjusted_pct(raw, spec.direction)
        if include_scores:
            scores[spec.key] = adjusted
        top = _top_codes(adjusted, k)
        tops[spec.key] = top
        top_sets[spec.key] = set(top)
        top5[spec.key] = top[:TOP_K_SELECT]
    baseline = [f.code for f in node._pre_rank_features(features)]
    out: dict[str, Any] = {
        "iso": iso,
        "features": features,
        "codes": codes,
        "tops": tops,
        "top_sets": top_sets,
        "top5": top5,
        "baseline": set(baseline),
        "baseline_top5": baseline[:TOP_K_SELECT],
        "coverage": coverage,
    }
    if include_scores:
        out["scores"] = scores
    return out


def _capacity_summary(
    rows: list[tuple[str, int]],
    *,
    train_days: set[str],
    oos_days: set[str],
    k: int,
) -> dict[str, Any]:
    pops = [p for _, p in rows]
    if not pops:
        return {
            "days": 0, "capacity_days": 0, "zero_days": 0, "overflow_days": 0,
            "train_capacity_days": 0, "oos_capacity_days": 0,
            "median_pop": None, "max_pop": None,
            "mean_upper_bound": None,
        }
    positive = [p for p in pops if p > 0]
    upper = mean([min(k, p) / p for p in positive]) if positive else None
    return {
        "days": len(pops),
        "capacity_days": sum(1 for p in pops if capacity_ok(p, k)),
        "zero_days": sum(1 for p in pops if p == 0),
        "overflow_days": sum(1 for p in pops if p > k),
        "train_capacity_days": sum(
            1 for iso, p in rows
            if iso in train_days and capacity_ok(p, k)
        ),
        "oos_capacity_days": sum(
            1 for iso, p in rows
            if iso in oos_days and capacity_ok(p, k)
        ),
        "median_pop": median(pops),
        "max_pop": max(pops),
        "mean_upper_bound": upper,
    }


# ── 主流程 ──────────────────────────────────────────────────────────────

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
    calendar = sorted({
        d for entry in payload.values() for d in (entry.get("dates") or [])
    })
    indices = {
        code: {d: i for i, d in enumerate(entry.get("dates") or [])}
        for code, entry in payload.items()
    }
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

    print(f"构建 {len(all_days)} 日截面上下文 …", flush=True)
    contexts: list[dict[str, Any]] = []
    for pos, iso in enumerate(all_days, 1):
        if pos % 50 == 0 or pos == len(all_days):
            print(f"  days {pos}/{len(all_days)} {iso}", flush=True)
        ctx = _day_context(
            payload, indices, iso,
            node=node,
            base_arrays=base_arrays,
            residual_arrays=residual_arrays,
            family_by_code=family_by_code,
            k=k,
        )
        if ctx is not None:
            contexts.append(ctx)

    results_by_horizon: dict[str, dict[str, Any]] = {}
    for h in HORIZONS:
        print(f"扫描 N={h}（θ={theta_for(h):.2%}, block={block_len_for(h)}）…",
              flush=True)
        cache = OhlcvCache(payload, forward_days=h)
        factor_recall_abs: dict[str, dict[str, float]] = {
            key: {} for key in FEATURE_KEYS
        }
        factor_recall_quiet: dict[str, dict[str, float]] = {
            key: {} for key in FEATURE_KEYS
        }
        factor_excess: dict[str, dict[str, float]] = {
            key: {} for key in FEATURE_KEYS
        }
        baseline_recall_abs: dict[str, float] = {}
        baseline_recall_quiet: dict[str, float] = {}
        baseline_excess: dict[str, float] = {}
        capacity_abs: list[tuple[str, int]] = []
        capacity_quiet: list[tuple[str, int]] = []
        scanned = 0

        for ctx in contexts:
            iso = ctx["iso"]
            day = datetime.strptime(iso, "%Y-%m-%d").date()
            returns = {
                c: r for c in ctx["codes"]
                if (r := cache.forward_return(c, day)) is not None
            }
            if len(returns) < MIN_UNIVERSE:
                continue
            scanned += 1
            bench = mean(returns.values())
            theta = theta_for(h)
            abs_pop = {c for c, r in returns.items() if r >= theta}
            quiet_pop = {
                c for c in abs_pop
                if not _has_burst(payload[c], indices[c][iso], h, BURST_THRESHOLD)
            }
            pop_abs = len(abs_pop)
            pop_quiet = len(quiet_pop)
            capacity_abs.append((iso, pop_abs))
            capacity_quiet.append((iso, pop_quiet))

            if capacity_ok(pop_abs, k):
                baseline_recall_abs[iso] = (
                    len(abs_pop & ctx["baseline"]) / pop_abs
                )
                if ctx["baseline_top5"]:
                    val = _excess(ctx["baseline_top5"], returns, bench)
                    if val is not None:
                        baseline_excess[iso] = val
            if capacity_ok(pop_quiet, k):
                baseline_recall_quiet[iso] = (
                    len(quiet_pop & ctx["baseline"]) / pop_quiet
                )

            for key in FEATURE_KEYS:
                top = ctx["tops"].get(key)
                top5 = ctx["top5"].get(key)
                if top is None:
                    continue
                top_set = ctx["top_sets"][key]
                if capacity_ok(pop_abs, k):
                    factor_recall_abs[key][iso] = (
                        len(abs_pop & top_set) / pop_abs
                    )
                if capacity_ok(pop_quiet, k):
                    factor_recall_quiet[key][iso] = (
                        len(quiet_pop & top_set) / pop_quiet
                    )
                if top5:
                    val = _excess(top5, returns, bench)
                    if val is not None:
                        factor_excess[key][iso] = val

        block_len = block_len_for(h)
        baseline = {
            "abs": {
                split: _split_stats(
                    baseline_recall_abs, split, train_days, oos_days,
                    block_len=block_len, n_bootstrap=n_bootstrap,
                )
                for split in ("all", "train", "oos")
            },
            "quiet": {
                split: _split_stats(
                    baseline_recall_quiet, split, train_days, oos_days,
                    block_len=block_len, n_bootstrap=n_bootstrap,
                )
                for split in ("all", "train", "oos")
            },
            "top5_excess": {
                split: _split_stats(
                    baseline_excess, split, train_days, oos_days,
                    block_len=block_len, n_bootstrap=n_bootstrap,
                )
                for split in ("all", "train", "oos")
            },
        }

        results: dict[str, Any] = {}
        for spec in FEATURE_SPECS:
            key = spec.key
            rec_abs = {
                split: _split_stats(
                    factor_recall_abs[key], split, train_days, oos_days,
                    block_len=block_len, n_bootstrap=n_bootstrap,
                )
                for split in ("all", "train", "oos")
            }
            rec_quiet = {
                split: _split_stats(
                    factor_recall_quiet[key], split, train_days, oos_days,
                    block_len=block_len, n_bootstrap=n_bootstrap,
                )
                for split in ("all", "train", "oos")
            }
            delta_abs = {
                split: _split_stats(
                    _delta(factor_recall_abs[key], baseline_recall_abs),
                    split, train_days, oos_days,
                    block_len=block_len, n_bootstrap=n_bootstrap,
                )
                for split in ("all", "train", "oos")
            }
            delta_quiet = {
                split: _split_stats(
                    _delta(factor_recall_quiet[key], baseline_recall_quiet),
                    split, train_days, oos_days,
                    block_len=block_len, n_bootstrap=n_bootstrap,
                )
                for split in ("all", "train", "oos")
            }
            excess = {
                split: _split_stats(
                    factor_excess[key], split, train_days, oos_days,
                    block_len=block_len, n_bootstrap=n_bootstrap,
                )
                for split in ("all", "train", "oos")
            }
            coverage = {
                split: (
                    mean([
                        ctx["coverage"].get(key, 0)
                        for ctx in contexts
                        if ctx["iso"] in (
                            train_days | oos_days if split == "all"
                            else train_days if split == "train" else oos_days
                        )
                    ]) if any(
                        ctx["iso"] in (
                            train_days | oos_days if split == "all"
                            else train_days if split == "train" else oos_days
                        )
                        for ctx in contexts
                    ) else None
                )
                for split in ("all", "train", "oos")
            }
            results[key] = {
                "key": key,
                "family": spec.family,
                "direction": spec.direction,
                "formula": spec.formula,
                "splits": {
                    split: {
                        "recall_abs": rec_abs[split],
                        "delta_abs_vs_baseline": delta_abs[split],
                        "recall_quiet": rec_quiet[split],
                        "delta_quiet_vs_baseline": delta_quiet[split],
                        "top5_excess": excess[split],
                        "coverage_mean": coverage[split],
                    }
                    for split in ("all", "train", "oos")
                },
            }

        results_by_horizon[str(h)] = {
            "horizon": h,
            "theta": theta_for(h),
            "block_len": block_len,
            "scanned_days": scanned,
            "capacity": {
                "abs": _capacity_summary(
                    capacity_abs, train_days=train_days,
                    oos_days=oos_days, k=k,
                ),
                "quiet": _capacity_summary(
                    capacity_quiet, train_days=train_days,
                    oos_days=oos_days, k=k,
                ),
            },
            "baseline": baseline,
            "factors": results,
        }

    # 联合 BH：52 × 5 = 260 个 (factor,N) 假设，一次校正。
    family = gate_family()
    p_values: list[Optional[float]] = []
    cells: list[dict[str, Any]] = []
    for h, key in family:
        cell = results_by_horizon[str(h)]["factors"][key]
        cells.append(cell)
        p_values.append(
            cell["splits"]["oos"]["delta_abs_vs_baseline"].get("p_gt0")
        )
    q_values = bh_fdr(p_values)
    passed: list[str] = []
    for (h, key), q, cell in zip(family, q_values, cells):
        oos_delta = cell["splits"]["oos"]["delta_abs_vs_baseline"]
        oos_excess = cell["splits"]["oos"]["top5_excess"]
        delta_lo = (oos_delta.get("ci95") or [None, None])[0]
        excess_lo = (oos_excess.get("ci95") or [None, None])[0]
        hit = bool(
            q is not None and q < 0.10
            and delta_lo is not None and delta_lo > 0
            and excess_lo is not None and excess_lo > 0
        )
        cell["gate"] = {
            "q_oos": q,
            "delta_ci_low": delta_lo,
            "excess_ci_low": excess_lo,
            "pass": hit,
        }
        if hit:
            passed.append(f"N{h}:{key}")

    gate_by_horizon = {
        str(h): [
            key for key in FEATURE_KEYS
            if results_by_horizon[str(h)]["factors"][key]["gate"]["pass"]
        ]
        for h in HORIZONS
    }
    return {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": (
                "docs/got/archive/node2_node6/GOT_NODE2_FACTOR_HORIZON_PREREGISTRATION_20261117.md"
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
            "context_days": len(contexts),
            "cache_boards": len(payload),
            "cache_days": len(calendar),
            "max_days": max_days,
            "factor_count": len(FEATURE_SPECS),
            "hypotheses": len(family),
            "factors": [asdict(spec) for spec in FEATURE_SPECS],
            "notes": [
                "主标签 abs_N：T+1 open→T+N close >= θ_N；次标签 quiet_N 仅诊断",
                "θ_N=8%×sqrt(N/5)；K=30；缺失不填补",
                "主闸门=OOS 召回配对差 CI 下界>0 + OOS top5 超额 CI 下界>0 + 联合 BH q<0.10",
                "块长=N；BH 家族=52 因子×5 horizon=260，一次校正",
                "E 族家族映射=FAMILY_KEYWORDS 首命中；同族<3 不计算",
                "不新增隔夜/日内、跨板 lead-lag 附带族；需独立预注册",
            ],
        },
        "baseline": {
            str(h): results_by_horizon[str(h)]["baseline"] for h in HORIZONS
        },
        "capacity": {
            str(h): results_by_horizon[str(h)]["capacity"] for h in HORIZONS
        },
        "horizons": results_by_horizon,
        "gate_summary": {
            "tested": len(family),
            "passed": passed,
            "passed_count": len(passed),
            "by_horizon": gate_by_horizon,
            "oos_pvalues": {
                f"N{h}:{key}": p for (h, key), p in zip(family, p_values)
            },
            "oos_qvalues": {
                f"N{h}:{key}": q for (h, key), q in zip(family, q_values)
            },
        },
    }


def _fmt(value: Optional[float], pct: bool = True) -> str:
    if value is None:
        return "NA"
    return f"{value:.2%}" if pct else f"{value:.4f}"


def _print_report(report: dict[str, Any]) -> None:
    meta = report["meta"]
    print("\n" + "=" * 76)
    print("Node 2 factor × horizon 联合探针")
    print(f"生成：{meta['generated_at']}  K={meta['k']}  "
          f"因子={meta['factor_count']}  假设={meta['hypotheses']}")
    print(f"train={meta['train_window']} ({meta['train_days']}d)  "
          f"OOS={meta['oos_window']} ({meta['oos_days']}d)")
    print("=" * 76)
    for h in HORIZONS:
        cell = report["horizons"][str(h)]
        cap = cell["capacity"]["abs"]
        base = report["baseline"][str(h)]["abs"]["oos"]
        print(f"\nN={h}  θ={cell['theta']:.2%}  block={cell['block_len']}")
        print(f"  abs 容量日: {cap['capacity_days']} / 扫描 {cell['scanned_days']}  "
              f"零pop={cap['zero_days']} 溢出={cap['overflow_days']}  "
              f"中位pop={cap['median_pop']}  OOS容量={cap['oos_capacity_days']}")
        print(f"  基线 OOS 召回={_fmt(base['mean'])} "
              f"CI={_fmt(base['ci95'][0])}..{_fmt(base['ci95'][1])}")
        rows = []
        for key in FEATURE_KEYS:
            f = cell["factors"][key]
            delta = f["splits"]["oos"]["delta_abs_vs_baseline"]
            excess = f["splits"]["oos"]["top5_excess"]
            rows.append((
                delta.get("mean"), key, delta.get("ci95"),
                excess.get("mean"), f["gate"]["q_oos"],
            ))
        rows.sort(key=lambda row: (-(row[0] if row[0] is not None else -9), row[1]))
        for row in rows[:5]:
            mean_d, key, ci, ex, q = row
            print(f"    {key:34s} Δ={_fmt(mean_d):>8s} "
                  f"CI={_fmt(ci[0])}..{_fmt(ci[1])} "
                  f"ex={_fmt(ex)} q={q}")
        print(f"  过闸: {report['gate_summary']['by_horizon'][str(h)] or '无'}")
    print("\n联合过闸合计：", report["gate_summary"]["passed_count"],
          report["gate_summary"]["passed"] or "无")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json",
        default="data/_replay/node2_factor_horizon.json",
        help="读数输出路径",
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
    report = run(
        train_window=_parse_window(args.train_window),
        oos_window=_parse_window(args.oos_window),
        n_bootstrap=args.n_bootstrap,
        max_days=args.max_days,
    )
    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    _print_report(report)
    print(f"\n读数已写入：{out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
