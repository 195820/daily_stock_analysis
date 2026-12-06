#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Node 2 positive-cluster expert A/B (offline).

预注册:`docs/got/archive/node2_node6/GOT_NODE2_POSITIVE_EXPERT_PREREGISTRATION_20261130.md`
- dedup77; per-fold PCA15 + GMM(K=3); anchor-aligned clusters;
- clustered experts vs same-size random-group experts (3 seeds);
- balanced vs fixed-global weights; Rank-Max main; Union-Quota auxiliary.
不切生产。
"""
from __future__ import annotations

import argparse
import json
import sys
import warnings
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd
from sklearn.decomposition import PCA
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.mixture import GaussianMixture

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.audit_node2_canonical_dedup import _build_new_factors  # noqa: E402
from scripts.audit_node2_canonical_supervised import _build_group_scores  # noqa: E402
from scripts.audit_node2_full_sample_factor_panel import _load_data  # noqa: E402
from scripts.audit_node2_recall_gate import (  # noqa: E402
    DEDUP,
    EMBARGO,
    N_FOLDS,
    OOS_END,
    OOS_START,
    TRAIN_END,
    TRAIN_START,
)
from scripts.audit_node2_capacity import _compare, _daily_recall, _fit, _mean, _monthly  # noqa: E402

warnings.filterwarnings("ignore")
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_positive_expert.json"
REMOVE = ("c_reversal_5", "vwap_dev20", "breadth_price_divergence_5")
N_CLUSTERS = 3
PCA_DIM = 15
SEEDS = (0, 1, 2)
ANCHOR = "b_vol20"
FALLBACK_ANCHOR = "b_rrg_ratio_20"


def _cluster_groups(
    X: np.ndarray,
    pos: np.ndarray,
    anchor_idx: int,
) -> tuple[list[np.ndarray], np.ndarray]:
    pca = PCA(n_components=min(PCA_DIM, len(pos) - 1, X.shape[1]), random_state=42)
    z = pca.fit_transform(X[pos])
    gm = GaussianMixture(
        n_components=N_CLUSTERS,
        covariance_type="diag",
        random_state=42,
        n_init=3,
    ).fit(z)
    raw = gm.predict(z)
    means = np.asarray(
        [
            float(X[pos][raw == c, anchor_idx].mean()) if (raw == c).any() else np.inf
            for c in range(N_CLUSTERS)
        ]
    )
    sizes = np.asarray([int((raw == c).sum()) for c in range(N_CLUSTERS)])
    order = np.lexsort((-sizes, means))
    remap = np.empty(N_CLUSTERS, dtype=int)
    remap[order] = np.arange(N_CLUSTERS)
    cl = remap[raw]
    groups = [pos[cl == k] for k in range(N_CLUSTERS)]
    prior = np.asarray([len(g) for g in groups], dtype=float)
    prior = prior / prior.sum() if prior.sum() else np.full(N_CLUSTERS, 1.0 / N_CLUSTERS)
    return groups, prior


def _random_groups(pos: np.ndarray, sizes: list[int], seed: int) -> list[np.ndarray]:
    rng = np.random.default_rng(seed)
    perm = rng.permutation(pos)
    out: list[np.ndarray] = []
    start = 0
    for s in sizes:
        out.append(perm[start : start + s])
        start += s
    return out


def _expert_weights(y: np.ndarray, mode: str, global_w: tuple[float, float]) -> Optional[np.ndarray]:
    n = len(y)
    npos = int((y == 1).sum())
    nneg = n - npos
    if npos == 0 or nneg == 0:
        return None
    if mode == "balanced":
        return np.where(y == 1, 0.5 * n / npos, 0.5 * n / nneg)
    return np.where(y == 1, global_w[0], global_w[1])


def _fit_experts(
    X: np.ndarray,
    label: np.ndarray,
    tr_rows: np.ndarray,
    groups: list[np.ndarray],
    va_rows: np.ndarray,
    mode: str,
    global_w: tuple[float, float],
) -> np.ndarray:
    row_to_group = {int(r): k for k, g in enumerate(groups) for r in g.tolist()}
    g_all = np.asarray([row_to_group.get(int(r), -1) for r in tr_rows], dtype=int)
    probs: list[np.ndarray] = []
    for k in range(len(groups)):
        y = ((g_all == k) & (label[tr_rows] == 1)).astype(int)
        w = _expert_weights(y, mode, global_w)
        if w is None:
            probs.append(np.zeros(len(va_rows), dtype=float))
            continue
        clf = HistGradientBoostingClassifier(
            max_depth=3,
            learning_rate=0.05,
            max_iter=200,
            max_leaf_nodes=31,
            l2_regularization=1.0,
            min_samples_leaf=20,
            early_stopping=False,
            random_state=42,
            max_features=1.0,
        )
        clf.fit(X[tr_rows], y, sample_weight=w)
        probs.append(clf.predict_proba(X[va_rows])[:, 1])
    return np.column_stack(probs)


def _rank_max(prob: np.ndarray, days: list[dict[str, Any]], valid: np.ndarray) -> np.ndarray:
    score = np.full(len(prob), -np.inf)
    for d in days:
        rows = np.asarray(d["rows"], dtype=int)
        rr = rows[valid[rows] & np.isfinite(prob[rows, 0])]
        if len(rr) == 0:
            continue
        ranks = np.column_stack(
            [pd.Series(prob[rr, k]).rank(pct=True).to_numpy() for k in range(prob.shape[1])]
        )
        score[rr] = ranks.max(axis=1)
    return score


def _quotas(k: int, prior: np.ndarray) -> np.ndarray:
    raw = k * prior
    q = np.floor(raw).astype(int)
    rem = k - int(q.sum())
    if rem > 0:
        order = np.argsort(-(raw - q), kind="stable")
        q[order[:rem]] += 1
    return q


def _union_daily(
    prob: np.ndarray,
    days: list[dict[str, Any]],
    prior: np.ndarray,
    k: int,
    valid: np.ndarray,
) -> dict[str, float]:
    out: dict[str, float] = {}
    for d in days:
        rows = np.asarray(d["rows"], dtype=int)
        rr = rows[valid[rows] & np.isfinite(prob[rows, 0])]
        if len(rr) < k:
            continue
        quotas = _quotas(k, prior)
        picked: list[int] = []
        for j, q in enumerate(quotas):
            if q <= 0:
                continue
            order = rr[np.argsort(-prob[rr, j], kind="stable")[:q]]
            picked.extend(order.tolist())
        uniq: list[int] = []
        seen: set[int] = set()
        for i in picked:
            if i not in seen:
                seen.add(i)
                uniq.append(i)
        rank_score = _rank_max(prob, [d], valid)
        if len(uniq) < k:
            fill = [i for i in rr.tolist() if i not in seen]
            fill.sort(key=lambda i: (-float(rank_score[i]), str(i)))
            uniq.extend(fill[: k - len(uniq)])
        final = uniq[:k]
        y = d["y_set"]
        out[str(d["date"])] = sum(1 for i in final if i in y) / float(len(y))
    return out


def _fold(
    fit_days: list[dict[str, Any]],
    bounds: np.ndarray,
    k: int,
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    va = fit_days[bounds[k] : bounds[k + 1]]
    tr = [d for i, d in enumerate(fit_days) if i < bounds[k] - EMBARGO or i >= bounds[k + 1] + EMBARGO]
    tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in tr]) if tr else np.array([], dtype=int)
    return tr_rows, va


def _global_weights(label: np.ndarray, rows: np.ndarray) -> tuple[float, float]:
    y = label[rows]
    n = len(rows)
    npos = int((y == 1).sum())
    nneg = n - npos
    return 0.5 * n / npos, 0.5 * n / nneg


def _run_base(
    X: np.ndarray,
    valid: np.ndarray,
    label: np.ndarray,
    fit_days: list[dict[str, Any]],
    oos_days: list[dict[str, Any]],
    bounds: np.ndarray,
    cfg: dict[str, Any],
    n: int,
) -> tuple[np.ndarray, np.ndarray, list[dict[str, Any]]]:
    oof = np.full(n, np.nan)
    oof_days: list[dict[str, Any]] = []
    for k in range(N_FOLDS):
        tr_rows, va = _fold(fit_days, bounds, k)
        tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
        if len(tr_rows) == 0 or not va:
            continue
        clf = _fit(X[tr_rows], label[tr_rows].astype(int), cfg)
        for d in va:
            rows = np.asarray(d["rows"], dtype=int)
            rows = rows[valid[rows]]
            if len(rows):
                oof[rows] = clf.predict_proba(X[rows])[:, 1]
        oof_days.extend(va)
    tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in fit_days])
    tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
    clf = _fit(X[tr_rows], label[tr_rows].astype(int), cfg)
    oos = np.full(n, np.nan)
    for d in oos_days:
        rows = np.asarray(d["rows"], dtype=int)
        rows = rows[valid[rows]]
        if len(rows):
            oos[rows] = clf.predict_proba(X[rows])[:, 1]
    return oof, oos, oof_days


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 positive expert A/B")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    units = list(json.loads(DEDUP.read_text(encoding="utf-8"))["s3"]["units"])
    features = [u for u in units if u not in REMOVE]
    anchor = ANCHOR if ANCHOR in features else FALLBACK_ANCHOR
    anchor_idx = features.index(anchor)

    dates, codes, ret, bench, U, x, regime, days = _load_data()
    new_raw, new_keys = _build_new_factors(dates, codes)
    factors = list(WEIGHTED_KEYS) + list(new_keys)
    M = np.concatenate([x.astype(float), new_raw], axis=1)
    print(f"rows={len(dates)} features={len(features)} anchor={anchor}", flush=True)
    S = _build_group_scores(M, factors, dates, [[k] for k in units])
    valid = np.isfinite(S).mean(axis=1) >= 0.80
    keep = [i for i, u in enumerate(units) if u not in REMOVE]
    X = np.where(np.isfinite(S), S, 0.5)[:, keep]

    label = np.full(len(dates), -1, dtype=int)
    for d in days:
        rows = np.asarray(d["rows"], dtype=int)
        ys = d["y_set"]
        label[rows] = [1 if int(i) in ys else 0 for i in rows]

    train_days = [d for d in days if TRAIN_START <= str(d["date"]) <= TRAIN_END]
    oos_days = [d for d in days if OOS_START <= str(d["date"]) <= OOS_END]
    fit_days = train_days[:-EMBARGO]
    bounds = np.linspace(0, len(fit_days), N_FOLDS + 1).astype(int)

    base_cfg = {"depth": 3, "it": 200, "leaves": 31, "l2": 1.0, "min_leaf": 20}
    print("base ...", flush=True)
    oof_base, oos_base, oof_eval_days = _run_base(
        X, valid, label, fit_days, oos_days, bounds, base_cfg, len(dates)
    )
    base_oof = _daily_recall(oof_base, oof_eval_days, 100, codes, valid)
    base_oof150 = _daily_recall(oof_base, oof_eval_days, 150, codes, valid)
    base_oos = _daily_recall(oos_base, oos_days, 100, codes, valid)
    base_oos150 = _daily_recall(oos_base, oos_days, 150, codes, valid)

    keys = ["cluster_bal", "cluster_fix"]
    for seed in SEEDS:
        keys += [f"rand_bal_{seed}", f"rand_fix_{seed}"]
    oof_prob = {k: np.full((len(dates), N_CLUSTERS), np.nan) for k in keys}
    oos_prob = {k: np.full((len(dates), N_CLUSTERS), np.nan) for k in keys}
    oof_rank: dict[str, dict[str, float]] = {k: {} for k in keys}
    oof_union: dict[str, dict[str, float]] = {k: {} for k in keys}

    # OOF: per fold cluster / random groups
    for fold in range(N_FOLDS):
        tr_rows, va = _fold(fit_days, bounds, fold)
        tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
        if len(tr_rows) == 0 or not va:
            continue
        pos = tr_rows[label[tr_rows] == 1]
        if len(pos) < N_CLUSTERS * 10:
            continue
        va_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in va])
        va_rows = va_rows[valid[va_rows]]
        global_w = _global_weights(label, tr_rows)
        cgroups, cprior = _cluster_groups(X, pos, anchor_idx)
        sizes = [len(g) for g in cgroups]
        groups_by_key: dict[str, list[np.ndarray]] = {"cluster_bal": cgroups, "cluster_fix": cgroups}
        priors_by_key: dict[str, np.ndarray] = {"cluster_bal": cprior, "cluster_fix": cprior}
        for seed in SEEDS:
            rg = _random_groups(pos, sizes, seed)
            groups_by_key[f"rand_bal_{seed}"] = rg
            groups_by_key[f"rand_fix_{seed}"] = rg
            priors_by_key[f"rand_bal_{seed}"] = cprior
            priors_by_key[f"rand_fix_{seed}"] = cprior
        for key, groups in groups_by_key.items():
            mode = "balanced" if key.endswith("bal") or "_bal_" in key else "fixed"
            p = _fit_experts(X, label, tr_rows, groups, va_rows, mode, global_w)
            pfull = np.full((len(dates), N_CLUSTERS), np.nan)
            pfull[va_rows] = p
            oof_prob[key][va_rows] = p
            score = _rank_max(pfull, va, valid)
            oof_rank[key].update(_daily_recall(score, va, 100, codes, valid))
            oof_union[key].update(_union_daily(pfull, va, priors_by_key[key], 100, valid))
        print(f"oof fold {fold} done", flush=True)

    # OOS: final fit on all training days
    tr_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in fit_days])
    tr_rows = tr_rows[valid[tr_rows] & (label[tr_rows] >= 0)]
    pos = tr_rows[label[tr_rows] == 1]
    va_rows = np.concatenate([np.asarray(d["rows"], dtype=int) for d in oos_days])
    va_rows = va_rows[valid[va_rows]]
    global_w = _global_weights(label, tr_rows)
    cgroups, cprior = _cluster_groups(X, pos, anchor_idx)
    sizes = [len(g) for g in cgroups]
    groups_by_key = {"cluster_bal": cgroups, "cluster_fix": cgroups}
    priors_by_key = {"cluster_bal": cprior, "cluster_fix": cprior}
    for seed in SEEDS:
        rg = _random_groups(pos, sizes, seed)
        groups_by_key[f"rand_bal_{seed}"] = rg
        groups_by_key[f"rand_fix_{seed}"] = rg
        priors_by_key[f"rand_bal_{seed}"] = cprior
        priors_by_key[f"rand_fix_{seed}"] = cprior
    print("oos final ...", flush=True)
    for key, groups in groups_by_key.items():
        mode = "balanced" if key.endswith("bal") or "_bal_" in key else "fixed"
        p = _fit_experts(X, label, tr_rows, groups, va_rows, mode, global_w)
        pfull = np.full((len(dates), N_CLUSTERS), np.nan)
        pfull[va_rows] = p
        oos_prob[key][va_rows] = p
        print(f"  {key} done", flush=True)

    def _eval(prob: np.ndarray, day_list: list[dict[str, Any]], k: int) -> dict[str, float]:
        return _daily_recall(_rank_max(prob, day_list, valid), day_list, k, codes, valid)

    results: dict[str, Any] = {
        "meta": {
            "status": "positive_cluster_expert_ab",
            "n_features": int(X.shape[1]),
            "anchor": anchor,
            "n_clusters": N_CLUSTERS,
            "seeds": list(SEEDS),
            "n_units": len(units),
        },
        "base": {
            "oof_recall_at_k_top30": {"100": _mean(base_oof.values()), "150": _mean(base_oof150.values())},
            "oos_recall_at_k_top30": {"100": _mean(base_oos.values()), "150": _mean(base_oos150.values())},
            "oof_daily": base_oof,
            "oos_daily": base_oos,
        },
        "variants": {},
    }

    for key in keys:
        oos100 = _eval(oos_prob[key], oos_days, 100)
        oos150 = _eval(oos_prob[key], oos_days, 150)
        entry: dict[str, Any] = {
            "oof_recall_at_k_top30": {
                "100": _mean(oof_rank[key].values()),
                "150": _mean(_daily_recall(_rank_max(oof_prob[key], oof_eval_days, valid), oof_eval_days, 150, codes, valid).values()),
            },
            "oos_recall_at_k_top30": {"100": _mean(oos100.values()), "150": _mean(oos150.values())},
            "oof_union_k100": _mean(oof_union[key].values()),
            "oos_union_k100": _mean(_union_daily(oos_prob[key], oos_days, priors_by_key[key], 100, valid).values()),
            "oof_daily": oof_rank[key],
            "oos_daily": oos100,
            "vs_base_oos_k100": _compare(oos100, base_oos),
            "vs_base_oos_k150": _compare(oos150, base_oos150),
            "vs_base_oof_k100": _compare(oof_rank[key], base_oof),
        }
        results["variants"][key] = entry

    # random means and cluster-vs-random comparisons
    for mode in ("bal", "fix"):
        rand_keys = [f"rand_{mode}_{s}" for s in SEEDS]
        for horizon, day_list, k in (("oos", oos_days, 100), ("oos150", oos_days, 150), ("oof", oof_eval_days, 100)):
            series = []
            for key in rand_keys:
                if horizon == "oof":
                    daily = oof_rank[key]
                else:
                    daily = _eval(oos_prob[key], day_list, k)
                series.append(daily)
            all_dates = sorted(set().union(*[set(s) for s in series]))
            mean_daily = {d: float(np.mean([s[d] for s in series if d in s])) for d in all_dates}
            results.setdefault("random_mean", {}).setdefault(mode, {})[horizon] = {
                "mean": _mean(mean_daily.values()),
                "n_days": len(mean_daily),
            }
            cluster_key = f"cluster_{mode}"
            cluster_daily = oof_rank[cluster_key] if horizon == "oof" else _eval(oos_prob[cluster_key], day_list, k)
            results["variants"][cluster_key][f"vs_random_{horizon}_k{k}"] = _compare(cluster_daily, mean_daily)

    Path(args.json).write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {args.json}", flush=True)
    for key in keys:
        e = results["variants"][key]
        print(
            key,
            "oof",
            e["oof_recall_at_k_top30"],
            "oos",
            e["oos_recall_at_k_top30"],
            "vs_base",
            e["vs_base_oos_k100"]["mean"] if e["vs_base_oos_k100"] else None,
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
