#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 ma60 锚定 + 单因子 λ 扫描（离线只读）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_MA60_ANCHORED_SINGLE_FACTOR_PREREGISTRATION_20261127.md`

口径：
- 主 target：U5 top30（每日 30 个正例）；
- score(λ) = (x_ma60 - 0.5) + λ * (x_f - 0.5)，λ>=0；
- CV 只在 `train_days[:-5]`（351 日）上选 λ；最后 5 个训练日因 T+5 标签
  伸入 2026 OOS 而整体排除；
- OOS 只跑每个因子 CV 冻结的 λ，不扫 λ；
- 47 个因子一次 BH-FDR；不拟合模型，不接 S/T，不写生产。

边界说明：
- CV 的 T+5 标签末端以 `000905.SH` 指数日历为准，并与 valid-U5-day 索引
  交叉一致；两者不一致直接 fail。
- 该断言依赖 CV 边界附近没有无效 U5 日；数据集更新后若新增无效日，
  需要重新核对，不能假定当前结果自动成立。

用法：
    D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe \
        scripts/audit_node2_ma60_anchored_lambda.py \
        --json data/_replay/node2_ma60_anchored_lambda.json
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
from scipy.stats import spearmanr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import bh_fdr, block_bootstrap_stats  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import (  # noqa: E402
    COST,
    DATASET_CACHE,
    OOS_START,
    _load_data,
)
from scripts.audit_node2_single_ranking_lane import INDEX_CACHE, _bench_maps  # noqa: E402
from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.backtest_node2_v2 import _load_json  # noqa: E402

K = 30
PURGE_DAYS = 5
TRAIN_END = "2025-12-31"
CV_FRACS = (0.40, 0.55, 0.70, 0.85)
CV_VAL_FRAC = 0.15
LAMBDA_GRID = (0.0, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0)
RISK_PROXIES = frozenset(("b_vol20", "c_atr14_pct"))
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_MA60_ANCHORED_SINGLE_FACTOR_PREREGISTRATION_20261127.md"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_ma60_anchored_lambda.json"


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sha256_keys(keys: list[str]) -> str:
    return hashlib.sha256("\n".join(keys).encode("utf-8")).hexdigest()


def _pct(value: Optional[float], ndigits: int = 3) -> Optional[float]:
    if value is None or not np.isfinite(value):
        return None
    return round(float(value) * 100.0, ndigits)


def _mean(values: list[Optional[float]]) -> Optional[float]:
    vals = [float(v) for v in values if v is not None and np.isfinite(v)]
    return float(mean(vals)) if vals else None


def _top_rows(score: np.ndarray, day: dict[str, Any], codes: np.ndarray) -> np.ndarray:
    """按 score 降序取 top K；并列按 code 升序（预注册口径）。"""
    rows = day["rows"]
    vals = score[rows]
    order = np.lexsort((codes[rows], -vals))[:K]
    return rows[order]


def _daily_precision(
    score: np.ndarray,
    days: list[dict[str, Any]],
    codes: np.ndarray,
) -> dict[str, float]:
    out: dict[str, float] = {}
    for day in days:
        if len(day["rows"]) < K:
            continue
        y_set: set[int] = day["y_set"]
        top = _top_rows(score, day, codes)
        hit = sum(1 for i in top.tolist() if int(i) in y_set)
        out[str(day["date"])] = hit / float(K)
    return out


def _daily_net(
    score: np.ndarray,
    days: list[dict[str, Any]],
    codes: np.ndarray,
    ret: np.ndarray,
    bench: np.ndarray,
) -> dict[str, float]:
    out: dict[str, float] = {}
    for day in days:
        if len(day["rows"]) < K:
            continue
        top = _top_rows(score, day, codes)
        vals = [
            float(ret[i] - bench[i] - COST)
            for i in top.tolist()
            if np.isfinite(ret[i]) and np.isfinite(bench[i])
        ]
        if vals:
            out[str(day["date"])] = float(mean(vals))
    return out


