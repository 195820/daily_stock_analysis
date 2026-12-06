#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 canonical factor dedup / clustering (offline, train-only, no target).

方法规格（v2，冻结）:
  docs/got/archive/node2_node6/GOT_NODE2_FACTOR_DEDUP_CLUSTER_METHOD_20261129.md

执行顺序:
  S1 可入性（含预热 lead）
  S2 语义同一性 + 镜像注册表
  S0 镜像审计
  S3 统计同一性（只合并正相关）
  S4 冗余聚簇（d=1-|rho|, average linkage, tau=0.90）+ 极性核心
  S5 结构稳定性（按日 bootstrap, ARI）
  S6 冻结留痕

硬约束:
  - 只读 npz 的 codes / dates / x；不读 ret5 / quiet5 / abs5 / U5 / y_set
  - 只用 train（2024-07-17 ~ 2025-12-31）
  - 不评估收益、不枚举子集、不学权重
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import warnings
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import squareform
from scipy.stats import rankdata
from sklearn.metrics import adjusted_rand_score

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS  # noqa: E402
from scripts.audit_node2_tech_cluster_subsets import (  # noqa: E402
    DIR as CLASSIC_DIR,
    KEYS as CLASSIC_KEYS,
    compute_factors,
)
from scripts.audit_node2_chan_structure_factors import (  # noqa: E402
    DIR as CHAN_DIR,
    KEYS as CHAN_KEYS,
    compute_chan_factors,
)
from scripts.audit_node2_strategy_factors_batch2 import (  # noqa: E402
    DIR as STRAT_DIR,
    KEYS as STRAT_KEYS,
    compute_strategy_factors,
)
from scripts.phase5_extended_audit import _board_indices  # noqa: E402

warnings.filterwarnings("ignore", category=RuntimeWarning)
warnings.filterwarnings("ignore", message="The number of unique classes is greater than 50%.*")

# ── 冻结常量 ────────────────────────────────────────────────────────────
TRAIN_START = "2024-07-17"
TRAIN_END = "2025-12-31"
LEAD_CAP = 100
POST_COV_MIN = 0.80
USABLE_DAYS_MIN = 250
MINORITY_MEDIAN_MIN = 0.05
MINORITY_DAY_MIN = 0.01
MINORITY_DAY_SHARE = 0.90
MIN_BOARDS = 100
MIN_PAIR_DAYS = 250
IDENTITY_RHO = 0.995
MIRROR_ABORT = -0.995   # identity-level mirror (v3)
COMPETING_RHO = -0.90   # record-level strong negative
TAU_CUT = 0.10
N_BOOTSTRAP = 2000
SEED = 42
MIN_UNIVERSE = 15

DATASET = ROOT / "data" / "_replay" / "node2_single_ranking_dataset.npz"
BOARD_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
METHOD_DOC = ROOT / "docs" / "got" / "archive" / "node2_node6" / "GOT_NODE2_FACTOR_DEDUP_CLUSTER_METHOD_20261129.md"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_canonical_dedup.json"

# S2：语义同一性（公式判同；静态表，不允许按相关性自动生成）
SEMANTIC_GROUPS: tuple[dict[str, Any], ...] = (
    {
        "canonical_id": "mom20_cs",
        "members": ("b_rrg_ratio_20", "e_market_rs_20"),
        "evidence": "monotone",
        "note": "b_rrg_ratio_20=mom20；e_market_rs_20=mom20-当日截面均值；日内常数平移不改变秩",
    },
    {
        "canonical_id": "realized_vol_20",
        "members": ("b_vol20", "realized_vol20"),
        "evidence": "algebraic",
        "note": "std(r1,20,ddof=1)*sqrt(252)，方向均为 -1",
    },
    {
        "canonical_id": "price_position_20",
        "members": ("b_launch_price_position_20", "donchian20"),
        "evidence": "algebraic",
        "note": "(close-min(low,20))/(max(high,20)-min(low,20))",
    },
)

