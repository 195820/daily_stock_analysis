#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""0% gap cap 的真实开盘价 + 滑点复测(只读离线)。

口径:
- 信号: 基线 ret3 4-6% + 近5日无单日>=4%; 信号在 T 收盘确认。
- 0% cap: 板块 T+1 open <= T close; 1.5% cap: <=1.5%; no-cap: 全部。
- 真实成交: 对 strict TDX→EM 映射的成分股, 用个股 T+1 **raw open** 复权后作为入场价,
  T+5 qfq close 作为出场价; 入场/出场各扣 SLIP_BPS 滑点, 再扣 FEE(双边费用)。
- 组合: 每个 board-day 的 covered constituents 等权; 不做板块指数假装可交易。
- 样本: stock_ohlcv_cache 覆盖的 2026-06-01~2026-11-05, 不是完整 OOS; 正文标明。

用法:
python scripts/audit_node2_gap_cap_real_fill.py \
  --json data/_replay/node2_gap_cap_real_fill.json
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean, median
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

import scripts.audit_node2_board_stock_dilution as l2  # noqa: E402
import scripts.audit_node2_sector_entry_proxy as proxy  # noqa: E402
from src.got.backtest_discipline import block_bootstrap_stats  # noqa: E402

SLIP_BPS: tuple[int, ...] = (0, 10, 20, 30)
FEE = 0.001  # 双边费用 10bp; 滑点另计
CAPS: tuple[tuple[float, str], ...] = (
    (0.0, "0%"),
    (0.015, "1.5%"),
    (1.0, "no-cap"),
)


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    return f"{v:.2f}" if isinstance(v, float) else str(v)


def _stock_fill(
    stock: dict,
    code: str,
    entry_date: str,
    exit_date: str,
    is_st: bool,
    slip: float,
) -> tuple[str, Optional[dict]]:
    raw_e = stock["raw"].get(entry_date)
    raw_x = stock["raw"].get(exit_date)
    qfq_e = stock["qfq"].get(entry_date)
    qfq_x = stock["qfq"].get(exit_date)
    if raw_e is None or raw_x is None or qfq_e is None or qfq_x is None:
        return "missing_price", None
    o, h, l, c, vol = raw_e
    if not o or not c or vol is None or vol <= 0:
        return "entry_suspended", None
    if l2._one_word(stock, entry_date, code, is_st, "up"):
        return "entry_limit_up", None
    if l2._one_word(stock, exit_date, code, is_st, "down"):
        return "exit_limit_down", None
    adj = qfq_e / c
    entry_fill = o * adj * (1.0 + slip)
    exit_fill = qfq_x * (1.0 - slip)
    if entry_fill <= 0:
        return "bad_price", None
    gross = exit_fill / entry_fill - 1.0
    net = gross - FEE
    dates = stock["dates"]
    try:
        i0 = dates.index(entry_date)
        i1 = dates.index(exit_date)
    except ValueError:
        return "missing_price", None
    burst = False
    for k in range(i0 + 1, i1 + 1):
        a = stock["qfq"].get(dates[k - 1])
        b = stock["qfq"].get(dates[k])
        if a and b and b / a - 1.0 >= 0.04:
            burst = True
            break
    return "ok", {"net": net, "gross": gross, "burst": burst}


def _cohort_dd(recs: list[dict]) -> Optional[dict]:
    if not recs:
        return None
    by_date: dict[str, list[float]] = defaultdict(list)
    for r in recs:
        by_date[r["row"]["date"]].append(r["net"])
    cum = 1.0
    peak = 1.0
    max_dd = 0.0
    for d in sorted(by_date):
        pr = mean(by_date[d])
        cum *= 1.0 + pr
        peak = max(peak, cum)
        max_dd = min(max_dd, cum / peak - 1.0)
    return {
        "n_days": len(by_date),
        "cum_return_pct": round((cum - 1.0) * 100.0, 2),
        "max_dd_pct": round(max_dd * 100.0, 2),
    }


