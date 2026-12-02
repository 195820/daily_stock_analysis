#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v5 重测 Stage 0: 个股先动、板块后成（新数据底座, 描述性, 零 LLM/零网络）。

预注册: `docs/got/plans/GOT_V5_RETEST_PREREGISTRATION_20261202.md` §1（2026-12-02 冻结）
旧底座产物（作废, 不复用）: `scripts/audit_v5_stage0_probe.py` / `v5_stage0_probe.json`

口径（冻结, 见预注册 §0/§1）:
- 个股: `stock_ohlcv_cache_all_2024_2026.json` → `symbols[code].raw`（7 字段）+
  `qfq_close`；`masks[code].dates` 的行整行剔除。
- 板块映射: `tdx_board_constituents.json` 的 `boards`（339 个有 TDX 成分的板块；
  19 个地区板块无成分，不参与）。成分股为 6 位 A 股代码。
- 样本: 面板（`_load_data()`）板块-日, 日期 ∈ [2024-06-18, 2026-11-09] 且板块 ∈ 339 映射；
  该板块-日需 ≥5 只成分股具备 ≥25 根前序 bar。
- Y: 面板当日 `day['y_set']`（U5 截面 Top30 的全局行号）成员。
- 成分股统计（每板块-日, 对可用成分股取均值/占比; j = 该日在该股自身（mask 后）日期序列的下标）:
    pre_ret5       = qfq_close[j-1] / qfq_close[j-6] - 1
    pre_burst_frac = 成分股在 j-5..j-1 任一日 qfq 日收益 ≥ 4% 的占比
    pre_vol_ratio  = mean(vol[j-5..j-1]) / mean(vol[j-25..j-6])
- 配对: 同板块 Y 日 vs 非 Y 日（各 ≥5 日）, Δ = mean(Y) − mean(non-Y);
  汇总板块 Δ 均值、Δ>0 板块占比; 交易日期序列 6 等分 fold 统计各 fold Δ。
- premise_supported: Δ(pre_ret5) > 0 且 Δ(pre_burst_frac) ≥ 0.05 且 6 fold 中 ≥4 个
  Δ(pre_burst_frac) > 0。

用法:
python scripts/audit_v5_retest_stage0.py
python scripts/audit_v5_retest_stage0.py --json data/_replay/v5_retest_stage0.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path
from statistics import mean, median
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_full_sample_factor_panel import _load_data  # noqa: E402

PREREG = "docs/got/plans/GOT_V5_RETEST_PREREGISTRATION_20261202.md"
STOCK_CACHE = ROOT / "data" / "_replay" / "stock_ohlcv_cache_all_2024_2026.json"
BOARD_MAP = ROOT / "data" / "_replay" / "tdx_board_constituents.json"
DEFAULT_JSON = ROOT / "data" / "_replay" / "v5_retest_stage0.json"

WINDOW_START = "2024-06-18"
WINDOW_END = "2026-11-09"
MIN_CONSTITUENTS = 5
MIN_PRIOR_BARS = 25
BURST_THRESHOLD = 0.04
MIN_Y_DAYS = 5
MIN_NON_Y_DAYS = 5
N_FOLDS = 6

# 正常可交易池口径（预注册 §0.1）: 非 ST、T+1 有量、20 日均额 ≥ 1e8 元
POOL_MIN_AMT_20D = 1e8
POOL_AMT_WINDOW = 20

STATS = ("pre_ret5", "pre_burst_frac", "pre_vol_ratio")


# ── 工具 ──────────────────────────────────────────────────────────────

def _finite(x: Any) -> Optional[float]:
    """float 化并剔除 NaN/inf（JSON 不允许）。"""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _r(x: Any, nd: int = 6) -> Optional[float]:
    v = _finite(x)
    return None if v is None else round(v, nd)


def _mean_or_none(vals: list[float]) -> Optional[float]:
    return mean(vals) if vals else None