# S2：有意反向构念注册表（公式判定；数据只能验证，不能新增）
MIRROR_REGISTRY: tuple[tuple[str, str], ...] = (
    ("c_reversal_5", "v_rs_mom5"),
)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _partition_sha(clusters: list[dict[str, Any]]) -> str:
    payload = sorted(
        (int(c["cluster"]), tuple(sorted(c["members"]))) for c in clusters
    )
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()


def _load_panel() -> tuple[np.ndarray, np.ndarray, np.ndarray, list[str]]:
    accessed: list[str] = []
    with np.load(DATASET, allow_pickle=False) as z:
        dates = z["dates"].copy()
        accessed.append("dates")
        codes = z["codes"].copy()
        accessed.append("codes")
        x = z["x"].astype(np.float64, copy=True)
        accessed.append("x")
    return dates, codes, x, sorted(accessed)


def _build_new_factors(dates: np.ndarray, codes: np.ndarray) -> tuple[np.ndarray, list[str]]:
    payload = json.loads(BOARD_CACHE.read_text(encoding="utf-8"))
    indices = _board_indices(payload)
    keys = list(CLASSIC_KEYS) + list(CHAN_KEYS) + list(STRAT_KEYS)
    dirs = {**CLASSIC_DIR, **CHAN_DIR, **STRAT_DIR}
    raw = np.full((len(dates), len(keys)), np.nan, dtype=np.float64)
    key_pos = {k: i for i, k in enumerate(keys)}
    rows_by_code: dict[str, list[int]] = defaultdict(list)
    for i, c in enumerate(codes.tolist()):
        rows_by_code[c].append(i)
    rows_by_date: dict[str, list[int]] = defaultdict(list)
    for i, d in enumerate(dates.tolist()):
        rows_by_date[d].append(i)
    mom5 = np.full(len(dates), np.nan, dtype=float)
    for pos, (code, entry) in enumerate(payload.items(), 1):
        arrs = {}
        arrs.update(compute_factors(entry))
        arrs.update(compute_chan_factors(entry))
        arrs.update(compute_strategy_factors(entry))
        rows = rows_by_code.get(code, [])
        if not rows:
            continue
        day_idx = indices.get(code, {})
        closes = entry.get("close") or []
        for i in rows:
            j = day_idx.get(str(dates[i]))
            if j is None:
                continue
            for k, a in arrs.items():
                if a is not None and j < len(a):
                    v = float(a[j])
                    if np.isfinite(v):
                        raw[i, key_pos[k]] = float(dirs[k]) * v
            if j >= 5 and j < len(closes):
                a0, a1 = closes[j], closes[j - 5]
                if a0 and a1:
                    mom5[i] = float(a0) / float(a1) - 1.0
        if pos % 50 == 0 or pos == len(payload):
            print(f"  factors {pos}/{len(payload)}", flush=True)
    # v_rs_mom5 是面板级因子（mom5 - 当日截面均值），compute_strategy_factors 不返回它
    rs_col = key_pos["v_rs_mom5"]
    for rows in rows_by_date.values():
        v = mom5[rows]
        if np.isfinite(v).any():
            raw[rows, rs_col] = v - float(np.nanmean(v))
    return raw, keys


