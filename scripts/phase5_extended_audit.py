#!/usr/bin/env python
# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Phase 5：扩史样本 + 块 bootstrap + BH-FDR 的因子/臂复核（离线，不写生产）。

窗口（预注册见 `docs/got/archive/node2_node6/GOT_NODE2_PHASE5_PREREGISTRATION_20261116.md`）：
- train = 归档日 2026-08-01 ~ 2026-11-14（原 57 日报告复现窗）；
- OOS   = 缓存全交易日 2024-06-18 ~ 2026-07-31；
- combined = 两段并集。

关键口径修正：旧脚本用「全局日历索引 i」直接切每只板块的数组，短史板块在扩史早期
会错位（把 2026 年数据当 2024 年用）。本脚本按 **每板自己的日期索引** 取当天截面，
`forward_return` 仍按日期查表。

用法：
    python scripts/phase5_extended_audit.py \
        --json data/_replay/phase5_extended_audit.json
    python scripts/phase5_extended_audit.py --coverage-only
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.core.trading_calendar import is_market_open  # noqa: E402
from src.got.backtest_discipline import (  # noqa: E402
    bh_fdr,
    block_bootstrap_stats,
    date_cluster_bootstrap_ci,
)
from src.got.node2.constants import STRENGTH_FACTORS, STRENGTH_WEIGHTS  # noqa: E402
from src.got.node2.engine import SectorAnalysisNode  # noqa: E402
from src.got.nodes.aggregator import PRE_RANK_K, AggregatorNode  # noqa: E402
from src.got.schemas import SectorDetail  # noqa: E402

from scripts.audit_node2_single_factor import WEIGHT_ARMS  # noqa: E402
from scripts.backtest_node2_v2 import (  # noqa: E402
    OhlcvCache,
    _archive_days,
    _load_json,
    _mean,
    _parse_window,
    load_sector_context,
    spearman,
)
from scripts.backtest_node2_v2_universe import (  # noqa: E402
    OHLCV_CACHE,
    pct_bucket_excess,
    raw_metrics_at,
    structure_gate,
)

MIN_BARS = 21
TRAIN_DEFAULT = "2026-08-01~2026-11-14"
OOS_DEFAULT = "2024-06-18~2026-07-31"
HORIZONS_DEFAULT = "5,10,20"
KS_DEFAULT = "3,5"

IC_KEYS = (*STRENGTH_FACTORS, "composite")
ARM_NAMES = (
    "universe", "strength", "gated", "inverse",
    *WEIGHT_ARMS.keys(), "shortlist_eq",
)
ANCHOR_ARMS = ("anchor_no_tw", "anchor_tw")


# ── 数据/截面 ───────────────────────────────────────────────────────────

def _calendar(payload: dict[str, dict]) -> list[str]:
    return sorted({d for entry in payload.values() for d in (entry.get("dates") or [])})


def _board_indices(payload: dict[str, dict]) -> dict[str, dict[str, int]]:
    return {
        code: {d: i for i, d in enumerate(entry.get("dates") or [])}
        for code, entry in payload.items()
    }


def _features_at(
    payload: dict[str, dict],
    indices: dict[str, dict[str, int]],
    iso: str,
    *,
    gate: bool,
) -> tuple[list[SectorDetail], dict[str, dict[str, float]], dict[str, int]]:
    """当天截面：每板按自己的日期索引取数（修复短史板块错位）。"""
    raws: list[dict[str, float]] = []
    kept: list[tuple[str, dict]] = []
    for code, entry in payload.items():
        j = indices[code].get(iso)
        if j is None or j < MIN_BARS - 1:
            continue
        metrics = raw_metrics_at(entry, j)
        if metrics is None:
            continue
        if gate and not structure_gate(entry, j):
            continue
        raws.append(metrics)
        kept.append((code, entry))
    if not raws:
        return [], {}, {"universe": 0}
    ranked = SectorAnalysisNode._apply_cross_sectional_ranking(raws)
    raw_by_code: dict[str, dict[str, float]] = {}
    features: list[SectorDetail] = []
    for (code, entry), indicators in zip(kept, ranked):
        raw_by_code[code] = dict(indicators)
        features.append(SectorDetail(
            code=code,
            name=str(entry.get("name") or code),
            strength_score=round(SectorAnalysisNode._calc_strength_score(indicators), 1),
            indicators=indicators,
            lane_hint="mainline",
        ))
    return features, raw_by_code, {"universe": len(features)}


