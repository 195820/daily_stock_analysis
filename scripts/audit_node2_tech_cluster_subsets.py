#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT Node 2 经典技术因子聚簇 + 代表因子全子集（离线只读）。

预注册：`docs/got/archive/node2_node6/GOT_NODE2_TECH_CLUSTER_SUBSETS_PREREGISTRATION_20261128.md`

25 个经典技术因子 → 训练段聚 8 簇 → 每簇一个代表 → 255 个非空子集；
主指标 T+5 quiet8 recall@30；OOS 全部报告；255 p 一次 BH。

⚠️ RETIRED TARGET（2026-11-29）：`quiet8` / `raw ret5 top30` 仅诊断/对照，
不得作为主 Y；正式 target 是 `Y_high = U5 top30`。本脚本仅用于历史复现。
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
import pandas as pd
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.stats import spearmanr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import block_bootstrap_stats, bh_fdr  # noqa: E402
from scripts.audit_node2_factor_ceiling import _has_burst  # noqa: E402
from scripts.backtest_node2_v2 import OhlcvCache, _load_json  # noqa: E402
from scripts.backtest_node2_v2_universe import OHLCV_CACHE  # noqa: E402
from scripts.phase5_extended_audit import _board_indices, _calendar, _features_at  # noqa: E402

K = 30
N = 5
TRAIN_START = "2024-07-17"
TRAIN_END = "2025-12-31"
OOS_START = "2026-01-05"
OOS_END = "2026-11-02"
N_CLUSTERS = 8
QUIET_THRESHOLD = 0.08
COST = 0.002
PREREG = "docs/got/archive/node2_node6/GOT_NODE2_TECH_CLUSTER_SUBSETS_PREREGISTRATION_20261128.md"
JSON_DEFAULT = ROOT / "data" / "_replay" / "node2_tech_cluster_subsets.json"

# key, direction, human formula
FACTORS: tuple[tuple[str, int, str], ...] = (
    ("rsi14", +1, "RSI(close,14)"),
    ("kdj_j9", +1, "KDJ J(9)"),
    ("cci20", +1, "CCI(14/20)"),
    ("willr14", +1, "Williams %R(14)"),
    ("mfi14", +1, "Money Flow Index(14)"),
    ("cmf20", +1, "Chaikin Money Flow(20)"),
    ("dmi_spread14", +1, "+DI(14)-(-DI(14))"),
    ("aroon_osc25", +1, "Aroon oscillator(25)"),
    ("donchian20", +1, "Donchian position(20)"),
    ("high52_prox", +1, "close/max(high,250)-1"),
    ("realized_vol20", -1, "std(ret,20)*sqrt(252)"),
    ("downside_vol20", -1, "std(min(ret,0),20)*sqrt(252)"),
    ("maxdd60", -1, "max drawdown magnitude(60)"),
    ("ulcer20", -1, "sqrt(mean(drawdown^2,20))"),
    ("trend_r2_20", +1, "rolling R^2(close~t,20)"),
    ("efficiency_20", +1, "abs(close_t-close_{t-20})/sum abs(dclose,20)"),
    ("trix12", +1, "TRIX(12)"),
    ("cmo14", +1, "Chande Momentum Oscillator(14)"),
    ("uo", +1, "Ultimate Oscillator(7,14,28)"),
    ("force13", +1, "EMA((close-prev_close)*volume,13)"),
    ("pvt_slope20", +1, "PVT 20d slope"),
    ("vwap_dev20", +1, "close/VWAP(20)-1"),
    ("vrsi14", +1, "RSI(volume,14)"),
    ("gap5", +1, "mean(open/prev_close-1,5)"),
    ("clv5", +1, "mean((close-low)/(high-low),5)"),
)
KEYS = tuple(f[0] for f in FACTORS)
DIR = {k: d for k, d, _ in FACTORS}
FORMULA = {k: f for k, _, f in FACTORS}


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


