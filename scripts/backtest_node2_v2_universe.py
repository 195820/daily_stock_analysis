# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Node 2 v2 离线回测（全宇宙口径）：用板指 OHLCV 重算 4 维因子，不用归档桶。

为什么需要这一版：`backtest_node2_v2.py` 的候选来自归档 `sector.json` 的桶内板块
（每日 median 54 个，远少于当日 analyzed 161），它只能检验「同一批旧候选内的排序差异」，
对 v2 的 universe 扩张零信息量。本脚本改为：

1. 候选宇宙 = `board_ohlcv_cache.json` 全量 358 个板块（与归档无关）；
2. 4 维因子按**生产同口径**逐日重算，直接调用生产函数：
   - `price_momentum   = close[t]/close[t-4]-1`
   - `turnover_expansion = mean(amount[t-4..t]) / mean(amount[t-19..t])`
   - `relative_strength  = close[t]/close[t-19]-1`
   - `breadth_health     = up_count/(up+down)`，缺失 → 0.5
   → `SectorAnalysisNode._apply_cross_sectional_ranking()` → `_calc_strength_score()`；
3. 短名单直接调用 Node 6 的真实方法 `AggregatorNode._pre_rank_features()`（K=PRE_RANK_K）；
4. 收益：缓存 T+1 open → T+5 close；基准 = 同一窗口 358 板块等权均值（横截面基准）。

臂（差别只在「谁进候选」/「怎么排序」）：
- `universe`：全宇宙无车道门，短名单融合 → strength 排序（v2 短名单的上限情形）
- `gated`   ：结构门 `close>MA20 ∧ r5>0 ∧ high20_dist>-10%`（**heuristic 粗门**，
              不是 v2 `lane_hint` 复刻——复刻车道需要相位机跨日锚链，缓存只有 OHLCV）
- `strength`：全宇宙无门，**纯 strength 排序**（分离「4 因子融合」的贡献）
- `archive` ：归档桶口径（旧脚本同口径，仅作对照，信息量低）

口径偏离（必须标注）：`lifecycle.time_weight`（v2 只有相位机有）与 A6 glue composite
无法从缓存重建 → 本回测统一 `time_weight=1.0` 且不用 glue，即**只测「因子 + 短名单 +
截断」**，不测时间折价与语义粘合。

用法：
    python scripts/backtest_node2_v2_universe.py --window 2026-08-01~2026-11-30 \
        --json data/_replay/node2_v2_universe_backtest.json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import date_cluster_bootstrap_ci  # noqa: E402
from src.got.node2.engine import SectorAnalysisNode  # noqa: E402
from src.got.nodes.aggregator import PRE_RANK_K, AggregatorNode  # noqa: E402
from src.got.schemas import SectorDetail  # noqa: E402

from scripts.backtest_node2_v2 import (  # noqa: E402  (复用归档读取/统计件)
    DEFAULT_KS,
    FORWARD_DAYS,
    OhlcvCache,
    _archive_days,
    _load_json,
    _mean,
    _parse_window,
    load_sector_context,
    spearman,
    v1_selection,
)

OHLCV_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
MIN_BARS = 21  # 20 日因子所需


# ── 因子重算（生产同口径）──────────────────────────────────────────────

def raw_metrics_at(entry: dict, i: int) -> Optional[dict[str, float]]:
    """第 i 个交易日的 4 维原始指标（只用 <= i 的数据）。"""
    closes = entry.get("close") or []
    amounts = entry.get("amount") or []
    ups = entry.get("up_count") or []
    downs = entry.get("down_count") or []
    if i < MIN_BARS - 1 or i >= len(closes):
        return None

    close = closes[i]
    if not close or close <= 0:
        return None
    prev5 = closes[i - 4]
    prev20 = closes[i - 19]
    pm = (close / prev5 - 1.0) if prev5 and prev5 > 0 else 0.0
    rs = (close / prev20 - 1.0) if prev20 and prev20 > 0 else 0.0

    te = 1.0
    if len(amounts) == len(closes):
        avg5 = _mean([float(a or 0.0) for a in amounts[i - 4:i + 1]])
        avg20 = _mean([float(a or 0.0) for a in amounts[i - 19:i + 1]])
        if avg20 and avg20 > 0:
            te = (avg5 or 0.0) / avg20

    up = float(ups[i] or 0) if len(ups) == len(closes) else 0.0
    down = float(downs[i] or 0) if len(downs) == len(closes) else 0.0
    total = up + down
    bh = up / total if total > 0 else 0.5

    return {
        "price_momentum": pm,
        "turnover_expansion": te,
        "relative_strength": rs,
        "breadth_health": bh,
    }


