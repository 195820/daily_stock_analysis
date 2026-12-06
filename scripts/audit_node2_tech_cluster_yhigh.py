#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""技术簇 8 代表因子按冻结 Y_high 复核（离线只读）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_TECH_CLUSTER_YHIGH_REEVAL_PREREGISTRATION_20261128.md`

- Y_high = 每日 U5 top30（N=5，K=30）；不是 quiet8。
- 复用初版 8 簇代表，不重聚簇、不重选代表。
- 255 个非空子集；全 255 做 block bootstrap + BH。
- 不接 S/T；不切生产。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any, Optional

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import bh_fdr, block_bootstrap_stats  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import (  # noqa: E402
    DATASET_CACHE,
    OOS_START,
    _load_data,
)
from scripts.audit_node2_ma60_anchored_lambda import (  # noqa: E402
    K,
    _top_rows,
)
from scripts.audit_node2_tech_cluster_subsets import (  # noqa: E402
    DIR,
    KEYS,
    compute_factors,
)
from scripts.audit_node2_tech_cluster_subsets_npz import (  # noqa: E402
    _rank_daily,
)
from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402
from scripts.phase5_extended_audit import _board_indices  # noqa: E402

BOARD_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
OLD_JSON = ROOT / "data" / "_replay" / "node2_tech_cluster_subsets.json"
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_TECH_CLUSTER_YHIGH_REEVAL_PREREGISTRATION_20261128.md"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_tech_cluster_yhigh.json"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _reps() -> list[str]:
    old = _load_json(OLD_JSON)
    reps = [str(c["representative"]) for c in old["clusters"]]
    if len(reps) != 8 or len(set(reps)) != 8:
        raise SystemExit(f"expected 8 unique reps, got {reps}")
    return reps


def _rep_matrix(
    dates: np.ndarray,
    codes: np.ndarray,
    reps: list[str],
) -> np.ndarray:
    payload = _load_json(BOARD_CACHE)
    indices = _board_indices(payload)
    factor_arrays: dict[str, dict[str, np.ndarray]] = {}
    for pos, (code, entry) in enumerate(payload.items(), 1):
        factor_arrays[code] = compute_factors(entry)
        if pos % 100 == 0 or pos == len(payload):
            print(f"  factors {pos}/{len(payload)}", flush=True)
    raw = np.full((len(dates), len(KEYS)), np.nan, dtype=float)
    for i, (d, c) in enumerate(zip(dates, codes)):
        j = indices.get(c, {}).get(d)
        if j is None:
            continue
        arrs = factor_arrays.get(c)
        if arrs is None:
            continue
        for fi, key in enumerate(KEYS):
            a = arrs.get(key)
            if a is not None and j < len(a):
                v = float(a[j])
                if np.isfinite(v):
                    raw[i, fi] = v
    print("aligned raw factors", flush=True)
    pct = np.full_like(raw, np.nan)
    for fi, key in enumerate(KEYS):
        pct[:, fi] = _rank_daily(raw[:, fi], dates, DIR[key])
    pct = np.where(np.isfinite(pct), pct, 0.5)
    idx = [KEYS.index(k) for k in reps]
    print("daily pct done", flush=True)
    return pct[:, idx]


def _daily_precision(
    score: np.ndarray,
    days: list[dict[str, Any]],
    codes: np.ndarray,
) -> dict[str, float]:
    out: dict[str, float] = {}
    for day in days:
        if len(day["rows"]) < K:
            continue
        top = _top_rows(score, day, codes)
        hit = sum(1 for i in top.tolist() if int(i) in day["y_set"])
        out[str(day["date"])] = hit / float(K)
    return out


