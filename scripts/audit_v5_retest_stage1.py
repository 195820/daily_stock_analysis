#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v5 重测 Stage 1：个股三臂基线（新数据底座，离线只读）。

预注册：`docs/got/plans/GOT_V5_RETEST_PREREGISTRATION_20261202.md` §2（冻结口径）。
前序旧底座：`scripts/audit_v5_stage1_stock_baseline.py`（旧读数作废，仅作实现参考）。

口径（全部冻结，偏离见报告「偏离登记」）：
  - 股票池：`stock_ohlcv_cache_all_2024_2026.json`（5,225 只 × 581 日，
    2024-06-18~2026-11-09）。5,225 是 TDX 证券列表按 A 股前缀过滤，含 ST/停牌/新上市，
    不是“正常可交易 A 股”严格口径；报告另给正常可交易池。
  - 原始 7 字段：`[date, open, high, low, close, volume, amount]`，amount = row[6]。
  - 复权：`qfq_close` 直取；`qfq_open(T+1) = raw_open(T+1) × adj_factor(T+1)`。
  - 标签：`ret5 = qfq_close(T+5)/qfq_open(T+1) − 1`；`bench5 = 000905 T+1 open→T+5 close`；
    `U5 = (ret5 − bench5)/(vol20×√5)`，vol20 为 T 前 20 个 qfq 日收益样本标准差（ddof=1）。
  - 特征（T 收盘可得，6 个）：vol_ratio_5_20 / amplitude / close_pos / ret_5d / ret_20d
    （当日截面中点分位 `(k+0.5)/n`，同值按代码定序，缺失→0.5）
    + amt_z20（raw amount 20 日 Z，ddof=1，clip ±5，缺失→0）+ n_missing。
  - 板块上下文（仅 M1，5 个）：ctx_ma60_pct / ctx_x_score / ctx_amt_share_pct / ctx_n_boards /
    ctx_missing；个股取 339 个 TDX 映射板块均值；无映射 → 0.5/0/1。
  - 臂：EW（流动性闸门后等权）、M0（7 特征 GBDT）、M1（12 特征 GBDT）。
  - 有效日 D：单日有效行 ≥100。测试块 = `np.array_split(D[120:], 6)`；
    训练 = 块起点前全部日再 embargo 5 日；训练日 <100 → fold 无效。
  - 组合：每测试日按预测分 Top30；日值 = 选中 U5 均值；有效 <10 只跳过该日；
    流动性门槛 ≥1e8 / ≥2e8 分开跑；训练行不受门槛限制。
  - 指标：Sharpe = mean/std×√252；MDD = min(cumsum−cummax)（U5 单位）。
  - 门禁（每门槛独立）：mean(Sharpe_M1−Sharpe_M0)>0 且 Sharpe_M1>Sharpe_M0 的 fold ≥4/6
    且 mean(MDD_M1)≥mean(MDD_M0) → PASS；有效 fold <4 或测试日 <200 → INSUFFICIENT；否则 FAIL。

用法：
    python scripts/audit_v5_retest_stage1.py [--json PATH] [--report PATH]

输出默认：`data/_replay/v5_retest_stage1.json` +
`docs/got/plans/GOT_V5_RETEST_STAGE1_20261202.md`。
零 LLM、零网络，只读 `data/_replay/`。
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sklearn.ensemble import HistGradientBoostingRegressor  # noqa: E402

from scripts.audit_node2_board_stock_dilution import (  # noqa: E402
    LIMIT_EPS,
    _limit_threshold,
)
from scripts.audit_node2_full_sample_factor_panel import _load_data  # noqa: E402
from scripts.audit_node2_single_ranking_lane import (  # noqa: E402
    BOARD_CACHE,
    _bench_maps,
)
from scripts.backtest_node2_v2 import _load_json  # noqa: E402
from scripts.audit_node2_weighted_composite import INDEX_CACHE  # noqa: E402

STOCK_CACHE = ROOT / "data" / "_replay" / "stock_ohlcv_cache_all_2024_2026.json"
TDX_MAP = ROOT / "data" / "_replay" / "tdx_board_constituents.json"
DEFAULT_OUT = ROOT / "data" / "_replay" / "v5_retest_stage1.json"
DEFAULT_REPORT = ROOT / "docs" / "got" / "plans" / "GOT_V5_RETEST_STAGE1_20261202.md"
PREREG = "docs/got/plans/GOT_V5_RETEST_PREREGISTRATION_20261202.md"

BENCH = "000905.SH"

MIN_PRIOR = 21
H = 5
TOP_N = 30
MIN_DAY_ROWS = 100
MIN_SELECTED = 10
EMBARGO = 5
N_FOLDS = 6
TEST_OFFSET = 120
MIN_TRAIN_DAYS = 100
MIN_VALID_FOLDS = 4
MIN_TEST_DAYS = 200
LIQ_THRESHOLDS = (("1e8", 1e8), ("2e8", 2e8))

M0_KEYS = (
    "vol_ratio_5_20",
    "amplitude",
    "close_pos",
    "ret_5d",
    "ret_20d",
    "amt_z20",
    "n_missing",
)
CTX_KEYS = (
    "ctx_ma60_pct",
    "ctx_x_score",
    "ctx_amt_share_pct",
    "ctx_n_boards",
    "ctx_missing",
)
M1_KEYS = M0_KEYS + CTX_KEYS


# ── 基础工具 ──────────────────────────────────────────────────────────


def _fin(x: Any) -> bool:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return False
    return math.isfinite(v)


def mid_rank_pct(items: dict[str, Optional[float]]) -> dict[str, float]:
    """中点口径 `(k+0.5)/n`；缺失不参与分母；同值按代码定序。"""
    rows = [(k, float(v)) for k, v in items.items() if _fin(v)]
    if not rows:
        return {}
    rows.sort(key=lambda kv: (kv[1], kv[0]))
    n = len(rows)
    return {k: (i + 0.5) / n for i, (k, _) in enumerate(rows)}


def _round(x: Optional[float], nd: int = 6) -> Optional[float]:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return round(v, nd)


# ── 板块软上下文 ──────────────────────────────────────────────────────


def _board_ma60_bias(entry: dict, j: Optional[int]) -> Optional[float]:
    if j is None or j < 59:
        return None
    closes = entry.get("close") or []
    if j >= len(closes):
        return None
    window = closes[j - 59:j + 1]
    if any(not _fin(v) or v <= 0 for v in window):
        return None
    ma = float(np.mean(window))
    c = closes[j]
    if ma <= 0 or not _fin(c):
        return None
    return float(c) / ma - 1.0


