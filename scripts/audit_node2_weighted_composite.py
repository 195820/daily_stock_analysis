#!/usr/bin/env python
# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Node 2 加权多因子复合（预注册 2026-11-26，冻结口径，离线只读）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_WEIGHTED_COMPOSITE_PREREGISTRATION_20261126.md`

回答：**先确认因子，再拟合非负线性权重，能否在 OOS 上超过当前生产单因子
`c_ma60_bias`？**

口径（冻结，实现前不得改）：
- 数据：`data/_replay/board_ohlcv_cache.json` + `index_ohlcv_cache.json`；
- 主标签 `quiet8`（T+N 绝对≥8% 且窗口内无单日 close-to-close ≥4%），副标签 `abs8`；
- regime：`000300.SH` close > MA60 → bull，否则 bear；
- 因子：52 冻结因子剔除 5 个 `e_family_*` = 47；train 覆盖率 ≥80%；
- 因子确认：日截面 signed Spearman（方向调整后）跨日平均 → average linkage → 9–12 簇，
  优先 10；每簇代表：覆盖率优先 + 牛/熊单因子 quiet8 AUC>0.5 + ≥4/5 折同向；
- 权重：非负 logistic（L2 只罚权重），λ∈{0.01,0.1,1,10}，N∈{5,10,20}；
- 外层：牛/熊各留最近 20% 做 holdout，剩余 80% 每个 regime 切 5 连续块；
  每折验证 = 1 牛块 + 1 熊块，训练 = 其余 8 块，验证块前后 purge/embargo N 日；
- 内层：4 折同规则，仅用于选 N/λ（recall@30，log loss 只做 tie-break）；
- 主判据：holdout `quiet8` recall@30 同日配对差 block bootstrap（块长=N，2000 次，
  seed 42）CI95 下界 > 0；guardrail：牛/熊不得显著为负、top5 alpha 不得显著为负。

实现层冻结补充（预注册未逐字规定、必须在使用前固定并写入报告）：
1. 因子在每日截面上取 midrank 百分位（0-1）并按经济方向翻转；缺失填 **0.5**
   （与 §4.1「缺失统一填 0.5」一致，也是唯一能聚合不同量纲因子的口径）。
2. 因子确认的单因子 AUC 用 **N=5** 的 `quiet8`（§0 的历史审计主口径 T+5）。
3. 覆盖率 = 训练行中有值比例；AUC 只用有值行，避免中性填充稀释。
4. fold 内因子确认的 purge 用 **max(N 网格)=20**，保证任一候选 N 都不前视。
5. N/λ 稳定性（停止规则 3）= 外层 5 折所选 N 与众数一致 <3 折，或 λ 众数 <3 折。
6. 因子「公式更简单」排序键 = 运算符/括号字符数，再按公式长度、因子名。
7. holdout 边界：最终模型训练集剔除「标签窗口可能触达 holdout」的 dev 日
   （保守口径：首个 holdout 日往前 N 个交易日截断）。
8. 最终模型 in-sample 指标在训练行上报，仅用于观察过拟合形态，不参与判定。

用法：
    python scripts/audit_node2_weighted_composite.py \
        --json data/_replay/node2_weighted_composite.json
    python scripts/audit_node2_weighted_composite.py --max-days 120 --bootstrap 200  # 冒烟
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from statistics import mean, median
from typing import Any, Optional

import numpy as np
import pandas as pd
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.optimize import minimize
from scipy.spatial.distance import squareform
from scipy.special import expit
from sklearn.metrics import log_loss as sklearn_log_loss
from sklearn.metrics import roc_auc_score

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import block_bootstrap_stats  # noqa: E402
from src.got.nodes.aggregator import PRE_RANK_K, AggregatorNode  # noqa: E402

from scripts.audit_node2_b_residual import (  # noqa: E402
    RESIDUAL_KEYS,
    RESIDUAL_SPECS,
    _daily_value,
    compute_board_residual,
)
from scripts.audit_node2_factor_ceiling import (  # noqa: E402
    BURST_THRESHOLD,
    FACTOR_SPECS,
    QUIET_THRESHOLD,
    _has_burst,
    _midrank_pct,
    compute_board_factors,
)
from scripts.backtest_node2_v2 import OhlcvCache, _load_json  # noqa: E402
from scripts.backtest_node2_v2_universe import OHLCV_CACHE  # noqa: E402
from scripts.phase5_extended_audit import (  # noqa: E402
    _board_indices,
    _calendar,
    _features_at,
)

INDEX_CACHE = ROOT / "data" / "_replay" / "index_ohlcv_cache.json"
REGIME_INDEX = "000300.SH"
CARD_PATH_DEFAULT = ROOT / "data" / "_replay" / "node2_weighted_model_card.json"

# ── 冻结协议常量 ────────────────────────────────────────────────────────

K_DEFAULT = PRE_RANK_K  # 30
N_GRID: tuple[int, ...] = (5, 10, 20)
LAMBDA_GRID: tuple[float, ...] = (0.01, 0.1, 1.0, 10.0)
N_FOLDS = 5
INNER_FOLDS = 4
HOLDOUT_SHARE = 0.20
COVERAGE_MIN = 0.80
SIGN_FOLDS_MIN = 4
JACCARD_MEDIAN_MIN = 0.60
N_LAMBDA_MODE_MIN = 3
MIN_UNIVERSE = 20
FACTOR_LABEL_N = 5
N_BOOTSTRAP = 2000
BLOCK_SEED = 42
CLUSTER_TARGETS: tuple[int, ...] = (10, 9, 11, 12)
CLUSTER_MIN, CLUSTER_MAX = 9, 12

EXCLUDED_FAMILY_KEYS = tuple(
    spec.key for spec in FACTOR_SPECS if spec.key.startswith("e_family_")
)
WEIGHTED_SPECS = tuple(
    spec for spec in (*FACTOR_SPECS, *RESIDUAL_SPECS)
    if spec.key not in EXCLUDED_FAMILY_KEYS
)
WEIGHTED_KEYS = tuple(spec.key for spec in WEIGHTED_SPECS)
SPEC_BY_KEY = {spec.key: spec for spec in WEIGHTED_SPECS}
assert len(WEIGHTED_KEYS) == 47, f"expected 47 factors, got {len(WEIGHTED_KEYS)}"
assert len(set(WEIGHTED_KEYS)) == 47
assert len(EXCLUDED_FAMILY_KEYS) == 5

MEANINGFUL_KEYS = (
    "mean", "median", "ci95", "block_ci95", "p_gt0", "p_lt0",
    "n_days", "n_blocks", "n_rows",
)


# ── regime / 切分（纯函数，测试覆盖）─────────────────────────────────────


def regime_map(index_entry: list[dict]) -> dict[str, str]:
    """`000300.SH` MA60 二分类；MA60 未就绪日不参与。"""
    closes = np.asarray([float(row["close"]) for row in index_entry], dtype=float)
    dates = [str(row["date"]) for row in index_entry]
    out: dict[str, str] = {}
    if len(closes) < 60:
        return out
    for i in range(59, len(closes)):
        ma = float(np.mean(closes[i - 59:i + 1]))
        if not np.isfinite(ma) or ma <= 0:
            continue
        out[dates[i]] = "bull" if closes[i] > ma else "bear"
    return out


def split_holdout(days: list[str], share: float = HOLDOUT_SHARE) -> tuple[list[str], list[str]]:
    """dev / holdout = 前 (1-share) 与最近 share（regime 内按时间）。"""
    ordered = sorted(days)
    n_hold = max(1, int(round(len(ordered) * share)))
    if n_hold >= len(ordered):
        n_hold = max(1, len(ordered) - 1)
    return ordered[:-n_hold], ordered[-n_hold:]


def contiguous_blocks(days: list[str], n_blocks: int) -> list[list[str]]:
    """按时间切 n 个连续块（长度差 ≤1）。"""
    ordered = sorted(days)
    if len(ordered) < n_blocks:
        raise ValueError(f"days={len(ordered)} < blocks={n_blocks}")
    return [list(chunk) for chunk in np.array_split(np.asarray(ordered, dtype=object), n_blocks)]


