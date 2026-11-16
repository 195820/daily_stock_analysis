#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Phase 5：time_weight 扩史 A/B（代理相位链，块 bootstrap，train/OOS 分段）。

与 `audit_node2_time_weight_ab.py` 的区别：
- 按每板自己的日期索引取数（旧脚本用全局索引，短史板块会错位）；
- 回测日来自缓存全交易日，不依赖归档；
- 一次建链，多持有期（T+5/10/20）分别评估；
- 主区间 = moving-block bootstrap（块长=h），并给 train/OOS 分段。

边界（与旧脚本相同）：缓存无生产 `prev_trend`，相位链从 warmup 起点冷启动；
`overheat_level=normal`、`score_drop=0`；无 A6 glue。生产锚链 A/B（归档 time_weight）
在 `phase5_extended_audit.py` 的 `anchor_*` 臂，只有 train 归档日可测。

用法：
    python scripts/phase5_time_weight_extended.py \
        --json data/_replay/phase5_time_weight_extended.json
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

from src.got.backtest_discipline import block_bootstrap_stats, date_cluster_bootstrap_ci  # noqa: E402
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
from scripts.backtest_node2_v2_universe import OHLCV_CACHE  # noqa: E402
from scripts.phase5_extended_audit import _features_at  # noqa: E402

TREND_WINDOW = 90
TRAIN_DEFAULT = "2026-08-01~2026-11-14"
OOS_DEFAULT = "2024-06-18~2026-07-31"
HORIZONS_DEFAULT = "5,10,20"
KS_DEFAULT = "3,5"


def _frame(entry: dict, j: int) -> pd.DataFrame:
    lo = max(0, j - TREND_WINDOW + 1)
    return pd.DataFrame({
        "close": entry["close"][lo:j + 1],
        "high": entry.get("high", entry["close"])[lo:j + 1],
        "volume": entry.get("volume", [1.0] * (j + 1))[lo:j + 1],
    })


def _calendar(payload: dict[str, dict]) -> list[str]:
    return sorted({d for e in payload.values() for d in (e.get("dates") or [])})


def _indices(payload: dict[str, dict]) -> dict[str, dict[str, int]]:
    return {
        code: {d: i for i, d in enumerate(entry.get("dates") or [])}
        for code, entry in payload.items()
    }