def _matched_p(pool: list[dict], actual: list[dict]) -> dict:
    """同一天随机抽同样笔数; 单边 p(实际均值>=随机均值)。"""
    if not actual:
        return {"n": 0, "actual_pct": None, "random_pct": None, "p5": None, "p95": None, "p": None}
    actual_mean = mean(r["net"] for r in actual)
    pool_by_date: dict[str, list[float]] = defaultdict(list)
    for r in pool:
        pool_by_date[r["row"]["date"]].append(r["net"])
    k_by_date = Counter(r["row"]["date"] for r in actual)
    rng = random.Random(42)
    means = []
    for _ in range(1000):
        sample = []
        for d, k in k_by_date.items():
            sample.extend(rng.sample(pool_by_date[d], k))
        if sample:
            means.append(mean(sample))
    if not means:
        return {"n": len(actual), "actual_pct": None, "random_pct": None, "p5": None, "p95": None, "p": None}
    arr = np.asarray(means, dtype=float)
    p = (1 + int(np.sum(arr >= actual_mean))) / (len(arr) + 1)
    return {
        "n": len(actual),
        "actual_pct": round(actual_mean * 100.0, 2),
        "random_pct": round(float(arr.mean()) * 100.0, 2),
        "p5": round(float(np.percentile(arr, 5)) * 100.0, 2),
        "p95": round(float(np.percentile(arr, 95)) * 100.0, 2),
        "p": round(p, 4),
    }


