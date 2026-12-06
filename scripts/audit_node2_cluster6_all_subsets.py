#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 簇6基底 + 其它 8 簇全子集穷举（离线只读）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_CLUSTER6_ALL_SUBSETS_PREREGISTRATION_20261128.md`

2^8 = 256 个子集；等权加法；OOS 全部报告；256 p 一次 BH。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import bh_fdr  # noqa: E402
from scripts.audit_node2_cluster_forward import _cluster_scores  # noqa: E402
from scripts.audit_node2_full_sample_composite import V3_CACHE  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import (  # noqa: E402
    COST,
    DATASET_CACHE,
    OOS_START,
    _load_data,
)
from scripts.audit_node2_ma60_anchored_lambda import (  # noqa: E402
    K,
    PURGE_DAYS,
    _cv_folds,
    _daily_net,
    _daily_precision,
    _daily_rank_ic,
)
from scripts.audit_node2_cluster_forward import _fold_precision  # noqa: E402
from scripts.audit_node2_ma60_anchored_lambda import (  # noqa: E402
    _guard_oos_boundary,
    _mean_of,
    _oos_stats,
    _pct,
    _sha256_file,
    _sha256_keys,
)
from scripts.audit_node2_single_ranking_lane import INDEX_CACHE, _bench_maps  # noqa: E402
from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

TRAIN_END = "2025-12-31"
BASE_CLUSTER = "6"
CANDIDATES = ("1", "2", "3", "4", "5", "8", "9", "10")
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_CLUSTER6_ALL_SUBSETS_PREREGISTRATION_20261128.md"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_cluster6_all_subsets.json"


