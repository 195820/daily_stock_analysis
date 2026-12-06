#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 经典技术因子聚簇 + 代表因子全子集（npz 快速版，离线只读）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_TECH_CLUSTER_SUBSETS_PREREGISTRATION_20261128.md`

- 截面/标签/ma60 基线全部来自 `node2_single_ranking_dataset.npz`；
- 只新算 25 个经典技术因子，按 date→code→factor_arrays 对齐；
- 训练段聚 8 簇，每簇一个代表，255 个非空子集；
- 主指标 T+5 quiet8 recall@30；
- 255 个点估计全报；只对 top20 做 bootstrap/BH（q 为 top20 探索口径）。

⚠️ RETIRED TARGET（2026-11-29）：`quiet8` / `raw ret5 top30` 仅诊断/对照，
不得作为主 Y；正式 target 是 `Y_high = U5 top30`。本脚本仅用于历史复现。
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
from scipy.stats import rankdata, spearmanr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import block_bootstrap_stats, bh_fdr  # noqa: E402
from scripts.audit_node2_tech_cluster_subsets import (  # noqa: E402
    DIR,
    FACTORS,
    FORMULA,
    KEYS,
    compute_factors,
)
from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402
from scripts.phase5_extended_audit import _board_indices  # noqa: E402

K = 30
N = 5
TRAIN_START = "2024-07-17"
TRAIN_END = "2025-12-31"
OOS_START = "2026-01-05"
OOS_END = "2026-11-02"
N_CLUSTERS = 8
QUIET_THRESHOLD = 0.08
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_TECH_CLUSTER_SUBSETS_PREREGISTRATION_20261128.md"
DATASET_CACHE = ROOT / "data" / "_replay" / "node2_single_ranking_dataset.npz"
BOARD_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_tech_cluster_subsets.json"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _block_ci(diff: dict[str, float]) -> dict[str, Any]:
    if not diff:
        return {"mean": None, "ci95": [None, None], "p_gt0": None, "n_days": 0}
    st = block_bootstrap_stats({d: [v] for d, v in diff.items()}, block_len=5, n_bootstrap=2000, seed=42)
    return {
        "mean": st["mean"],
        "ci95": st["ci95"],
        "p_gt0": st["p_gt0"],
        "n_days": st["n_days"],
    }


def _split_mean(values: dict[str, float], split: str) -> Optional[float]:
    if split == "train":
        vals = [v for d, v in values.items() if d <= TRAIN_END]
    elif split == "oos":
        vals = [v for d, v in values.items() if d >= OOS_START]
    else:
        vals = list(values.values())
    return float(mean(vals)) if vals else None


def _top_by_score(rows: np.ndarray, codes: np.ndarray, score: np.ndarray, k: int = K) -> np.ndarray:
    vals = score[rows]
    order = np.lexsort((codes[rows], -vals))[:k]
    return rows[order]


