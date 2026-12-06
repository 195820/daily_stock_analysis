#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Single-ranking baseline + lane-as-feature ablation (只读离线, 不切生产)。

问题: 不先分主线/埋伏硬桶, 用 47 个连续因子做单一排序, 再把真实 Node 2 lane_hint
作为 one-hot feature 加进去; lane 有没有增量? 旧硬分桶是否值得保留?

- 全样本基线: 47 因子 Ridge(无 lane), 训练 2024-06-18~2025-12-31, OOS 2026;
  对照 ma60_bias 单因子。
- Lane ablation: 只在有真实 lane 的归档日(2026-08~11)做, S1=47 因子,
  S2=47+lane one-hot; 同一 train/OOS 切分; 对照旧 hard-lane 参考(仅作 reference)。
- 标签: forward U5 = (T+1 open→T+5 close 收益 - 000905 同窗收益) / (20d 日波动×√5);
  top-K 评价 top-K U、top-K excess、precision@day-top20%、IC、abs8/quiet8。
- 真实 lane 来自 data/got_daily/*/sector.json; replay helper 的 lane_hint 是硬编码 mainline,
  不能用于 lane ablation。

用法:
python scripts/audit_node2_single_ranking_lane.py --json data/_replay/node2_single_ranking_lane.json
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean
from types import SimpleNamespace
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scipy.stats import spearmanr  # noqa: E402
from sklearn.linear_model import Ridge  # noqa: E402
from sklearn.preprocessing import StandardScaler  # noqa: E402

from scripts.audit_node2_weighted_composite import (  # noqa: E402
    INDEX_CACHE,
    N_GRID,
    REGIME_INDEX,
    WEIGHTED_KEYS,
    build_dataset,
)
from scripts.backtest_node2_v2 import _load_json  # noqa: E402
from scripts.phase5_extended_audit import _board_indices, _calendar  # noqa: E402
from scripts.audit_node2_weighted_composite import regime_map  # noqa: E402

BOARD_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
ARCHIVE = ROOT / "data" / "got_daily"
DATASET_CACHE = ROOT / "data" / "_replay" / "node2_single_ranking_dataset.npz"
TRAIN_END = "2025-12-31"
OOS_START = "2026-01-01"
LANE_CATS = ("mainline", "launch", "ambush", "exhausted", "other")
LANE_REF = "exhausted"
TOPK = (10, 30)
ALPHA = 1.0


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    return f"{v:.2f}" if isinstance(v, float) else str(v)


def _archive_lane_map() -> tuple[dict[tuple[str, str], str], dict[tuple[str, str], float]]:
    """真实 lane: 优先 features.lane_hint; 老归档用 active_mainline/ambush/exhausted 桶。

    注意: phase5 replay helper 的 lane_hint 是硬编码 mainline, 不能用于 ablation;
    这里只读归档 sector.json 的真实结构。老归档 300xxx/308xxx 代码不在 880xxx 板块缓存里,
    自然匹配不到, 不伪造映射。
    """
    lanes: dict[tuple[str, str], str] = {}
    strengths: dict[tuple[str, str], float] = {}
    valid = set(LANE_CATS)

    def add(iso: str, code: Any, lane: str, strength: Any) -> None:
        code = str(code or "")
        if not code:
            return
        lane = lane if lane in valid else "other"
        lanes[(iso, code)] = lane
        try:
            strengths[(iso, code)] = float(strength or 0.0)
        except (TypeError, ValueError):
            strengths[(iso, code)] = 0.0

    for p in sorted(ARCHIVE.glob("2026*/sector.json")):
        try:
            iso = datetime.strptime(p.parent.name, "%Y%m%d").date().isoformat()
            payload = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for f in payload.get("features") or []:
            add(iso, f.get("code"), str(f.get("lane_hint") or "other"), f.get("strength_score"))
        for key, lane in (
            ("active_mainline", "mainline"),
            ("ambush", "ambush"),
            ("near_miss_ambush", "ambush"),
            ("exhausted_mainline", "exhausted"),
        ):
            for item in payload.get(key) or []:
                if not isinstance(item, dict):
                    continue
                members = item.get("members")
                if isinstance(members, list):
                    for m in members:
                        if isinstance(m, dict):
                            add(iso, m.get("code"), lane, m.get("strength_score"))
                else:
                    add(iso, item.get("code"), lane, item.get("strength_score"))
    return lanes, strengths


