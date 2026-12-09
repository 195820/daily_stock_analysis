#!/usr/bin/env python
# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Node 2 B 残余单因子探针（第二轮，独立预注册）。

预注册：
`docs/got/archive/node2_node6/GOT_NODE2_B_RESIDUAL_PREREGISTRATION_20261117.md`

只补第一轮未测的 B 层残余：launch 6 维软分/拆项、ambush 4 维完整复合/低位/吸筹/试盘、
FAST 3 日涨幅。口径与第一轮一致（T+5 quiet8、容量日、配对差、OOS block CI），
但 BH-FDR 家族独立（m=11），不复用第一轮 q。

用法：
    python scripts/audit_node2_b_residual.py \
        --json data/_replay/node2_b_residual.json
    python scripts/audit_node2_b_residual.py --max-days 5 --bootstrap 200  # 冒烟
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from statistics import mean
from typing import Any, Optional

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import bh_fdr, block_bootstrap_stats  # noqa: E402
from src.got.nodes.aggregator import PRE_RANK_K, AggregatorNode  # noqa: E402

from scripts.audit_node2_factor_ceiling import (  # noqa: E402
    BLOCK_LEN,
    BURST_THRESHOLD,
    FactorSpec,
    K_DEFAULT,
    MIN_BARS,
    N_BOOTSTRAP_DEFAULT,
    OOS_DEFAULT,
    QUIET_THRESHOLD,
    TOP_K_SELECT,
    TRAIN_DEFAULT,
    _adjusted_pct,
    _float_array,
    _has_burst,
    _num,
    _roll,
    _stats,
    _subset,
    _split_stats,
    _top_codes,
    compute_board_factors,
)
from scripts.backtest_node2_v2 import (  # noqa: E402
    OhlcvCache,
    _archive_days,
    _load_json,
    _parse_window,
    spearman,
)
from scripts.backtest_node2_v2_universe import OHLCV_CACHE  # noqa: E402
from scripts.phase5_extended_audit import _features_at  # noqa: E402

RESIDUAL_SPECS: tuple[FactorSpec, ...] = (
    FactorSpec("b_launch_composite_score", "B_residual", +1,
               "6-dim launch soft score, no hard gates"),
    FactorSpec("b_launch_price_position_20", "B_residual", +1,
               "(close-min(low,20))/(max(high,20)-min(low,20))"),
    FactorSpec("b_launch_breadth_level", "B_residual", +1,
               "up/(up+down)"),
    FactorSpec("b_launch_volume_ratio", "B_residual", +1,
               "volume[t]/mean(volume[t-5..t-1])"),
    FactorSpec("b_launch_volume_expansion_5", "B_residual", +1,
               "mean(volume,5)/mean(volume,20)"),
    FactorSpec("b_launch_trigger", "B_residual", +1,
               "20d high breakout + 1.5x volume + above MA20"),
    FactorSpec("b_ambush_composite_4d", "B_residual", +1,
               "production _compute_ambush_score 4-dim"),
    FactorSpec("b_ambush_low_position_60", "B_residual", -1,
               "(close-min(low,60))/(max(high,60)-min(low,60))"),
    FactorSpec("b_ambush_accumulation_score", "B_residual", +1,
               "production accumulation_score"),
    FactorSpec("b_ambush_probe_score", "B_residual", +1,
               "te_pct>0.7 & intraday<3% & 0.3<bh_pct<0.7"),
    FactorSpec("b_fast_3d_change", "B_residual", +1,
               "close[t]/close[t-3]-1"),
)
RESIDUAL_KEYS = tuple(spec.key for spec in RESIDUAL_SPECS)


# ── 残余因子序列 ────────────────────────────────────────────────────────

def _clip(series: pd.Series, lo: float, hi: float) -> pd.Series:
    return series.clip(lower=lo, upper=hi)


