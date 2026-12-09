#!/usr/bin/env python
# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Node 2 监督模型探针：52 因子 → logistic / HGB，净化扩张窗 CV + 末端 OOS。

预注册（先于运行冻结）：
`docs/got/archive/node2_node6/GOT_NODE2_MODEL_PROBE_PREREGISTRATION_20261117.md`

只读离线；不写生产；只消费 board_ohlcv_cache。回答 H1/H2/H3：
- H1 信息天花板：CV≈随机，in-sample 也不高；
- H2 方法太弱：CV 有抬升，但 OOS 仍须过闸；
- H3 过拟合：in-sample 高、CV/OOS 崩。

主判据：末端 OOS 的 recall@30 逐日配对差 vs 同日基线，block CI95 下界>0
且两个主臂 BH-FDR q<0.10。OOS 不参与选参；16 组 HGB 只按 CV 选超参。

用法：
    python scripts/audit_node2_model_probe.py \
        --json data/_replay/node2_model_probe.json
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any, Optional

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sklearn.ensemble import HistGradientBoostingClassifier  # noqa: E402
from sklearn.linear_model import LogisticRegression  # noqa: E402
from sklearn.metrics import roc_auc_score  # noqa: E402
from sklearn.preprocessing import StandardScaler  # noqa: E402

from src.got.backtest_discipline import bh_fdr  # noqa: E402
from src.got.nodes.aggregator import PRE_RANK_K, AggregatorNode  # noqa: E402

from scripts.audit_node2_b_residual import (  # noqa: E402
    RESIDUAL_KEYS,
    RESIDUAL_SPECS,
    _daily_value,
    compute_board_residual,
)
from scripts.audit_node2_factor_ceiling import (  # noqa: E402
    BURST_THRESHOLD,
    FACTOR_KEYS,
    FACTOR_SPECS,
    K_DEFAULT,
    MIN_BARS,
    N_BOOTSTRAP_DEFAULT,
    QUIET_THRESHOLD,
    _family_of,
    _has_burst,
    _midrank_pct,
    _stats,
    compute_board_factors,
)
from scripts.backtest_node2_v2 import OhlcvCache, _load_json, spearman  # noqa: E402
from scripts.backtest_node2_v2_universe import OHLCV_CACHE  # noqa: E402
from scripts.phase5_extended_audit import _features_at  # noqa: E402

# ── 冻结契约 ────────────────────────────────────────────────────────────

FEATURE_SPECS = tuple(FACTOR_SPECS) + tuple(RESIDUAL_SPECS)
FEATURE_KEYS = tuple(spec.key for spec in FEATURE_SPECS)
FEATURE_INDEX = {key: i for i, key in enumerate(FEATURE_KEYS)}
assert len(FEATURE_KEYS) == 52, f"expected 52 features, got {len(FEATURE_KEYS)}"
assert len(set(FEATURE_KEYS)) == len(FEATURE_KEYS)
assert len(FACTOR_KEYS) == 41 and len(RESIDUAL_KEYS) == 11

OOS_START = "2026-08-01"
INITIAL_TRAIN = 252
N_FOLDS = 5
EMBARGO_DAYS = 5
MIN_UNIVERSE = 20
TOP_K = K_DEFAULT  # 30
RANDOM_RECALL = 0.085
SEED = 20261117

HGB_GRID: tuple[dict[str, Any], ...] = tuple(
    {
        "max_depth": depth,
        "max_leaf_nodes": leaves,
        "learning_rate": lr,
        "max_iter": iters,
        "min_samples_leaf": 50,
        "l2_regularization": 0.0,
        "early_stopping": False,
        "random_state": SEED,
    }
    for depth in (3, 5)
    for leaves in (15, 31)
    for lr in (0.05, 0.1)
    for iters in (200, 400)
)
assert len(HGB_GRID) == 16


@dataclass(frozen=True)
class Fold:
    train_days: tuple[str, ...]
    test_days: tuple[str, ...]
    test_start: int
    test_end: int


# ── 纯函数（测试覆盖）──────────────────────────────────────────────────

def _unique_days(days: list[str]) -> list[str]:
    return sorted(dict.fromkeys(days))