def _daily_rank_ic(
    score: np.ndarray,
    days: list[dict[str, Any]],
    U: np.ndarray,
) -> dict[str, float]:
    out: dict[str, float] = {}
    for day in days:
        rows = day["rows"]
        vals = score[rows]
        ok = np.isfinite(vals) & np.isfinite(U[rows])
        if int(ok.sum()) < 3 or np.unique(vals[ok]).size < 2:
            continue
        rho = spearmanr(vals[ok], U[rows][ok]).correlation
        if np.isfinite(rho):
            out[str(day["date"])] = float(rho)
    return out


def _mean_of(daily: dict[str, float], dates: Optional[set[str]] = None) -> Optional[float]:
    vals = [v for d, v in daily.items() if dates is None or d in dates]
    return float(mean(vals)) if vals else None


def _summ_precision(daily: dict[str, float]) -> dict[str, Any]:
    return {
        "days": len(daily),
        "precision30": _pct(_mean_of(daily)),
        "recall30": _pct(_mean_of(daily)),  # U5 每日 30 个正例；同日 precision=recall
    }


def _cv_folds(
    cv_days: list[dict[str, Any]],
    all_dates: list[str],
    calendar_dates: list[str],
) -> list[dict[str, Any]]:
    """4 折；训练末端 purge 5；验证标签末端必须 <= 2025-12-31。

    T+5 标签末端以 000905.SH 指数日历为准；同时要求与 valid-U5-day 索引
    交叉一致。若未来数据集新增无效日导致两者不一致，直接 fail。
    """
    n = len(cv_days)
    date_index = {d: i for i, d in enumerate(all_dates)}
    cal_index = {d: i for i, d in enumerate(calendar_dates)}
    folds: list[dict[str, Any]] = []
    for frac in CV_FRACS:
        cut = int(round(n * frac))
        end = min(n, int(round(n * (frac + CV_VAL_FRAC))))
        tr_end = max(0, cut - PURGE_DAYS)
        tr_days = cv_days[:tr_end]
        val_days = cv_days[cut:end]
        if len(tr_days) < 20 or not val_days:
            continue
        val_last = str(val_days[-1]["date"])
        idx = date_index.get(val_last)
        cidx = cal_index.get(val_last)
        if idx is None or idx + 5 >= len(all_dates):
            raise SystemExit(f"cannot resolve valid-day T+5 for {val_last}")
        if cidx is None or cidx + 5 >= len(calendar_dates):
            raise SystemExit(f"cannot resolve calendar T+5 for {val_last}")
        valid_label_end = all_dates[idx + 5]
        label_end = calendar_dates[cidx + 5]
        if valid_label_end != label_end:
            raise SystemExit(
                f"calendar/valid-day T+5 mismatch at {val_last}: "
                f"valid={valid_label_end} calendar={label_end}"
            )
        if label_end > TRAIN_END:
            raise SystemExit(
                f"CV label boundary leak: val_last={val_last} label_end={label_end} "
                f"> TRAIN_END={TRAIN_END}"
            )
        if any(str(d["date"]) >= OOS_START for d in val_days):
            raise SystemExit(f"CV validation contains OOS date at {val_last}")
        folds.append(
            {
                "cut": cut,
                "val_end": end,
                "train_start": str(tr_days[0]["date"]),
                "train_end": str(tr_days[-1]["date"]),
                "train_days": len(tr_days),
                "val_start": str(val_days[0]["date"]),
                "val_end_date": val_last,
                "val_days": len(val_days),
                "val_label_end": label_end,
                "val_label_end_valid": valid_label_end,
                "train_days_list": tr_days,
                "val_days_list": val_days,
            }
        )
    if not folds:
        raise SystemExit("no CV folds")
    return folds