def _launch_volume_expansion_score(volume: pd.Series, vol_ma5: pd.Series) -> pd.Series:
    """精确复刻 _calc_volume_expansion_score（逐日，vol_ma5 为前 5 日均量）。"""
    ratio = volume / vol_ma5.where(vol_ma5 > 0)
    out = pd.Series(np.nan, index=volume.index, dtype=float)
    out[ratio < 1.5] = 0.0
    mid = (ratio >= 1.5) & (ratio <= 3.0)
    out[mid] = (ratio[mid] - 1.5) / 1.5
    high = (ratio > 3.0) & (ratio <= 5.0)
    out[high] = 1.0
    very_high = ratio > 5.0
    out[very_high] = _clip(1.0 - (ratio[very_high] - 5.0) / 3.0, 0.3, 1.0)
    return out


def _launch_trend_alignment_score(ma5: pd.Series, ma20: pd.Series) -> pd.Series:
    """精确复刻 _calc_trend_alignment_score（ma20.iloc[-5] = ma20[t-4]）。"""
    ma20_prev = ma20.shift(4)  # 原函数 .iloc[-5] 在 t 时对应 t-4
    slope = (ma20 - ma20_prev) / ma20_prev.where(ma20_prev > 0)
    slope_score = _clip((slope + 0.02) / 0.04, 0.0, 1.0)
    gap = (ma5 - ma20) / ma20.where(ma20 > 0)
    gap_score = _clip((gap + 0.02) / 0.04, 0.0, 1.0)
    out = 0.6 * slope_score + 0.4 * gap_score
    bad = ma5.isna() | ma20.isna() | ma20_prev.isna() | (ma20 <= 0) | (ma20_prev <= 0)
    out[bad] = 0.5
    return out


def _accumulation_score_series(close: pd.Series, high: pd.Series, low: pd.Series,
                               volume: pd.Series) -> pd.Series:
    """精确复刻 indicators.accumulation_score 的逐日值（0~1）。"""
    high_low = (high - low).replace(0, 1.0)
    clv = ((close - low) - (high - close)) / high_low
    ad = (clv * volume).cumsum()
    ad_prev = ad.shift(19)  # 生产 ad.iloc[-20] 在 t 时对应 t-19
    ad_slope = (ad - ad_prev) / ad_prev.abs().where(ad_prev.abs() > 1e-10)
    price_vol = _roll(close.pct_change(), 20, "std") * np.sqrt(252.0)
    price_change = (close / close.shift(20) - 1.0).abs()
    valid = (ad_slope > 0.05) & (price_change < 0.05) & (price_vol < 0.30)
    out = pd.Series(0.0, index=close.index, dtype=float)
    out[valid] = _clip(ad_slope * 5.0, 0.0, 1.0)[valid]
    out[ad_slope.isna() | price_vol.isna() | price_change.isna()] = np.nan
    return out