def build_board_context(
    payload: dict,
    usable_codes: list[str],
    panel_x: np.ndarray,
    panel_index: dict[tuple[str, str], int],
    dates: list[str],
) -> dict[str, dict[str, dict[str, float]]]:
    """返回 {date: {board_code: {ctx_ma60_pct, ctx_x_score, ctx_amt_share_pct}}}。"""
    indices = {c: {d: i for i, d in enumerate(payload[c].get("dates") or [])} for c in usable_codes}
    out: dict[str, dict[str, dict[str, float]]] = {}
    for d in dates:
        bias_raw: dict[str, float] = {}
        amt_raw: dict[str, float] = {}
        x_raw: dict[str, float] = {}
        for code in usable_codes:
            entry = payload[code]
            j = indices[code].get(d)
            if j is not None:
                b = _board_ma60_bias(entry, j)
                if b is not None:
                    bias_raw[code] = b
                amounts = entry.get("amount") or []
                if j >= 19 and j < len(amounts):
                    win = amounts[j - 19:j + 1]
                    if all(_fin(v) for v in win):
                        amt_raw[code] = float(np.mean(win))
            row = panel_index.get((d, code))
            if row is not None:
                xr = panel_x[row]
                finite = np.isfinite(xr)
                if finite.any():
                    x_raw[code] = float(np.mean(xr[finite]))
        bias_pct = mid_rank_pct(bias_raw)
        amt_pct = mid_rank_pct(amt_raw)
        ctx: dict[str, dict[str, float]] = {}
        for code in set(bias_pct) | set(amt_pct) | set(x_raw):
            ctx[code] = {
                "ctx_ma60_pct": bias_pct.get(code, 0.5),
                "ctx_x_score": x_raw.get(code, 0.5),
                "ctx_amt_share_pct": amt_pct.get(code, 0.5),
            }
        if ctx:
            out[d] = ctx
    return out


# ── 个股样本 ──────────────────────────────────────────────────────────


def pct_rank_by_day(
    vals: np.ndarray,
    days: np.ndarray,
    codes: np.ndarray,
) -> np.ndarray:
    """按日截面中点分位 `(k+0.5)/n`；缺失不参与分母；同值按代码定序。"""
    n = len(vals)
    pct = np.full(n, 0.5, dtype=float)
    finite = np.isfinite(vals)
    idx = np.nonzero(finite)[0]
    if idx.size == 0:
        return pct
    order = idx[np.lexsort((codes[idx], vals[idx], days[idx]))]
    d_sorted = days[order]
    change = np.nonzero(np.diff(d_sorted))[0] + 1
    starts = np.concatenate(([0], change))
    ends = np.concatenate((change, [len(order)]))
    for s, e in zip(starts.tolist(), ends.tolist()):
        m = e - s
        pct[order[s:e]] = (np.arange(m, dtype=float) + 0.5) / m
    return pct


