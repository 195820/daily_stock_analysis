#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Proxy v2: 精简基线 + gap cap 四档 + RS/量比/宽度两两对照(只读离线)。

基线: ret3 4-6% + 近5日无单日>=4%(不叠加 RS905)。
1) gap cap 四档: 0% / 1.5% / 2.5% / 3.0%, 作用在基线上, 看 full/train/OOS。
2) 两两对照: 基线 + 单个 RS/量比/宽度, 每个只加一项, 不做 6 层叠加。
   两两对照统一用 no-gap-cap, 把 gap 的影响隔离到第 1 步。

用法:
python scripts/audit_node2_sector_entry_proxy_v2.py \
  --json data/_replay/node2_sector_entry_proxy_v2.json
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import scripts.audit_node2_sector_entry_proxy as proxy  # noqa: E402
from src.got.backtest_discipline import bh_fdr  # noqa: E402

GAP_TIERS: tuple[tuple[float, str], ...] = (
    (0.0, "0%"),
    (0.015, "1.5%"),
    (0.025, "2.5%"),
    (0.03, "3.0%"),
)
NO_CAP = 1.0
MIN_SAMPLE = 200
MIN_DAYS = 100

TWO_WAY: tuple[tuple[str, Optional[str]], ...] = (
    ("baseline", None),
    ("+rs3_905_3pp", "rs3_905_3pp"),
    ("+rs5_905_3pp", "rs5_905_3pp"),
    ("+rs5_905_5pp", "rs5_905_5pp"),
    ("+rs5_985_3pp", "rs5_985_3pp"),
    ("+rs10_905_3pp", "rs10_905_3pp"),
    ("+vol_ratio_12_20", "vol_ratio_12_20"),
    ("+breadth_60", "breadth_60"),
)


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    return f"{v:.2f}" if isinstance(v, float) else str(v)


def _split(rows: list[dict], split: str) -> list[dict]:
    if split == "train":
        return [r for r in rows if r["date"] <= proxy.TRAIN_END]
    if split == "oos":
        return [r for r in rows if r["date"] >= proxy.OOS_START]
    return rows


def _eval(rows: list[dict], pred: Callable[[dict], bool], split: str, gap_cap: float) -> dict:
    return proxy.eval_rows(_split(rows, split), pred, gap_cap=gap_cap)


def _pred_base(r: dict) -> bool:
    return bool(r["features"]["ret3_4_6"] and r["features"]["no_burst4_5"])