def _select_lambda(
    score_parts: dict[float, np.ndarray],
    folds: list[dict[str, Any]],
    codes: np.ndarray,
) -> dict[str, Any]:
    """CV 逐日均值选 λ；并列取较小 λ。"""
    grid: dict[str, Any] = {}
    for lam, score in score_parts.items():
        fold_prec: list[dict[str, Any]] = []
        daily_all: list[float] = []
        for fold in folds:
            daily = _daily_precision(score, fold["val_days_list"], codes)
            vals = list(daily.values())
            fold_prec.append(
                {
                    "val_start": fold["val_start"],
                    "val_end": fold["val_end_date"],
                    "val_days": fold["val_days"],
                    "precision30": _pct(_mean(vals)),
                }
            )
            daily_all.extend(vals)
        grid[str(lam)] = {
            "mean_precision30": _pct(_mean(daily_all)),
            "folds": fold_prec,
        }
    valid = [
        (float(lam), rec["mean_precision30"])
        for lam, rec in grid.items()
        if rec["mean_precision30"] is not None
    ]
    if not valid:
        raise SystemExit("no valid CV lambda")
    # 最大值；相等时 smaller λ
    chosen, chosen_mean = max(valid, key=lambda t: (t[1], -t[0]))
    return {
        "lambda_selected": chosen,
        "cv_mean_precision30": chosen_mean,
        "cv_grid": grid,
    }


def _find_factor_lambda(
    ma_r: np.ndarray,
    factor_r: np.ndarray,
    *,
    folds: list[dict[str, Any]],
    codes: np.ndarray,
) -> tuple[dict[str, Any], np.ndarray]:
    parts = {lam: ma_r + lam * factor_r for lam in LAMBDA_GRID}
    selected = _select_lambda(parts, folds, codes)
    return selected, parts[selected["lambda_selected"]]


def _oos_stats(
    cand_daily: dict[str, float],
    base_daily: dict[str, float],
) -> dict[str, Any]:
    dates = sorted(set(cand_daily) & set(base_daily))
    if not dates:
        return {
            "mean_pp": None,
            "ci95_pp": [None, None],
            "p_gt0": None,
            "p_lt0": None,
            "n_days": 0,
        }
    diffs = {d: [cand_daily[d] - base_daily[d]] for d in dates}
    stats = block_bootstrap_stats(diffs, block_len=5, n_bootstrap=2000, seed=42)
    return {
        "mean_pp": _pct(stats["mean"]),
        "ci95_pp": [_pct(stats["ci95"][0]), _pct(stats["ci95"][1])],
        "p_gt0": stats["p_gt0"],
        "p_lt0": stats["p_lt0"],
        "n_days": stats["n_days"],
        "block_len": stats["block_len"],
    }