def purge_around(
    train_days: list[str],
    val_groups: list[list[str]],
    horizon: int,
    calendar_pos: dict[str, int],
) -> list[str]:
    """剔除训练日中落在任一验证块前后 horizon 个交易日内的日期。"""
    blocked: set[str] = set()
    for group in val_groups:
        if not group:
            continue
        lo = min(calendar_pos[d] for d in group) - horizon
        hi = max(calendar_pos[d] for d in group) + horizon
        blocked.update(
            d for d in train_days if lo <= calendar_pos[d] <= hi
        )
    return [d for d in train_days if d not in blocked]


def jaccard(a: set[str], b: set[str]) -> float:
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def jaccard_median(sets: list[set[str]]) -> float:
    values = [
        jaccard(sets[i], sets[j])
        for i in range(len(sets))
        for j in range(i + 1, len(sets))
    ]
    return float(median(values)) if values else 0.0


# ── 数据集 ──────────────────────────────────────────────────────────────


@dataclass
class Dataset:
    x: np.ndarray                      # rows × 47, NaN = 缺失
    present: np.ndarray                # rows × 47 bool
    dates: np.ndarray                  # per-row iso date
    codes: np.ndarray                  # per-row board code
    regime: np.ndarray                 # per-row bull/bear
    labels: dict[int, dict[str, np.ndarray]]
    day_slices: dict[str, tuple[int, int]]
    day_meta: dict[str, dict[str, Any]]
    calendar: list[str]

    def rows(self, days: list[str]) -> np.ndarray:
        chunks = [np.arange(*self.day_slices[d]) for d in days if d in self.day_slices]
        if not chunks:
            return np.array([], dtype=int)
        return np.concatenate(chunks)


def _ma60_bias(entry: dict, j: int) -> Optional[float]:
    closes = entry.get("close") or []
    if j < 59 or j >= len(closes):
        return None
    close = closes[j]
    window = closes[j - 59:j + 1]
    if not close or any(v is None for v in window):
        return None
    ma = sum(float(v) for v in window) / 60.0
    if ma <= 0:
        return None
    return float(close) / ma - 1.0


def build_dataset(
    payload: dict[str, dict],
    indices: dict[str, dict[str, int]],
    calendar: list[str],
    regimes: dict[str, str],
    *,
    max_days: Optional[int] = None,
) -> Dataset:
    """逐日构建 47 因子截面百分位 + 每 N 标签 + 生产 baseline 短名单。"""
    cal = calendar[-max_days:] if max_days else list(calendar)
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
    caches = {n: OhlcvCache(payload, forward_days=n) for n in N_GRID}
    x_blocks: list[np.ndarray] = []
    p_blocks: list[np.ndarray] = []
    date_rows: list[np.ndarray] = []
    code_rows: list[np.ndarray] = []
    regime_rows: list[np.ndarray] = []
    label_blocks = {
        n: {"quiet": [], "abs": [], "ret": []} for n in N_GRID
    }
    day_slices: dict[str, tuple[int, int]] = {}
    day_meta: dict[str, dict[str, Any]] = {}
    total = 0

    print(f"扫描 {len(cal)} 日（47 因子截面）…", flush=True)
    for pos, iso in enumerate(cal, 1):
        if pos % 50 == 0 or pos == len(cal):
            print(f"  days {pos}/{len(cal)} {iso}", flush=True)
        if iso not in regimes:
            continue
        day = datetime.strptime(iso, "%Y-%m-%d").date()
        features, ranked, _ = _features_at(payload, indices, iso, gate=False)
        if not features:
            continue
        feat_by = {f.code: f for f in features}
        codes = sorted(feat_by)
        jmap = {c: indices[c][iso] for c in codes}

        mom20: dict[str, float] = {}
        for c in codes:
            j = jmap[c]
            closes = payload[c].get("close") or []
            if j >= 20 and closes[j - 20] and closes[j]:
                mom20[c] = closes[j] / closes[j - 20] - 1.0
        market_avg = mean(mom20.values()) if mom20 else 0.0

        raw: dict[str, dict[str, float]] = {key: {} for key in WEIGHTED_KEYS}
        for c in codes:
            j = jmap[c]
            indicators = ranked.get(c) or {}
            entry = payload[c]
            for key in WEIGHTED_KEYS:
                if key == "e_market_rs_20":
                    value: Optional[float] = (
                        mom20[c] - market_avg if c in mom20 else None
                    )
                elif key in RESIDUAL_KEYS:
                    value = _daily_value(key, residual_arrays[c], j, indicators)
                else:
                    value = float(base_arrays[c][key][j])
                    if not np.isfinite(value):
                        value = None
                if value is not None and np.isfinite(float(value)):
                    raw[key][c] = float(value)

        pct: dict[str, dict[str, float]] = {}
        for spec in WEIGHTED_SPECS:
            values = _midrank_pct(raw[spec.key])
            if spec.direction < 0:
                values = {c: 1.0 - v for c, v in values.items()}
            pct[spec.key] = values

        # 生产 baseline：带 ma60_bias 的 features → 生产 `_pre_rank_features`
        for c in codes:
            bias = _ma60_bias(payload[c], jmap[c])
            if bias is not None:
                feat_by[c].indicators["ma60_bias"] = bias
        shortlist = node._pre_rank_features([feat_by[c] for c in codes])
        baseline_codes = [f.code for f in shortlist]
        all_ma60 = all("ma60_bias" in feat_by[c].indicators for c in codes)
        ma60_order = sorted(
            codes,
            key=lambda c: (-feat_by[c].indicators.get("ma60_bias", -np.inf), c),
        )[:K_DEFAULT]
        baseline_match = all_ma60 and baseline_codes == ma60_order

        x_block = np.full((len(codes), len(WEIGHTED_KEYS)), np.nan, dtype=np.float32)
        p_block = np.zeros((len(codes), len(WEIGHTED_KEYS)), dtype=bool)
        for i, c in enumerate(codes):
            for f_idx, key in enumerate(WEIGHTED_KEYS):
                if c in pct[key]:
                    x_block[i, f_idx] = pct[key][c]
                    p_block[i, f_idx] = True

        quiet_counts: dict[int, int] = {}
        abs_counts: dict[int, int] = {}
        per_n: dict[int, dict[str, np.ndarray]] = {}
        for n in N_GRID:
            cache = caches[n]
            quiet = np.full(len(codes), -1, dtype=np.int8)
            abs8 = np.full(len(codes), -1, dtype=np.int8)
            ret = np.full(len(codes), np.nan, dtype=np.float32)
            for i, c in enumerate(codes):
                value = cache.forward_return(c, day)
                if value is None:
                    continue
                ret[i] = float(value)
                is_abs = value >= QUIET_THRESHOLD
                abs8[i] = 1 if is_abs else 0
                quiet[i] = (
                    1 if is_abs and not _has_burst(payload[c], jmap[c], n) else 0
                )
            per_n[n] = {"quiet": quiet, "abs": abs8, "ret": ret}
            quiet_counts[n] = int(np.sum(quiet == 1))
            abs_counts[n] = int(np.sum(abs8 == 1))

        start = total
        x_blocks.append(x_block)
        p_blocks.append(p_block)
        date_rows.append(np.full(len(codes), iso, dtype=object))
        code_rows.append(np.asarray(codes, dtype=object))
        regime_rows.append(np.full(len(codes), regimes[iso], dtype=object))
        for n in N_GRID:
            for key in ("quiet", "abs", "ret"):
                label_blocks[n][key].append(per_n[n][key])
        total += len(codes)
        day_slices[iso] = (start, total)
        day_meta[iso] = {
            "regime": regimes[iso],
            "eligible": len(codes),
            "baseline_codes": baseline_codes,
            "baseline_matches_ma60": bool(baseline_match),
            "all_have_ma60": bool(all_ma60),
            "quiet_counts": quiet_counts,
            "abs_counts": abs_counts,
        }

    if not x_blocks:
        raise SystemExit("没有可用截面")
    x = np.vstack(x_blocks)
    present = np.vstack(p_blocks)
    labels = {
        n: {key: np.concatenate(label_blocks[n][key]) for key in ("quiet", "abs", "ret")}
        for n in N_GRID
    }
    print(
        f"数据集：{x.shape[0]} 行 × {x.shape[1]} 因子，{len(day_slices)} 日",
        flush=True,
    )
    return Dataset(
        x=x,
        present=present,
        dates=np.concatenate(date_rows),
        codes=np.concatenate(code_rows),
        regime=np.concatenate(regime_rows),
        labels=labels,
        day_slices=day_slices,
        day_meta=day_meta,
        calendar=cal,
    )


