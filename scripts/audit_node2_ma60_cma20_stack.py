#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 ma60 + c_ma20 锚定 + 其它簇单因子 λ（离线只读）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_MA60_CMA20_STACK_PREREGISTRATION_20261127.md`

base 冻结为：
    (x_ma60 - 0.5) + 0.1 * (x_cma20_bias - 0.5)
候选：V3 簇 1/2/3/4/5/8/9/10 的 17 个因子（不含簇6）。
本阶段只加一个候选因子并扫 λ；不重新调 base，不组合多个候选。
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
from scripts.audit_node2_full_sample_composite import V3_CACHE  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import (  # noqa: E402
    DATASET_CACHE,
    OOS_START,
    _load_data,
)
from scripts.audit_node2_ma60_anchored_lambda import (  # noqa: E402
    K,
    LAMBDA_GRID,
    PREREG as STAGE1_PREREG,
    PURGE_DAYS,
    RISK_PROXIES,
    _cv_folds,
    _daily_net,
    _daily_precision,
    _daily_rank_ic,
    _guard_oos_boundary,
    _mean_of,
    _oos_stats,
    _pct,
    _select_lambda,
    _sha256_file,
    _sha256_keys,
)
from scripts.audit_node2_single_ranking_lane import INDEX_CACHE, _bench_maps  # noqa: E402
from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

TRAIN_END = "2025-12-31"
BASE_FACTOR = "c_ma20_bias"
BASE_LAMBDA = 0.1
STAGE1_FACTOR = "c_ma60_bias"
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_MA60_CMA20_STACK_PREREGISTRATION_20261127.md"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_ma60_cma20_stack.json"


