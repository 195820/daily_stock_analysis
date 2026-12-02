#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v5 重测诊断层：EW 反超 + 折间不稳定的归因（离线只读）。

预注册：`docs/got/plans/GOT_V5_RETEST_DIAGNOSTICS_PREREGISTRATION_20261202.md`。
输入：`data/_replay/v5_retest_stage1.json`（435 测试日 / 6 fold）+ 新数据底座。

**Prediction replay 限制（必读）**：Stage 1 未把逐股预测分落盘，本脚本用与
`scripts/audit_v5_retest_stage1.py` **完全相同的冻结折、特征、标签、GBDT 超参与
random_state=42** 重新拟合 M0/M1，物化每个测试日每个候选的预测分。不调参、不改折、
不改特征、不改标签；所有诊断只消费重放分数。该限制同时写入 JSON `replay_limitation`
与报告。

四个诊断切片（全部 ≥1e8 为主口径，1e8+2e8 双门槛只用于 decile/rank IC）：
  1. Decile 单调性 + Alpha 拆解（D1..D10 等数量桶 + EW + RankIC + raw excess）。
  2. 入选池污染与风格体检（ST 占比 / 新股占比 / vol20 / amt20 倍数 / 剔除后重排）。
  3. 持仓宽度与波动率加权（Top50/100/200 等权 + Top30 逆波动率）。
  4. 6 折时间区间与市场状态（M0/M1/EW 分折 + 000905 fold 收益/波动 + 面板 regime）。

零 LLM、零网络、零生产写入；只读 `data/_replay/`。

用法：
    python scripts/audit_v5_retest_diagnostics.py [--json PATH] [--report PATH]

输出默认：`data/_replay/v5_retest_diagnostics.json` +
`docs/got/plans/GOT_V5_RETEST_DIAGNOSTICS_20261202.md`。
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
from scipy.stats import rankdata
from sklearn.ensemble import HistGradientBoostingRegressor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_v5_retest_stage1 import (  # noqa: E402
    BENCH,
    BOARD_CACHE,
    EMBARGO,
    H,
    INDEX_CACHE,
    LIQ_THRESHOLDS,
    LIMIT_EPS,
    M0_KEYS,
    M1_KEYS,
    MIN_DAY_ROWS,
    MIN_PRIOR,
    MIN_SELECTED,
    MIN_TRAIN_DAYS,
    N_FOLDS,
    STOCK_CACHE,
    TDX_MAP,
    TEST_OFFSET,
    TOP_N,
    _limit_threshold,
    _load_data,
    _mdd,
    _round,
    _sharpe,
    build_board_context,
    pct_rank_by_day,
)
from scripts.audit_node2_single_ranking_lane import _bench_maps  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

DEFAULT_OUT = ROOT / "data" / "_replay" / "v5_retest_diagnostics.json"
DEFAULT_REPORT = ROOT / "docs" / "got" / "plans" / "GOT_V5_RETEST_DIAGNOSTICS_20261202.md"
PREREG = "docs/got/plans/GOT_V5_RETEST_DIAGNOSTICS_PREREGISTRATION_20261202.md"
STAGE1_JSON = ROOT / "data" / "_replay" / "v5_retest_stage1.json"
STAGE1_SCRIPT = "scripts/audit_v5_retest_stage1.py"

N_DECILES = 10
NEW_LISTING_BARS = 60
BREADTH_TOPS = (50, 100, 200)

REPLAY_LIMITATION = {
    "reason": "Stage 1 只落盘聚合指标与逐日臂值，未落盘逐股预测分。",
    "method": (
        "使用与 Stage 1 完全相同的冻结折（D[120:] → array_split 6 块）、特征（M0 7 列 / "
        "M1 12 列）、标签（U5）、GBDT 超参与 random_state=42 重新拟合，物化每个测试日每个"
        "候选的 M0/M1 预测分。"
    ),
    "frozen": [
        "folds/dates 与 Stage 1 逐日一致（435 测试日）",
        "特征列与截面分位口径不变",
        "标签 U5 不变",
        "GBDT: max_depth=3, lr=0.05, max_iter=200, l2=1.0, early_stopping=False, random_state=42",
    ],
    "not_done": ["不调参", "不改折", "不改特征", "不换标签", "不做特征搜索"],
}


# ── 基础工具（与 Stage 1 同口径） ─────────────────────────────────────


def _series_stats(vals: list[Optional[float]]) -> dict[str, Any]:
    arr = np.asarray([v for v in vals if v is not None], dtype=float)
    arr = arr[np.isfinite(arr)]
    if arr.size == 0:
        return {
            "n_days": 0,
            "mean_daily_u5": None,
            "ann_mean_u5": None,
            "ann_vol_u5": None,
            "sharpe": None,
            "mdd": None,
        }
    sd = float(arr.std(ddof=1)) if arr.size > 1 else None
    return {
        "n_days": int(arr.size),
        "mean_daily_u5": _round(float(arr.mean()), 6),
        "ann_mean_u5": _round(float(arr.mean()) * 252.0, 6),
        "ann_vol_u5": _round(sd * math.sqrt(252.0), 6) if sd is not None else None,
        "sharpe": _round(_sharpe(arr.tolist()), 6),
        "mdd": _round(_mdd(arr.tolist()), 6),
    }


def _spearman(a: Any, b: Any) -> Optional[float]:
    x = np.asarray(a, dtype=float)
    y = np.asarray(b, dtype=float)
    if x.size < 3 or x.size != y.size:
        return None
    m = np.isfinite(x) & np.isfinite(y)
    x = x[m]
    y = y[m]
    if x.size < 3:
        return None
    rx = rankdata(x)
    ry = rankdata(y)
    if float(rx.std()) <= 1e-12 or float(ry.std()) <= 1e-12:
        return None
    return float(np.corrcoef(rx, ry)[0, 1])


# ── 个股候选行（Stage 1 build_rows 的本地扩展：加 vol20/amt/age） ─────


def build_rows_diag(
    symbols: dict,
    masks: dict,
    bench: dict,
    board_ctx: dict[str, dict[str, dict[str, float]]],
    reverse: dict[str, list[str]],
    cal_pos: dict[str, int],
    n_days: int,
) -> dict[str, Any]:
    """与 Stage 1 `build_rows` 逐行同构；额外落 vol20 / 当日 raw amount / 上市 bar 数。"""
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
        # ── 诊断扩展字段（不参与 Stage 1 任何计算） ──
        chunks["vol20"].append(vol20)
        chunks["amt"].append(amt[ii])
        chunks["age"].append((ii + 1).astype(np.int32))

    if not chunks["day"]:
        raise RuntimeError("no candidate rows built")

    out = {k: np.concatenate(v) for k, v in chunks.items()}
    out["stats"] = dict(stats)
    out["codes_sorted"] = codes_sorted
    out["pool_counts"] = pool_counts
    return out


# ── 单日候选池工具 ────────────────────────────────────────────────────


def _cand_idx(rec: dict[str, Any], thr: float) -> np.ndarray:
    amt = rec["amt20"]
    y = rec["u5"]
    p = rec["pred1"]
    m = np.isfinite(amt) & (amt >= thr) & np.isfinite(y) & np.isfinite(p)
    return np.nonzero(m)[0]


