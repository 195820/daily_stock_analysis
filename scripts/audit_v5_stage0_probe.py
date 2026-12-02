#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v5 Stage 0 探针: 个股先动、板块后成（描述性, 无停止门禁, 零 LLM/零网络）。

预注册: `docs/got/plans/GOT_V5_ENGINE_PREREGISTRATION_20261202.md` §1
上游设计: `got_v5.md` §4/§6

口径（冻结, 见预注册 §1）:
- 样本: 面板板块-日, 日期 ∈ [2026-06-01, 2026-11-05], 板块 `usable` 映射成分股 ∩
  `stock_ohlcv_cache_strict_raw.json` ≥ 5 只, 且该日成分股有 ≥25 根前序个股日线。
- Y: 面板当日 U5 截面 Top30（`_load_data()` 的 `day['y_set']`, 元素为全局行号）。
- 成分股统计（每板块-日, 均值/占比 over 可用成分股）:
    pre_ret5       = qfq_close[j-1] / qfq_close[j-6] - 1
    pre_burst_frac = 任一 qfq 日收益 ≥ 4% 在 j-5..j-1 的占比
    pre_vol_ratio  = mean(vol[j-5..j-1]) / mean(vol[j-25..j-6])
  其中 j 为该板块日在该股自身日期序列中的下标。
- 配对检验: 同一板块内 Y 日 vs 非 Y 日（各需 ≥5 日）, Δ = mean(Y) − mean(non-Y);
  汇总为板块 Δ 的均值、Δ>0 板块占比; 按板块-日时间序列 4 等分 fold 统计各 fold Δ。
- premise_supported: Δ(pre_ret5) > 0 且 Δ(pre_burst_frac) ≥ 0.05 且
  4 fold 中 ≥3 个 Δ(pre_burst_frac) > 0。

复用（禁止第二套解析）:
- `scripts/audit_node2_full_sample_factor_panel._load_data`（面板日期/代码/Y 标签）
- `scripts/audit_node2_board_stock_dilution.{load_stock_data, load_em_boards,
  load_aliases, mapping_coverage}`（TDX→EM 成分映射）

用法:
python scripts/audit_v5_stage0_probe.py
python scripts/audit_v5_stage0_probe.py --json data/_replay/v5_stage0_probe.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import audit_node2_board_stock_dilution as l2  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import _load_data  # noqa: E402

PREREG = "docs/got/plans/GOT_V5_ENGINE_PREREGISTRATION_20261202.md"
STRICT_RAW = ROOT / "data" / "_replay" / "stock_ohlcv_cache_strict_raw.json"
BOARD_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
DEFAULT_JSON = ROOT / "data" / "_replay" / "v5_stage0_probe.json"

WINDOW_START = "2026-06-01"
WINDOW_END = "2026-11-05"
MIN_CONSTITUENTS = 5
MIN_PRIOR_BARS = 25
BURST_THRESHOLD = 0.04
MIN_Y_DAYS = 5
MIN_NON_Y_DAYS = 5
N_FOLDS = 4
MIN_FOLD_ROWS = 10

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


def _load_stocks() -> tuple[dict[str, dict], dict[str, Any]]:
    """strict_raw 个股缓存 → {code: {name, dates, idx, qfq, vol}}。"""
    l2.STOCK_CACHE = STRICT_RAW
    raw_data, meta = l2.load_stock_data()
    stocks: dict[str, dict] = {}
    for code, entry in raw_data.items():
        ds = entry["dates"]
        qfq_map = entry["qfq"]
        raw_map = entry["raw"]
        stocks[code] = {
            "name": entry["name"],
            "dates": ds,
            "idx": {d: i for i, d in enumerate(ds)},
            "qfq": [qfq_map.get(d) for d in ds],
            "vol": [(raw_map.get(d) or (None,) * 5)[4] for d in ds],
        }
    return stocks, meta


