#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Node 2 Proxy 板块入场信号消融(只读离线,不写生产)。

定位: 这是对新实盘信号的 **proxy 研究**, 不是 quiet8 标签的替代, 也不改生产阈值。
预注册式固定顺序:
  收益带(ret3 4-6%) → 近5日无单日>=4% → ≥4/5 阳线 → 量比[1.2,2.0]
  → 相对000905超额>=3pp → 宽度>=0.6

执行口径:
- 信号在 T 收盘确认; T+1 open 买入; T+5 close 卖出。
- T+1 高开 >1.5% 放弃; 费用+滑点合计 COST=0.20%(双边)。
- 目标: 净收益、abs8/quiet8 命中、相对 000905/000985 的 forward 超额、日频等权组合最大回撤。
- 统计: block bootstrap(block=5) + BH-FDR; 不做样本内挑组合。

用法:
python scripts/audit_node2_sector_entry_proxy.py --json data/_replay/node2_sector_entry_proxy.json
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean, median
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from src.got.backtest_discipline import bh_fdr, block_bootstrap_stats  # noqa: E402

BOARD_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
INDEX_CACHE = ROOT / "data" / "_replay" / "index_ohlcv_cache.json"

BURST_THRESHOLD = 0.04
QUIET_THRESHOLD = 0.08
FORWARD_DAYS = 5
GAP_CAP = 0.015
COST = 0.002
TRAIN_END = "2025-12-31"
OOS_START = "2026-01-01"
MIN_SAMPLE = 200
MIN_DAYS = 100