def compute_board_residual(entry: dict, base: Optional[dict[str, np.ndarray]] = None) -> dict[str, np.ndarray]:
    """逐板计算 11 个残余因子 + 日复合所需组件（base 可复用已算的 41 因子）。"""
    close = _num(entry, "close")
    high = _num(entry, "high")
    low = _num(entry, "low")
    volume = _num(entry, "volume")
    up = _num(entry, "up_count")
    down = _num(entry, "down_count")
    n = len(close)
    out: dict[str, np.ndarray] = {}
    if n < MIN_BARS:
        for key in (*RESIDUAL_KEYS, "launch_composite", "ambush_compression",
                    "ambush_accum", "ambush_vcv_score", "ambush_intraday"):
            out[key] = np.full(n, np.nan, dtype=float)
        return out

    base = base if base is not None else compute_board_factors(entry)
    r1 = close.pct_change()
    ma5 = _roll(close, 5, "mean")
    ma20 = _roll(close, 20, "mean")
    high20 = _roll(high, 20, "max")
    low20 = _roll(low, 20, "min")
    high60 = _roll(high, 60, "max")
    low60 = _roll(low, 60, "min")
    tot = up + down
    ur = up.div(tot).where(tot > 0)
    pos20 = (close - low20) / (high20 - low20).where((high20 - low20) > 0)
    pos60 = (close - low60) / (high60 - low60).where((high60 - low60) > 0)
    vol_ma5_prev = _roll(volume, 5, "mean").shift(1)
    vol_ma20 = _roll(volume, 20, "mean")
    vol_ratio = volume / vol_ma5_prev.where(vol_ma5_prev > 0)
    vol_exp5 = _roll(volume, 5, "mean") / vol_ma20.where(vol_ma20 > 0)
    intraday = (high - low) / close.where(close > 0)

    # launch 6 维（软分）
    bb_pct = pd.Series(base["b_bb_width_pct"])
    consolidation = _clip(1.0 - bb_pct / 0.5, 0.0, 1.0)
    volume_expansion = _launch_volume_expansion_score(volume, vol_ma5_prev)
    price_strength = pos20.clip(0.0, 1.0).where(pos20.notna())
    price_strength = price_strength.fillna(0.5)
    trend_alignment = _launch_trend_alignment_score(ma5, ma20)
    breadth_score = pd.Series(
        np.where(tot > 0, _clip((ur - 0.4) / 0.3, 0.0, 1.0), 0.3),
        index=close.index, dtype=float,
    )
    ad_confirm = pd.Series(base["b_ad_confirm"]).fillna(0.5)
    launch_composite = (
        0.20 * consolidation + 0.25 * volume_expansion + 0.15 * price_strength
        + 0.15 * trend_alignment + 0.10 * breadth_score + 0.15 * ad_confirm
    )

    # launch 拆项
    out["b_launch_price_position_20"] = _float_array(pos20)
    out["b_launch_breadth_level"] = _float_array(ur)
    out["b_launch_volume_ratio"] = _float_array(vol_ratio)
    out["b_launch_volume_expansion_5"] = _float_array(vol_exp5)
    high20_prev = high20.shift(1)
    triggered = (
        (close > high20_prev * 1.005)
        & (volume >= vol_ma5_prev * 1.5)
        & (close > ma20)
        & high20_prev.notna() & vol_ma5_prev.notna() & ma20.notna()
    )
    trigger = pd.Series(np.nan, index=close.index, dtype=float)
    trigger[high20_prev.notna() & vol_ma5_prev.notna() & ma20.notna()] = 0.0
    trigger[triggered] = 1.0

    # ambush 4 维完整复合（逐日 te_pct/bh_pct 在 run 时注入）
    bb_pct_s = pd.Series(base["b_bb_width_pct"])
    compression = pd.Series(np.nan, index=close.index, dtype=float)
    compression[bb_pct_s < 0.20] = 1.0
    compression[(bb_pct_s >= 0.20) & (bb_pct_s < 0.40)] = 0.5
    compression[bb_pct_s >= 0.40] = 0.0
    accum = _accumulation_score_series(close, high, low, volume)
    vcv_raw = pd.Series(base["b_vcv20"])
    vcv_score = _clip((vcv_raw - 0.3) / 0.7, 0.0, 1.0)

    out["b_launch_trigger"] = _float_array(trigger)
    out["b_launch_composite_score"] = _float_array(launch_composite)
    out["b_ambush_low_position_60"] = _float_array(pos60)
    out["b_ambush_accumulation_score"] = _float_array(accum)
    out["b_fast_3d_change"] = _float_array(close / close.shift(3) - 1.0)
    # 复合/探针为日横截面函数（需要 te_pct/bh_pct），先存组件
    out["launch_composite"] = _float_array(launch_composite)
    out["ambush_compression"] = _float_array(compression)
    out["ambush_accum"] = _float_array(accum)
    out["ambush_vcv_score"] = _float_array(vcv_score)
    out["ambush_intraday"] = _float_array(intraday)
    # 两个由日横截面注入的占位键，run 中覆盖
    out["b_ambush_composite_4d"] = np.full(n, np.nan, dtype=float)
    out["b_ambush_probe_score"] = np.full(n, np.nan, dtype=float)
    return out