def _cluster_map() -> dict[str, str]:
    v3 = _load_json(V3_CACHE)
    members = {
        str(lab): list(keys)
        for lab, keys in v3["final"]["cluster_members"].items()
    }
    out: dict[str, str] = {}
    for lab, keys in members.items():
        for key in keys:
            out[key] = lab
    return out


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="ma60+cma20 anchored other-cluster scan")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    if len(WEIGHTED_KEYS) != 47 or len(set(WEIGHTED_KEYS)) != 47:
        raise SystemExit("expected 47 unique factors")
    if BASE_FACTOR not in WEIGHTED_KEYS or STAGE1_FACTOR not in WEIGHTED_KEYS:
        raise SystemExit("missing base/stage1 factor")

    cluster = _cluster_map()
    cluster6 = {k for k, lab in cluster.items() if lab == "6"}
    candidates = [k for k in WEIGHTED_KEYS if k not in cluster6]
    if len(cluster6) != 30 or len(candidates) != 17:
        raise SystemExit(
            f"cluster6={len(cluster6)} candidates={len(candidates)}; expected 30/17"
        )
    if BASE_FACTOR not in cluster6:
        raise SystemExit("base factor is not in cluster6")

    dates, codes, ret, bench, U, x, _regime, days = _load_data()
    if x.shape[1] != len(WEIGHTED_KEYS):
        raise SystemExit(f"factor shape mismatch: {x.shape[1]}")

    train_days = [d for d in days if str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if str(d["date"]) >= OOS_START]
    if not train_days or not oos_days:
        raise SystemExit("empty train/oos")
    cv_days = train_days[:-PURGE_DAYS]
    all_dates = sorted(str(d["date"]) for d in days)
    index_payload = _load_json(INDEX_CACHE)
    calendar_dates = list(_bench_maps(index_payload)["000905.SH"]["dates"])
    boundary = _guard_oos_boundary(
        train_days, cv_days, oos_days, all_dates, calendar_dates
    )
    folds = _cv_folds(cv_days, all_dates, calendar_dates)

    idx = {k: i for i, k in enumerate(WEIGHTED_KEYS)}
    ma_r = x[:, idx[STAGE1_FACTOR]] - 0.5
    base_r = x[:, idx[BASE_FACTOR]] - 0.5
    base = ma_r + BASE_LAMBDA * base_r
    base_all = _daily_precision(base, days, codes)
    base_train = _daily_precision(base, train_days, codes)
    base_oos = _daily_precision(base, oos_days, codes)
    ma_oos = _daily_precision(ma_r, oos_days, codes)

    rows: list[dict[str, Any]] = []
    for key in candidates:
        factor_r = x[:, idx[key]] - 0.5
        parts = {lam: base + lam * factor_r for lam in LAMBDA_GRID}
        selected = _select_lambda(parts, folds, codes)
        lam = selected["lambda_selected"]
        score = parts[lam]
        cand_all = _daily_precision(score, days, codes)
        cand_train = _daily_precision(score, train_days, codes)
        cand_oos = _daily_precision(score, oos_days, codes)
        stats_base = _oos_stats(cand_oos, base_oos)
        stats_ma = _oos_stats(cand_oos, ma_oos)
        rows.append(
            {
                "key": key,
                "cluster": cluster.get(key),
                "risk_proxy": key in RISK_PROXIES,
                "lambda_selected": lam,
                "cv_mean_precision30": selected["cv_mean_precision30"],
                "cv_grid": selected["cv_grid"],
                "cv_selected_folds": selected["cv_grid"].get(str(lam), {}).get("folds", []),
                "full_precision30": _pct(_mean_of(cand_all)),
                "train_precision30": _pct(_mean_of(cand_train)),
                "oos_precision30": _pct(_mean_of(cand_oos)),
                "delta_vs_base_pp": stats_base["mean_pp"],
                "ci95_vs_base_pp": stats_base["ci95_pp"],
                "p_gt0_vs_base": stats_base["p_gt0"],
                "p_lt0_vs_base": stats_base["p_lt0"],
                "delta_vs_ma60_pp": stats_ma["mean_pp"],
                "ci95_vs_ma60_pp": stats_ma["ci95_pp"],
                "n_oos_days": stats_base["n_days"],
                "full_net_pp": _pct(_mean_of(_daily_net(score, days, codes, ret, bench))),
                "oos_net_pp": _pct(_mean_of(_daily_net(score, oos_days, codes, ret, bench))),
                "full_rank_ic": _mean_of(_daily_rank_ic(score, days, U)),
                "oos_rank_ic": _mean_of(_daily_rank_ic(score, oos_days, U)),
            }
        )

    qvals = bh_fdr([r["p_gt0_vs_base"] for r in rows])
    for row, q in zip(rows, qvals):
        row["q_bh_vs_base"] = q
        row["pass"] = bool(
            row["lambda_selected"] is not None
            and row["lambda_selected"] > 0
            and row["delta_vs_base_pp"] is not None
            and row["delta_vs_base_pp"] > 0
            and row["ci95_vs_base_pp"][0] is not None
            and row["ci95_vs_base_pp"][0] > 0
            and q is not None
            and q < 0.10
        )

    rows_sorted = sorted(
        rows,
        key=lambda r: (
            -1e9 if r["delta_vs_base_pp"] is None else -r["delta_vs_base_pp"],
            r["key"],
        ),
    )
    passed = [r["key"] for r in rows if r["pass"]]
    alpha_passed = [r["key"] for r in rows if r["pass"] and not r["risk_proxy"]]
    risk_passed = [r["key"] for r in rows if r["pass"] and r["risk_proxy"]]

    out = {
        "meta": {
            "status": "executed_exploratory",
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": PREREG,
            "stage1_preregistration": STAGE1_PREREG,
            "dataset": str(DATASET_CACHE),
            "dataset_sha256": _sha256_file(DATASET_CACHE),
            "factors_sha256": _sha256_keys(list(WEIGHTED_KEYS)),
            "v3_cache": str(V3_CACHE),
            "k": K,
            "purge_days": PURGE_DAYS,
            "train_start": str(train_days[0]["date"]),
            "train_end": str(train_days[-1]["date"]),
            "train_days_n": len(train_days),
            "oos_start": str(oos_days[0]["date"]),
            "oos_end": str(oos_days[-1]["date"]),
            "oos_days_n": len(oos_days),
            **boundary,
            "base": f"({STAGE1_FACTOR}-0.5) + {BASE_LAMBDA}*({BASE_FACTOR}-0.5)",
            "base_lambda": BASE_LAMBDA,
            "base_factor": BASE_FACTOR,
            "cluster6_n": len(cluster6),
            "n_candidates": len(candidates),
            "candidates": candidates,
            "lambda_grid": list(LAMBDA_GRID),
            "risk_proxies": sorted(RISK_PROXIES),
            "no_production_change": True,
        },
        "boundary": boundary,
        "cv_folds": [
            {k: v for k, v in f.items() if k not in ("train_days_list", "val_days_list")}
            for f in folds
        ],
        "baseline": {
            "full_precision30": _pct(_mean_of(base_all)),
            "train_precision30": _pct(_mean_of(base_train)),
            "oos_precision30": _pct(_mean_of(base_oos)),
            "oos_recall30": _pct(_mean_of(base_oos)),
            "oos_days_n": len(base_oos),
            "ma60_oos_precision30": _pct(_mean_of(ma_oos)),
        },
        "factors": rows_sorted,
        "summary": {
            "tested": len(rows),
            "pass_count": len(passed),
            "pass_factors": passed,
            "alpha_pass_factors": alpha_passed,
            "risk_proxy_pass_factors": risk_passed,
            "decision": (
                "eligible_for_fresh_confirmation_not_production"
                if passed
                else "stop_no_other_cluster_increment"
            ),
            "note": "stage2 exploratory; base c_ma20 selected on same OOS; no production change",
        },
    }

    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== ma60 + c_ma20 anchored other-cluster scan ===")
    print(
        f"train={len(train_days)} cv={boundary['cv_days_n']} "
        f"cv_end={boundary['cv_end']} label_end={boundary['cv_label_end']} "
        f"oos={len(oos_days)}"
    )
    print(
        f"base: full={out['baseline']['full_precision30']} "
        f"oos={out['baseline']['oos_precision30']} | ma60_oos={out['baseline']['ma60_oos_precision30']}"
    )
    print(f"candidates={len(rows)} pass={len(passed)} alpha={alpha_passed} risk={risk_passed}")
    for r in rows_sorted[:15]:
        print(
            f"{r['cluster']:>2s} {r['key']:30s} lam={r['lambda_selected']:<5g} "
            f"cv={r['cv_mean_precision30']} oos={r['oos_precision30']} "
            f"d_base={r['delta_vs_base_pp']} ci={r['ci95_vs_base_pp']} "
            f"q={r['q_bh_vs_base']} pass={r['pass']}"
        )
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