def _load_json(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _load_bench() -> dict[str, dict]:
    raw = _load_json(INDEX_CACHE)
    out: dict[str, dict] = {}
    for key, rows in raw.items():
        close = {r["date"]: r["close"] for r in rows if r.get("close") is not None}
        open_ = {r["date"]: r["open"] for r in rows if r.get("open") is not None}
        dates = sorted(close)
        out[key] = {
            "close": close,
            "open": open_,
            "dates": dates,
            "idx": {d: i for i, d in enumerate(dates)},
        }
    return out


def _bench_past_n(bench: dict, key: str, iso: str, n: int) -> Optional[float]:
    b = bench.get(key)
    if not b:
        return None
    i = b["idx"].get(iso)
    if i is None or i < n:
        return None
    a = b["close"].get(b["dates"][i - n])
    z = b["close"].get(iso)
    if not a or z is None:
        return None
    return z / a - 1.0


def _bench_past5(bench: dict, key: str, iso: str) -> Optional[float]:
    return _bench_past_n(bench, key, iso, 5)


def _bench_fwd(bench: dict, key: str, entry_date: str, exit_date: str) -> Optional[float]:
    b = bench.get(key)
    if not b:
        return None
    o = b["open"].get(entry_date)
    c = b["close"].get(exit_date)
    if not o or c is None:
        return None
    return c / o - 1.0


def _features(entry: dict, j: int, iso: str, bench: dict) -> Optional[dict]:
    closes = entry["close"]
    opens = entry["open"]
    lows = entry["low"]
    amounts = entry["amount"]
    ups = entry["up_count"]
    downs = entry["down_count"]
    if j < 13:
        return None
    ret3 = closes[j] / closes[j - 3] - 1.0
    ret5 = closes[j] / closes[j - 5] - 1.0
    ret10 = closes[j] / closes[j - 10] - 1.0
    no_burst = True
    for k in range(j - 4, j + 1):
        a, b = closes[k - 1], closes[k]
        if a and b and b / a - 1.0 >= BURST_THRESHOLD:
            no_burst = False
            break
    up4of5 = sum(1 for k in range(j - 4, j + 1) if opens[k] is not None and closes[k] > opens[k]) >= 4
    lows_up = all(
        lows[k] is not None and lows[k - 1] is not None and lows[k] > lows[k - 1]
        for k in range(j - 3, j + 1)
    )
    a3 = amounts[j - 2:j + 1]
    a10 = amounts[j - 12:j - 2]
    vol_ratio = None
    if len(a3) == 3 and len(a10) == 10 and all(x and x > 0 for x in a3) and all(x and x > 0 for x in a10):
        vol_ratio = (sum(a3) / 3.0) / (sum(a10) / 10.0)
    denom = (ups[j] or 0) + (downs[j] or 0)
    breadth = (ups[j] or 0) / denom if denom > 0 else None
    b905 = _bench_past5(bench, "000905.SH", iso)
    b985 = _bench_past5(bench, "000985.SH", iso)
    b905_3 = _bench_past_n(bench, "000905.SH", iso, 3)
    b905_10 = _bench_past_n(bench, "000905.SH", iso, 10)
    return {
        "ret3": ret3,
        "ret5": ret5,
        "no_burst4_5": no_burst,
        "up4of5": up4of5,
        "lows_up": lows_up,
        "vol_ratio": vol_ratio,
        "vol_ratio_12_20": vol_ratio is not None and 1.2 <= vol_ratio <= 2.0,
        "breadth": breadth,
        "breadth_60": breadth is not None and breadth >= 0.6,
        "rs5_905_3pp": b905 is not None and (ret5 - b905) >= 0.03,
        "rs5_905_5pp": b905 is not None and (ret5 - b905) >= 0.05,
        "rs5_985_3pp": b985 is not None and (ret5 - b985) >= 0.03,
        "rs3_905_3pp": b905_3 is not None and (ret3 - b905_3) >= 0.03,
        "rs10_905_3pp": b905_10 is not None and (ret10 - b905_10) >= 0.03,
        "ret3_4_6": 0.04 <= ret3 <= 0.06,
        "ret5_5_75": 0.05 <= ret5 <= 0.075,
    }


def _forward(entry: dict, j: int, iso: str, bench: dict) -> Optional[dict]:
    closes = entry["close"]
    opens = entry["open"]
    if j + FORWARD_DAYS >= len(closes):
        return None
    entry_date = entry["dates"][j + 1]
    exit_date = entry["dates"][j + FORWARD_DAYS]
    entry_px = opens[j + 1]
    exit_px = closes[j + FORWARD_DAYS]
    if not entry_px or entry_px <= 0 or exit_px is None:
        return None
    gap = entry_px / closes[j] - 1.0
    gross = exit_px / entry_px - 1.0
    net = gross - COST
    burst = any(
        closes[k - 1] and closes[k] and closes[k] / closes[k - 1] - 1.0 >= BURST_THRESHOLD
        for k in range(j + 1, j + FORWARD_DAYS + 1)
    )
    return {
        "entry_date": entry_date,
        "exit_date": exit_date,
        "gap": gap,
        "gross": gross,
        "net": net,
        "abs8": gross >= QUIET_THRESHOLD,
        "quiet8": gross >= QUIET_THRESHOLD and not burst,
        "fwd905": _bench_fwd(bench, "000905.SH", entry_date, exit_date),
        "fwd985": _bench_fwd(bench, "000985.SH", entry_date, exit_date),
    }


def build_rows(payload: dict, bench: dict) -> list[dict]:
    rows: list[dict] = []
    for code, entry in payload.items():
        dates = entry.get("dates") or []
        for j, iso in enumerate(dates):
            feat = _features(entry, j, iso, bench)
            if feat is None:
                continue
            fwd = _forward(entry, j, iso, bench)
            if fwd is None:
                continue
            rows.append({"code": code, "date": iso, "j": j, "features": feat, **fwd})
    return rows


def _max_dd(payload: dict, traded: list[dict]) -> Optional[dict]:
    """日频等权、5日持有的 proxy 组合；仅用已成交信号。"""
    if not traded:
        return None
    signals: dict[str, set[str]] = defaultdict(set)
    for r in traded:
        signals[r["date"]].add(r["code"])
    idx = {c: {d: i for i, d in enumerate(v.get("dates") or [])} for c, v in payload.items()}
    cal = sorted({d for v in payload.values() for d in v.get("dates") or []})
    cal_idx = {d: i for i, d in enumerate(cal)}
    signal_dates = sorted(signals)
    start = cal_idx[signal_dates[0]]
    last_sig = max(cal_idx[d] for d in signal_dates)
    end = min(len(cal) - 1, last_sig + FORWARD_DAYS)
    cum = 1.0
    peak = 1.0
    max_dd = 0.0
    daily = []
    for i in range(start, end + 1):
        d = cal[i]
        rets = []
        for back in range(1, FORWARD_DAYS + 1):
            if i - back < 0:
                continue
            s = cal[i - back]
            if s not in signals:
                continue
            for code in signals[s]:
                j_s = idx[code].get(s)
                j_d = idx[code].get(d)
                if j_s is None or j_d is None:
                    continue
                span = j_d - j_s
                if span < 1 or span > FORWARD_DAYS:
                    continue
                closes = payload[code]["close"]
                opens = payload[code]["open"]
                if span == 1:
                    a = opens[j_d]
                    b = closes[j_d]
                    if not a or b is None:
                        continue
                    r = b / a - 1.0 - COST / 2.0
                else:
                    a = closes[j_d - 1]
                    b = closes[j_d]
                    if not a or b is None:
                        continue
                    r = b / a - 1.0
                    if span == FORWARD_DAYS:
                        r -= COST / 2.0
                rets.append(r)
        pr = mean(rets) if rets else 0.0
        cum *= 1.0 + pr
        peak = max(peak, cum)
        max_dd = min(max_dd, cum / peak - 1.0)
        daily.append(pr)
    return {
        "n_days": len(daily),
        "cum_return_pct": round((cum - 1.0) * 100.0, 2),
        "max_dd_pct": round(max_dd * 100.0, 2),
        "mean_daily_bps": round(mean(daily) * 10000.0, 2) if daily else None,
    }


def eval_rows(
    rows: list[dict],
    predicate: Callable[[dict], bool],
    *,
    with_dd: bool = True,
    gap_cap: float = GAP_CAP,
) -> dict:
    hits = [r for r in rows if predicate(r)]
    traded = [r for r in hits if r["gap"] <= gap_cap]
    skipped = [r for r in hits if r["gap"] > gap_cap]
    vals_by_date: dict[str, list[float]] = defaultdict(list)
    for r in traded:
        vals_by_date[r["date"]].append(r["net"])
    bs = block_bootstrap_stats(vals_by_date, block_len=FORWARD_DAYS, n_bootstrap=1000) if traded else None
    ex905 = [r["net"] - r["fwd905"] for r in traded if r["fwd905"] is not None]
    ex985 = [r["net"] - r["fwd985"] for r in traded if r["fwd985"] is not None]
    out = {
        "n_signals": len(hits),
        "n_days": len({r["date"] for r in hits}),
        "n_traded": len(traded),
        "n_skipped_gap": len(skipped),
        "mean_gross_pct": round(mean(r["gross"] for r in traded) * 100.0, 2) if traded else None,
        "mean_net_pct": round(mean(r["net"] for r in traded) * 100.0, 2) if traded else None,
        "median_net_pct": round(median(r["net"] for r in traded) * 100.0, 2) if traded else None,
        "hit_abs8_pct": round(mean(1.0 if r["abs8"] else 0.0 for r in traded) * 100.0, 2) if traded else None,
        "hit_quiet8_pct": round(mean(1.0 if r["quiet8"] else 0.0 for r in traded) * 100.0, 2) if traded else None,
        "excess_905_pct": round(mean(ex905) * 100.0, 2) if ex905 else None,
        "excess_985_pct": round(mean(ex985) * 100.0, 2) if ex985 else None,
        "n_excess": len(ex905),
        "skipped_mean_gross_pct": round(mean(r["gross"] for r in skipped) * 100.0, 2) if skipped else None,
        "skipped_hit_abs8_pct": round(mean(1.0 if r["abs8"] else 0.0 for r in skipped) * 100.0, 2) if skipped else None,
        "bootstrap": {
            "mean_pct": round(bs["mean"] * 100.0, 2) if bs else None,
            "ci95_pct": [round(x * 100.0, 2) for x in bs["ci95"]] if bs else None,
            "p_gt0": bs["p_gt0"] if bs else None,
            "p_lt0": bs["p_lt0"] if bs else None,
            "n_days": bs["n_days"] if bs else 0,
            "n_blocks": bs["n_blocks"] if bs else 0,
        }
        if bs
        else None,
    }
    if with_dd:
        out["portfolio"] = _max_dd(PAYLOAD, traded)
    return out


def _by_split(rows: list[dict], predicate: Callable[[dict], bool], split: str) -> dict:
    if split == "train":
        sub = [r for r in rows if r["date"] <= TRAIN_END]
    elif split == "oos":
        sub = [r for r in rows if r["date"] >= OOS_START]
    else:
        sub = rows
    return eval_rows(sub, predicate, with_dd=True)


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    return f"{v:.2f}" if isinstance(v, float) else str(v)


def _print_skipped(title: str, rows: list[tuple[str, dict]]) -> None:
    print(f"\n{title}")
    print(f"{'name':16s} {'traded':>7s} {'net%':>6s} {'hit8%':>6s} | {'skip':>5s} {'skip_gross%':>11s} {'skip_hit8%':>10s}")
    for name, m in rows:
        print(
            f"{name:16s} {m['n_traded']:7d} {_fmt(m['mean_net_pct']):>6s} "
            f"{_fmt(m['hit_abs8_pct']):>6s} | {m['n_skipped_gap']:5d} "
            f"{_fmt(m['skipped_mean_gross_pct']):>11s} {_fmt(m['skipped_hit_abs8_pct']):>10s}"
        )


def _print_table(title: str, items: list[dict], key: str = "name") -> None:
    print(f"\n{title}")
    print(
        f"{key:16s} {'n':>6s} {'days':>5s} {'traded':>6s} {'skip':>4s} "
        f"{'net%':>6s} {'hit8%':>6s} {'q8%':>5s} {'ex905':>6s} {'ex985':>6s} "
        f"{'DD%':>6s} {'q':>6s}"
    )
    for it in items:
        m = it["metrics"]
        d = m.get("portfolio") or {}
        print(
            f"{it[key]:16s} {m['n_signals']:6d} {m['n_days']:5d} {m['n_traded']:6d} "
            f"{m['n_skipped_gap']:4d} {_fmt(m['mean_net_pct']):>6s} "
            f"{_fmt(m['hit_abs8_pct']):>6s} {_fmt(m['hit_quiet8_pct']):>5s} "
            f"{_fmt(m['excess_905_pct']):>6s} {_fmt(m['excess_985_pct']):>6s} "
            f"{_fmt(d.get('max_dd_pct')):>6s} {_fmt(it.get('q')):>6s}"
        )


def main(argv: Optional[list[str]] = None) -> int:
    global PAYLOAD
    parser = argparse.ArgumentParser(description="Node 2 proxy 板块入场信号消融")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_sector_entry_proxy.json"))
    args = parser.parse_args(argv)

    PAYLOAD = _load_json(BOARD_CACHE)
    bench = _load_bench()
    rows = build_rows(PAYLOAD, bench)
    print(f"rows={len(rows)} boards={len(PAYLOAD)} dates={len({r['date'] for r in rows})}")

    filters: list[tuple[str, Callable[[dict], bool]]] = [
        ("ret3_4_6", lambda r: r["features"]["ret3_4_6"]),
        ("ret5_5_75", lambda r: r["features"]["ret5_5_75"]),
        ("no_burst4_5", lambda r: r["features"]["no_burst4_5"]),
        ("up4of5", lambda r: r["features"]["up4of5"]),
        ("lows_up", lambda r: r["features"]["lows_up"]),
        ("vol_ratio_12_20", lambda r: r["features"]["vol_ratio_12_20"]),
        ("rs5_905_3pp", lambda r: r["features"]["rs5_905_3pp"]),
        ("rs5_985_3pp", lambda r: r["features"]["rs5_985_3pp"]),
        ("breadth_60", lambda r: r["features"]["breadth_60"]),
    ]
    fmap = dict(filters)

    base = eval_rows(rows, lambda r: True)
    uni = [{"name": "baseline", "metrics": base}]
    for name, fn in filters:
        uni.append({"name": name, "metrics": eval_rows(rows, fn)})

    # 顺序增量: 固定顺序, 不回头挑
    order = ["ret3_4_6", "no_burst4_5", "up4of5", "vol_ratio_12_20", "rs5_905_3pp", "breadth_60"]
    inc = []
    active: list[Callable[[dict], bool]] = []
    stopped = False
    for name in order:
        active.append(fmap[name])
        pred = lambda r, fs=tuple(active): all(f(r) for f in fs)
        m = eval_rows(rows, pred)
        inc.append({"name": "+".join(order[: len(active)]), "step": name, "metrics": m})
        if m["n_signals"] < MIN_SAMPLE or m["n_days"] < MIN_DAYS:
            stopped = True
            break

    # LOO: 全栈去掉任一; 即使样本小也报告
    loo = []
    for name in order:
        kept = [fmap[n] for n in order if n != name]
        pred = lambda r, fs=tuple(kept): all(f(r) for f in fs)
        loo.append({"name": f"full-{name}", "metrics": eval_rows(rows, pred)})

    # BH-FDR: univariate + incremental 的 p_gt0 (正向声明)
    family = uni[1:] + inc
    pvals = [
        (it["metrics"].get("bootstrap") or {}).get("p_gt0")
        for it in family
    ]
    qs = bh_fdr(pvals)
    for it, q in zip(family, qs):
        it["q"] = round(q, 4) if q is not None else None

    # OOS / train: 只对增量路径和全栈
    oos_rows = []
    for it in inc:
        name = it["step"]
        fs = [fmap[n] for n in order[: order.index(name) + 1]]
        pred = lambda r, fs=tuple(fs): all(f(r) for f in fs)
        oos_rows.append(
            {
                "name": it["name"],
                "full": it["metrics"],
                "train": _by_split(rows, pred, "train"),
                "oos": _by_split(rows, pred, "oos"),
            }
        )

    _print_table("=== 单变量(全样本, 已扣 0.20% 成本, gap>1.5% 跳过) ===", uni)
    skip_rows = [("baseline", base), ("ret3_4_6", uni[1]["metrics"])]
    if inc:
        skip_rows.append(("full_stack", inc[-1]["metrics"]))
    _print_skipped("=== gap cap 跳过对照 ===", skip_rows)
    _print_table("=== 顺序增量(固定顺序, 样本<200 或 <100 天即停) ===", inc)
    print(f"incremental stopped early: {stopped}")
    _print_table("=== LOO: 全栈去掉一项 ===", loo)
    print("\n=== OOS / train (增量路径) ===")
    print(
        f"{'step':16s} {'full_n':>6s} {'train_n':>7s} {'oos_n':>5s} "
        f"{'oos_net%':>8s} {'oos_ex905':>9s} {'oos_ex985':>9s} "
        f"{'trainDD%':>8s} {'oosDD%':>7s}"
    )
    for it in oos_rows:
        o = it["oos"]
        td = it["train"].get("portfolio") or {}
        od = o.get("portfolio") or {}
        print(
            f"{it['name']:16s} {it['full']['n_signals']:6d} {it['train']['n_signals']:7d} "
            f"{o['n_signals']:5d} {_fmt(o['mean_net_pct']):>8s} "
            f"{_fmt(o['excess_905_pct']):>9s} {_fmt(o['excess_985_pct']):>9s} "
            f"{_fmt(td.get('max_dd_pct')):>8s} {_fmt(od.get('max_dd_pct')):>7s}"
        )

    out = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "board_cache": str(BOARD_CACHE),
            "index_cache": str(INDEX_CACHE),
            "cost": COST,
            "gap_cap": GAP_CAP,
            "forward_days": FORWARD_DAYS,
            "train_end": TRAIN_END,
            "oos_start": OOS_START,
            "order": order,
            "early_stop": stopped,
        },
        "baseline": base,
        "univariate": uni,
        "incremental": inc,
        "loo": loo,
        "oos_train": oos_rows,
    }
    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\njson -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