def _is_st(name: str) -> bool:
    return "ST" in (name or "").upper()


def _load_stocks() -> tuple[dict[str, dict], dict[str, Any], dict[str, Any]]:
    """新个股缓存 → {code: {name, dates, pos, qfq, vol, ret5, burst, vratio}}, meta, masks。

    mask_dates 的行在个股序列里整行剔除（预注册 §0.2）。
    """
    with open(STOCK_CACHE, encoding="utf-8") as f:
        payload = json.load(f)
    meta = payload.get("meta") or {}
    masks = payload.get("masks") or {}
    symbols = payload.get("symbols") or {}

    stocks: dict[str, dict] = {}
    for code, entry in symbols.items():
        mask = set((masks.get(code) or {}).get("dates") or [])
        mask |= set(entry.get("mask_dates") or [])
        qfq_map = {row[0]: row[1] for row in (entry.get("qfq_close") or []) if row}
        dates: list[str] = []
        qfq: list[Optional[float]] = []
        vol: list[Optional[float]] = []
        amt: list[Optional[float]] = []
        for row in entry.get("raw") or []:
            d = row[0]
            if d in mask:
                continue
            dates.append(d)
            qfq.append(qfq_map.get(d))
            vol.append(row[5] if len(row) > 5 else None)
            amt.append(row[6] if len(row) > 6 else None)

        n = len(dates)
        ret5: list[Optional[float]] = [None] * n
        burst: list[Optional[float]] = [None] * n
        vratio: list[Optional[float]] = [None] * n
        for j in range(MIN_PRIOR_BARS, n):
            a, b = qfq[j - 1], qfq[j - 6]
            if a and b and a > 0 and b > 0:
                ret5[j] = a / b - 1.0
            hit = 0.0
            for k in range(j - 5, j):
                p, q = qfq[k - 1], qfq[k]
                if p and q and p > 0 and q / p - 1.0 >= BURST_THRESHOLD:
                    hit = 1.0
                    break
            burst[j] = hit
            short = vol[j - 5:j]
            base = vol[j - 25:j - 5]
            if (
                len(short) == 5
                and len(base) == 20
                and all(v is not None and v > 0 for v in short + base)
            ):
                base_mean = sum(base) / 20.0
                if base_mean > 0:
                    vratio[j] = (sum(short) / 5.0) / base_mean

        stocks[code] = {
            "name": entry.get("name") or "",
            "dates": dates,
            "pos": {d: i for i, d in enumerate(dates)},
            "qfq": qfq,
            "vol": vol,
            "amt": amt,
            "ret5": ret5,
            "burst": burst,
            "vratio": vratio,
        }
    return stocks, meta, masks


def _board_day_stats(
    constituents: list[str],
    date: str,
    stocks: dict[str, dict],
) -> tuple[Optional[float], Optional[float], Optional[float], int]:
    """单板块-日成分股统计; n_used = 具备 ≥MIN_PRIOR_BARS 根前序 bar 的成分股数。"""
    ret5: list[float] = []
    burst: list[float] = []
    vratio: list[float] = []
    n_used = 0
    for code in constituents:
        s = stocks.get(code)
        if s is None:
            continue
        j = s["pos"].get(date)
        if j is None or j < MIN_PRIOR_BARS:
            continue
        n_used += 1
        if s["ret5"][j] is not None:
            ret5.append(s["ret5"][j])
        if s["burst"][j] is not None:
            burst.append(s["burst"][j])
        if s["vratio"][j] is not None:
            vratio.append(s["vratio"][j])
    return (
        _mean_or_none(ret5),
        _mean_or_none(burst),
        _mean_or_none(vratio),
        n_used,
    )


