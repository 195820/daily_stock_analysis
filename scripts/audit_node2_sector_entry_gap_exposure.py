#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Gap bucket + matched-exposure permutation (只读离线)。

问题: 0% gap cap 的 OOS +0.10% 是"gap<=0 选得准", 还是单纯"少做/降暴露"?
做法:
1) 把基线(ret3 4-6% + 无>=4%)按 T+1 高开幅度分桶, 看每桶 full/OOS 的净收益/命中/超额/回撤。
2) 对每个 cap, 在**每个交易日**从当日全部基線信号中随机抽同样笔数的交易, 重复 1000 次;
   比较实际 cap 组合均值与同暴露随机组合分布, 得到单边 p 值。
   p 小 = gap 选择本身有增量; p 大 = 差异主要来自暴露/日期构成。

用法:
python scripts/audit_node2_sector_entry_gap_exposure.py \
  --json data/_replay/node2_sector_entry_gap_exposure.json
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
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

import scripts.audit_node2_sector_entry_proxy as proxy  # noqa: E402
from src.got.backtest_discipline import block_bootstrap_stats  # noqa: E402

BUCKETS: tuple[tuple[str, Callable[[float], bool]], ...] = (
    ("<=0", lambda g: g <= 0.0),
    ("(0,1.5%]", lambda g: 0.0 < g <= 0.015),
    ("(1.5,2.5%]", lambda g: 0.015 < g <= 0.025),
    ("(2.5,3%]", lambda g: 0.025 < g <= 0.03),
    (">3%", lambda g: g > 0.03),
)
CAPS: tuple[tuple[float, str], ...] = (
    (0.0, "0%"),
    (0.015, "1.5%"),
    (0.025, "2.5%"),
    (0.03, "3.0%"),
)
N_PERM = 1000
SEED = 42


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    return f"{v:.2f}" if isinstance(v, float) else str(v)


def _metrics(rows: list[dict]) -> dict:
    if not rows:
        return {
            "n": 0,
            "days": 0,
            "net_pct": None,
            "gross_pct": None,
            "median_pct": None,
            "hit8_pct": None,
            "quiet8_pct": None,
            "ex905_pct": None,
            "ex985_pct": None,
            "max_dd_pct": None,
            "p_gt0": None,
        }
    vals_by_date: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        vals_by_date[r["date"]].append(r["net"])
    bs = block_bootstrap_stats(vals_by_date, block_len=proxy.FORWARD_DAYS, n_bootstrap=1000)
    ex905 = [r["net"] - r["fwd905"] for r in rows if r["fwd905"] is not None]
    ex985 = [r["net"] - r["fwd985"] for r in rows if r["fwd985"] is not None]
    dd = proxy._max_dd(proxy.PAYLOAD, rows) or {}
    return {
        "n": len(rows),
        "days": len(vals_by_date),
        "net_pct": round(mean(r["net"] for r in rows) * 100.0, 2),
        "gross_pct": round(mean(r["gross"] for r in rows) * 100.0, 2),
        "median_pct": round(median(r["net"] for r in rows) * 100.0, 2),
        "hit8_pct": round(mean(1.0 if r["abs8"] else 0.0 for r in rows) * 100.0, 2),
        "quiet8_pct": round(mean(1.0 if r["quiet8"] else 0.0 for r in rows) * 100.0, 2),
        "ex905_pct": round(mean(ex905) * 100.0, 2) if ex905 else None,
        "ex985_pct": round(mean(ex985) * 100.0, 2) if ex985 else None,
        "max_dd_pct": dd.get("max_dd_pct"),
        "p_gt0": bs["p_gt0"],
    }


def _subset(rows: list[dict], split: str) -> list[dict]:
    if split == "train":
        return [r for r in rows if r["date"] <= proxy.TRAIN_END]
    if split == "oos":
        return [r for r in rows if r["date"] >= proxy.OOS_START]
    return rows