# ── 因子确认 ────────────────────────────────────────────────────────────


def factor_coverage(ds: Dataset, rows: np.ndarray) -> dict[str, float]:
    if len(rows) == 0:
        return {key: 0.0 for key in WEIGHTED_KEYS}
    values = ds.present[rows].mean(axis=0)
    return {key: float(values[i]) for i, key in enumerate(WEIGHTED_KEYS)}


def _auc_or_none(y: np.ndarray, scores: np.ndarray) -> Optional[float]:
    if len(y) < MIN_UNIVERSE:
        return None
    if int(y.min()) == int(y.max()):
        return None
    return float(roc_auc_score(y, scores))


def factor_auc(
    ds: Dataset, rows: np.ndarray, horizon: int = FACTOR_LABEL_N
) -> dict[str, dict[str, Optional[float]]]:
    """单因子 quiet8 AUC；只用有值行。"""
    y_all = ds.labels[horizon]["quiet"][rows]
    regime = ds.regime[rows]
    out: dict[str, dict[str, Optional[float]]] = {"bull": {}, "bear": {}, "pooled": {}}
    for f_idx, key in enumerate(WEIGHTED_KEYS):
        present = ds.present[rows, f_idx] & (y_all >= 0)
        if not present.any():
            for group in out:
                out[group][key] = None
            continue
        scores = ds.x[rows[present], f_idx].astype(float)
        y = y_all[present]
        out["pooled"][key] = _auc_or_none(y, scores)
        for group, mask in (
            ("bull", regime[present] == "bull"),
            ("bear", regime[present] == "bear"),
        ):
            out[group][key] = (
                _auc_or_none(y[mask], scores[mask]) if mask.any() else None
            )
    return out


def signed_corr_matrix(
    ds: Dataset,
    days: list[str],
    keys: tuple[str, ...] = WEIGHTED_KEYS,
) -> np.ndarray:
    """日截面 signed Spearman 的跨日平均（缺失值成对排除）。"""
    key_idx = [WEIGHTED_KEYS.index(k) for k in keys]
    p = len(key_idx)
    acc = np.zeros((p, p), dtype=float)
    cnt = np.zeros((p, p), dtype=float)
    for day in days:
        lo, hi = ds.day_slices[day]
        block = ds.x[lo:hi][:, key_idx]
        if block.shape[0] < MIN_UNIVERSE:
            continue
        corr = pd.DataFrame(block).corr(method="spearman", min_periods=10).to_numpy()
        mask = np.isfinite(corr)
        acc[mask] += corr[mask]
        cnt[mask] += 1.0
    avg = np.divide(acc, cnt, out=np.zeros_like(acc), where=cnt > 0)
    return avg


def cluster_partition(
    corr: np.ndarray,
    keys: tuple[str, ...],
    *,
    targets: tuple[int, ...] = CLUSTER_TARGETS,
) -> tuple[dict[str, int], int]:
    """average linkage + dendrogram 切到 9–12 簇（优先 10）。"""
    p = len(keys)
    if p == 0:
        return {}, 0
    dist = np.clip(1.0 - corr, 0.0, 2.0)
    np.fill_diagonal(dist, 0.0)
    matrix = squareform(dist, checks=False)
    tree = linkage(matrix, method="average")
    chosen: Optional[np.ndarray] = None
    for k in targets:
        if k > p:
            continue
        labels = fcluster(tree, k, criterion="maxclust")
        if len(set(labels.tolist())) == k:
            chosen = labels
            break
    if chosen is None:
        chosen = fcluster(tree, min(10, p), criterion="maxclust")
    labels_list = chosen.tolist()
    return {key: int(lab) for key, lab in zip(keys, labels_list)}, len(set(labels_list))


def formula_cost(spec) -> int:
    ops = sum(spec.formula.count(ch) for ch in "+-*/()")
    return int(ops)


def select_representatives(
    keys: tuple[str, ...],
    labels: dict[str, int],
    *,
    coverage: dict[str, float],
    auc_bull: dict[str, Optional[float]],
    auc_bear: dict[str, Optional[float]],
    stable: set[str],
) -> tuple[list[str], dict[int, list[str]], dict[int, str]]:
    """每簇选一个代表；无符号稳定成员 → 整簇淘汰。"""
    clusters: dict[int, list[str]] = {}
    for key in keys:
        clusters.setdefault(labels[key], []).append(key)
    reps: list[str] = []
    dropped: dict[int, str] = {}
    for lab in sorted(clusters):
        members = sorted(
            clusters[lab],
            key=lambda k: (
                -float(coverage.get(k, 0.0)),
                formula_cost(SPEC_BY_KEY[k]),
                len(SPEC_BY_KEY[k].formula),
                k,
            ),
        )
        picked: Optional[str] = None
        for key in members:
            if key not in stable:
                continue
            if float(auc_bull.get(key) or 0.0) <= 0.5:
                continue
            if float(auc_bear.get(key) or 0.0) <= 0.5:
                continue
            picked = key
            break
        if picked is None:
            dropped[lab] = "no_sign_stable_member"
        else:
            reps.append(picked)
    return reps, clusters, dropped


# ── 权重拟合 ────────────────────────────────────────────────────────────


def sample_weights(y: np.ndarray, regime: np.ndarray) -> np.ndarray:
    """每个 regime 总权重相等；regime 内正负类别平衡；无时间衰减。"""
    y = np.asarray(y, dtype=float)
    n = len(y)
    w = np.zeros(n, dtype=float)
    groups = [g for g in ("bull", "bear") if np.any(regime == g)]
    if not groups:
        return np.full(n, 1.0 / max(n, 1), dtype=float)
    per_group = 1.0 / len(groups)
    for group in groups:
        mask = regime == group
        pos = mask & (y == 1)
        neg = mask & (y == 0)
        if pos.any():
            w[pos] = per_group / (2.0 * pos.sum())
        if neg.any():
            w[neg] = per_group / (2.0 * neg.sum())
    return w


def fit_weighted_logistic(
    x: np.ndarray,
    y: np.ndarray,
    weights: np.ndarray,
    lam: float,
    *,
    maxiter: int = 1000,
) -> dict[str, Any]:
    """非负权重 logistic；L2 只罚权重，不罚截距。L-BFGS-B。"""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    weights = np.asarray(weights, dtype=float)
    n, p = x.shape

    def objective(theta: np.ndarray) -> tuple[float, np.ndarray]:
        w = theta[:-1]
        b = theta[-1]
        z = x @ w + b
        loss = float(
            np.sum(weights * (np.logaddexp(0.0, z) - y * z))
            + 0.5 * lam * float(w @ w)
        )
        residual = weights * (expit(z) - y)
        grad_w = x.T @ residual + lam * w
        grad_b = float(residual.sum())
        return loss, np.concatenate([grad_w, [grad_b]])

    x0 = np.concatenate([np.full(p, 0.1, dtype=float), [0.0]])
    bounds = [(0.0, None)] * p + [(None, None)]
    result = minimize(
        objective,
        x0,
        jac=True,
        method="L-BFGS-B",
        bounds=bounds,
        options={"maxiter": maxiter, "ftol": 1e-12, "gtol": 1e-9},
    )
    return {
        "weights": np.clip(result.x[:-1], 0.0, None),
        "intercept": float(result.x[-1]),
        "loss": float(result.fun),
        "success": bool(result.success),
        "iterations": int(result.nit),
    }


def _model_matrix(ds: Dataset, rows: np.ndarray, rep_idx: list[int]) -> np.ndarray:
    block = ds.x[np.ix_(rows, rep_idx)].astype(np.float64)
    return np.where(np.isfinite(block), block, 0.5)