def _paired_by_board(records: list[dict]) -> list[dict]:
    """同板块内 Y vs 非 Y 配对; 各需 ≥MIN_Y_DAYS / ≥MIN_NON_Y_DAYS 日。"""
    grouped: dict[str, list[dict]] = {}
    for rec in records:
        grouped.setdefault(rec["code"], []).append(rec)
    out: list[dict] = []
    for code in sorted(grouped):
        rows = grouped[code]
        ys = [r for r in rows if r["y"]]
        ns = [r for r in rows if not r["y"]]
        item: dict[str, Any] = {
            "code": code,
            "name": rows[0]["name"],
            "n_days": len(rows),
            "n_y": len(ys),
            "n_non_y": len(ns),
            "eligible": len(ys) >= MIN_Y_DAYS and len(ns) >= MIN_NON_Y_DAYS,
            "means": {},
            "deltas": {},
        }
        for stat in STATS:
            yv = [r[stat] for r in ys if r[stat] is not None]
            nv = [r[stat] for r in ns if r[stat] is not None]
            item["means"][stat] = {
                "y": _r(_mean_or_none(yv)),
                "non_y": _r(_mean_or_none(nv)),
            }
            if item["eligible"] and yv and nv:
                item["deltas"][stat] = _r(mean(yv) - mean(nv))
            else:
                item["deltas"][stat] = None
        out.append(item)
    return out


def _folds(records: list[dict]) -> list[dict]:
    """交易日期序列 6 等分（连续）; 每 fold 算 Y 均值 − 非 Y 均值。"""
    by_date: dict[str, list[dict]] = {}
    for rec in records:
        by_date.setdefault(rec["date"], []).append(rec)
    dates = sorted(by_date)
    n = len(dates)
    out: list[dict] = []
    for k in range(N_FOLDS):
        lo, hi = k * n // N_FOLDS, (k + 1) * n // N_FOLDS
        fold_dates = dates[lo:hi]
        chunk = [rec for d in fold_dates for rec in by_date[d]]
        ys = [r for r in chunk if r["y"]]
        ns = [r for r in chunk if not r["y"]]
        valid = bool(ys) and bool(ns)
        item: dict[str, Any] = {
            "fold": k + 1,
            "date_start": fold_dates[0] if fold_dates else None,
            "date_end": fold_dates[-1] if fold_dates else None,
            "n_dates": len(fold_dates),
            "n_board_days": len(chunk),
            "n_y": len(ys),
            "n_non_y": len(ns),
            "valid": valid,
            "y_means": {},
            "non_y_means": {},
            "deltas": {},
        }
        for stat in STATS:
            yv = [r[stat] for r in ys if r[stat] is not None]
            nv = [r[stat] for r in ns if r[stat] is not None]
            item["y_means"][stat] = _r(_mean_or_none(yv))
            item["non_y_means"][stat] = _r(_mean_or_none(nv))
            item["deltas"][stat] = (
                _r(mean(yv) - mean(nv)) if valid and yv and nv else None
            )
        out.append(item)
    return out