def _guard_oos_boundary(
    train_days: list[dict[str, Any]],
    cv_days: list[dict[str, Any]],
    oos_days: list[dict[str, Any]],
    all_dates: list[str],
    calendar_dates: list[str],
) -> dict[str, Any]:
    if not train_days or not cv_days or not oos_days:
        raise SystemExit("empty train/cv/oos")
    if any(str(d["date"]) >= OOS_START for d in cv_days):
        raise SystemExit("cv_days contains OOS date")
    if any(str(d["date"]) > TRAIN_END for d in train_days):
        raise SystemExit("train_days contains date after TRAIN_END")
    if str(cv_days[-1]["date"]) != str(train_days[-PURGE_DAYS - 1]["date"]):
        raise SystemExit("cv_days must equal train_days[:-5]")
    date_index = {d: i for i, d in enumerate(all_dates)}
    cal_index = {d: i for i, d in enumerate(calendar_dates)}
    cv_end = str(cv_days[-1]["date"])
    idx = date_index.get(cv_end)
    cidx = cal_index.get(cv_end)
    if idx is None or idx + 5 >= len(all_dates):
        raise SystemExit("cannot resolve valid-day cv label end")
    if cidx is None or cidx + 5 >= len(calendar_dates):
        raise SystemExit("cannot resolve calendar cv label end")
    cv_label_end = calendar_dates[cidx + 5]
    cv_label_end_valid = all_dates[idx + 5]
    if cv_label_end != cv_label_end_valid:
        raise SystemExit(
            f"calendar/valid-day cv label mismatch: calendar={cv_label_end} "
            f"valid={cv_label_end_valid}"
        )
    if cv_label_end > TRAIN_END:
        raise SystemExit(f"cv label end {cv_label_end} > {TRAIN_END}")
    if any(str(d["date"]) < OOS_START for d in oos_days):
        raise SystemExit("oos_days contains pre-OOS date")
    return {
        "cv_start": str(cv_days[0]["date"]),
        "cv_end": cv_end,
        "cv_days_n": len(cv_days),
        "cv_label_end": cv_label_end,
        "cv_label_end_valid": cv_label_end_valid,
        "calendar_source": "000905.SH index dates",
        "calendar_days_n": len(calendar_dates),
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="ma60 anchored single-factor lambda scan")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    if len(WEIGHTED_KEYS) != 47:
        raise SystemExit(f"expected 47 factors, got {len(WEIGHTED_KEYS)}")
    if len(set(WEIGHTED_KEYS)) != len(WEIGHTED_KEYS):
        raise SystemExit("duplicate factor keys")
    if "c_ma60_bias" not in WEIGHTED_KEYS:
        raise SystemExit("missing c_ma60_bias")

    dates, codes, ret, bench, U, x, _regime, days = _load_data()
    if x.shape[1] != len(WEIGHTED_KEYS):
        raise SystemExit(f"factor shape mismatch: {x.shape[1]} vs {len(WEIGHTED_KEYS)}")

    train_days = [d for d in days if str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if str(d["date"]) >= OOS_START]
    if not train_days or not oos_days:
        raise SystemExit("empty train/oos days")
    if len(train_days) <= PURGE_DAYS:
        raise SystemExit("train too short for purge")
    cv_days = train_days[:-PURGE_DAYS]
    all_dates = sorted(str(d["date"]) for d in days)
    index_payload = _load_json(INDEX_CACHE)
    calendar_dates = list(_bench_maps(index_payload)["000905.SH"]["dates"])
    boundary = _guard_oos_boundary(
        train_days, cv_days, oos_days, all_dates, calendar_dates
    )
    folds = _cv_folds(cv_days, all_dates, calendar_dates)

    i_ma = WEIGHTED_KEYS.index("c_ma60_bias")
    ma_r = x[:, i_ma] - 0.5
    baseline_all = _daily_precision(ma_r, days, codes)
    baseline_train = _daily_precision(ma_r, train_days, codes)
    baseline_oos = _daily_precision(ma_r, oos_days, codes)

    rows: list[dict[str, Any]] = []
    for fi, key in enumerate(WEIGHTED_KEYS):
        factor_r = x[:, fi] - 0.5
        selected, score = _find_factor_lambda(
            ma_r, factor_r, folds=folds, codes=codes
        )
        lam = selected["lambda_selected"]
        cand_all = _daily_precision(score, days, codes)
        cand_train = _daily_precision(score, train_days, codes)
        cand_oos = _daily_precision(score, oos_days, codes)
        stats = _oos_stats(cand_oos, baseline_oos)
        rows.append(
            {
                "key": key,
                "risk_proxy": key in RISK_PROXIES,
                "lambda_selected": lam,
                "cv_mean_precision30": selected["cv_mean_precision30"],
                "cv_grid": selected["cv_grid"],
                "cv_selected_folds": selected["cv_grid"].get(str(lam), {}).get("folds", []),
                "full_precision30": _pct(_mean_of(cand_all)),
                "train_precision30": _pct(_mean_of(cand_train)),
                "oos_precision30": _pct(_mean_of(cand_oos)),
                "oos_recall30": _pct(_mean_of(cand_oos)),
                "delta_oos_pp": stats["mean_pp"],
                "ci95_pp": stats["ci95_pp"],
                "p_gt0": stats["p_gt0"],
                "p_lt0": stats["p_lt0"],
                "n_oos_days": stats["n_days"],
                "full_net_pp": _pct(_mean_of(_daily_net(score, days, codes, ret, bench))),
                "oos_net_pp": _pct(_mean_of(_daily_net(score, oos_days, codes, ret, bench))),
                "full_rank_ic": _mean_of(_daily_rank_ic(score, days, U)),
                "oos_rank_ic": _mean_of(_daily_rank_ic(score, oos_days, U)),
            }
        )

    pvals = [r["p_gt0"] for r in rows]
    qvals = bh_fdr(pvals)
    for row, q in zip(rows, qvals):
        row["q_bh"] = q
        row["pass"] = bool(
            row["lambda_selected"] is not None
            and row["lambda_selected"] > 0
            and row["delta_oos_pp"] is not None
            and row["delta_oos_pp"] > 0
            and row["ci95_pp"][0] is not None
            and row["ci95_pp"][0] > 0
            and q is not None
            and q < 0.10
        )

    rows_sorted = sorted(
        rows,
        key=lambda r: (
            -1e9 if r["delta_oos_pp"] is None else -r["delta_oos_pp"],
            r["key"],
        ),
    )
    passed = [r["key"] for r in rows if r["pass"]]
    risk_passed = [r["key"] for r in rows if r["pass"] and r["risk_proxy"]]
    alpha_passed = [r["key"] for r in rows if r["pass"] and not r["risk_proxy"]]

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
            "oos_start": str(oos_days[0]["date"]),
            "oos_end": str(oos_days[-1]["date"]),
            "oos_days_n": len(oos_days),
            **boundary,
            "lambda_grid": list(LAMBDA_GRID),
            "n_factors": len(WEIGHTED_KEYS),
            "risk_proxies": sorted(RISK_PROXIES),
            "method": "ma60 anchored: (x_ma60-0.5) + lambda*(x_factor-0.5)",
            "selection": "CV mean daily precision@30 on cv_days; tie smaller lambda",
            "oos_inference": "daily paired precision delta vs ma60; block bootstrap 5/2000/42; BH 47",
            "no_production_change": True,
        },
        "boundary": boundary,
        "cv_folds": [
            {k: v for k, v in f.items() if k not in ("train_days_list", "val_days_list")}
            for f in folds
        ],
        "baseline": {
            "full_precision30": _pct(_mean_of(baseline_all)),
            "train_precision30": _pct(_mean_of(baseline_train)),
            "oos_precision30": _pct(_mean_of(baseline_oos)),
            "oos_recall30": _pct(_mean_of(baseline_oos)),
            "oos_days_n": len(baseline_oos),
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
                else "stop_no_anchored_single_factor_increment"
            ),
            "note": "offline exploratory; 2026 already observed; no production change",
        },
    }

    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== ma60 anchored single-factor lambda scan ===")
    print(
        f"train={len(train_days)} cv={boundary['cv_days_n']} "
        f"cv_end={boundary['cv_end']} label_end={boundary['cv_label_end']} "
        f"oos={len(oos_days)}"
    )
    print(
        f"baseline ma60: full={out['baseline']['full_precision30']} "
        f"oos={out['baseline']['oos_precision30']}"
    )
    print(f"tested={len(rows)} pass={len(passed)} "
          f"alpha_pass={alpha_passed} risk_pass={risk_passed}")
    for r in rows_sorted[:15]:
        print(
            f"{r['key']:30s} lam={r['lambda_selected']:<5g} "
            f"cv={r['cv_mean_precision30']} oos={r['oos_precision30']} "
            f"d={r['delta_oos_pp']} ci={r['ci95_pp']} q={r['q_bh']} "
            f"pass={r['pass']}"
        )
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
