#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 classic quantitative signals vs Y_high (offline, diagnostic).

References:
  - Kakushadze (2016) 101 Formulaic Alphas
  - CFA Institute, Current State of Quantitative Equity Investing (2018)
  - classic momentum / reversal / low-vol / breakout / MA-cross literature

仅评估：不做选择、不调参、不切生产。2026 是 diagnostic。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_full_sample_factor_panel import _load_data  # noqa: E402

TRAIN_START = "2024-07-17"
TRAIN_END = "2025-12-31"
OOS_START = "2026-01-05"
OOS_END = "2026-11-02"
K = 30
BOARD_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_classic_algos.json"

SIGNALS = (
    "mom_60_5", "mom_120_20", "rev_5", "rev_20",
    "lowvol_20", "lowvol_60", "ma_cross_20_60", "breakout_20",
    "rsi_14", "rsi_rev", "macd", "boll_z", "boll_rev",
    "atr_low", "clv_5", "alpha101_101", "alpha101_12", "alpha101_6",
    "vol_trend", "amt_trend", "amihud",
)


def _s(x) -> pd.Series:
    return pd.Series(np.asarray(x, dtype=float))


def compute_signals(entry: dict[str, Any]) -> dict[str, np.ndarray]:
    c = _s(entry["close"])
    h = _s(entry["high"])
    l = _s(entry["low"])
    o = _s(entry["open"])
    v = _s(entry["volume"])
    a = _s(entry.get("amount") or entry["volume"])
    r = c.pct_change()
    ma20 = c.rolling(20).mean()
    ma60 = c.rolling(60).mean()
    hh20 = h.rolling(20).max()
    tr = pd.concat([h - l, (h - c.shift(1)).abs(), (l - c.shift(1)).abs()], axis=1).max(axis=1)
    atr14 = tr.rolling(14).mean()
    d = c.diff()
    up = d.clip(lower=0).rolling(14).mean()
    dn = (-d.clip(upper=0)).rolling(14).mean()
    rsi = 100.0 * up / (up + dn)
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    out = {
        "mom_60_5": c.shift(5) / c.shift(60) - 1.0,
        "mom_120_20": c.shift(20) / c.shift(120) - 1.0,
        "rev_5": -(c / c.shift(5) - 1.0),
        "rev_20": -(c / c.shift(20) - 1.0),
        "lowvol_20": -r.rolling(20).std(),
        "lowvol_60": -r.rolling(60).std(),
        "ma_cross_20_60": ma20 / ma60 - 1.0,
        "breakout_20": c / hh20 - 1.0,
        "rsi_14": rsi / 100.0,
        "rsi_rev": -rsi / 100.0,
        "macd": macd / c,
        "boll_z": (c - ma20) / c.rolling(20).std(),
        "boll_rev": -(c - ma20) / c.rolling(20).std(),
        "atr_low": -atr14 / c,
        "clv_5": ((c - l) / (h - l)).rolling(5).mean(),
        "alpha101_101": (c - o) / (h - l + 0.001),
        "alpha101_12": np.sign(v.diff()) * (-c.diff()),
        "alpha101_6": -o.rolling(10).corr(v),
        "vol_trend": v.rolling(5).mean() / v.rolling(20).mean(),
        "amt_trend": a.rolling(5).mean() / a.rolling(20).mean(),
        "amihud": (r.abs() / a.where(a > 0)).rolling(20).mean(),
    }
    return {k: pd.to_numeric(v, errors="coerce").to_numpy(dtype=float) for k, v in out.items()}


def _eval_signal(score: np.ndarray, days: list[dict[str, Any]], codes: np.ndarray, U: np.ndarray) -> dict[str, Any]:
    ps: list[float] = []
    rnd: list[float] = []
    ics: list[float] = []
    for d in days:
        rows = np.asarray(d["rows"], dtype=int)
        ok = rows[np.isfinite(score[rows])]
        if len(ok) < K:
            continue
        top = sorted(ok.tolist(), key=lambda i: (-float(score[i]), str(codes[i])))[:K]
        y = set(int(v) for v in d["y_set"])
        ps.append(sum(1 for i in top if i in y) / float(K))
        rnd.append(K / float(len(ok)))
        uu = U[ok]
        ss = score[ok]
        m = np.isfinite(uu) & np.isfinite(ss)
        if m.sum() >= 50:
            ics.append(float(spearmanr(ss[m], uu[m]).correlation))
    return {
        "days": len(ps),
        "precision30": round(float(np.mean(ps)), 6) if ps else None,
        "random": round(float(np.mean(rnd)), 6) if rnd else None,
        "lift": round(float(np.mean(ps) / np.mean(rnd)), 4) if ps and rnd and np.mean(rnd) > 0 else None,
        "ic": round(float(np.nanmean(ics)), 6) if ics else None,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Classic quant signals vs Y_high (diagnostic)")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    dates, codes, ret, bench, U, x, regime, days = _load_data()
    payload = json.loads(BOARD_CACHE.read_text(encoding="utf-8"))
    rows_by_code: dict[str, list[int]] = defaultdict(list)
    for i, c in enumerate(codes.tolist()):
        rows_by_code[c].append(i)
    by_date: dict[str, int] = {}
    for i, d in enumerate(dates.tolist()):
        by_date[d] = i

    n = len(dates)
    raw = {k: np.full(n, np.nan) for k in SIGNALS}
    for pos, (code, entry) in enumerate(payload.items(), 1):
        sig = compute_signals(entry)
        dates_b = entry.get("dates") or []
        idx = {str(d): j for j, d in enumerate(dates_b)}
        for i in rows_by_code.get(code, []):
            j = idx.get(str(dates[i]))
            if j is None:
                continue
            for k in SIGNALS:
                arr = sig[k]
                if j < len(arr):
                    val = float(arr[j])
                    if np.isfinite(val):
                        raw[k][i] = val
        if pos % 100 == 0 or pos == len(payload):
            print(f"signals {pos}/{len(payload)}", flush=True)

    train_days = [d for d in days if TRAIN_START <= str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if OOS_START <= str(d["date"]) <= OOS_END]
    print(f"train_days={len(train_days)} oos_days={len(oos_days)}", flush=True)

    out: dict[str, Any] = {}
    for k in SIGNALS:
        out[k] = {
            "train": _eval_signal(raw[k], train_days, codes, U),
            "oos": _eval_signal(raw[k], oos_days, codes, U),
        }
        print(f"  {k:16s} oos={out[k]['oos']['precision30']} lift={out[k]['oos']['lift']} ic={out[k]['oos']['ic']}", flush=True)

    # references from prior frozen runs
    refs = {
        "ma60_oos": 0.166834,
        "equal71_oos": 0.158124,
        "gbdt_fixed_oos": 0.186935,
        "random_oos": 0.0849,
    }
    result = {
        "meta": {
            "status": "diagnostic_classic_signals",
            "n_signals": len(SIGNALS),
            "train": [TRAIN_START, TRAIN_END],
            "oos": [OOS_START, OOS_END],
            "note": "no selection; 2026 diagnostic only; multiple comparisons apply",
        },
        "signals": out,
        "references": refs,
    }
    Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"written {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
