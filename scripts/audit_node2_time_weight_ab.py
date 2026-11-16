#!/usr/bin/env python
"""time_weight 对照臂（审计 P1 后续）：strength 排序「乘/不乘」生命周期时间权重。

问题：连续相位机的最后一个排序决策权是 `composite × time_weight`（Node 6 `_rank_score_of`
/ `_apply_lifecycle_time_weight`）。本脚本用缓存截面重建逐日相位（生产
`transition_lifecycle` + `lifecycle_weight`），比较两臂 top-k 超额：

- `no_tw`  ：按 `strength_score` 排序；
- `with_tw`：按 `strength_score × lifecycle.time_weight` 排序（生产口径）。

口径偏离（必须标注）：
1. 缓存无生产 DB `prev_trend`，相位链从 warmup 起点冷启动（非真实历史锚）；
2. `strength` / `vol20` / `r5` 只按缓存 OHLCV 重算；`overheat_level` 固定 normal、
   `score_drop` 固定 0（`_compute_break_signals` 需要跨日截面分，缓存无法复算）；
3. 无 A6 glue；收益 T+1 open → T+h close，基准 = 同日全宇宙等权。

用法：
    python scripts/audit_node2_time_weight_ab.py --window 2026-08-01~2026-11-30 \
        --forward-days 5 --json data/_replay/node2_time_weight_ab.json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import date_cluster_bootstrap_ci  # noqa: E402
from src.got.indicators import cross_sectional_rank  # noqa: E402
from src.got.node2.engine import SectorAnalysisNode  # noqa: E402
from src.got.sector_lifecycle import (  # noqa: E402
    PHASE_LAUNCH,
    build_lifecycle_evidence,
    lifecycle_weight,
    transition_lifecycle,
)

from scripts.backtest_node2_v2 import (  # noqa: E402
    OhlcvCache,
    _archive_days,
    _load_json,
    _mean,
    _parse_window,
)
from scripts.backtest_node2_v2_universe import (  # noqa: E402
    DEFAULT_KS,
    OHLCV_CACHE,
    build_universe_features,
)

TREND_WINDOW = 90


def _frame(entry: dict, i: int) -> pd.DataFrame:
    """缓存截面的最后 TREND_WINDOW 根 bar（只用 ≤ i 的数据）。"""
    lo = max(0, i - TREND_WINDOW + 1)
    return pd.DataFrame({
        "close": entry["close"][lo:i + 1],
        "high": entry.get("high", entry["close"])[lo:i + 1],
        "volume": entry.get("volume", [1.0] * (i + 1))[lo:i + 1],
    })


def build_phase_chain(
    cache_payload: dict[str, dict],
    *,
    start_index: int,
    end_index: int,
    calendar: list[str],
) -> tuple[dict[str, dict[str, float]], dict[str, list[str]]]:
    """逐日重建相位链，返回 ({date_iso: {code: time_weight}}, {date_iso: [launch codes]})。"""
    states: dict[str, Any] = {code: None for code in cache_payload}
    weights_by_date: dict[str, dict[str, float]] = {}
    launch_by_date: dict[str, list[str]] = {}
    calendar_dates = [datetime.strptime(d, "%Y-%m-%d").date() for d in calendar]

    for i in range(start_index, end_index + 1):
        iso = calendar[i]
        windows: dict[str, dict] = {}
        vol20: dict[str, float] = {}
        r5: dict[str, float] = {}
        for code, entry in cache_payload.items():
            closes = entry.get("close") or []
            if i >= len(closes) or i < 20:
                continue
            df = _frame(entry, i)
            tw = SectorAnalysisNode._measure_trend_window(df)
            if tw.get("close") is None:
                continue
            windows[code] = tw
            if tw.get("r5") is not None:
                r5[code] = float(tw["r5"])
            raw_vol = SectorAnalysisNode._compute_vol20(df)
            if raw_vol is not None:
                vol20[code] = raw_vol

        r5_pct = cross_sectional_rank(r5)
        vol20_pct = cross_sectional_rank(vol20)
        day_weights: dict[str, float] = {}
        for code, tw in windows.items():
            closes = cache_payload[code]["close"]
            price_chg_5d = (
                closes[i] / closes[i - 4] - 1.0
                if i >= 4 and closes[i - 4] and closes[i - 4] > 0 else None
            )
            high20 = tw.get("high20_dist")
            evidence = build_lifecycle_evidence(
                datetime.strptime(iso, "%Y-%m-%d").date(),
                bar_complete=True,
                trend_window=tw,
                r5_pct=r5_pct.get(code),
                vol20_pct=vol20_pct.get(code),
                overheat_level="normal",
                break_signals={
                    "price_chg_5d": price_chg_5d,
                    "above_ma20": tw.get("above_ma20"),
                    "high20_pos": None if high20 is None else 1.0 + high20,
                    "overheat_level": "normal",
                    "score_drop": 0.0,
                },
                score_drop=0.0,
            )
            state = transition_lifecycle(states.get(code), evidence, calendar_dates[: i + 1])
            states[code] = state
            day_weights[code] = lifecycle_weight(state)
        weights_by_date[iso] = day_weights
        launch_by_date[iso] = sorted(
            code for code, state in states.items()
            if state is not None and state.phase == PHASE_LAUNCH
            and state.data_status == "ok"
        )
    return weights_by_date, launch_by_date


def _topk(
    features: list,
    weights: dict[str, float],
    *,
    k: int,
    use_time_weight: bool,
) -> list[str]:
    def sort_key(detail):
        weight = weights.get(detail.code, 1.0) if use_time_weight else 1.0
        return (-float(detail.strength_score) * weight, detail.code)

    return [f.code for f in sorted(features, key=sort_key)[:k]]


def run_ab(
    *,
    window: tuple[date, date],
    forward_days: int = 5,
    ks: tuple[int, ...] = DEFAULT_KS,
    max_days: int = 80,
    warmup_days: int = 120,
) -> dict[str, Any]:
    cache_payload = _load_json(OHLCV_CACHE) or {}
    if not cache_payload:
        raise SystemExit("缺少 board_ohlcv_cache.json")
    cache = OhlcvCache(cache_payload, forward_days=forward_days)
    calendar = list(next(iter(cache_payload.values())).get("dates") or [])
    date_index = {d: idx for idx, d in enumerate(calendar)}

    day_dirs = _archive_days(window)[-max_days:]
    backtest_indices = {
        date_index[datetime.strptime(d.name, "%Y%m%d").date().isoformat()]: d
        for d in day_dirs
        if datetime.strptime(d.name, "%Y%m%d").date().isoformat() in date_index
    }
    if not backtest_indices:
        raise SystemExit("窗口内无缓存交易日")
    chain_start = max(0, min(backtest_indices) - warmup_days)
    chain_end = max(backtest_indices)

    print(
        f"重建相位链 {calendar[chain_start]} ~ {calendar[chain_end]}"
        f"（{chain_end - chain_start + 1} 日，预热 {warmup_days}）..."
    )
    weights_by_date, launch_by_date = build_phase_chain(
        cache_payload,
        start_index=chain_start,
        end_index=chain_end,
        calendar=calendar,
    )

    arms = ("no_tw", "with_tw")
    per_arm: dict[str, dict[int, dict[str, Any]]] = {
        arm: {k: {"excess_by_date": {}, "excess": [], "wins": []} for k in ks}
        for arm in arms
    }
    day_records: list[dict[str, Any]] = []
    bench_values: list[float] = []
    weight_values: list[float] = []
    weight_below_one = 0
    weight_total = 0
    topk_changed_days = 0
    launch_all_excess: dict[str, list] = {}
    launch_topk: dict[int, dict[str, list]] = {1: {}, 3: {}}

    for i in sorted(backtest_indices):
        day_dir = backtest_indices[i]
        day = datetime.strptime(day_dir.name, "%Y%m%d").date()
        iso = day.isoformat()
        if i + forward_days >= len(calendar):
            continue
        benchmark = cache.day_mean_return(day, cache.universe())
        if benchmark is None:
            continue

        features, _stats = build_universe_features(cache_payload, i, gate=False)
        if not features:
            continue
        weights = weights_by_date.get(iso, {})
        for code, weight in weights.items():
            weight_total += 1
            weight_values.append(weight)
            if weight < 1.0:
                weight_below_one += 1

        picked_by_arm: dict[str, list[str]] = {}
        for k in ks:
            for arm in arms:
                picked = _topk(features, weights, k=k, use_time_weight=(arm == "with_tw"))
                picked_by_arm[f"{arm}_top{k}"] = picked
                returns = [cache.forward_return(code, day) for code in picked]
                valid = [r for r in returns if r is not None]
                if not valid:
                    continue
                excess = sum(valid) / len(valid) - benchmark
                bucket = per_arm[arm][k]
                bucket["excess"].append(excess)
                bucket["wins"].append(1.0 if excess > 0 else 0.0)
                bucket["excess_by_date"].setdefault(iso, []).append(excess)
            if picked_by_arm[f"no_tw_top{k}"] != picked_by_arm[f"with_tw_top{k}"]:
                topk_changed_days += 1

        # launch 车道（P1 回调兜底）前向超额：全集合 + 按 strength 取前 k
        launch_codes = launch_by_date.get(iso, [])
        launch_rets = [cache.forward_return(code, day) for code in launch_codes]
        launch_valid = [r for r in launch_rets if r is not None]
        if launch_valid:
            launch_all_excess.setdefault(iso, []).append(
                sum(launch_valid) / len(launch_valid) - benchmark
            )
        strength_by_code = {f.code: float(f.strength_score) for f in features}
        launch_ranked = sorted(
            (code for code in launch_codes if code in strength_by_code),
            key=lambda code: (-strength_by_code[code], code),
        )
        for k in (1, 3):
            picks = launch_ranked[:k]
            vals = [cache.forward_return(code, day) for code in picks]
            vals = [v for v in vals if v is not None]
            if vals:
                launch_topk[k].setdefault(iso, []).append(
                    sum(vals) / len(vals) - benchmark
                )

        bench_values.append(benchmark)
        day_records.append({"date": day_dir.name, **picked_by_arm})

    summary: dict[str, Any] = {
        "window": f"{window[0]}~{window[1]}",
        "forward_days": forward_days,
        "days": len(day_records),
        "bench_mean": _mean(bench_values),
        "cache_boards": len(cache_payload),
        "chain": {
            "start": calendar[chain_start],
            "end": calendar[chain_end],
            "days": chain_end - chain_start + 1,
            "warmup_days": warmup_days,
        },
        "time_weight": {
            "mean": _mean(weight_values),
            "below_one_share": (weight_below_one / weight_total) if weight_total else None,
            "n_observations": weight_total,
        },
        "topk_changed_days": topk_changed_days,  # 按 (day, k) 计，非独立天数
        "launch_lane": {},
        "metrics": {},
        "notes": [
            "缓存无生产 prev_trend：相位链从 warmup 起点冷启动",
            "overheat_level=normal、score_drop=0（缓存无法复算 break_signals 截面分）",
            "no_tw = strength 排序；with_tw = strength × lifecycle_weight（生产口径）",
        ],
        "days_detail": day_records,
    }
    for arm in arms:
        summary["metrics"][arm] = {}
        for k, bucket in per_arm[arm].items():
            lo, hi = date_cluster_bootstrap_ci(bucket["excess_by_date"])
            summary["metrics"][arm][f"top{k}"] = {
                "excess_mean": _mean(bucket["excess"]),
                "excess_ci95": [lo, hi],
                "win_rate": _mean(bucket["wins"]),
                "n_days": len(bucket["excess_by_date"]),
            }
    lo, hi = date_cluster_bootstrap_ci(launch_all_excess)
    summary["launch_lane"]["all"] = {
        "excess_mean": _mean([v for vals in launch_all_excess.values() for v in vals]),
        "excess_ci95": [lo, hi],
        "n_days": len(launch_all_excess),
    }
    for k, by_date in launch_topk.items():
        lo, hi = date_cluster_bootstrap_ci(by_date)
        summary["launch_lane"][f"top{k}"] = {
            "excess_mean": _mean([v for vals in by_date.values() for v in vals]),
            "excess_ci95": [lo, hi],
            "n_days": len(by_date),
        }
    return summary


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="time_weight 对照臂（strength 乘/不乘）")
    parser.add_argument("--window", default="2026-08-01~2026-11-30")
    parser.add_argument("--k", default=",".join(str(k) for k in DEFAULT_KS))
    parser.add_argument("--forward-days", type=int, default=5)
    parser.add_argument("--max-days", type=int, default=80)
    parser.add_argument("--warmup-days", type=int, default=120)
    parser.add_argument("--json", default="data/_replay/node2_time_weight_ab.json")
    args = parser.parse_args(argv)

    ks = tuple(int(x) for x in args.k.split(",") if x.strip())
    summary = run_ab(
        window=_parse_window(args.window),
        forward_days=args.forward_days,
        ks=ks,
        max_days=args.max_days,
        warmup_days=args.warmup_days,
    )

    tw = summary["time_weight"]
    print(
        f"\n窗口 {summary['window']}（T+{summary['forward_days']}，{summary['days']} 天，"
        f"基准 {summary['bench_mean']:.4%}）"
    )
    print(
        f"time_weight 观测 {tw['n_observations']} 次：均值 {tw['mean']:.4f}，"
        f"<1 占比 {tw['below_one_share']:.1%}；两臂 top-k 不同的天数 {summary['topk_changed_days']}"
    )
    print(f"{'arm':8s} {'k':4s} {'excess':>9s} {'CI95':>22s} {'win':>7s} {'n':>4s}")
    for arm in ("no_tw", "with_tw"):
        for key, m in summary["metrics"][arm].items():
            lo, hi = m["excess_ci95"]
            print(
                f"{arm:8s} {key:4s} {m['excess_mean']:>9.4%} "
                f"[{lo:>8.4%},{hi:>8.4%}] {m['win_rate']:>7.1%} {m['n_days']:>4d}"
            )
    print("launch 车道（P1 回调兜底）前向超额：")
    for key, m in summary["launch_lane"].items():
        lo, hi = m["excess_ci95"]
        print(
            f"  {key:5s} {m['excess_mean']:>8.4%} "
            f"CI95 [{lo:>8.4%},{hi:>8.4%}] n={m['n_days']}"
        )
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