def _metrics(recs: list[dict], slip: float) -> dict:
    if not recs:
        return {
            "n_board_days": 0,
            "n_days": 0,
            "n_stocks": 0,
            "avg_stocks": None,
            "basket_net_pct": None,
            "basket_gross_pct": None,
            "board_net_same_cost_pct": None,
            "basket_abs8_pct": None,
            "basket_quiet8_pct": None,
            "board_abs8_pct": None,
            "board_quiet8_pct": None,
            "ex905_pct": None,
            "ex985_pct": None,
            "board_ex905_pct": None,
            "board_ex985_pct": None,
            "cohort": None,
            "p_gt0": None,
        }
    vals_by_date: dict[str, list[float]] = defaultdict(list)
    for r in recs:
        vals_by_date[r["row"]["date"]].append(r["net"])
    bs = block_bootstrap_stats(vals_by_date, block_len=5, n_bootstrap=1000)
    ex905 = [
        r["net"] - r["row"]["fwd905"]
        for r in recs
        if r["row"].get("fwd905") is not None
    ]
    ex985 = [
        r["net"] - r["row"]["fwd985"]
        for r in recs
        if r["row"].get("fwd985") is not None
    ]
    board_net = [r["row"]["gross"] - FEE - 2.0 * slip for r in recs]
    board_ex905 = [
        r["row"]["gross"] - FEE - 2.0 * slip - r["row"]["fwd905"]
        for r in recs
        if r["row"].get("fwd905") is not None
    ]
    board_ex985 = [
        r["row"]["gross"] - FEE - 2.0 * slip - r["row"]["fwd985"]
        for r in recs
        if r["row"].get("fwd985") is not None
    ]
    n_stocks = sum(r["n_stocks"] for r in recs)
    return {
        "n_board_days": len(recs),
        "n_days": len(vals_by_date),
        "n_stocks": n_stocks,
        "avg_stocks": round(n_stocks / len(recs), 2) if recs else None,
        "basket_net_pct": round(mean(r["net"] for r in recs) * 100.0, 2),
        "basket_gross_pct": round(mean(r["gross"] for r in recs) * 100.0, 2),
        "board_net_same_cost_pct": round(mean(board_net) * 100.0, 2),
        "basket_abs8_pct": round(mean(r["abs8"] for r in recs) * 100.0, 2),
        "basket_quiet8_pct": round(mean(r["quiet8"] for r in recs) * 100.0, 2),
        "board_abs8_pct": round(
            mean(1.0 if r["row"]["abs8"] else 0.0 for r in recs) * 100.0, 2
        ),
        "board_quiet8_pct": round(
            mean(1.0 if r["row"]["quiet8"] else 0.0 for r in recs) * 100.0, 2
        ),
        "ex905_pct": round(mean(ex905) * 100.0, 2) if ex905 else None,
        "ex985_pct": round(mean(ex985) * 100.0, 2) if ex985 else None,
        "board_ex905_pct": round(mean(board_ex905) * 100.0, 2) if board_ex905 else None,
        "board_ex985_pct": round(mean(board_ex985) * 100.0, 2) if board_ex985 else None,
        "cohort": _cohort_dd(recs),
        "p_gt0": bs["p_gt0"],
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="0% gap cap real-fill + slippage retest")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_gap_cap_real_fill.json"))
    parser.add_argument("--stock-cache", default=str(l2.STOCK_CACHE))
    args = parser.parse_args(argv)
    l2.STOCK_CACHE = Path(args.stock_cache)

    payload = proxy._load_json(proxy.BOARD_CACHE)
    proxy.PAYLOAD = payload
    bench = proxy._load_bench()
    rows = proxy.build_rows(payload, bench)
    base = [r for r in rows if r["features"]["ret3_4_6"] and r["features"]["no_burst4_5"]]

    stock_payload = l2._load_json(l2.STOCK_CACHE)
    stock_symbols = stock_payload.get("symbols") or {}
    stock_meta = stock_payload.get("meta") or {}
    stock_data, _ = l2.load_stock_data()
    em = l2.load_em_boards()
    aliases = l2.load_aliases()
    mapping = l2.mapping_coverage(
        payload,
        stock_symbols,
        em,
        aliases,
        stock_meta.get("start"),
        stock_meta.get("end"),
    )
    mapping_by_code = {
        b["code"]: b for b in mapping["boards"] if b.get("usable") and b.get("codes")
    }

    start = stock_meta.get("start")
    end = stock_meta.get("end")
    window_rows = [
        r for r in base
        if (not start or r["date"] >= start) and (not end or r["date"] <= end)
    ]
    print(
        f"rows={len(rows)} base={len(base)} window={len(window_rows)} "
        f"strict_boards={len(mapping_by_code)} stock_start={start} stock_end={end}"
    )

    recs_by_slip: dict[int, list[dict]] = {}
    status_by_slip: dict[int, dict] = {}
    for bps in SLIP_BPS:
        slip = bps / 10000.0
        recs = []
        status = Counter()
        for r in window_rows:
            m = mapping_by_code.get(r["code"])
            if m is None:
                continue
            rets = []
            gross = []
            quiet = []
            for sc in m["codes"]:
                stock = stock_data.get(sc)
                if stock is None:
                    status["no_stock_cache"] += 1
                    continue
                st = "ST" in (m.get("names") or {}).get(sc, "").upper()
                st_code, res = _stock_fill(
                    stock, sc, r["entry_date"], r["exit_date"], st, slip
                )
                status[st_code] += 1
                if res is None:
                    continue
                rets.append(res["net"])
                gross.append(res["gross"])
                quiet.append(res["gross"] >= 0.08 and not res["burst"])
            if not rets:
                status["board_day_no_basket"] += 1
                continue
            recs.append(
                {
                    "row": r,
                    "net": mean(rets),
                    "gross": mean(gross),
                    "abs8": mean(1.0 if x >= 0.08 else 0.0 for x in gross),
                    "quiet8": mean(1.0 if x else 0.0 for x in quiet),
                    "n_stocks": len(rets),
                }
            )
        recs_by_slip[bps] = recs
        status_by_slip[bps] = dict(status)
        print(f"slip={bps}bp board-days_with_basket={len(recs)} status={dict(status)}")

    results = []
    for bps in SLIP_BPS:
        slip = bps / 10000.0
        for cap, label in CAPS:
            recs = [r for r in recs_by_slip[bps] if r["row"]["gap"] <= cap]
            results.append(
                {
                    "slip_bps": bps,
                    "cap": label,
                    "cap_value": cap,
                    "metrics": _metrics(recs, slip),
                    "matched": _matched_p(recs_by_slip[bps], recs),
                }
            )

    print("\n=== 0% cap real-fill: slippage sensitivity (stock T+1 open + slippage) ===")
    print(
        f"{'slip':6s} {'boards':>6s} {'days':>5s} {'stocks':>7s} {'avg_stk':>7s} "
        f"{'basket_net%':>11s} {'board_net%':>10s} {'b_abs8%':>8s} {'b_q8%':>7s} "
        f"{'board_abs8%':>11s} {'ex905':>7s} {'ex985':>7s} {'cohort_DD%':>10s} {'p':>7s}"
    )
    for x in results:
        if x["cap"] != "0%":
            continue
        m = x["metrics"]
        d = m.get("cohort") or {}
        print(
            f"{x['slip_bps']:6d} {m['n_board_days']:6d} {m['n_days']:5d} "
            f"{m['n_stocks']:7d} {_fmt(m['avg_stocks']):>7s} "
            f"{_fmt(m['basket_net_pct']):>11s} {_fmt(m['board_net_same_cost_pct']):>10s} "
            f"{_fmt(m['basket_abs8_pct']):>8s} {_fmt(m['basket_quiet8_pct']):>7s} "
            f"{_fmt(m['board_abs8_pct']):>11s} {_fmt(m['ex905_pct']):>7s} "
            f"{_fmt(m['ex985_pct']):>7s} {_fmt(d.get('max_dd_pct')):>10s} "
            f"{_fmt(m['p_gt0']):>7s}"
        )

    print("\n=== Cap comparison @ 20bp slippage ===")
    print(
        f"{'cap':8s} {'boards':>6s} {'basket_net%':>11s} {'board_net%':>10s} "
        f"{'b_abs8%':>8s} {'b_q8%':>7s} {'ex905':>7s} {'ex985':>7s} {'cohort_DD%':>10s} {'p':>7s}"
    )
    for x in results:
        if x["slip_bps"] != 20:
            continue
        m = x["metrics"]
        d = m.get("cohort") or {}
        print(
            f"{x['cap']:8s} {m['n_board_days']:6d} {_fmt(m['basket_net_pct']):>11s} "
            f"{_fmt(m['board_net_same_cost_pct']):>10s} {_fmt(m['basket_abs8_pct']):>8s} "
            f"{_fmt(m['basket_quiet8_pct']):>7s} {_fmt(m['ex905_pct']):>7s} "
            f"{_fmt(m['ex985_pct']):>7s} {_fmt(d.get('max_dd_pct')):>10s} "
            f"{_fmt(m['p_gt0']):>7s}"
        )

    print("\n=== 0% cap matched exposure (same-count per date, seed=42, 1000 perms) ===")
    print(
        f"{'slip':6s} {'n':>6s} {'actual%':>8s} {'random%':>8s} "
        f"{'p5':>7s} {'p95':>7s} {'p':>7s}"
    )
    for x in results:
        if x["cap"] != "0%":
            continue
        m = x.get("matched") or {}
        print(
            f"{x['slip_bps']:6d} {m.get('n', 0):6d} {_fmt(m.get('actual_pct')):>8s} "
            f"{_fmt(m.get('random_pct')):>8s} {_fmt(m.get('p5')):>7s} "
            f"{_fmt(m.get('p95')):>7s} {_fmt(m.get('p')):>7s}"
        )

    print("\n=== Cap matched @20bp ===")
    print(
        f"{'cap':8s} {'n':>6s} {'actual%':>8s} {'random%':>8s} "
        f"{'p5':>7s} {'p95':>7s} {'p':>7s}"
    )
    for x in results:
        if x["slip_bps"] != 20:
            continue
        m = x.get("matched") or {}
        print(
            f"{x['cap']:8s} {m.get('n', 0):6d} {_fmt(m.get('actual_pct')):>8s} "
            f"{_fmt(m.get('random_pct')):>8s} {_fmt(m.get('p5')):>7s} "
            f"{_fmt(m.get('p95')):>7s} {_fmt(m.get('p')):>7s}"
        )

    out = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "board_cache": str(proxy.BOARD_CACHE),
            "stock_cache": str(l2.STOCK_CACHE),
            "stock_window": {"start": start, "end": end},
            "baseline": "ret3 4-6% + no_burst4_5",
            "fee": FEE,
            "slip_bps": list(SLIP_BPS),
            "caps": [x[1] for x in CAPS],
            "mapping": mapping["summary"],
            "strict_boards": len(mapping_by_code),
            "window_base_signals": len(window_rows),
        },
        "status_by_slip": status_by_slip,
        "results": results,
    }
    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\njson -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
