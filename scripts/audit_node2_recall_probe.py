#!/usr/bin/env python
# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Phase 6c：阈值 population 召回探针（只读离线，不写生产）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_PHASE6C_PREREGISTRATION_20261116.md`
（本脚本运行前已冻结口径；运行后只回填读数，不改定义）。

主指标（T+5、绝对≥8%、容量充足日、安静赢家）：
    recall_t = |P_t ∩ S_t| / |P_t|
    P_t = 当日可入选板块中 T+5 收益 ≥8% 且窗口内无单日 ≥4% 暴涨的板块
    S_t = AggregatorNode._pre_rank_features(features) 的 K=30 短名单
    capacity = 1 ≤ |P_t| ≤ K；日加权 recall = mean_t recall_t

用法：
    python scripts/audit_node2_recall_probe.py \
        --json data/_replay/phase6c_recall_probe.json
    python scripts/audit_node2_recall_probe.py --max-days 5   # 冒烟
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path
from statistics import mean
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from src.got.node2.constants import ACCUMULATION_WATCH_FLOOR  # noqa: E402
from src.got.node2.engine import SectorAnalysisNode  # noqa: E402
from src.got.nodes.aggregator import PRE_RANK_K, AggregatorNode  # noqa: E402

from scripts.backtest_node2_v2 import (  # noqa: E402
    OhlcvCache,
    _archive_days,
    _load_json,
    _parse_window,
)
from scripts.phase5_extended_audit import (  # noqa: E402
    _board_indices,
    _calendar,
    _features_at,
    _stats,
)
from scripts.backtest_node2_v2_universe import OHLCV_CACHE  # noqa: E402

TRAIN_DEFAULT = "2026-08-01~2026-11-14"
OOS_DEFAULT = "2024-06-18~2026-07-31"
HORIZONS_DEFAULT = "5"
K_DEFAULT = PRE_RANK_K
BURST_THRESHOLD = 0.04
THRESHOLDS = (
    ("abs8", 0.08, False),
    ("abs10", 0.10, False),
    ("excess5", 0.05, True),
)
MAIN_THRESHOLD = "quiet8"


# ── 基础口径 ────────────────────────────────────────────────────────────

def _has_burst(entry: dict, j: int, h: int, threshold: float = BURST_THRESHOLD) -> bool:
    """T+1..T+h 是否存在单日 close-to-close ≥ threshold 的暴涨。"""
    closes = entry.get("close") or []
    end = min(j + h, len(closes) - 1)
    for k in range(j + 1, end + 1):
        prev = closes[k - 1]
        cur = closes[k]
        if prev and prev > 0 and cur is not None and cur / prev - 1.0 >= threshold:
            return True
    return False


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


def _recall_stats(
    by_date: dict[str, float],
    *,
    block_len: int,
    n_bootstrap: int,
    random_by_date: Optional[dict[str, float]] = None,
) -> dict[str, Any]:
    """日召回聚合：均值/中位/p10/p90/block CI；可选配对随机基线差值。"""
    if not by_date:
        return {
            "mean": None, "median": None, "p10": None, "p90": None,
            "block_ci95": [None, None], "p_gt0": None,
            "n_days": 0, "n_blocks": 0, "effective_days": 0.0,
            "days_positive": 0, "positive_share": None,
            "days_full": 0, "full_share": None,
            "random_mean": None, "delta_mean": None,
            "delta_block_ci95": [None, None], "delta_p_gt0": None,
        }
    stats = _stats(
        {d: [v] for d, v in by_date.items()},
        block_len=block_len,
        n_bootstrap=n_bootstrap,
    )
    vals = list(by_date.values())
    out: dict[str, Any] = {
        "mean": stats["mean"],
        "median": _quantile(vals, 0.5),
        "p10": _quantile(vals, 0.1),
        "p90": _quantile(vals, 0.9),
        "block_ci95": stats["block_ci95"],
        "p_gt0": stats["p_gt0"],
        "n_days": len(vals),
        "n_blocks": stats["n_blocks"],
        "effective_days": stats["effective_days"],
        "days_positive": sum(1 for v in vals if v > 0),
        "positive_share": sum(1 for v in vals if v > 0) / len(vals),
        "days_full": sum(1 for v in vals if v >= 1.0 - 1e-12),
        "full_share": sum(1 for v in vals if v >= 1.0 - 1e-12) / len(vals),
        "random_mean": None,
        "delta_mean": None,
        "delta_block_ci95": [None, None],
        "delta_p_gt0": None,
    }
    if random_by_date:
        common = [d for d in by_date if d in random_by_date]
        if common:
            out["random_mean"] = mean(random_by_date[d] for d in common)
            delta = {d: by_date[d] - random_by_date[d] for d in common}
            dstat = _stats(
                {d: [v] for d, v in delta.items()},
                block_len=block_len,
                n_bootstrap=n_bootstrap,
            )
            out["delta_mean"] = dstat["mean"]
            out["delta_block_ci95"] = dstat["block_ci95"]
            out["delta_p_gt0"] = dstat["p_gt0"]
    return out