def _ambush_daily(components: dict[str, np.ndarray], j: int,
                  indicators: dict[str, float]) -> tuple[float, float]:
    """由当日截面百分位计算 4 维完整复合 + probe。"""
    def value(key: str, default: Optional[float] = None) -> Optional[float]:
        v = components[key][j]
        return float(v) if np.isfinite(v) else default

    compression = value("ambush_compression", 0.0)
    accum = value("ambush_accum", 0.0)
    vcv_score = value("ambush_vcv_score", 0.5)
    intraday = value("ambush_intraday", 1.0)
    te = float(indicators.get("turnover_expansion", 0.5))
    bh = float(indicators.get("breadth_health", 0.5))
    volume_feature = float(np.clip(vcv_score * 0.6 + te * 0.4, 0.0, 1.0))
    probe = 1.0 if (te > 0.7 and intraday < 0.03 and 0.3 < bh < 0.7) else 0.0
    score = (
        compression * 0.25 + accum * 0.35
        + volume_feature * 0.25 + probe * 0.15
    )
    if compression >= 0.5 and volume_feature >= 0.5:
        score = min(1.0, score * 1.3)
    return float(score), float(probe)


def _daily_value(spec_key: str, components: dict[str, np.ndarray], j: int,
                 indicators: dict[str, float]) -> Optional[float]:
    if spec_key == "b_launch_composite_score":
        value = components["launch_composite"][j]
    elif spec_key in ("b_ambush_composite_4d", "b_ambush_probe_score"):
        score, probe = _ambush_daily(components, j, indicators)
        value = score if spec_key == "b_ambush_composite_4d" else probe
    else:
        value = components[spec_key][j]
    return float(value) if np.isfinite(value) else None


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
    calendar = sorted({d for entry in payload.values() for d in (entry.get("dates") or [])})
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

    print("计算逐板 B 残余因子序列 …", flush=True)
    arrays: dict[str, dict[str, np.ndarray]] = {}
    for pos, (code, entry) in enumerate(payload.items(), 1):
        arrays[code] = compute_board_residual(entry)
        if pos % 50 == 0 or pos == len(payload):
            print(f"  boards {pos}/{len(payload)}", flush=True)

    node = AggregatorNode(use_mock=True)
    cache = OhlcvCache(payload, forward_days=BLOCK_LEN)
    recalls: dict[str, dict[str, float]] = {key: {} for key in RESIDUAL_KEYS}
    baseline_recalls: dict[str, float] = {}
    ics: dict[str, dict[str, float]] = {key: {} for key in RESIDUAL_KEYS}
    top5_excess: dict[str, dict[str, float]] = {key: {} for key in RESIDUAL_KEYS}
    coverage: dict[str, dict[str, int]] = {key: {} for key in RESIDUAL_KEYS}
    capacity_days = 0
    day_counts: dict[str, int] = {}

    print(
        f"扫描 {len(all_days)} 日（train {len(train_days)} / OOS {len(oos_days)}），K={k}",
        flush=True,
    )
    for pos, iso in enumerate(all_days, 1):
        if pos % 50 == 0 or pos == len(all_days):
            print(f"  days {pos}/{len(all_days)} {iso}", flush=True)
        day = datetime.strptime(iso, "%Y-%m-%d").date()
        features, ranked_by_code, _ = _features_at(payload, indices, iso, gate=False)
        if not features:
            continue
        codes = [f.code for f in features]
        returns = {
            c: r for c in codes
            if (r := cache.forward_return(c, day)) is not None
        }
        if len(returns) < 20:
            continue
        bench = mean(returns.values())
        quiet = {
            c for c, r in returns.items()
            if r >= QUIET_THRESHOLD and not _has_burst(payload[c], indices[c][iso], BLOCK_LEN)
        }
        day_counts[iso] = len(returns)
        cap = 1 <= len(quiet) <= k
        if cap:
            capacity_days += 1
            base_codes = {f.code for f in node._pre_rank_features(features)}
            baseline_recalls[iso] = len(quiet & base_codes) / len(quiet)

        for spec in RESIDUAL_SPECS:
            key = spec.key
            raw: dict[str, float] = {}
            for code in codes:
                j = indices[code].get(iso)
                if j is None:
                    continue
                value = _daily_value(key, arrays[code], j, ranked_by_code.get(code) or {})
                if value is not None:
                    raw[code] = value
            coverage[key][iso] = len(raw)
            if not raw:
                continue
            scores = _adjusted_pct(raw, spec.direction)
            top = _top_codes(scores, k)
            if cap:
                recalls[key][iso] = len(quiet & set(top)) / len(quiet)
            ic_pairs = [(raw[c], returns[c]) for c in raw if c in returns]
            if len(ic_pairs) >= 10:
                ic = spearman([p[0] for p in ic_pairs], [p[1] for p in ic_pairs])
                if ic is not None:
                    ics[key][iso] = ic * spec.direction
            select = _top_codes(scores, TOP_K_SELECT)
            vals = [returns[c] for c in select if c in returns]
            if vals:
                top5_excess[key][iso] = mean(vals) - bench

    baseline = {
        split: _split_stats(baseline_recalls, split, train_days, oos_days, n_bootstrap)
        for split in ("all", "train", "oos")
    }
    results: dict[str, Any] = {}
    oos_p: list[Optional[float]] = []
    for spec in RESIDUAL_SPECS:
        key = spec.key
        rec = {split: _split_stats(recalls[key], split, train_days, oos_days, n_bootstrap)
               for split in ("all", "train", "oos")}
        delta_days = {
            d: recalls[key][d] - baseline_recalls[d]
            for d in recalls[key] if d in baseline_recalls
        }
        delta = {
            split: _split_stats(delta_days, split, train_days, oos_days, n_bootstrap)
            for split in ("all", "train", "oos")
        }
        ic = {split: _split_stats(ics[key], split, train_days, oos_days, n_bootstrap)
              for split in ("all", "train", "oos")}
        sel = {split: _split_stats(top5_excess[key], split, train_days, oos_days, n_bootstrap)
               for split in ("all", "train", "oos")}
        results[key] = {
            "key": key,
            "family": spec.family,
            "direction": spec.direction,
            "formula": spec.formula,
            "splits": {
                split: {
                    "recall": rec[split],
                    "delta_vs_baseline": delta[split],
                    "rank_ic": ic[split],
                    "top5_excess": sel[split],
                    "coverage_mean": (
                        mean([
                            v for d, v in coverage[key].items()
                            if d in (train_days | oos_days if split == "all"
                                     else train_days if split == "train" else oos_days)
                        ])
                        if any(
                            d in (train_days | oos_days if split == "all"
                                  else train_days if split == "train" else oos_days)
                            for d in coverage[key]
                        ) else None
                    ),
                }
                for split in ("all", "train", "oos")
            },
        }
        oos_p.append(delta["oos"]["p_gt0"])

    qs = bh_fdr(oos_p)
    for spec, q in zip(RESIDUAL_SPECS, qs):
        cell = results[spec.key]
        oos = cell["splits"]["oos"]["delta_vs_baseline"]
        lo = oos["ci95"][0]
        cell["gate"] = {
            "q_oos": q,
            "ci_low": lo,
            "pass": bool(q is not None and q < 0.10 and lo is not None and lo > 0),
        }
    passed = [key for key, cell in results.items() if cell["gate"]["pass"]]
    return {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": (
                "docs/got/archive/node2_node6/GOT_NODE2_B_RESIDUAL_PREREGISTRATION_20261117.md"
            ),
            "train_window": f"{train_window[0]}~{train_window[1]}",
            "oos_window": f"{oos_window[0]}~{oos_window[1]}",
            "k": k,
            "top_k_select": TOP_K_SELECT,
            "n_bootstrap": n_bootstrap,
            "block_len": BLOCK_LEN,
            "quiet_threshold": QUIET_THRESHOLD,
            "burst_threshold": BURST_THRESHOLD,
            "train_days": len(train_days),
            "oos_days": len(oos_days),
            "combined_days": len(train_days | oos_days),
            "scanned_days": len(all_days),
            "capacity_days": capacity_days,
            "cache_boards": len(payload),
            "cache_days": len(calendar),
            "max_days": max_days,
            "factor_count": len(RESIDUAL_SPECS),
            "notes": [
                "B 残余独立预注册；BH-FDR m=13，不复用第一轮 41 因子 q",
                "主指标=T+5 quiet8 容量日（1≤pop≤K）日加权召回；基线=同日生产短名单",
                "launch 6 维软分不含硬门槛；launch_trigger 单列硬门槛",
                "ambush 4 维完整复合用当日截面 te_pct/bh_pct；不是 6 维 v2/蓄水池",
                "相位/年龄无缓存相位链，不测、不伪造代理",
            ],
        },
        "baseline": baseline,
        "factor_specs": [asdict(spec) for spec in RESIDUAL_SPECS],
        "factors": results,
        "gate_summary": {
            "tested": len(RESIDUAL_SPECS),
            "passed": passed,
            "passed_count": len(passed),
            "oos_pvalues": dict(zip(RESIDUAL_KEYS, oos_p)),
            "oos_qvalues": dict(zip(RESIDUAL_KEYS, qs)),
        },
        "coverage": {
            "days_with_factor": len(day_counts),
            "mean_boards": mean(day_counts.values()) if day_counts else None,
            "min_boards": min(day_counts.values()) if day_counts else None,
            "max_boards": max(day_counts.values()) if day_counts else None,
        },
    }


