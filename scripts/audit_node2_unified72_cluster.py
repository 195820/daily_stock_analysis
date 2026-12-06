#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""47 旧因子 + 25 经典因子 → 全量重聚簇 → 代表 → 全子集（Y_high）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_UNIFIED72_CLUSTER_PREREGISTRATION_20261129.md`

- 72 因子：47 个现有 `WEIGHTED_KEYS` + 25 个经典技术因子；
- 训练段重聚簇（average linkage，K=10）；
- 每簇代表按训练段 IC vs **U5** 选，不用 raw ret5；
- 1023 个非空等权子集；Y_high top30；全族 BH；
- 不接 S/T，不切生产。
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
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import squareform
from scipy.stats import spearmanr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import bh_fdr, block_bootstrap_stats  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import (  # noqa: E402
    DATASET_CACHE,
    OOS_START,
    _load_data,
)
from scripts.audit_node2_ma60_anchored_lambda import K, _top_rows  # noqa: E402
from scripts.audit_node2_tech_cluster_subsets import (  # noqa: E402
    DIR,
    KEYS as CLASSIC_KEYS,
    FORMULA,
    compute_factors,
)
from scripts.audit_node2_tech_cluster_subsets_npz import _rank_daily  # noqa: E402
from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402
from scripts.phase5_extended_audit import _board_indices  # noqa: E402

BOARD_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
TRAIN_END = "2025-12-31"
OOS_END = "2026-11-02"
PURGE_DAYS = 5
N_CLUSTERS = 10
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_UNIFIED72_CLUSTER_PREREGISTRATION_20261129.md"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_unified72_cluster.json"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _sha256_keys(keys: list[str]) -> str:
    return hashlib.sha256("\n".join(keys).encode("utf-8")).hexdigest()


def _classic_pct(dates: np.ndarray, codes: np.ndarray) -> tuple[np.ndarray, np.ndarray, dict[str, float]]:
    """计算 25 个经典因子，返回 pct_fill、raw、coverage。"""
    payload = _load_json(BOARD_CACHE)
    indices = _board_indices(payload)
    factor_arrays: dict[str, dict[str, np.ndarray]] = {}
    for pos, (code, entry) in enumerate(payload.items(), 1):
        factor_arrays[code] = compute_factors(entry)
        if pos % 100 == 0 or pos == len(payload):
            print(f"  classic factors {pos}/{len(payload)}", flush=True)
    raw = np.full((len(dates), len(CLASSIC_KEYS)), np.nan, dtype=float)
    for i, (d, c) in enumerate(zip(dates, codes)):
        j = indices.get(c, {}).get(d)
        if j is None:
            continue
        arrs = factor_arrays.get(c)
        if arrs is None:
            continue
        for fi, key in enumerate(CLASSIC_KEYS):
            a = arrs.get(key)
            if a is not None and j < len(a):
                v = float(a[j])
                if np.isfinite(v):
                    raw[i, fi] = v
    print("classic raw aligned", flush=True)
    pct = np.full_like(raw, np.nan)
    for fi, key in enumerate(CLASSIC_KEYS):
        pct[:, fi] = _rank_daily(raw[:, fi], dates, DIR[key])
    pct_fill = np.where(np.isfinite(pct), pct, 0.5)
    coverage = {
        key: float(np.isfinite(raw[:, fi]).mean())
        for fi, key in enumerate(CLASSIC_KEYS)
    }
    print("classic pct done", flush=True)
    return pct_fill, raw, coverage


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


def _split_mean(values: dict[str, float], split: str) -> Optional[float]:
    if split == "train":
        vals = [v for d, v in values.items() if d <= TRAIN_END]
    elif split == "oos":
        vals = [v for d, v in values.items() if d >= OOS_START]
    else:
        vals = list(values.values())
    return float(mean(vals)) if vals else None


def _factor_ic_vs_u(
    pct: np.ndarray,
    days: list[dict[str, Any]],
    u: np.ndarray,
) -> list[Optional[float]]:
    n_factors = pct.shape[1]
    ics: list[Optional[float]] = []
    for fi in range(n_factors):
        vals: list[float] = []
        for day in days:
            rows = day["rows"]
            y = u[rows]
            v = pct[rows, fi]
            ok = np.isfinite(y) & np.isfinite(v)
            if int(ok.sum()) < 10:
                continue
            if np.std(v[ok]) == 0 or np.std(y[ok]) == 0:
                continue
            rho = float(spearmanr(v[ok], y[ok]).correlation)
            if np.isfinite(rho):
                vals.append(rho)
        ics.append(float(mean(vals)) if vals else None)
    return ics