def purged_folds(
    days: list[str],
    *,
    initial_train: int = INITIAL_TRAIN,
    n_folds: int = N_FOLDS,
    embargo: int = EMBARGO_DAYS,
) -> list[Fold]:
    """扩张窗折；训练日 T+5 label exit 严格早于测试首日。

    训练集止于 test_start - embargo - 1（索引），即 test_start 前 5 个交易日
    全部排除。第一折训练长度 = initial_train。
    """
    days = _unique_days(days)
    n = len(days)
    first_test = initial_train + embargo
    if n - first_test < n_folds:
        raise ValueError(
            f"CV 日不足：n={n}, first_test={first_test}, n_folds={n_folds}"
        )
    fold_size = (n - first_test) // n_folds
    if fold_size <= 0:
        raise ValueError("fold_size <= 0")
    folds: list[Fold] = []
    for i in range(n_folds):
        test_start = first_test + i * fold_size
        test_end = n if i == n_folds - 1 else first_test + (i + 1) * fold_size
        train_end = test_start - embargo
        if train_end <= 0 or test_end <= test_start:
            raise ValueError("empty fold")
        folds.append(
            Fold(
                train_days=tuple(days[:train_end]),
                test_days=tuple(days[test_start:test_end]),
                test_start=test_start,
                test_end=test_end,
            )
        )
    return folds


def temporal_split(days: list[str], oos_start: str = OOS_START) -> dict[str, list[str]]:
    """CV / 边界 embargo / 末端 OOS；CV 最后 5 日不进评估/选参/拟合。"""
    days = _unique_days(days)
    oos_idx = next((i for i, d in enumerate(days) if d >= oos_start), None)
    if oos_idx is None:
        raise ValueError(f"没有 OOS 日：{oos_start}")
    if oos_idx < EMBARGO_DAYS + 1:
        raise ValueError("CV 过短")
    cv_end = oos_idx - EMBARGO_DAYS - 1  # 最后训练日索引
    return {
        "cv_days": days[: cv_end + 1],
        "boundary_embargo": days[cv_end + 1 : oos_idx],
        "oos_days": days[oos_idx:],
    }


def balanced_weights(y: np.ndarray) -> np.ndarray:
    """类别平衡权重；空类返回全 1 以免除零。"""
    y = np.asarray(y, dtype=int)
    n = len(y)
    pos = int(y.sum())
    neg = n - pos
    if pos == 0 or neg == 0:
        return np.ones(n, dtype=float)
    return np.where(y == 1, n / (2.0 * pos), n / (2.0 * neg))


def _row_indices(day_slices: dict[str, tuple[int, int]], days: list[str]) -> np.ndarray:
    chunks = [np.arange(*day_slices[d]) for d in days if d in day_slices]
    if not chunks:
        return np.array([], dtype=int)
    return np.concatenate(chunks)


def _top_recall(
    scores: np.ndarray,
    codes: list[str],
    y: np.ndarray,
    *,
    k: int = TOP_K,
) -> Optional[float]:
    if len(codes) == 0:
        return None
    positives = {codes[i] for i in range(len(codes)) if int(y[i]) == 1}
    if not (1 <= len(positives) <= k):
        return None
    order = sorted(range(len(codes)), key=lambda i: (-float(scores[i]), codes[i]))[:k]
    hit = sum(1 for i in order if codes[i] in positives)
    return hit / len(positives)


def _day_codes(
    day_slices: dict[str, tuple[int, int]],
    meta_codes: list[str],
    day: str,
) -> tuple[int, int]:
    return day_slices[day]


def _slice(day_slices: dict[str, tuple[int, int]], day: str) -> slice:
    lo, hi = day_slices[day]
    return slice(lo, hi)


def _metrics_for_predictions(
    pred: np.ndarray,
    days: list[str],
    day_slices: dict[str, tuple[int, int]],
    meta_codes: list[str],
    y: np.ndarray,
    ret: np.ndarray,
    day_bench: dict[str, float],
    *,
    k: int = TOP_K,
) -> dict[str, Any]:
    """逐日 recall/IC/top5 + pooled AUC；只在有完整预测的日计入。"""
    recall_by_day: dict[str, float] = {}
    ic_by_day: dict[str, float] = {}
    top5_by_day: dict[str, float] = {}
    y_all: list[int] = []
    p_all: list[float] = []
    for day in days:
        lo, hi = day_slices[day]
        p = np.asarray(pred[lo:hi], dtype=float)
        if len(p) == 0 or not np.all(np.isfinite(p)):
            continue
        yy = y[lo:hi]
        rr = ret[lo:hi]
        cc = meta_codes[lo:hi]
        rec = _top_recall(p, cc, yy, k=k)
        if rec is not None:
            recall_by_day[day] = rec
        pairs = [(float(p[i]), float(rr[i])) for i in range(len(p)) if np.isfinite(rr[i])]
        if len(pairs) >= 10:
            ic = spearman([x[0] for x in pairs], [x[1] for x in pairs])
            if ic is not None:
                ic_by_day[day] = ic
        order = sorted(range(len(cc)), key=lambda i: (-float(p[i]), cc[i]))[:5]
        if order:
            top5_by_day[day] = mean(float(rr[i]) for i in order) - day_bench.get(day, 0.0)
        y_all.extend(int(v) for v in yy)
        p_all.extend(float(v) for v in p)
    auc: Optional[float] = None
    if y_all and 0 < sum(y_all) < len(y_all) and len(set(y_all)) == 2:
        auc = float(roc_auc_score(y_all, p_all))
    return {
        "recall_by_day": recall_by_day,
        "ic_by_day": ic_by_day,
        "top5_by_day": top5_by_day,
        "auc": auc,
        "n_days": len(days),
        "n_rows": len(y_all),
        "positive_rows": int(sum(y_all)),
    }