def _pred_two(feature: Optional[str]) -> Callable[[dict], bool]:
    if feature is None:
        return _pred_base
    return lambda r: _pred_base(r) and bool(r["features"][feature])


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Proxy v2: 精简基线 + gap cap + 两两对照")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_sector_entry_proxy_v2.json"))
    args = parser.parse_args(argv)

    payload = proxy._load_json(proxy.BOARD_CACHE)
    proxy.PAYLOAD = payload
    bench = proxy._load_bench()
    rows = proxy.build_rows(payload, bench)
    print(f"rows={len(rows)} boards={len(payload)} dates={len({r['date'] for r in rows})}")

    # ── 1. gap cap 四档 (基线) ──
    gap_tiers = []
    for cap, label in GAP_TIERS:
        full = _eval(rows, _pred_base, "full", cap)
        train = _eval(rows, _pred_base, "train", cap)
        oos = _eval(rows, _pred_base, "oos", cap)
        gap_tiers.append(
            {"cap": cap, "label": label, "full": full, "train": train, "oos": oos}
        )

    # ── 2. 两两对照 (no gap cap) ──
    two_way = []
    for name, feature in TWO_WAY:
        pred = _pred_two(feature)
        full = _eval(rows, pred, "full", NO_CAP)
        train = _eval(rows, pred, "train", NO_CAP)
        oos = _eval(rows, pred, "oos", NO_CAP)
        two_way.append(
            {
                "name": name,
                "feature": feature,
                "full": full,
                "train": train,
                "oos": oos,
            }
        )

    variants = [x for x in two_way if x["feature"] is not None]
    q_full = bh_fdr([(x["full"].get("bootstrap") or {}).get("p_gt0") for x in variants])
    q_oos = bh_fdr([(x["oos"].get("bootstrap") or {}).get("p_gt0") for x in variants])
    for x, qf, qo in zip(variants, q_full, q_oos):
        x["q_full"] = round(qf, 4) if qf is not None else None
        x["q_oos"] = round(qo, 4) if qo is not None else None

    print("\n=== gap cap 四档 (基线: ret3 4-6% + 无 >=4%) ===")
    print(
        f"{'cap':6s} {'n':>6s} {'days':>5s} {'traded':>6s} {'skip':>5s} "
        f"{'full_net%':>9s} {'full_hit8%':>10s} {'full_ex905':>10s} {'full_ex985':>10s} "
        f"{'full_DD%':>8s} | {'oos_n':>6s} {'oos_net%':>8s} {'oos_ex905':>9s} "
        f"{'oos_ex985':>9s} {'oos_DD%':>8s} | {'skip_gross%':>11s} {'skip_hit8%':>10s}"
    )
    for x in gap_tiers:
        f, o = x["full"], x["oos"]
        fd = f.get("portfolio") or {}
        od = o.get("portfolio") or {}
        print(
            f"{x['label']:6s} {f['n_signals']:6d} {f['n_days']:5d} {f['n_traded']:6d} "
            f"{f['n_skipped_gap']:5d} {_fmt(f['mean_net_pct']):>9s} "
            f"{_fmt(f['hit_abs8_pct']):>10s} {_fmt(f['excess_905_pct']):>10s} "
            f"{_fmt(f['excess_985_pct']):>10s} {_fmt(fd.get('max_dd_pct')):>8s} | "
            f"{o['n_signals']:6d} {_fmt(o['mean_net_pct']):>8s} "
            f"{_fmt(o['excess_905_pct']):>9s} {_fmt(o['excess_985_pct']):>9s} "
            f"{_fmt(od.get('max_dd_pct')):>8s} | {_fmt(f['skipped_mean_gross_pct']):>11s} "
            f"{_fmt(f['skipped_hit_abs8_pct']):>10s}"
        )

    print("\n=== 两两对照 (基线 + 单项, no gap cap) ===")
    print(
        f"{'variant':18s} {'full_n':>6s} {'full_net%':>9s} {'oos_n':>6s} {'oos_days':>8s} "
        f"{'oos_net%':>8s} {'oos_ex905':>9s} {'oos_ex985':>9s} {'oos_DD%':>8s} "
        f"{'q_full':>7s} {'q_oos':>7s}"
    )
    for x in two_way:
        f, o = x["full"], x["oos"]
        od = o.get("portfolio") or {}
        print(
            f"{x['name']:18s} {f['n_signals']:6d} {_fmt(f['mean_net_pct']):>9s} "
            f"{o['n_signals']:6d} {o['n_days']:8d} {_fmt(o['mean_net_pct']):>8s} "
            f"{_fmt(o['excess_905_pct']):>9s} {_fmt(o['excess_985_pct']):>9s} "
            f"{_fmt(od.get('max_dd_pct')):>8s} {_fmt(x.get('q_full')):>7s} {_fmt(x.get('q_oos')):>7s}"
        )

    print("\n=== 小样本/口径提醒 ===")
    for x in gap_tiers:
        o = x["oos"]
        if o["n_signals"] < MIN_SAMPLE or o["n_days"] < MIN_DAYS:
            print(f"gap {x['label']}: OOS n={o['n_signals']} days={o['n_days']} < 阈值")
    for x in two_way:
        o = x["oos"]
        if o["n_signals"] < MIN_SAMPLE or o["n_days"] < MIN_DAYS:
            print(f"{x['name']}: OOS n={o['n_signals']} days={o['n_days']} < 阈值")

    out = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "board_cache": str(proxy.BOARD_CACHE),
            "index_cache": str(proxy.INDEX_CACHE),
            "cost": proxy.COST,
            "forward_days": proxy.FORWARD_DAYS,
            "train_end": proxy.TRAIN_END,
            "oos_start": proxy.OOS_START,
            "gap_tiers": [x[1] for x in GAP_TIERS],
            "two_way_note": "baseline + one filter only; no 6-layer stack; no gap cap",
        },
        "gap_tiers": gap_tiers,
        "two_way": two_way,
    }
    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\njson -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
