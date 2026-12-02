#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v5 Stage 1：个股单引擎三臂基线（离线只读，不切生产）。

预注册：`docs/got/plans/GOT_V5_ENGINE_PREREGISTRATION_20261202.md` §2（+ §6 勘误）
上游设计：`got_v5.md` §3

口径（全部冻结，偏离见报告「偏离登记」）：
  - 样本：`stock_ohlcv_cache_strict_raw.json` 个股-日 T，T-1 及之前 >=21 个交易日。
  - 标签：`ret5 = qfq_close(T+5)/qfq_open(T+1) - 1`（qfq_open 由 raw_open 按 T+1 复权因子换算），
    `U5 = (ret5 - bench5)/(vol20*sqrt(5))`，bench = 000905.SH（T+1 open → T+5 close）。
  - 特征（T 收盘可得）：vol_ratio_5_20 / amplitude / close_pos / ret_5d / ret_20d（当日截面
    中点分位 `(k+0.5)/n`，同值按代码定序，缺失→0.5）+ amt_z20（T-19..T 20 日 ddof=1，clip ±5）
    + n_missing。
  - 板块软上下文（仅 M1）：`ctx_ma60_pct`（usable 板块 close/ma60-1 截面分位）、
    `ctx_x_score`（板块-日面板 `x` 行有限列直接均值；§6 勘误：x 为 47 列方向对齐分位，
    不再做二次截面分位）、`ctx_amt_share_pct`（板块 20 日均额占全体 usable 板块份额的
    截面分位）；个股取所属板块均值，`ctx_n_boards` / `ctx_missing`。
  - 臂：EW（流动性闸门后等权）、M0（7 特征 GBDT）、M1（M0 + 5 上下文特征）。
  - Fold：有效日 D = 单日有效行 >=100 的日期；测试块 = `np.array_split(D[25:], 4)`；
    训练 = 块起点前全部日再 embargo 5 日；训练日 <20 → fold 无效。
  - 组合：每测试日按预测分 Top30（流动性门槛 + 可交易过滤），日值 = 选中 U5 均值；
    有效 <10 只跳过该日。

用法：
    python scripts/audit_v5_stage1_stock_baseline.py [--json PATH]

输出默认：`data/_replay/v5_stage1_stock_baseline.json`。
零 LLM、零网络，只读 `data/_replay/` 与 `data/board_constituents/`。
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

import scripts.audit_node2_board_stock_dilution as l2  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import _load_data  # noqa: E402
from scripts.audit_node2_board_stock_dilution import (  # noqa: E402
    _one_word,
    load_aliases,
    load_em_boards,
    mapping_coverage,
)
from scripts.audit_node2_single_ranking_lane import (  # noqa: E402
    BOARD_CACHE,
    INDEX_CACHE,
    _bench_fwd,
    _bench_maps,
)
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

STRICT_RAW = ROOT / "data" / "_replay" / "stock_ohlcv_cache_strict_raw.json"
DEFAULT_OUT = ROOT / "data" / "_replay" / "v5_stage1_stock_baseline.json"
PREREG = "docs/got/plans/GOT_V5_ENGINE_PREREGISTRATION_20261202.md"

WINDOW_START = "2026-06-01"
WINDOW_END = "2026-11-05"
BENCH = "000905.SH"

MIN_PRIOR = 21
H = 5
TOP_N = 30
MIN_DAY_ROWS = 100
MIN_SELECTED = 10
EMBARGO = 5
N_FOLDS = 4
TEST_OFFSET = 25
MIN_TRAIN_DAYS = 20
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


def _mean(values: list[Optional[float]]) -> Optional[float]:
    vals = [float(v) for v in values if _fin(v)]
    return float(np.mean(vals)) if vals else None


def mid_rank_pct(items: dict[str, Optional[float]]) -> dict[str, float]:
    """中点口径 `(k+0.5)/n`；缺失不参与分母；同值按代码定序（与 AggregatorNode._pct_rank 一致）。"""
    rows = [(k, float(v)) for k, v in items.items() if _fin(v)]
    if not rows:
        return {}
    rows.sort(key=lambda kv: (kv[1], kv[0]))
    n = len(rows)
    return {k: (i + 0.5) / n for i, (k, _) in enumerate(rows)}