def _rank_daily(raw: np.ndarray, dates: np.ndarray, direction: int) -> np.ndarray:
    s = pd.Series(raw)
    pct = s.groupby(dates).rank(pct=True, method="average").to_numpy(dtype=float)
    if direction < 0:
        pct = 1.0 - pct
    return pct


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="npz fast classic technical cluster subsets")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    z = np.load(DATASET_CACHE, allow_pickle=False)
    dates = z["dates"].astype(str)
    codes = z["codes"].astype(str)
    ret5 = z["ret5"].astype(float)
    quiet5 = z["quiet5"].astype(np.int8)
    x47 = z["x"].astype(float)
    if len(WEIGHTED_KEYS) != x47.shape[1]:
        raise SystemExit("factor count mismatch")
    ma_score = x47[:, WEIGHTED_KEYS.index("c_ma60_bias")].astype(float)
    ma_score = np.where(np.isfinite(ma_score), ma_score, -np.inf)

    # 只保留 train/oos；按日期分组
    keep = (dates >= TRAIN_START) & (dates <= OOS_END)
    dates = dates[keep]
    codes = codes[keep]
    ret5 = ret5[keep]
    quiet5 = quiet5[keep]
    ma_score = ma_score[keep]
    if len(dates) == 0:
        raise SystemExit("no rows")

    order = np.argsort(dates, kind="stable")
    dates = dates[order]
    codes = codes[order]
    ret5 = ret5[order]
    quiet5 = quiet5[order]
    ma_score = ma_score[order]
    day_names = sorted(set(dates.tolist()))
    day_rows: dict[str, np.ndarray] = {}
    start = 0
    for d in day_names:
        end = start + int(np.sum(dates[start:] == d))
        day_rows[d] = np.arange(start, end, dtype=int)
        start = end

    payload = _load_json(BOARD_CACHE)
    indices = _board_indices(payload)
    factor_arrays: dict[str, dict[str, np.ndarray]] = {}
    for pos, (code, entry) in enumerate(payload.items(), 1):
        factor_arrays[code] = compute_factors(entry)
        if pos % 100 == 0 or pos == len(payload):
            print(f"  factors {pos}/{len(payload)}", flush=True)

    n = len(dates)
    raw = np.full((n, len(KEYS)), np.nan, dtype=float)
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
    present = np.isfinite(raw)
    pct_fill = np.where(np.isfinite(pct), pct, 0.5)
    print("daily pct done", flush=True)

    # 训练/评估日
    train_names = [d for d in day_names if d <= TRAIN_END]
    oos_names = [d for d in day_names if d >= OOS_START]
    eval_names = train_names + oos_names

    # 基线：ma60 pct top30
    base_t5: dict[str, float] = {}
    base_u5: dict[str, float] = {}
    quiet_pos_by_day: dict[str, np.ndarray] = {}
    y30_by_day: dict[str, np.ndarray] = {}
    for d in eval_names:
        rows = day_rows[d]
        pos = np.where(quiet5[rows] == 1)[0]
        quiet_pos_by_day[d] = rows[pos]
        # top30 by T+5 return
        ret = ret5[rows]
        yorder = np.lexsort((codes[rows], -ret))[:K]
        y30 = np.zeros(len(rows), dtype=bool)
        y30[yorder] = True
        y30_by_day[d] = y30
        top = _top_by_score(rows, codes, ma_score)
        if 1 <= len(pos) <= K:
            base_t5[d] = int(np.sum(quiet5[top] == 1)) / float(len(pos))
        base_u5[d] = int(np.sum(y30[np.isin(rows, top)])) / float(K)
    print(f"days train={len(train_names)} oos={len(oos_names)}", flush=True)

    # 训练段 IC / coverage
    factor_ic: dict[str, Optional[float]] = {}
    coverage: dict[str, float] = {}
    for fi, key in enumerate(KEYS):
        ics: list[float] = []
        for d in train_names:
            rows = day_rows[d]
            y = ret5[rows]
            v = pct_fill[rows, fi]
            ok = np.isfinite(y) & np.isfinite(v)
            if int(ok.sum()) < 10 or np.std(v[ok]) == 0 or np.std(y[ok]) == 0:
                continue
            rho = float(spearmanr(v[ok], y[ok]).correlation)
            if np.isfinite(rho):
                ics.append(rho)
        factor_ic[key] = float(mean(ics)) if ics else None
        coverage[key] = float(present[:, fi].mean()) if len(present) else 0.0

    # 训练段日截面 Spearman 相关
    p = len(KEYS)
    acc = np.zeros((p, p), dtype=float)
    cnt = np.zeros((p, p), dtype=float)
    for d in train_names:
        rows = day_rows[d]
        if len(rows) < 10:
            continue
        mat = pct_fill[rows]
        if mat.ndim != 2:
            continue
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
    clusters: dict[int, list[str]] = {}
    for key, lab in zip(KEYS, labels.tolist()):
        clusters.setdefault(int(lab), []).append(key)

    reps: list[str] = []
    rep_meta: list[dict[str, Any]] = []
    for lab in sorted(clusters):
        members = clusters[lab]
        def _key(k: str) -> tuple[float, float, str]:
            ic = factor_ic.get(k)
            return (-1e9 if ic is None else -float(ic), -coverage.get(k, 0.0), k)
        rep = sorted(members, key=_key)[0]
        reps.append(rep)
        rep_meta.append(
            {
                "cluster": lab,
                "members": members,
                "representative": rep,
                "rep_train_ic": factor_ic.get(rep),
                "rep_coverage": coverage.get(rep),
            }
        )
    print(f"clusters={len(rep_meta)} reps={','.join(reps)}", flush=True)

    # 代表因子矩阵
    rep_idx = [KEYS.index(k) for k in reps]
    rep_mat = pct_fill[:, rep_idx]
    masks = []
    for mask in range(1, 1 << len(reps)):
        masks.append((mask, [i for i in range(len(reps)) if mask & (1 << i)]))

    # 逐子集点估计
    t5_by_mask: dict[int, dict[str, float]] = {m: {} for m, _ in masks}
    u5_by_mask: dict[int, dict[str, float]] = {m: {} for m, _ in masks}
    for d in eval_names:
        rows = day_rows[d]
        if len(rows) < K:
            continue
        quiet_pos = quiet_pos_by_day[d]
        y30 = y30_by_day[d]
        for mask, idx in masks:
            vals = rep_mat[rows][:, idx].mean(axis=1)
            order = np.lexsort((codes[rows], -vals))[:K]
            top = rows[order]
            if 1 <= len(quiet_pos) <= K:
                t5_by_mask[mask][d] = int(np.sum(quiet5[top] == 1)) / float(len(quiet_pos))
            u5_by_mask[mask][d] = int(np.sum(y30[np.isin(rows, top)])) / float(K)

    subset_rows: list[dict[str, Any]] = []
    for mask, idx in masks:
        selected = [reps[i] for i in idx]
        t5 = t5_by_mask[mask]
        u5 = u5_by_mask[mask]
        oos_t5 = {d: v for d, v in t5.items() if d >= OOS_START}
        oos_base_t5 = {d: v for d, v in base_t5.items() if d >= OOS_START}
        point_delta = (
            mean(oos_t5.values()) - mean(oos_base_t5.values())
            if oos_t5 and oos_base_t5 else None
        )
        oos_u5 = {d: v for d, v in u5.items() if d >= OOS_START}
        oos_base_u5 = {d: v for d, v in base_u5.items() if d >= OOS_START}
        subset_rows.append(
            {
                "mask": mask,
                "reps": selected,
                "n_reps": len(selected),
                "t5_quiet_full": _split_mean(t5, "all"),
                "t5_quiet_train": _split_mean(t5, "train"),
                "t5_quiet_oos": _split_mean(t5, "oos"),
                "t5_quiet_delta_oos_pp": (100.0 * point_delta if point_delta is not None else None),
                "t5_quiet_ci95_pp": [None, None],
                "t5_quiet_p_gt0": None,
                "t5_quiet_n_oos": len(oos_t5),
                "t5_top30_full": _split_mean(u5, "all"),
                "t5_top30_train": _split_mean(u5, "train"),
                "t5_top30_oos": _split_mean(u5, "oos"),
                "t5_top30_delta_oos_pp": (
                    100.0 * (mean(oos_u5.values()) - mean(oos_base_u5.values()))
                    if oos_u5 and oos_base_u5 else None
                ),
                "_t5_diff": {d: t5[d] - base_t5[d] for d in oos_t5 if d in base_t5},
            }
        )

    subset_rows.sort(
        key=lambda s: (
            -1e9 if s["t5_quiet_delta_oos_pp"] is None else -s["t5_quiet_delta_oos_pp"],
            s["mask"],
        )
    )
    top_boot = [s for s in subset_rows if s["t5_quiet_delta_oos_pp"] is not None][:20]
    for s in subset_rows:
        s["q_bh"] = None
        s["pass"] = False
    for s in top_boot:
        st = _block_ci(s.pop("_t5_diff", {}))
        s["t5_quiet_ci95_pp"] = [100.0 * v if v is not None else None for v in st["ci95"]]
        s["t5_quiet_p_gt0"] = st["p_gt0"]
        s["t5_quiet_delta_oos_pp"] = 100.0 * st["mean"] if st["mean"] is not None else s["t5_quiet_delta_oos_pp"]
    for s in subset_rows:
        s.pop("_t5_diff", None)
    qs = bh_fdr([s["t5_quiet_p_gt0"] for s in top_boot])
    for s, q in zip(top_boot, qs):
        s["q_bh"] = q
        s["pass"] = bool(
            s["t5_quiet_delta_oos_pp"] is not None
            and s["t5_quiet_delta_oos_pp"] > 0
            and s["t5_quiet_ci95_pp"][0] is not None
            and s["t5_quiet_ci95_pp"][0] > 0
            and q is not None
            and q < 0.10
        )
    subset_rows.sort(
        key=lambda s: (
            -1e9 if s["t5_quiet_delta_oos_pp"] is None else -s["t5_quiet_delta_oos_pp"],
            s["mask"],
        )
    )
    passed_masks = [s["mask"] for s in subset_rows if s["pass"]]
    passed_reps = [s["reps"] for s in subset_rows if s["pass"]]

    ma_stats = {
        "t5_quiet_full": _split_mean(base_t5, "all"),
        "t5_quiet_train": _split_mean(base_t5, "train"),
        "t5_quiet_oos": _split_mean(base_t5, "oos"),
        "t5_top30_full": _split_mean(base_u5, "all"),
        "t5_top30_train": _split_mean(base_u5, "train"),
        "t5_top30_oos": _split_mean(base_u5, "oos"),
        "n_t5_quiet_oos": len([d for d in base_t5 if d >= OOS_START]),
        "n_t5_top30_oos": len([d for d in base_u5 if d >= OOS_START]),
    }

    out = {
        "meta": {
            "status": "executed_exploratory",
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": PREREG,
            "dataset": str(DATASET_CACHE),
            "dataset_sha256": _sha256_file(DATASET_CACHE),
            "board_cache": str(BOARD_CACHE),
            "train_start": TRAIN_START,
            "train_end": TRAIN_END,
            "oos_start": OOS_START,
            "oos_end": OOS_END,
            "k": K,
            "n": N,
            "n_factors": len(KEYS),
            "n_clusters": N_CLUSTERS,
            "n_reps": len(reps),
            "n_subsets": len(subset_rows),
            "quiet_threshold": QUIET_THRESHOLD,
            "label": "T+5 quiet8; capacity 1<=|P|<=30; from npz quiet5",
            "bootstrap": "two-stage: point-estimate all 255; block bootstrap/BH only top 20; q is exploratory top20, not 255-family",
            "seed": 42,
            "no_production_change": True,
        },
        "factors": [
            {
                "key": k,
                "direction": DIR[k],
                "formula": FORMULA[k],
                "train_ic": factor_ic.get(k),
                "coverage": coverage.get(k),
            }
            for k in KEYS
        ],
        "clusters": rep_meta,
        "baseline": {"ma60": ma_stats},
        "subsets": subset_rows,
        "summary": {
            "tested": len(subset_rows),
            "pass_count": len(passed_masks),
            "pass_masks": passed_masks,
            "pass_reps": passed_reps,
            "decision": "eligible_for_fresh_confirmation_not_production" if passed_masks else "stop_no_tech_cluster_increment",
            "note": "25 classic technical factors -> 8 clusters -> 8 reps -> 255 equal-weight subsets; top20 bootstrap; no production change",
        },
    }

    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== classic technical clusters (npz fast) ===")
    print(f"train={len(train_names)} oos={len(oos_names)} factors={len(KEYS)} reps={len(reps)} subsets={len(subset_rows)}")
    print(f"ma60 T5 quiet OOS={ma_stats['t5_quiet_oos']} n={ma_stats['n_t5_quiet_oos']}; T5 top30 OOS={ma_stats['t5_top30_oos']}")
    for r in rep_meta:
        print(f"  cluster {r['cluster']}: {r['representative']} members={','.join(r['members'])} ic={r['rep_train_ic']} cov={r['rep_coverage']}")
    for s in subset_rows[:12]:
        print(
            f"mask={s['mask']:3d} reps={','.join(s['reps']):45s} "
            f"t5_quiet={s['t5_quiet_oos']} d={s['t5_quiet_delta_oos_pp']} "
            f"ci={s['t5_quiet_ci95_pp']} q={s['q_bh']} pass={s['pass']}"
        )
    print(f"tested={len(subset_rows)} pass={len(passed_masks)}")
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