def fit_on_days(
    ds: Dataset,
    n: int,
    rep_idx: list[int],
    train_days: list[str],
    lam: float,
) -> dict[str, Any]:
    rows = ds.rows(train_days)
    y_all = ds.labels[n]["quiet"][rows]
    valid = y_all >= 0
    rows = rows[valid]
    y = y_all[valid].astype(float)
    if len(rows) == 0 or y.min() == y.max():
        return {"ok": False, "reason": "degenerate_train"}
    x = _model_matrix(ds, rows, rep_idx)
    weights = sample_weights(y, ds.regime[rows])
    fitted = fit_weighted_logistic(x, y, weights, lam)
    fitted["ok"] = True
    fitted["rows"] = rows
    fitted["train_logloss"] = float(
        sklearn_log_loss(y, expit(x @ fitted["weights"] + fitted["intercept"]))
    )
    fitted["train_auc"] = (
        float(roc_auc_score(y, expit(x @ fitted["weights"] + fitted["intercept"])))
        if y.min() != y.max() else None
    )
    return fitted


def predict_on_days(
    ds: Dataset,
    rows: np.ndarray,
    rep_idx: list[int],
    fitted: dict[str, Any],
) -> np.ndarray:
    if len(rows) == 0:
        return np.array([], dtype=float)
    x = _model_matrix(ds, rows, rep_idx)
    return x @ fitted["weights"] + fitted["intercept"]


# ── 评估 ────────────────────────────────────────────────────────────────


def _block_stats(
    by_day: dict[str, float],
    *,
    block_len: int,
    n_bootstrap: int,
) -> dict[str, Any]:
    if not by_day:
        return {
            "mean": None, "ci95": [None, None], "p_gt0": None, "p_lt0": None,
            "n_days": 0, "n_blocks": 0, "block_len": block_len,
        }
    stats = block_bootstrap_stats(
        {d: [v] for d, v in by_day.items()},
        block_len=block_len,
        n_bootstrap=n_bootstrap,
        seed=BLOCK_SEED,
    )
    return {
        "mean": stats["mean"],
        "ci95": stats["ci95"],
        "p_gt0": stats["p_gt0"],
        "p_lt0": stats["p_lt0"],
        "n_days": stats["n_days"],
        "n_blocks": stats["n_blocks"],
        "block_len": stats["block_len"],
    }


def daily_metrics(
    ds: Dataset,
    n: int,
    days: list[str],
    scores: np.ndarray,
    *,
    k: int = K_DEFAULT,
) -> dict[str, Any]:
    """逐日 recall@K（模型 vs 生产 baseline）、top5 alpha、pooled AUC/logloss。"""
    quiet_model: dict[str, float] = {}
    quiet_base: dict[str, float] = {}
    abs_model: dict[str, float] = {}
    abs_base: dict[str, float] = {}
    top5_model: dict[str, float] = {}
    top5_base: dict[str, float] = {}
    y_all: list[int] = []
    p_all: list[float] = []
    loss_rows: list[float] = []
    for day in days:
        if day not in ds.day_slices:
            continue
        lo, hi = ds.day_slices[day]
        yq = ds.labels[n]["quiet"][lo:hi]
        ya = ds.labels[n]["abs"][lo:hi]
        ret = ds.labels[n]["ret"][lo:hi].astype(float)
        score = scores[lo:hi]
        codes = ds.codes[lo:hi]
        valid = (yq >= 0) & np.isfinite(score)
        if not valid.any():
            continue
        valid_codes = set(codes[valid])
        base_top = [
            c for c in ds.day_meta[day]["baseline_codes"] if c in valid_codes
        ][:k]
        base_set = set(base_top)

        # quiet8 capacity
        positives = {c for c, v, ok in zip(codes, yq, valid) if ok and v == 1}
        if 1 <= len(positives) <= k:
            idx = np.flatnonzero(valid)
            order = sorted(idx, key=lambda i: (-float(score[i]), codes[i]))[:k]
            hits = sum(1 for i in order if codes[i] in positives)
            quiet_model[day] = hits / len(positives)
            quiet_base[day] = len(positives & base_set) / len(positives)

        # abs8 capacity
        abs_pos = {c for c, v, ok in zip(codes, ya, valid) if ok and v == 1}
        if 1 <= len(abs_pos) <= k:
            idx = np.flatnonzero(valid)
            order = sorted(idx, key=lambda i: (-float(score[i]), codes[i]))[:k]
            hits = sum(1 for i in order if codes[i] in abs_pos)
            abs_model[day] = hits / len(abs_pos)
            abs_base[day] = len(abs_pos & base_set) / len(abs_pos)

        # top5 alpha（quiet8 capacity 日）
        if 1 <= len(positives) <= k and valid.sum() >= 5:
            idx = np.flatnonzero(valid)
            order = sorted(idx, key=lambda i: (-float(score[i]), codes[i]))[:5]
            bench = float(np.nanmean(ret[valid]))
            if np.isfinite(bench):
                top5_model[day] = float(np.nanmean(ret[order])) - bench
                if len(base_top) >= 5:
                    base_idx = [
                        int(np.flatnonzero(codes == c)[0]) for c in base_top[:5]
                    ]
                    top5_base[day] = float(np.nanmean(ret[base_idx])) - bench

        y_all.extend(int(v) for v in yq[valid])
        p_all.extend(float(v) for v in score[valid])
        ret_v = ret[valid]
        p_v = score[valid]
        mask = np.isfinite(ret_v)
        if mask.any():
            loss_rows.extend(
                (float(np.logaddexp(0.0, s)) - float(y) * float(s))
                for y, s in zip(yq[valid][mask], p_v[mask])
            )
    diff = {d: quiet_model[d] - quiet_base[d] for d in quiet_model}
    abs_diff = {d: abs_model[d] - abs_base[d] for d in abs_model}
    top5_diff = {
        d: top5_model[d] - top5_base[d]
        for d in top5_model if d in top5_base
    }
    auc = (
        float(roc_auc_score(y_all, p_all))
        if y_all and 0 < sum(y_all) < len(y_all)
        else None
    )
    return {
        "quiet": {
            "model": _block_stats(quiet_model, block_len=n, n_bootstrap=N_BOOTSTRAP),
            "baseline": _block_stats(quiet_base, block_len=n, n_bootstrap=N_BOOTSTRAP),
            "diff": _block_stats(diff, block_len=n, n_bootstrap=N_BOOTSTRAP),
            "days": {"model": quiet_model, "baseline": quiet_base, "diff": diff},
        },
        "abs8": {
            "model": _block_stats(abs_model, block_len=n, n_bootstrap=N_BOOTSTRAP),
            "baseline": _block_stats(abs_base, block_len=n, n_bootstrap=N_BOOTSTRAP),
            "diff": _block_stats(abs_diff, block_len=n, n_bootstrap=N_BOOTSTRAP),
            "days": {"model": abs_model, "baseline": abs_base, "diff": abs_diff},
        },
        "top5": {
            "model_alpha": _block_stats(top5_model, block_len=n, n_bootstrap=N_BOOTSTRAP),
            "baseline_alpha": _block_stats(top5_base, block_len=n, n_bootstrap=N_BOOTSTRAP),
            "diff": _block_stats(top5_diff, block_len=n, n_bootstrap=N_BOOTSTRAP),
            "days": {"model": top5_model, "baseline": top5_base, "diff": top5_diff},
        },
        "auc": auc,
        "logloss": float(mean(loss_rows)) if loss_rows else None,
    }


def _compact(block: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in block.items() if k in MEANINGFUL_KEYS}


# ── 外层 / 内层 ─────────────────────────────────────────────────────────


@dataclass
class FoldSpec:
    index: int
    bull_val: list[str]
    bear_val: list[str]
    bull_train_blocks: list[list[str]]
    bear_train_blocks: list[list[str]]


def build_folds(blocks_bull: list[list[str]], blocks_bear: list[list[str]]) -> list[FoldSpec]:
    folds: list[FoldSpec] = []
    for i in range(N_FOLDS):
        folds.append(
            FoldSpec(
                index=i,
                bull_val=blocks_bull[i],
                bear_val=blocks_bear[i],
                bull_train_blocks=[b for j, b in enumerate(blocks_bull) if j != i],
                bear_train_blocks=[b for j, b in enumerate(blocks_bear) if j != i],
            )
        )
    return folds