def _summarize(by_board: list[dict], records: list[dict]) -> dict:
    eligible = [b for b in by_board if b["eligible"]]
    summary: dict[str, Any] = {}
    pos: dict[str, dict] = {}
    for stat in STATS:
        deltas = [b["deltas"][stat] for b in eligible if b["deltas"][stat] is not None]
        summary[f"delta_{stat}"] = _r(mean(deltas)) if deltas else None
        n_pos = sum(1 for d in deltas if d > 0)
        pos[stat] = {
            "n_boards": len(deltas),
            "n_pos": n_pos,
            "share_pos": _r(n_pos / len(deltas)) if deltas else None,
        }
    summary["boards_with_delta_pos"] = pos

    ys = [r for r in records if r["y"]]
    ns = [r for r in records if not r["y"]]
    pooled: dict[str, Any] = {
        "n_y": len(ys),
        "n_non_y": len(ns),
        "y_means": {},
        "non_y_means": {},
        "deltas": {},
    }
    for stat in STATS:
        yv = [r[stat] for r in ys if r[stat] is not None]
        nv = [r[stat] for r in ns if r[stat] is not None]
        pooled["y_means"][stat] = _r(_mean_or_none(yv))
        pooled["non_y_means"][stat] = _r(_mean_or_none(nv))
        pooled["deltas"][stat] = (
            _r(mean(yv) - mean(nv)) if yv and nv else None
        )
    summary["pooled"] = pooled

    folds = _folds(records)
    summary["folds"] = folds
    summary["fold_rule"] = "sorted unique dates split into 6 contiguous equal-size date folds"

    d_ret = _finite(summary["delta_pre_ret5"])
    d_burst = _finite(summary["delta_pre_burst_frac"])
    burst_pos_folds = sum(
        1
        for f in folds
        if f["deltas"]["pre_burst_frac"] is not None and f["deltas"]["pre_burst_frac"] > 0
    )
    n_valid_folds = sum(1 for f in folds if f["valid"])
    supported = bool(
        d_ret is not None
        and d_ret > 0
        and d_burst is not None
        and d_burst >= 0.05
        and burst_pos_folds >= 4
    )
    summary["premise_checks"] = {
        "pre_ret5_gt_0": bool(d_ret is not None and d_ret > 0),
        "burst_delta_ge_0.05": bool(d_burst is not None and d_burst >= 0.05),
        "burst_positive_folds": burst_pos_folds,
        "n_valid_folds": n_valid_folds,
        "rule": "d_ret5>0 and d_burst>=0.05 and >=4 of 6 folds d_burst>0",
    }
    summary["premise_supported"] = supported
    return summary


def _tradable_pool(stocks: dict[str, dict]) -> dict[str, Any]:
    """正常可交易池（预注册 §0.1）: 非 ST 且 T+1 有量 且 20 日均额 ≥1e8。

    T 的 T+1 取全局交易日历（所有个股日期并集）上的下一交易日; 该股 T+1 无 bar 或无成交量
    视为不可交易。20 日均额 = 该股自身最近 20 根 bar（含 T）的 raw amount 均值。
    """
    calendar = sorted({d for s in stocks.values() for d in s["dates"]})
    cal_idx = {d: i for i, d in enumerate(calendar)}
    counts: dict[str, int] = {}
    for s in stocks.values():
        if _is_st(s["name"]):
            continue
        dates, vol, amt = s["dates"], s["vol"], s["amt"]
        n = len(dates)
        if n <= POOL_AMT_WINDOW:
            continue
        # 该股在日历上的 bar 存在性 + 成交量（用于 T+1 判断）
        vol_at: dict[int, Optional[float]] = {
            cal_idx[dates[p]]: vol[p] for p in range(n)
        }
        for p in range(POOL_AMT_WINDOW - 1, n):
            ci = cal_idx[dates[p]]
            nxt = ci + 1
            if nxt >= len(calendar):
                continue
            v1 = vol_at.get(nxt)
            if not v1 or v1 <= 0:
                continue
            window = amt[p - POOL_AMT_WINDOW + 1:p + 1]
            if any(a is None for a in window):
                continue
            if sum(window) / POOL_AMT_WINDOW < POOL_MIN_AMT_20D:
                continue
            d = dates[p]
            counts[d] = counts.get(d, 0) + 1
    daily = sorted(counts.items())
    values = [v for _d, v in daily]
    last_date = daily[-1][0] if daily else None
    return {
        "definition": (
            f"non-ST, next-session vol>0, {POOL_AMT_WINDOW}d mean raw amount "
            f">= {POOL_MIN_AMT_20D:.0f}"
        ),
        "n_days": len(daily),
        "first_date": daily[0][0] if daily else None,
        "last_date": last_date,
        "mean_count": _r(mean(values)) if values else None,
        "median_count": _r(median(values)) if values else None,
        "min_count": min(values) if values else None,
        "max_count": max(values) if values else None,
        "last_snapshot": {
            "date": last_date,
            "count": counts.get(last_date) if last_date else None,
        },
        "universe_n_symbols": len(stocks),
        "universe_n_non_st": sum(1 for s in stocks.values() if not _is_st(s["name"])),
    }