def structure_gate(entry: dict, i: int) -> bool:
    """heuristic 粗门（不是 v2 lane_hint 复刻）：站上 MA20 ∧ 5 日向上 ∧ 距 20 日高 > -10%。"""
    closes = entry.get("close") or []
    highs = entry.get("high") or []
    if i < MIN_BARS - 1 or i + 1 > len(closes):
        return False
    close = closes[i]
    ma20 = _mean(closes[i - 19:i + 1])
    if not close or not ma20 or ma20 <= 0 or close <= ma20:
        return False
    prev5 = closes[i - 4]
    if not prev5 or close / prev5 - 1.0 <= 0:
        return False
    high20 = max(highs[i - 19:i + 1]) if len(highs) == len(closes) else max(closes[i - 19:i + 1])
    if not high20:
        return False
    return close / high20 - 1.0 > -0.10


def build_universe_features(
    cache_payload: dict[str, dict],
    i: int,
    *,
    gate: bool,
) -> tuple[list[SectorDetail], dict[str, int]]:
    """全宇宙 4 维因子重算 → v2 特征行（生产函数，非自写口径）。"""
    codes = list(cache_payload)
    raws: list[dict[str, float]] = []
    kept: list[tuple[str, dict]] = []
    for code in codes:
        entry = cache_payload[code]
        metrics = raw_metrics_at(entry, i)
        if metrics is None:
            continue
        if gate and not structure_gate(entry, i):
            continue
        raws.append(metrics)
        kept.append((code, entry))

    stats = {"universe": len(raws), "gated_out": len(codes) - len(raws)}
    ranked = SectorAnalysisNode._apply_cross_sectional_ranking(raws)
    features: list[SectorDetail] = []
    for (code, entry), indicators in zip(kept, ranked):
        features.append(SectorDetail(
            code=code,
            name=str(entry.get("name") or code),
            strength_score=round(SectorAnalysisNode._calc_strength_score(indicators), 1),
            indicators=indicators,
            lane_hint="mainline",  # 本回测不做车道门；lane 只用于让短名单接纳它们
        ))
    return features, stats


# ── 单臂执行 ────────────────────────────────────────────────────────────