def _fold_train_days(spec: FoldSpec) -> list[str]:
    return sorted(
        {d for block in (*spec.bull_train_blocks, *spec.bear_train_blocks) for d in block}
    )


def _inner_select(
    ds: Dataset,
    reps: list[str],
    inner_bull: list[list[str]],
    inner_bear: list[list[str]],
    calendar_pos: dict[str, int],
) -> dict[str, Any]:
    """内层 4 折选 N/λ（recall@30，log loss 只做 tie-break）。"""
    rep_idx = [WEIGHTED_KEYS.index(k) for k in reps]
    all_days = sorted({d for block in (*inner_bull, *inner_bear) for d in block})
    candidates: list[dict[str, Any]] = []
    for n in N_GRID:
        for lam in LAMBDA_GRID:
            fold_recalls: list[float] = []
            fold_losses: list[float] = []
            for j in range(len(inner_bull)):
                val_groups = [inner_bull[j], inner_bear[j]]
                val_days = sorted({d for g in val_groups for d in g})
                train_days = [d for d in all_days if d not in set(val_days)]
                train_days = purge_around(train_days, val_groups, n, calendar_pos)
                fitted = fit_on_days(ds, n, rep_idx, train_days, lam)
                if not fitted.get("ok"):
                    continue
                rows = ds.rows(val_days)
                if len(rows) == 0:
                    continue
                scores = predict_on_days(ds, rows, rep_idx, fitted)
                offsets: dict[str, tuple[int, int]] = {}
                cursor = 0
                for day in val_days:
                    lo, hi = ds.day_slices[day]
                    size = hi - lo
                    offsets[day] = (cursor, cursor + size)
                    cursor += size
                recall_days: list[float] = []
                loss_vals: list[float] = []
                for day in val_days:
                    lo, hi = ds.day_slices[day]
                    yq = ds.labels[n]["quiet"][lo:hi]
                    start, end = offsets[day]
                    sc = scores[start:end]
                    ok = (yq >= 0) & np.isfinite(sc)
                    if not ok.any():
                        continue
                    pos = {c for c, v, m in zip(ds.codes[lo:hi], yq, ok) if m and v == 1}
                    if 1 <= len(pos) <= K_DEFAULT:
                        idx = np.flatnonzero(ok)
                        order = sorted(idx, key=lambda i: (-float(sc[i]), ds.codes[lo + i]))[:K_DEFAULT]
                        recall_days.append(sum(1 for i in order if ds.codes[lo + i] in pos) / len(pos))
                    for y, s in zip(yq[ok], sc[ok]):
                        loss_vals.append(float(np.logaddexp(0.0, s)) - float(y) * float(s))
                if recall_days:
                    fold_recalls.append(float(mean(recall_days)))
                if loss_vals:
                    fold_losses.append(float(mean(loss_vals)))
            candidates.append({
                "n": n,
                "lambda": lam,
                "cv_recall": float(mean(fold_recalls)) if fold_recalls else None,
                "cv_logloss": float(mean(fold_losses)) if fold_losses else None,
                "folds_used": len(fold_recalls),
            })

    def key(c: dict[str, Any]):
        return (
            -(c["cv_recall"] if c["cv_recall"] is not None else -1.0),
            c["cv_logloss"] if c["cv_logloss"] is not None else 1e9,
            c["n"],
            c["lambda"],
        )

    ranked = sorted(candidates, key=key)
    best = ranked[0]
    return {"selected": best, "candidates": ranked}


def _evaluate_fold(
    ds: Dataset,
    n: int,
    reps: list[str],
    train_days: list[str],
    val_days: list[str],
    lam: float,
    calendar_pos: dict[str, int],
    val_groups: list[list[str]],
) -> dict[str, Any]:
    rep_idx = [WEIGHTED_KEYS.index(k) for k in reps]
    purged = purge_around(train_days, val_groups, n, calendar_pos)
    fitted = fit_on_days(ds, n, rep_idx, purged, lam)
    if not fitted.get("ok"):
        return {"ok": False, "reason": fitted.get("reason")}
    rows = ds.rows(val_days)
    scores = np.full(len(ds.codes), np.nan, dtype=float)
    scores[rows] = predict_on_days(ds, rows, rep_idx, fitted)
    metrics = daily_metrics(ds, n, val_days, scores)
    return {
        "ok": True,
        "n": n,
        "lambda": lam,
        "purged_train_days": len(purged),
        "weights": dict(zip(reps, fitted["weights"].tolist())),
        "intercept": fitted["intercept"],
        "train_logloss": fitted["train_logloss"],
        "train_auc": fitted["train_auc"],
        "metrics": metrics,
        "scores": scores,
    }


# ── 主流程 ──────────────────────────────────────────────────────────────


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, np.ndarray):
        return [_jsonable(v) for v in value.tolist()]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    return value