def _rank_order(rec: dict[str, Any], idx: np.ndarray, pred_key: str = "pred1") -> np.ndarray:
    """预测分降序，同分按 code 升序。"""
    codes = rec["codes"][idx]
    scores = rec[pred_key][idx]
    return idx[np.lexsort((codes, -scores))]


def _day_arm_values(rec: dict[str, Any], thr: float) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """单日 EW / M0-Top30 / M1-Top30 的 U5 均值（与 Stage 1 同口径）。"""
    idx = _cand_idx(rec, thr)
    if idx.size < MIN_SELECTED:
        return None, None, None
    u = rec["u5"]
    ew = _round(float(np.mean(u[idx])), 6)
    out: list[Optional[float]] = [ew]
    for arm, key in (("M0", "pred0"), ("M1", "pred1")):
        order = _rank_order(rec, idx, pred_key=key)
        sel = order[:TOP_N]
        vals = u[sel]
        vals = vals[np.isfinite(vals)]
        if vals.size < MIN_SELECTED:
            out.append(None)
        else:
            out.append(_round(float(np.mean(vals)), 6))
    return out[0], out[1], out[2]


# ── 切片 1：Decile 单调性与 Alpha 拆解 ────────────────────────────────


def slice_deciles(day_data: dict[str, dict[str, Any]], thr_name: str, thr: float, codes_arr: np.ndarray) -> dict[str, Any]:
    buckets: dict[int, list[float]] = {i: [] for i in range(1, N_DECILES + 1)}
    ew_series: list[float] = []
    diff_series: list[Optional[float]] = []
    ic_series: list[Optional[float]] = []
    raw_d10: list[float] = []
    raw_ew: list[float] = []
    daily: list[dict[str, Any]] = []
    n_cand: list[int] = []
    sums_ok = True
    n_skipped = 0

    for date in sorted(day_data):
        rec = day_data[date]
        idx = _cand_idx(rec, thr)
        if idx.size < MIN_SELECTED:
            n_skipped += 1
            daily.append({"date": date, "n_cand": int(idx.size), "skipped": True})
            continue
        order = _rank_order(rec, idx)
        parts = np.array_split(order, N_DECILES)
        u = rec["u5"]
        vol = rec["vol20"]
        means = [_round(float(np.mean(u[p])), 6) for p in parts]
        sizes = [int(p.size) for p in parts]
        if sum(sizes) != int(idx.size):
            sums_ok = False
        for i, m in enumerate(means, start=1):
            buckets[i].append(m)
        ew = _round(float(np.mean(u[idx])), 6)
        ew_series.append(ew)
        diff = _round(means[N_DECILES - 1] - ew, 6)
        diff_series.append(diff)
        ic = _spearman(rec["pred1"][idx], u[idx])
        ic_series.append(ic)
        sel10 = parts[N_DECILES - 1]
        d10_raw = _round(float(np.mean(u[sel10] * vol[sel10] * math.sqrt(H))), 8)
        ew_raw = _round(float(np.mean(u[idx] * vol[idx] * math.sqrt(H))), 8)
        raw_d10.append(d10_raw)
        raw_ew.append(ew_raw)
        n_cand.append(int(idx.size))
        daily.append({
            "date": date,
            "n_cand": int(idx.size),
            "bucket_sizes": sizes,
            "bucket_u5": means,
            "ew_u5": ew,
            "d10_minus_ew": diff,
            "rank_ic": _round(ic, 6),
            "raw_d10_mean": d10_raw,
            "raw_ew_mean": ew_raw,
        })

    bucket_rows: list[dict[str, Any]] = []
    ann_means: list[Optional[float]] = []
    for i in range(1, N_DECILES + 1):
        stats = _series_stats(buckets[i])
        ann_means.append(stats["ann_mean_u5"])
        bucket_rows.append({"bucket": f"D{i}", **stats})

    ew_stats = _series_stats(ew_series)
    d10_minus_ew = {
        "n_days": len(diff_series),
        "mean_daily_diff": _round(float(np.mean(diff_series)), 6) if diff_series else None,
        "ann_mean_diff": _round(float(np.mean(diff_series)) * 252.0, 6) if diff_series else None,
        "ir": _round(_sharpe(diff_series), 6),
        "positive_share": _round(float(np.mean([d > 0 for d in diff_series])), 6) if diff_series else None,
    }

    finite_ann = [v for v in ann_means if v is not None]
    d10_rank = None
    if ann_means[N_DECILES - 1] is not None and finite_ann:
        d10_rank = int(sum(1 for v in finite_ann if v > ann_means[N_DECILES - 1])) + 1
    decile_spearman = None
    if len(finite_ann) == N_DECILES:
        decile_spearman = _spearman(list(range(1, N_DECILES + 1)), ann_means)
    raw_excess = {
        "d10_ann_mean": _round(float(np.mean(raw_d10)) * 252.0, 6) if raw_d10 else None,
        "ew_ann_mean": _round(float(np.mean(raw_ew)) * 252.0, 6) if raw_ew else None,
        "diff_ann_mean": _round((float(np.mean(raw_d10)) - float(np.mean(raw_ew))) * 252.0, 6)
        if raw_d10 else None,
        "n_days": len(raw_d10),
        "note": "raw_excess = U5 × vol20 × √5 = ret5 − bench5",
    }

    ic_clean = [v for v in ic_series if v is not None]
    ic_std = float(np.std(ic_clean, ddof=1)) if len(ic_clean) > 1 else None
    rank_ic = {
        "n_days": len(ic_clean),
        "mean": _round(float(np.mean(ic_clean)), 6) if ic_clean else None,
        "std": _round(ic_std, 6),
        "ic_ir": _round(float(np.mean(ic_clean)) / ic_std * math.sqrt(252.0), 6)
        if ic_clean and ic_std and ic_std > 1e-12 else None,
        "positive_share": _round(float(np.mean([v > 0 for v in ic_clean])), 6) if ic_clean else None,
    }

    return {
        "threshold": thr_name,
        "n_test_days": len(day_data),
        "n_skipped_days": n_skipped,
        "n_used_days": len(n_cand),
        "mean_candidates_per_day": _round(float(np.mean(n_cand)), 3) if n_cand else None,
        "deciles": {
            "buckets": bucket_rows,
            "ew": ew_stats,
            "d10_minus_ew": d10_minus_ew,
            "raw_excess": raw_excess,
            "decile_spearman": _round(decile_spearman, 6),
            "d10_rank_desc": d10_rank,
            "all_bucket_sums_match": sums_ok,
        },
        "rank_ic": rank_ic,
        "daily": daily,
    }


# ── 切片 2：入选池污染与风格体检 ──────────────────────────────────────