def _fit_logistic(X: np.ndarray, y: np.ndarray):
    scaler = StandardScaler()
    xt = scaler.fit_transform(X)
    model = LogisticRegression(
        C=1.0,
        class_weight="balanced",
        solver="lbfgs",
        max_iter=2000,
        random_state=SEED,
    )
    model.fit(xt, y)
    return lambda x: model.predict_proba(scaler.transform(x))[:, 1]


def _fit_hgb(X: np.ndarray, y: np.ndarray, params: dict[str, Any]):
    model = HistGradientBoostingClassifier(**params)
    model.fit(X, y, sample_weight=balanced_weights(y))
    return lambda x: model.predict_proba(x)[:, 1]


def _select_hgb(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """只用 CV 指标选参；不读取 OOS。"""
    def key(c: dict[str, Any]):
        p = c["params"]
        return (
            -float(c["cv_recall"] if c["cv_recall"] is not None else -1.0),
            -float(c["cv_auc"] if c["cv_auc"] is not None else -1.0),
            int(p["max_depth"]),
            int(p["max_leaf_nodes"]),
            float(p["learning_rate"]),
            int(p["max_iter"]),
        )

    return sorted(candidates, key=key)[0]


# ── 数据构建 ─────────────────────────────────────────────────────────────

def _family_raw(
    payload: dict[str, dict],
    indices: dict[str, dict[str, int]],
    codes: list[str],
    iso: str,
    family_by_code: dict[str, str],
) -> dict[str, dict[str, float]]:
    """复刻第一轮 E 族日截面原始值。"""
    mom5: dict[str, float] = {}
    mom20: dict[str, float] = {}
    ur: dict[str, float] = {}
    ur5: dict[str, float] = {}
    for code in codes:
        j = indices[code].get(iso)
        if j is None:
            continue
        close = payload[code].get("close") or []
        up = payload[code].get("up_count") or []
        down = payload[code].get("down_count") or []
        if j >= 5 and close[j] and close[j - 5]:
            mom5[code] = close[j] / close[j - 5] - 1.0
        if j >= 20 and close[j] and close[j - 20]:
            mom20[code] = close[j] / close[j - 20] - 1.0
        if j >= 5:
            try:
                u_t, d_t = float(up[j]), float(down[j])
                u_p, d_p = float(up[j - 5]), float(down[j - 5])
                tot_t, tot_p = u_t + d_t, u_p + d_p
                if tot_t > 0 and tot_p > 0:
                    ur[code] = u_t / tot_t
                    ur5[code] = (u_t / tot_t) - (u_p / tot_p)
            except (TypeError, ValueError):
                pass
    out: dict[str, dict[str, float]] = {
        "e_family_rs_20": {},
        "e_family_resid_mom_5": {},
        "e_family_breadth": {},
        "e_family_breadth_mom_5": {},
        "e_family_lead_5": {},
        "e_market_rs_20": {},
    }
    by_family: dict[str, list[str]] = {}
    for code in codes:
        fam = family_by_code.get(code, "其他")
        if fam != "其他":
            by_family.setdefault(fam, []).append(code)
    for fam, members in by_family.items():
        if len(members) < 3:
            continue
        m20 = {c: mom20[c] for c in members if c in mom20}
        m5 = {c: mom5[c] for c in members if c in mom5}
        ub = {c: ur[c] for c in members if c in ur}
        u5 = {c: ur5[c] for c in members if c in ur5}
        if m20:
            avg = mean(m20.values())
            for c, v in m20.items():
                out["e_family_rs_20"][c] = v - avg
        if m5:
            avg = mean(m5.values())
            for c, v in m5.items():
                out["e_family_resid_mom_5"][c] = v - avg
        if ub:
            avg = mean(ub.values())
            for c, v in ub.items():
                out["e_family_breadth"][c] = v - avg
        if u5:
            avg = mean(u5.values())
            for c, v in u5.items():
                out["e_family_breadth_mom_5"][c] = v - avg
        if m5:
            top = max(m5.values())
            for c, v in m5.items():
                out["e_family_lead_5"][c] = v - top
    if mom20:
        avg = mean(mom20.values())
        for c, v in mom20.items():
            out["e_market_rs_20"][c] = v - avg
    return out


def build_dataset(
    payload: dict[str, dict],
    *,
    max_days: Optional[int] = None,
) -> dict[str, Any]:
    """逐板/逐日构建完整 52 特征矩阵；缺失任一特征即排除该行。"""
    calendar = sorted({d for entry in payload.values() for d in (entry.get("dates") or [])})
    if max_days is not None:
        calendar = calendar[-max_days:]
    indices = {
        code: {d: i for i, d in enumerate(entry.get("dates") or [])}
        for code, entry in payload.items()
    }
    family_by_code = {
        code: _family_of(str(entry.get("name") or code))
        for code, entry in payload.items()
    }

    print("计算逐板 41+11 因子序列 …", flush=True)
    base_arrays: dict[str, dict[str, np.ndarray]] = {}
    residual_arrays: dict[str, dict[str, np.ndarray]] = {}
    for pos, (code, entry) in enumerate(payload.items(), 1):
        base = compute_board_factors(entry)
        base_arrays[code] = base
        residual_arrays[code] = compute_board_residual(entry, base=base)
        if pos % 50 == 0 or pos == len(payload):
            print(f"  boards {pos}/{len(payload)}", flush=True)

    node = AggregatorNode(use_mock=True)
    cache = OhlcvCache(payload, forward_days=5)
    X: list[list[float]] = []
    y: list[int] = []
    ret: list[float] = []
    meta_dates: list[str] = []
    meta_codes: list[str] = []
    day_slices: dict[str, tuple[int, int]] = {}
    day_meta: dict[str, dict[str, Any]] = {}
    feature_hits = {key: 0 for key in FEATURE_KEYS}
    feature_missing = {key: 0 for key in FEATURE_KEYS}
    feature_neutral = {key: 0 for key in FEATURE_KEYS}
    total_rows = 0

    print(f"扫描 {len(calendar)} 日（完整特征宇宙）…", flush=True)
    for pos, iso in enumerate(calendar, 1):
        if pos % 50 == 0 or pos == len(calendar):
            print(f"  days {pos}/{len(calendar)} {iso}", flush=True)
        day = datetime.strptime(iso, "%Y-%m-%d").date()
        features, ranked_by_code, _ = _features_at(payload, indices, iso, gate=False)
        if not features:
            continue
        codes = [f.code for f in features]
        returns = {
            c: r for c in codes
            if (r := cache.forward_return(c, day)) is not None
        }
        if len(returns) < MIN_UNIVERSE:
            continue
        quiet_all = {
            c for c, r in returns.items()
            if r >= QUIET_THRESHOLD and not _has_burst(payload[c], indices[c][iso], 5)
        }
        family_raw = _family_raw(payload, indices, codes, iso, family_by_code)

        raw_rows: dict[str, dict[str, float]] = {}
        for code in codes:
            if code not in returns:
                continue
            j = indices[code].get(iso)
            if j is None:
                continue
            values: dict[str, float] = {}
            missing_keys: list[str] = []
            for spec in FEATURE_SPECS:
                key = spec.key
                if key.startswith("e_"):
                    value = family_raw.get(key, {}).get(code)
                elif key in RESIDUAL_KEYS:
                    value = _daily_value(
                        key,
                        residual_arrays[code],
                        j,
                        ranked_by_code.get(code) or {},
                    )
                else:
                    value = base_arrays[code][key][j]
                if value is None or not np.isfinite(float(value)):
                    if key.startswith("e_"):
                        # E 族结构缺失：保留行，稍后给中性 0.5
                        feature_neutral[key] += 1
                        continue
                    missing_keys.append(key)
                else:
                    values[key] = float(value)
            if missing_keys:
                for key in missing_keys:
                    feature_missing[key] += 1
            else:
                raw_rows[code] = values

        if len(raw_rows) < MIN_UNIVERSE:
            continue

        # 当日截面百分位 + 预注册方向
        pct_by_key: dict[str, dict[str, float]] = {}
        for spec in FEATURE_SPECS:
            available = {
                c: v[spec.key] for c, v in raw_rows.items() if spec.key in v
            }
            pct = _midrank_pct(available)
            if spec.direction < 0:
                pct = {c: 1.0 - p for c, p in pct.items()}
            pct_by_key[spec.key] = pct

        eligible = set(raw_rows)
        eligible_features = [f for f in features if f.code in eligible]
        baseline_codes = {
            x.code for x in node._pre_rank_features(eligible_features)
        }
        full_baseline_codes = {x.code for x in node._pre_rank_features(features)}
        quiet_eligible = quiet_all & eligible
        cap = 1 <= len(quiet_eligible) <= TOP_K
        baseline_recall = (
            len(quiet_eligible & baseline_codes) / len(quiet_eligible) if cap else None
        )
        full_cap = 1 <= len(quiet_all) <= TOP_K
        full_baseline_recall = (
            len(quiet_all & full_baseline_codes) / len(quiet_all) if full_cap else None
        )
        bench = mean(returns.values()) if returns else None

        start = len(X)
        for code in sorted(raw_rows):
            vec = [
                (pct_by_key[spec.key].get(code, 0.5)
                 if spec.key.startswith("e_") else pct_by_key[spec.key][code])
                for spec in FEATURE_SPECS
            ]
            X.append(vec)
            y.append(1 if code in quiet_all else 0)
            ret.append(float(returns[code]))
            meta_dates.append(iso)
            meta_codes.append(code)
            for spec in FEATURE_SPECS:
                feature_hits[spec.key] += 1
        end = len(X)
        total_rows += end - start
        day_slices[iso] = (start, end)
        day_meta[iso] = {
            "eligible": len(eligible),
            "all": len(codes),
            "returns": len(returns),
            "quiet_eligible": len(quiet_eligible),
            "quiet_all": len(quiet_all),
            "capacity": bool(cap),
            "full_capacity": bool(full_cap),
            "baseline_recall": baseline_recall,
            "full_baseline_recall": full_baseline_recall,
            "bench": float(bench) if bench is not None else 0.0,
        }

    if not X:
        raise SystemExit("没有完整特征行")

    X_arr = np.asarray(X, dtype=np.float32)
    y_arr = np.asarray(y, dtype=np.int8)
    ret_arr = np.asarray(ret, dtype=float)
    print(
        f"数据集：{X_arr.shape[0]} 行 × {X_arr.shape[1]} 特征，"
        f"{len(day_slices)} 日，正例 {int(y_arr.sum())}",
        flush=True,
    )
    return {
        "X": X_arr,
        "y": y_arr,
        "ret": ret_arr,
        "dates": meta_dates,
        "codes": meta_codes,
        "day_slices": day_slices,
        "day_meta": day_meta,
        "feature_hits": feature_hits,
        "feature_missing": feature_missing,
        "feature_neutral": feature_neutral,
        "total_rows": total_rows,
        "calendar": calendar,
    }


# ── 模型运行 ─────────────────────────────────────────────────────────────

def _build_model_inputs(dataset: dict[str, Any], days: list[str]) -> tuple[np.ndarray, np.ndarray]:
    idx = _row_indices(dataset["day_slices"], days)
    return dataset["X"][idx], dataset["y"][idx]


def _oof_predictions(
    dataset: dict[str, Any],
    days: list[str],
    folds: list[Fold],
    fit,
) -> np.ndarray:
    pred = np.full(len(dataset["y"]), np.nan, dtype=float)
    for fold in folds:
        train_idx = _row_indices(dataset["day_slices"], list(fold.train_days))
        test_idx = _row_indices(dataset["day_slices"], list(fold.test_days))
        if len(train_idx) == 0 or len(test_idx) == 0:
            continue
        y_train = dataset["y"][train_idx]
        if len(set(y_train.tolist())) < 2:
            continue
        model_pred = fit(dataset["X"][train_idx], y_train)
        pred[test_idx] = model_pred(dataset["X"][test_idx])
    return pred


def _predict_all(dataset: dict[str, Any], train_days: list[str], eval_days: list[str], fit) -> np.ndarray:
    train_idx = _row_indices(dataset["day_slices"], train_days)
    eval_idx = _row_indices(dataset["day_slices"], eval_days)
    out = np.full(len(dataset["y"]), np.nan, dtype=float)
    y_train = dataset["y"][train_idx]
    if len(eval_idx) == 0 or len(set(y_train.tolist())) < 2:
        return out
    fn = fit(dataset["X"][train_idx], y_train)
    out[eval_idx] = fn(dataset["X"][eval_idx])
    return out


def _stats_for_days(by_day: dict[str, float], n_bootstrap: int) -> dict[str, Any]:
    return _stats(by_day, n_bootstrap) if by_day else _stats({}, n_bootstrap)


def _metric_block(
    pred: np.ndarray,
    dataset: dict[str, Any],
    days: list[str],
    n_bootstrap: int,
) -> dict[str, Any]:
    metrics = _metrics_for_predictions(
        pred,
        days,
        dataset["day_slices"],
        dataset["codes"],
        dataset["y"],
        dataset["ret"],
        {d: dataset["day_meta"][d]["bench"] for d in days if d in dataset["day_meta"]},
    )
    return {
        "recall": _stats_for_days(metrics["recall_by_day"], n_bootstrap),
        "rank_ic": _stats_for_days(metrics["ic_by_day"], n_bootstrap),
        "top5_excess": _stats_for_days(metrics["top5_by_day"], n_bootstrap),
        "auc": metrics["auc"],
        "n_days": metrics["n_days"],
        "n_rows": metrics["n_rows"],
        "positive_rows": metrics["positive_rows"],
    }


def _baseline_block(dataset: dict[str, Any], days: list[str], n_bootstrap: int) -> dict[str, Any]:
    recalls = {
        d: dataset["day_meta"][d]["baseline_recall"]
        for d in days
        if d in dataset["day_meta"]
        and dataset["day_meta"][d]["baseline_recall"] is not None
    }
    full = {
        d: dataset["day_meta"][d]["full_baseline_recall"]
        for d in days
        if d in dataset["day_meta"]
        and dataset["day_meta"][d]["full_baseline_recall"] is not None
    }
    return {
        "eligible_universe": _stats_for_days(recalls, n_bootstrap),
        "full_universe": _stats_for_days(full, n_bootstrap),
    }


def run_probe(n_bootstrap: int = N_BOOTSTRAP_DEFAULT, max_days: Optional[int] = None) -> dict[str, Any]:
    payload = _load_json(OHLCV_CACHE) or {}
    if not payload:
        raise SystemExit(f"缺少缓存：{OHLCV_CACHE}")
    dataset = build_dataset(payload, max_days=max_days)
    all_days = sorted(dataset["day_slices"])
    split = temporal_split(all_days)
    cv_days = split["cv_days"]
    oos_days = split["oos_days"]
    folds = purged_folds(cv_days)
    oof_days = _unique_days([d for f in folds for d in f.test_days])
    if not cv_days or not oos_days:
        raise SystemExit("CV/OOS 为空")

    print(
        f"切分：CV {len(cv_days)} 日（OOF {len(oof_days)}），"
        f"边界 embargo {len(split['boundary_embargo'])} 日，OOS {len(oos_days)} 日",
        flush=True,
    )

    # logistic OOF
    print("拟合 logistic …", flush=True)
    logit_oof = _oof_predictions(dataset, cv_days, folds, _fit_logistic)
    logit_metrics = _metric_block(logit_oof, dataset, oof_days, n_bootstrap)
    logit_cv_recall = (
        logit_metrics["recall"]["mean"] if logit_metrics["recall"]["n_days"] else None
    )
    logit_cv_auc = logit_metrics["auc"]

    # HGB 16 组，仅按 CV 选参
    candidates: list[dict[str, Any]] = []
    for pos, params in enumerate(HGB_GRID, 1):
        print(f"  HGB {pos}/16 {params}", flush=True)
        oof = _oof_predictions(
            dataset, cv_days, folds,
            lambda x, y, p=params: _fit_hgb(x, y, p),
        )
        m = _metric_block(oof, dataset, oof_days, n_bootstrap)
        candidates.append({
            "params": dict(params),
            "cv_recall": m["recall"]["mean"] if m["recall"]["n_days"] else None,
            "cv_auc": m["auc"],
            "oof": oof,
            "metrics": m,
        })
    selected_hgb = _select_hgb(candidates)
    print(f"选中 HGB：{selected_hgb['params']}", flush=True)

    # CV 全段拟合 → in-sample（OOF 日）与 OOS
    print("拟合最终 logistic / HGB …", flush=True)
    fit_logit = _fit_logistic
    fit_hgb = lambda x, y: _fit_hgb(x, y, selected_hgb["params"])

    logit_in = _predict_all(dataset, cv_days, oof_days, fit_logit)
    logit_oos = _predict_all(dataset, cv_days, oos_days, fit_logit)
    hgb_in = _predict_all(dataset, cv_days, oof_days, fit_hgb)
    hgb_oos = _predict_all(dataset, cv_days, oos_days, fit_hgb)

    results: dict[str, Any] = {}
    for name, oof, in_pred, oos_pred, cv_metrics in (
        ("logistic", logit_oof, logit_in, logit_oos, logit_metrics),
        ("hgb", selected_hgb["oof"], hgb_in, hgb_oos, selected_hgb["metrics"]),
    ):
        results[name] = {
            "model": name,
            "params": "logistic_C1" if name == "logistic" else selected_hgb["params"],
            "cv": cv_metrics,
            "in_sample": _metric_block(in_pred, dataset, oof_days, n_bootstrap),
            "oos": _metric_block(oos_pred, dataset, oos_days, n_bootstrap),
            "oos_days": len(oos_days),
        }

    # 基线 + 配对差 + BH
    baseline = {
        "cv": _baseline_block(dataset, oof_days, n_bootstrap),
        "oos": _baseline_block(dataset, oos_days, n_bootstrap),
    }
    p_values: list[Optional[float]] = []
    for name in ("logistic", "hgb"):
        model_days = results[name]["oos"]["recall"]
        recalls = {
            d: dataset["day_meta"][d]["baseline_recall"]
            for d in oos_days
            if d in dataset["day_meta"]
            and dataset["day_meta"][d]["baseline_recall"] is not None
        }
        # 逐日配对差重新计算；需要预测分数
        oos_pred = logit_oos if name == "logistic" else hgb_oos
        m = _metrics_for_predictions(
            oos_pred,
            oos_days,
            dataset["day_slices"],
            dataset["codes"],
            dataset["y"],
            dataset["ret"],
            {d: dataset["day_meta"][d]["bench"] for d in oos_days},
        )
        delta = {
            d: m["recall_by_day"][d] - dataset["day_meta"][d]["baseline_recall"]
            for d in m["recall_by_day"]
            if d in dataset["day_meta"]
            and dataset["day_meta"][d]["baseline_recall"] is not None
        }
        delta_stats = _stats(delta, n_bootstrap) if delta else _stats({}, n_bootstrap)
        results[name]["oos"]["delta_vs_baseline"] = delta_stats
        results[name]["oos"]["capacity_days"] = len(delta)
        results[name]["oos"]["underpowered"] = len(delta) < 10
        p_values.append(delta_stats["p_gt0"])

    qs = bh_fdr(p_values)
    for name, q in zip(("logistic", "hgb"), qs):
        d = results[name]["oos"]["delta_vs_baseline"]
        results[name]["oos"]["gate"] = {
            "q_oos": q,
            "ci_low": d["ci95"][0],
            "pass": bool(
                q is not None and q < 0.10
                and d["ci95"][0] is not None and d["ci95"][0] > 0
            ),
        }

    # CV 配对差（诊断，不作准入）
    for name in ("logistic", "hgb"):
        pred = logit_oof if name == "logistic" else selected_hgb["oof"]
        m = _metrics_for_predictions(
            pred, oof_days, dataset["day_slices"], dataset["codes"],
            dataset["y"], dataset["ret"],
            {d: dataset["day_meta"][d]["bench"] for d in oof_days},
        )
        delta = {
            d: m["recall_by_day"][d] - dataset["day_meta"][d]["baseline_recall"]
            for d in m["recall_by_day"]
            if d in dataset["day_meta"]
            and dataset["day_meta"][d]["baseline_recall"] is not None
        }
        results[name]["cv"]["delta_vs_baseline"] = (
            _stats(delta, n_bootstrap) if delta else _stats({}, n_bootstrap)
        )
        results[name]["cv"]["capacity_days"] = len(delta)

    # H1/H2/H3 诊断
    diagnostics: dict[str, Any] = {}
    base_cv_recall = baseline["cv"]["eligible_universe"]["mean"]
    for name in ("logistic", "hgb"):
        cv_rec = results[name]["cv"]["recall"]["mean"]
        cv_auc = results[name]["cv"]["auc"]
        in_rec = results[name]["in_sample"]["recall"]["mean"]
        oos_rec = results[name]["oos"]["recall"]["mean"]
        h1 = bool(
            cv_auc is not None and cv_rec is not None and base_cv_recall is not None
            and abs(cv_rec - base_cv_recall) <= 0.03 and cv_auc <= 0.52
        )
        h2 = bool(
            cv_rec is not None and base_cv_recall is not None
            and cv_rec > base_cv_recall + 0.05
        )
        h3 = bool(
            in_rec is not None and cv_rec is not None and base_cv_recall is not None
            and in_rec - cv_rec >= 0.10
            and abs(cv_rec - base_cv_recall) <= 0.03
        )
        diagnostics[name] = {
            "H1_information_ceiling": h1,
            "H2_method_lift": h2,
            "H3_overfit": h3,
            "baseline_cv_recall": base_cv_recall,
            "cv_recall": cv_rec,
            "cv_auc": cv_auc,
            "in_sample_recall": in_rec,
            "oos_recall": oos_rec,
            "random_recall": RANDOM_RECALL,
        }

    # 覆盖率
    coverage = {
        "rows": dataset["X"].shape[0],
        "days": len(dataset["day_slices"]),
        "mean_eligible": mean(
            dataset["day_meta"][d]["eligible"] for d in dataset["day_slices"]
        ),
        "mean_all": mean(
            dataset["day_meta"][d]["all"] for d in dataset["day_slices"]
        ),
        "mean_ratio": mean(
            dataset["day_meta"][d]["eligible"] / max(dataset["day_meta"][d]["all"], 1)
            for d in dataset["day_slices"]
        ),
        "feature_hits": dataset["feature_hits"],
        "feature_missing": dataset["feature_missing"],
        "feature_neutral": dataset["feature_neutral"],
    }

    passed = [name for name in ("logistic", "hgb") if results[name]["oos"]["gate"]["pass"]]
    return {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": (
                "docs/got/archive/node2_node6/GOT_NODE2_MODEL_PROBE_PREREGISTRATION_20261117.md"
            ),
            "features": len(FEATURE_KEYS),
            "feature_keys": list(FEATURE_KEYS),
            "cv_days": len(cv_days),
            "oof_days": len(oof_days),
            "boundary_embargo_days": len(split["boundary_embargo"]),
            "oos_days": len(oos_days),
            "folds": [
                {
                    "train_days": len(f.train_days),
                    "test_days": len(f.test_days),
                    "test_start_index": f.test_start,
                    "test_end_index": f.test_end,
                }
                for f in folds
            ],
            "initial_train": INITIAL_TRAIN,
            "embargo_days": EMBARGO_DAYS,
            "top_k": TOP_K,
            "min_universe": MIN_UNIVERSE,
            "random_recall": RANDOM_RECALL,
            "hgb_grid": len(HGB_GRID),
            "bootstrap": n_bootstrap,
            "sklearn": __import__("sklearn").__version__,
        },
        "coverage": coverage,
        "baseline": baseline,
        "models": results,
        "diagnostics": diagnostics,
        "passed": passed,
    }


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (np.floating, np.integer)):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    return value