def pct_bucket_excess(
    scores: dict[str, float],
    returns: dict[str, Optional[float]],
    benchmark: float,
    buckets: int = 5,
) -> dict[int, float]:
    """按 score 升序等频分组，返回 {Q1..Qn: 组均值收益 − benchmark}（Q1=最弱）。"""
    ordered = sorted(
        (code for code in scores if returns.get(code) is not None),
        key=lambda code: (scores[code], code),
    )
    n = len(ordered)
    if n == 0:
        return {}
    size = max(1, n // buckets)
    out: dict[int, float] = {}
    for q in range(1, buckets + 1):
        lo = (q - 1) * size
        hi = n if q == buckets else q * size
        vals = [returns[code] for code in ordered[lo:hi]]
        vals = [v for v in vals if v is not None]
        if vals:
            out[q] = sum(vals) / len(vals) - benchmark
    return out


def _topk(
    node: AggregatorNode,
    features: list[SectorDetail],
    *,
    k: int,
    use_shortlist: bool,
) -> list[str]:
    pool = node._pre_rank_features(features) if use_shortlist else list(features)
    ranked = sorted(pool, key=lambda f: (-float(f.strength_score), f.code))
    return [f.code for f in ranked[:k]]


def run_backtest(
    *,
    window: tuple[date, date],
    ks: tuple[int, ...] = DEFAULT_KS,
    max_days: int = 80,
    forward_days: int = FORWARD_DAYS,
    regime_split: bool = False,
) -> dict[str, Any]:
    cache_payload = _load_json(OHLCV_CACHE) or {}
    if not cache_payload:
        raise SystemExit("缺少 board_ohlcv_cache.json")
    cache = OhlcvCache(cache_payload, forward_days=forward_days)
    dates = (next(iter(cache_payload.values())).get("dates") or [])
    date_index = {d: idx for idx, d in enumerate(dates)}
    node = AggregatorNode(use_mock=True)

    arms = ("universe", "gated", "strength", "inverse", "archive")
    per_arm: dict[str, dict[int, dict[str, Any]]] = {
        arm: {k: {"excess_by_date": {}, "abs": [], "excess": [], "wins": [],
                  "coverage": [], "sizes": []}
              for k in ks}
        for arm in arms
    }
    day_records: list[dict[str, Any]] = []
    skipped_not_in_cache = 0
    ic_by_date: dict[str, float] = {}
    bench_by_date: dict[str, float] = {}
    bench_values: list[float] = []
    quintiles: dict[int, dict[str, list]] = {
        q: {"excess": [], "by_date": {}} for q in range(1, 6)
    }
    # Q5（最强 20%）内部切片：验证「极端强度是否反转」而非均值被极值污染
    q5_slices: dict[str, dict[str, list]] = {
        name: {"excess": [], "by_date": {}}
        for name in ("rank1-3", "rank4-10", "rank11+")
    }

    for day_dir in _archive_days(window)[-max_days:]:
        day = datetime.strptime(day_dir.name, "%Y%m%d").date()
        iso = day.isoformat()
        if iso not in date_index:
            skipped_not_in_cache += 1
            continue
        i = date_index[iso]
        if i + cache.forward_days >= len(dates):
            continue
        benchmark = cache.day_mean_return(day, cache.universe())
        if benchmark is None:
            continue

        # 臂 1/3：全宇宙（融合 / 纯 strength）
        features_all, stats_all = build_universe_features(cache_payload, i, gate=False)
        # 臂 2：结构门
        features_gated, stats_gated = build_universe_features(cache_payload, i, gate=True)
        # 臂 4：归档桶（旧口径对照）
        ctx = load_sector_context(day_dir)

        record: dict[str, Any] = {
            "date": day_dir.name,
            "universe": stats_all["universe"],
            "gated": stats_gated["universe"],
            "benchmark": round(benchmark, 6),
        }

        # ── 全宇宙 rank IC（每 k 只算一次，按日留痕）──
        scores, rets = [], []
        for feat in features_all:
            r = cache.forward_return(feat.code, day)
            if r is None:
                continue
            scores.append(float(feat.strength_score))
            rets.append(r)
        day_ic = spearman(scores, rets)
        if day_ic is not None:
            ic_by_date[day_dir.name] = day_ic

        # ── 分位组合（等频 5 组，升序排列 → Q1=最弱，Q5=最强）──
        bench_values.append(benchmark)
        bench_by_date[day_dir.name] = benchmark
        ranked_asc = sorted(features_all, key=lambda f: (float(f.strength_score), f.code))
        q_size = max(1, len(ranked_asc) // 5)
        for q in range(1, 6):
            lo_i = (q - 1) * q_size
            hi_i = len(ranked_asc) if q == 5 else q * q_size
            group = ranked_asc[lo_i:hi_i]
            group_rets = [cache.forward_return(f.code, day) for f in group]
            valid_g = [r for r in group_rets if r is not None]
            if not valid_g:
                continue
            excess_g = sum(valid_g) / len(valid_g) - benchmark
            quintiles[q]["excess"].append(excess_g)
            quintiles[q]["by_date"].setdefault(day_dir.name, []).append(excess_g)

        # Q5（最强 20%）内部按 strength 降序切片：rank1-3 / 4-10 / 11+
        q5_desc = list(reversed(ranked_asc[max(0, 4 * q_size):]))
        for name, lo_off, hi_off in (("rank1-3", 0, 3), ("rank4-10", 3, 10), ("rank11+", 10, None)):
            group = q5_desc[lo_off:hi_off]
            if not group:
                continue
            vals = [cache.forward_return(f.code, day) for f in group]
            vals = [v for v in vals if v is not None]
            if not vals:
                continue
            ex = sum(vals) / len(vals) - benchmark
            q5_slices[name]["excess"].append(ex)
            q5_slices[name]["by_date"].setdefault(day_dir.name, []).append(ex)

        for k in ks:
            for arm in arms:
                if arm == "universe":
                    picked = _topk(node, features_all, k=k, use_shortlist=True)
                elif arm == "strength":
                    picked = _topk(node, features_all, k=k, use_shortlist=False)
                elif arm == "gated":
                    picked = _topk(node, features_gated, k=k, use_shortlist=True)
                elif arm == "inverse":  # 方向验证：取 strength 最低 k 个
                    picked = [f.code for f in sorted(
                        features_all, key=lambda f: (float(f.strength_score), f.code),
                    )[:k]]
                else:  # archive
                    if ctx is None:
                        picked = []
                    else:
                        picked = [c for c, _ in v1_selection(ctx, ctx.features or [], cache, k)]

                bucket = per_arm[arm][k]
                bucket["sizes"].append(len(picked))
                returns = [cache.forward_return(code, day) for code in picked]
                valid = [r for r in returns if r is not None]
                bucket["coverage"].append(len(valid) / len(picked) if picked else 0.0)
                if valid:
                    avg = sum(valid) / len(valid)
                    excess = avg - benchmark
                    bucket["abs"].append(avg)
                    bucket["excess"].append(excess)
                    bucket["wins"].append(1.0 if excess > 0 else 0.0)
                    bucket["excess_by_date"].setdefault(day_dir.name, []).append(excess)
                record[f"{arm}_top{k}"] = picked

        day_records.append(record)

    summary: dict[str, Any] = {
        "window": f"{window[0]}~{window[1]}",
        "forward_days": forward_days,
        "days": len(day_records),
        "skipped_not_in_cache": skipped_not_in_cache,
        "cache_boards": len(cache_payload),
        "pre_rank_k": PRE_RANK_K,
        "notes": [
            "候选来自 board_ohlcv_cache 全宇宙（358 板），非归档桶",
            "4 维因子按生产函数重算；截面分母=当日有 21+ 根 K 线的全部缓存板块",
            "lifecycle.time_weight 与 A6 glue composite 无法从缓存重建 → 统一 1.0／不用 glue",
            "gated 臂的「结构门」是 heuristic，不是 v2 lane_hint 复刻",
        ],
        "metrics": {},
    }
    for arm in arms:
        summary["metrics"][arm] = {}
        for k, bucket in per_arm[arm].items():
            lo, hi = date_cluster_bootstrap_ci(bucket["excess_by_date"])
            summary["metrics"][arm][f"top{k}"] = {
                "abs_mean": _mean(bucket["abs"]),
                "excess_mean": _mean(bucket["excess"]),
                "excess_ci95": [lo, hi],
                "win_rate": _mean(bucket["wins"]),
                "coverage": _mean(bucket["coverage"]),
                "rank_ic_mean": _mean(list(ic_by_date.values())),
                "avg_picks": _mean(bucket["sizes"]),
                "n_days": len(bucket["excess_by_date"]),
            }
    ic_lo, ic_hi = date_cluster_bootstrap_ci({k: [v] for k, v in ic_by_date.items()})
    summary["ic"] = {
        "mean": _mean(list(ic_by_date.values())),
        "ci95": [ic_lo, ic_hi],
        "n_days": len(ic_by_date),
    }
    summary["bench_mean"] = _mean(bench_values)
    summary["quintiles"] = {}
    for q, payload in quintiles.items():
        lo, hi = date_cluster_bootstrap_ci(payload["by_date"])
        summary["quintiles"][f"Q{q}"] = {
            "excess_mean": _mean(payload["excess"]),
            "excess_ci95": [lo, hi],
            "n_days": len(payload["by_date"]),
        }
    summary["q5_slices"] = {}
    for name, payload in q5_slices.items():
        lo, hi = date_cluster_bootstrap_ci(payload["by_date"])
        vals = sorted(payload["excess"])
        median = vals[len(vals) // 2] if vals else None
        summary["q5_slices"][name] = {
            "excess_mean": _mean(payload["excess"]),
            "excess_median": median,
            "excess_ci95": [lo, hi],
            "n_days": len(payload["by_date"]),
        }
    summary["days_detail"] = day_records
    if regime_split:
        summary["regime_split"] = _regime_split(
            bench_by_date=bench_by_date,
            per_arm=per_arm,
            quintiles=quintiles,
            ic_by_date=ic_by_date,
            arms=arms,
            ks=ks,
        )
    return summary


def _regime_split(
    *,
    bench_by_date: dict[str, float],
    per_arm: dict[str, dict[int, dict[str, Any]]],
    quintiles: dict[int, dict[str, list]],
    ic_by_date: dict[str, float],
    arms: tuple[str, ...],
    ks: tuple[int, ...],
) -> dict[str, Any]:
    """按当日基准涨跌分组：Q5−Q1 spread / IC / 各臂超额各自重算 CI。

    判定表（审计 §7）：仅下跌日显著负 → beta/择时问题；涨跌日均负 → 真反转。
    平盘（bench == 0）归入 down 组，样本极少，读数时注意。
    """
    groups: dict[str, list[str]] = {"up": [], "down": []}
    for day, bench in bench_by_date.items():
        groups["up" if bench > 0 else "down"].append(day)

    out: dict[str, Any] = {}
    for name, days in groups.items():
        if not days:
            out[name] = {"days": 0}
            continue
        day_set = set(days)
        q1 = {d: quintiles[1]["by_date"][d][0] for d in days if d in quintiles[1]["by_date"]}
        q5 = {d: quintiles[5]["by_date"][d][0] for d in days if d in quintiles[5]["by_date"]}
        spread = {d: [q5[d] - q1[d]] for d in sorted(set(q1) & set(q5))}
        spread_lo, spread_hi = date_cluster_bootstrap_ci(spread)
        ic = {d: [ic_by_date[d]] for d in days if d in ic_by_date}
        ic_lo, ic_hi = date_cluster_bootstrap_ci(ic)
        entry: dict[str, Any] = {
            "days": len(days),
            "bench_mean": _mean([bench_by_date[d] for d in days]),
            "q1_excess_mean": _mean(list(q1.values())),
            "q5_excess_mean": _mean(list(q5.values())),
            "spread_mean": _mean([v[0] for v in spread.values()]),
            "spread_ci95": [spread_lo, spread_hi],
            "spread_win_rate": _mean([1.0 if v[0] > 0 else 0.0 for v in spread.values()]),
            "ic_mean": _mean([v[0] for v in ic.values()]),
            "ic_ci95": [ic_lo, ic_hi],
            "arms": {},
        }
        for arm in arms:
            entry["arms"][arm] = {}
            for k in ks:
                by_date = {
                    d: vals for d, vals in per_arm[arm][k]["excess_by_date"].items()
                    if d in day_set
                }
                lo, hi = date_cluster_bootstrap_ci(by_date)
                entry["arms"][arm][f"top{k}"] = {
                    "excess_mean": _mean([v for vals in by_date.values() for v in vals]),
                    "excess_ci95": [lo, hi],
                    "n_days": len(by_date),
                }
        out[name] = entry
    return out


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 v2 全宇宙离线回测（因子重算）")
    parser.add_argument("--window", default="2026-08-01~2026-11-30")
    parser.add_argument("--k", default=",".join(str(k) for k in DEFAULT_KS))
    parser.add_argument("--max-days", type=int, default=80)
    parser.add_argument("--forward-days", type=int, default=FORWARD_DAYS,
                        help="持有窗口：T+1 open → T+N close（默认 5）")
    parser.add_argument("--json", default="")
    parser.add_argument("--regime-split", action="store_true",
                        help="按当日基准涨跌分组，分别输出 Q5−Q1 spread/IC/各臂超额 CI")
    args = parser.parse_args(argv)

    ks = tuple(int(x) for x in args.k.split(",") if x.strip())
    summary = run_backtest(
        window=_parse_window(args.window), ks=ks,
        max_days=args.max_days, forward_days=args.forward_days,
        regime_split=args.regime_split,
    )

    print(
        f"窗口 {summary['window']}（持有 T+{summary['forward_days']}，{summary['days']} 个可回测日，"
        f"缓存 {summary['cache_boards']} 板，PRE_RANK_K={summary['pre_rank_k']}，"
        f"跳过 {summary['skipped_not_in_cache']} 个不在缓存内的归档日）"
    )
    def _pct(v, width: int = 9) -> str:
        return f"{v:>{width}.4%}" if isinstance(v, (int, float)) else f"{'n/a':>{width}}"

    def _num(v, fmt: str = ".3f", width: int = 7) -> str:
        return f"{v:>{width}{fmt}}" if isinstance(v, (int, float)) else f"{'n/a':>{width}}"

    print(f"{'arm':10s} {'k':4s} {'abs':>9s} {'excess':>9s} {'CI95':>22s} {'win':>6s} {'IC':>7s} {'picks':>6s}")
    for arm in ("universe", "gated", "strength", "inverse", "archive"):
        for key, m in summary["metrics"][arm].items():
            ci = m["excess_ci95"] or (None, None)
            ci_text = (
                f"[{_pct(ci[0], 8)},{_pct(ci[1], 8)}]"
                if isinstance(ci[0], (int, float)) and isinstance(ci[1], (int, float))
                else f"{'n/a':>22}"
            )
            print(
                f"{arm:10s} {key:4s} {_pct(m['abs_mean'])} {_pct(m['excess_mean'])} {ci_text} "
                f"{_num(m['win_rate'], '.1%', 6)} {_num(m['rank_ic_mean'])} {_num(m['avg_picks'], '.1f', 6)}"
            )
    print(
        f"\n基准（缓存全宇宙等权 T+1→T+5）均值: {summary['bench_mean']:.4%} | "
        f"日 rank IC 均值 {summary['ic']['mean']:.3f} "
        f"CI95 [{summary['ic']['ci95'][0]:.3f}, {summary['ic']['ci95'][1]:.3f}] "
        f"({summary['ic']['n_days']} 天)"
    )
    print("Q5（最强 20%）内部切片超额：")
    for name, m in summary["q5_slices"].items():
        ci = m["excess_ci95"]
        med = m["excess_median"]
        med_text = f"{med:>8.4%}" if isinstance(med, float) else "     n/a"
        print(f"  {name:9s} mean {m['excess_mean']:>8.4%}  median {med_text}  CI95 [{ci[0]:>8.4%},{ci[1]:>8.4%}]")
    print("分位组合（按 strength 等频 5 组，Q5=最强）超额：")
    for q, m in summary["quintiles"].items():
        ci = m["excess_ci95"]
        print(f"  {q}: {m['excess_mean']:>8.4%}  CI95 [{ci[0]:>8.4%},{ci[1]:>8.4%}]  n={m['n_days']}")
    if summary.get("regime_split"):
        print("\nregime split（当日基准涨跌：up=bench>0，down=bench<=0 含平盘）")
        for name in ("up", "down"):
            m = summary["regime_split"][name]
            if not m.get("days"):
                print(f"  {name:4s}: 无样本")
                continue
            s_ci = m["spread_ci95"]
            i_ci = m["ic_ci95"]
            print(
                f"  {name:4s} n={m['days']:2d} bench {_pct(m['bench_mean'])} "
                f"Q1 {_pct(m['q1_excess_mean'])} Q5 {_pct(m['q5_excess_mean'])} "
                f"spread {_pct(m['spread_mean'])} "
                f"CI95 [{_pct(s_ci[0], 8)},{_pct(s_ci[1], 8)}] win {_num(m['spread_win_rate'], '.1%', 6)} "
                f"| IC {_num(m['ic_mean'])} CI95 [{i_ci[0]:.3f},{i_ci[1]:.3f}]"
            )
            for k in ks:
                u = m["arms"]["universe"][f"top{k}"]
                a_ci = u["excess_ci95"]
                print(
                    f"       universe top{k}: {_pct(u['excess_mean'])} "
                    f"CI95 [{_pct(a_ci[0], 8)},{_pct(a_ci[1], 8)}] n={u['n_days']}"
                )
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