def build_phase_chain(
    payload: dict[str, dict],
    indices: dict[str, dict[str, int]],
    calendar: list[str],
    *,
    start_index: int,
    end_index: int,
) -> tuple[dict[str, dict[str, float]], dict[str, list[str]]]:
    states: dict[str, Any] = {code: None for code in payload}
    weights_by_date: dict[str, dict[str, float]] = {}
    launch_by_date: dict[str, list[str]] = {}
    calendar_dates = [datetime.strptime(d, "%Y-%m-%d").date() for d in calendar]

    for i in range(start_index, end_index + 1):
        iso = calendar[i]
        windows: dict[str, dict] = {}
        vol20: dict[str, float] = {}
        r5: dict[str, float] = {}
        for code, entry in payload.items():
            j = indices[code].get(iso)
            if j is None or j < 20:
                continue
            df = _frame(entry, j)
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
            closes = payload[code]["close"]
            j = indices[code][iso]
            price_chg_5d = (
                closes[j] / closes[j - 4] - 1.0
                if j >= 4 and closes[j - 4] and closes[j - 4] > 0 else None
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


def run(
    *,
    train_window: tuple[date, date],
    oos_window: tuple[date, date],
    horizons: tuple[int, ...],
    ks: tuple[int, ...],
    warmup_days: int,
    n_bootstrap: int,
) -> dict[str, Any]:
    payload = _load_json(OHLCV_CACHE) or {}
    if not payload:
        raise SystemExit("缺少 board_ohlcv_cache.json")
    calendar = _calendar(payload)
    indices = _indices(payload)
    cal_index = {d: i for i, d in enumerate(calendar)}

    train_days = {
        datetime.strptime(p.name, "%Y%m%d").date().isoformat()
        for p in _archive_days(train_window)
        if p.name and p.name.isdigit()
    } & set(calendar)
    oos_days = {
        d for d in calendar
        if oos_window[0].isoformat() <= d <= oos_window[1].isoformat()
    }
    all_days = sorted(train_days | oos_days)
    if not all_days:
        raise SystemExit("窗口内无缓存交易日")

    first_i = cal_index[all_days[0]]
    last_i = cal_index[all_days[-1]]
    chain_start = max(0, first_i - warmup_days)
    # 相位链从 chain_start 冷启动；不足 warmup 天历史的日期从回测集剔除
    warm_floor = chain_start + max(1, warmup_days) - 1
    usable = [d for d in all_days if cal_index[d] >= warm_floor]
    usable_set = set(usable)
    train_used = train_days & usable_set
    oos_used = oos_days & usable_set

    print(
        f"重建相位链 {calendar[chain_start]} ~ {calendar[last_i]}"
        f"（{last_i - chain_start + 1} 日，预热 {warmup_days}）...",
        flush=True,
    )
    weights_by_date, launch_by_date = build_phase_chain(
        payload, indices, calendar, start_index=chain_start, end_index=last_i,
    )

    caches = {h: OhlcvCache(payload, forward_days=h) for h in horizons}
    excess: dict[int, dict[str, dict[str, dict[str, list[float]]]]] = {
        h: {"no_tw": {k: {} for k in ks}, "with_tw": {k: {} for k in ks}}
        for h in horizons
    }
    bench: dict[int, dict[str, float]] = {h: {} for h in horizons}
    changed: dict[int, int] = {h: 0 for h in horizons}
    weight_values: list[float] = []
    weight_below_one = 0
    weight_total = 0
    day_records: list[dict[str, Any]] = []

    for pos, iso in enumerate(usable, 1):
        day = datetime.strptime(iso, "%Y-%m-%d").date()
        if pos % 50 == 0 or pos == len(usable):
            print(f"  {pos}/{len(usable)} {iso}", flush=True)
        features, _, _ = _features_at(payload, indices, iso, gate=False)
        if not features:
            continue
        weights = weights_by_date.get(iso, {})
        for weight in weights.values():
            weight_total += 1
            weight_values.append(weight)
            if weight < 1.0:
                weight_below_one += 1
        record: dict[str, Any] = {"date": iso}
        for h in horizons:
            cache = caches[h]
            valid = [cache.forward_return(c, day) for c in payload]
            valid = [r for r in valid if r is not None]
            if len(valid) < 20:
                continue
            bench_h = sum(valid) / len(valid)
            bench[h][iso] = bench_h
            for k in ks:
                no_tw = _topk(features, weights, k=k, use_time_weight=False)
                with_tw = _topk(features, weights, k=k, use_time_weight=True)
                if no_tw != with_tw:
                    changed[h] += 1
                record[f"T{h}_no_tw_top{k}"] = no_tw
                record[f"T{h}_with_tw_top{k}"] = with_tw
                for arm, codes in (("no_tw", no_tw), ("with_tw", with_tw)):
                    vals = [cache.forward_return(c, day) for c in codes]
                    vals = [v for v in vals if v is not None]
                    if vals:
                        excess[h][arm][k].setdefault(iso, []).append(
                            sum(vals) / len(vals) - bench_h
                        )
        day_records.append(record)

    report: dict[str, Any] = {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "train_window": f"{train_window[0]}~{train_window[1]}",
            "oos_window": f"{oos_window[0]}~{oos_window[1]}",
            "horizons": list(horizons),
            "ks": list(ks),
            "warmup_days": warmup_days,
            "chain": {
                "start": calendar[chain_start],
                "end": calendar[last_i],
                "days": last_i - chain_start + 1,
            },
            "days": {
                "train": len(train_used),
                "oos": len(oos_used),
                "combined": len(usable_set),
            },
            "notes": [
                "缓存无生产 prev_trend：相位链冷启动；overheat=normal、score_drop=0",
                "每板按自己的日期索引取数；回测日为缓存全交易日（非归档）",
                "block bootstrap 块长=h；train/OOS 分段仅按预注册窗口",
            ],
        },
        "time_weight": {
            "mean": _mean(weight_values),
            "below_one_share": (weight_below_one / weight_total) if weight_total else None,
            "n_observations": weight_total,
        },
        "topk_changed_days": changed,
        "horizons": {},
        "days_detail": day_records,
    }
    for h in horizons:
        out: dict[str, Any] = {}
        for split in ("all", "train", "oos"):
            keep = (
                (train_used | oos_used) if split == "all"
                else (train_used if split == "train" else oos_used)
            )
            no_tw = {k: {d: v for d, v in excess[h]["no_tw"][k].items() if d in keep} for k in ks}
            with_tw = {k: {d: v for d, v in excess[h]["with_tw"][k].items() if d in keep} for k in ks}
            out[split] = {
                f"top{k}": {
                    "no_tw": _stats(no_tw[k], block_len=h, n_bootstrap=n_bootstrap),
                    "with_tw": _stats(with_tw[k], block_len=h, n_bootstrap=n_bootstrap),
                    "paired_diff": _stats(
                        {
                            d: [with_tw[k][d][0] - no_tw[k][d][0]]
                            for d in sorted(set(no_tw[k]) & set(with_tw[k]))
                            if with_tw[k][d] and no_tw[k][d]
                        },
                        block_len=h, n_bootstrap=n_bootstrap,
                    ),
                }
                for k in ks
            }
        report["horizons"][f"T+{h}"] = out
    return report