def _weighted_score(indicators: dict[str, float], weights: dict[str, float]) -> Optional[float]:
    total = sum(weights.values())
    if total <= 0:
        return None
    raw = sum(indicators.get(dim, 0.5) * w for dim, w in weights.items()) / total
    return raw * 100.0


def _sorted_codes(
    scores: dict[str, Optional[float]],
    *,
    k: int,
    ascending: bool = False,
) -> list[str]:
    valid = [(code, float(s)) for code, s in scores.items() if s is not None]
    valid.sort(key=lambda row: ((row[1] if ascending else -row[1]), row[0]))
    return [code for code, _ in valid[:k]]


# ── 统计 ────────────────────────────────────────────────────────────────

def _stats(by_date: dict[str, list[float]], *, block_len: int, n_bootstrap: int) -> dict[str, Any]:
    if not by_date:
        return {
            "mean": None, "ci95": [None, None], "block_ci95": [None, None],
            "p_gt0": None, "p_lt0": None, "n_days": 0, "n_blocks": 0,
            "effective_days": 0.0, "block_len": block_len,
        }
    cluster = date_cluster_bootstrap_ci(by_date)
    block = block_bootstrap_stats(by_date, block_len=block_len, n_bootstrap=n_bootstrap)
    return {
        "mean": block["mean"],
        "ci95": list(cluster),
        "block_ci95": block["ci95"],
        "p_gt0": block["p_gt0"],
        "p_lt0": block["p_lt0"],
        "n_days": block["n_days"],
        "n_blocks": block["n_blocks"],
        "effective_days": block["effective_days"],
        "block_len": block["block_len"],
    }


def _subset(by_date: dict[str, Any], split: str, train: set[str], oos: set[str]) -> dict[str, Any]:
    if split == "all":
        keep = train | oos
    elif split == "train":
        keep = train
    else:
        keep = oos
    return {d: v for d, v in by_date.items() if d in keep}


def _arm_stats(
    by_date: dict[str, list[float]],
    sizes_by_date: dict[str, list[int]],
    *,
    block_len: int,
    n_bootstrap: int,
) -> dict[str, Any]:
    stats = _stats(by_date, block_len=block_len, n_bootstrap=n_bootstrap)
    vals = [v for bucket in by_date.values() for v in bucket]
    stats["win_rate"] = _mean([1.0 if v > 0 else 0.0 for v in vals]) if vals else None
    sizes = [n for bucket in sizes_by_date.values() for n in bucket]
    stats["avg_picks"] = _mean(sizes) if sizes else None
    return stats


# ── 主流程 ──────────────────────────────────────────────────────────────