def _s1_metrics(
    M: np.ndarray,
    factors: list[str],
    day_rows: list[np.ndarray],
) -> dict[str, dict[str, Any]]:
    n_days = len(day_rows)
    out: dict[str, dict[str, Any]] = {}
    for fi, key in enumerate(factors):
        shares = np.zeros(n_days, dtype=float)
        counts = np.zeros(n_days, dtype=int)
        for t, rows in enumerate(day_rows):
            col = M[rows, fi]
            ok = np.isfinite(col)
            counts[t] = int(ok.sum())
            shares[t] = float(ok.mean()) if len(rows) else 0.0
        lead: Optional[int] = None
        for i in range(0, n_days - 9):
            if shares[i] >= 0.90 and np.all(shares[i : i + 10] >= 0.90):
                lead = i
                break
        if lead is None:
            post_cov = 0.0
            usable = 0
            med_min = 0.0
            share_min = 0.0
        else:
            post_cov = float(np.mean(shares[lead:]))
            mins: list[float] = []
            usable = 0
            for t in range(lead, n_days):
                if counts[t] < MIN_BOARDS:
                    continue
                usable += 1
                col = M[day_rows[t], fi]
                v = col[np.isfinite(col)]
                if len(v) < MIN_BOARDS:
                    continue
                _, c = np.unique(v, return_counts=True)
                mins.append(1.0 - float(c.max()) / float(len(v)))
            med_min = float(np.median(mins)) if mins else 0.0
            share_min = float(np.mean(np.asarray(mins) >= MINORITY_DAY_MIN)) if mins else 0.0
        reasons: list[str] = []
        if lead is None:
            reasons.append("lead_missing")
        elif lead > LEAD_CAP:
            reasons.append(f"lead>{LEAD_CAP}")
        if post_cov < POST_COV_MIN:
            reasons.append(f"post_cov<{POST_COV_MIN}")
        if usable < USABLE_DAYS_MIN:
            reasons.append(f"usable_days<{USABLE_DAYS_MIN}")
        if med_min < MINORITY_MEDIAN_MIN:
            reasons.append(f"median_minority<{MINORITY_MEDIAN_MIN}")
        if share_min < MINORITY_DAY_SHARE:
            reasons.append(f"minority_day_share<{MINORITY_DAY_SHARE}")
        out[key] = {
            "lead": lead,
            "post_cov": round(post_cov, 6),
            "usable_days": usable,
            "median_minority": round(med_min, 6),
            "minority_day_share": round(share_min, 6),
            "admitted": not reasons,
            "reject_reasons": reasons,
        }
    return out


def _daily_rho(
    M: np.ndarray,
    idx: list[int],
    day_rows: list[np.ndarray],
) -> np.ndarray:
    F = len(idx)
    T = len(day_rows)
    rho = np.full((T, F, F), np.nan, dtype=np.float32)
    for t, rows in enumerate(day_rows):
        V = M[np.ix_(rows, idx)]
        n = V.shape[0]
        R = np.full((n, F), np.nan, dtype=float)
        for f in range(F):
            col = V[:, f]
            ok = np.isfinite(col)
            if int(ok.sum()) < MIN_BOARDS:
                continue
            R[ok, f] = rankdata(col[ok], method="average")
        mask = np.isfinite(R)
        B = np.where(mask, R, 0.0)
        B2 = np.where(mask, R * R, 0.0)
        Mf = mask.astype(float)
        C = Mf.T @ Mf
        Sxy = B.T @ B
        Sx = B.T @ Mf
        Sxx = B2.T @ Mf
        with np.errstate(invalid="ignore", divide="ignore"):
            cov = Sxy - Sx * Sx.T / C
            var_f = Sxx - Sx * Sx / C
            var_g = Sxx.T - (Sx.T * Sx.T) / C
            r = np.where(
                (C >= MIN_BOARDS) & (var_f > 1e-12) & (var_g > 1e-12),
                cov / np.sqrt(var_f * var_g),
                np.nan,
            )
        np.fill_diagonal(r, 1.0)
        rho[t] = np.clip(r, -1.0, 1.0)
    return rho