def _all_clusters() -> dict[str, list[str]]:
    v3 = _load_json(V3_CACHE)
    return {
        str(lab): list(keys)
        for lab, keys in v3["final"]["cluster_members"].items()
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="cluster6 base all-subsets")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    if len(WEIGHTED_KEYS) != 47:
        raise SystemExit("expected 47 factors")

    dates, codes, ret, bench, U, x, _regime, days = _load_data()
    train_days = [d for d in days if str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if str(d["date"]) >= OOS_START]
    if not train_days or not oos_days:
        raise SystemExit("empty train/oos")
    train_fit_days = train_days[:-PURGE_DAYS]
    cv_days = train_days[:-PURGE_DAYS]
    all_dates = sorted(str(d["date"]) for d in days)
    index_payload = _load_json(INDEX_CACHE)
    calendar_dates = list(_bench_maps(index_payload)["000905.SH"]["dates"])
    boundary = _guard_oos_boundary(
        train_days, cv_days, oos_days, all_dates, calendar_dates
    )
    folds = _cv_folds(cv_days, all_dates, calendar_dates)

    members = _all_clusters()
    if set(members) != {"1", "2", "3", "4", "5", "6", "8", "9", "10"}:
        raise SystemExit(f"unexpected clusters: {sorted(members)}")
    train_rows = np.concatenate([d["rows"] for d in train_fit_days]).astype(int)
    cluster_scores, cluster_meta = _cluster_scores(x, train_rows, members)
    base = cluster_scores[BASE_CLUSTER]
    ma60 = x[:, WEIGHTED_KEYS.index("c_ma60_bias")] - 0.5

    base_oos = _daily_precision(base, oos_days, codes)
    base_full = _daily_precision(base, days, codes)
    base_train = _daily_precision(base, train_days, codes)
    ma_oos = _daily_precision(ma60, oos_days, codes)
    ma_full = _daily_precision(ma60, days, codes)
    ma_train = _daily_precision(ma60, train_days, codes)

    subsets: list[dict[str, Any]] = []
    for mask in range(1 << len(CANDIDATES)):
        selected = [c for i, c in enumerate(CANDIDATES) if mask & (1 << i)]
        score = base.copy()
        for c in selected:
            score += cluster_scores[c]
        cv_folds = _fold_precision(score, folds, codes)
        cv_mean = mean(cv_folds) if cv_folds else None
        oos = _daily_precision(score, oos_days, codes)
        stats = _oos_stats(oos, base_oos)
        stats_ma = _oos_stats(oos, ma_oos)
        subsets.append(
            {
                "mask": mask,
                "clusters": selected,
                "n_clusters": len(selected),
                "cv_mean_precision30": _pct(cv_mean),
                "full_precision30": _pct(_mean_of(_daily_precision(score, days, codes))),
                "train_precision30": _pct(_mean_of(_daily_precision(score, train_days, codes))),
                "oos_precision30": _pct(_mean_of(oos)),
                "delta_vs_cluster6_pp": stats["mean_pp"],
                "ci95_vs_cluster6_pp": stats["ci95_pp"],
                "p_gt0_vs_cluster6": stats["p_gt0"],
                "p_lt0_vs_cluster6": stats["p_lt0"],
                "delta_vs_ma60_pp": stats_ma["mean_pp"],
                "ci95_vs_ma60_pp": stats_ma["ci95_pp"],
                "p_gt0_vs_ma60": stats_ma["p_gt0"],
                "n_oos_days": stats["n_days"],
                "full_net_pp": _pct(_mean_of(_daily_net(score, days, codes, ret, bench))),
                "oos_net_pp": _pct(_mean_of(_daily_net(score, oos_days, codes, ret, bench))),
                "full_rank_ic": _mean_of(_daily_rank_ic(score, days, U)),
                "oos_rank_ic": _mean_of(_daily_rank_ic(score, oos_days, U)),
            }
        )

    qs = bh_fdr([s["p_gt0_vs_cluster6"] for s in subsets])
    for s, q in zip(subsets, qs):
        s["q_bh_vs_cluster6"] = q
        s["pass"] = bool(
            s["delta_vs_cluster6_pp"] is not None
            and s["delta_vs_cluster6_pp"] > 0
            and s["ci95_vs_cluster6_pp"][0] is not None
            and s["ci95_vs_cluster6_pp"][0] > 0
            and q is not None
            and q < 0.10
        )

    subsets.sort(
        key=lambda s: (
            -1e9 if s["delta_vs_cluster6_pp"] is None else -s["delta_vs_cluster6_pp"],
            s["mask"],
        )
    )
    passed = [s["clusters"] for s in subsets if s["pass"]]

    out = {
        "meta": {
            "status": "executed_exploratory",
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": PREREG,
            "dataset": str(DATASET_CACHE),
            "dataset_sha256": _sha256_file(DATASET_CACHE),
            "factors_sha256": _sha256_keys(list(WEIGHTED_KEYS)),
            "k": K,
            "purge_days": PURGE_DAYS,
            "train_start": str(train_days[0]["date"]),
            "train_end": str(train_days[-1]["date"]),
            "train_days_n": len(train_days),
            "train_fit_days_n": len(train_fit_days),
            "oos_start": str(oos_days[0]["date"]),
            "oos_end": str(oos_days[-1]["date"]),
            "oos_days_n": len(oos_days),
            **boundary,
            "base_cluster": BASE_CLUSTER,
            "candidates": list(CANDIDATES),
            "n_subsets": 1 << len(CANDIDATES),
            "pca_fit_days": len(train_fit_days),
            "transductive_unsupervised_preprocessing": True,
            "no_production_change": True,
        },
        "boundary": boundary,
        "clusters": sorted(
            [
                {
                    "cluster": m["cluster"],
                    "n_members": m["n_members"],
                    "members": m["members"],
                    "sign": m["sign"],
                    "top_loadings": m["top_loadings"],
                }
                for m in cluster_meta
            ],
            key=lambda z: int(z["cluster"]),
        ),
        "baseline": {
            "cluster6": {
                "full_precision30": _pct(_mean_of(base_full)),
                "train_precision30": _pct(_mean_of(base_train)),
                "oos_precision30": _pct(_mean_of(base_oos)),
                "oos_recall30": _pct(_mean_of(base_oos)),
            },
            "ma60": {
                "full_precision30": _pct(_mean_of(ma_full)),
                "train_precision30": _pct(_mean_of(ma_train)),
                "oos_precision30": _pct(_mean_of(ma_oos)),
                "oos_recall30": _pct(_mean_of(ma_oos)),
            },
        },
        "subsets": subsets,
        "summary": {
            "tested": len(subsets),
            "pass_count": len(passed),
            "pass_clusters": passed,
            "decision": (
                "eligible_for_fresh_confirmation_not_production"
                if passed
                else "stop_no_subset_increment"
            ),
            "note": "256 equal-weight subsets; BH; transductive unsupervised preprocessing; exploratory; no production change",
        },
    }

    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== cluster6 base all-subsets ===")
    print(
        f"train={len(train_days)} fit={len(train_fit_days)} cv={boundary['cv_days_n']} "
        f"cv_end={boundary['cv_end']} label_end={boundary['cv_label_end']} oos={len(oos_days)}"
    )
    print(
        f"cluster6 oos={out['baseline']['cluster6']['oos_precision30']} "
        f"ma60 oos={out['baseline']['ma60']['oos_precision30']}"
    )
    print(f"tested={len(subsets)} pass={len(passed)}")
    for s in subsets[:12]:
        print(
            f"mask={s['mask']:3d} clusters={','.join(s['clusters']) or '-':20s} "
            f"cv={s['cv_mean_precision30']} oos={s['oos_precision30']} "
            f"d={s['delta_vs_cluster6_pp']} ci={s['ci95_vs_cluster6_pp']} "
            f"q={s['q_bh_vs_cluster6']} pass={s['pass']}"
        )
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