def run(
    *,
    train_window: tuple[date, date],
    oos_window: tuple[date, date],
    horizons: tuple[int, ...],
    ks: tuple[int, ...],
    n_bootstrap: int,
    include_anchor: bool = True,
) -> dict[str, Any]:
    payload = _load_json(OHLCV_CACHE) or {}
    if not payload:
        raise SystemExit("缺少 board_ohlcv_cache.json")
    calendar = _calendar(payload)
    indices = _board_indices(payload)
    calendar_set = set(calendar)
    node = AggregatorNode(use_mock=True)
    caches = {h: OhlcvCache(payload, forward_days=h) for h in horizons}

    train_days = {
        datetime.strptime(p.name, "%Y%m%d").date().isoformat()
        for p in _archive_days(train_window)
        if p.name and p.name.isdigit()
    }
    train_days &= calendar_set
    oos_days = {
        d for d in calendar
        if oos_window[0].isoformat() <= d <= oos_window[1].isoformat()
    }
    all_days = sorted(train_days | oos_days)

    ic: dict[int, dict[str, dict[str, list[float]]]] = {
        h: {key: {} for key in IC_KEYS} for h in horizons
    }
    quint: dict[int, dict[str, dict[int, dict[str, list[float]]]]] = {
        h: {key: {q: {} for q in range(1, 6)} for key in IC_KEYS} for h in horizons
    }
    arms: dict[int, dict[str, dict[str, Any]]] = {
        h: {arm: {k: {"excess": {}, "sizes": {}} for k in ks} for arm in ARM_NAMES}
        for h in horizons
    }
    for h in horizons:
        for arm in ANCHOR_ARMS:
            arms[h][arm] = {k: {"excess": {}, "sizes": {}} for k in ks}
    bench_by_date: dict[int, dict[str, float]] = {h: {} for h in horizons}
    day_meta: dict[str, dict[str, int]] = {}

    print(f"扩史复核：train {len(train_days)} 日 / OOS {len(oos_days)} 日 / 合计 {len(all_days)} 日")
    for pos, iso in enumerate(all_days, 1):
        day = datetime.strptime(iso, "%Y-%m-%d").date()
        if pos % 50 == 0 or pos == len(all_days):
            print(f"  {pos}/{len(all_days)} {iso}", flush=True)
        features, raw_by_code, stats = _features_at(payload, indices, iso, gate=False)
        if not features:
            continue
        shortlist = node._pre_rank_features(features)
        gated_features, _, gated_stats = _features_at(payload, indices, iso, gate=True)
        gated_short = node._pre_rank_features(gated_features) if gated_features else []
        day_meta[iso] = {
            "universe": stats["universe"],
            "shortlist": len(shortlist),
            "gated": gated_stats["universe"],
            "gated_shortlist": len(gated_short),
        }
        short_codes = [f.code for f in shortlist]
        full_scores = {f.code: float(f.strength_score) for f in features}
        comp_scores = dict(full_scores)
        factor_values = {
            key: {code: float(raw_by_code[code].get(key, 0.0)) for code in raw_by_code}
            for key in STRENGTH_FACTORS
        }
        weight_scores = {
            arm: {
                code: _weighted_score(raw_by_code[code], weights)
                for code in raw_by_code
            }
            for arm, weights in WEIGHT_ARMS.items()
        }
        # 归档锚链（仅 train 归档日）
        anchor_ctx = None
        if include_anchor and iso in train_days:
            day_dir = ROOT / "data" / "got_daily" / iso.replace("-", "")
            if (day_dir / "sector.json").exists():
                anchor_ctx = load_sector_context(day_dir)

        for h in horizons:
            cache = caches[h]
            returns = {code: cache.forward_return(code, day) for code in payload}
            valid = [r for r in returns.values() if r is not None]
            if len(valid) < 20:
                continue
            bench = sum(valid) / len(valid)
            bench_by_date[h][iso] = bench

            # 因子 IC / 分位（只用当日有收益的板块）
            for key in IC_KEYS:
                scores = (
                    factor_values[key] if key in factor_values else comp_scores
                )
                pair = [(scores[c], returns[c]) for c in scores if returns.get(c) is not None]
                if len(pair) >= 10:
                    ic[h][key].setdefault(iso, []).append(
                        spearman([p[0] for p in pair], [p[1] for p in pair])
                    )
                    ex = pct_bucket_excess(scores, returns, bench)
                    for q, val in ex.items():
                        quint[h][key][q].setdefault(iso, []).append(val)

            # 臂
            picks: dict[str, list[str]] = {
                "universe": _sorted_codes({c: full_scores[c] for c in short_codes}, k=max(ks)),
                "strength": _sorted_codes(full_scores, k=max(ks)),
                "gated": _sorted_codes(
                    {f.code: float(f.strength_score) for f in gated_short},
                    k=max(ks),
                ),
                "inverse": _sorted_codes(full_scores, k=max(ks), ascending=True),
                "shortlist_eq": list(short_codes),
            }
            for arm in WEIGHT_ARMS:
                picks[arm] = _sorted_codes(weight_scores[arm], k=max(ks))
            if anchor_ctx is not None:
                anchor_rows = []
                for feat in anchor_ctx.features or []:
                    if feat.code not in payload or returns.get(feat.code) is None:
                        continue
                    tw = 1.0
                    if feat.lifecycle is not None:
                        try:
                            tw = float(feat.lifecycle.time_weight or 1.0)
                        except (TypeError, ValueError):
                            tw = 1.0
                    anchor_rows.append((feat.code, float(feat.strength_score), tw))
                picks["anchor_no_tw"] = [
                    c for c, _, _ in sorted(anchor_rows, key=lambda r: (-r[1], r[0]))[:max(ks)]
                ]
                picks["anchor_tw"] = [
                    c for c, strength, tw in sorted(
                        anchor_rows, key=lambda r: (-(r[1] * r[2]), r[0]),
                    )[:max(ks)]
                ]

            for arm, codes in picks.items():
                for k in ks:
                    chosen = codes if arm == "shortlist_eq" else codes[:k]
                    vals = [returns[c] for c in chosen if returns.get(c) is not None]
                    if not vals:
                        continue
                    arms[h][arm][k]["excess"].setdefault(iso, []).append(
                        sum(vals) / len(vals) - bench
                    )
                    arms[h][arm][k]["sizes"].setdefault(iso, []).append(len(chosen))

    report: dict[str, Any] = {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": "docs/got/archive/node2_node6/GOT_NODE2_PHASE5_PREREGISTRATION_20261116.md",
            "train_window": f"{train_window[0]}~{train_window[1]}",
            "oos_window": f"{oos_window[0]}~{oos_window[1]}",
            "horizons": list(horizons),
            "ks": list(ks),
            "n_bootstrap": n_bootstrap,
            "block_len": "horizon",
            "train_days": len(train_days),
            "oos_days": len(oos_days),
            "combined_days": len(train_days | oos_days),
            "cache_boards": len(payload),
            "cache_days": len(calendar),
            "pre_rank_k": PRE_RANK_K,
            "notes": [
                "候选来自 board_ohlcv_cache 全宇宙；每板按自己的日期索引取当天截面",
                "因子按生产函数重算；收益 T+1 open → T+h close；基准=同日全缓存板块等权",
                "主闸门=OOS top3 block CI95 下界>0 且 BH-FDR q<0.10；date_cluster CI 仅对照",
                "anchor_* 仅 train 归档日（生产锚链候选集），不代表全宇宙",
            ],
        },
        "coverage": _coverage(payload, calendar, indices, train_days, oos_days),
        "horizons": {},
        "day_meta": day_meta,
    }

    for h in horizons:
        horizon_out: dict[str, Any] = {"window": {}, "ic": {}, "quintiles": {}, "arms": {}, "fdr": {}, "regime": {}}
        for split in ("all", "train", "oos"):
            horizon_out["ic"][split] = {
                key: _stats(
                    _subset(ic[h][key], split, train_days, oos_days),
                    block_len=h, n_bootstrap=n_bootstrap,
                )
                for key in IC_KEYS
            }
            horizon_out["quintiles"][split] = {
                key: {
                    f"Q{q}": _stats(
                        _subset(quint[h][key][q], split, train_days, oos_days),
                        block_len=h, n_bootstrap=n_bootstrap,
                    )
                    for q in range(1, 6)
                }
                for key in IC_KEYS
            }
            horizon_out["arms"][split] = {}
            for arm in (*ARM_NAMES, *ANCHOR_ARMS):
                horizon_out["arms"][split][arm] = {}
                for k in ks:
                    horizon_out["arms"][split][arm][f"top{k}"] = _arm_stats(
                        _subset(arms[h][arm][k]["excess"], split, train_days, oos_days),
                        _subset(arms[h][arm][k]["sizes"], split, train_days, oos_days),
                        block_len=h, n_bootstrap=n_bootstrap,
                    )
            # FDR 家族（anchor 仅 train；family_size = 非空检验数）
            ic_keys = list(IC_KEYS)
            ic_p = [horizon_out["ic"][split][key]["p_lt0"] for key in ic_keys]
            ic_q = bh_fdr(ic_p)
            arm_list = (*ARM_NAMES, *(ANCHOR_ARMS if split == "train" else ()))
            arm_cells = [(arm, f"top{k}") for arm in arm_list for k in ks]
            arm_p = [
                horizon_out["arms"][split][arm][label]["p_gt0"]
                for arm, label in arm_cells
            ]
            arm_q = bh_fdr(arm_p)
            arm_p_neg = [
                horizon_out["arms"][split][arm][label]["p_lt0"]
                for arm, label in arm_cells
            ]
            arm_q_neg = bh_fdr(arm_p_neg)
            horizon_out["fdr"][split] = {
                "ic": {
                    **{
                        key: {"q": q, "p_lt0": p}
                        for key, q, p in zip(ic_keys, ic_q, ic_p)
                    },
                    "family_size": sum(1 for p in ic_p if p is not None),
                },
                "arms": {
                    **{
                        f"{arm}:{label}": {
                            "q": q, "q_neg": qn, "p_gt0": p, "p_lt0": pn,
                        }
                        for (arm, label), q, qn, p, pn in zip(
                            arm_cells, arm_q, arm_q_neg, arm_p, arm_p_neg,
                        )
                    },
                    "family_size": sum(1 for p in arm_p if p is not None),
                },
            }
            # regime split（Q5−Q1 composite spread + 各臂 top3）
            horizon_out["regime"][split] = _regime_split(
                h, split, bench_by_date[h], quint[h]["composite"],
                arms[h], ks, train_days, oos_days, n_bootstrap,
            )
        # 闸门汇总
        horizon_out["gate"] = {}
        for arm in ARM_NAMES:
            cell = horizon_out["arms"]["oos"][arm]["top3"]
            q = horizon_out["fdr"]["oos"]["arms"].get(f"{arm}:top3", {}).get("q")
            lo = cell["block_ci95"][0]
            horizon_out["gate"][arm] = {
                "block_ci95_low": lo,
                "q": q,
                "pass": bool(
                    isinstance(lo, (int, float)) and lo > 0
                    and isinstance(q, (int, float)) and q < 0.10
                ),
            }
        # 生产锚链 paired A/B（train）
        horizon_out["anchor_ab"] = _anchor_ab(
            arms[h], ks, train_days, h, n_bootstrap,
        )
        report["horizons"][f"T+{h}"] = horizon_out

    return report