def _fmt(value: Optional[float], pct: bool = True) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.1f}%" if pct else f"{value:.3f}"


def _print_report(report: dict[str, Any]) -> None:
    print("\n=== B 残余单因子探针（quiet8 / T+5）===")
    for split in ("all", "train", "oos"):
        b = report["baseline"][split]
        print(
            f"baseline {split:5s}: recall={_fmt(b['mean'])} "
            f"CI=[{_fmt(b['ci95'][0])},{_fmt(b['ci95'][1])}] n={b['n_days']}"
        )
    rows = sorted(
        report["factors"].values(),
        key=lambda c: (-(c["splits"]["oos"]["delta_vs_baseline"]["mean"] or -9), c["key"]),
    )
    print(f"\n{'factor':34s} {'delta':>8s} {'CI95':>21s} {'q':>6s} {'pass':>5s}")
    for cell in rows:
        d = cell["splits"]["oos"]["delta_vs_baseline"]
        q = cell["gate"]["q_oos"]
        print(
            f"{cell['key']:34s} {_fmt(d['mean']):>8s} "
            f"[{_fmt(d['ci95'][0]):>7s},{_fmt(d['ci95'][1]):>7s}] "
            f"{('—' if q is None else f'{q:.3f}'):>6s} "
            f"{('Y' if cell['gate']['pass'] else 'n'):>5s}"
        )
    gs = report["gate_summary"]
    print(f"\n通过主闸门: {gs['passed_count']}/{gs['tested']} {gs['passed']}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 B 残余单因子探针")
    parser.add_argument("--train", default=TRAIN_DEFAULT)
    parser.add_argument("--oos", default=OOS_DEFAULT)
    parser.add_argument("--k", type=int, default=K_DEFAULT)
    parser.add_argument("--bootstrap", type=int, default=N_BOOTSTRAP_DEFAULT)
    parser.add_argument("--max-days", type=int, default=None)
    parser.add_argument("--json", default="data/_replay/node2_b_residual.json")
    args = parser.parse_args(argv)
    report = run(
        train_window=_parse_window(args.train),
        oos_window=_parse_window(args.oos),
        k=args.k,
        n_bootstrap=args.bootstrap,
        max_days=args.max_days,
    )
    _print_report(report)
    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n已写入 {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