def _board_day_stats(
    constituents: list[str],
    date: str,
    stocks: dict[str, dict],
) -> tuple[Optional[float], Optional[float], Optional[float], int]:
    """单板块-日的成分股统计; 无有效成分股的统计返回 None。"""
    ret5: list[float] = []
    burst: list[float] = []
    vratio: list[float] = []
    n_used = 0
    for code in constituents:
        s = stocks.get(code)
        if s is None:
            continue
        j = s["idx"].get(date)
        if j is None or j < MIN_PRIOR_BARS:
            continue
        n_used += 1
        qfq = s["qfq"]
        vol = s["vol"]
        a, b = qfq[j - 1], qfq[j - 6]
        if a and b and a > 0:
            ret5.append(a / b - 1.0)
        hit = False
        for k in range(j - 5, j):
            p, q = qfq[k - 1], qfq[k]
            if p and q and q / p - 1.0 >= BURST_THRESHOLD:
                hit = True
                break
        burst.append(1.0 if hit else 0.0)
        short = vol[j - 5:j]
        base = vol[j - 25:j - 5]
        if (
            len(short) == 5
            and len(base) == 20
            and all(v is not None and v > 0 for v in short + base)
        ):
            base_mean = sum(base) / 20.0
            if base_mean > 0:
                vratio.append((sum(short) / 5.0) / base_mean)
    return (
        mean(ret5) if ret5 else None,
        mean(burst) if burst else None,
        mean(vratio) if vratio else None,
        n_used,
    )


def _paired_by_board(records: list[dict]) -> list[dict]:
    """同板块内 Y vs 非 Y 配对; 各需 ≥MIN_Y_DAYS / ≥MIN_NON_Y_DAYS 日。"""
    by_board: dict[str, list[dict]] = {}
    for rec in records:
        by_board.setdefault(rec["code"], []).append(rec)
    out: list[dict] = []
    for code in sorted(by_board):
        rows = by_board[code]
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
                "y": _r(mean(yv)) if yv else None,
                "non_y": _r(mean(nv)) if nv else None,
            }
            if item["eligible"] and yv and nv:
                item["deltas"][stat] = _r(mean(yv) - mean(nv))
            else:
                item["deltas"][stat] = None
        out.append(item)
    return out