def run(args: argparse.Namespace) -> dict:
    t0 = datetime.now()
    dates, codes, _ret, _b, _U, _x, _regime, days = _load_data()
    row_of = {
        (str(d), str(c)): i for i, (d, c) in enumerate(zip(dates, codes))
    }
    y_by_date = {day["date"]: day["y_set"] for day in days}
    panel_days = sorted(d for d in y_by_date if WINDOW_START <= d <= WINDOW_END)

    stocks, stock_meta, masks = _load_stocks()
    with open(BOARD_MAP, encoding="utf-8") as f:
        board_doc = json.load(f)
    board_map: dict[str, dict] = board_doc.get("boards") or {}
    map_meta = board_doc.get("meta") or {}
    unmapped = board_doc.get("unmapped") or []
    boards_with_panel = set(codes.tolist())
    boards = {
        code: b for code, b in board_map.items()
        if code in boards_with_panel
    }
    if args.max_boards:
        boards = dict(sorted(boards.items())[: args.max_boards])

    records: list[dict] = []
    skipped: dict[str, int] = {
        "mapped_boards": len(board_map),
        "mapped_boards_with_panel_code": len(set(board_map) & boards_with_panel),
        "boards_considered": len(boards),
        "boards_few_constituents_in_cache": 0,
        "board_days_in_window": 0,
        "no_panel_row": 0,
        "few_constituents_with_history": 0,
        "dropped_missing_stat": 0,
    }
    for code in sorted(boards):
        b = boards[code]
        constituents = [c for c in b.get("codes") or [] if c in stocks]
        if len(constituents) < MIN_CONSTITUENTS:
            skipped["boards_few_constituents_in_cache"] += 1
            continue
        for date in panel_days:
            skipped["board_days_in_window"] += 1
            row = row_of.get((date, code))
            if row is None:
                skipped["no_panel_row"] += 1
                continue
            r5, burst, vratio, n_used = _board_day_stats(constituents, date, stocks)
            if n_used < MIN_CONSTITUENTS:
                skipped["few_constituents_with_history"] += 1
                continue
            if r5 is None or burst is None or vratio is None:
                skipped["dropped_missing_stat"] += 1
                continue
            records.append(
                {
                    "date": date,
                    "code": code,
                    "name": b.get("name") or "",
                    "y": row in y_by_date[date],
                    "pre_ret5": r5,
                    "pre_burst_frac": burst,
                    "pre_vol_ratio": vratio,
                    "n_constituents": n_used,
                }
            )

    by_board = _paired_by_board(records)
    summary = _summarize(by_board, records)
    y_days = sum(1 for r in records if r["y"])

    # 正常可交易池（§0.1）: 按日计数 + 末个有 T+1 的交易日快照
    pool = _tradable_pool(stocks)

    params = {
        "window_start": WINDOW_START,
        "window_end": WINDOW_END,
        "min_constituents": MIN_CONSTITUENTS,
        "min_prior_bars": MIN_PRIOR_BARS,
        "burst_threshold": BURST_THRESHOLD,
        "min_y_days": MIN_Y_DAYS,
        "min_non_y_days": MIN_NON_Y_DAYS,
        "n_folds": N_FOLDS,
        "y_label": "panel U5 cross-section top30 (K=30)",
        "mask_rule": "mask_dates rows dropped from each symbol series before stats",
        "pool_rule": f"non-ST, T+1 vol>0, {POOL_AMT_WINDOW}d mean raw amount >= {POOL_MIN_AMT_20D:.0f}",
    }
    result = {
        "meta": {
            "generated_at": t0.isoformat(timespec="seconds"),
            "script": "scripts/audit_v5_retest_stage0.py",
            "prereg": PREREG,
            "python": sys.version.split()[0],
            "stock_cache": str(STOCK_CACHE.relative_to(ROOT)),
            "board_mapping": str(BOARD_MAP.relative_to(ROOT)),
            "stock_meta": {
                "start": stock_meta.get("start"),
                "end": stock_meta.get("end"),
                "built_at": stock_meta.get("built_at"),
                "n_symbols": stock_meta.get("n_symbols"),
                "masked_codes": stock_meta.get("masked_codes"),
            },
            "mapping_meta": {
                "built_at": map_meta.get("built_at"),
                "target_boards": map_meta.get("target_boards"),
                "mapped_boards": map_meta.get("mapped_boards"),
                "unique_stocks": map_meta.get("unique_stocks"),
            },
            "elapsed_s": None,
        },
        "parameters": params,
        "coverage": {
            "n_boards_target": map_meta.get("target_boards"),
            "n_boards_mapped": len(board_map),
            "n_boards_region_excluded": len(unmapped),
            "n_boards_with_panel_code": len(set(board_map) & boards_with_panel),
            "n_boards_considered": len(boards),
            "n_boards_tested": len({b["code"] for b in by_board}),
            "n_boards_eligible": sum(1 for b in by_board if b["eligible"]),
            "panel_days_labeled": len(y_by_date),
            "panel_days_in_window": len(panel_days),
            "panel_days_first": panel_days[0] if panel_days else None,
            "panel_days_last": panel_days[-1] if panel_days else None,
            "effective_first_date": min((r["date"] for r in records), default=None),
            "effective_last_date": max((r["date"] for r in records), default=None),
            "n_board_days": len(records),
            "n_y_board_days": y_days,
            "n_non_y_board_days": len(records) - y_days,
            "y_share": _r(y_days / len(records)) if records else None,
            "n_constituents_min": min((r["n_constituents"] for r in records), default=None),
            "n_constituents_mean": _r(mean([r["n_constituents"] for r in records]))
            if records
            else None,
            "n_symbols": len(stocks),
            "n_symbols_with_bars": sum(1 for s in stocks.values() if s["dates"]),
            "n_masked_codes": len([c for c in masks if (masks.get(c) or {}).get("dates")]),
            "skips": skipped,
            "tradable_pool": pool,
        },
        "summary": summary,
        "by_board": by_board,
    }
    result["meta"]["elapsed_s"] = round((datetime.now() - t0).total_seconds(), 1)
    return result


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="GOT v5 重测 Stage 0 前提探针（新底座）")
    parser.add_argument("--json", default=str(DEFAULT_JSON))
    parser.add_argument("--max-boards", type=int, default=0, help="调试用: 限制板块数")
    args = parser.parse_args(argv)

    result = run(args)
    out = Path(args.json)
    if not out.is_absolute():
        out = ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2, allow_nan=False)

    cov = result["coverage"]
    sm = result["summary"]
    print(
        f"board-days={cov['n_board_days']} Y={cov['n_y_board_days']} "
        f"non-Y={cov['n_non_y_board_days']} boards_tested={cov['n_boards_tested']} "
        f"eligible={cov['n_boards_eligible']} window="
        f"{cov['effective_first_date']}..{cov['effective_last_date']}"
    )
    print(
        "delta: pre_ret5={:.4f} pre_burst_frac={:.4f} pre_vol_ratio={:.4f}".format(
            sm["delta_pre_ret5"] or 0.0,
            sm["delta_pre_burst_frac"] or 0.0,
            sm["delta_pre_vol_ratio"] or 0.0,
        )
    )
    for f in sm["folds"]:
        print(
            "fold{} {}..{} dates={} n_y={} n_non_y={} d_burst={} d_ret5={}".format(
                f["fold"],
                f["date_start"],
                f["date_end"],
                f["n_dates"],
                f["n_y"],
                f["n_non_y"],
                f["deltas"]["pre_burst_frac"],
                f["deltas"]["pre_ret5"],
            )
        )
    print(f"premise_supported={sm['premise_supported']} checks={sm['premise_checks']}")
    print(f"json -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