def _pop_stats(
    counts: dict[str, int],
    *,
    k: int,
) -> dict[str, Any]:
    vals = list(counts.values())
    if not vals:
        return {
            "median": None, "p90": None, "max": None,
            "days": 0, "days_zero": 0, "days_capacity": 0, "days_overflow": 0,
            "capacity_share": None,
        }
    return {
        "median": _quantile([float(v) for v in vals], 0.5),
        "p90": _quantile([float(v) for v in vals], 0.9),
        "max": max(vals),
        "days": len(vals),
        "days_zero": sum(1 for v in vals if v == 0),
        "days_capacity": sum(1 for v in vals if 1 <= v <= k),
        "days_overflow": sum(1 for v in vals if v > k),
        "capacity_share": (
            sum(1 for v in vals if 1 <= v <= k) / len(vals) if vals else None
        ),
    }


def _subset_by_split(
    by_date: dict[str, Any],
    split: str,
    train_days: set[str],
    oos_days: set[str],
) -> dict[str, Any]:
    if split == "all":
        keep = train_days | oos_days
    elif split == "train":
        keep = train_days
    else:
        keep = oos_days
    return {d: v for d, v in by_date.items() if d in keep}


# ── 主流程 ──────────────────────────────────────────────────────────────

def run(
    *,
    train_window: tuple[date, date],
    oos_window: tuple[date, date],
    horizons: tuple[int, ...],
    k: int,
    n_bootstrap: int,
    max_days: Optional[int] = None,
) -> dict[str, Any]:
    payload = _load_json(OHLCV_CACHE) or {}
    if not payload:
        raise SystemExit(f"缺少缓存：{OHLCV_CACHE}")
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
    if max_days is not None:
        all_days = all_days[-max_days:]

    # 每日 population 计数 / 日召回 / top5 / quiet 结构分代理
    pop_counts: dict[int, dict[str, dict[str, int]]] = {
        h: {name: {} for name, _, _ in THRESHOLDS} for h in horizons
    }
    # quiet8 计数也需要（主口径）
    for h in horizons:
        pop_counts[h]["quiet8"] = {}
    recalls: dict[int, dict[str, dict[str, float]]] = {
        h: {
            f"{name}_cap": {} for name, _, _ in THRESHOLDS
        } for h in horizons
    }
    for h in horizons:
        recalls[h]["quiet8_cap"] = {}
        recalls[h]["abs8_overflow"] = {}
    random_by_date: dict[int, dict[str, float]] = {h: {} for h in horizons}
    top5_recall: dict[int, dict[str, float]] = {h: {} for h in horizons}
    top5_universe: dict[int, dict[str, int]] = {h: {} for h in horizons}
    quiet_pass: dict[int, dict[str, float]] = {h: {} for h in horizons}
    quiet_pass_raw: dict[int, dict[str, tuple[int, int]]] = {h: {} for h in horizons}
    eligible_n: dict[str, int] = {}
    day_meta: dict[str, dict[str, int]] = {}

    print(
        f"Phase 6c 召回探针：train {len(train_days)} 日 / OOS {len(oos_days)} 日 / "
        f"合计 {len(all_days)} 日；K={k}"
    )
    for pos, iso in enumerate(all_days, 1):
        day = datetime.strptime(iso, "%Y-%m-%d").date()
        if pos % 50 == 0 or pos == len(all_days):
            print(f"  {pos}/{len(all_days)} {iso}", flush=True)
        features, raw_by_code, stats = _features_at(payload, indices, iso, gate=False)
        if not features:
            continue
        shortlist = node._pre_rank_features(features)
        short_codes = {f.code for f in shortlist}
        codes = [f.code for f in features]
        eligible_n[iso] = len(codes)
        day_meta[iso] = {
            "eligible": len(codes),
            "shortlist": len(shortlist),
        }

        for h in horizons:
            cache = caches[h]
            returns = {
                c: r for c in codes
                if (r := cache.forward_return(c, day)) is not None
            }
            if not returns:
                continue
            n = len(returns)
            bench = mean(returns.values())
            random_by_date[h][iso] = k / n if n else 0.0

            populations: dict[str, set[str]] = {}
            for name, threshold, excess in THRESHOLDS:
                populations[name] = {
                    c for c, r in returns.items()
                    if (r - bench if excess else r) >= threshold
                }
            quiet = {
                c for c in populations["abs8"]
                if not _has_burst(payload[c], indices[c][iso], h)
            }
            populations["quiet8"] = quiet

            for name, pop in populations.items():
                pop_counts[h][name][iso] = len(pop)
                if not pop:
                    continue
                hit = len(pop & short_codes) / len(pop)
                if 1 <= len(pop) <= k:
                    recalls[h][f"{name}_cap"][iso] = hit
                elif name == "abs8":
                    recalls[h]["abs8_overflow"][iso] = hit

            # top5 赢家召回（仅 n≥5）
            if n >= 5:
                winners = sorted(returns, key=lambda c: (-returns[c], c))[:5]
                top5_recall[h][iso] = len(set(winners) & short_codes) / 5.0
                top5_universe[h][iso] = n

            # 安静赢家：4 维结构吸筹分代理（完整 6 维/蓄水池不在本探针）
            if quiet:
                passed = 0
                for code in quiet:
                    entry = payload[code]
                    j = indices[code][iso]
                    df = _build_df(entry, j)
                    if df is None:
                        continue
                    score = SectorAnalysisNode._compute_ambush_score(
                        df, raw_by_code.get(code) or {},
                    )
                    if float(score) >= ACCUMULATION_WATCH_FLOOR:
                        passed += 1
                quiet_pass[h][iso] = passed / len(quiet)
                quiet_pass_raw[h][iso] = (passed, len(quiet))

    report: dict[str, Any] = {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": (
                "docs/got/archive/node2_node6/GOT_NODE2_PHASE6C_PREREGISTRATION_20261116.md"
            ),
            "train_window": f"{train_window[0]}~{train_window[1]}",
            "oos_window": f"{oos_window[0]}~{oos_window[1]}",
            "horizons": list(horizons),
            "k": k,
            "n_bootstrap": n_bootstrap,
            "block_len": "horizon",
            "train_days": len(train_days),
            "oos_days": len(oos_days),
            "combined_days": len(train_days | oos_days),
            "cache_boards": len(payload),
            "cache_days": len(calendar),
            "max_days": max_days,
            "main_threshold": MAIN_THRESHOLD,
            "burst_threshold": BURST_THRESHOLD,
            "notes": [
                "主指标 = T+5 绝对≥8% 且窗口内无单日≥4% 暴涨（quiet8）的 population 召回",
                "容量充足 = 1≤pop≤K；溢出日单独登记，不进主指标",
                "短名单 = AggregatorNode._pre_rank_features（K=30），缓存重算口径",
                "安静赢家侧门仅 4 维结构吸筹分代理，不是完整 6 维/蓄水池路径",
            ],
        },
        "coverage": {
            "eligible_days": len(eligible_n),
            "eligible_boards_median": _quantile(
                [float(v) for v in eligible_n.values()], 0.5,
            ),
            "eligible_boards_min": min(eligible_n.values()) if eligible_n else None,
            "eligible_boards_max": max(eligible_n.values()) if eligible_n else None,
        },
        "horizons": {},
    }

    for h in horizons:
        out: dict[str, Any] = {"horizons": h, "splits": {}}
        for split in ("all", "train", "oos"):
            split_out: dict[str, Any] = {}
            for name in (*[n for n, _, _ in THRESHOLDS], "quiet8"):
                counts = _subset_by_split(
                    pop_counts[h][name], split, train_days, oos_days,
                )
                cap_recall = _subset_by_split(
                    recalls[h][f"{name}_cap"], split, train_days, oos_days,
                )
                split_out[name] = {
                    "population": _pop_stats(counts, k=k),
                    "capacity_recall": _recall_stats(
                        cap_recall,
                        block_len=h,
                        n_bootstrap=n_bootstrap,
                        random_by_date=_subset_by_split(
                            random_by_date[h], split, train_days, oos_days,
                        ),
                    ),
                }
            # raw abs8（不排除事件）与溢出日诊断
            split_out["abs8_raw"] = {
                "capacity_recall": _recall_stats(
                    _subset_by_split(
                        recalls[h]["abs8_cap"], split, train_days, oos_days,
                    ),
                    block_len=h,
                    n_bootstrap=n_bootstrap,
                    random_by_date=_subset_by_split(
                        random_by_date[h], split, train_days, oos_days,
                    ),
                ),
                "overflow_recall": _recall_stats(
                    _subset_by_split(
                        recalls[h]["abs8_overflow"], split, train_days, oos_days,
                    ),
                    block_len=h,
                    n_bootstrap=n_bootstrap,
                ),
            }
            split_out["top5"] = _recall_stats(
                _subset_by_split(top5_recall[h], split, train_days, oos_days),
                block_len=h,
                n_bootstrap=n_bootstrap,
                random_by_date=_subset_by_split(
                    random_by_date[h], split, train_days, oos_days,
                ),
            )
            split_out["quiet_ambush_proxy"] = _recall_stats(
                _subset_by_split(quiet_pass[h], split, train_days, oos_days),
                block_len=h,
                n_bootstrap=n_bootstrap,
            )
            pooled = [
                pair for d, pair in quiet_pass_raw[h].items()
                if d in (train_days | oos_days if split == "all"
                         else train_days if split == "train" else oos_days)
            ]
            split_out["quiet_ambush_proxy"]["pooled_pass_rate"] = (
                sum(p for p, _ in pooled) / sum(n for _, n in pooled)
                if pooled and sum(n for _, n in pooled) > 0 else None
            )
            split_out["quiet_ambush_proxy"]["pooled_n"] = sum(
                n for _, n in pooled
            )
            out["splits"][split] = split_out
        report["horizons"][f"T+{h}"] = out

    return report