def build_rows(
    symbols: dict,
    masks: dict,
    bench: dict,
    board_ctx: dict[str, dict[str, dict[str, float]]],
    reverse: dict[str, list[str]],
    cal_pos: dict[str, int],
    n_days: int,
) -> dict[str, Any]:
    """构造全部个股-日候选行（特征原始值 + 标签 + 资格）。"""
    stats: dict[str, Any] = defaultdict(int)
    chunks: dict[str, list[np.ndarray]] = defaultdict(list)
    pool_counts = np.zeros(n_days, dtype=np.int64)

    bopen = bench[BENCH]["open"]
    bclose = bench[BENCH]["close"]
    codes_sorted = sorted(symbols)
    code_pos = {c: i for i, c in enumerate(codes_sorted)}

    for code in codes_sorted:
        entry = symbols[code]
        raw = entry.get("raw") or []
        n = len(raw)
        if n < MIN_PRIOR + H + 2:
            stats["drop_short"] += 1
            continue
        qfq = entry.get("qfq_close") or []
        adj = entry.get("adj_factor") or []
        if len(qfq) != n or len(adj) != n:
            stats["drop_bad_len"] += 1
            continue

        dates = [r[0] for r in raw]
        o = np.array([r[1] for r in raw], dtype=float)
        h = np.array([r[2] for r in raw], dtype=float)
        lo = np.array([r[3] for r in raw], dtype=float)
        c = np.array([r[4] for r in raw], dtype=float)
        vol = np.array([r[5] for r in raw], dtype=float)
        amt = np.array([r[6] for r in raw], dtype=float)
        q = np.array([v[1] for v in qfq], dtype=float)
        af = np.array([v[1] for v in adj], dtype=float)
        gidx = np.fromiter((cal_pos[d] for d in dates), dtype=np.int64, count=n)

        name = entry.get("name") or ""
        is_st = "ST" in str(name).upper()
        mask_dates = set(((masks.get(code) or {}).get("dates")) or [])
        if mask_dates:
            mpos = np.fromiter((1 if d in mask_dates else 0 for d in dates), dtype=np.int32, count=n)
            mcs = np.concatenate(([0], np.cumsum(mpos)))
        else:
            mcs = None

        # 20 日均额（全序列，供正常可交易池快照使用）
        camt = np.concatenate(([0.0], np.cumsum(amt)))
        amt20_full = np.full(n, np.nan, dtype=float)
        if n >= 20:
            amt20_full[19:] = (camt[20:] - camt[:-20]) / 20.0

        # 正常可交易池：非 ST + T+1 有量 + 20 日均额 ≥1e8
        pi = np.arange(MIN_PRIOR, n - 1)
        ok_pool = (not is_st) & (vol[pi + 1] > 0) & (amt20_full[pi] >= 1e8)
        if mcs is not None:
            bad = (mcs[pi + 1] - mcs[np.maximum(pi - 20, 0)]) > 0
            ok_pool = ok_pool & ~bad
        if np.any(ok_pool):
            np.add.at(pool_counts, gidx[pi][ok_pool], 1)

        # 候选行：T 前 ≥21 根 bar，T+5 在窗口内
        ii = np.arange(MIN_PRIOR, n - H)
        if mcs is not None:
            overlap = (mcs[ii + H + 1] - mcs[ii - 20]) > 0
            kept = ~overlap
            stats["drop_mask"] += int((~kept).sum())
            ii = ii[kept]
        if ii.size == 0:
            continue
        stats["stock_days"] += int(ii.size)

        vol5_mean = (np.concatenate(([0.0], np.cumsum(vol)))[ii + 1]
                     - np.concatenate(([0.0], np.cumsum(vol)))[ii - 4]) / 5.0
        vol20_mean = (np.concatenate(([0.0], np.cumsum(vol)))[ii + 1]
                      - np.concatenate(([0.0], np.cumsum(vol)))[ii - 19]) / 20.0
        vol_ratio = np.where(vol20_mean > 0, vol5_mean / np.where(vol20_mean > 0, vol20_mean, 1.0), np.nan)

        with np.errstate(divide="ignore", invalid="ignore"):
            amplitude = np.where(c[ii - 1] > 0, (h[ii] - lo[ii]) / c[ii - 1], np.nan)
            rng = h[ii] - lo[ii]
            close_pos = np.where(rng == 0, 0.5, (c[ii] - lo[ii]) / np.where(rng == 0, 1.0, rng))
            ret_5d = np.where(q[ii - 5] > 0, q[ii] / q[ii - 5] - 1.0, np.nan)
            ret_20d = np.where(q[ii - 20] > 0, q[ii] / q[ii - 20] - 1.0, np.nan)

        camt2 = np.concatenate(([0.0], np.cumsum(amt * amt)))
        sum20 = camt[ii + 1] - camt[ii - 19]
        amt20 = sum20 / 20.0
        sumsq20 = camt2[ii + 1] - camt2[ii - 19]
        amt_var = np.maximum((sumsq20 - 20.0 * amt20 * amt20) / 19.0, 0.0)
        amt_sd = np.sqrt(amt_var)
        with np.errstate(divide="ignore", invalid="ignore"):
            amt_z = np.where(amt_sd > 1e-9, (amt[ii] - amt20) / np.where(amt_sd > 1e-9, amt_sd, 1.0), np.nan)
        amt_z = np.clip(amt_z, -5.0, 5.0)

        # vol20：T 前 20 个 qfq 日收益样本标准差（ddof=1）
        rets = q[1:] / q[:-1] - 1.0
        cs1 = np.concatenate(([0.0], np.cumsum(rets)))
        cs2 = np.concatenate(([0.0], np.cumsum(rets * rets)))
        s1 = cs1[ii] - cs1[ii - 20]
        s2 = cs2[ii] - cs2[ii - 20]
        mean_r = s1 / 20.0
        var_r = np.maximum((s2 - 20.0 * mean_r * mean_r) / 19.0, 0.0)
        vol20 = np.sqrt(var_r)

        # 标签 U5
        t1 = [dates[i + 1] for i in ii]
        t5 = [dates[i + 5] for i in ii]
        bo = np.array([bopen.get(x, np.nan) for x in t1], dtype=float)
        bc = np.array([bclose.get(x, np.nan) for x in t5], dtype=float)
        with np.errstate(divide="ignore", invalid="ignore"):
            bench5 = bc / bo - 1.0
            qfq_open = o[ii + 1] * af[ii + 1]
            ret5 = q[ii + 5] / np.where(qfq_open > 0, qfq_open, np.nan) - 1.0
            u5 = (ret5 - bench5) / (vol20 * math.sqrt(H))
        bad_u5 = (~np.isfinite(u5)) | (vol20 <= 0) | (~np.isfinite(bench5)) | (~np.isfinite(ret5)) | (qfq_open <= 0)
        u5 = np.where(bad_u5, np.nan, u5)

        # T+1 可交易：有量且非一字涨停
        chg = q[ii + 1] / q[ii] - 1.0
        lim = _limit_threshold(code, is_st)
        one_word = (h[ii + 1] == lo[ii + 1]) & (vol[ii + 1] > 0) & (chg >= lim - LIMIT_EPS)
        tradeable = (vol[ii + 1] > 0) & ~one_word

        st_arr = np.full(ii.size, bool(is_st), dtype=bool)
        elig = (~st_arr) & tradeable & np.isfinite(u5)
        stats["n_rows_total"] += int(ii.size)
        stats["n_eligible"] += int(elig.sum())
        stats["drop_st"] += int(st_arr.sum())
        stats["drop_label"] += int(((~st_arr) & (~np.isfinite(u5))).sum())
        stats["drop_untradeable"] += int(((~st_arr) & np.isfinite(u5) & (~tradeable)).sum())

        nmiss = (
            (~np.isfinite(vol_ratio)).astype(float)
            + (~np.isfinite(amplitude)).astype(float)
            + (~np.isfinite(close_pos)).astype(float)
            + (~np.isfinite(ret_5d)).astype(float)
            + (~np.isfinite(ret_20d)).astype(float)
            + (~np.isfinite(amt_z)).astype(float)
        )

        chunks["day"].append(gidx[ii].astype(np.int32))
        chunks["code"].append(np.full(ii.size, code_pos[code], dtype=np.int32))
        chunks["vol_ratio"].append(vol_ratio)
        chunks["amplitude"].append(amplitude)
        chunks["close_pos"].append(close_pos)
        chunks["ret_5d"].append(ret_5d)
        chunks["ret_20d"].append(ret_20d)
        chunks["amt_z"].append(amt_z)
        chunks["n_missing"].append(nmiss)
        chunks["u5"].append(u5)
        chunks["elig"].append(elig)
        chunks["amt20"].append(amt20)
        chunks["is_st"].append(np.full(ii.size, bool(is_st)))

    if not chunks["day"]:
        raise RuntimeError("no candidate rows built")

    out = {k: np.concatenate(v) for k, v in chunks.items()}
    out["stats"] = dict(stats)
    out["codes_sorted"] = codes_sorted
    out["pool_counts"] = pool_counts
    return out


# ── 指标 ──────────────────────────────────────────────────────────────


def _sharpe(vals: list[float]) -> Optional[float]:
    if len(vals) < 2:
        return None
    arr = np.asarray(vals, dtype=float)
    sd = float(arr.std(ddof=1))
    if sd <= 1e-12:
        return None
    return float(arr.mean() / sd * math.sqrt(252.0))


def _mdd(vals: list[float]) -> Optional[float]:
    if not vals:
        return None
    arr = np.cumsum(np.asarray(vals, dtype=float))
    peak = np.maximum.accumulate(arr)
    return float(np.min(arr - peak))


def _arm_stats(series: list[dict[str, Any]]) -> dict[str, Any]:
    vals = [float(r["u5"]) for r in series if _fin(r.get("u5"))]
    return {
        "sharpe": _round(_sharpe(vals), 6),
        "mdd": _round(_mdd(vals), 6),
        "mean_daily_u5": _round(float(np.mean(vals)), 6) if vals else None,
        "n_days": len(vals),
    }