def _mean(values: dict[str, float], split: str) -> Optional[float]:
    if split == "train":
        vals = [v for d, v in values.items() if d <= "2025-12-31"]
    elif split == "oos":
        vals = [v for d, v in values.items() if d >= OOS_START]
    else:
        vals = list(values.values())
    return float(mean(vals)) if vals else None


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="tech reps evaluated on frozen Y_high")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    dates, codes, ret, bench, U, x, _regime, days = _load_data()
    if len(WEIGHTED_KEYS) != 47:
        raise SystemExit("expected 47 factors")
    reps = _reps()
    rep_mat = _rep_matrix(dates, codes, reps)

    ma_score = x[:, WEIGHTED_KEYS.index("c_ma60_bias")]
    ma_daily = _daily_precision(ma_score, days, codes)
    ma_stats = {
        "full_precision30": _mean(ma_daily, "all"),
        "train_precision30": _mean(ma_daily, "train"),
        "oos_precision30": _mean(ma_daily, "oos"),
        "n_oos_days": len([d for d in ma_daily if d >= OOS_START]),
    }

    masks = []
    for mask in range(1, 1 << len(reps)):
        masks.append((mask, [i for i in range(len(reps)) if mask & (1 << i)]))
    daily_by_mask: dict[int, dict[str, float]] = {}
    for mask, idx in masks:
        score = rep_mat[:, idx].mean(axis=1)
        daily_by_mask[mask] = _daily_precision(score, days, codes)
    print(f"evaluated {len(masks)} subsets", flush=True)

    subsets: list[dict[str, Any]] = []
    for mask, idx in masks:
        vals = daily_by_mask[mask]
        oos = {d: v for d, v in vals.items() if d >= OOS_START}
        base_oos = {d: v for d, v in ma_daily.items() if d >= OOS_START}
        diff = {d: vals[d] - ma_daily[d] for d in oos if d in ma_daily}
        st = block_bootstrap_stats(
            {d: [v] for d, v in diff.items()},
            block_len=5,
            n_bootstrap=2000,
            seed=42,
        )
        subsets.append(
            {
                "mask": mask,
                "reps": [reps[i] for i in idx],
                "n_reps": len(idx),
                "full_precision30": _mean(vals, "all"),
                "train_precision30": _mean(vals, "train"),
                "oos_precision30": _mean(vals, "oos"),
                "delta_vs_ma60_pp": 100.0 * st["mean"] if st["n_days"] else None,
                "ci95_vs_ma60_pp": [
                    100.0 * v if v is not None else None for v in st["ci95"]
                ],
                "p_gt0_vs_ma60": st["p_gt0"],
                "n_oos_days": st["n_days"],
            }
        )

    qs = bh_fdr([s["p_gt0_vs_ma60"] for s in subsets])
    for s, q in zip(subsets, qs):
        s["q_bh_vs_ma60"] = q
        s["pass"] = bool(
            s["delta_vs_ma60_pp"] is not None
            and s["delta_vs_ma60_pp"] > 0
            and s["ci95_vs_ma60_pp"][0] is not None
            and s["ci95_vs_ma60_pp"][0] > 0
            and q is not None
            and q < 0.10
        )
    subsets.sort(
        key=lambda s: (
            -1e9 if s["delta_vs_ma60_pp"] is None else -s["delta_vs_ma60_pp"],
            s["mask"],
        )
    )
    passed_masks = [s["mask"] for s in subsets if s["pass"]]
    passed_reps = [s["reps"] for s in subsets if s["pass"]]

    old = _load_json(OLD_JSON)
    out = {
        "meta": {
            "status": "executed_correction",
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": PREREG,
            "target": "Y_high = daily U5 top30 (N=5, K=30)",
            "target_formula": "U5=(ret5-000905_t5)/(vol20*sqrt(5)); top30",
            "dataset": str(DATASET_CACHE),
            "dataset_sha256": _sha256_file(DATASET_CACHE),
            "board_cache": str(BOARD_CACHE),
            "train_start": "2024-07-17",
            "train_end": "2025-12-31",
            "oos_start": OOS_START,
            "oos_end": "2026-11-02",
            "k": K,
            "n_reps": len(reps),
            "n_subsets": len(subsets),
            "reps": reps,
            "reps_source": str(OLD_JSON),
            "reps_meta": old.get("clusters"),
            "quiet8_used_as_decision": False,
            "quiet8_role": "off-spec control only",
            "s_t_applied": False,
            "bootstrap": "all 255 subsets; block_len=5; n=2000; seed=42",
            "no_production_change": True,
        },
        "baseline": {
            "ma60": ma_stats,
        },
        "subsets": subsets,
        "summary": {
            "tested": len(subsets),
            "pass_count": len(passed_masks),
            "pass_masks": passed_masks,
            "pass_reps": passed_reps,
            "decision": (
                "eligible_for_fresh_confirmation_not_production"
                if passed_masks
                else "stop_no_yhigh_increment"
            ),
            "note": "255 equal-weight reps; frozen Y_high; all-family BH; no production change",
        },
    }
    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== tech reps on frozen Y_high ===")
    print(
        f"ma60 full={ma_stats['full_precision30']} train={ma_stats['train_precision30']} "
        f"oos={ma_stats['oos_precision30']} n_oos={ma_stats['n_oos_days']}"
    )
    print(f"tested={len(subsets)} pass={len(passed_masks)}")
    for s in subsets[:12]:
        print(
            f"mask={s['mask']:3d} reps={','.join(s['reps']):45s} "
            f"oos={s['oos_precision30']:.6f} d={s['delta_vs_ma60_pp']:.3f} "
            f"ci={s['ci95_vs_ma60_pp']} q={s['q_bh_vs_ma60']} pass={s['pass']}"
        )
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