def _safe_div(a: float, b: float) -> Optional[float]:
    if not _fin(a) or not _fin(b) or abs(b) < 1e-12:
        return None
    return float(a) / float(b)


def _ret_ratio(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if not _fin(a) or not _fin(b) or b <= 0:
        return None
    return float(a) / float(b) - 1.0


def _round(x: Optional[float], nd: int = 6) -> Optional[float]:
    if x is None or not _fin(x):
        return None
    return round(float(x), nd)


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
            if j is None:
                continue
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

def build_stock_rows(
    stock_data: dict,
    bench: dict,
    board_ctx: dict[str, dict[str, dict[str, float]]],
    reverse: dict[str, list[str]],
) -> dict[str, Any]:
    """构造全部个股-日行（特征原始值 + 标签 + 资格），再按日做截面分位。"""
    row_dates: list[str] = []
    row_codes: list[str] = []
    row_feats: list[list[Optional[float]]] = []
    row_nmiss: list[int] = []
    row_u5: list[Optional[float]] = []
    row_elig: list[bool] = []
    row_amt20: list[Optional[float]] = []
    stat = defaultdict(int)

    for code, entry in stock_data.items():
        dates = entry.get("dates") or []
        n = len(dates)
        if n < MIN_PRIOR + H + 1:
            continue
        raw = entry["raw"]
        qmap = entry["qfq"]
        name = entry.get("name") or ""
        is_st = "ST" in name.upper()
        o = [raw[d][0] for d in dates]
        h = [raw[d][1] for d in dates]
        lo = [raw[d][2] for d in dates]
        c = [raw[d][3] for d in dates]
        vol = [raw[d][4] for d in dates]
        q = [qmap.get(d) for d in dates]
        amt = [
            (c[k] * vol[k] * 100.0) if (_fin(c[k]) and _fin(vol[k])) else None
            for k in range(n)
        ]

        for i in range(MIN_PRIOR, n - H):
            d = dates[i]
            if d < WINDOW_START or dates[i + H] > WINDOW_END:
                continue
            stat["stock_days"] += 1

            # 6 特征（原始口径）
            v5 = vol[i - 4:i + 1]
            v20 = vol[i - 19:i + 1]
            m5 = _mean(v5)
            m20 = _mean(v20)
            vol_ratio = _safe_div(m5, m20) if m20 and m20 > 0 else None

            amplitude = None
            if _fin(h[i]) and _fin(lo[i]) and _fin(c[i - 1]) and c[i - 1] > 0:
                amplitude = (h[i] - lo[i]) / c[i - 1]

            close_pos = None
            if _fin(h[i]) and _fin(lo[i]) and _fin(c[i]):
                rng = h[i] - lo[i]
                close_pos = 0.5 if rng == 0 else (c[i] - lo[i]) / rng

            ret_5d = _ret_ratio(q[i], q[i - 5])
            ret_20d = _ret_ratio(q[i], q[i - 20])

            amt_z20 = None
            win_amt = amt[i - 19:i + 1]
            if len(win_amt) == 20 and all(_fin(v) for v in win_amt):
                arr = np.asarray(win_amt, dtype=float)
                sd = float(arr.std(ddof=1))
                if sd > 1e-9:
                    amt_z20 = float((arr[-1] - arr.mean()) / sd)
                    amt_z20 = max(-5.0, min(5.0, amt_z20))

            amt20 = float(np.mean(win_amt)) if len(win_amt) == 20 and all(_fin(v) for v in win_amt) else None

            feats = [vol_ratio, amplitude, close_pos, ret_5d, ret_20d, amt_z20]
            nmiss = sum(1 for v in feats if v is None)
            stat["n_missing_sum"] += nmiss

            # 标签 U5
            t1 = dates[i + 1]
            t5 = dates[i + H]
            r1 = raw.get(t1)
            q1 = q[i + 1]
            q5 = q[i + H]
            u5 = None
            if r1 is not None and _fin(r1[0]) and _fin(r1[3]) and r1[0] > 0 and r1[3] > 0 and _fin(q1) and _fin(q5):
                qfq_open = r1[0] * q1 / r1[3]
                if qfq_open > 0:
                    ret5 = q5 / qfq_open - 1.0
                    bench5 = _bench_fwd(bench, BENCH, t1, t5)
                    rets = []
                    for k in range(i - 19, i + 1):
                        a, b = q[k - 1], q[k]
                        if _fin(a) and _fin(b) and a > 0:
                            rets.append(b / a - 1.0)
                    if len(rets) >= 15 and bench5 is not None:
                        vol20 = float(np.std(rets, ddof=1))
                        if vol20 > 0:
                            u5 = (ret5 - bench5) / (vol20 * math.sqrt(H))
            if u5 is None:
                stat["label_missing"] += 1

            # 资格：非 ST / T+1 有量 / T+1 非一字涨停 / U5 有限
            tradeable = (
                r1 is not None
                and _fin(r1[4])
                and r1[4] > 0
                and not _one_word(entry, t1, code, is_st, "up")
            )
            eligible = (not is_st) and tradeable and u5 is not None and _fin(u5)
            if not eligible:
                if is_st:
                    stat["drop_st"] += 1
                elif u5 is None:
                    stat["drop_label"] += 1
                else:
                    stat["drop_untradeable"] += 1

            row_dates.append(d)
            row_codes.append(code)
            row_feats.append(feats)
            row_nmiss.append(nmiss)
            row_u5.append(u5)
            row_elig.append(eligible)
            row_amt20.append(amt20)

    n = len(row_dates)
    feat_names = ("vol_ratio_5_20", "amplitude", "close_pos", "ret_5d", "ret_20d")
    fcols = {name: np.full(n, np.nan) for name in feat_names}
    for idx, row in enumerate(row_feats):
        for k, name in enumerate(feat_names):
            v = row[k]
            if v is not None:
                fcols[name][idx] = v

    by_date: dict[str, list[int]] = defaultdict(list)
    for idx, d in enumerate(row_dates):
        by_date[d].append(idx)

    x5 = np.full((n, 5), np.nan, dtype=float)
    for d, idxs in by_date.items():
        for k, name in enumerate(feat_names):
            pct = mid_rank_pct({row_codes[i]: fcols[name][i] for i in idxs})
            for i in idxs:
                x5[i, k] = pct.get(row_codes[i], 0.5)

    amt_z = np.array(
        [max(-5.0, min(5.0, float(r[5]))) if r[5] is not None else np.nan for r in row_feats],
        dtype=float,
    )
    nmiss = np.array(row_nmiss, dtype=float)
    x7 = np.column_stack([x5, np.nan_to_num(amt_z, nan=0.0), nmiss])

    # 上下文特征
    ctx = np.full((n, 5), 0.0, dtype=float)
    ctx[:, 0:3] = 0.5
    ctx_covered = 0
    for i, (d, code) in enumerate(zip(row_dates, row_codes)):
        boards = reverse.get(code) or []
        bmap = board_ctx.get(d) or {}
        vals = [bmap[b] for b in boards if b in bmap]
        if not vals:
            ctx[i, 4] = 1.0
            continue
        if row_elig[i]:
            ctx_covered += 1
        ctx[i, 0] = float(np.mean([v["ctx_ma60_pct"] for v in vals]))
        ctx[i, 1] = float(np.mean([v["ctx_x_score"] for v in vals]))
        ctx[i, 2] = float(np.mean([v["ctx_amt_share_pct"] for v in vals]))
        ctx[i, 3] = float(len(vals))
        ctx[i, 4] = 0.0

    x12 = np.column_stack([x7, ctx])
    u5 = np.array([np.nan if v is None else float(v) for v in row_u5], dtype=float)
    elig = np.array(row_elig, dtype=bool)
    amt20 = np.array([np.nan if v is None else float(v) for v in row_amt20], dtype=float)

    day_valid_counts = {d: int(elig[idxs].sum()) for d, idxs in by_date.items()}
    stat["n_rows_total"] = n
    stat["n_rows_eligible"] = int(elig.sum())
    stat["ctx_covered_rows"] = ctx_covered
    stat["ctx_covered_frac"] = round(ctx_covered / int(elig.sum()), 4) if int(elig.sum()) else None
    stat["mean_missing"] = round(float(np.mean(row_nmiss)), 3) if row_nmiss else None

    return {
        "dates": row_dates,
        "codes": row_codes,
        "x7": x7,
        "x12": x12,
        "u5": u5,
        "elig": elig,
        "amt20": amt20,
        "by_date": dict(by_date),
        "day_valid_counts": day_valid_counts,
        "stat": dict(stat),
    }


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

def run(json_path: Path) -> dict[str, Any]:
    t0 = time.time()

    # 1. 面板
    p_dates, p_codes, _ret5, _bench5, _u5, p_x, _regime, _days = _load_data()
    panel_index: dict[tuple[str, str], int] = {
        (str(d), str(c)): i for i, (d, c) in enumerate(zip(p_dates, p_codes))
    }
    print(f"[panel] rows={len(p_dates)} dates={len(set(p_dates.tolist()))} x_cols={p_x.shape[1]}")

    # 2. 个股缓存（strict_raw）
    l2.STOCK_CACHE = STRICT_RAW
    stock_data, stock_meta = l2.load_stock_data()
    print(f"[stock] symbols={len(stock_data)} cache={STRICT_RAW.name}")

    # 3. 基准
    bench = _bench_maps(_load_json(INDEX_CACHE))
    if BENCH not in bench:
        raise RuntimeError(f"bench {BENCH} missing in {INDEX_CACHE}")

    # 4. 板块映射（usable）
    board_payload = _load_json(BOARD_CACHE)
    em = load_em_boards()
    aliases = load_aliases()
    cov = mapping_coverage(
        board_payload,
        stock_data,
        em,
        aliases,
        stock_meta.get("start"),
        stock_meta.get("end"),
    )
    usable = [b for b in cov["boards"] if b.get("usable") and b.get("codes")]
    usable_codes = [b["code"] for b in usable]
    reverse: dict[str, list[str]] = defaultdict(list)
    for b in usable:
        for s in b["codes"]:
            if s in stock_data:
                reverse[s].append(b["code"])
    print(f"[mapping] usable_boards={len(usable)} mapped_stocks={len(reverse)}")

    # 5. 板块软上下文
    all_dates = sorted({d for e in stock_data.values() for d in (e.get("dates") or [])})
    window_dates = [d for d in all_dates if WINDOW_START <= d <= WINDOW_END]
    board_ctx = build_board_context(board_payload, usable_codes, p_x, panel_index, window_dates)
    print(f"[ctx] board_days={len(board_ctx)} usable_boards={len(usable_codes)}")

    # 6. 个股行
    rows = build_stock_rows(stock_data, bench, board_ctx, reverse)
    stat = rows["stat"]
    print(
        f"[rows] total={stat['n_rows_total']} eligible={stat['n_rows_eligible']} "
        f"ctx_covered={stat['ctx_covered_frac']}"
    )

    # 7. 有效日 + fold
    day_counts = rows["day_valid_counts"]
    D = sorted(d for d, c in day_counts.items() if c >= MIN_DAY_ROWS and d >= WINDOW_START and d <= WINDOW_END)
    print(f"[days] valid={len(D)} first={D[0] if D else None} last={D[-1] if D else None}")

    day_pos = {d: i for i, d in enumerate(D)}
    X7 = rows["x7"]
    X12 = rows["x12"]
    u5 = rows["u5"]
    elig = rows["elig"]
    amt20 = rows["amt20"]
    row_dates = rows["dates"]
    row_codes = rows["codes"]

    row_day = np.array([day_pos.get(d, -1) for d in row_dates], dtype=int)
    in_panel = row_day >= 0
    # 有效行：eligible 且属于有效日
    base_mask = elig & in_panel
    y_all = u5[base_mask]
    amt_all = amt20[base_mask]
    X7_all = X7[base_mask]
    X12_all = X12[base_mask]
    codes_all = [c for c, m in zip(row_codes, base_mask) if m]
    dates_all = [d for d, m in zip(row_dates, base_mask) if m]
    print(f"[sample] train_rows_pool={len(y_all)}")

    # 8. walk-forward
    blocks = np.array_split(np.array(D[TEST_OFFSET:], dtype=object), N_FOLDS) if len(D) > TEST_OFFSET else []
    folds: list[dict[str, Any]] = []
    cand_counts: dict[str, list[int]] = {t: [] for t, _ in LIQ_THRESHOLDS}
    sel_counts: dict[str, list[int]] = {t: [] for t, _ in LIQ_THRESHOLDS}

    for fi, block in enumerate(blocks):
        block = [str(x) for x in block.tolist()]
        if not block:
            folds.append({"fold": fi + 1, "train_days": 0, "test_days": 0, "valid": False, "reason": "empty_test"})
            continue
        first = block[0]
        train = [d for d in D if d < first]
        train = train[:-EMBARGO] if len(train) > EMBARGO else []
        test_days = block
        valid = len(train) >= MIN_TRAIN_DAYS and len(test_days) >= 1
        reason = None if valid else ("train_days<20" if len(train) < MIN_TRAIN_DAYS else "no_test_days")
        rec: dict[str, Any] = {
            "fold": fi + 1,
            "train_days": len(train),
            "test_days": len(test_days),
            "test_first": test_days[0],
            "test_last": test_days[-1],
            "valid": valid,
            "reason": reason,
            "arms": {},
            "sharpe_diff": None,
            "mdd_diff": None,
        }
        if valid:
            train_set = set(train)
            test_set = set(test_days)
            tr_mask = np.array([d in train_set for d in dates_all], dtype=bool) & np.isfinite(y_all)
            te_mask = np.array([d in test_set for d in dates_all], dtype=bool)
            # 每折两臂各拟合一次（训练行相同：全量有效行）
            models = {}
            for arm, Xmat in (("M0", X7_all), ("M1", X12_all)):
                model = HistGradientBoostingRegressor(
                    max_depth=3,
                    learning_rate=0.05,
                    max_iter=200,
                    l2_regularization=1.0,
                    early_stopping=False,
                    random_state=42,
                )
                model.fit(Xmat[tr_mask], y_all[tr_mask])
                models[arm] = model
            # 逐测试日排序
            preds = {
                arm: models[arm].predict(Xmat[te_mask])
                for arm, Xmat in (("M0", X7_all), ("M1", X12_all))
            }
            te_dates = [d for d, m in zip(dates_all, te_mask) if m]
            te_y = y_all[te_mask]
            te_amt = amt_all[te_mask]
            fold_map = {d: i for i, d in enumerate(test_days)}
            order_by_day: dict[int, list[int]] = defaultdict(list)
            for i, d in enumerate(te_dates):
                order_by_day[fold_map[d]].append(i)
            for tname, thr in LIQ_THRESHOLDS:
                thr_rec: dict[str, Any] = {}
                series = {arm: [] for arm in ("EW", "M0", "M1")}
                for di in sorted(order_by_day):
                    d = test_days[di]
                    idxs = order_by_day[di]
                    cand = [i for i in idxs if _fin(te_amt[i]) and te_amt[i] >= thr and _fin(te_y[i])]
                    if len(cand) < MIN_SELECTED:
                        continue
                    cand_counts[tname].append(len(cand))
                    cand_arr = np.array(cand, dtype=int)
                    ew_val = float(np.mean(te_y[cand_arr]))
                    series["EW"].append({"date": d, "u5": _round(ew_val, 6), "n": len(cand)})
                    for arm in ("M0", "M1"):
                        p = preds[arm][cand_arr]
                        sel_local = np.argsort(-p)[:TOP_N]
                        sel = cand_arr[sel_local]
                        vals = te_y[sel]
                        vals = vals[np.isfinite(vals)]
                        if len(vals) < MIN_SELECTED:
                            continue
                        v = float(np.mean(vals))
                        series[arm].append({"date": d, "u5": _round(v, 6), "n": int(len(vals))})
                        if arm == "M1":
                            sel_counts[tname].append(int(len(vals)))
                for arm in series:
                    thr_rec[arm] = _arm_stats(series[arm])
                s = {arm: thr_rec[arm]["sharpe"] for arm in thr_rec}
                m = {arm: thr_rec[arm]["mdd"] for arm in thr_rec}
                rec.setdefault("thresholds", {})[tname] = {
                    "arms": thr_rec,
                    "series": series,
                    "sharpe_diff": _round((s["M1"] - s["M0"]), 6) if s["M1"] is not None and s["M0"] is not None else None,
                    "mdd_diff": _round((m["M1"] - m["M0"]), 6) if m["M1"] is not None and m["M0"] is not None else None,
                }
            # 主门槛（1e8）在 fold 顶层镜像，便于报告直读
            primary = rec.get("thresholds", {}).get("1e8")
            if primary:
                rec["arms"] = primary["arms"]
                rec["sharpe_diff"] = primary["sharpe_diff"]
                rec["mdd_diff"] = primary["mdd_diff"]
        folds.append(rec)

    # 9. 门禁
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

        test_day_union = set()
        for f in valid_folds:
            for arm in ("EW", "M0", "M1"):
                test_day_union.update(r["date"] for r in f["thresholds"][tname]["series"][arm])
        n_test_days = len(test_day_union)

        # 汇总各臂均值（按 fold 等权，与门禁一致）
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

        insufficient = len(valid_folds) < 3 or n_test_days < 40
        if insufficient:
            verdict = "INSUFFICIENT"
        else:
            cond1 = mean_sd is not None and mean_sd > 0
            cond2 = n_pos >= 3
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

        # 每日序列（跨 fold 拼接，按日期排序）
        ds: dict[str, list[dict[str, Any]]] = {}
        for arm in ("EW", "M0", "M1"):
            merged: list[dict[str, Any]] = []
            for f in valid_folds:
                merged.extend(f["thresholds"][tname]["series"][arm])
            merged.sort(key=lambda r: r["date"])
            ds[arm] = merged
        daily_series[tname] = ds

    # 清理 fold 内的临时 series（daily_series 已有全量）
    fold_out = []
    for f in folds:
        o = {k: v for k, v in f.items() if k != "thresholds"}
        if "thresholds" in f:
            o["thresholds"] = {
                t: {kk: vv for kk, vv in tv.items() if kk != "series"}
                for t, tv in f["thresholds"].items()
            }
        fold_out.append(o)

    n_stocks = len({c for c, m in zip(row_codes, rows["elig"]) if m})
    payload = {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "script": "scripts/audit_v5_stage1_stock_baseline.py",
            "prereg": PREREG,
            "python": platform.python_version(),
            "stock_cache": str(STRICT_RAW.relative_to(ROOT)),
            "board_cache": str(BOARD_CACHE.relative_to(ROOT)),
            "dataset": "data/_replay/node2_single_ranking_dataset.npz",
            "bench": BENCH,
            "elapsed_s": round(time.time() - t0, 1),
        },
        "parameters": {
            "window_start": WINDOW_START,
            "window_end": WINDOW_END,
            "horizon_days": H,
            "min_prior_bars": MIN_PRIOR,
            "min_day_rows": MIN_DAY_ROWS,
            "top_n": TOP_N,
            "min_selected": MIN_SELECTED,
            "embargo_days": EMBARGO,
            "n_folds": N_FOLDS,
            "test_offset": TEST_OFFSET,
            "min_train_days": MIN_TRAIN_DAYS,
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
        },
        "coverage": {
            "n_stocks": n_stocks,
            "n_rows": stat.get("n_rows_eligible"),
            "n_rows_total": stat.get("n_rows_total"),
            "n_days": len(D),
            "n_days_first": D[0] if D else None,
            "n_days_last": D[-1] if D else None,
            "ctx_covered_frac": stat.get("ctx_covered_frac"),
            "ctx_covered_rows": stat.get("ctx_covered_rows"),
            "mean_n_missing": stat.get("mean_missing"),
            "n_usable_boards": len(usable),
            "n_mapped_stocks": len(reverse),
            "n_board_days_ctx": len(board_ctx),
            "drops": {
                "st": stat.get("drop_st", 0),
                "label": stat.get("drop_label", 0),
                "untradeable": stat.get("drop_untradeable", 0),
            },
            "panel_dates": len(set(p_dates.tolist())),
            "panel_x_cols": int(p_x.shape[1]),
        },
        "folds": fold_out,
        "thresholds": thresholds,
        "daily_series": daily_series,
        "gates": gates,
    }

    json_path.parent.mkdir(parents=True, exist_ok=True)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"[write] {json_path}")
    for t, v in gates.items():
        print(f"[gate] {t}: {v}")
    return payload


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="GOT v5 Stage 1 个股三臂基线")
    ap.add_argument("--json", default=str(DEFAULT_OUT), help="输出 JSON 路径")
    args = ap.parse_args(argv)
    payload = run(Path(args.json))
    cov = payload["coverage"]
    print(
        f"[done] stocks={cov['n_stocks']} rows={cov['n_rows']} days={cov['n_days']} "
        f"elapsed={payload['meta']['elapsed_s']}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