def _coverage(
    payload: dict[str, dict],
    calendar: list[str],
    indices: dict[str, dict[str, int]],
    train_days: set[str],
    oos_days: set[str],
) -> dict[str, Any]:
    bars = [len(entry.get("dates") or []) for entry in payload.values()]
    valid_per_day = {
        iso: sum(1 for code in payload if indices[code].get(iso, -1) >= MIN_BARS - 1)
        for iso in calendar
    }
    counts = sorted(valid_per_day.values())
    by_year: dict[str, int] = {}
    for d in calendar:
        by_year[d[:4]] = by_year.get(d[:4], 0) + 1
    start = datetime.strptime(calendar[0], "%Y-%m-%d").date()
    end = datetime.strptime(calendar[-1], "%Y-%m-%d").date()
    missing: list[str] = []
    cursor = start
    while cursor <= end:
        iso = cursor.isoformat()
        if is_market_open("cn", cursor) and iso not in valid_per_day:
            missing.append(iso)
        cursor += timedelta(days=1)
    return {
        "boards": len(payload),
        "cache_days": len(calendar),
        "date_range": [calendar[0], calendar[-1]],
        "bars_per_board": {
            "min": min(bars) if bars else 0,
            "median": sorted(bars)[len(bars) // 2] if bars else 0,
            "max": max(bars) if bars else 0,
        },
        "valid_boards_per_day": {
            "min": counts[0] if counts else 0,
            "p10": counts[len(counts) // 10] if counts else 0,
            "median": counts[len(counts) // 2] if counts else 0,
            "max": counts[-1] if counts else 0,
        },
        "days_by_year": by_year,
        "missing_trading_days": missing,
        "train_days": len(train_days),
        "oos_days": len(oos_days),
        "combined_days": len(train_days | oos_days),
        "target_start_deviation": "计划 2024-01 起；mootdx 800 日请求被服务器截断到 581 根，"
                                   "分页探测 120s 超时，按实际 2024-06-18 起登记",
    }


def _regime_split(
    h: int,
    split: str,
    bench_by_date: dict[str, float],
    composite_quint: dict[int, dict[str, list[float]]],
    arms: dict[str, dict[str, Any]],
    ks: tuple[int, ...],
    train_days: set[str],
    oos_days: set[str],
    n_bootstrap: int,
) -> dict[str, Any]:
    keep = (
        (train_days | oos_days) if split == "all"
        else (train_days if split == "train" else oos_days)
    )
    groups: dict[str, list[str]] = {"up": [], "down": []}
    for iso, bench in bench_by_date.items():
        if iso not in keep:
            continue
        groups["up" if bench > 0 else "down"].append(iso)
    q1 = composite_quint.get(1, {})
    q5 = composite_quint.get(5, {})
    spread = {
        d: [q5[d][0] - q1[d][0]]
        for d in sorted(set(q1) & set(q5))
        if d in keep
    }
    out: dict[str, Any] = {}
    for name, days in groups.items():
        day_set = set(days)
        out[name] = {
            "days": len(days),
            "spread": _stats(
                {d: v for d, v in spread.items() if d in day_set},
                block_len=h, n_bootstrap=n_bootstrap,
            ),
            "arms": {
                arm: {
                    f"top{k}": _arm_stats(
                        {d: v for d, v in arms[arm][k]["excess"].items() if d in day_set},
                        {d: v for d, v in arms[arm][k]["sizes"].items() if d in day_set},
                        block_len=h, n_bootstrap=n_bootstrap,
                    )
                    for k in ks
                }
                for arm in ("universe", "strength", "inverse")
            },
        }
    return out


def _anchor_ab(
    arms: dict[str, dict[str, Any]],
    ks: tuple[int, ...],
    train_days: set[str],
    h: int,
    n_bootstrap: int,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in ks:
        no_tw = arms["anchor_no_tw"][k]["excess"]
        with_tw = arms["anchor_tw"][k]["excess"]
        common = sorted(set(no_tw) & set(with_tw))
        diff = {
            d: [with_tw[d][0] - no_tw[d][0]]
            for d in common
            if with_tw[d] and no_tw[d]
        }
        out[f"top{k}"] = {
            "no_tw": _stats(no_tw, block_len=h, n_bootstrap=n_bootstrap),
            "with_tw": _stats(with_tw, block_len=h, n_bootstrap=n_bootstrap),
            "paired_diff": _stats(diff, block_len=h, n_bootstrap=n_bootstrap),
            "n_paired_days": len(diff),
        }
    return out


def _fmt(value: Optional[float], pct: bool = False) -> str:
    if not isinstance(value, (int, float)):
        return "n/a"
    return f"{value:.2%}" if pct else f"{value:.3f}"


def _print_report(report: dict[str, Any]) -> None:
    cov = report["coverage"]
    print(
        f"\n缓存：{cov['boards']} 板 / {cov['cache_days']} 日 {cov['date_range'][0]}~{cov['date_range'][1]}；"
        f"每日有效板 median {cov['valid_boards_per_day']['median']}；"
        f"train {cov['train_days']} / OOS {cov['oos_days']}"
    )
    for label, payload in report["horizons"].items():
        print(f"\n{label}")
        print(f"  {'split':6s} {'days':>5s} {'IC(comp)':>9s} {'block CI':>19s} {'p_lt0':>6s}")
        for split in ("all", "train", "oos"):
            cell = payload["ic"][split]["composite"]
            ci = cell["block_ci95"]
            print(
                f"  {split:6s} {cell['n_days']:5d} {_fmt(cell['mean']):>9s} "
                f"[{_fmt(ci[0], True):>7s},{_fmt(ci[1], True):>7s}] {_fmt(cell['p_lt0']):>6s}"
            )
        print("  闸门（OOS top3）：")
        for arm, gate in payload["gate"].items():
            print(
                f"    {arm:14s} low={_fmt(gate['block_ci95_low'], True):>8s} "
                f"q={_fmt(gate['q']):>6s} pass={gate['pass']}"
            )
        ab = payload["anchor_ab"].get("top3")
        if ab:
            print(
                f"  生产锚链 top3：no_tw {_fmt(ab['no_tw']['mean'], True)} / "
                f"with_tw {_fmt(ab['with_tw']['mean'], True)} / "
                f"paired {_fmt(ab['paired_diff']['mean'], True)} "
                f"[{_fmt(ab['paired_diff']['block_ci95'][0], True)},"
                f"{_fmt(ab['paired_diff']['block_ci95'][1], True)}] n={ab['n_paired_days']}"
            )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 5 扩史 + block bootstrap + FDR")
    parser.add_argument("--train", default=TRAIN_DEFAULT)
    parser.add_argument("--oos", default=OOS_DEFAULT)
    parser.add_argument("--horizons", default=HORIZONS_DEFAULT)
    parser.add_argument("--ks", default=KS_DEFAULT)
    parser.add_argument("--n-bootstrap", type=int, default=2000)
    parser.add_argument("--json", default="data/_replay/phase5_extended_audit.json")
    parser.add_argument("--coverage-only", action="store_true")
    parser.add_argument("--no-anchor", action="store_true")
    args = parser.parse_args(argv)

    if args.coverage_only:
        payload = _load_json(OHLCV_CACHE) or {}
        if not payload:
            raise SystemExit("缺少 board_ohlcv_cache.json")
        calendar = _calendar(payload)
        indices = _board_indices(payload)
        train_days = {
            datetime.strptime(p.name, "%Y%m%d").date().isoformat()
            for p in _archive_days(_parse_window(args.train))
            if p.name and p.name.isdigit()
        } & set(calendar)
        oos_lo, oos_hi = _parse_window(args.oos)
        oos_days = {d for d in calendar if oos_lo.isoformat() <= d <= oos_hi.isoformat()}
        print(json.dumps(
            _coverage(payload, calendar, indices, train_days, oos_days),
            ensure_ascii=False, indent=2,
        ))
        return 0

    horizons = tuple(int(x) for x in args.horizons.split(",") if x.strip())
    ks = tuple(int(x) for x in args.ks.split(",") if x.strip())
    report = run(
        train_window=_parse_window(args.train),
        oos_window=_parse_window(args.oos),
        horizons=horizons,
        ks=ks,
        n_bootstrap=args.n_bootstrap,
        include_anchor=not args.no_anchor,
    )
    if args.coverage_only:
        print(json.dumps(report["coverage"], ensure_ascii=False, indent=2))
        return 0
    _print_report(report)
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