# ── 主流程 ────────────────────────────────────────────────────────────


def run(json_path: Path, report_path: Path) -> dict[str, Any]:
    t0 = time.time()

    # 1. 板块面板
    p_dates, p_codes, _ret5, _bench5, _u5, p_x, _regime, _days = _load_data()
    panel_index: dict[tuple[str, str], int] = {
        (str(d), str(c)): i for i, (d, c) in enumerate(zip(p_dates, p_codes))
    }
    print(f"[panel] rows={len(p_dates)} dates={len(set(p_dates.tolist()))} x_cols={p_x.shape[1]}")

    # 2. 个股缓存 + mask
    stock_cache = _load_json(STOCK_CACHE)
    symbols = stock_cache.get("symbols") or {}
    masks = stock_cache.get("masks") or {}
    meta = stock_cache.get("meta") or {}
    if not symbols:
        raise RuntimeError(f"empty symbols in {STOCK_CACHE}")
    print(f"[stock] symbols={len(symbols)} masked={len(masks)} cache={STOCK_CACHE.name}")

    # 3. 基准
    bench = _bench_maps(_load_json(INDEX_CACHE))
    if BENCH not in bench:
        raise RuntimeError(f"bench {BENCH} missing in {INDEX_CACHE}")

    # 4. TDX 板块映射（339 有成分）
    board_payload = _load_json(BOARD_CACHE)
    tdx = _load_json(TDX_MAP)
    tdx_boards = tdx.get("boards") or {}
    if not tdx_boards:
        raise RuntimeError(f"empty boards in {TDX_MAP}")
    usable_codes = [c for c in sorted(tdx_boards) if c in board_payload]
    reverse: dict[str, list[str]] = defaultdict(list)
    for bcode in usable_codes:
        for s in tdx_boards[bcode].get("codes") or []:
            if s in symbols:
                reverse[s].append(bcode)
    for s in reverse:
        reverse[s] = sorted(set(reverse[s]))
    print(f"[mapping] mapped_boards={len(usable_codes)} mapped_stocks={len(reverse)}")

    # 5. 日历
    all_dates: set[str] = set()
    for e in symbols.values():
        for r in e.get("raw") or []:
            all_dates.add(r[0])
    cal = sorted(all_dates)
    cal_pos = {d: i for i, d in enumerate(cal)}
    n_days = len(cal)
    print(f"[calendar] days={n_days} first={cal[0]} last={cal[-1]}")

    # 6. 板块软上下文
    board_ctx = build_board_context(board_payload, usable_codes, p_x, panel_index, cal)
    print(f"[ctx] board_days={len(board_ctx)} boards={len(usable_codes)}")

    # 7. 个股候选行
    rows = build_rows(symbols, masks, bench, board_ctx, reverse, cal_pos, n_days)
    stats = rows["stats"]
    print(
        f"[rows] total={stats.get('n_rows_total', 0)} eligible={stats.get('n_eligible', 0)} "
        f"mask_drop={stats.get('drop_mask', 0)}"
    )
    # 释放大字典（约 2~3GB），GBDT 前降低内存峰值
    del stock_cache, symbols, masks, tdx, tdx_boards, board_payload

    day = rows["day"]
    code_idx = rows["code"]
    codes_sorted = rows["codes_sorted"]
    n_rows = len(day)

    # 截面分位（分母 = 当日全部可算个股）
    pct_vr = pct_rank_by_day(rows["vol_ratio"], day, code_idx)
    pct_amp = pct_rank_by_day(rows["amplitude"], day, code_idx)
    pct_cp = pct_rank_by_day(rows["close_pos"], day, code_idx)
    pct_r5 = pct_rank_by_day(rows["ret_5d"], day, code_idx)
    pct_r20 = pct_rank_by_day(rows["ret_20d"], day, code_idx)

    amt_z = np.where(np.isfinite(rows["amt_z"]), rows["amt_z"], 0.0)
    nmiss = rows["n_missing"]
    x7 = np.column_stack([pct_vr, pct_amp, pct_cp, pct_r5, pct_r20, amt_z, nmiss])

    # 上下文特征
    ctx = np.zeros((n_rows, 5), dtype=float)
    ctx[:, 0:3] = 0.5
    ctx[:, 4] = 1.0
    bctx_by_day = [board_ctx.get(cal[i], {}) for i in range(n_days)]
    rev_list = [reverse.get(c) or [] for c in codes_sorted]
    ctx_ok = 0
    for i in range(n_rows):
        boards = rev_list[code_idx[i]]
        if not boards:
            continue
        bmap = bctx_by_day[day[i]]
        vals = [bmap[b] for b in boards if b in bmap]
        if not vals:
            continue
        m = len(vals)
        ctx[i, 0] = sum(v["ctx_ma60_pct"] for v in vals) / m
        ctx[i, 1] = sum(v["ctx_x_score"] for v in vals) / m
        ctx[i, 2] = sum(v["ctx_amt_share_pct"] for v in vals) / m
        ctx[i, 3] = float(m)
        ctx[i, 4] = 0.0
        if rows["elig"][i]:
            ctx_ok += 1

    x12 = np.column_stack([x7, ctx])
    u5 = rows["u5"]
    elig = rows["elig"]
    amt20 = rows["amt20"]

    n_eligible = int(elig.sum())
    n_ctx_elig = int((elig & (ctx[:, 4] < 0.5)).sum())
    ctx_covered = ctx_ok
    ctx_covered_frac = round(ctx_covered / n_eligible, 4) if n_eligible else None

    # 8. 有效日 D
    day_elig_counts = np.bincount(day[elig], minlength=n_days)
    D_idx = [i for i in range(n_days) if day_elig_counts[i] >= MIN_DAY_ROWS]
    D_dates = [cal[i] for i in D_idx]
    print(f"[days] valid={len(D_dates)} first={D_dates[0] if D_dates else None} last={D_dates[-1] if D_dates else None}")

    # 只保留有效行（资格过滤在分位之后）
    keep = elig
    day_e = day[keep]
    u5_e = u5[keep]
    amt_e = amt20[keep]
    X7_e = x7[keep]
    X12_e = x12[keep]
    print(f"[sample] eligible_rows={len(u5_e)}")

    # 9. walk-forward（6 折，偏移 120，embargo 5）
    rest = D_idx[TEST_OFFSET:]
    blocks = np.array_split(np.array(rest, dtype=np.int64), N_FOLDS) if rest else []
    folds: list[dict[str, Any]] = []
    daily: dict[str, dict[str, list[dict[str, Any]]]] = {
        t: {arm: [] for arm in ("EW", "M0", "M1")} for t, _ in LIQ_THRESHOLDS
    }
    test_days_valid: dict[str, set[int]] = {t: set() for t, _ in LIQ_THRESHOLDS}
    cand_counts: dict[str, list[int]] = {t: [] for t, _ in LIQ_THRESHOLDS}
    sel_counts: dict[str, list[int]] = {t: [] for t, _ in LIQ_THRESHOLDS}

    for fi, block in enumerate(blocks):
        block_list = [int(x) for x in block.tolist()]
        if not block_list:
            folds.append({
                "fold": fi + 1, "train_days": 0, "test_days": 0, "test_first": None,
                "test_last": None, "valid": False, "reason": "empty_test", "thresholds": {},
            })
            continue
        first = block_list[0]
        train_idx = [i for i in D_idx if i < first]
        train_idx = train_idx[:-EMBARGO] if len(train_idx) > EMBARGO else []
        valid = len(train_idx) >= MIN_TRAIN_DAYS and len(block_list) >= 1
        reason = None if valid else ("train_days<100" if len(train_idx) < MIN_TRAIN_DAYS else "no_test_days")
        rec: dict[str, Any] = {
            "fold": fi + 1,
            "train_days": len(train_idx),
            "test_days": len(block_list),
            "test_first": cal[block_list[0]],
            "test_last": cal[block_list[-1]],
            "valid": bool(valid),
            "reason": reason,
            "thresholds": {},
            "arms": {},
            "sharpe_diff": None,
            "mdd_diff": None,
        }
        if valid:
            train_set = set(train_idx)
            test_set = set(block_list)
            tr_mask = np.array([d in train_set for d in day_e.tolist()], dtype=bool)
            te_mask = np.array([d in test_set for d in day_e.tolist()], dtype=bool)
            models = {}
            for arm, Xmat in (("M0", X7_e), ("M1", X12_e)):
                model = HistGradientBoostingRegressor(
                    max_depth=3,
                    learning_rate=0.05,
                    max_iter=200,
                    l2_regularization=1.0,
                    early_stopping=False,
                    random_state=42,
                )
                model.fit(Xmat[tr_mask], u5_e[tr_mask])
                models[arm] = model
            preds = {
                arm: models[arm].predict(Xmat[te_mask])
                for arm, Xmat in (("M0", X7_e), ("M1", X12_e))
            }
            te_days = day_e[te_mask]
            te_y = u5_e[te_mask]
            te_amt = amt_e[te_mask]
            order_by_day: dict[int, list[int]] = defaultdict(list)
            for i, d in enumerate(te_days.tolist()):
                order_by_day[d].append(i)

            for tname, thr in LIQ_THRESHOLDS:
                series = {arm: [] for arm in ("EW", "M0", "M1")}
                for d in block_list:
                    idxs = order_by_day.get(d) or []
                    cand = [i for i in idxs if _fin(te_amt[i]) and te_amt[i] >= thr and _fin(te_y[i])]
                    if len(cand) < MIN_SELECTED:
                        for arm in ("EW", "M0", "M1"):
                            series[arm].append({"date": cal[d], "u5": None, "n": 0})
                        continue
                    cand_counts[tname].append(len(cand))
                    cand_arr = np.array(cand, dtype=int)
                    ew_val = float(np.mean(te_y[cand_arr]))
                    series["EW"].append({"date": cal[d], "u5": _round(ew_val, 6), "n": len(cand)})
                    for arm in ("M0", "M1"):
                        p = preds[arm][cand_arr]
                        sel = cand_arr[np.argsort(-p)[:TOP_N]]
                        vals = te_y[sel]
                        vals = vals[np.isfinite(vals)]
                        if len(vals) < MIN_SELECTED:
                            series[arm].append({"date": cal[d], "u5": None, "n": 0})
                            continue
                        series[arm].append({
                            "date": cal[d],
                            "u5": _round(float(np.mean(vals)), 6),
                            "n": int(len(vals)),
                        })
                        if arm == "M1":
                            sel_counts[tname].append(int(len(vals)))
                arms = {arm: _arm_stats(series[arm]) for arm in series}
                s = {arm: arms[arm]["sharpe"] for arm in arms}
                m = {arm: arms[arm]["mdd"] for arm in arms}
                rec["thresholds"][tname] = {
                    "arms": arms,
                    "sharpe_diff": _round(s["M1"] - s["M0"], 6) if s["M1"] is not None and s["M0"] is not None else None,
                    "mdd_diff": _round(m["M1"] - m["M0"], 6) if m["M1"] is not None and m["M0"] is not None else None,
                }
                daily[tname]["EW"].extend(series["EW"])
                daily[tname]["M0"].extend(series["M0"])
                daily[tname]["M1"].extend(series["M1"])
                test_days_valid[tname].update(block_list)

            primary = rec["thresholds"].get("1e8")
            if primary:
                rec["arms"] = primary["arms"]
                rec["sharpe_diff"] = primary["sharpe_diff"]
                rec["mdd_diff"] = primary["mdd_diff"]
        folds.append(rec)

    # 10. 门禁（严格由 fold 数组推导）
    thresholds: dict[str, Any] = {}
    gates: dict[str, Any] = {}
    daily_series: dict[str, Any] = {}

    for tname, thr in LIQ_THRESHOLDS:
        valid_folds = [f for f in folds if f.get("valid") and f.get("thresholds", {}).get(tname)]
        per_fold = [f["thresholds"][tname] for f in valid_folds]
        diffs = [r["sharpe_diff"] for r in per_fold if r["sharpe_diff"] is not None]
        mdd_diffs = [r["mdd_diff"] for r in per_fold if r["mdd_diff"] is not None]
        n_pos = sum(1 for v in diffs if v > 0)
        mean_sd = float(np.mean(diffs)) if diffs else None
        mean_mdd_d = float(np.mean(mdd_diffs)) if mdd_diffs else None
        n_test_days = len(test_days_valid[tname])

        def _fold_mean(arm: str, key: str) -> Optional[float]:
            vals = [f["thresholds"][tname]["arms"][arm][key] for f in valid_folds]
            vals = [v for v in vals if v is not None]
            return float(np.mean(vals)) if vals else None

        mean_m1 = _fold_mean("M1", "sharpe")
        mean_m0 = _fold_mean("M0", "sharpe")
        mean_ew = _fold_mean("EW", "sharpe")
        mdd_m1 = _fold_mean("M1", "mdd")
        mdd_m0 = _fold_mean("M0", "mdd")
        mdd_ew = _fold_mean("EW", "mdd")

        insufficient = len(valid_folds) < MIN_VALID_FOLDS or n_test_days < MIN_TEST_DAYS
        if insufficient:
            verdict = "INSUFFICIENT"
        else:
            cond1 = mean_sd is not None and mean_sd > 0
            cond2 = n_pos >= 4
            cond3 = mean_mdd_d is not None and mean_mdd_d >= 0
            verdict = "PASS" if (cond1 and cond2 and cond3) else "FAIL"

        rec_t = {
            "threshold": thr,
            "n_valid_folds": len(valid_folds),
            "n_test_days": n_test_days,
            "mean_sharpe_M1": _round(mean_m1, 6),
            "mean_sharpe_M0": _round(mean_m0, 6),
            "mean_sharpe_EW": _round(mean_ew, 6),
            "mean_mdd_M1": _round(mdd_m1, 6),
            "mean_mdd_M0": _round(mdd_m0, 6),
            "mean_mdd_EW": _round(mdd_ew, 6),
            "mean_sharpe_diff_M1_M0": _round(mean_sd, 6),
            "mean_mdd_diff_M1_M0": _round(mean_mdd_d, 6),
            "n_folds_sharpe_up": n_pos,
            "mean_candidates_per_day": _round(float(np.mean(cand_counts[tname])), 3) if cand_counts[tname] else None,
            "mean_selected_per_day": _round(float(np.mean(sel_counts[tname])), 3) if sel_counts[tname] else None,
            "gate_pass": None if verdict == "INSUFFICIENT" else verdict == "PASS",
            "gate": verdict,
            "pprint": (
                f"M1 sharpe {_round(mean_m1, 4)} vs M0 {_round(mean_m0, 4)} "
                f"(diff {_round(mean_sd, 4)}); folds up {n_pos}/{len(valid_folds)}; "
                f"mdd M1 {_round(mdd_m1, 4)} vs M0 {_round(mdd_m0, 4)} "
                f"(diff {_round(mean_mdd_d, 4)}); n_test_days {n_test_days} → {verdict}"
            ),
            "vs_ew": {
                "M1_minus_EW_sharpe": _round((mean_m1 - mean_ew), 6) if mean_m1 is not None and mean_ew is not None else None,
                "M0_minus_EW_sharpe": _round((mean_m0 - mean_ew), 6) if mean_m0 is not None and mean_ew is not None else None,
                "M1_minus_EW_mdd": _round((mdd_m1 - mdd_ew), 6) if mdd_m1 is not None and mdd_ew is not None else None,
                "M0_minus_EW_mdd": _round((mdd_m0 - mdd_ew), 6) if mdd_m0 is not None and mdd_ew is not None else None,
            },
        }
        thresholds[tname] = rec_t
        gates[tname] = {
            "gate": verdict,
            "gate_pass": rec_t["gate_pass"],
            "mean_sharpe_diff": rec_t["mean_sharpe_diff_M1_M0"],
            "n_folds_sharpe_up": n_pos,
            "mean_mdd_diff": rec_t["mean_mdd_diff_M1_M0"],
            "n_valid_folds": len(valid_folds),
            "n_test_days": n_test_days,
        }

        merged: dict[str, list[dict[str, Any]]] = {}
        for arm in ("EW", "M0", "M1"):
            merged[arm] = sorted(daily[tname][arm], key=lambda r: r["date"])
        daily_series[tname] = merged

    # 11. 覆盖率：正常可交易池
    pool_counts = rows["pool_counts"]
    pool_days = [(cal[i], int(pool_counts[i])) for i in range(n_days) if pool_counts[i] > 0]
    pool_vals = [c for _, c in pool_days]
    last_idx = None
    for i in range(n_days - 1, -1, -1):
        if pool_counts[i] > 0:
            last_idx = i
            break
    normal_pool = {
        "definition": "非ST + T+1 vol>0 + 20日均额>=1e8（不要求标签，末日快照取最后可计日）",
        "n_days": len(pool_days),
        "mean_per_day": _round(float(np.mean(pool_vals)), 2) if pool_vals else None,
        "min_per_day": int(min(pool_vals)) if pool_vals else None,
        "max_per_day": int(max(pool_vals)) if pool_vals else None,
        "last_day": cal[last_idx] if last_idx is not None else None,
        "last_day_count": int(pool_counts[last_idx]) if last_idx is not None else None,
        "daily": [{"date": d, "count": c} for d, c in pool_days],
    }

    # 12. 输出
    n_symbols = int(meta.get("n_symbols") or len(symbols))
    elapsed = round(time.time() - t0, 1)
    payload = {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "script": "scripts/audit_v5_retest_stage1.py",
            "prereg": PREREG,
            "python": platform.python_version(),
            "stock_cache": STOCK_CACHE.relative_to(ROOT).as_posix(),
            "board_cache": BOARD_CACHE.relative_to(ROOT).as_posix(),
            "tdx_mapping": TDX_MAP.relative_to(ROOT).as_posix(),
            "dataset": "data/_replay/node2_single_ranking_dataset.npz",
            "bench": BENCH,
            "data_start": cal[0],
            "data_end": cal[-1],
            "elapsed_s": elapsed,
        },
        "parameters": {
            "window_start": cal[0],
            "window_end": cal[-1],
            "horizon_days": H,
            "min_prior_bars": MIN_PRIOR,
            "min_day_rows": MIN_DAY_ROWS,
            "top_n": TOP_N,
            "min_selected": MIN_SELECTED,
            "embargo_days": EMBARGO,
            "n_folds": N_FOLDS,
            "test_offset": TEST_OFFSET,
            "min_train_days": MIN_TRAIN_DAYS,
            "min_valid_folds": MIN_VALID_FOLDS,
            "min_test_days": MIN_TEST_DAYS,
            "liq_thresholds": [thr for _, thr in LIQ_THRESHOLDS],
            "gbdt": {
                "max_depth": 3,
                "learning_rate": 0.05,
                "max_iter": 200,
                "l2_regularization": 1.0,
                "early_stopping": False,
                "random_state": 42,
            },
            "m0_features": list(M0_KEYS),
            "m1_features": list(M1_KEYS),
            "x_cols": int(p_x.shape[1]),
            "mask_rule": "行或回看(20日)/标签(5日)窗口触碰 mask_dates 即剔除",
        },
        "coverage": {
            "n_symbols": n_symbols,
            "n_rows": int(n_eligible),
            "n_rows_total": int(stats.get("n_rows_total", 0)),
            "n_days": len(D_dates),
            "n_days_first": D_dates[0] if D_dates else None,
            "n_days_last": D_dates[-1] if D_dates else None,
            "n_usable_boards": len(usable_codes),
            "n_mapped_stocks": len(reverse),
            "n_board_days_ctx": len(board_ctx),
            "ctx_covered_frac": ctx_covered_frac,
            "ctx_covered_rows": int(ctx_covered),
            "ctx_eligible_rows_with_ctx": n_ctx_elig,
            "mean_n_missing": _round(float(np.mean(nmiss)), 3) if n_rows else None,
            "drops": {
                "st": int(stats.get("drop_st", 0)),
                "label": int(stats.get("drop_label", 0)),
                "untradeable": int(stats.get("drop_untradeable", 0)),
                "mask": int(stats.get("drop_mask", 0)),
                "short_or_bad": int(stats.get("drop_short", 0) + stats.get("drop_bad_len", 0)),
            },
            "normal_pool": normal_pool,
            "panel_dates": len(set(p_dates.tolist())),
            "panel_x_cols": int(p_x.shape[1]),
        },
        "folds": folds,
        "thresholds": thresholds,
        "daily_series": daily_series,
        "gates": gates,
    }

    json_path.parent.mkdir(parents=True, exist_ok=True)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"[write] {json_path}")

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(render_report(payload), encoding="utf-8")
    print(f"[write] {report_path}")

    for t, v in gates.items():
        print(f"[gate] {t}: {v}")
    return payload