def _rho_bar(rho: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    valid = np.isfinite(rho).sum(axis=0)
    with np.errstate(invalid="ignore"):
        rbar = np.nanmean(rho, axis=0)
    rbar = np.where(valid >= MIN_PAIR_DAYS, rbar, np.nan)
    rbar = (rbar + rbar.T) / 2.0
    np.fill_diagonal(rbar, 1.0)
    return rbar, valid


def _distance(rbar: np.ndarray) -> np.ndarray:
    d = 1.0 - np.abs(rbar)
    d = np.where(np.isfinite(d), d, 1.0)
    d = (d + d.T) / 2.0
    np.fill_diagonal(d, 0.0)
    return d


def _partition(rbar: np.ndarray, cut: float) -> tuple[np.ndarray, Any]:
    d = _distance(rbar)
    Z = linkage(squareform(d, checks=False), method="average")
    labels = fcluster(Z, t=cut, criterion="distance")
    return labels, Z


def _pick_rep(
    members: list[str],
    metrics: dict[str, dict[str, Any]],
) -> str:
    # post_cov 高 -> median minority 高 -> usable days 多 -> key 字典序
    def key(name: str) -> tuple[float, float, int, str]:
        m = metrics[name]
        return (
            -float(m["post_cov"]),
            -float(m["median_minority"]),
            -int(m["usable_days"]),
            name,
        )

    return sorted(members, key=key)[0]


def _cluster_rows(
    labels: np.ndarray,
    keys: list[str],
    rbar: np.ndarray,
    metrics: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for lab in sorted(set(int(x) for x in labels)):
        pos = [i for i, v in enumerate(labels.tolist()) if int(v) == lab]
        members = [keys[i] for i in pos]
        if len(pos) == 1:
            core = members
            dropped: list[str] = []
            conflict = False
        else:
            rr = np.nan_to_num(rbar[np.ix_(pos, pos)], nan=0.0)
            best_anchor = 0
            best_key: Optional[tuple[float, float, int, str]] = None
            for a in range(len(pos)):
                core_a = [j for j in range(len(pos)) if rr[a, j] >= 0.0]
                if not core_a:
                    continue
                mean_abs = float(np.mean(np.abs(rr[a, core_a])))
                mean_cov = float(np.mean([metrics[members[j]]["post_cov"] for j in core_a]))
                cand = (-float(len(core_a)), -mean_abs, -mean_cov, members[a])
                if best_key is None or cand < best_key:
                    best_key = cand
                    best_anchor = a
            core_pos = [j for j in range(len(pos)) if rr[best_anchor, j] >= 0.0]
            core = [members[j] for j in core_pos]
            dropped = [m for m in members if m not in core]
            conflict = len(core) == 1 and len(members) > 1
        if not conflict:
            dropped = [m for m in members if m not in core]
        rows.append(
            {
                "cluster": lab,
                "size": len(members),
                "members": members,
                "core": core,
                "polarity_dropped": dropped,
                "polarity_conflict": bool(conflict),
            }
        )
    return rows


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 canonical dedup (offline, train-only)")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    parser.add_argument("--expected-method-sha256", default=None)
    args = parser.parse_args(argv)

    method_sha = _sha256(METHOD_DOC)
    if args.expected_method_sha256 and args.expected_method_sha256 != method_sha:
        raise SystemExit("method doc sha256 mismatch; refusing to run")

    dates, codes, x, accessed = _load_panel()
    print(f"rows={len(dates)} days={len(set(dates.tolist()))} boards={len(set(codes.tolist()))}")

    new_raw, new_keys = _build_new_factors(dates, codes)
    factors = list(WEIGHTED_KEYS) + list(new_keys)
    assert len(factors) == 89, f"expected 89 factors, got {len(factors)}"
    M = np.concatenate([x, new_raw], axis=1)

    train_mask = (dates >= TRAIN_START) & (dates <= TRAIN_END)
    train_dates = sorted(set(dates[train_mask].tolist()))
    assert len(train_dates) == 356, f"expected 356 train days, got {len(train_dates)}"
    by_date: dict[str, list[int]] = defaultdict(list)
    for i, d in enumerate(dates.tolist()):
        if train_mask[i]:
            by_date[d].append(i)
    day_rows = [np.asarray(by_date[d], dtype=int) for d in train_dates]

    print("S1 eligibility ...", flush=True)
    metrics = _s1_metrics(M, factors, day_rows)
    admitted = [k for k in factors if metrics[k]["admitted"]]
    excluded = {k: metrics[k]["reject_reasons"] for k in factors if not metrics[k]["admitted"]}
    print(f"admitted={len(admitted)} excluded={len(excluded)}")
    for k, r in excluded.items():
        print(f"  - {k}: {','.join(r)}")
    if len(admitted) < MIN_UNIVERSE:
        result = {
            "meta": {"status": "aborted_thin_universe", "method_sha256": method_sha,
                     "dataset_sha256": _sha256(DATASET), "access_log": accessed},
            "s1": {"metrics": metrics, "admitted": admitted, "excluded": excluded},
        }
        Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return 2

    leads = [int(metrics[k]["lead"]) for k in admitted]
    burn_in = max(leads)
    window_dates = train_dates[burn_in:]
    print(f"burn-in L={burn_in} window={len(window_dates)}d")
    win_rows = [np.asarray(by_date[d], dtype=int) for d in window_dates]

    adm_idx = [factors.index(k) for k in admitted]
    print("daily rho ...", flush=True)
    rho = _daily_rho(M, adm_idx, win_rows)
    rbar, valid_days = _rho_bar(rho)
    print(f"rho tensor {rho.shape}")

    # S2 语义同一性
    print("S2 semantic map ...", flush=True)
    adm_pos = {k: i for i, k in enumerate(admitted)}
    active_groups: list[dict[str, Any]] = []
    inactive_groups: list[dict[str, Any]] = []
    for g in SEMANTIC_GROUPS:
        members = list(g["members"])
        if not all(m in adm_pos for m in members):
            inactive_groups.append({
                "canonical_id": g["canonical_id"],
                "members": members,
                "reason": "member_not_admitted",
            })
            continue
        pos = [adm_pos[m] for m in members]
        signs = [float(rbar[i, j]) for a, i in enumerate(pos) for j in pos[a + 1 :]]
        if any(s < 0 for s in signs):
            result = {
                "meta": {"status": "aborted_semantic_sign_bug", "method_sha256": method_sha,
                         "dataset_sha256": _sha256(DATASET), "access_log": accessed},
                "semantic_group": g,
                "pairwise_rho": signs,
                "s1": {"admitted": admitted, "excluded": excluded},
            }
            Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            return 2
        rep = _pick_rep(members, metrics)
        active_groups.append({
            "canonical_id": g["canonical_id"],
            "members": members,
            "representative": rep,
            "evidence": g["evidence"],
            "note": g["note"],
            "pairwise_rho": [round(s, 6) for s in signs],
        })

    grouped: dict[str, str] = {}
    for g in active_groups:
        for m in g["members"]:
            grouped[m] = g["representative"]
    unit_keys: list[str] = []
    for k in admitted:
        if k in grouped and grouped[k] != k:
            continue
        unit_keys.append(k)
    unit_pos = [adm_pos[k] for k in unit_keys]
    rbar_units = rbar[np.ix_(unit_pos, unit_pos)]
    print(f"units after S2={len(unit_keys)}")

    # S0 镜像审计
    print("S0 mirror audit ...", flush=True)
    registry = {tuple(sorted(p)) for p in MIRROR_REGISTRY}
    mirror_pairs: list[dict[str, Any]] = []
    unregistered: list[dict[str, Any]] = []
    competing: list[dict[str, Any]] = []
    for i in range(len(unit_keys)):
        for j in range(i + 1, len(unit_keys)):
            r = float(rbar_units[i, j])
            if not np.isfinite(r) or r > COMPETING_RHO:
                continue
            pair = tuple(sorted((unit_keys[i], unit_keys[j])))
            rec = {"a": pair[0], "b": pair[1], "rho": round(r, 6),
                   "registered": pair in registry}
            mirror_pairs.append(rec)
            if pair not in registry and r <= MIRROR_ABORT:
                unregistered.append(rec)
            elif pair not in registry:
                competing.append(rec)
    if competing:
        print(f"competing_pairs={len(competing)} (recorded, not aborted)")
    if unregistered:
        result = {
            "meta": {"status": "aborted_unregistered_mirror", "method_sha256": method_sha,
                     "dataset_sha256": _sha256(DATASET), "access_log": accessed,
                     "train": [TRAIN_START, TRAIN_END], "train_days": len(train_dates),
                     "burn_in": burn_in, "window_days": len(window_dates),
                     "universe": len(factors), "admitted": len(admitted)},
            "mirror_pairs": mirror_pairs,
            "competing_pairs": competing,
            "unregistered": unregistered,
            "s1": {"metrics": metrics, "admitted": admitted, "excluded": excluded},
            "s2": {"semantic_groups": active_groups, "inactive_groups": inactive_groups,
                   "units_after_s2": len(unit_keys)},
        }
        Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return 2

    # S3 统计同一性（只合并正相关）
    print("S3 statistical identity ...", flush=True)
    parent = list(range(len(unit_keys)))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(len(unit_keys)):
        for j in range(i + 1, len(unit_keys)):
            r = float(rbar_units[i, j])
            if np.isfinite(r) and r >= IDENTITY_RHO:
                union(i, j)
    comps: dict[int, list[int]] = defaultdict(list)
    for i in range(len(unit_keys)):
        comps[find(i)].append(i)
    identity_merges: list[dict[str, Any]] = []
    s3_pos: list[int] = []
    for root, pos in sorted(comps.items()):
        if len(pos) == 1:
            s3_pos.append(pos[0])
            continue
        members = [unit_keys[i] for i in pos]
        rep = _pick_rep(members, metrics)
        identity_merges.append({
            "representative": rep,
            "members": members,
            "rho_min": round(float(min(rbar_units[i, j] for a, i in enumerate(pos) for j in pos[a + 1:])), 6),
        })
        s3_pos.append(unit_keys.index(rep))
    s3_pos = sorted(s3_pos)
    assert len(set(s3_pos)) == len(s3_pos), "duplicate S3 representative position"
    s3_keys = [unit_keys[i] for i in s3_pos]
    s3_adm = [unit_pos[i] for i in s3_pos]
    s3_rho = rbar[np.ix_(s3_adm, s3_adm)]
    s3_rho_t = rho[:, s3_adm][:, :, s3_adm]
    print(f"units after S3={len(s3_keys)} merges={len(identity_merges)}")

    # S4 聚簇
    print("S4 clustering ...", flush=True)
    labels, Z = _partition(s3_rho, TAU_CUT)
    clusters = _cluster_rows(labels, s3_keys, s3_rho, metrics)
    main_clusters = [c for c in clusters if not c["polarity_conflict"]]
    print(f"clusters={len(clusters)} conflict={len(clusters)-len(main_clusters)}")
    for c in clusters:
        print(f"  C{c['cluster']:02d} n={c['size']:2d} core={len(c['core']):2d} "
              f"conflict={c['polarity_conflict']} {','.join(c['members'][:6])}"
              f"{'...' if c['size'] > 6 else ''}")

    # S5 稳定性
    print("S5 bootstrap ...", flush=True)
    T = s3_rho_t.shape[0]
    finite = np.isfinite(s3_rho_t)
    filled = np.nan_to_num(s3_rho_t, nan=0.0)
    # identity 稳定性走 **admitted 轴**（rho_t），不是 post-S3 轴
    adm_finite = np.isfinite(rho)
    adm_filled = np.nan_to_num(rho, nan=0.0)
    rng = np.random.default_rng(SEED)
    aris: list[float] = []
    counts: list[int] = []
    # identity 稳定性：S3 合并组内逐对
    id_pairs: list[tuple[int, int]] = []
    for g in identity_merges:
        pos = [unit_pos[unit_keys.index(m)] for m in g["members"]]
        for a, i in enumerate(pos):
            for j in pos[a + 1:]:
                id_pairs.append((i, j))
    id_hits = np.zeros(len(id_pairs), dtype=float)
    for _ in range(N_BOOTSTRAP):
        idx = rng.integers(0, T, T)
        cnt = np.bincount(idx, minlength=T).astype(float)
        num = np.tensordot(cnt, filled, axes=(0, 0))
        den = np.tensordot(cnt, finite.astype(float), axes=(0, 0))
        rb = np.divide(num, den, out=np.full_like(num, np.nan), where=den >= MIN_PAIR_DAYS)
        rb = (rb + rb.T) / 2.0
        np.fill_diagonal(rb, 1.0)
        lab, _ = _partition(rb, TAU_CUT)
        aris.append(float(adjusted_rand_score(labels, lab)))
        counts.append(int(len(set(lab.tolist()))))
        for p, (i, j) in enumerate(id_pairs):
            num_ij = float(np.dot(cnt, adm_filled[:, i, j]))
            den_ij = float(np.dot(cnt, adm_finite[:, i, j]))
            if den_ij > 0 and num_ij / den_ij >= IDENTITY_RHO:
                id_hits[p] += 1.0
    aris_arr = np.asarray(aris)
    stability = {
        "ari_median": round(float(np.median(aris_arr)), 6),
        "ari_p10": round(float(np.percentile(aris_arr, 10)), 6),
        "ari_mean": round(float(np.mean(aris_arr)), 6),
        "cluster_count_median": int(np.median(counts)),
        "cluster_count_p10": int(np.percentile(counts, 10)),
        "cluster_count_p90": int(np.percentile(counts, 90)),
        "identity_pairs": len(id_pairs),
        "identity_stability": (
            round(float(id_hits.mean() / N_BOOTSTRAP), 6) if len(id_pairs) else None
        ),
    }
    stable = stability["ari_median"] >= 0.70 and stability["ari_p10"] >= 0.50
    print(f"ARI median={stability['ari_median']:.3f} p10={stability['ari_p10']:.3f} stable={stable}")

    # 敏感性（仅诊断，主划分已固定）
    sens: dict[str, Any] = {}
    for name, cut in (("tau_0.85", 0.15), ("tau_0.95", 0.05)):
        lab, _ = _partition(s3_rho, cut)
        sens[name] = {
            "cut": cut,
            "clusters": int(len(set(lab.tolist()))),
            "ari_vs_primary": round(float(adjusted_rand_score(labels, lab)), 6),
        }

    clusters_by_hash = [
        {"cluster": int(c["cluster"]), "members": c["members"]} for c in clusters
    ]
    status = "structure_valid" if stable else "structure_unstable"
    result = {
        "meta": {
            "status": status,
            "method_sha256": method_sha,
            "dataset_sha256": _sha256(DATASET),
            "board_cache_sha256": _sha256(BOARD_CACHE),
            "dataset": str(DATASET.relative_to(ROOT)),
            "access_log": accessed,
            "train": [TRAIN_START, TRAIN_END],
            "train_days": len(train_dates),
            "burn_in": burn_in,
            "window_days": len(window_dates),
            "universe": len(factors),
            "admitted": len(admitted),
            "units_after_s2": len(unit_keys),
            "units_after_s3": len(s3_keys),
            "clusters": len(clusters),
            "tau": 0.90,
            "linkage": "average",
            "bootstrap": N_BOOTSTRAP,
            "seed": SEED,
            "primary_partition_sha256": _partition_sha(clusters_by_hash),
        },
        "s1": {
            "metrics": metrics,
            "admitted": admitted,
            "excluded": excluded,
        },
        "s2": {
            "semantic_groups": active_groups,
            "inactive_groups": inactive_groups,
            "mirror_registry": [list(p) for p in MIRROR_REGISTRY],
        },
        "s0": {"mirror_pairs": mirror_pairs, "competing_pairs": competing},
        "s3": {"identity_merges": identity_merges, "units": s3_keys},
        "s4": {"clusters": clusters, "main_composite_clusters": [c["cluster"] for c in main_clusters]},
        "s5": {"stability": stability, "sensitivity": sens},
    }
    Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"written {args.json}")
    print(f"status={status} main_clusters={len(main_clusters)}")
    return 0 if stable else 3


if __name__ == "__main__":
    raise SystemExit(main())