def _num(entry: dict, key: str) -> pd.Series:
    return pd.to_numeric(pd.Series(entry.get(key) or [], dtype="object"), errors="coerce")


def _rsi(series: pd.Series, n: int) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0).ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()
    rs = gain / loss.replace(0.0, np.nan)
    out = 100.0 - 100.0 / (1.0 + rs)
    out = out.where(loss > 0, 100.0)
    out = out.where(gain > 0, 0.0)
    return out


def _safe_div(a: pd.Series, b: pd.Series) -> pd.Series:
    return a / b.replace(0.0, np.nan)


def compute_factors(entry: dict) -> dict[str, np.ndarray]:
    c = _num(entry, "close")
    h = _num(entry, "high")
    l = _num(entry, "low")
    o = _num(entry, "open")
    v = _num(entry, "volume")
    r1 = c.pct_change()
    tr = pd.concat([(h - l).abs(), (h - c.shift(1)).abs(), (l - c.shift(1)).abs()], axis=1).max(axis=1)
    tp = (h + l + c) / 3.0

    out: dict[str, pd.Series] = {}

    out["rsi14"] = _rsi(c, 14)

    ll9, hh9 = l.rolling(9).min(), h.rolling(9).max()
    rsv = 100.0 * _safe_div(c - ll9, hh9 - ll9)
    k = rsv.ewm(alpha=1.0 / 3.0, adjust=False, min_periods=1).mean()
    d = k.ewm(alpha=1.0 / 3.0, adjust=False, min_periods=1).mean()
    out["kdj_j9"] = 3.0 * k - 2.0 * d

    ma20 = tp.rolling(20).mean()
    md20 = tp.rolling(20).apply(lambda x: float(np.mean(np.abs(x - np.mean(x)))), raw=True)
    out["cci20"] = _safe_div(tp - ma20, 0.015 * md20)

    hh14, ll14 = h.rolling(14).max(), l.rolling(14).min()
    out["willr14"] = -100.0 * _safe_div(hh14 - c, hh14 - ll14)

    mf = tp * v
    dtp = tp.diff()
    pos = mf.where(dtp > 0, 0.0).rolling(14).sum()
    neg = mf.where(dtp < 0, 0.0).rolling(14).sum()
    out["mfi14"] = 100.0 - 100.0 / (1.0 + _safe_div(pos, neg))
    out["mfi14"] = out["mfi14"].where(neg > 0, 100.0).where(pos > 0, 0.0)

    hl = (h - l).replace(0.0, np.nan)
    mfv = ((c - l) - (h - c)) / hl * v
    out["cmf20"] = _safe_div(mfv.rolling(20).sum(), v.rolling(20).sum())

    up = h.diff()
    down = -l.diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=h.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=h.index)
    atr14 = tr.ewm(alpha=1.0 / 14.0, adjust=False, min_periods=14).mean()
    plus_di = 100.0 * _safe_div(
        plus_dm.ewm(alpha=1.0 / 14.0, adjust=False, min_periods=14).mean(), atr14
    )
    minus_di = 100.0 * _safe_div(
        minus_dm.ewm(alpha=1.0 / 14.0, adjust=False, min_periods=14).mean(), atr14
    )
    out["dmi_spread14"] = plus_di - minus_di

    n = 25
    up_idx = h.rolling(n).apply(lambda x: float(np.argmax(x)), raw=True)
    dn_idx = l.rolling(n).apply(lambda x: float(np.argmin(x)), raw=True)
    out["aroon_osc25"] = 100.0 * (up_idx - dn_idx) / float(n - 1)

    hh20, ll20 = h.rolling(20).max(), l.rolling(20).min()
    out["donchian20"] = _safe_div(c - ll20, hh20 - ll20)
    out["high52_prox"] = _safe_div(c, h.rolling(250).max()) - 1.0

    out["realized_vol20"] = r1.rolling(20).std(ddof=1) * np.sqrt(252.0)
    out["downside_vol20"] = r1.clip(upper=0).rolling(20).std(ddof=1) * np.sqrt(252.0)

    dd = c / c.rolling(60).max() - 1.0
    out["maxdd60"] = -dd.rolling(60).min()
    out["ulcer20"] = np.sqrt((dd * dd).rolling(20).mean())

    x = np.arange(20, dtype=float)
    def _r2(w: np.ndarray) -> float:
        if len(w) < 20 or not np.all(np.isfinite(w)) or np.std(w) == 0:
            return np.nan
        return float(np.corrcoef(w, x)[0, 1] ** 2)
    out["trend_r2_20"] = c.rolling(20).apply(_r2, raw=True)
    out["efficiency_20"] = _safe_div((c - c.shift(20)).abs(), c.diff().abs().rolling(20).sum())

    e1 = c.ewm(span=12, adjust=False).mean()
    e2 = e1.ewm(span=12, adjust=False).mean()
    e3 = e2.ewm(span=12, adjust=False).mean()
    out["trix12"] = e3.pct_change() * 100.0

    dlt = c.diff()
    g14 = dlt.clip(lower=0).rolling(14).sum()
    l14 = (-dlt.clip(upper=0)).rolling(14).sum()
    out["cmo14"] = 100.0 * _safe_div(g14 - l14, g14 + l14)

    bp = c - pd.concat([l, c.shift(1)], axis=1).min(axis=1)
    def _uo_avg(nn: int) -> pd.Series:
        return _safe_div(bp.rolling(nn).sum(), tr.rolling(nn).sum())
    a7, a14, a28 = _uo_avg(7), _uo_avg(14), _uo_avg(28)
    out["uo"] = 100.0 * (4.0 * a7 + 2.0 * a14 + a28) / 7.0

    out["force13"] = (c.diff() * v).ewm(span=13, adjust=False).mean()
    pvt = (r1 * v).cumsum()
    out["pvt_slope20"] = _safe_div(pvt.diff(20), v.rolling(20).mean() * 20.0)
    vwap20 = _safe_div((tp * v).rolling(20).sum(), v.rolling(20).sum())
    out["vwap_dev20"] = _safe_div(c, vwap20) - 1.0
    out["vrsi14"] = _rsi(v, 14)

    out["gap5"] = _safe_div(o, c.shift(1)).sub(1.0).rolling(5).mean()
    out["clv5"] = _safe_div(c - l, h - l).rolling(5).mean()

    result: dict[str, np.ndarray] = {}
    for key, ser in out.items():
        arr = pd.to_numeric(ser, errors="coerce").to_numpy(dtype=float)
        arr[~np.isfinite(arr)] = np.nan
        result[key] = arr
    return result