def sha256_file(path: Path) -> Optional[str]:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def run(
    *,
    n_bootstrap: int,
    max_days: Optional[int] = None,
) -> dict[str, Any]:
    global N_BOOTSTRAP
    N_BOOTSTRAP = int(n_bootstrap)
    started = time.time()
    payload = _load_json(OHLCV_CACHE) or {}
    if not payload:
        raise SystemExit(f"缺少缓存：{OHLCV_CACHE}")
    index_payload = _load_json(INDEX_CACHE) or {}
    if REGIME_INDEX not in index_payload:
        raise SystemExit(f"缺少指数缓存：{REGIME_INDEX}")
    regimes = regime_map(index_payload[REGIME_INDEX])
    calendar = _calendar(payload)
    indices = _board_indices(payload)

    ds = build_dataset(payload, indices, calendar, regimes, max_days=max_days)
    model_days = sorted(ds.day_slices)
    if len(model_days) < 200 and max_days is None:
        raise SystemExit("可用日不足")
    calendar_pos = {d: i for i, d in enumerate(ds.calendar)}
    dev_bull, hold_bull = split_holdout([d for d in model_days if ds.day_meta[d]["regime"] == "bull"])
    dev_bear, hold_bear = split_holdout([d for d in model_days if ds.day_meta[d]["regime"] == "bear"])
    blocks_bull = contiguous_blocks(dev_bull, N_FOLDS)
    blocks_bear = contiguous_blocks(dev_bear, N_FOLDS)
    folds = build_folds(blocks_bull, blocks_bear)

    print(
        f"dev bull/bear={len(dev_bull)}/{len(dev_bear)} "
        f"holdout bull/bear={len(hold_bull)}/{len(hold_bear)}",
        flush=True,
    )

    # 5 折因子确认 + 内层选参 + CV 预测
    fold_reports: list[dict[str, Any]] = []
    fold_rep_sets: list[set[str]] = []
    fold_selection: list[dict[str, Any]] = []
    cv_scores = np.full(len(ds.codes), np.nan, dtype=float)
    for spec in folds:
        print(f"\n=== outer fold {spec.index + 1}/{N_FOLDS} ===", flush=True)
        train_blocks_days = _fold_train_days(spec)
        purge20 = purge_around(
            train_blocks_days,
            [spec.bull_val, spec.bear_val],
            max(N_GRID),
            calendar_pos,
        )
        rows = ds.rows(purge20)
        coverage = factor_coverage(ds, rows)
        aucs = factor_auc(ds, rows)
        keys = tuple(k for k in WEIGHTED_KEYS if coverage.get(k, 0.0) >= COVERAGE_MIN)
        print(f"  coverage≥{COVERAGE_MIN:.0%}: {len(keys)}/47", flush=True)
        if len(keys) >= CLUSTER_MIN:
            corr = signed_corr_matrix(ds, purge20, keys)
            labels_map, n_clusters = cluster_partition(corr, keys)
        else:
            labels_map, n_clusters = {}, 0
        fold_reports.append({
            "fold": spec.index,
            "coverage": {k: round(float(v), 4) for k, v in coverage.items()},
            "eligible_factors": list(keys),
            "auc": {
                group: {k: (round(float(v), 4) if v is not None else None) for k, v in values.items()}
                for group, values in aucs.items()
            },
            "clusters": labels_map,
            "n_clusters": n_clusters,
            "purged_train_days": len(purge20),
        })

    # 跨折符号稳定性（只用 80% dev 的 5 个训练集）
    stable: set[str] = set()
    for key in WEIGHTED_KEYS:
        positive = 0
        for report in fold_reports:
            auc = report["auc"]["pooled"].get(key)
            if auc is not None and auc > 0.5:
                positive += 1
        if positive >= SIGN_FOLDS_MIN:
            stable.add(key)
    for report in fold_reports:
        keys = tuple(report["eligible_factors"])
        labels_map = report["clusters"]
        coverage = report["coverage"]
        auc_bull = report["auc"]["bull"]
        auc_bear = report["auc"]["bear"]
        reps, clusters, dropped = select_representatives(
            keys,
            labels_map,
            coverage=coverage,
            auc_bull=auc_bull,
            auc_bear=auc_bear,
            stable=stable,
        )
        report["reps"] = reps
        report["dropped_clusters"] = dropped
        fold_rep_sets.append(set(reps))
        print(f"  clusters={report['n_clusters']} reps={len(reps)} dropped={len(dropped)}", flush=True)

    # 跨折稳定性闸（预注册 §3.3）：因子集不通过即停止，不拟合权重
    j_median = jaccard_median(fold_rep_sets)
    factor_gate = {
        "jaccard_median": round(float(j_median), 4),
        "jaccard_passes": bool(j_median >= JACCARD_MEDIAN_MIN),
        "fold_reps": [sorted(s) for s in fold_rep_sets],
        "stable_sign_factors": sorted(stable),
        "cluster_counts": [r["n_clusters"] for r in fold_reports],
        "cluster_count_passes": all(
            CLUSTER_MIN <= r["n_clusters"] <= CLUSTER_MAX for r in fold_reports
        ),
        "n_lambda_modes": {"n": {}, "lambda": {}},
        "n_lambda_passes": None,
    }

    if not (factor_gate["jaccard_passes"] and factor_gate["cluster_count_passes"]):
        stop_reasons = []
        if not factor_gate["jaccard_passes"]:
            stop_reasons.append(f"jaccard_median={j_median:.4f} < {JACCARD_MEDIAN_MIN}")
        if not factor_gate["cluster_count_passes"]:
            stop_reasons.append("cluster_count_out_of_range")
        result = _finish(
            ds, fold_reports, [], factor_gate, None,
            stop_reasons, started, payload, index_payload, max_days,
        )
        return result

    # 最终模型：完整 80% 重新确认因子
    print("\n=== final: 80% factor confirmation ===", flush=True)
    dev_days = sorted(dev_bull + dev_bear)
    first_holdout = min(min(hold_bull), min(hold_bear))
    final_train_pool = dev_days
    coverage80 = factor_coverage(ds, ds.rows(dev_days))
    keys80 = tuple(k for k in WEIGHTED_KEYS if coverage80.get(k, 0.0) >= COVERAGE_MIN)
    auc80 = factor_auc(ds, ds.rows(dev_days))
    corr80 = signed_corr_matrix(ds, dev_days, keys80)
    labels80, n_clusters80 = cluster_partition(corr80, keys80)
    reps80, clusters80, dropped80 = select_representatives(
        keys80,
        labels80,
        coverage=coverage80,
        auc_bull=auc80["bull"],
        auc_bear=auc80["bear"],
        stable=stable,
    )
    presence = {
        key: sum(1 for rep_set in fold_rep_sets if key in rep_set)
        for key in reps80
    }
    factor_gate["final_reps"] = reps80
    factor_gate["final_cluster_count"] = n_clusters80
    factor_gate["final_cluster_count_passes"] = bool(
        CLUSTER_MIN <= n_clusters80 <= CLUSTER_MAX
    )
    factor_gate["final_rep_presence"] = presence
    factor_gate["final_rep_presence_passes"] = bool(reps80) and all(
        v >= SIGN_FOLDS_MIN for v in presence.values()
    )
    print(
        f"  reps={len(reps80)} clusters={n_clusters80} presence={presence}",
        flush=True,
    )
    if (
        not reps80
        or not factor_gate["final_rep_presence_passes"]
        or not factor_gate["final_cluster_count_passes"]
    ):
        stop_reasons = ["final_factor_confirmation_failed"]
        result = _finish(
            ds, fold_reports, fold_selection, factor_gate, None,
            stop_reasons, started, payload, index_payload, max_days,
        )
        return result

    for spec, report in zip(folds, fold_reports):
        reps = report["reps"]
        if not reps:
            fold_selection.append({"fold": spec.index, "ok": False, "reason": "no_reps"})
            continue
        inner = _inner_select(
            ds, reps, spec.bull_train_blocks, spec.bear_train_blocks, calendar_pos
        )
        best = inner["selected"]
        train_days = _fold_train_days(spec)
        val_days = sorted(set(spec.bull_val) | set(spec.bear_val))
        evaluated = _evaluate_fold(
            ds,
            best["n"],
            reps,
            train_days,
            val_days,
            best["lambda"],
            calendar_pos,
            [spec.bull_val, spec.bear_val],
        )
        if evaluated.get("ok"):
            cv_scores = np.where(
                np.isfinite(evaluated["scores"]), evaluated["scores"], cv_scores
            )
        fold_selection.append({
            "fold": spec.index,
            "ok": bool(evaluated.get("ok")),
            "reps": reps,
            "selected": best,
            "inner": {
                "top5": inner["candidates"][:5],
            },
            "cv": (
                {
                    "quiet": _compact(evaluated["metrics"]["quiet"]["diff"]),
                    "quiet_model": _compact(evaluated["metrics"]["quiet"]["model"]),
                    "quiet_baseline": _compact(evaluated["metrics"]["quiet"]["baseline"]),
                    "abs8_diff": _compact(evaluated["metrics"]["abs8"]["diff"]),
                    "top5_alpha": _compact(evaluated["metrics"]["top5"]["model_alpha"]),
                    "auc": evaluated["metrics"]["auc"],
                    "logloss": evaluated["metrics"]["logloss"],
                }
                if evaluated.get("ok") else None
            ),
            "train_auc": evaluated.get("train_auc") if evaluated.get("ok") else None,
            "train_logloss": evaluated.get("train_logloss") if evaluated.get("ok") else None,
            "weights": evaluated.get("weights") if evaluated.get("ok") else None,
        })

    selection_ok = [s for s in fold_selection if s.get("ok")]
    n_modes: dict[int, int] = {}
    lam_modes: dict[float, int] = {}
    for item in selection_ok:
        best = item["selected"]
        n_modes[best["n"]] = n_modes.get(best["n"], 0) + 1
        lam_modes[best["lambda"]] = lam_modes.get(best["lambda"], 0) + 1
    n_mode = max(n_modes, key=n_modes.get) if n_modes else None
    lam_mode = max(lam_modes, key=lam_modes.get) if lam_modes else None
    n_lambda_stable = (
        bool(n_modes) and n_modes[n_mode] >= N_LAMBDA_MODE_MIN
        and bool(lam_modes) and lam_modes[lam_mode] >= N_LAMBDA_MODE_MIN
    )
    factor_gate["n_lambda_modes"] = {
        "n": {str(k): v for k, v in n_modes.items()},
        "lambda": {str(k): v for k, v in lam_modes.items()},
    }
    factor_gate["n_lambda_passes"] = bool(n_lambda_stable)
    if not n_lambda_stable:
        result = _finish(
            ds, fold_reports, fold_selection, factor_gate, None,
            ["n_lambda_selection_unstable"], started, payload, index_payload, max_days,
        )
        return result

    inner80_bull = contiguous_blocks(dev_bull, INNER_FOLDS)
    inner80_bear = contiguous_blocks(dev_bear, INNER_FOLDS)
    inner = _inner_select(ds, reps80, inner80_bull, inner80_bear, calendar_pos)
    best = inner["selected"]
    print(f"  selected N={best['n']} lambda={best['lambda']} cv={best['cv_recall']:.4f}", flush=True)

    # 最终拟合：剔除标签窗口可触达 holdout 的 dev 日
    cutoff_pos = calendar_pos[first_holdout] - int(best["n"])
    fit_days = [d for d in final_train_pool if calendar_pos[d] < cutoff_pos]
    fit = fit_on_days(ds, best["n"], [WEIGHTED_KEYS.index(k) for k in reps80], fit_days, best["lambda"])
    if not fit.get("ok"):
        result = _finish(
            ds, fold_reports, fold_selection, factor_gate, None,
            ["final_fit_degenerate"], started, payload, index_payload, max_days,
        )
        return result
    rep_idx80 = [WEIGHTED_KEYS.index(k) for k in reps80]

    fit_rows = ds.rows(fit_days)
    in_scores = np.full(len(ds.codes), np.nan, dtype=float)
    in_scores[fit_rows] = predict_on_days(ds, fit_rows, rep_idx80, fit)

    hold_days = sorted(hold_bull + hold_bear)
    hold_rows = ds.rows(hold_days)
    hold_scores = np.full(len(ds.codes), np.nan, dtype=float)
    hold_scores[hold_rows] = predict_on_days(ds, hold_rows, rep_idx80, fit)

    in_metrics = daily_metrics(ds, best["n"], fit_days, in_scores)
    hold_metrics = daily_metrics(ds, best["n"], hold_days, hold_scores)
    bull_days = [d for d in hold_days if ds.day_meta[d]["regime"] == "bull"]
    bear_days = [d for d in hold_days if ds.day_meta[d]["regime"] == "bear"]
    bull_metrics = daily_metrics(ds, best["n"], bull_days, hold_scores)
    bear_metrics = daily_metrics(ds, best["n"], bear_days, hold_scores)
    cv_metrics = _cv_metrics(ds, best["n"], cv_scores)

    main_diff = hold_metrics["quiet"]["diff"]
    main_ci = main_diff["ci95"]
    bull_ci = bull_metrics["quiet"]["diff"]["ci95"]
    bear_ci = bear_metrics["quiet"]["diff"]["ci95"]
    top5_ci = hold_metrics["top5"]["model_alpha"]["ci95"]

    gates = {
        "main_ci_lower_gt0": bool(main_ci[0] is not None and main_ci[0] > 0),
        "bull_not_negative": bool(bull_ci[1] is None or bull_ci[1] >= 0),
        "bear_not_negative": bool(bear_ci[1] is None or bear_ci[1] >= 0),
        "top5_not_negative": bool(top5_ci[1] is None or top5_ci[1] >= 0),
    }
    stop_reasons = [name for name, ok in gates.items() if not ok]
    passed = all(gates.values())

    final_block = {
        "reps": reps80,
        "clusters": {k: int(v) for k, v in labels80.items()},
        "cluster_members": {str(k): v for k, v in clusters80.items()},
        "dropped_clusters": {str(k): v for k, v in dropped80.items()},
        "coverage": {k: round(float(v), 4) for k, v in coverage80.items()},
        "auc": {
            group: {k: (round(float(v), 4) if v is not None else None) for k, v in values.items()}
            for group, values in auc80.items()
        },
        "n_clusters": n_clusters80,
        "selected": best,
        "inner_top5": inner["candidates"][:5],
        "fit_days": len(fit_days),
        "train_days_cutoff": first_holdout,
        "weights": dict(zip(reps80, fit["weights"].tolist())),
        "intercept": fit["intercept"],
        "train_auc": fit["train_auc"],
        "train_logloss": fit["train_logloss"],
        "in_sample": {
            "quiet_diff": _compact(in_metrics["quiet"]["diff"]),
            "quiet_model": _compact(in_metrics["quiet"]["model"]),
            "abs8_diff": _compact(in_metrics["abs8"]["diff"]),
            "top5_alpha": _compact(in_metrics["top5"]["model_alpha"]),
            "auc": in_metrics["auc"],
            "logloss": in_metrics["logloss"],
        },
        "cv": cv_metrics,
        "holdout": {
            "quiet": {
                "model": _compact(hold_metrics["quiet"]["model"]),
                "baseline": _compact(hold_metrics["quiet"]["baseline"]),
                "diff": _compact(hold_metrics["quiet"]["diff"]),
            },
            "bull": {
                "model": _compact(bull_metrics["quiet"]["model"]),
                "baseline": _compact(bull_metrics["quiet"]["baseline"]),
                "diff": _compact(bull_metrics["quiet"]["diff"]),
            },
            "bear": {
                "model": _compact(bear_metrics["quiet"]["model"]),
                "baseline": _compact(bear_metrics["quiet"]["baseline"]),
                "diff": _compact(bear_metrics["quiet"]["diff"]),
            },
            "abs8": {
                "model": _compact(hold_metrics["abs8"]["model"]),
                "baseline": _compact(hold_metrics["abs8"]["baseline"]),
                "diff": _compact(hold_metrics["abs8"]["diff"]),
            },
            "top5": {
                "model_alpha": _compact(hold_metrics["top5"]["model_alpha"]),
                "baseline_alpha": _compact(hold_metrics["top5"]["baseline_alpha"]),
                "diff": _compact(hold_metrics["top5"]["diff"]),
            },
            "auc": hold_metrics["auc"],
            "logloss": hold_metrics["logloss"],
            "days": {
                day: {
                    "model": hold_metrics["quiet"]["days"]["model"].get(day),
                    "baseline": hold_metrics["quiet"]["days"]["baseline"].get(day),
                    "diff": hold_metrics["quiet"]["days"]["diff"].get(day),
                    "abs8_model": hold_metrics["abs8"]["days"]["model"].get(day),
                    "abs8_baseline": hold_metrics["abs8"]["days"]["baseline"].get(day),
                    "top5_alpha": hold_metrics["top5"]["days"]["model"].get(day),
                    "regime": ds.day_meta[day]["regime"],
                }
                for day in sorted(hold_metrics["quiet"]["days"]["model"])
            },
        },
        "gates": gates,
    }

    result = _finish(
        ds, fold_reports, fold_selection, factor_gate, final_block,
        stop_reasons if not passed else [], started,
        payload, index_payload, max_days,
        passed=passed,
    )
    return result