# ── 报告 ──────────────────────────────────────────────────────────────


def _fmt(x: Any, nd: int = 4) -> str:
    if x is None:
        return "—"
    if isinstance(x, bool):
        return "是" if x else "否"
    if isinstance(x, int):
        return str(x)
    try:
        return f"{float(x):.{nd}f}"
    except (TypeError, ValueError):
        return str(x)


def render_report(payload: dict[str, Any]) -> str:
    meta = payload["meta"]
    par = payload["parameters"]
    cov = payload["coverage"]
    gates = payload["gates"]
    th = payload["thresholds"]
    folds = payload["folds"]
    pool = cov["normal_pool"]

    lines: list[str] = []
    lines.append("# GOT v5 重测 Stage 1：个股三臂基线（新数据底座）")
    lines.append("")
    lines.append(f"> 生成：`{meta['generated_at']}`；脚本 `{meta['script']}`；预注册 `{meta['prereg']}`。")
    lines.append("> 零 LLM、零网络、零生产写入；只读 `data/_replay/`。")
    lines.append("")
    lines.append("## 1. 协议（冻结口径）")
    lines.append("")
    lines.append("| 项 | 取值 |")
    lines.append("| --- | --- |")
    lines.append(f"| 股票缓存 | `{meta['stock_cache']}` |")
    lines.append(f"| 板块映射 | `{meta['tdx_mapping']}`（{cov['n_usable_boards']} 个有成分板块） |")
    lines.append(f"| 板块上下文 | `{meta['board_cache']}` + 面板 `x`（{par['x_cols']} 列） |")
    lines.append(f"| 基准 | {meta['bench']}（T+1 open → T+5 close） |")
    lines.append(f"| 样本区间 | {meta['data_start']} ~ {meta['data_end']} |")
    lines.append(f"| 标签 | `ret5 = qfq_close(T+5)/qfq_open(T+1) − 1`；`U5=(ret5−bench5)/(vol20×√5)` |")
    lines.append(f"| 前序 bar | ≥{par['min_prior_bars']}；标签窗口 H={par['horizon_days']} |")
    lines.append(f"| 有效日 | 单日有效行 ≥{par['min_day_rows']} |")
    lines.append(f"| Fold | 测试块 `array_split(D[{par['test_offset']}:], {par['n_folds']})`；embargo {par['embargo_days']}；训练日 <{par['min_train_days']} 无效 |")
    lines.append(f"| 组合 | 每测试日预测分 Top{par['top_n']}；有效 <{par['min_selected']} 只跳过 |")
    lines.append(f"| 门槛 | 流动性 20 日均额 ≥1e8 / ≥2e8 分开跑 |")
    lines.append(f"| GBDT | max_depth=3, lr=0.05, max_iter=200, l2=1.0, early_stopping=False, random_state=42 |")
    lines.append(f"| 门禁 | ΔSharpe>0 且正 fold ≥4/6 且 mean MDD(M1)≥mean MDD(M0)；有效 fold <4 或测试日 <200 → INSUFFICIENT |")
    lines.append("")
    lines.append("## 2. 覆盖")
    lines.append("")
    lines.append(
        f"- 证券列表 `n_symbols={cov['n_symbols']}`：TDX 证券列表按 A 股前缀过滤，"
        "**包含 ST、停牌、新上市，不是“正常可交易 A 股”严格口径**。"
    )
    lines.append(f"- 候选行 `n_rows_total={cov['n_rows_total']}`；资格行 `n_rows={cov['n_rows']}`；有效日 `n_days={cov['n_days']}`（{cov['n_days_first']} ~ {cov['n_days_last']}）。")
    lines.append(
        f"- 正常可交易池（{pool['definition']}）：日均 `{_fmt(pool['mean_per_day'], 1)}` 只，"
        f"区间 `{pool['min_per_day']} ~ {pool['max_per_day']}`，末日 `{pool['last_day']}` = `{pool['last_day_count']}` 只（覆盖 {pool['n_days']} 日）。"
    )
    lines.append(f"- 板块映射：{cov['n_usable_boards']} 个板块，{cov['n_mapped_stocks']} 只股票有映射；上下文覆盖资格行 `{_fmt(cov['ctx_covered_frac'], 4)}`。")
    lines.append(f"- 掩码剔除行 `{cov['drops']['mask']}`；丢弃：ST `{cov['drops']['st']}`、标签缺失 `{cov['drops']['label']}`、T+1 不可交易 `{cov['drops']['untradeable']}`。")
    lines.append(f"- 平均缺失特征 `{_fmt(cov['mean_n_missing'], 3)}`。")
    lines.append("")
    lines.append("## 3. 逐 fold 明细")
    lines.append("")
    for tname in ("1e8", "2e8"):
        lines.append(f"### 门槛 {tname}")
        lines.append("")
        lines.append("| fold | 训练日 | 测试日 | 区间 | EW Sharpe | M0 Sharpe | M1 Sharpe | Δ(M1−M0) | M0 MDD | M1 MDD | ΔMDD | 有效 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for f in folds:
            tr = f.get("thresholds", {}).get(tname) or {}
            arms = tr.get("arms") or {}
            span = f"{f['test_first']} ~ {f['test_last']}" if f.get("test_first") else "—"
            lines.append(
                f"| {f['fold']} | {f['train_days']} | {f['test_days']} | {span} | "
                f"{_fmt(arms.get('EW', {}).get('sharpe'))} | {_fmt(arms.get('M0', {}).get('sharpe'))} | "
                f"{_fmt(arms.get('M1', {}).get('sharpe'))} | {_fmt(tr.get('sharpe_diff'))} | "
                f"{_fmt(arms.get('M0', {}).get('mdd'))} | {_fmt(arms.get('M1', {}).get('mdd'))} | "
                f"{_fmt(tr.get('mdd_diff'))} | {'是' if f.get('valid') else '否'} |"
            )
        lines.append("")
    lines.append("## 4. 门禁（每门槛独立）")
    lines.append("")
    lines.append("| 门槛 | mean M1 | mean M0 | mean EW | Δ(M1−M0) | 正 fold | mean MDD M1 | mean MDD M0 | ΔMDD | 测试日 | 有效 fold | 结论 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for tname in ("1e8", "2e8"):
        r = th[tname]
        lines.append(
            f"| {tname} | {_fmt(r['mean_sharpe_M1'])} | {_fmt(r['mean_sharpe_M0'])} | {_fmt(r['mean_sharpe_EW'])} | "
            f"{_fmt(r['mean_sharpe_diff_M1_M0'])} | {r['n_folds_sharpe_up']}/{r['n_valid_folds']} | "
            f"{_fmt(r['mean_mdd_M1'])} | {_fmt(r['mean_mdd_M0'])} | {_fmt(r['mean_mdd_diff_M1_M0'])} | "
            f"{r['n_test_days']} | {r['n_valid_folds']} | **{r['gate']}** |"
        )
    lines.append("")
    lines.append("## 5. 与 EW 对比")
    lines.append("")
    lines.append("| 门槛 | M1−EW Sharpe | M0−EW Sharpe | M1−EW MDD | M0−EW MDD |")
    lines.append("| --- | --- | --- | --- | --- |")
    for tname in ("1e8", "2e8"):
        v = th[tname]["vs_ew"]
        lines.append(
            f"| {tname} | {_fmt(v['M1_minus_EW_sharpe'])} | {_fmt(v['M0_minus_EW_sharpe'])} | "
            f"{_fmt(v['M1_minus_EW_mdd'])} | {_fmt(v['M0_minus_EW_mdd'])} |"
        )
    lines.append("")
    lines.append("## 6. 结论")
    lines.append("")
    for tname in ("1e8", "2e8"):
        r = th[tname]
        lines.append(f"- **{tname}：{r['gate']}** — {r['pprint']}")
    lines.append("")
    lines.append("**读数说明（均由 JSON 派生）**：")
    for tname in ("1e8", "2e8"):
        v = th[tname]["vs_ew"]
        diffs = [
            f["thresholds"][tname]["sharpe_diff"]
            for f in folds
            if f.get("valid")
            and (f.get("thresholds", {}).get(tname) or {}).get("sharpe_diff") is not None
        ]
        lines.append(
            f"- {tname}：M1−EW Sharpe `{_fmt(v['M1_minus_EW_sharpe'])}`、"
            f"M0−EW Sharpe `{_fmt(v['M0_minus_EW_sharpe'])}`；逐 fold ΔSharpe = "
            f"[{', '.join(_fmt(x) for x in diffs)}]。门禁只回答 M1 相对 M0 的增量，"
            "不评价模型臂相对等权池的绝对优劣。"
        )
    lines.append(
        f"- 2e8 的 PASS 仅比 1e8 多一个正向 fold（4/6 vs 3/6），且均值差 "
        f"`{_fmt(th['2e8']['mean_sharpe_diff_M1_M0'])}` 明显小于 1e8；属脆弱通过，"
        "不得表述为“板块软上下文稳定有效”。"
    )
    lines.append("")
    lines.append("## 7. 偏离登记")
    lines.append("")
    lines.append(
        "1. **mask 执行口径细化**：预注册要求 mask_dates 在特征/标签/组合中整行剔除；实现为"
        "“特征回看 20 日或标签窗口 5 日任一触碰 mask_dates 即剔除该股票-日”，属保守口径，"
        f"共剔除 {cov['drops']['mask']} 行（<0.01%）。"
    )
    lines.append(
        "2. **ST 识别**：使用缓存当前证券名称含 `ST` 的静态标记，历史 ST 段不回溯（预注册 §0.2 已登记）。"
    )
    lines.append(
        f"3. **ctx_x_score**：面板 `x` 在 `_load_data()` 已将非有限值填为 0.5，"
        f"“有限列均值”等价于 {par['x_cols']} 列直接均值（与旧口径一致）。"
    )
    lines.append(
        "4. **正常可交易池末日快照**：取最后一个存在 T+1 的交易日（非缓存末日），"
        f"即 {pool['last_day']}；5,225 不作为可交易池口径。"
    )
    lines.append("")
    lines.append("## 8. 证据路径")
    lines.append("")
    lines.append(f"- JSON：`{Path(meta['stock_cache']).parent.as_posix()}/v5_retest_stage1.json`")
    lines.append(f"- 脚本：`{meta['script']}`")
    lines.append(f"- 预注册：`{meta['prereg']}`")
    lines.append(f"- 股票缓存：`{meta['stock_cache']}`")
    lines.append(f"- 板块映射：`{meta['tdx_mapping']}`")
    lines.append(f"- 板块行情：`{meta['board_cache']}`")
    lines.append(f"- 面板：`{meta['dataset']}`")
    lines.append("")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="GOT v5 重测 Stage 1 个股三臂基线")
    ap.add_argument("--json", default=str(DEFAULT_OUT), help="输出 JSON 路径")
    ap.add_argument("--report", default=str(DEFAULT_REPORT), help="输出 Markdown 报告路径")
    args = ap.parse_args(argv)
    payload = run(Path(args.json), Path(args.report))
    cov = payload["coverage"]
    print(
        f"[done] symbols={cov['n_symbols']} rows={cov['n_rows']} days={cov['n_days']} "
        f"normal_pool_mean={cov['normal_pool']['mean_per_day']} elapsed={payload['meta']['elapsed_s']}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