def _matched_p(pool_rows: list[dict], actual_rows: list[dict]) -> dict:
    if not actual_rows:
        return {"n": 0, "actual_pct": None, "random_pct": None, "p5": None, "p95": None, "p": None}
    actual_mean = mean(r["net"] for r in actual_rows)
    pool_by_date: dict[str, list[float]] = defaultdict(list)
    for r in pool_rows:
        pool_by_date[r["date"]].append(r["net"])
    k_by_date = Counter(r["date"] for r in actual_rows)
    rng = random.Random(SEED)
    means = []
    for _ in range(N_PERM):
        sample = []
        for d, k in k_by_date.items():
            pool = pool_by_date[d]
            sample.extend(rng.sample(pool, k))
        if sample:
            means.append(mean(sample))
    if not means:
        return {"n": 0, "actual_pct": None, "random_pct": None, "p5": None, "p95": None, "p": None}
    arr = np.asarray(means, dtype=float)
    p = (1 + int(np.sum(arr >= actual_mean))) / (len(arr) + 1)
    return {
        "n": len(actual_rows),
        "actual_pct": round(actual_mean * 100.0, 2),
        "random_pct": round(float(arr.mean()) * 100.0, 2),
        "p5": round(float(np.percentile(arr, 5)) * 100.0, 2),
        "p95": round(float(np.percentile(arr, 95)) * 100.0, 2),
        "p": round(p, 4),
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Gap bucket + matched-exposure permutation")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_sector_entry_gap_exposure.json"))
    args = parser.parse_args(argv)

    payload = proxy._load_json(proxy.BOARD_CACHE)
    proxy.PAYLOAD = payload
    bench = proxy._load_bench()
    rows = proxy.build_rows(payload, bench)
    base = [
        r for r in rows
        if r["features"]["ret3_4_6"] and r["features"]["no_burst4_5"]
    ]
    print(f"rows={len(rows)} base={len(base)} dates={len({r['date'] for r in base})}")

    buckets = []
    for label, fn in BUCKETS:
        full = [r for r in base if fn(r["gap"])]
        oos = [r for r in full if r["date"] >= proxy.OOS_START]
        buckets.append(
            {
                "label": label,
                "full": _metrics(full),
                "oos": _metrics(oos),
            }
        )

    matched = []
    for cap, label in CAPS:
        for split in ("full", "oos"):
            pool = _subset(base, split)
            actual = [r for r in pool if r["gap"] <= cap]
            m = _matched_p(pool, actual)
            matched.append({"cap": cap, "label": label, "split": split, **m})

    print("\n=== Gap bucket (baseline: ret3 4-6% + 无 >=4%) ===")
    print(
        f"{'bucket':12s} {'full_n':>6s} {'full_net%':>9s} {'full_hit8%':>10s} "
        f"{'full_ex905':>10s} {'full_ex985':>10s} {'full_DD%':>8s} | "
        f"{'oos_n':>6s} {'oos_net%':>8s} {'oos_hit8%':>9s} {'oos_ex905':>9s} "
        f"{'oos_ex985':>9s} {'oos_DD%':>8s}"
    )
    for x in buckets:
        f, o = x["full"], x["oos"]
        print(
            f"{x['label']:12s} {f['n']:6d} {_fmt(f['net_pct']):>9s} {_fmt(f['hit8_pct']):>10s} "
            f"{_fmt(f['ex905_pct']):>10s} {_fmt(f['ex985_pct']):>10s} {_fmt(f['max_dd_pct']):>8s} | "
            f"{o['n']:6d} {_fmt(o['net_pct']):>8s} {_fmt(o['hit8_pct']):>9s} "
            f"{_fmt(o['ex905_pct']):>9s} {_fmt(o['ex985_pct']):>9s} {_fmt(o['max_dd_pct']):>8s}"
        )

    print("\n=== Matched exposure: 同一天随机抽同样笔数 (1000 次) ===")
    print(
        f"{'cap':6s} {'split':6s} {'n':>6s} {'actual%':>8s} {'random%':>8s} "
        f"{'p5':>7s} {'p95':>7s} {'p':>7s}"
    )
    for x in matched:
        print(
            f"{x['label']:6s} {x['split']:6s} {x['n']:6d} {_fmt(x['actual_pct']):>8s} "
            f"{_fmt(x['random_pct']):>8s} {_fmt(x['p5']):>7s} {_fmt(x['p95']):>7s} "
            f"{_fmt(x['p']):>7s}"
        )

    out = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "board_cache": str(proxy.BOARD_CACHE),
            "index_cache": str(proxy.INDEX_CACHE),
            "cost": proxy.COST,
            "forward_days": proxy.FORWARD_DAYS,
            "train_end": proxy.TRAIN_END,
            "oos_start": proxy.OOS_START,
            "n_perm": N_PERM,
            "seed": SEED,
        },
        "buckets": buckets,
        "matched_exposure": matched,
    }
    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\njson -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