def _cv_metrics(ds: Dataset, n: int, cv_scores: np.ndarray) -> dict[str, Any]:
    scored_days = [
        d for d in ds.day_slices
        if np.isfinite(cv_scores[slice(*ds.day_slices[d])]).all()
    ]
    metrics = daily_metrics(ds, n, scored_days, cv_scores)
    return {
        "quiet": {
            "model": _compact(metrics["quiet"]["model"]),
            "baseline": _compact(metrics["quiet"]["baseline"]),
            "diff": _compact(metrics["quiet"]["diff"]),
        },
        "days": {
            day: {
                "model": metrics["quiet"]["days"]["model"].get(day),
                "baseline": metrics["quiet"]["days"]["baseline"].get(day),
                "diff": metrics["quiet"]["days"]["diff"].get(day),
                "regime": ds.day_meta[day]["regime"],
            }
            for day in sorted(metrics["quiet"]["days"]["model"])
        },
        "abs8": {
            "model": _compact(metrics["abs8"]["model"]),
            "baseline": _compact(metrics["abs8"]["baseline"]),
            "diff": _compact(metrics["abs8"]["diff"]),
        },
        "top5_alpha": _compact(metrics["top5"]["model_alpha"]),
        "auc": metrics["auc"],
        "logloss": metrics["logloss"],
        "n_days": len(scored_days),
    }