def _fmt(value: Optional[float], pct: bool = False) -> str:
    if not isinstance(value, (int, float)):
        return "n/a"
    return f"{value:.2%}" if pct else f"{value:.3f}"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 5 time_weight 扩史 A/B")
    parser.add_argument("--train", default=TRAIN_DEFAULT)
    parser.add_argument("--oos", default=OOS_DEFAULT)
    parser.add_argument("--horizons", default=HORIZONS_DEFAULT)
    parser.add_argument("--ks", default=KS_DEFAULT)
    parser.add_argument("--warmup-days", type=int, default=120)
    parser.add_argument("--n-bootstrap", type=int, default=2000)
    parser.add_argument("--json", default="data/_replay/phase5_time_weight_extended.json")
    args = parser.parse_args(argv)

    report = run(
        train_window=_parse_window(args.train),
        oos_window=_parse_window(args.oos),
        horizons=tuple(int(x) for x in args.horizons.split(",") if x.strip()),
        ks=tuple(int(x) for x in args.ks.split(",") if x.strip()),
        warmup_days=args.warmup_days,
        n_bootstrap=args.n_bootstrap,
    )
    print(
        f"\ntime_weight 观测 {report['time_weight']['n_observations']} 次："
        f"均值 {_fmt(report['time_weight']['mean'])}，"
        f"<1 占比 {_fmt(report['time_weight']['below_one_share'], True)}"
    )
    for label, payload in report["horizons"].items():
        print(f"\n{label}（train {report['meta']['days']['train']} / OOS {report['meta']['days']['oos']}）")
        for split in ("all", "train", "oos"):
            for k in report["meta"]["ks"]:
                cell = payload[split][f"top{k}"]
                d = cell["paired_diff"]
                ci = d["block_ci95"]
                print(
                    f"  {split:6s} top{k} no_tw {_fmt(cell['no_tw']['mean'], True):>8s} "
                    f"with_tw {_fmt(cell['with_tw']['mean'], True):>8s} "
                    f"paired {_fmt(d['mean'], True):>8s} "
                    f"[{_fmt(ci[0], True):>7s},{_fmt(ci[1], True):>7s}] "
                    f"n={d['n_days']} blocks={d['n_blocks']}"
                )
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
