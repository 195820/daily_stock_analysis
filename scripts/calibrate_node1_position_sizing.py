#!/usr/bin/env python3
"""Node 1 仓位上限样本外滚动（Walk-Forward）标定与多方案回放脚本。

支持两种标定模式：
1. 默认模式（归档回放）：读取 `data/got_daily/YYYYMMDD/{market.json, unified.json}`，
   对比现行 Node 1 / Node 6、Model A（相对波动率 + 有向缩放）、缓冲带、板块宽度反例及 Jump Model。
2. 全周期模式（`--full-cycle`）：读取 `data/_replay/index_ohlcv_cache.json`（2023-08 至 2026-11，
   801 个交易日、680 日样本外），覆盖「924 前筑底 / 924–2025 牛市 / 2026 熊市」完整牛熊周期并做参数平坦度检验。

使用：
    .venv\\Scripts\\python.exe scripts/calibrate_node1_position_sizing.py
    .venv\\Scripts\\python.exe scripts/calibrate_node1_position_sizing.py --full-cycle
    .venv\\Scripts\\python.exe scripts/calibrate_node1_position_sizing.py --full-cycle --cost-bps 15
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

THETA = {"bull": 0.3, "transition": 0.0, "bear": -0.3}
STATES = ("bull", "transition", "bear")
JUMP_RB = {"bull": 0.80, "transition": 0.60, "bear": 0.30}


@dataclass
class DailyRecord:
    date: str
    vol: Optional[float]
    vol_adj: Optional[float]
    reg_sc: Optional[float]
    n1_pos: float
    tg_trend: str
    tg_score: float
    tf_score: float
    tf_conf: float
    cross_cons: float
    raw_regime_score: Optional[float]
    n6_regime: Optional[str]
    n6_risk_budget: Optional[float]
    n6_pos: Optional[float]
    actionable_count: Optional[int]
    ret_avg: Optional[float]


def clip(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def load_daily_records(daily_root: Path) -> list[DailyRecord]:
    """从 data/got_daily/YYYYMMDD/{market.json, unified.json} 读取升序归档。"""
    records: list[DailyRecord] = []
    if not daily_root.exists():
        return records

    for d in sorted(daily_root.iterdir()):
        if not d.is_dir() or not re.fullmatch(r"20\d{6}", d.name):
            continue
        m_path = d / "market.json"
        if not m_path.exists():
            continue
        try:
            m = json.loads(m_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue

        n1_pos = m.get("position_limit")
        if n1_pos is None:
            continue

        u = None
        u_path = d / "unified.json"
        if u_path.exists():
            try:
                u = json.loads(u_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                u = None

        tg = m.get("tech_growth") or {}
        tf = tg.get("timeframe_got") or {}
        tc = m.get("today_change") or {}

        tf_conf = float(tf.get("timeframe_confidence") if tf.get("timeframe_confidence") is not None else 0.7)
        tf_score = float(tf.get("unified_score") or 0.0)
        tg_score = float(tg.get("score") or 0.0)
        reg_sc = float(m["regime_scale"]) if m.get("regime_scale") is not None else None

        raw_cross = m.get("cross_index_consistency")
        try:
            parsed_cross = float(raw_cross) if raw_cross is not None else None
        except (TypeError, ValueError):
            parsed_cross = None
        if parsed_cross is not None and math.isfinite(parsed_cross):
            cross_cons = clip(parsed_cross, 0.0, 1.0)
        elif reg_sc is not None:
            # 旧归档无显式字段：按旧 regime_scale 公式反推
            dir_old = clip((tf_score + 1.0) / 2.0, 0.3, 1.0)
            cross_cons = clip((reg_sc - 0.40 * tf_conf - 0.30 * dir_old) / 0.30, 0.0, 1.0)
        else:
            cross_cons = 0.5

        raw_reg = None
        n6_regime = None
        n6_rb = None
        n6_pos = None
        act_cnt = None
        if isinstance(u, dict):
            mr = u.get("market_regime") or {}
            n6_regime = mr.get("regime")
            if mr.get("risk_budget") is not None:
                n6_rb = float(mr["risk_budget"])
            if mr.get("raw_regime_score") is not None:
                raw_reg = float(mr["raw_regime_score"])
            else:
                match = re.search(r"regime_score=(-?\d+\.?\d*)", str(mr.get("macro_overlay") or ""))
                if match:
                    raw_reg = float(match.group(1))
            if u.get("final_position_limit") is not None:
                n6_pos = float(u["final_position_limit"])
            confirmed = u.get("confirmed_sectors")
            if isinstance(confirmed, list):
                act_cnt = sum(1 for item in confirmed if isinstance(item, dict) and item.get("classification") == "actionable")

        ret_vals = [float(tc[k]) for k in ("sh", "sz", "cy") if tc.get(k) is not None]
        ret_avg = (sum(ret_vals) / len(ret_vals) / 100.0) if ret_vals else None

        records.append(
            DailyRecord(
                date=d.name,
                vol=float(m["realized_volatility"]) if m.get("realized_volatility") is not None else None,
                vol_adj=float(m["vol_adjusted_position"]) if m.get("vol_adjusted_position") is not None else None,
                reg_sc=reg_sc,
                n1_pos=float(n1_pos),
                tg_trend=str(tg.get("trend") or "neutral"),
                tg_score=tg_score,
                tf_score=tf_score,
                tf_conf=tf_conf,
                cross_cons=cross_cons,
                raw_regime_score=raw_reg,
                n6_regime=n6_regime,
                n6_risk_budget=n6_rb,
                n6_pos=n6_pos,
                actionable_count=act_cnt,
                ret_avg=ret_avg,
            )
        )
    return records


def compute_expanding_rel_vol_scales(
    records: list[DailyRecord],
    *,
    short_weight: float = 0.70,
    floor: float = 0.65,
    cap: float = 1.20,
    min_warmup: int = 5,
    fallback_vol: float = 0.35,
) -> list[float]:
    """严格样本外展开窗口相对波动率缩放（短长期 70/30 混合）。"""
    vol_hist: list[float] = []
    scales: list[float] = []
    for r in records:
        is_real = r.vol is not None and abs(r.vol - 0.15) > 1e-3
        if len(vol_hist) >= min_warmup:
            long_vol = statistics.median(vol_hist)
        elif vol_hist:
            long_vol = statistics.mean(vol_hist)
        else:
            long_vol = r.vol if is_real and r.vol is not None else fallback_vol

        v_use = r.vol if is_real and r.vol is not None else long_vol
        blend_vol = short_weight * v_use + (1.0 - short_weight) * long_vol
        scale = clip(long_vol / max(blend_vol, 1e-6), floor, cap)
        scales.append(scale)

        if is_real and r.vol is not None:
            vol_hist.append(r.vol)
    return scales


def build_model_a(
    records: list[DailyRecord],
    vol_scales: list[float],
    *,
    neutral_base: float = 0.60,
    slope: float = 0.45,
) -> list[float]:
    """Model A: 相对波动率 × 有方向一致性缩放（修复 broad_decline 反向抬仓）。"""
    positions: list[float] = []
    for r, v_scale in zip(records, vol_scales):
        direction = 0.5 * r.tg_score + 0.5 * r.tf_score
        consensus = 0.5 * r.tf_conf + 0.5 * r.cross_cons
        signed_strength = direction * (0.5 + 0.5 * consensus)
        reg_scale = clip(neutral_base + slope * signed_strength, 0.25, 0.95)
        positions.append(clip(v_scale * reg_scale, 0.20, 1.00))
    return positions


def build_jump_model(records: list[DailyRecord], vol_scales: list[float], lam: float) -> list[float]:
    """因果 Jump Model（使用 raw_regime_score）× 相对波动率。"""
    positions: list[float] = []
    prev: Optional[str] = None
    for r, v_scale in zip(records, vol_scales):
        raw = r.raw_regime_score if r.raw_regime_score is not None else r.tg_score
        if prev is None:
            prev = "bull" if raw > 0.3 else ("bear" if raw < -0.3 else "transition")
        else:
            best = prev
            best_cost = abs(raw - THETA[prev])
            for s in STATES:
                if s == prev:
                    continue
                cost = abs(raw - THETA[s]) + lam
                if cost < best_cost:
                    best, best_cost = s, cost
            prev = best
        positions.append(clip(JUMP_RB[prev] * v_scale, 0.20, 1.00))
    return positions


def apply_buffer(targets: list[float], width: float) -> list[float]:
    """Carver / Gârleanu-Pedersen 无交易缓冲带：越界才调至带边缘。"""
    if not targets or width <= 0.0:
        return list(targets)
    out = [targets[0]]
    cur = targets[0]
    for t in targets[1:]:
        if t > cur + width:
            cur = t - width
        elif t < cur - width:
            cur = t + width
        out.append(cur)
    return out


def apply_sector_breadth_naive(records: list[DailyRecord], base_pos: list[float]) -> list[float]:
    """反例对照：直接将日频 actionable 板块数乘入总仓位上限。"""
    out: list[float] = []
    for r, p in zip(records, base_pos):
        if r.actionable_count is not None:
            factor = clip(r.actionable_count / 4.0, 0.35, 1.0)
            out.append(clip(p * factor, 0.20, 1.0))
        else:
            out.append(p)
    return out


def evaluate(
    name: str,
    positions: list[float],
    records: list[DailyRecord],
    cost_bps: float = 15.0,
    date_start: Optional[str] = None,
    date_end: Optional[str] = None,
) -> dict:
    """用 T 日仓位吃 T+1 日三指数均值收益（扣单边交易成本）。"""
    cost_rate = cost_bps / 10000.0
    bull_p, neut_p, bear_p, used_p = [], [], [], []
    turnovers = []
    changes = 0
    strat_rets = []

    for i, (p, r) in enumerate(zip(positions, records)):
        if date_start and r.date < date_start:
            continue
        if date_end and r.date > date_end:
            continue
        used_p.append(p)
        if r.tg_trend == "bullish":
            bull_p.append(p)
        elif r.tg_trend == "bearish":
            bear_p.append(p)
        else:
            neut_p.append(p)

        diff = abs(p - positions[i - 1]) if i > 0 else 0.0

        if i + 1 < len(records) and records[i + 1].ret_avg is not None:
            turnovers.append(diff)
            if diff > 1e-3:
                changes += 1
            strat_rets.append(p * records[i + 1].ret_avg - diff * cost_rate)

    cum = 1.0
    peak = 1.0
    mdd = 0.0
    for sr in strat_rets:
        cum *= 1.0 + sr
        peak = max(peak, cum)
        mdd = max(mdd, (peak - cum) / peak)

    n_ret = len(strat_rets)
    ann_ret = ((cum ** (252.0 / n_ret)) - 1.0) * 100.0 if n_ret > 0 else 0.0
    sharpe = 0.0
    if n_ret > 1:
        sd = statistics.stdev(strat_rets)
        if sd > 1e-8:
            sharpe = (statistics.mean(strat_rets) / sd) * math.sqrt(252)
    calmar = (ann_ret / (mdd * 100.0)) if mdd > 1e-4 else 0.0
    ann_to = sum(turnovers) * (252.0 / max(1, n_ret))

    avg_bull = statistics.mean(bull_p) if bull_p else 0.0
    avg_neut = statistics.mean(neut_p) if neut_p else 0.0
    avg_bear = statistics.mean(bear_p) if bear_p else 0.0

    return {
        "model": name,
        "days": n_ret,
        "avg_pos": statistics.mean(used_p) if used_p else 0.0,
        "bull": avg_bull,
        "neutral": avg_neut,
        "bear": avg_bear,
        "spread": avg_bull - avg_bear,
        "changes": changes,
        "turnover": sum(turnovers),
        "ann_to": ann_to,
        "ret_pct": (cum - 1.0) * 100.0,
        "ann_ret": ann_ret,
        "mdd_pct": mdd * 100.0,
        "sharpe": sharpe,
        "calmar": calmar,
    }


def _sma(arr: list[float], idx: int, win: int) -> float:
    return sum(arr[idx - win + 1 : idx + 1]) / win


def _trend_score(arr: list[float], idx: int) -> float:
    m5, m10, m20, m60 = _sma(arr, idx, 5), _sma(arr, idx, 10), _sma(arr, idx, 20), _sma(arr, idx, 60)
    c = arr[idx]
    return (
        (0.20 if c > m5 else -0.20)
        + (0.25 if m5 > m10 else -0.25)
        + (0.25 if m10 > m20 else -0.25)
        + (0.30 if m20 > m60 else -0.30)
    )


def _short_score(arr: list[float], idx: int) -> float:
    m5, m10, m20 = _sma(arr, idx, 5), _sma(arr, idx, 10), _sma(arr, idx, 20)
    c = arr[idx]
    return (0.35 if c > m5 else -0.35) + (0.35 if m5 > m10 else -0.35) + (0.30 if m10 > m20 else -0.30)


def _long_score(arr: list[float], idx: int) -> float:
    m20, m60, m120 = _sma(arr, idx, 20), _sma(arr, idx, 60), _sma(arr, idx, 120)
    c = arr[idx]
    return (0.30 if c > m20 else -0.30) + (0.35 if m20 > m60 else -0.35) + (0.35 if m60 > m120 else -0.35)


def load_full_cycle_records(cache_path: Path) -> list[DailyRecord]:
    """从 data/_replay/index_ohlcv_cache.json 构造 2024–2026 完整牛熊周期序列。"""
    raw = json.loads(cache_path.read_text(encoding="utf-8"))
    c300, c500, ccy = raw["000300.SH"], raw["000905.SH"], raw["399006.SZ"]
    n = min(len(c300), len(c500), len(ccy))
    dates = [ccy[i]["date"] for i in range(n)]
    p300 = [float(c300[i]["close"]) for i in range(n)]
    p500 = [float(c500[i]["close"]) for i in range(n)]
    pcy = [float(ccy[i]["close"]) for i in range(n)]

    lr_cy = [0.0] + [math.log(pcy[i] / pcy[i - 1]) for i in range(1, n)]
    rew = [0.0] + [
        ((p300[i] / p300[i - 1] - 1.0) + (p500[i] / p500[i - 1] - 1.0) + (pcy[i] / pcy[i - 1] - 1.0)) / 3.0
        for i in range(1, n)
    ]

    records: list[DailyRecord] = []
    for i in range(120, n):
        rv = max(0.05, statistics.stdev(lr_cy[i - 19 : i + 1]) * math.sqrt(252.0))
        s_cy, s_500, s_300 = _trend_score(pcy, i), _trend_score(p500, i), _trend_score(p300, i)
        sh, md, lg = _short_score(pcy, i), s_cy, _long_score(pcy, i)
        tf_sc = 0.20 * sh + 0.35 * md + 0.45 * lg

        s_sign = 1 if sh > 0.1 else (-1 if sh < -0.1 else 0)
        m_sign = 1 if md > 0.1 else (-1 if md < -0.1 else 0)
        l_sign = 1 if lg > 0.1 else (-1 if lg < -0.1 else 0)
        if abs(sh - lg) <= 0.3 and abs(sh - md) >= 0.05:
            tf_cf = 1.0
        elif (s_sign == m_sign == l_sign) and s_sign != 0:
            tf_cf = 1.0
        elif s_sign == -1 and l_sign >= 0:
            tf_cf = 0.85
        elif s_sign == 1 and l_sign <= 0:
            tf_cf = 0.60
        else:
            tf_cf = 0.70

        pos_cnt = sum(1 for x in (s_cy, s_500, s_300) if x > 0.1)
        neg_cnt = sum(1 for x in (s_cy, s_500, s_300) if x < -0.1)
        cross = abs(pos_cnt - neg_cnt) / 3.0

        # 现行 Node 1 公式对照
        vol_adj_old = clip(0.15 / rv, 0.5, 1.5)
        dir_old = clip((tf_sc + 1.0) / 2.0, 0.3, 1.0)
        reg_old = clip(0.40 * tf_cf + 0.30 * cross + 0.30 * dir_old, 0.2, 1.0)
        pos_old = clip(vol_adj_old * reg_old, 0.2, 1.0)

        trend = "bullish" if s_cy > 0.3 else ("bearish" if s_cy < -0.3 else "neutral")
        records.append(
            DailyRecord(
                date=dates[i],
                vol=rv,
                vol_adj=vol_adj_old,
                reg_sc=reg_old,
                n1_pos=pos_old,
                tg_trend=trend,
                tg_score=s_cy,
                tf_score=tf_sc,
                tf_conf=tf_cf,
                cross_cons=cross,
                raw_regime_score=s_cy,
                n6_regime=None,
                n6_risk_budget=None,
                n6_pos=None,
                actionable_count=None,
                ret_avg=rew[i],
            )
        )
    return records


def run_full_cycle(cache_path: Path, cost_bps: float) -> int:
    if not cache_path.exists():
        print(f"未找到全周期指数缓存: {cache_path}")
        return 1

    records = load_full_cycle_records(cache_path)
    if not records:
        print("全周期指数缓存不足（需要至少 120 个交易日）")
        return 1
    vol_scales = compute_expanding_rel_vol_scales(records, min_warmup=20)
    bh = [1.0] * len(records)
    old = [r.n1_pos for r in records]
    m_a0 = build_model_a(records, vol_scales, neutral_base=0.60, slope=0.45)
    m_a8 = apply_buffer(m_a0, 0.08)
    m_a8_lo = apply_buffer(
        build_model_a(records, compute_expanding_rel_vol_scales(records, floor=0.60, min_warmup=20), neutral_base=0.55),
        0.08,
    )
    m_a8_hi = apply_buffer(
        build_model_a(records, compute_expanding_rel_vol_scales(records, floor=0.70, min_warmup=20), neutral_base=0.65),
        0.08,
    )

    hit_floor = sum(1 for r in records if (r.vol or 0.0) >= 0.30)
    avg_vol = statistics.mean(r.vol for r in records if r.vol is not None)
    print(
        f"全周期样本外区间: {records[0].date}–{records[-1].date} ({len(records)} 交易日) | "
        f"创业板 20d 波动率均值 {avg_vol:.1%} | vol>=30%(现行触发0.5地板): {hit_floor}/{len(records)} ({hit_floor/len(records):.1%})\n"
    )

    def _print_block(title: str, items: list[tuple[str, list[float]]], d0: Optional[str] = None, d1: Optional[str] = None) -> None:
        print(title)
        hdr = f"{'Model':<20} | {'Days':>4} | {'AvgPos':>6} | {'TotRet':>7} | {'AnnRet':>7} | {'MDD':>6} | {'Sharpe':>6} | {'Calmar':>6} | {'AnnTO':>5}"
        print(hdr)
        print("-" * len(hdr))
        for name, pos in items:
            m = evaluate(name, pos, records, cost_bps=cost_bps, date_start=d0, date_end=d1)
            print(
                f"{m['model']:<20} | {m['days']:>4d} | {m['avg_pos']:>6.3f} | "
                f"{m['ret_pct']:>+6.2f}% | {m['ann_ret']:>+6.2f}% | {m['mdd_pct']:>5.2f}% | "
                f"{m['sharpe']:>+6.2f} | {m['calmar']:>+6.2f} | {m['ann_to']:>5.2f}"
            )
        print()

    _print_block(
        f"=== 1. FULL CYCLE ({records[0].date} 至 {records[-1].date}) ===",
        [
            ("BH_100%_EW3", bh),
            ("Current_Node1", old),
            ("ModelA_0.60_NoBuf", m_a0),
            ("ModelA_0.60_Buf08", m_a8),
            ("ModelA_0.55_Buf08", m_a8_lo),
            ("ModelA_0.65_Buf08", m_a8_hi),
        ],
    )
    core = [("BH_100%_EW3", bh), ("Current_Node1", old), ("ModelA_0.60_Buf08", m_a8)]
    _print_block("=== 2. SUB-PERIOD A: 2024-02 至 2024-09-23 (924前筑底) ===", core, "2024-02-01", "2024-09-23")
    _print_block("=== 3. SUB-PERIOD B: 2024-09-24 至 2025-12-31 (924暴涨+结构牛) ===", core, "2024-09-24", "2025-12-31")
    _print_block("=== 4. SUB-PERIOD C: 2026-01-01 至 2026-11-26 (2026见顶熊市) ===", core, "2026-01-01", "2026-11-26")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Node 1 仓位参数样本外滚动标定回放")
    ap.add_argument("--daily-dir", default=str(PROJECT_ROOT / "data" / "got_daily"))
    ap.add_argument("--index-cache", default=str(PROJECT_ROOT / "data" / "_replay" / "index_ohlcv_cache.json"))
    ap.add_argument("--full-cycle", action="store_true", help="使用 2023–2026 完整牛熊指数缓存进行全周期验证")
    ap.add_argument("--cost-bps", type=float, default=15.0, help="单边交易成本(bps)")
    ap.add_argument("--recent", type=int, default=12, help="归档模式下打印最近 N 日逐日对照")
    args = ap.parse_args()

    if args.full_cycle:
        return run_full_cycle(Path(args.index_cache), cost_bps=args.cost_bps)

    records = load_daily_records(Path(args.daily_dir))
    if len(records) < 10:
        print(f"有效归档不足（{len(records)} 日），无法标定。")
        return 1

    valid_vol_cnt = sum(1 for r in records if r.vol is not None and abs(r.vol - 0.15) > 1e-3)
    print(
        f"样本区间: {records[0].date}–{records[-1].date} | 共 {len(records)} 日 | "
        f"真实波动率 {valid_vol_cnt} 日 | 单边成本 {args.cost_bps:.0f} bps\n"
    )

    vol_scales = compute_expanding_rel_vol_scales(records)
    mod_a = build_model_a(records, vol_scales)
    mod_a_b05 = apply_buffer(mod_a, 0.05)
    mod_a_b08 = apply_buffer(mod_a, 0.08)
    mod_a_b10 = apply_buffer(mod_a, 0.10)
    mod_a_sec = apply_sector_breadth_naive(records, mod_a)
    jmp25 = build_jump_model(records, vol_scales, 0.25)
    jmp35 = build_jump_model(records, vol_scales, 0.35)
    jmp35_b08 = apply_buffer(jmp35, 0.08)

    candidates = [
        ("Benchmark_100%_BH", [1.0] * len(records)),
        ("Current_Node1", [r.n1_pos for r in records]),
        ("Current_Node6_Final", [r.n6_pos if r.n6_pos is not None else r.n1_pos for r in records]),
        ("ModelA_RelVol+Signed", mod_a),
        ("ModelA_Buf_0.05", mod_a_b05),
        ("ModelA_Buf_0.08", mod_a_b08),
        ("ModelA_Buf_0.10", mod_a_b10),
        ("ModelA+SectorBreadth", mod_a_sec),
        ("Jump_lam0.25+RelVol", jmp25),
        ("Jump_lam0.35+RelVol", jmp35),
        ("Jump0.35+Buf0.08", jmp35_b08),
    ]

    header = (
        f"{'Model':<22} | {'AvgPos':>6} | {'Bull':>5} | {'Neut':>5} | {'Bear':>5} | "
        f"{'B-Be':>6} | {'Chg':>3} | {'TurnO':>5} | {'Ret%':>6} | {'MDD%':>5}"
    )
    print(header)
    print("-" * len(header))
    for name, pos in candidates:
        m = evaluate(name, pos, records, cost_bps=args.cost_bps)
        print(
            f"{m['model']:<22} | {m['avg_pos']:>6.3f} | {m['bull']:>5.3f} | "
            f"{m['neutral']:>5.3f} | {m['bear']:>5.3f} | {m['spread']:>+6.3f} | "
            f"{m['changes']:>3d} | {m['turnover']:>5.2f} | {m['ret_pct']:>+6.2f} | {m['mdd_pct']:>5.2f}"
        )

    if args.recent > 0:
        print(f"\n最近 {args.recent} 日逐日对照:")
        print(f"{'Date':<8} | {'Trend':<7} | {'tgSc':>5} | {'Vol':>4} | {'Act':>3} | {'CurN1':>5} | {'ModA':>5} | {'A+B08':>5} | {'A+Sec':>5}")
        print("-" * 74)
        for i in range(max(0, len(records) - args.recent), len(records)):
            r = records[i]
            v_str = f"{r.vol:.2f}" if r.vol is not None else "  NA"
            a_str = f"{r.actionable_count:3d}" if r.actionable_count is not None else " NA"
            print(
                f"{r.date:<8} | {r.tg_trend:<7} | {r.tg_score:>+5.2f} | {v_str:>4} | {a_str:>3} | "
                f"{r.n1_pos:>5.3f} | {mod_a[i]:>5.3f} | {mod_a_b08[i]:>5.3f} | {mod_a_sec[i]:>5.3f}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