def _finish(
    ds: Dataset,
    fold_reports: list[dict[str, Any]],
    fold_selection: list[dict[str, Any]],
    factor_gate: dict[str, Any],
    final_block: Optional[dict[str, Any]],
    stop_reasons: list[str],
    started: float,
    payload: dict[str, dict],
    index_payload: dict,
    max_days: Optional[int],
    *,
    passed: bool = False,
) -> dict[str, Any]:
    quiet_counts = {
        str(n): int(np.sum(ds.labels[n]["quiet"] == 1)) for n in N_GRID
    }
    baseline_days = len(ds.day_meta)
    baseline_matches = sum(
        1 for meta in ds.day_meta.values() if meta["baseline_matches_ma60"]
    )
    result = {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": (
                "docs/got/archive/node2_node6/GOT_NODE2_WEIGHTED_COMPOSITE_PREREGISTRATION_20261126.md"
            ),
            "protocol": {
                "k": K_DEFAULT,
                "n_grid": list(N_GRID),
                "lambda_grid": list(LAMBDA_GRID),
                "n_folds": N_FOLDS,
                "inner_folds": INNER_FOLDS,
                "holdout_share": HOLDOUT_SHARE,
                "coverage_min": COVERAGE_MIN,
                "sign_folds_min": SIGN_FOLDS_MIN,
                "jaccard_median_min": JACCARD_MEDIAN_MIN,
                "n_lambda_mode_min": N_LAMBDA_MODE_MIN,
                "bootstrap": N_BOOTSTRAP,
                "seed": BLOCK_SEED,
                "factor_label_n": FACTOR_LABEL_N,
                "burst_threshold": BURST_THRESHOLD,
                "quiet_threshold": QUIET_THRESHOLD,
                "factor_count": len(WEIGHTED_KEYS),
                "excluded_family_factors": list(EXCLUDED_FAMILY_KEYS),
            },
            "data": {
                "boards": len(payload),
                "days": len(ds.day_slices),
                "rows": int(len(ds.codes)),
                "quiet_counts": quiet_counts,
                "regime_counts": {
                    group: sum(1 for m in ds.day_meta.values() if m["regime"] == group)
                    for group in ("bull", "bear")
                },
                "max_days": max_days,
                "sha256": {
                    "board_ohlcv_cache": sha256_file(OHLCV_CACHE),
                    "index_ohlcv_cache": sha256_file(INDEX_CACHE),
                },
            },
            "baseline": {
                "path": "AggregatorNode._pre_rank_features (ma60_bias primary)",
                "days_checked": baseline_days,
                "days_all_have_ma60": sum(
                    1 for m in ds.day_meta.values() if m["all_have_ma60"]
                ),
                "days_match_ma60_order": baseline_matches,
                "all_ma60_days_match": (
                    baseline_matches
                    == sum(1 for m in ds.day_meta.values() if m["all_have_ma60"])
                ),
            },
            "runtime_seconds": round(time.time() - started, 1),
        },
        "folds": [
            {
                "fold": report["fold"],
                "coverage_min": round(float(min(report["coverage"].values())), 4),
                "eligible_factors": report["eligible_factors"],
                "auc_bull": report["auc"]["bull"],
                "auc_bear": report["auc"]["bear"],
                "auc_pooled": report["auc"]["pooled"],
                "clusters": {k: int(v) for k, v in report["clusters"].items()},
                "cluster_members": {
                    str(lab): sorted(k for k, v in report["clusters"].items() if v == lab)
                    for lab in sorted(set(report["clusters"].values()))
                },
                "coverage": report["coverage"],
                "n_clusters": report["n_clusters"],
                "reps": report["reps"],
                "dropped_clusters": {str(k): v for k, v in report["dropped_clusters"].items()},
                "purged_train_days": report["purged_train_days"],
            }
            for report in fold_reports
        ],
        "fold_selection": fold_selection,
        "factor_gate": factor_gate,
        "final": final_block,
        "verdict": {
            "passed": bool(passed),
            "stop_reasons": stop_reasons,
            "gates": (final_block or {}).get("gates", {}),
        },
    }
    return result


def _print_summary(result: dict[str, Any]) -> None:
    meta = result["meta"]
    print("\n=== Node 2 加权多因子复合（quiet8 主判据）===")
    print(
        f"rows={meta['data']['rows']} days={meta['data']['days']} "
        f"regime={meta['data']['regime_counts']}"
    )
    base = meta["baseline"]
    print(
        f"baseline: {base['days_match_ma60_order']}/{base['days_all_have_ma60']} "
        f"all-ma60 日按 ma60 排序"
    )
    gate = result["factor_gate"]
    print(
        f"factor gate: jaccard={gate['jaccard_median']} "
        f"clusters={gate['cluster_counts']} "
        f"N/λ modes={gate['n_lambda_modes']}"
    )
    for item in result["fold_selection"]:
        if not item.get("ok"):
            print(f"  fold {item['fold']}: FAILED {item.get('reason')}")
            continue
        cv = item["cv"]
        print(
            f"  fold {item['fold']}: N={item['selected']['n']} "
            f"λ={item['selected']['lambda']} "
            f"cv_recall={item['selected']['cv_recall']:.4f} "
            f"Δ={cv['quiet']['mean']:.4f} CI={cv['quiet']['ci95']}"
        )
    final = result["final"]
    if final:
        print(f"\nfinal reps ({len(final['reps'])}):")
        for key, weight in final["weights"].items():
            print(f"  {key}: {weight:.4f}")
        ho = final["holdout"]
        print(
            f"holdout quiet8: model={ho['quiet']['model']['mean']:.4f} "
            f"baseline={ho['quiet']['baseline']['mean']:.4f} "
            f"Δ={ho['quiet']['diff']['mean']:.4f} "
            f"CI95={ho['quiet']['diff']['ci95']}"
        )
        print(
            f"  bull Δ={ho['bull']['diff']['mean']} CI={ho['bull']['diff']['ci95']} | "
            f"bear Δ={ho['bear']['diff']['mean']} CI={ho['bear']['diff']['ci95']}"
        )
        print(
            f"  abs8 Δ={ho['abs8']['diff']['mean']} "
            f"CI={ho['abs8']['diff']['ci95']}"
        )
        print(
            f"  top5 alpha={ho['top5']['model_alpha']['mean']} "
            f"CI={ho['top5']['model_alpha']['ci95']}"
        )
        print(
            f"  in-sample quiet={final['in_sample']['quiet_model']['mean']} "
            f"CV quiet={final['cv']['quiet']['model']['mean']} "
            f"OOS quiet={ho['quiet']['model']['mean']}"
        )
    print(f"\nverdict: {'PASS' if result['verdict']['passed'] else 'STOP'} "
          f"{result['verdict']['stop_reasons']}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 weighted composite study")
    parser.add_argument(
        "--json",
        default=str(ROOT / "data" / "_replay" / "node2_weighted_composite.json"),
    )
    parser.add_argument("--card", default=str(CARD_PATH_DEFAULT))
    parser.add_argument("--bootstrap", type=int, default=N_BOOTSTRAP)
    parser.add_argument("--max-days", type=int, default=None)
    args = parser.parse_args(argv)

    result = run(n_bootstrap=args.bootstrap, max_days=args.max_days)
    out = Path(args.json)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(_jsonable(result), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    _print_summary(result)

    if result["verdict"]["passed"] and result["final"]:
        card = _build_card(result)
        card_path = Path(args.card)
        card_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(card, ensure_ascii=False, indent=2)
        card_path.write_text(payload, encoding="utf-8")
        print(f"model card → {card_path}")
        print(f"card sha256 = {hashlib.sha256(payload.encode('utf-8')).hexdigest()}")
    print(f"json → {out}")
    return 0


def _build_card(result: dict[str, Any]) -> dict[str, Any]:
    final = result["final"]
    assert final is not None
    return {
        "version": "node2-weighted-v1",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "preregistration": result["meta"]["preregistration"],
        "factor_keys": final["reps"],
        "directions": {key: SPEC_BY_KEY[key].direction for key in final["reps"]},
        "weights": final["weights"],
        "intercept": final["intercept"],
        "n": final["selected"]["n"],
        "lambda": final["selected"]["lambda"],
        "k": K_DEFAULT,
        "missing_fill": 0.5,
        "transform": "daily cross-sectional midrank percentile, direction-adjusted",
        "clusters": final["clusters"],
        "cluster_members": final["cluster_members"],
        "training": {
            "fit_days": final["fit_days"],
            "cutoff_holdout_start": final["train_days_cutoff"],
            "coverage": final["coverage"],
            "auc_bull": final["auc"]["bull"],
            "auc_bear": final["auc"]["bear"],
        },
        "data_sha256": result["meta"]["data"]["sha256"],
        "code_anchor": "scripts/audit_node2_weighted_composite.py",
        "holdout": final["holdout"],
        "gates": final["gates"],
    }


if __name__ == "__main__":
    raise SystemExit(main())