def slice_contamination(day_data: dict[str, dict[str, Any]], thr: float = 1e8) -> dict[str, Any]:
    n_sel_total = 0
    n_st = 0
    n_new = 0
    sel_vol: list[float] = []
    ew_vol: list[float] = []
    sel_amt: list[float] = []
    ew_amt: list[float] = []
    base_m1: list[Optional[float]] = []
    base_ew: list[Optional[float]] = []
    filt_m1: list[Optional[float]] = []
    filt_ew: list[Optional[float]] = []
    pool_sizes: list[int] = []
    n_days = 0
    n_days_after_skip = 0

    for date in sorted(day_data):
        rec = day_data[date]
        idx = _cand_idx(rec, thr)
        if idx.size < MIN_SELECTED:
            continue
        n_days += 1
        order = _rank_order(rec, idx)
        sel = order[:TOP_N]
        u = rec["u5"]
        vol = rec["vol20"]
        amt = rec["amt20"]
        age = rec["age"]
        st = rec["is_st"]
        n_sel_total += int(sel.size)
        n_st += int(np.sum(st[sel]))
        n_new += int(np.sum(age[sel] < NEW_LISTING_BARS))
        sel_vol.append(_round(float(np.mean(vol[sel])), 8))
        ew_vol.append(_round(float(np.mean(vol[idx])), 8))
        sel_amt.append(_round(float(np.mean(amt[sel])), 3))
        ew_amt.append(_round(float(np.mean(amt[idx])), 3))
        base_m1.append(_round(float(np.mean(u[sel])), 6))
        base_ew.append(_round(float(np.mean(u[idx])), 6))

        keep = idx[(~st[idx]) & (age[idx] >= NEW_LISTING_BARS) & np.isfinite(vol[idx])]
        # ST 已在 Stage 1 资格过滤中剔除；此处保留谓词以对齐预注册
        if keep.size < MIN_SELECTED:
            filt_m1.append(None)
            filt_ew.append(None)
            pool_sizes.append(int(keep.size))
            n_days_after_skip += 1
            continue
        order2 = _rank_order(rec, keep)
        sel2 = order2[:TOP_N]
        filt_m1.append(_round(float(np.mean(u[sel2])), 6))
        filt_ew.append(_round(float(np.mean(u[keep])), 6))
        pool_sizes.append(int(keep.size))

    before_m1 = _series_stats(base_m1)
    before_ew = _series_stats(base_ew)
    after_m1 = _series_stats(filt_m1)
    after_ew = _series_stats(filt_ew)

    def _diff(a: Optional[float], b: Optional[float]) -> Optional[float]:
        if a is None or b is None:
            return None
        return _round(a - b, 6)

    return {
        "threshold": "1e8",
        "top_n": TOP_N,
        "n_days": n_days,
        "n_days_exclusion_pool_short": n_days_after_skip,
        "st_share_mean": _round(n_st / n_sel_total, 6) if n_sel_total else None,
        "new_listing_share_mean": _round(n_new / n_sel_total, 6) if n_sel_total else None,
        "selected_vs_ew": {
            "vol20_mean_selected": _round(float(np.mean(sel_vol)), 8) if sel_vol else None,
            "vol20_mean_ew": _round(float(np.mean(ew_vol)), 8) if ew_vol else None,
            "vol20_multiple": _round(float(np.mean(sel_vol)) / float(np.mean(ew_vol)), 6)
            if sel_vol and ew_vol and np.mean(ew_vol) > 0 else None,
            "amt20_mean_selected": _round(float(np.mean(sel_amt)), 3) if sel_amt else None,
            "amt20_mean_ew": _round(float(np.mean(ew_amt)), 3) if ew_amt else None,
            "amt20_multiple": _round(float(np.mean(sel_amt)) / float(np.mean(ew_amt)), 6)
            if sel_amt and ew_amt and np.mean(ew_amt) > 0 else None,
        },
        "before": {
            "m1": before_m1,
            "ew": before_ew,
            "m1_minus_ew_sharpe": _diff(before_m1["sharpe"], before_ew["sharpe"]),
            "m1_minus_ew_ann_mean": _diff(before_m1["ann_mean_u5"], before_ew["ann_mean_u5"]),
        },
        "after_exclude_st_new": {
            "m1": after_m1,
            "ew": after_ew,
            "m1_minus_ew_sharpe": _diff(after_m1["sharpe"], after_ew["sharpe"]),
            "m1_minus_ew_ann_mean": _diff(after_m1["ann_mean_u5"], after_ew["ann_mean_u5"]),
            "mean_pool_size": _round(float(np.mean(pool_sizes)), 3) if pool_sizes else None,
        },
    }


# ── 切片 3：持仓宽度与波动率加权 ──────────────────────────────────────


def slice_breadth(day_data: dict[str, dict[str, Any]], thr: float = 1e8) -> dict[str, Any]:
    series: dict[str, list[Optional[float]]] = {
        "EW": [],
        "Top30": [],
        "Top50": [],
        "Top100": [],
        "Top200": [],
        "Top30_invvol": [],
    }
    sizes: dict[str, list[int]] = {f"Top{k}": [] for k in BREADTH_TOPS}
    inv_fallback_days = 0
    n_days = 0

    for date in sorted(day_data):
        rec = day_data[date]
        idx = _cand_idx(rec, thr)
        if idx.size < MIN_SELECTED:
            continue
        n_days += 1
        order = _rank_order(rec, idx)
        u = rec["u5"]
        vol = rec["vol20"]
        series["EW"].append(_round(float(np.mean(u[idx])), 6))
        for k in BREADTH_TOPS:
            sel = order[:k]
            sizes[f"Top{k}"].append(int(sel.size))
            series[f"Top{k}"].append(_round(float(np.mean(u[sel])), 6))
        sel30 = order[:TOP_N]
        series["Top30"].append(_round(float(np.mean(u[sel30])), 6))
        v = vol[sel30]
        if v.size == sel30.size and np.all(np.isfinite(v)) and np.all(v > 0):
            w = 1.0 / v
            w = w / w.sum()
            series["Top30_invvol"].append(_round(float(np.sum(w * u[sel30])), 6))
        else:
            inv_fallback_days += 1
            series["Top30_invvol"].append(_round(float(np.mean(u[sel30])), 6))

    arms = {name: _series_stats(vals) for name, vals in series.items()}
    ew_sharpe = arms["EW"]["sharpe"]
    top30_sharpe = arms["Top30"]["sharpe"]
    wider = ("Top50", "Top100", "Top200", "Top30_invvol")
    all_below_ew = all(
        arms[k]["sharpe"] is not None and ew_sharpe is not None and arms[k]["sharpe"] < ew_sharpe
        for k in wider
    )
    return {
        "threshold": "1e8",
        "n_days": n_days,
        "arms": arms,
        "mean_sizes": {k: _round(float(np.mean(v)), 3) if v else None for k, v in sizes.items()},
        "invvol_fallback_days": inv_fallback_days,
        "top30_minus_ew_sharpe": _round(top30_sharpe - ew_sharpe, 6)
        if top30_sharpe is not None and ew_sharpe is not None else None,
        "all_wider_arms_below_ew_sharpe": bool(all_below_ew),
    }


# ── 切片 4：6 折时间区间与市场状态 ────────────────────────────────────


def _index_fold_stats(bench: dict, days: list[str]) -> dict[str, Any]:
    close = bench[BENCH]["close"]
    ds = [d for d in days if d in close]
    if not ds:
        return {"close_to_close": None, "daily_vol": None, "ann_vol": None, "n_returns": 0}
    c0 = close[ds[0]]
    c1 = close[ds[-1]]
    rets = []
    for i in range(1, len(ds)):
        a = close[ds[i - 1]]
        b = close[ds[i]]
        if a and b:
            rets.append(b / a - 1.0)
    sd = float(np.std(rets, ddof=1)) if len(rets) > 1 else None
    return {
        "close_to_close": _round(c1 / c0 - 1.0, 6) if c0 else None,
        "daily_vol": _round(sd, 6),
        "ann_vol": _round(sd * math.sqrt(252.0), 6) if sd is not None else None,
        "n_returns": len(rets),
    }


