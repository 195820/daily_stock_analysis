#!/usr/bin/env python
"""Node 2 单因子归因（审计 P0）：4 因子各自日 rank IC + Q1–Q5 分组超额 + 分窗口 CI。

回答：负 IC 是「全因子反向」，还是 `price_momentum` + `relative_strength`（合占 0.55
权重）拖累？同时给 composite 与 drop-one composite 的 IC，区分「权重问题」与「因子反向」。

口径与 `scripts/backtest_node2_v2_universe.py` 完全一致：
- 候选 = `board_ohlcv_cache.json` 全量板块（median 344/日）；
- 因子原始值逐日重算 → 截面排序用生产函数 `_apply_cross_sectional_ranking`；
- 收益 = T+1 open → T+h close；基准 = 同日全宇宙等权；
- 显著性 = `date_cluster_bootstrap_ci`（按日期簇）。

用法：
    python scripts/audit_node2_single_factor.py --window 2026-08-01~2026-11-30 \
        --forward-days 5,10,20 --json data/_replay/node2_single_factor_audit.json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import date_cluster_bootstrap_ci  # noqa: E402
from src.got.node2.constants import STRENGTH_FACTORS, STRENGTH_WEIGHTS  # noqa: E402
from src.got.node2.engine import SectorAnalysisNode  # noqa: E402

from scripts.backtest_node2_v2 import (  # noqa: E402
    OhlcvCache,
    _archive_days,
    _load_json,
    _mean,
    _parse_window,
    spearman,
)
from scripts.backtest_node2_v2_universe import (  # noqa: E402
    OHLCV_CACHE,
    pct_bucket_excess,
    raw_metrics_at,
)

QUINTILES = 5

# Phase 2 候选权重臂（gate = top-k 超额 CI95 下界 > 0）：
# baseline 为生产同口径；其余按 1b 归因剔除/降权拖累因子。
WEIGHT_ARMS: dict[str, dict[str, float]] = {
    "baseline": dict(STRENGTH_WEIGHTS),
    "no_te": {k: w for k, w in STRENGTH_WEIGHTS.items() if k != "turnover_expansion"},
    "no_te_rs": {k: STRENGTH_WEIGHTS[k] for k in ("price_momentum", "breadth_health")},
    "pm_only": {"price_momentum": STRENGTH_WEIGHTS["price_momentum"]},
    "bh_only": {"breadth_health": STRENGTH_WEIGHTS["breadth_health"]},
}


def _weighted_score(indicators: dict[str, float], weights: dict[str, float]) -> Optional[float]:
    """按给定权重重归一化后的 composite 分（0-100）。"""
    total = sum(weights.values())
    if total <= 0:
        return None
    raw = sum(indicators.get(dim, 0.5) * w for dim, w in weights.items()) / total
    return raw * 100.0


def _drop_one_score(indicators: dict[str, float], dropped: str) -> Optional[float]:
    """剔除一个维度后按剩余权重重新归一化的 composite 分（0-100）。"""
    weights = {k: w for k, w in STRENGTH_WEIGHTS.items() if k != dropped}
    total = sum(weights.values())
    if total <= 0:
        return None
    raw = sum(indicators.get(dim, 0.5) * w for dim, w in weights.items()) / total
    return raw * 100.0


def _add_ic(store: dict[str, dict[str, list]], key: str, day: str, value: Optional[float]) -> None:
    if value is None:
        return
    store.setdefault(key, {}).setdefault(day, []).append(value)


def _summarize_ic(store: dict[str, dict[str, list]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for key, by_date in store.items():
        lo, hi = date_cluster_bootstrap_ci(by_date)
        out[key] = {
            "ic_mean": _mean([v for vals in by_date.values() for v in vals]),
            "ic_ci95": [lo, hi],
            "n_days": len(by_date),
        }
    return out


def _summarize_quintiles(
    store: dict[str, dict[int, dict[str, list]]],
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for key, buckets in store.items():
        out[key] = {}
        for q, by_date in buckets.items():
            lo, hi = date_cluster_bootstrap_ci(by_date)
            out[key][f"Q{q}"] = {
                "excess_mean": _mean([v for vals in by_date.values() for v in vals]),
                "excess_ci95": [lo, hi],
                "n_days": len(by_date),
            }
    return out


def run_audit(
    *,
    window: tuple,
    forward_days_list: tuple[int, ...],
    max_days: int = 80,
    k_values: tuple[int, ...] = (3, 5),
) -> dict[str, Any]:
    cache_payload = _load_json(OHLCV_CACHE) or {}
    if not cache_payload:
        raise SystemExit("缺少 board_ohlcv_cache.json")
    dates = (next(iter(cache_payload.values())).get("dates") or [])
    date_index = {d: idx for idx, d in enumerate(dates)}
    report: dict[str, Any] = {
        "window": f"{window[0]}~{window[1]}",
        "cache_boards": len(cache_payload),
        "notes": [
            "候选 = board_ohlcv_cache 全宇宙；因子按生产函数逐日重算",
            "Q1=最弱 → Q5=最强；超额基准 = 同日全宇宙等权",
            "收益 T+1 open → T+h close；IC 按日期簇 bootstrap",
        ],
        "horizons": {},
    }

    for h in forward_days_list:
        cache = OhlcvCache(cache_payload, forward_days=h)
        ic_store: dict[str, dict[str, list]] = {}
        quintile_store: dict[str, dict[int, dict[str, list]]] = {
            factor: {q: {} for q in range(1, QUINTILES + 1)}
            for factor in (*STRENGTH_FACTORS, "composite")
        }
        bench_values: list[float] = []
        days_used = 0
        arm_store: dict[str, dict[int, dict[str, list]]] = {
            arm: {k: {} for k in k_values} for arm in (*WEIGHT_ARMS, "inverse")
        }

        for day_dir in _archive_days(window)[-max_days:]:
            day = datetime.strptime(day_dir.name, "%Y%m%d").date()
            iso = day.isoformat()
            if iso not in date_index:
                continue
            i = date_index[iso]
            if i + h >= len(dates):
                continue
            benchmark = cache.day_mean_return(day, cache.universe())
            if benchmark is None:
                continue

            raws: list[dict[str, float]] = []
            kept: list[str] = []
            for code, entry in cache_payload.items():
                metrics = raw_metrics_at(entry, i)
                if metrics is None:
                    continue
                raws.append(metrics)
                kept.append(code)
            if not raws:
                continue

            ranked = SectorAnalysisNode._apply_cross_sectional_ranking(raws)
            composite = {
                code: SectorAnalysisNode._calc_strength_score(indicators)
                for code, indicators in zip(kept, ranked)
            }
            returns = {code: cache.forward_return(code, day) for code in kept}
            day_used = False

            # 单因子：原始值排序（rank IC 对单调变换不敏感；分组按原始值等频）
            for factor in STRENGTH_FACTORS:
                scores = {
                    code: raws[j][factor]
                    for j, code in enumerate(kept)
                    if returns.get(code) is not None
                }
                rets = [returns[code] for code in scores]
                _add_ic(ic_store, factor, iso, spearman(list(scores.values()), rets))
                for q, excess in pct_bucket_excess(scores, returns, benchmark).items():
                    quintile_store[factor][q].setdefault(iso, []).append(excess)
                day_used = True

            # composite：生产同口径百分位加权
            comp_scores = {
                code: composite[code] for code in kept if returns.get(code) is not None
            }
            comp_rets = [returns[code] for code in comp_scores]
            _add_ic(ic_store, "composite", iso, spearman(list(comp_scores.values()), comp_rets))
            for q, excess in pct_bucket_excess(comp_scores, returns, benchmark).items():
                quintile_store["composite"][q].setdefault(iso, []).append(excess)

            # Phase 2 权重臂：候选权重重排 → top-k 超额（gate 判据）
            for arm, weights in WEIGHT_ARMS.items():
                arm_scores = {
                    code: _weighted_score(indicators, weights)
                    for code, indicators in zip(kept, ranked)
                }
                valid_arm = {c: s for c, s in arm_scores.items() if s is not None}
                for k in k_values:
                    picked = sorted(valid_arm, key=lambda c: (-valid_arm[c], c))[:k]
                    vals = [
                        returns[c] for c in picked if returns.get(c) is not None
                    ]
                    if vals:
                        arm_store[arm][k].setdefault(iso, []).append(
                            sum(vals) / len(vals) - benchmark
                        )
            # inverse：baseline 分数最低 k 个（方向对照）
            base_scores = {
                code: composite[code] for code in kept if returns.get(code) is not None
            }
            for k in k_values:
                picked = sorted(base_scores, key=lambda c: (base_scores[c], c))[:k]
                vals = [returns[c] for c in picked if returns.get(c) is not None]
                if vals:
                    arm_store["inverse"][k].setdefault(iso, []).append(
                        sum(vals) / len(vals) - benchmark
                    )

            # drop-one composite：剔除单一维度后重归一化权重
            for dropped in STRENGTH_FACTORS:
                drop_scores = {
                    code: _drop_one_score(indicators, dropped)
                    for code, indicators in zip(kept, ranked)
                    if returns.get(code) is not None
                }
                valid = {c: s for c, s in drop_scores.items() if s is not None}
                if not valid:
                    continue
                _add_ic(
                    ic_store, f"drop:{dropped}", iso,
                    spearman(list(valid.values()), [returns[c] for c in valid]),
                )

            if day_used:
                days_used += 1
                bench_values.append(benchmark)

        ic_summary = _summarize_ic(ic_store)
        quintile_summary = _summarize_quintiles(quintile_store)
        report["horizons"][f"T+{h}"] = {
            "forward_days": h,
            "days": days_used,
            "bench_mean": _mean(bench_values),
            "ic": {
                key: ic_summary.get(key, {"ic_mean": None, "ic_ci95": [None, None], "n_days": 0})
                for key in (*STRENGTH_FACTORS, "composite",
                            *[f"drop:{f}" for f in STRENGTH_FACTORS])
            },
            "quintiles": quintile_summary,
            "weight_arms": {
                arm: {
                    f"top{k}": {
                        "excess_mean": _mean([v for vals in by_date.values() for v in vals]),
                        "excess_ci95": list(date_cluster_bootstrap_ci(by_date)),
                        "n_days": len(by_date),
                    }
                    for k, by_date in buckets.items()
                }
                for arm, buckets in arm_store.items()
            },
        }
    return report


def _fmt_pct(value: Optional[float], width: int = 8) -> str:
    return f"{value:>{width}.4%}" if isinstance(value, (int, float)) else f"{'n/a':>{width}}"


def _fmt_num(value: Optional[float], width: int = 7) -> str:
    return f"{value:>{width}.3f}" if isinstance(value, (int, float)) else f"{'n/a':>{width}}"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 单因子归因（IC + 分位分组）")
    parser.add_argument("--window", default="2026-08-01~2026-11-30")
    parser.add_argument("--forward-days", default="5,10,20")
    parser.add_argument("--max-days", type=int, default=80)
    parser.add_argument("--ks", default="3,5")
    parser.add_argument("--json", default="data/_replay/node2_single_factor_audit.json")
    args = parser.parse_args(argv)

    horizons = tuple(int(x) for x in args.forward_days.split(",") if x.strip())
    report = run_audit(
        window=_parse_window(args.window),
        forward_days_list=horizons,
        max_days=args.max_days,
        k_values=tuple(int(x) for x in args.ks.split(",") if x.strip()),
    )

    for label, payload in report["horizons"].items():
        print(
            f"\n{label}（{payload['days']} 天，基准 {_fmt_pct(payload['bench_mean'])}）"
        )
        print(f"{'factor':26s} {'IC':>7s} {'CI95':>20s} {'Q1':>9s} {'Q3':>9s} {'Q5':>9s}")
        for key in (*STRENGTH_FACTORS, "composite"):
            ic = payload["ic"][key]
            ci = ic["ic_ci95"]
            ci_text = (
                f"[{ci[0]:>6.3f},{ci[1]:>6.3f}]"
                if isinstance(ci[0], (int, float)) and isinstance(ci[1], (int, float))
                else f"{'n/a':>20}"
            )
            qs = payload["quintiles"][key]
            q1 = qs.get("Q1", {}).get("excess_mean")
            q3 = qs.get("Q3", {}).get("excess_mean")
            q5 = qs.get("Q5", {}).get("excess_mean")
            print(
                f"{key:26s} {_fmt_num(ic['ic_mean'])} {ci_text} "
                f"{_fmt_pct(q1):>9s} {_fmt_pct(q3):>9s} {_fmt_pct(q5):>9s}"
            )
        print("drop-one composite IC：")
        for factor in STRENGTH_FACTORS:
            ic = payload["ic"][f"drop:{factor}"]
            ci = ic["ic_ci95"]
            ci_text = (
                f"[{ci[0]:>6.3f},{ci[1]:>6.3f}]"
                if isinstance(ci[0], (int, float)) and isinstance(ci[1], (int, float))
                else f"{'n/a':>20}"
            )
            print(f"  drop {factor:22s} {_fmt_num(ic['ic_mean'])} {ci_text}")
        print("权重臂 top-k 超额（gate: CI 下界 > 0）：")
        for arm, arm_metrics in payload["weight_arms"].items():
            cells = []
            for key, m in arm_metrics.items():
                ci = m["excess_ci95"]
                cells.append(
                    f"{key} {_fmt_pct(m['excess_mean'])} "
                    f"[{_fmt_pct(ci[0])},{_fmt_pct(ci[1])}]"
                )
            print(f"  {arm:10s} " + "  ".join(cells))

    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