def _folds(records: list[dict]) -> list[dict]:
    """板块-日按日期排序 4 等分; 每 fold 算 Y 均值 − 非 Y 均值。"""
    rows = sorted(records, key=lambda r: (r["date"], r["code"]))
    n = len(rows)
    out: list[dict] = []
    for k in range(N_FOLDS):
        chunk = rows[k * n // N_FOLDS:(k + 1) * n // N_FOLDS]
        ys = [r for r in chunk if r["y"]]
        ns = [r for r in chunk if not r["y"]]
        valid = len(ys) >= MIN_FOLD_ROWS and len(ns) >= MIN_FOLD_ROWS
        item: dict[str, Any] = {
            "fold": k + 1,
            "date_start": chunk[0]["date"] if chunk else None,
            "date_end": chunk[-1]["date"] if chunk else None,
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
            item["y_means"][stat] = _r(mean(yv)) if yv else None
            item["non_y_means"][stat] = _r(mean(nv)) if nv else None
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
        pooled["y_means"][stat] = _r(mean(yv)) if yv else None
        pooled["non_y_means"][stat] = _r(mean(nv)) if nv else None
        pooled["deltas"][stat] = (
            _r(mean(yv) - mean(nv)) if yv and nv else None
        )
    summary["pooled"] = pooled
    folds = _folds(records)
    summary["folds"] = folds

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
        and burst_pos_folds >= 3
    )
    summary["premise_checks"] = {
        "pre_ret5_gt_0": bool(d_ret is not None and d_ret > 0),
        "burst_delta_ge_0.05": bool(d_burst is not None and d_burst >= 0.05),
        "burst_positive_folds": burst_pos_folds,
        "n_valid_folds": n_valid_folds,
        "rule": "d_ret5>0 and d_burst>=0.05 and >=3 of 4 folds d_burst>0",
    }
    summary["premise_supported"] = supported
    return summary


def run(args: argparse.Namespace) -> dict:
    t0 = datetime.now()
    dates, codes, _ret, _b, _U, _x, _regime, days = _load_data()
    row_of = {
        (str(d), str(c)): i for i, (d, c) in enumerate(zip(dates, codes))
    }
    y_by_date = {day["date"]: day["y_set"] for day in days}
    panel_days = sorted(d for d in y_by_date if WINDOW_START <= d <= WINDOW_END)

    stocks, stock_meta = _load_stocks()
    board_payload = l2._load_json(BOARD_CACHE)
    em = l2.load_em_boards()
    aliases = l2.load_aliases()
    mapping = l2.mapping_coverage(
        board_payload,
        {code: {} for code in stocks},
        em,
        aliases,
        stock_meta.get("start"),
        stock_meta.get("end"),
    )
    usable: dict[str, dict] = {
        b["code"]: b for b in mapping["boards"] if b["usable"]
    }

    records: list[dict] = []
    skipped: dict[str, int] = {
        "usable_boards": len(usable),
        "board_days_in_window": 0,
        "no_panel_row": 0,
        "few_constituents_in_cache": 0,
        "no_constituent_with_history": 0,
        "dropped_missing_stat": 0,
    }
    for code in sorted(usable):
        b = usable[code]
        constituents = [c for c in b["codes"] if c in stocks]
        n_cons = len(constituents)
        if n_cons < MIN_CONSTITUENTS:
            skipped["few_constituents_in_cache"] += 1
            continue
        for date in panel_days:
            skipped["board_days_in_window"] += 1
            row = row_of.get((date, code))
            if row is None:
                skipped["no_panel_row"] += 1
                continue
            r5, burst, vratio, n_used = _board_day_stats(constituents, date, stocks)
            if n_used == 0:
                skipped["no_constituent_with_history"] += 1
                continue
            if r5 is None or burst is None or vratio is None:
                skipped["dropped_missing_stat"] += 1
                continue
            records.append(
                {
                    "date": date,
                    "code": code,
                    "name": b["name"],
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

    params = {
        "window_start": WINDOW_START,
        "window_end": WINDOW_END,
        "min_constituents": MIN_CONSTITUENTS,
        "min_prior_bars": MIN_PRIOR_BARS,
        "burst_threshold": BURST_THRESHOLD,
        "min_y_days": MIN_Y_DAYS,
        "min_non_y_days": MIN_NON_Y_DAYS,
        "n_folds": N_FOLDS,
        "min_fold_rows": MIN_FOLD_ROWS,
        "y_label": "panel U5 cross-section top30 (K=30)",
    }
    result = {
        "meta": {
            "generated_at": t0.isoformat(timespec="seconds"),
            "script": "scripts/audit_v5_stage0_probe.py",
            "prereg": PREREG,
            "python": sys.version.split()[0],
            "stock_cache": str(STRICT_RAW.relative_to(ROOT)),
            "board_cache": str(BOARD_CACHE.relative_to(ROOT)),
            "stock_meta": {
                "start": stock_meta.get("start"),
                "end": stock_meta.get("end"),
                "built_at": stock_meta.get("built_at"),
            },
            "elapsed_s": None,
        },
        "parameters": params,
        "coverage": {
            "panel_days_in_window": len(panel_days),
            "panel_days_first": panel_days[0] if panel_days else None,
            "panel_days_last": panel_days[-1] if panel_days else None,
            "panel_days_labeled": len(y_by_date),
            "n_boards_usable": len(usable),
            "n_boards_tested": len({b["code"] for b in by_board}),
            "n_boards_eligible": sum(1 for b in by_board if b["eligible"]),
            "n_board_days": len(records),
            "n_board_days_first": min((r["date"] for r in records), default=None),
            "n_board_days_last": max((r["date"] for r in records), default=None),
            "n_y_board_days": y_days,
            "n_non_y_board_days": len(records) - y_days,
            "n_constituents_min": min((r["n_constituents"] for r in records), default=None),
            "n_constituents_mean": _r(
                mean([r["n_constituents"] for r in records])
            )
            if records
            else None,
            "skips": skipped,
        },
        "summary": summary,
        "by_board": by_board,
    }
    result["meta"]["elapsed_s"] = round(
        (datetime.now() - t0).total_seconds(), 1
    )
    return result


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="GOT v5 Stage 0 前提探针")
    parser.add_argument("--json", default=str(DEFAULT_JSON))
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
        f"eligible={cov['n_boards_eligible']}"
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
            "fold{} {}..{} valid={} n_y={} n_non_y={} d_burst={} d_ret5={}".format(
                f["fold"],
                f["date_start"],
                f["date_end"],
                f["valid"],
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