def _bench_maps(index_payload: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for key, rows in index_payload.items():
        close = {r["date"]: r["close"] for r in rows if r.get("close") is not None}
        open_ = {r["date"]: r["open"] for r in rows if r.get("open") is not None}
        dates = sorted(close)
        out[key] = {"close": close, "open": open_, "dates": dates, "idx": {d: i for i, d in enumerate(dates)}}
    return out


def _bench_fwd(bench: dict, code: str, entry_date: str, exit_date: str) -> Optional[float]:
    b = bench.get(code)
    if not b:
        return None
    o = b["open"].get(entry_date)
    c = b["close"].get(exit_date)
    if not o or c is None:
        return None
    return c / o - 1.0


def _vol20(payload: dict, indices: dict, code: str, date: str) -> Optional[float]:
    j = indices[code].get(date)
    if j is None or j < 21:
        return None
    closes = payload[code].get("close") or []
    vals = []
    for k in range(j - 20, j + 1):
        a, b = closes[k - 1], closes[k]
        if a and b:
            vals.append(b / a - 1.0)
    if len(vals) < 15:
        return None
    return float(np.std(vals, ddof=1))


def _lane_onehot(lane: np.ndarray, cats: tuple[str, ...] = LANE_CATS, ref: str = LANE_REF) -> np.ndarray:
    cols = []
    for cat in cats:
        if cat == ref:
            continue
        cols.append((lane == cat).astype(float))
    cols.append((~np.isin(lane, cats)).astype(float))  # other/empty
    return np.vstack(cols).T if cols else np.zeros((len(lane), 0))


def _fit_predict(
    X: np.ndarray,
    y: np.ndarray,
    train_mask: np.ndarray,
    test_mask: np.ndarray,
) -> tuple[np.ndarray, Any, StandardScaler]:
    finite = train_mask & np.isfinite(y)
    scaler = StandardScaler()
    Xtr = scaler.fit_transform(X[finite])
    model = Ridge(alpha=ALPHA)
    model.fit(Xtr, y[finite])
    Xte = scaler.transform(X[test_mask])
    return model.predict(Xte), model, scaler


def _metrics(
    ds,
    U: np.ndarray,
    excess: np.ndarray,
    top20: np.ndarray,
    abs8: np.ndarray,
    quiet8: np.ndarray,
    scores: np.ndarray,
    mask: np.ndarray,
    k: int,
) -> dict:
    dates = ds.dates[mask]
    daily = []
    top_counts = []
    for d in sorted(set(dates.tolist())):
        rows = np.flatnonzero(mask & (ds.dates == d))
        if len(rows) < max(5, k):
            continue
        sc = scores[rows]
        u = U[rows]
        valid = np.isfinite(sc) & np.isfinite(u)
        if valid.sum() < max(5, k):
            continue
        idx = rows[valid]
        sc_v = sc[valid]
        order = np.argsort(-sc_v)
        top = idx[order[:k]]
        top_counts.append(len(top))
        daily.append(
            {
                "u": float(np.nanmean(U[top])),
                "excess": float(np.nanmean(excess[top])),
                "precision20": float(np.nanmean(top20[top])),
                "abs8": float(np.nanmean(abs8[top])),
                "quiet8": float(np.nanmean(quiet8[top])),
                "ic": (
                    float(spearmanr(sc_v, u[valid]).correlation)
                    if np.std(sc_v) > 0 and np.std(u[valid]) > 0
                    else None
                ),
            }
        )
    if not daily:
        return {
            "n_days": 0,
            "n_rows": int(mask.sum()),
            "n_top_mean": None,
            "topk_u": None,
            "topk_excess": None,
            "precision20": None,
            "abs8": None,
            "quiet8": None,
            "ic": None,
        }
    return {
        "n_days": len(daily),
        "n_rows": int(mask.sum()),
        "n_top_mean": round(float(mean(top_counts)), 2),
        "topk_u": round(mean(x["u"] for x in daily) * 100.0, 3),
        "topk_excess": round(mean(x["excess"] for x in daily) * 100.0, 3),
        "precision20": round(mean(x["precision20"] for x in daily) * 100.0, 2),
        "abs8": round(mean(x["abs8"] for x in daily) * 100.0, 2),
        "quiet8": round(mean(x["quiet8"] for x in daily) * 100.0, 2),
        "ic": round(mean(x["ic"] for x in daily if x["ic"] is not None), 4)
        if any(x["ic"] is not None for x in daily)
        else None,
    }


def _print_table(title: str, rows: list[dict]) -> None:
    print(f"\n{title}")
    print(
        f"{'model':18s} {'split':7s} {'K':>3s} {'days':>5s} {'rows':>7s} "
        f"{'topK_U%':>8s} {'topK_ex%':>9s} {'prec20%':>8s} {'IC':>7s} "
        f"{'abs8%':>7s} {'q8%':>6s}"
    )
    for r in rows:
        m = r["metrics"]
        print(
            f"{r['model']:18s} {r['split']:7s} {r['k']:3d} {m['n_days']:5d} {m['n_rows']:7d} "
            f"{_fmt(m['topk_u']):>8s} {_fmt(m['topk_excess']):>9s} {_fmt(m['precision20']):>8s} "
            f"{_fmt(m['ic']):>7s} {_fmt(m['abs8']):>7s} {_fmt(m['quiet8']):>6s}"
        )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Single ranking + lane ablation")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_single_ranking_lane.json"))
    parser.add_argument("--max-days", type=int, default=None)
    parser.add_argument("--rebuild", action="store_true")
    args = parser.parse_args(argv)

    payload = _load_json(BOARD_CACHE)
    index_payload = _load_json(INDEX_CACHE)
    if REGIME_INDEX not in index_payload:
        raise SystemExit(f"缺少指数缓存：{REGIME_INDEX}")
    regimes = regime_map(index_payload[REGIME_INDEX])
    calendar = _calendar(payload)
    indices = _board_indices(payload)
    if DATASET_CACHE.exists() and not args.rebuild and args.max_days is None:
        z = np.load(DATASET_CACHE, allow_pickle=False)
        ds = SimpleNamespace(
            x=z["x"],
            dates=z["dates"],
            codes=z["codes"],
            regime=z["regime"],
            labels={
                5: {
                    "ret": z["ret5"],
                    "abs": z["abs5"],
                    "quiet": z["quiet5"],
                }
            },
        )
        print(f"loaded dataset cache {DATASET_CACHE}")
    else:
        ds = build_dataset(payload, indices, calendar, regimes, max_days=args.max_days)
        if args.max_days is None:
            np.savez_compressed(
                DATASET_CACHE,
                x=ds.x,
                dates=np.asarray(ds.dates, dtype="U10"),
                codes=np.asarray(ds.codes, dtype="U16"),
                regime=np.asarray(ds.regime, dtype="U8"),
                ret5=ds.labels[5]["ret"],
                abs5=ds.labels[5]["abs"],
                quiet5=ds.labels[5]["quiet"],
            )
            print(f"wrote dataset cache {DATASET_CACHE}")
    print(f"dataset rows={len(ds.codes)} days={len(set(ds.dates.tolist()))} factors={len(WEIGHTED_KEYS)}")

    bench = _bench_maps(index_payload)
    ret = ds.labels[5]["ret"].astype(float)
    bench_fwd = np.full(len(ret), np.nan, dtype=float)
    vol = np.full(len(ret), np.nan, dtype=float)
    for i in range(len(ret)):
        code, date = str(ds.codes[i]), str(ds.dates[i])
        j = indices[code].get(date)
        if j is None or j + 5 >= len(payload[code].get("dates") or []):
            continue
        entry_date = payload[code]["dates"][j + 1]
        exit_date = payload[code]["dates"][j + 5]
        b = _bench_fwd(bench, "000905.SH", entry_date, exit_date)
        if b is not None:
            bench_fwd[i] = b
        vol[i] = _vol20(payload, indices, code, date) or np.nan
    excess = ret - bench_fwd
    U = excess / (vol * np.sqrt(5.0))
    U[~np.isfinite(U)] = np.nan
    excess[~np.isfinite(excess)] = np.nan

    # day-top20% by U
    top20 = np.zeros(len(U), dtype=bool)
    for d in set(ds.dates.tolist()):
        rows = np.flatnonzero(ds.dates == d)
        vals = U[rows]
        finite = np.isfinite(vals)
        if finite.sum() < 5:
            continue
        q = np.nanpercentile(vals[finite], 80)
        top20[rows[finite]] = vals[finite] >= q

    y = U.copy()
    finite_y = np.isfinite(y)
    lo, hi = np.nanpercentile(y[finite_y], [1, 99])
    y[finite_y] = np.clip(y[finite_y], lo, hi)

    X47 = ds.x.astype(float).copy()
    X47[~np.isfinite(X47)] = 0.5
    ma60_idx = WEIGHTED_KEYS.index("c_ma60_bias")
    s0 = X47[:, ma60_idx]

    full_train = (ds.dates <= TRAIN_END) & np.isfinite(y)
    full_oos = (ds.dates >= OOS_START) & np.isfinite(y)

    scores_s1_full = np.full(len(y), np.nan)
    pred, _, _ = _fit_predict(X47, y, full_train, full_oos)
    scores_s1_full[full_oos] = pred

    lanes_map, strength_map = _archive_lane_map()
    lane = np.array([lanes_map.get((str(d), str(c)), "") for d, c in zip(ds.dates, ds.codes)], dtype=object)
    strength = np.array([strength_map.get((str(d), str(c)), np.nan) for d, c in zip(ds.dates, ds.codes)], dtype=float)
    archive_mask = lane != ""
    archive_days = sorted(set(ds.dates[archive_mask].tolist()))
    if archive_days:
        split = max(1, int(len(archive_days) * 0.7))
        train_days = set(archive_days[:split])
        oos_days = set(archive_days[split:])
    else:
        train_days, oos_days = set(), set()
    arch_train = archive_mask & np.isin(ds.dates, list(train_days)) & np.isfinite(y)
    arch_oos = archive_mask & np.isin(ds.dates, list(oos_days)) & np.isfinite(y)
    Xlane = _lane_onehot(lane)

    s1_arch = np.full(len(y), np.nan)
    pred, _, _ = _fit_predict(X47, y, arch_train, arch_oos)
    s1_arch[arch_oos] = pred
    s2_arch = np.full(len(y), np.nan)
    X2 = np.hstack([X47, Xlane])
    pred2, model2, scaler2 = _fit_predict(X2, y, arch_train, arch_oos)
    s2_arch[arch_oos] = pred2

    hard = np.full(len(y), -np.inf)
    hard_mask = np.isin(lane, ("mainline", "launch", "ambush")) & np.isfinite(strength)
    hard[hard_mask] = strength[hard_mask]

    rows: list[dict] = []
    for k in TOPK:
        rows.append({"model": "S0_ma60", "split": "full_oos", "k": k, "metrics": _metrics(ds, U, excess, top20, ds.labels[5]["abs"], ds.labels[5]["quiet"], s0, full_oos, k)})
        rows.append({"model": "S1_47", "split": "full_oos", "k": k, "metrics": _metrics(ds, U, excess, top20, ds.labels[5]["abs"], ds.labels[5]["quiet"], scores_s1_full, full_oos, k)})
        rows.append({"model": "S1_47", "split": "arch_oos", "k": k, "metrics": _metrics(ds, U, excess, top20, ds.labels[5]["abs"], ds.labels[5]["quiet"], s1_arch, arch_oos, k)})
        rows.append({"model": "S2_47+lane", "split": "arch_oos", "k": k, "metrics": _metrics(ds, U, excess, top20, ds.labels[5]["abs"], ds.labels[5]["quiet"], s2_arch, arch_oos, k)})
        rows.append({"model": "hard_lane_ref", "split": "arch_oos", "k": k, "metrics": _metrics(ds, U, excess, top20, ds.labels[5]["abs"], ds.labels[5]["quiet"], hard, arch_oos, k)})

    _print_table("=== Single-ranking baseline + lane ablation (OOS) ===", rows)

    lane_cols = [c for c in LANE_CATS if c != LANE_REF] + ["other/empty"]
    coefs = {name: round(float(c), 4) for name, c in zip(lane_cols, model2.coef_[-len(lane_cols):])}
    lane_counts = Counter(lane[archive_mask].tolist())
    print("\n=== Lane feature ===")
    print("archive days", len(archive_days), "train", len(train_days), "oos", len(oos_days))
    print("lane counts", dict(sorted(lane_counts.items())))
    print("lane coefs (ref=%s)" % LANE_REF, coefs)
    print("archive rows", int(archive_mask.sum()), "train rows", int(arch_train.sum()), "oos rows", int(arch_oos.sum()))

    out = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "board_cache": str(BOARD_CACHE),
            "index_cache": str(INDEX_CACHE),
            "label": "U5 = (T+1 open→T+5 close ret - 000905 same-window ret)/(20d vol×√5)",
            "train_end": TRAIN_END,
            "oos_start": OOS_START,
            "alpha": ALPHA,
            "topk": list(TOPK),
            "lane_ref": LANE_REF,
            "lane_cats": list(LANE_CATS),
            "archive_days": len(archive_days),
            "archive_train_days": len(train_days),
            "archive_oos_days": len(oos_days),
            "archive_rows": int(archive_mask.sum()),
            "max_days": args.max_days,
        },
        "rows": rows,
        "lane_counts": dict(sorted(lane_counts.items())),
        "lane_coefficients": coefs,
        "archive_days": archive_days,
        "archive_train_days": sorted(train_days),
        "archive_oos_days": sorted(oos_days),
    }
    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\njson -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