def _cluster_reps(
    pct: np.ndarray,
    train_days: list[dict[str, Any]],
    u: np.ndarray,
    names: list[str],
    coverage: np.ndarray,
) -> tuple[list[str], list[dict[str, Any]], list[Optional[float]]]:
    ic = _factor_ic_vs_u(pct, train_days, u)
    p = pct.shape[1]
    acc = np.zeros((p, p), dtype=float)
    cnt = np.zeros((p, p), dtype=float)
    for day in train_days:
        rows = day["rows"]
        if len(rows) < 10:
            continue
        mat = pct[rows]
        corr = pd.DataFrame(mat).corr(method="spearman", min_periods=10).to_numpy(dtype=float)
        ok = np.isfinite(corr)
        acc[ok] += corr[ok]
        cnt[ok] += 1.0
    with np.errstate(invalid="ignore", divide="ignore"):
        avg_corr = np.where(cnt > 0, acc / cnt, 0.0)
    avg_corr = np.clip(avg_corr, -1.0, 1.0)
    dist = 1.0 - avg_corr
    np.fill_diagonal(dist, 0.0)
    dist = (dist + dist.T) / 2.0
    dist = np.clip(dist, 0.0, 2.0)
    tree = linkage(squareform(dist, checks=False), method="average")
    labels = fcluster(tree, t=N_CLUSTERS, criterion="maxclust")
    clusters: dict[int, list[int]] = {}
    for fi, lab in enumerate(labels.tolist()):
        clusters.setdefault(int(lab), []).append(fi)
    reps: list[str] = []
    meta: list[dict[str, Any]] = []
    for lab in sorted(clusters):
        idxs = clusters[lab]

        def _key(fi: int) -> tuple[float, float, str]:
            v = ic[fi]
            return (-1e9 if v is None else -float(v), -coverage[fi], names[fi])

        rep_i = sorted(idxs, key=_key)[0]
        rep = names[rep_i]
        reps.append(rep)
        meta.append(
            {
                "cluster": lab,
                "members": [names[i] for i in idxs],
                "n_members": len(idxs),
                "representative": rep,
                "rep_train_ic_u5": ic[rep_i],
                "rep_coverage": float(coverage[rep_i]),
            }
        )
    if len(meta) != N_CLUSTERS:
        raise SystemExit(f"expected {N_CLUSTERS} clusters, got {len(meta)}")
    return reps, meta, ic


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="47+25 unified recluster + all subsets on Y_high")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    dates, codes, ret, bench, U, x, _regime, days = _load_data()
    if x.shape[1] != len(WEIGHTED_KEYS) or len(WEIGHTED_KEYS) != 47:
        raise SystemExit(f"expected 47 existing factors, got {x.shape[1]}")
    if len(CLASSIC_KEYS) != 25:
        raise SystemExit(f"expected 25 classic factors, got {len(CLASSIC_KEYS)}")
    all_names = list(WEIGHTED_KEYS) + list(CLASSIC_KEYS)
    if len(set(all_names)) != len(all_names):
        raise SystemExit("duplicate factor keys in 47+25")
    classic_pct, classic_raw, classic_coverage = _classic_pct(dates, codes)
    pct72 = np.column_stack([x, classic_pct]).astype(float)
    pct72 = np.where(np.isfinite(pct72), pct72, 0.5)
    raw72 = np.column_stack([x, classic_raw]).astype(float)
    coverage72 = np.isfinite(raw72).mean(axis=0)
    print(f"combined pct72 shape={pct72.shape}", flush=True)

    train_days = [d for d in days if str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if OOS_START <= str(d["date"]) <= OOS_END]
    if not train_days or not oos_days:
        raise SystemExit("empty train/oos")
    train_fit_days = train_days[:-PURGE_DAYS]
    if len(train_fit_days) != 351:
        raise SystemExit(f"expected 351 train fit days, got {len(train_fit_days)}")
    print(f"train={len(train_days)} fit={len(train_fit_days)} oos={len(oos_days)}", flush=True)

    reps, rep_meta, factor_ic = _cluster_reps(pct72, train_fit_days, U, all_names, coverage72)
    print(f"clusters={len(rep_meta)} reps={','.join(reps)}", flush=True)

    rep_idx = [all_names.index(k) for k in reps]
    ma_idx = WEIGHTED_KEYS.index("c_ma60_bias")
    ma_score = pct72[:, ma_idx]
    ma_daily = _daily_precision(ma_score, train_days + oos_days, codes)
    ma_stats = {
        "full_precision30": _split_mean(ma_daily, "all"),
        "train_precision30": _split_mean(ma_daily, "train"),
        "oos_precision30": _split_mean(ma_daily, "oos"),
        "n_oos_days": len([d for d in ma_daily if d >= OOS_START]),
    }

    masks = []
    for mask in range(1, 1 << len(reps)):
        masks.append((mask, [i for i in range(len(reps)) if mask & (1 << i)]))
    daily_by_mask: dict[int, dict[str, float]] = {}
    for mask, idx in masks:
        score = pct72[:, [rep_idx[i] for i in idx]].mean(axis=1)
        daily_by_mask[mask] = _daily_precision(score, train_days + oos_days, codes)
    print(f"evaluated {len(masks)} subsets", flush=True)

    subsets: list[dict[str, Any]] = []
    for mask, idx in masks:
        vals = daily_by_mask[mask]
        oos = {d: v for d, v in vals.items() if d >= OOS_START}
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
                "full_precision30": _split_mean(vals, "all"),
                "train_precision30": _split_mean(vals, "train"),
                "oos_precision30": _split_mean(vals, "oos"),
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
    passed = [s for s in subsets if s["pass"]]
    existing_set = set(WEIGHTED_KEYS)
    classic_set = set(CLASSIC_KEYS)
    existing_reps = [k for k in reps if k in existing_set]
    classic_reps = [k for k in reps if k in classic_set]

    out = {
        "meta": {
            "status": "executed_exploratory",
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": PREREG,
            "target": "Y_high = daily U5 top30 (N=5, K=30)",
            "rep_selection": "train mean rank IC vs U5; tie coverage; tie key",
            "dataset": str(DATASET_CACHE),
            "dataset_sha256": _sha256_file(DATASET_CACHE),
            "board_cache": str(BOARD_CACHE),
            "n_existing_factors": len(WEIGHTED_KEYS),
            "n_classic_factors": len(CLASSIC_KEYS),
            "n_factors": len(all_names),
            "factors_sha256": _sha256_keys(all_names),
            "classic_factors_sha256": _sha256_keys(list(CLASSIC_KEYS)),
            "train_start": "2024-07-17",
            "train_end": TRAIN_END,
            "train_days_n": len(train_days),
            "train_fit_days_n": len(train_fit_days),
            "purge_days": PURGE_DAYS,
            "oos_start": OOS_START,
            "oos_end": OOS_END,
            "oos_days_n": len(oos_days),
            "k": K,
            "n_clusters": N_CLUSTERS,
            "n_reps": len(reps),
            "n_subsets": len(subsets),
            "bootstrap": "all subsets; block_len=5; n=2000; seed=42",
            "coverage_source": "raw",
            "s_t_applied": False,
            "no_production_change": True,
        },
        "classic_coverage": classic_coverage,
        "factors": [
            {
                "key": all_names[i],
                "source": "existing47" if i < len(WEIGHTED_KEYS) else "classic25",
                "train_ic_u5": factor_ic[i],
            }
            for i in range(len(all_names))
        ],
        "clusters": rep_meta,
        "baseline": {"ma60": ma_stats},
        "subsets": subsets,
        "summary": {
            "tested": len(subsets),
            "pass_count": len(passed),
            "pass_masks": [s["mask"] for s in passed],
            "pass_reps": [s["reps"] for s in passed],
            "rep_source_breakdown": {
                "existing47": len(existing_reps),
                "classic25": len(classic_reps),
                "existing_reps": existing_reps,
                "classic_reps": classic_reps,
            },
            "decision": (
                "eligible_for_fresh_confirmation_not_production"
                if passed
                else "stop_no_unified72_increment"
            ),
            "note": "47+25=72 factors -> 10 reps -> 1023 equal-weight subsets; Y_high; full BH; no production change",
        },
    }
    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== unified 72-factor clusters on Y_high ===")
    print(
        f"ma60 full={ma_stats['full_precision30']} train={ma_stats['train_precision30']} "
        f"oos={ma_stats['oos_precision30']} n_oos={ma_stats['n_oos_days']}"
    )
    for m in rep_meta:
        print(
            f"cluster {m['cluster']:>2d} rep={m['representative']:28s} "
            f"n={m['n_members']:2d} ic={m['rep_train_ic_u5']} cov={m['rep_coverage']:.4f}"
        )
    print(f"tested={len(subsets)} pass={len(passed)}")
    for s in subsets[:12]:
        print(
            f"mask={s['mask']:4d} reps={','.join(s['reps']):45s} "
            f"oos={s['oos_precision30']:.6f} d={s['delta_vs_ma60_pp']:.3f} "
            f"ci={s['ci95_vs_ma60_pp']} q={s['q_bh_vs_ma60']} pass={s['pass']}"
        )
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