def _build_df(entry: dict, j: int):
    """构造截至 j 的 OHLCV DataFrame；缺列/不足 20 根返回 None。"""
    keys = ("open", "high", "low", "close", "volume")
    data = {}
    for key in keys:
        col = entry.get(key) or []
        if len(col) <= j:
            return None
        data[key] = col[: j + 1]
    if len(data["close"]) < 20:
        return None
    return pd.DataFrame(data)


def _fmt(value: Optional[float]) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.1f}%"


def _print_report(report: dict[str, Any]) -> None:
    print("\n=== Phase 6c 召回探针（主口径 quiet8 / T+5 / 容量充足日）===")
    for hkey, hout in report["horizons"].items():
        print(f"\n{hkey}")
        for split in ("all", "train", "oos"):
            s = hout["splits"][split]
            q = s["quiet8"]["capacity_recall"]
            raw = s["abs8_raw"]["capacity_recall"]
            top5 = s["top5"]
            proxy = s["quiet_ambush_proxy"]
            print(
                f"  {split:5s} quiet8: mean={_fmt(q['mean'])} "
                f"median={_fmt(q['median'])} CI=[{_fmt(q['block_ci95'][0])},"
                f"{_fmt(q['block_ci95'][1])}] n={q['n_days']} "
                f"| raw={_fmt(raw['mean'])} "
                f"| top5={_fmt(top5['mean'])} (rand {_fmt(top5['random_mean'])}) "
                f"| ambush_proxy={_fmt(proxy['mean'])} "
                f"(pooled {_fmt(proxy.get('pooled_pass_rate'))})"
            )
            pop = s["quiet8"]["population"]
            print(
                f"         pop median={pop['median']} p90={pop['p90']} "
                f"capacity={pop['days_capacity']}/{pop['days']} "
                f"overflow={pop['days_overflow']} zero={pop['days_zero']}"
            )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 6c population 召回探针")
    parser.add_argument("--train", default=TRAIN_DEFAULT)
    parser.add_argument("--oos", default=OOS_DEFAULT)
    parser.add_argument("--horizons", default=HORIZONS_DEFAULT)
    parser.add_argument("--k", type=int, default=K_DEFAULT)
    parser.add_argument("--bootstrap", type=int, default=2000)
    parser.add_argument("--max-days", type=int, default=None)
    parser.add_argument("--json", default=None)
    args = parser.parse_args(argv)

    horizons = tuple(int(x) for x in args.horizons.split(",") if x.strip())
    report = run(
        train_window=_parse_window(args.train),
        oos_window=_parse_window(args.oos),
        horizons=horizons,
        k=args.k,
        n_bootstrap=args.bootstrap,
        max_days=args.max_days,
    )
    _print_report(report)
    if args.json:
        path = Path(args.json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"\n已写入 {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