def slice_folds(
    day_data: dict[str, dict[str, Any]],
    fold_meta: list[dict[str, Any]],
    thr_name: str,
    thr: float,
    bench: dict,
    day_regime: dict[str, str],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for fm in fold_meta:
        days = fm["days"]
        ew: list[Optional[float]] = []
        m0: list[Optional[float]] = []
        m1: list[Optional[float]] = []
        for d in days:
            rec = day_data.get(d)
            if rec is None:
                ew.append(None)
                m0.append(None)
                m1.append(None)
                continue
            a, b, c = _day_arm_values(rec, thr)
            ew.append(a)
            m0.append(b)
            m1.append(c)
        arms = {"EW": _series_stats(ew), "M0": _series_stats(m0), "M1": _series_stats(m1)}
        s = {k: arms[k]["sharpe"] for k in arms}
        am = {k: arms[k]["ann_mean_u5"] for k in arms}
        idx_stats = _index_fold_stats(bench, days)
        regime_days = [d for d in days if d in day_regime]
        bull_share = (
            _round(float(np.mean([day_regime[d] == "bull" for d in regime_days])), 6)
            if regime_days else None
        )
        win = None
        if s["M1"] is not None and s["M0"] is not None:
            win = s["M1"] > s["M0"]
        rows.append({
            "fold": fm["fold"],
            "train_days": fm["train_days"],
            "test_days": len(days),
            "test_first": days[0] if days else None,
            "test_last": days[-1] if days else None,
            "arms": arms,
            "m1_minus_m0_sharpe": _round(s["M1"] - s["M0"], 6)
            if s["M1"] is not None and s["M0"] is not None else None,
            "m1_minus_m0_ann_mean": _round(am["M1"] - am["M0"], 6)
            if am["M1"] is not None and am["M0"] is not None else None,
            "index": idx_stats,
            "regime": {"bull_share": bull_share, "n_days_with_panel": len(regime_days)},
            "verdict": "win" if win else ("lose" if win is False else None),
        })
    return rows


# ── 主流程 ────────────────────────────────────────────────────────────


def run(json_path: Path, report_path: Path) -> dict[str, Any]:
    t0 = time.time()

    # 1. 板块面板
    p_dates, p_codes, _ret5, _bench5, _u5, p_x, p_regime, _days = _load_data()
    panel_index: dict[tuple[str, str], int] = {
        (str(d), str(c)): i for i, (d, c) in enumerate(zip(p_dates, p_codes))
    }
    day_regime: dict[str, str] = {}
    for d, r in zip(p_dates.tolist(), p_regime.tolist()):
        day_regime.setdefault(str(d), str(r))
    print(f"[panel] rows={len(p_dates)} dates={len(day_regime)} x_cols={p_x.shape[1]}")

    # 2. 个股缓存 + mask
    stock_cache = _load_json(STOCK_CACHE)
    symbols = stock_cache.get("symbols") or {}
    masks = stock_cache.get("masks") or {}
    cache_meta = stock_cache.get("meta") or {}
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
    rows = build_rows_diag(symbols, masks, bench, board_ctx, reverse, cal_pos, n_days)
    stats = rows["stats"]
    print(
        f"[rows] total={stats.get('n_rows_total', 0)} eligible={stats.get('n_eligible', 0)} "
        f"mask_drop={stats.get('drop_mask', 0)}"
    )
    n_symbols = int(cache_meta.get("n_symbols") or len(symbols))
    del stock_cache, symbols, masks, tdx, tdx_boards, board_payload

    day = rows["day"]
    code_idx = rows["code"]
    codes_sorted = rows["codes_sorted"]
    codes_arr = np.array(codes_sorted)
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
    ctx_covered_frac = round(ctx_ok / n_eligible, 4) if n_eligible else None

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
    vol20_e = rows["vol20"][keep]
    amt_raw_e = rows["amt"][keep]
    age_e = rows["age"][keep]
    st_e = rows["is_st"][keep]
    code_idx_e = code_idx[keep]
    X7_e = x7[keep]
    X12_e = x12[keep]
    print(f"[sample] eligible_rows={len(u5_e)}")

    # 9. walk-forward（6 折，偏移 120，embargo 5）——与 Stage 1 完全同构
    rest = D_idx[TEST_OFFSET:]
    blocks = np.array_split(np.array(rest, dtype=np.int64), N_FOLDS) if rest else []
    fold_meta: list[dict[str, Any]] = []
    day_data: dict[str, dict[str, Any]] = {}
    fold_checks: list[dict[str, Any]] = []

    for fi, block in enumerate(blocks):
        block_list = [int(x) for x in block.tolist()]
        if not block_list:
            continue
        first = block_list[0]
        train_idx = [i for i in D_idx if i < first]
        train_idx = train_idx[:-EMBARGO] if len(train_idx) > EMBARGO else []
        valid = len(train_idx) >= MIN_TRAIN_DAYS
        fold_meta.append({
            "fold": fi + 1,
            "train_days": len(train_idx),
            "days": [cal[d] for d in block_list],
            "valid": bool(valid),
        })
        if not valid:
            continue
        train_set = set(train_idx)
        test_set = set(block_list)
        tr_mask = np.array([d in train_set for d in day_e.tolist()], dtype=bool)
        te_mask = np.array([d in test_set for d in day_e.tolist()], dtype=bool)
        models: dict[str, Any] = {}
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
        pred0 = models["M0"].predict(X7_e[te_mask])
        pred1 = models["M1"].predict(X12_e[te_mask])
        te_idx = np.nonzero(te_mask)[0]
        te_days = day_e[te_idx]
        order_by_day: dict[int, list[int]] = defaultdict(list)
        for i, d in enumerate(te_days.tolist()):
            order_by_day[d].append(i)
        for d, pos_list in order_by_day.items():
            pos = np.array(pos_list, dtype=int)
            glob = te_idx[pos]
            day_data[cal[d]] = {
                "fold": fi + 1,
                "codes": codes_arr[code_idx_e[glob]],
                "u5": u5_e[glob],
                "amt20": amt_e[glob],
                "amt": amt_raw_e[glob],
                "vol20": vol20_e[glob],
                "age": age_e[glob],
                "is_st": st_e[glob],
                "pred0": pred0[pos],
                "pred1": pred1[pos],
            }
        fold_checks.append({
            "fold": fi + 1,
            "test_first": cal[block_list[0]],
            "test_last": cal[block_list[-1]],
            "test_days": len(block_list),
            "train_days": len(train_idx),
        })
        print(f"[fold {fi + 1}] train={len(train_idx)} test={len(block_list)} "
              f"({cal[block_list[0]]} ~ {cal[block_list[-1]]})")

    print(f"[test_days] materialized={len(day_data)}")

    # 10. 四个切片
    thresholds: dict[str, Any] = {}
    for tname, thr in LIQ_THRESHOLDS:
        dec = slice_deciles(day_data, tname, thr, codes_arr)
        folds_t = slice_folds(day_data, fold_meta, tname, thr, bench, day_regime)
        thresholds[tname] = {
            "deciles": dec["deciles"],
            "rank_ic": dec["rank_ic"],
            "coverage": {
                "n_test_days": dec["n_test_days"],
                "n_skipped_days": dec["n_skipped_days"],
                "n_used_days": dec["n_used_days"],
                "mean_candidates_per_day": dec["mean_candidates_per_day"],
            },
            "daily": dec["daily"],
            "folds": folds_t,
        }
        print(f"[slice1:{tname}] d10_ann={dec['deciles']['buckets'][-1]['ann_mean_u5']} "
              f"ew_ann={dec['deciles']['ew']['ann_mean_u5']} ic={dec['rank_ic']['mean']}")

    contamination = slice_contamination(day_data)
    breadth = slice_breadth(day_data)
    print(f"[slice2] st={contamination['st_share_mean']} new={contamination['new_listing_share_mean']}")
    print(f"[slice3] all_below_ew={breadth['all_wider_arms_below_ew_sharpe']}")

    # 11. 与 Stage 1 的一致性校验（同日 EW/M1 逐日值）
    consistency: dict[str, Any] = {}
    try:
        stage1 = _load_json(STAGE1_JSON) or {}
    except Exception:
        stage1 = {}
    stage1_daily = stage1.get("daily_series") or {}
    s1_folds = stage1.get("folds") or []
    fold_dates_match = bool(
        len(s1_folds) == len(fold_checks)
        and all(
            a.get("test_first") == b["test_first"] and a.get("test_last") == b["test_last"]
            for a, b in zip(s1_folds, fold_checks)
        )
    )
    consistency["fold_dates_match_stage1"] = fold_dates_match
    consistency["n_stage1_folds"] = len(s1_folds)
    for tname, thr in LIQ_THRESHOLDS:
        mine = {}
        for date in sorted(day_data):
            ew, m0, m1 = _day_arm_values(day_data[date], thr)
            mine[date] = {"EW": ew, "M0": m0, "M1": m1}
        chk = {}
        for arm in ("EW", "M0", "M1"):
            theirs = {r["date"]: r["u5"] for r in (stage1_daily.get(tname) or {}).get(arm, [])}
            pairs = [
                (abs(mine[d][arm] - theirs[d]), mine[d][arm] - theirs[d], d)
                for d in mine
                if mine[d][arm] is not None and theirs.get(d) is not None
            ]
            worst = max(pairs, key=lambda r: r[0]) if pairs else None
            chk[arm] = {
                "n_compared": len(pairs),
                "max_abs_diff": _round(worst[0], 9) if worst else None,
                "n_days_abs_diff_gt_1e-9": sum(1 for r in pairs if r[0] > 1e-9),
                "worst_date": worst[2] if worst else None,
                "worst_signed_diff": _round(worst[1], 9) if worst else None,
            }
        s1_m1 = [
            (f.get("thresholds") or {}).get(tname, {}).get("arms", {}).get("M1", {}).get("sharpe")
            for f in s1_folds if f.get("valid")
        ]
        my_m1 = [f["arms"]["M1"]["sharpe"] for f in thresholds[tname]["folds"]]
        fold_diffs = [
            abs(a - b) for a, b in zip(s1_m1, my_m1)
            if a is not None and b is not None
        ]
        chk["m1_fold_sharpe_max_abs_diff"] = _round(max(fold_diffs), 6) if fold_diffs else None
        chk["n_folds_compared"] = len(fold_diffs)
        consistency[tname] = chk

    # 12. 判定（严格由指标派生）
    verdicts: dict[str, Any] = {}
    for tname in ("1e8", "2e8"):
        d = thresholds[tname]["deciles"]
        buckets = d["buckets"]
        ew_ann = d["ew"]["ann_mean_u5"]
        d10_ann = buckets[-1]["ann_mean_u5"]
        d10_sharpe = buckets[-1]["sharpe"]
        ew_sharpe = d["ew"]["sharpe"]
        band = [b["ann_mean_u5"] for b in buckets[4:8] if b["ann_mean_u5"] is not None]
        verdicts.setdefault("slice1", {})[tname] = {
            "d10_ann_below_ew": bool(d10_ann is not None and ew_ann is not None and d10_ann < ew_ann),
            "d10_below_d5_d8_band": bool(band and d10_ann is not None and d10_ann < min(band)),
            "d10_higher_ann_but_worse_sharpe": bool(
                d10_ann is not None and ew_ann is not None and d10_sharpe is not None
                and ew_sharpe is not None and d10_ann > ew_ann and d10_sharpe < ew_sharpe
            ),
            "rank_ic_mean": thresholds[tname]["rank_ic"]["mean"],
            "rank_ic_near_zero": bool(
                thresholds[tname]["rank_ic"]["mean"] is not None
                and abs(thresholds[tname]["rank_ic"]["mean"]) < 0.01
            ),
        }

    verdicts["slice2"] = {
        "still_losing_ew_after_exclusion": bool(
            contamination["after_exclude_st_new"]["m1_minus_ew_sharpe"] is not None
            and contamination["after_exclude_st_new"]["m1_minus_ew_sharpe"] < 0
        ),
        "sharpe_gap_change": _round(
            (contamination["after_exclude_st_new"]["m1_minus_ew_sharpe"] or 0.0)
            - (contamination["before"]["m1_minus_ew_sharpe"] or 0.0), 6
        ) if (contamination["after_exclude_st_new"]["m1_minus_ew_sharpe"] is not None
              and contamination["before"]["m1_minus_ew_sharpe"] is not None) else None,
        "st_share_trivially_zero": contamination["st_share_mean"] == 0.0,
    }
    verdicts["slice3"] = {
        "all_wider_arms_below_ew_sharpe": breadth["all_wider_arms_below_ew_sharpe"],
        "top30_minus_ew_sharpe": breadth["top30_minus_ew_sharpe"],
    }
    folds_1e8 = thresholds["1e8"]["folds"]
    verdicts["slice4"] = {
        "win_folds": [f["fold"] for f in folds_1e8 if f["verdict"] == "win"],
        "lose_folds": [f["fold"] for f in folds_1e8 if f["verdict"] == "lose"],
        "n_win": sum(1 for f in folds_1e8 if f["verdict"] == "win"),
        "n_lose": sum(1 for f in folds_1e8 if f["verdict"] == "lose"),
    }

    # 13. 输出
    elapsed = round(time.time() - t0, 1)
    fold_table = {
        tname: thresholds[tname]["folds"] for tname, _ in LIQ_THRESHOLDS
    }
    payload = {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "script": "scripts/audit_v5_retest_diagnostics.py",
            "prereg": PREREG,
            "stage1_script": STAGE1_SCRIPT,
            "stage1_json": STAGE1_JSON.relative_to(ROOT).as_posix(),
            "python": platform.python_version(),
            "stock_cache": STOCK_CACHE.relative_to(ROOT).as_posix(),
            "board_cache": BOARD_CACHE.relative_to(ROOT).as_posix(),
            "tdx_mapping": TDX_MAP.relative_to(ROOT).as_posix(),
            "bench": BENCH,
            "data_start": cal[0],
            "data_end": cal[-1],
            "elapsed_s": elapsed,
            "n_symbols": n_symbols,
        },
        "parameters": {
            "window_start": cal[0],
            "window_end": cal[-1],
            "horizon_days": H,
            "min_prior_bars": MIN_PRIOR,
            "min_day_rows": MIN_DAY_ROWS,
            "min_selected": MIN_SELECTED,
            "embargo_days": EMBARGO,
            "n_folds": N_FOLDS,
            "test_offset": TEST_OFFSET,
            "min_train_days": MIN_TRAIN_DAYS,
            "liq_thresholds": [thr for _, thr in LIQ_THRESHOLDS],
            "top_n": TOP_N,
            "n_deciles": N_DECILES,
            "new_listing_bars": NEW_LISTING_BARS,
            "breadth_tops": list(BREADTH_TOPS),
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
            "vol20_definition": "T 前 20 个 qfq 日收益样本标准差（ddof=1）",
            "listing_age_definition": "该股自身首根 bar 起算的交易日数（含 T）",
            "raw_excess_definition": "U5 × vol20 × √5 = ret5 − bench5",
            "tie_break": "预测分降序，同分按 code 升序（decile 与 Top-k 统一使用）",
        },
        "replay_limitation": REPLAY_LIMITATION,
        "coverage": {
            "n_symbols": n_symbols,
            "n_rows_total": int(stats.get("n_rows_total", 0)),
            "n_rows": int(n_eligible),
            "n_valid_days": len(D_dates),
            "valid_days_first": D_dates[0] if D_dates else None,
            "valid_days_last": D_dates[-1] if D_dates else None,
            "n_test_days": len(day_data),
            "n_usable_boards": len(usable_codes),
            "n_mapped_stocks": len(reverse),
            "ctx_covered_frac": ctx_covered_frac,
            "folds": fold_checks,
            "consistency_vs_stage1": consistency,
        },
        "thresholds": thresholds,
        "contamination": contamination,
        "breadth": breadth,
        "fold_table": fold_table,
        "verdicts": verdicts,
    }

    json_path.parent.mkdir(parents=True, exist_ok=True)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"[write] {json_path}")

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(render_report(payload), encoding="utf-8")
    print(f"[write] {report_path}")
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
    th = payload["thresholds"]
    cont = payload["contamination"]
    breadth = payload["breadth"]
    fold_table = payload["fold_table"]
    verdicts = payload["verdicts"]

    lines: list[str] = []
    lines.append("# GOT v5 重测诊断层：EW 反超与折间不稳定归因（新数据底座）")
    lines.append("")
    lines.append(f"> 生成：`{meta['generated_at']}`；脚本 `{meta['script']}`；预注册 `{meta['prereg']}`。")
    lines.append(f"> 输入 Stage 1：`{meta['stage1_json']}`（435 测试日 / 6 fold）。零 LLM、零网络、零生产写入。")
    lines.append("")
    lines.append("## 1. 协议（冻结口径）与 prediction replay 限制")
    lines.append("")
    lines.append("| 项 | 取值 |")
    lines.append("| --- | --- |")
    lines.append(f"| 股票缓存 | `{meta['stock_cache']}`（{cov['n_symbols']} 只 × 581 日） |")
    lines.append(f"| 样本区间 | {meta['data_start']} ~ {meta['data_end']} |")
    lines.append(f"| 有效日 / 测试日 | {cov['n_valid_days']} / {cov['n_test_days']} |")
    lines.append(f"| Fold | `array_split(D[{par['test_offset']}:], {par['n_folds']})`；embargo {par['embargo_days']}；训练日 <{par['min_train_days']} 无效 |")
    lines.append(f"| 标签 | `U5=(ret5−bench5)/(vol20×√5)`，H={par['horizon_days']} |")
    lines.append(f"| 组合 | 每测试日 M1 预测分 Top{par['top_n']}；候选 <{par['min_selected']} 只跳过 |")
    lines.append(f"| 流动性 | 主口径 ≥1e8，次口径 ≥2e8 |")
    lines.append(f"| GBDT | max_depth=3, lr=0.05, max_iter=200, l2=1.0, early_stopping=False, random_state=42 |")
    lines.append(f"| vol20 | T 前 20 个 qfq 日收益样本标准差（ddof=1） |")
    lines.append(f"| 上市年龄 | 该股自身首根 bar 起算的交易日数；新股 = <{par['new_listing_bars']} 日 |")
    lines.append("")
    lines.append("**Prediction replay（硬限制）**：Stage 1 未落盘逐股预测分。本诊断用**同一冻结折、同一特征、同一标签、同一 GBDT 超参与 seed=42** 重新拟合 M0/M1 来物化测试日预测分；不调参、不改折、不换特征/标签。所有切片只消费该重放分数。")
    lines.append("")
    lines.append("一致性校验（本重放 vs Stage 1 逐日值）：")
    lines.append("")
    for tname in ("1e8", "2e8"):
        c = cov["consistency_vs_stage1"].get(tname) or {}
        e = c.get("EW") or {}
        m0 = c.get("M0") or {}
        m = c.get("M1") or {}
        lines.append(
            f"- {tname}：EW 对比 {e.get('n_compared')} 日，max|Δ| `{_fmt(e.get('max_abs_diff'), 6)}`；"
            f"M0 对比 {m0.get('n_compared')} 日，max|Δ| `{_fmt(m0.get('max_abs_diff'), 6)}`"
            f"（|Δ|>1e-9 的日数 `{m0.get('n_days_abs_diff_gt_1e-9')}`；最差 {m0.get('worst_date')}，"
            f"signed Δ `{_fmt(m0.get('worst_signed_diff'), 6)}`）；"
            f"M1 对比 {m.get('n_compared')} 日，max|Δ| `{_fmt(m.get('max_abs_diff'), 6)}`；"
            f"M1 分折 Sharpe max|Δ| `{_fmt(c.get('m1_fold_sharpe_max_abs_diff'), 6)}`（{c.get('n_folds_compared')} 折）。"
        )
    lines.append(
        f"- 折起止日期与 Stage 1 完全一致："
        f"{_fmt(cov['consistency_vs_stage1'].get('fold_dates_match_stage1'))}。"
    )
    lines.append("")
    lines.append("## 2. 覆盖")
    lines.append("")
    lines.append(f"- 候选行 `n_rows_total={cov['n_rows_total']}`；资格行 `n_rows={cov['n_rows']}`；有效日 `{cov['n_valid_days']}`；测试日 `{cov['n_test_days']}`。")
    lines.append(f"- 板块映射：{cov['n_usable_boards']} 个板块，{cov['n_mapped_stocks']} 只股票；上下文覆盖资格行 `{_fmt(cov['ctx_covered_frac'], 4)}`。")
    lines.append("- 折边界（与 Stage 1 一致）：")
    lines.append("")
    lines.append("| fold | 训练日 | 测试日 | 区间 |")
    lines.append("| --- | --- | --- | --- |")
    for f in cov["folds"]:
        lines.append(f"| {f['fold']} | {f['train_days']} | {f['test_days']} | {f['test_first']} ~ {f['test_last']} |")
    lines.append("")
    lines.append("## 3. 切片 1：Decile 单调性与 Alpha 拆解")
    lines.append("")
    for tname in ("1e8", "2e8"):
        t = th[tname]
        dec = t["deciles"]
        lines.append(f"### 门槛 {tname}（{t['coverage']['n_used_days']} 日，跳过 {t['coverage']['n_skipped_days']} 日，日均候选 {_fmt(t['coverage']['mean_candidates_per_day'], 1)}）")
        lines.append("")
        lines.append("| 桶 | 年化 U5 均值 | 年化波动 | Sharpe | 日均 U5 | 日数 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for b in dec["buckets"]:
            lines.append(
                f"| {b['bucket']} | {_fmt(b['ann_mean_u5'])} | {_fmt(b['ann_vol_u5'])} | "
                f"{_fmt(b['sharpe'])} | {_fmt(b['mean_daily_u5'])} | {b['n_days']} |"
            )
        ew = dec["ew"]
        lines.append(f"| **EW** | {_fmt(ew['ann_mean_u5'])} | {_fmt(ew['ann_vol_u5'])} | {_fmt(ew['sharpe'])} | {_fmt(ew['mean_daily_u5'])} | {ew['n_days']} |")
        lines.append("")
        de = dec["d10_minus_ew"]
        rex = dec["raw_excess"]
        lines.append(
            f"- D10−EW：日均差 `{_fmt(de['mean_daily_diff'])}`、年化差 `{_fmt(de['ann_mean_diff'])}`、"
            f"IR `{_fmt(de['ir'])}`、正差日占比 `{_fmt(de['positive_share'])}`（{de['n_days']} 日）。"
        )
        lines.append(
            f"- RankIC：均值 `{_fmt(t['rank_ic']['mean'])}`、标准差 `{_fmt(t['rank_ic']['std'])}`、"
            f"IC IR `{_fmt(t['rank_ic']['ic_ir'])}`、正 IC 日占比 `{_fmt(t['rank_ic']['positive_share'])}`（{t['rank_ic']['n_days']} 日）。"
        )
        lines.append(
            f"- Decile 单调性（桶序 vs 年化均值 Spearman）`{_fmt(dec['decile_spearman'])}`；D10 在桶中排名（1=最高）`{dec['d10_rank_desc']}`。"
        )
        lines.append(
            f"- raw_excess（=日超额收益）：D10 年化 `{_fmt(rex['d10_ann_mean'])}` vs EW `{_fmt(rex['ew_ann_mean'])}`，差 `{_fmt(rex['diff_ann_mean'])}`。"
        )
        lines.append(f"- Decile 计数校验（各桶大小之和 == 当日候选数）：{'通过' if dec['all_bucket_sums_match'] else '失败'}。")
        lines.append("")
    lines.append("## 4. 切片 2：入选池污染与风格体检（≥1e8，M1 Top30）")
    lines.append("")
    sv = cont["selected_vs_ew"]
    lines.append("| 指标 | 值 |")
    lines.append("| --- | --- |")
    lines.append(f"| ST 占比（当前名称） | {_fmt(cont['st_share_mean'])} |")
    lines.append(f"| 新股占比（<{par['new_listing_bars']} 交易日） | {_fmt(cont['new_listing_share_mean'])} |")
    lines.append(f"| 入选/EW 平均 vol20 | {_fmt(sv['vol20_mean_selected'], 6)} / {_fmt(sv['vol20_mean_ew'], 6)} = ×{_fmt(sv['vol20_multiple'])} |")
    lines.append(f"| 入选/EW 平均 amt20 | {_fmt(sv['amt20_mean_selected'], 1)} / {_fmt(sv['amt20_mean_ew'], 1)} = ×{_fmt(sv['amt20_multiple'])} |")
    lines.append("")
    lines.append("| 口径 | M1 Sharpe | EW Sharpe | M1−EW Sharpe | M1 年化 U5 | EW 年化 U5 | M1 MDD | EW MDD | 日数 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    b = cont["before"]
    a = cont["after_exclude_st_new"]
    lines.append(
        f"| 剔除前 | {_fmt(b['m1']['sharpe'])} | {_fmt(b['ew']['sharpe'])} | {_fmt(b['m1_minus_ew_sharpe'])} | "
        f"{_fmt(b['m1']['ann_mean_u5'])} | {_fmt(b['ew']['ann_mean_u5'])} | {_fmt(b['m1']['mdd'])} | {_fmt(b['ew']['mdd'])} | {b['m1']['n_days']} |"
    )
    lines.append(
        f"| 剔除 ST+新股后重排 | {_fmt(a['m1']['sharpe'])} | {_fmt(a['ew']['sharpe'])} | {_fmt(a['m1_minus_ew_sharpe'])} | "
        f"{_fmt(a['m1']['ann_mean_u5'])} | {_fmt(a['ew']['ann_mean_u5'])} | {_fmt(a['m1']['mdd'])} | {_fmt(a['ew']['mdd'])} | {a['m1']['n_days']} |"
    )
    lines.append("")
    lines.append(
        f"- 说明：Stage 1 资格过滤已剔除 ST，故入选池 ST 占比恒为 0，剔除动作实际只作用于新股"
        f"（剔除后日均池 `{_fmt(a['mean_pool_size'], 1)}` 只，池不足跳过 `{cont['n_days_exclusion_pool_short']}` 日）。"
    )
    lines.append("")
    lines.append("## 5. 切片 3：持仓宽度与波动率加权（≥1e8）")
    lines.append("")
    lines.append("| 组合 | 年化 U5 均值 | Sharpe | MDD | 日数 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for name in ("EW", "Top30", "Top50", "Top100", "Top200", "Top30_invvol"):
        arm = breadth["arms"][name]
        lines.append(f"| {name} | {_fmt(arm['ann_mean_u5'])} | {_fmt(arm['sharpe'])} | {_fmt(arm['mdd'])} | {arm['n_days']} |")
    lines.append("")
    lines.append(
        f"- Top30−EW Sharpe `{_fmt(breadth['top30_minus_ew_sharpe'])}`；"
        f"逆波动率加权回退等权日数 `{breadth['invvol_fallback_days']}`；"
        f"所有扩宽/降波臂 Sharpe 均低于 EW：{'是' if breadth['all_wider_arms_below_ew_sharpe'] else '否'}。"
    )
    lines.append("")
    lines.append("## 6. 切片 4：6 折时间区间与市场状态")
    lines.append("")
    for tname in ("1e8", "2e8"):
        lines.append(f"### 门槛 {tname}")
        lines.append("")
        lines.append("| fold | 区间 | 测试日 | EW 年化 | M0 年化 | M1 年化 | EW Sharpe | M0 Sharpe | M1 Sharpe | M1−M0 Sharpe | EW MDD | M0 MDD | M1 MDD | 000905 收益 | 指数日波动 | bull 日占比 | 结论 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for f in fold_table[tname]:
            arms = f["arms"]
            idx = f["index"]
            lines.append(
                f"| {f['fold']} | {f['test_first']} ~ {f['test_last']} | {f['test_days']} | "
                f"{_fmt(arms['EW']['ann_mean_u5'])} | {_fmt(arms['M0']['ann_mean_u5'])} | {_fmt(arms['M1']['ann_mean_u5'])} | "
                f"{_fmt(arms['EW']['sharpe'])} | {_fmt(arms['M0']['sharpe'])} | {_fmt(arms['M1']['sharpe'])} | "
                f"{_fmt(f['m1_minus_m0_sharpe'])} | {_fmt(arms['EW']['mdd'])} | {_fmt(arms['M0']['mdd'])} | {_fmt(arms['M1']['mdd'])} | "
                f"{_fmt(idx['close_to_close'])} | {_fmt(idx['daily_vol'])} | {_fmt(f['regime']['bull_share'])} | "
                f"{'赢' if f['verdict'] == 'win' else ('输' if f['verdict'] == 'lose' else '—')} |"
            )
        lines.append("")
    f1 = fold_table["1e8"]
    wins = [f for f in f1 if f["verdict"] == "win"]
    loses = [f for f in f1 if f["verdict"] == "lose"]

    def _pct(v: Any) -> str:
        return f"{v * 100:+.1f}%" if v is not None else "—"

    def _fold_desc(f: dict[str, Any]) -> str:
        return (
            f"F{f['fold']}（000905 {_pct(f['index']['close_to_close'])}，"
            f"bull 日占比 {_fmt(f['regime']['bull_share'])}）"
        )

    lines.append(
        "- 描述性对照（仅陈述，不做状态择时结论）：赢折 "
        + "、".join(_fold_desc(f) for f in wins)
        + "；输折 "
        + "、".join(_fold_desc(f) for f in loses)
        + "。"
    )
    lines.append("")
    lines.append("## 7. 判定（按预注册边界）")
    lines.append("")
    for tname in ("1e8", "2e8"):
        v = verdicts["slice1"][tname]
        lines.append(
            f"- **Slice 1 / {tname}**：D10 年化低于 EW = {_fmt(v['d10_ann_below_ew'])}；"
            f"D10 落在 D5–D8 之下 = {_fmt(v['d10_below_d5_d8_band'])}；"
            f"D10 年化更高但 Sharpe 更差 = {_fmt(v['d10_higher_ann_but_worse_sharpe'])}；"
            f"RankIC 均值 `{_fmt(v['rank_ic_mean'])}`（≈0 = {_fmt(v['rank_ic_near_zero'])}）。"
        )
    v2 = verdicts["slice2"]
    lines.append(
        f"- **Slice 2**：剔除 ST+新股后 M1 仍输 EW = {_fmt(v2['still_losing_ew_after_exclusion'])}；"
        f"M1−EW Sharpe 变化 `{_fmt(v2['sharpe_gap_change'])}`；ST 占比恒 0 = {_fmt(v2['st_share_trivially_zero'])}。"
    )
    v3 = verdicts["slice3"]
    lines.append(
        f"- **Slice 3**：扩宽/降波臂全部低于 EW Sharpe = {_fmt(v3['all_wider_arms_below_ew_sharpe'])}；"
        f"Top30−EW Sharpe `{_fmt(v3['top30_minus_ew_sharpe'])}`。"
    )
    v4 = verdicts["slice4"]
    lines.append(
        f"- **Slice 4**：M1 赢折 {v4['win_folds']}（{v4['n_win']} 个），输折 {v4['lose_folds']}（{v4['n_lose']} 个）。"
    )
    lines.append("")
    lines.append("## 8. 偏离登记")
    lines.append("")
    lines.append(
        "1. **预测值重放**：Stage 1 未落盘逐股预测分，本报告全部按冻结折/特征/超参/seed 重放后再诊断；"
        "不构成新的样本外验证，仅用于归因切片。EW/M0/M1 逐日值对 Stage 1 的偏差见 §1 一致性校验。"
    )
    lines.append(
        "2. **ST 占比恒为 0**：Stage 1 资格过滤（`elig = ~ST & tradeable & finite(U5)`）已剔除 ST，"
        "因此入选池不可能含 ST；§4 的“剔除 ST+新股”在实际数据上等价于“仅剔除新股”。按预注册保留该谓词并登记。"
    )
    c1 = cov["consistency_vs_stage1"].get("1e8") or {}
    c2 = cov["consistency_vs_stage1"].get("2e8") or {}
    lines.append(
        "3. **同分定序**：decile 与 Top-k 统一按 `(−pred, code)` 确定性排序；decile 用 `np.array_split(order, 10)`，"
        "候选数不被 10 整除时前若干桶多 1 只，各日桶大小之和 == 候选数已逐日校验。Stage 1 使用 "
        "`np.argsort(-p)` 默认排序；预测分在入选边界并列时两版选股不同——本重放 EW 逐日与 Stage 1 完全一致，"
        f"M0 逐日 max|Δ| `{_fmt((c1.get('M0') or {}).get('max_abs_diff'), 6)}`（1e8）/ "
        f"`{_fmt((c2.get('M0') or {}).get('max_abs_diff'), 6)}`（2e8），"
        f"M1 逐日 max|Δ| `{_fmt((c1.get('M1') or {}).get('max_abs_diff'), 6)}`，"
        f"M1 分折 Sharpe max|Δ| `{_fmt(c1.get('m1_fold_sharpe_max_abs_diff'), 6)}`；"
        "Stage 1 未落盘预测分，无法逐位复刻其并列顺序。"
    )
    lines.append(
        "4. **Top-k 等权**：Top50/100/200 在候选不足 k 时取全部候选（记录实际规模），不做补齐。"
    )
    lines.append(
        "5. **逆波动率加权**：Top30 内 `w ∝ 1/vol20` 归一化；若任一 vol20 非有限或 ≤0，则整日回退等权（记录回退日数）。"
    )
    lines.append(
        "6. **fold 市场状态**：000905 fold 收益取 fold 首末测试日收盘价之比；fold 内日波动取 fold 内相邻测试日收益的样本标准差。"
        "面板 regime 为数据集 `regime`（bull/bear），bull 日占比按 fold 测试日中有面板行的日计算。"
    )
    lines.append(
        "7. **raw_excess**：`U5 × vol20 × √5` 数学上等于 `ret5 − bench5`（日超额收益），故报其年化均值，避免 U5 口径误读。"
    )
    lines.append("")
    lines.append("## 9. 证据路径")
    lines.append("")
    lines.append("- JSON：`data/_replay/v5_retest_diagnostics.json`")
    lines.append(f"- 脚本：`{meta['script']}`")
    lines.append(f"- 预注册：`{meta['prereg']}`")
    lines.append(f"- Stage 1 读数：`{meta['stage1_json']}`")
    lines.append(f"- 股票缓存：`{meta['stock_cache']}`")
    lines.append(f"- 板块行情：`{meta['board_cache']}`")
    lines.append(f"- 板块映射：`{meta['tdx_mapping']}`")
    lines.append("")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="GOT v5 重测诊断层（EW 反超 + 折间不稳定归因）")
    ap.add_argument("--json", default=str(DEFAULT_OUT), help="输出 JSON 路径")
    ap.add_argument("--report", default=str(DEFAULT_REPORT), help="输出 Markdown 报告路径")
    args = ap.parse_args(argv)
    payload = run(Path(args.json), Path(args.report))
    cov = payload["coverage"]
    print(
        f"[done] rows={cov['n_rows']} test_days={cov['n_test_days']} "
        f"elapsed={payload['meta']['elapsed_s']}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