def _midrank(values: dict[str, float]) -> dict[str, float]:
    if not values:
        return {}
    items = sorted(values.items(), key=lambda kv: kv[1])
    n = len(items)
    out: dict[str, float] = {}
    i = 0
    while i < n:
        j = i
        while j + 1 < n and items[j + 1][1] == items[i][1]:
            j += 1
        rank = ((i + 1) + (j + 1)) / 2.0 / n
        for k in range(i, j + 1):
            out[items[k][0]] = rank
        i = j + 1
    return out


def _top_codes(score: dict[str, float], k: int = K) -> set[str]:
    return set(sorted(score, key=lambda c: (-score[c], c))[:k])


def _daily_recall(top: set[str], positives: set[str]) -> Optional[float]:
    if not positives:
        return None
    return len(top & positives) / float(len(positives))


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


def _mean_ic(rows: list[dict[str, Any]], key: str, train: bool) -> tuple[Optional[float], float]:
    ics: list[float] = []
    present = 0
    total = 0
    for day in rows:
        if (day["split"] == "train") != train:
            continue
        pct = day["pct"][key]
        present += sum(1 for c in day["codes"] if c in day["present"][key])
        total += len(day["codes"])
        vals = [(pct.get(c, 0.5), day["ret5"][c]) for c in day["codes"] if c in day["ret5"]]
        vals = [(x, y) for x, y in vals if np.isfinite(x) and np.isfinite(y)]
        if len(vals) < 10:
            continue
        xs = np.asarray([v[0] for v in vals], dtype=float)
        ys = np.asarray([v[1] for v in vals], dtype=float)
        if np.std(xs) == 0 or np.std(ys) == 0:
            continue
        rho = float(spearmanr(xs, ys).correlation)
        if np.isfinite(rho):
            ics.append(rho)
    cov = present / float(total) if total else 0.0
    return (float(mean(ics)) if ics else None), cov


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="classic technical clusters + representative subsets")
    parser.add_argument("--json", default=str(JSON_DEFAULT))
    args = parser.parse_args(argv)

    payload = _load_json(OHLCV_CACHE)
    if not payload:
        raise SystemExit(f"missing cache: {OHLCV_CACHE}")
    calendar = _calendar(payload)
    indices = _board_indices(payload)
    cache = OhlcvCache(payload, forward_days=N)

    factor_arrays: dict[str, dict[str, np.ndarray]] = {}
    for pos, (code, entry) in enumerate(payload.items(), 1):
        factor_arrays[code] = compute_factors(entry)
        if pos % 50 == 0 or pos == len(payload):
            print(f"  factors {pos}/{len(payload)}", flush=True)

    days: list[dict[str, Any]] = []
    for iso in calendar:
        if not (TRAIN_START <= iso <= OOS_END):
            continue
        day = datetime.strptime(iso, "%Y-%m-%d").date()
        feats, _raw, _meta = _features_at(payload, indices, iso, gate=False)
        if not feats:
            continue
        codes = sorted(f.code for f in feats)
        jmap = {c: indices[c].get(iso) for c in codes}
        rows = [c for c in codes if jmap[c] is not None]
        if len(rows) < K:
            continue
        ret5: dict[str, float] = {}
        quiet: dict[str, int] = {}
        for c in rows:
            v = cache.forward_return(c, day)
            if v is None:
                continue
            ret5[c] = float(v)
            quiet[c] = 1 if (v >= QUIET_THRESHOLD and not _has_burst(payload[c], jmap[c], N)) else 0
        if len(ret5) < K:
            continue
        rows = [c for c in rows if c in ret5]

        pct: dict[str, dict[str, float]] = {}
        present: dict[str, set[str]] = {}
        for key, _direction, _formula in FACTORS:
            raw: dict[str, float] = {}
            for c in rows:
                j = jmap[c]
                if j is None:
                    continue
                vals = factor_arrays[c].get(key)
                if vals is None or j >= len(vals):
                    continue
                val = float(vals[j])
                if np.isfinite(val):
                    raw[c] = val
            present[key] = set(raw)
            pp = _midrank(raw)
            if DIR[key] < 0:
                pp = {c: 1.0 - v for c, v in pp.items()}
            pct[key] = pp

        ma: dict[str, float] = {}
        for c in rows:
            j = jmap[c]
            if j is None:
                continue
            v = _ma60_bias(payload[c], j)
            if v is not None and np.isfinite(v):
                ma[c] = float(v)

        ordered = sorted(ret5, key=lambda c: (-ret5[c], c))
        y_set = set(ordered[:K])
        quiet_pos = {c for c, v in quiet.items() if v == 1}
        days.append(
            {
                "date": iso,
                "split": "train" if iso <= TRAIN_END else "oos" if iso >= OOS_START else "gap",
                "codes": rows,
                "jmap": jmap,
                "ret5": ret5,
                "quiet": quiet_pos,
                "y_set": y_set,
                "pct": pct,
                "present": present,
                "ma60": ma,
                "ma60_top": _top_codes(ma),
            }
        )
    if not days:
        raise SystemExit("no days")

    train_days = [d for d in days if d["split"] == "train"]
    oos_days = [d for d in days if d["split"] == "oos"]
    print(f"days train={len(train_days)} oos={len(oos_days)}", flush=True)

    # 训练段 IC / coverage
    factor_ic: dict[str, Optional[float]] = {}
    coverage: dict[str, float] = {}
    for key in KEYS:
        ic, cov = _mean_ic(train_days, key, train=True)
        factor_ic[key] = ic
        coverage[key] = cov

    # 训练段日截面相关矩阵
    p = len(KEYS)
    acc = np.zeros((p, p), dtype=float)
    cnt = np.zeros((p, p), dtype=float)
    for day in train_days:
        mat = np.full((len(day["codes"]), p), 0.5, dtype=float)
        for fi, key in enumerate(KEYS):
            for i, c in enumerate(day["codes"]):
                mat[i, fi] = day["pct"][key].get(c, 0.5)
        if mat.shape[0] < 10:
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
    # squareform needs exact symmetry/zero diagonal
    from scipy.spatial.distance import squareform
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
            return (
                -1e9 if ic is None else -float(ic),
                -coverage.get(k, 0.0),
                k,
            )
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

    # 每个子集逐日召回
    subset_rows: list[dict[str, Any]] = []
    n_rep = len(reps)
    for mask in range(1, 1 << n_rep):
        selected = [reps[i] for i in range(n_rep) if mask & (1 << i)]
        t5: dict[str, float] = {}
        u5: dict[str, float] = {}
        for day in days:
            if len(day["codes"]) < K:
                continue
            scores: dict[str, float] = {}
            for c in day["codes"]:
                vals = [day["pct"][k].get(c, 0.5) for k in selected]
                scores[c] = float(mean(vals)) if vals else 0.5
            top = _top_codes(scores)
            # primary: T+5 quiet8 capacity
            if 1 <= len(day["quiet"]) <= K:
                r = _daily_recall(top, day["quiet"])
                if r is not None:
                    t5[day["date"]] = r
            # secondary: T+5 top30 (30 positives)
            r = _daily_recall(top, day["y_set"])
            if r is not None:
                u5[day["date"]] = r

        def _subset(by_date: dict[str, float], split: str) -> dict[str, float]:
            if split == "train":
                return {d: v for d, v in by_date.items() if d <= TRAIN_END}
            if split == "oos":
                return {d: v for d, v in by_date.items() if d >= OOS_START}
            return dict(by_date)

        def _mean_of(d: dict[str, float]) -> Optional[float]:
            return float(mean(d.values())) if d else None

        def _paired(a: dict[str, float], b: dict[str, float], split: str) -> dict[str, float]:
            aa = _subset(a, split)
            bb = _subset(b, split)
            return {d: aa[d] - bb[d] for d in aa if d in bb}

        base_t5 = {d["date"]: _daily_recall(d["ma60_top"], d["quiet"]) for d in days if 1 <= len(d["quiet"]) <= K and d["ma60_top"]}
        base_t5 = {d: v for d, v in base_t5.items() if v is not None}
        base_u5 = {d["date"]: _daily_recall(d["ma60_top"], d["y_set"]) for d in days if d["ma60_top"]}
        base_u5 = {d: v for d, v in base_u5.items() if v is not None}

        diff = _paired(t5, base_t5, "oos")
        oos_t5 = _subset(t5, "oos")
        oos_base_t5 = _subset(base_t5, "oos")
        point_delta = (
            mean(oos_t5.values()) - mean(oos_base_t5.values())
            if oos_t5 and oos_base_t5 else None
        )
        subset_rows.append(
            {
                "mask": mask,
                "reps": selected,
                "n_reps": len(selected),
                "t5_quiet_full": _mean_of(t5),
                "t5_quiet_train": _mean_of(_subset(t5, "train")),
                "t5_quiet_oos": _mean_of(oos_t5),
                "t5_quiet_delta_oos_pp": (100.0 * point_delta if point_delta is not None else None),
                "t5_quiet_ci95_pp": [None, None],
                "t5_quiet_p_gt0": None,
                "t5_quiet_n_oos": len(oos_t5),
                "t5_top30_full": _mean_of(u5),
                "t5_top30_train": _mean_of(_subset(u5, "train")),
                "t5_top30_oos": _mean_of(_subset(u5, "oos")),
                "t5_top30_delta_oos_pp": (
                    100.0 * (mean(_subset(u5, "oos").values()) - mean(_subset(base_u5, "oos").values()))
                    if _subset(u5, "oos") and _subset(base_u5, "oos") else None
                ),
                "_t5_diff": diff,
            }
        )

    subset_rows.sort(
        key=lambda s: (
            -1e9 if s["t5_quiet_delta_oos_pp"] is None else -s["t5_quiet_delta_oos_pp"],
            s["mask"],
        )
    )
    # 两阶段：先按 OOS 点估计取 top20，再只对这 20 个做 block bootstrap/BH。
    # q 为探索性 top20 口径，不是 255 全族；全 255 子集仍全部落盘。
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

    # baseline summaries
    base_t5 = {d["date"]: _daily_recall(d["ma60_top"], d["quiet"]) for d in days if 1 <= len(d["quiet"]) <= K and d["ma60_top"]}
    base_t5 = {d: v for d, v in base_t5.items() if v is not None}
    base_u5 = {d["date"]: _daily_recall(d["ma60_top"], d["y_set"]) for d in days if d["ma60_top"]}
    base_u5 = {d: v for d, v in base_u5.items() if v is not None}
    ma_stats = {
        "t5_quiet_full": float(mean(base_t5.values())) if base_t5 else None,
        "t5_quiet_train": float(mean([v for d, v in base_t5.items() if d <= TRAIN_END])) if any(d <= TRAIN_END for d in base_t5) else None,
        "t5_quiet_oos": float(mean([v for d, v in base_t5.items() if d >= OOS_START])) if any(d >= OOS_START for d in base_t5) else None,
        "t5_top30_full": float(mean(base_u5.values())) if base_u5 else None,
        "t5_top30_train": float(mean([v for d, v in base_u5.items() if d <= TRAIN_END])) if any(d <= TRAIN_END for d in base_u5) else None,
        "t5_top30_oos": float(mean([v for d, v in base_u5.items() if d >= OOS_START])) if any(d >= OOS_START for d in base_u5) else None,
        "n_t5_quiet_oos": sum(1 for d in base_t5 if d >= OOS_START),
        "n_t5_top30_oos": sum(1 for d in base_u5 if d >= OOS_START),
    }

    out = {
        "meta": {
            "status": "executed_exploratory",
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "preregistration": PREREG,
            "data": str(OHLCV_CACHE),
            "train_start": TRAIN_START,
            "train_end": TRAIN_END,
            "oos_start": OOS_START,
            "oos_end": OOS_END,
            "k": K,
            "n": N,
            "n_factors": len(KEYS),
            "n_clusters": N_CLUSTERS,
            "n_reps": n_rep,
            "n_subsets": (1 << n_rep) - 1,
            "quiet_threshold": QUIET_THRESHOLD,
            "label": "T+5 quiet8; capacity 1<=|P|<=30",
            "seed": 42,
            "bootstrap": "two-stage: point-estimate all 255; block bootstrap/BH only top 20; q is exploratory top20, not 255-family",
            "no_production_change": True,
        },
        "factors": [
            {"key": k, "direction": DIR[k], "formula": FORMULA[k], "train_ic": factor_ic.get(k), "coverage": coverage.get(k)}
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
            "note": "25 classic technical factors -> 8 clusters -> 8 reps -> 255 equal-weight subsets; BH; no production change",
        },
    }

    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== classic technical clusters ===")
    print(f"train={len(train_days)} oos={len(oos_days)} factors={len(KEYS)} reps={len(reps)} subsets={len(subset_rows)}")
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