def _print_summary(result: dict[str, Any]) -> None:
    print("\n=== Node 2 监督模型探针 ===")
    print(
        f"features={result['meta']['features']} "
        f"cv={result['meta']['cv_days']} oof={result['meta']['oof_days']} "
        f"oos={result['meta']['oos_days']}"
    )
    print(f"coverage={result['coverage']['mean_ratio']:.1%}")
    for name in ("logistic", "hgb"):
        cell = result["models"][name]
        cv = cell["cv"]["recall"]
        oos = cell["oos"]["recall"]
        d = cell["oos"]["delta_vs_baseline"]
        print(
            f"{name:8s} CV recall={cv['mean']} AUC={cell['cv']['auc']} "
            f"OOS recall={oos['mean']} Δ={d['mean']} "
            f"CI={d['ci95']} q={cell['oos']['gate']['q_oos']} "
            f"pass={cell['oos']['gate']['pass']}"
        )
    print(f"passed={result['passed']}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 supervised model probe")
    parser.add_argument("--json", default="data/_replay/node2_model_probe.json")
    parser.add_argument("--bootstrap", type=int, default=N_BOOTSTRAP_DEFAULT)
    parser.add_argument("--max-days", type=int, default=None,
                        help="仅冒烟用；正式运行不要传")
    args = parser.parse_args(argv)
    result = run_probe(n_bootstrap=args.bootstrap, max_days=args.max_days)
    out = Path(args.json)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(_jsonable(result), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    _print_summary(result)
    print(f"已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
