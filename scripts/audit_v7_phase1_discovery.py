#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v7 Phase 1 Discovery 分轨体检（纯离线，零 LLM / 零网络）。

口径源：
- ``docs/got/plans/GOT_V7_PREREGISTRATION.md`` §4.1（新 Gate 1）
- ``local://v7_contract.md`` §6

流程：
1. 加载 v7 面板（缺省 ``data/_replay/v7_panel.parquet``；缺失且
   ``--build-if-missing`` 时用 ``phase1_oos_guard=oos_start`` 现场构建，
   只在内存中使用，不写回标准面板路径，避免污染 Phase 2 的锁死 OOS）；
2. 立即截断 ``trade_date <= discovery_end``，再丢弃最后 ``max(H)`` 个交易日
   （embargo），因此 OOS 行从不进入任何选择/汇报计算；
3. 轨道 1：Family A/C 原始值与 ``add_neutralized_columns`` 的 ``_orth`` 值，
   计算 RankIC、D1–D10 超额、D10 桶序、年化毛超额、3 个发现期子折与覆盖率；
   ``smart_money_q_15d`` 取负向后参与排序，其余 A/C 原向；不使用 D1 负尾过关；
4. 轨道 2：Family B 的 3×3 条件矩阵（高压缩 × P50–P85 温和冲击）；
5. 相关性去冗余（12 维 + 2 锚，Spearman，每 3 个交易日取样，|r|>0.70 标记）；
6. 输出程序化 Gate 1 裁决与确定性 ``selected_features``。

用法：
    python scripts/audit_v7_phase1_discovery.py
    python scripts/audit_v7_phase1_discovery.py --build-if-missing \
        --report docs/got/plans/GOT_V7_PHASE1_REPORT.md
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.v7.data import add_neutralized_columns, build_panel  # noqa: E402
from src.got.v7.features import (  # noqa: E402
    ANCHOR_FEATURES,
    NEGATIVE_FEATURES,
    V7_A_FEATURES,
    V7_B_FEATURES,
    V7_C_FEATURES,
    V7_FEATURES,
)

DEFAULT_PANEL = "data/_replay/v7_panel.parquet"
DEFAULT_OUT = "data/_replay/v7_intraday_1330_phase1.json"
DEFAULT_REPORT = "docs/got/plans/GOT_V7_PHASE1_REPORT.md"
DEFAULT_DISCOVERY_END = "2025-12-31"
DEFAULT_OOS_START = "2026-01-01"
DEFAULT_HORIZONS = (10, 15)

COST_PER_PERIOD = 0.002  # 双边 0.20%
GATE_MULTIPLIER = 1.5
CORR_STRIDE = 3
CORR_FLAG_ABS = 0.70
MIN_IC_OBS = 10
MIN_CORR_OBS = 20


# ── 通用工具 ───────────────────────────────────────────────────────────

def _finite(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan)


def _f(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _clean(obj: Any) -> Any:
    """递归转成严格 JSON 可序列化结构（NaN/inf -> None）。"""
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, (np.bool_, bool)):
        return bool(obj)
    if isinstance(obj, (np.integer, int)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        return _f(obj)
    if isinstance(obj, np.ndarray):
        return [_clean(v) for v in obj.tolist()]
    if isinstance(obj, np.datetime64):
        return pd.Timestamp(obj).strftime("%Y-%m-%d")
    if isinstance(obj, (set, frozenset)):
        return sorted(_clean(v) for v in obj)
    if obj is pd.NA or obj is pd.NaT:
        return None
    if isinstance(obj, (pd.Timestamp, datetime, date)):
        return pd.Timestamp(obj).strftime("%Y-%m-%d")
    if isinstance(obj, Path):
        return str(obj)
    return obj


def _annualized(mean_excess: Optional[float], horizon: int) -> Optional[float]:
    if mean_excess is None:
        return None
    return mean_excess * 252.0 / float(horizon)


def _threshold(horizon: int) -> float:
    return GATE_MULTIPLIER * COST_PER_PERIOD * 252.0 / float(horizon)


def _pct(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:.2%}"


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# ── 面板加载 / 时间轴隔离 ─────────────────────────────────────────────

def _load_panel(path: Path, oos_start: pd.Timestamp, horizons: tuple[int, ...],
                build_if_missing: bool) -> tuple[pd.DataFrame, dict]:
    built = False
    build_meta: dict = {}
    if path.exists():
        panel = pd.read_parquet(path)
    elif build_if_missing:
        print(f"[v7-phase1] 面板缺失，现场构建（phase1_oos_guard={oos_start.date()}）...")
        panel, build_meta = build_panel(
            horizons=tuple(horizons),
            phase1_oos_guard=oos_start.strftime("%Y-%m-%d"),
        )
        built = True
    else:
        raise SystemExit(
            f"面板不存在：{path}\n"
            "请先运行 `python scripts/build_v7_features.py`，"
            "或加 `--build-if-missing` 现场构建 Discovery 面板。"
        )
    if not isinstance(panel, pd.DataFrame) or panel.empty:
        raise SystemExit(f"面板为空：{path}")
    if "trade_date" not in panel.columns:
        raise SystemExit("面板缺少 trade_date 列")
    panel = panel.copy()
    panel["trade_date"] = pd.to_datetime(panel["trade_date"]).dt.normalize()
    # 不在此处判定 OOS：完整面板天然含 OOS；调用方立即按 discovery_end 截断，
    # 并以选样集断言保证 OOS 行不参与任何选择/汇报。
    return panel, {"built_in_memory": built, "build_meta": build_meta}


def _selection_frame(panel: pd.DataFrame, discovery_end: pd.Timestamp,
                     oos_start: pd.Timestamp, max_h: int):
    disc = panel[panel["trade_date"] <= discovery_end].copy()
    if disc.empty:
        raise SystemExit(f"发现期无数据（<= {discovery_end.date()}）")
    dates = np.sort(disc["trade_date"].unique())
    if len(dates) <= max_h + 20:
        raise SystemExit(
            f"发现期交易日不足：{len(dates)} 个（需 > max(H)+20 = {max_h + 20}）"
        )
    selection_dates = dates[:-max_h]
    label_cutoff = pd.Timestamp(selection_dates[-1])
    if label_cutoff >= oos_start:
        raise RuntimeError(
            f"选样截止日 {label_cutoff.date()} 越过 OOS 起点 {oos_start.date()}"
        )
    selection = disc[disc["trade_date"] <= label_cutoff].copy()
    if selection.empty:
        raise SystemExit("选样期为空")
    if (selection["trade_date"] >= oos_start).any():
        raise RuntimeError("选样集混入 OOS 行，拒绝继续")
    return selection, selection_dates, label_cutoff, dates


def _validate_columns(frame: pd.DataFrame, features: list[str],
                      horizons: tuple[int, ...]) -> list[str]:
    required = ["code", "trade_date", "eligible", "industry", "ln_float_mv", "vol_20d"]
    required += list(features)
    required += list(ANCHOR_FEATURES)
    for h in horizons:
        required += [f"r_ex_{h}", f"L_zscore_excess_{h}"]
    return [c for c in required if c not in frame.columns]


# ── 轨道 1 指标 ────────────────────────────────────────────────────────

def _rank_ic(frame: pd.DataFrame, xcol: str, ycol: str) -> dict:
    sub = frame[["trade_date", xcol, ycol]].dropna().reset_index(drop=True)
    empty = {"rank_ic": None, "rank_ic_std": None, "rank_ic_days": 0,
             "rank_ic_positive_share": None}
    if sub.empty:
        return empty
    sizes = sub.groupby("trade_date").size()
    keep = sizes[sizes >= MIN_IC_OBS].index
    sub = sub[sub["trade_date"].isin(keep)].copy()
    if sub.empty:
        return empty
    sub["_rx"] = sub.groupby("trade_date")[xcol].rank()
    sub["_ry"] = sub.groupby("trade_date")[ycol].rank()
    ics = sub.groupby("trade_date")[["_rx", "_ry"]].apply(
        lambda g: g["_rx"].corr(g["_ry"]) if len(g) >= MIN_IC_OBS else np.nan
    ).dropna()
    if ics.empty:
        return empty
    return {
        "rank_ic": _f(ics.mean()),
        "rank_ic_std": _f(ics.std(ddof=1)) if len(ics) > 1 else None,
        "rank_ic_days": int(len(ics)),
        "rank_ic_positive_share": _f((ics > 0).mean()),
    }


def _leg_metrics(frame: pd.DataFrame, xcol: str, horizon: int,
                 folds: list[Any], pool_rows: int) -> dict:
    """单因子多头指标：RankIC / D1–D10 / D10 年化 / 子折 / 覆盖率。"""
    ex_col = f"r_ex_{horizon}"
    label_col = f"L_zscore_excess_{horizon}"
    tmp = pd.DataFrame({
        "trade_date": frame["trade_date"].to_numpy(),
        "x": _finite(frame[xcol]).to_numpy(),
        "ex": _finite(frame[ex_col]).to_numpy(),
        "z": _finite(frame[label_col]).to_numpy(),
    })
    valid_x = tmp["x"].notna()
    coverage = _f(valid_x.sum() / pool_rows) if pool_rows else None
    ic = _rank_ic(tmp, "x", "z")

    dec = tmp[valid_x & tmp["ex"].notna()].copy()
    decile_means: list[Optional[float]] = [None] * 10
    d10_mean = None
    d10_rank = None
    subfold_means: list[Optional[float]] = [None, None, None]
    if not dec.empty:
        dec["bucket"] = (
            dec.groupby("trade_date")["x"].rank(pct=True) * 10.0
        ).apply(np.ceil).clip(1, 10).astype("Int64")
        per_day = dec.groupby(["trade_date", "bucket"])["ex"].mean().reset_index()
        bucket_means = per_day.groupby("bucket")["ex"].mean().reindex(range(1, 11))
        decile_means = [_f(v) for v in bucket_means.to_list()]
        d10 = dec[dec["bucket"] == 10]
        if not d10.empty:
            d10_mean = _f(d10["ex"].mean())
            for i, fold_dates in enumerate(folds):
                part = d10[d10["trade_date"].isin(fold_dates)]
                subfold_means[i] = _f(part["ex"].mean()) if not part.empty else None
            ranked = bucket_means.rank(ascending=False, method="min")
            d10_rank_raw = _f(ranked.get(10))
            d10_rank = int(round(d10_rank_raw)) if d10_rank_raw is not None else None

    annualized = _annualized(d10_mean, horizon)
    positive_subfolds = int(sum(m is not None and m > 0 for m in subfold_means))
    return {
        "coverage": coverage,
        "pool_rows": int(pool_rows),
        "feature_rows": int(valid_x.sum()),
        "label_rows": int((valid_x & tmp["ex"].notna()).sum()),
        **ic,
        "decile_mean_excess": decile_means,
        "d10_mean_excess": d10_mean,
        "d10_annualized_gross": annualized,
        "d10_rank": d10_rank,
        "subfold_d10_mean_excess": subfold_means,
        "subfold_positive": positive_subfolds,
        "threshold_annualized": _threshold(horizon),
    }


def _track1(selection: pd.DataFrame, features: list[str], horizons: tuple[int, ...],
            folds: list[Any], pool_rows: int) -> dict:
    direction = {f: -1.0 if f in NEGATIVE_FEATURES else 1.0 for f in features}
    out: dict[str, dict] = {}
    condition1_features: list[str] = []

    for feat in features:
        raw_col = feat
        orth_col = f"{feat}_orth"
        entry: dict[str, Any] = {
            "family": "A" if feat in V7_A_FEATURES else "C",
            "direction": "negative (negated before ranking)"
            if direction[feat] < 0 else "positive (as-is)",
            "raw": {},
            "orth": {},
        }
        pass_hits: list[str] = []
        for variant, col in (("raw", raw_col), ("orth", orth_col)):
            series = direction[feat] * _finite(selection[col])
            frame = pd.DataFrame({"trade_date": selection["trade_date"], col: series})
            # 复用统一列名，避免下游区分
            frame = frame.rename(columns={col: "_x"})
            for h in horizons:
                metrics = _leg_metrics(
                    pd.DataFrame({
                        "trade_date": frame["trade_date"],
                        "_x": frame["_x"],
                        f"r_ex_{h}": selection[f"r_ex_{h}"],
                        f"L_zscore_excess_{h}": selection[f"L_zscore_excess_{h}"],
                    }),
                    "_x", h, folds, pool_rows,
                )
                if variant == "orth":
                    ok = (
                        metrics["d10_rank"] is not None
                        and metrics["d10_rank"] <= 2
                        and metrics["d10_annualized_gross"] is not None
                        and metrics["d10_annualized_gross"] >= metrics["threshold_annualized"]
                        and metrics["subfold_positive"] >= 2
                    )
                    metrics["condition1_pass"] = bool(ok)
                    if ok:
                        pass_hits.append(f"H={h}")
                else:
                    metrics["condition1_pass"] = None
                entry[variant][f"H{h}"] = metrics

        passed = bool(pass_hits)
        if passed:
            condition1_features.append(feat)
        best_h = None
        best_ann = None
        passing_horizons = [h for h in horizons if entry["orth"][f"H{h}"]["condition1_pass"]]
        for h in (passing_horizons or list(horizons)):
            m = entry["orth"][f"H{h}"]
            if m["d10_annualized_gross"] is not None and (
                best_ann is None or m["d10_annualized_gross"] > best_ann
            ):
                best_ann = m["d10_annualized_gross"]
                best_h = h
        reasons = []
        for h in horizons:
            m = entry["orth"][f"H{h}"]
            reason = (
                f"H={h} orth: D10 rank {m['d10_rank']} (need <=2), "
                f"annualized {_pct(m['d10_annualized_gross'])} "
                f"(need >= {_pct(m['threshold_annualized'])}), "
                f"subfolds {m['subfold_positive']}/3 (need >=2)"
            )
            if m["condition1_pass"]:
                reason = "PASS " + reason
            reasons.append(reason)
        entry["condition1_pass"] = passed
        entry["best_horizon"] = best_h
        entry["best_orth_annualized"] = best_ann
        entry["reason"] = " | ".join(reasons)
        out[feat] = entry

    return {
        "features": out,
        "condition1_features": condition1_features,
        "pass": bool(condition1_features),
    }


# ── 轨道 2 指标 ────────────────────────────────────────────────────────

def _pct_rank(frame: pd.DataFrame, col: str) -> pd.Series:
    values = _finite(frame[col])
    return values.groupby(frame["trade_date"]).rank(pct=True)


def _build_track2_bins(pool: pd.DataFrame) -> pd.DataFrame:
    work = pd.DataFrame({"trade_date": pool["trade_date"], "code": pool["code"]})
    comp_parts = []
    for col in ("squeeze_amp_5_20", "squeeze_turn_5_60"):
        # 压缩度：squeeze 比值越低越压缩 -> 取负向分位，高值 = 高压缩
        comp_parts.append(1.0 - _pct_rank(pool, col))
    work["compression"] = pd.concat(comp_parts, axis=1).mean(axis=1, skipna=True)

    shock_parts = [
        _pct_rank(pool, col)
        for col in ("ret_surprise_1330", "turn_surprise_1330", "cost_anchor_cross_60d")
    ]
    work["shock"] = pd.concat(shock_parts, axis=1).mean(axis=1, skipna=True)

    comp_rank = work["compression"].groupby(work["trade_date"]).rank(pct=True)
    work["compression_bin"] = np.ceil(comp_rank * 3.0).clip(1, 3)

    g = work.groupby("trade_date")["shock"]
    p50 = g.transform("quantile", 0.5)
    p85 = g.transform("quantile", 0.85)
    shock_bin = pd.Series(np.nan, index=work.index, dtype=float)
    valid = work["shock"].notna()
    shock_bin[valid & (work["shock"] <= p50)] = 0
    shock_bin[valid & (work["shock"] > p50) & (work["shock"] <= p85)] = 1
    shock_bin[valid & (work["shock"] > p85)] = 2
    work["shock_bin"] = shock_bin
    work["target"] = (work["compression_bin"] == 3) & (work["shock_bin"] == 1)
    return work


def _track2(pool: pd.DataFrame, work: pd.DataFrame, horizons: tuple[int, ...],
            folds: list[Any]) -> dict:
    pool_rows = int(len(work))
    daily = work.groupby("trade_date")["target"].agg(["sum", "size"])
    overall_cov = _f(daily["sum"].sum() / daily["size"].sum()) if pool_rows else None
    mean_daily_cov = _f((daily["sum"] / daily["size"]).mean()) if len(daily) else None
    out: dict[str, Any] = {
        "definition": {
            "compression": "mean of (1 - cross-sectional percentile) for "
                           "squeeze_amp_5_20 / squeeze_turn_5_60; high = compressed",
            "shock": "mean cross-sectional percentile of ret_surprise_1330 / "
                     "turn_surprise_1330 / cost_anchor_cross_60d",
            "compression_bins": "per-date terciles (low/mid/high)",
            "shock_bins": "per-date <=P50 / (P50,P85] / >P85",
            "target": "high compression x moderate shock (P50-P85]",
        },
        "by_horizon": {},
        "pass": False,
        "pass_horizons": [],
        "reason": "",
    }
    reasons: list[str] = []
    for h in horizons:
        ex = _finite(pool[f"r_ex_{h}"])
        target_ex = ex[work["target"].to_numpy()]
        mean_ex = _f(target_ex.mean()) if len(target_ex) else None
        annualized = _annualized(mean_ex, h)
        subfold_means: list[Optional[float]] = [None, None, None]
        for i, fold_dates in enumerate(folds):
            mask = work["target"] & pool["trade_date"].isin(fold_dates)
            part = ex[mask.to_numpy()]
            subfold_means[i] = _f(part.mean()) if len(part) else None
        positive_subfolds = int(sum(m is not None and m > 0 for m in subfold_means))
        threshold = _threshold(h)
        ci = work["compression_bin"].to_numpy()
        si = work["shock_bin"].to_numpy()
        grid: list[list[Optional[float]]] = [[None] * 3 for _ in range(3)]
        grid_counts: list[list[int]] = [[0] * 3 for _ in range(3)]
        for row in range(3):
            for col in range(3):
                mask = (ci == row + 1) & (si == col)
                values = ex[mask]
                grid[row][col] = _f(values.mean()) if len(values) else None
                grid_counts[row][col] = int(mask.sum())
        ok = (
            overall_cov is not None
            and overall_cov >= 0.05
            and annualized is not None
            and annualized >= threshold
            and positive_subfolds >= 2
        )
        metrics = {
            "coverage_overall": overall_cov,
            "coverage_mean_daily": mean_daily_cov,
            "target_rows": int(work["target"].sum()),
            "pool_rows": pool_rows,
            "target_mean_excess": mean_ex,
            "annualized_gross": annualized,
            "threshold_annualized": threshold,
            "subfold_target_mean_excess": subfold_means,
            "subfold_positive": positive_subfolds,
            "grid_mean_excess": grid,
            "grid_counts": grid_counts,
            "grid_axes": {
                "rows": "compression low/mid/high (1..3)",
                "cols": "shock <=P50 / (P50,P85] / >P85",
            },
            "condition2_pass": bool(ok),
            "reason": (
                f"H={h}: coverage {_pct(overall_cov)} (need >=5.00%), "
                f"annualized {_pct(annualized)} (need >= {_pct(threshold)}), "
                f"subfolds {positive_subfolds}/3 (need >=2)"
            ),
        }
        metrics["reason"] = ("PASS " if ok else "") + metrics["reason"]
        out["by_horizon"][f"H{h}"] = metrics
        reasons.append(metrics["reason"])
        if ok:
            out["pass_horizons"].append(h)
    out["pass"] = bool(out["pass_horizons"])
    out["reason"] = " | ".join(reasons)
    return out


# ── 相关性 ────────────────────────────────────────────────────────────

def _correlation(selection: pd.DataFrame, dates: np.ndarray) -> dict:
    cols = list(V7_FEATURES) + list(ANCHOR_FEATURES)
    sample_dates = list(dates[::CORR_STRIDE])
    total = pd.DataFrame(0.0, index=cols, columns=cols, dtype=float)
    count = pd.DataFrame(0, index=cols, columns=cols, dtype=int)
    used_dates = 0
    for d in sample_dates:
        block = selection.loc[selection["trade_date"] == d, cols]
        block = block.apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan)
        if len(block) < MIN_CORR_OBS:
            continue
        corr = block.corr(method="spearman", min_periods=MIN_CORR_OBS)
        mask = corr.notna()
        total[mask] = total[mask] + corr[mask]
        count[mask] = count[mask] + 1
        used_dates += 1
    mean_corr = total / count.where(count > 0)
    matrix: dict[str, dict[str, Optional[float]]] = {}
    flagged: list[dict] = []
    for a in cols:
        matrix[a] = {}
        for b in cols:
            value = _f(mean_corr.loc[a, b])
            matrix[a][b] = value
            if a < b and value is not None and abs(value) > CORR_FLAG_ABS:
                flagged.append({"a": a, "b": b, "rho": value})
    flagged.sort(key=lambda item: abs(item["rho"]), reverse=True)
    return {
        "features": cols,
        "stride": CORR_STRIDE,
        "sampled_dates": len(sample_dates),
        "usable_dates": used_dates,
        "min_periods": MIN_CORR_OBS,
        "flag_abs": CORR_FLAG_ABS,
        "spearman": matrix,
        "flagged_pairs": flagged,
        "note": "标记仅作预登记去冗余提示；selected_features 严格按 Gate 1 条件确定。",
    }


# ── 汇总 ──────────────────────────────────────────────────────────────

def _build_report(meta: dict, config: dict, track1: dict, track2: dict,
                  correlation: dict, gate1: dict, selected: list[str],
                  notes: list[str]) -> str:
    lines = [
        "# GOT v7 Phase 1 Discovery 体检报告",
        "",
        f"- 生成时间：{meta['created_at']}",
        f"- 面板：`{meta['panel']}`"
        + ("（现场构建，仅内存使用）" if meta["built_in_memory"] else ""),
        f"- 发现期：`{meta['discovery_dates'][0]} .. {meta['discovery_dates'][1]}`",
        f"- 选样期：`{meta['selection_dates'][0]} .. {meta['selection_dates'][1]}`"
        f"（{meta['selection_n_dates']} 日，embargo={meta['embargo_days']} 日）",
        f"- 锁死 OOS 起点：`{config['oos_start']}`（本次零读取）",
        f"- Gate 1：**{'PASS' if gate1['pass'] else 'FAIL'}**",
        f"- `force_arm1`：{str(gate1['force_arm1']).lower()}",
        "",
        "## 条件 ①（Family A/C 正交多头）",
        "",
        "| 特征 | 最佳 H | D10 rank | 年化毛超额 | 子折为正 | 判定 |",
        "| :--- | :---: | :---: | :---: | :---: | :--- |",
    ]
    for feat, entry in track1["features"].items():
        best_h = entry.get("best_horizon")
        if best_h is None:
            lines.append(f"| `{feat}` | - | - | - | - | FAIL |")
            continue
        m = entry["orth"][f"H{best_h}"]
        verdict = "PASS" if entry["condition1_pass"] else "FAIL"
        lines.append(
            f"| `{feat}` | {best_h} | {m['d10_rank']} | "
            f"{_pct(m['d10_annualized_gross'])} | "
            f"{m['subfold_positive']}/3 | {verdict} |"
        )
    lines += [
        "",
        "## 条件 ②（Family B 高压缩 × 温和冲击）",
        "",
        "| H | 覆盖率 | 目标年化毛超额 | 阈值 | 子折为正 | 判定 |",
        "| :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for key, m in track2["by_horizon"].items():
        lines.append(
            f"| {key} | {_pct(m['coverage_overall'])} | "
            f"{_pct(m['annualized_gross'])} | {_pct(m['threshold_annualized'])} | "
            f"{m['subfold_positive']}/3 | "
            f"{'PASS' if m['condition2_pass'] else 'FAIL'} |"
        )
    lines += [
        "",
        "## 冗余提示（|Spearman| > 0.70）",
        "",
    ]
    if correlation["flagged_pairs"]:
        for pair in correlation["flagged_pairs"]:
            lines.append(f"- `{pair['a']}` vs `{pair['b']}`：{pair['rho']:+.3f}")
    else:
        lines.append("- 无")
    lines += [
        "",
        "## Gate 1 结论",
        "",
        f"- 条件 ①：{'PASS' if gate1['condition1'] else 'FAIL'}"
        + (f"（{', '.join(track1['condition1_features'])}）"
           if track1["condition1_features"] else ""),
        f"- 条件 ②：{'PASS' if gate1['condition2'] else 'FAIL'}"
        + (f"（H={track2['pass_horizons']}）" if track2["pass_horizons"] else ""),
        f"- `selected_features`：{', '.join(f'`{f}`' for f in selected) or '空'}",
        "",
        "## 备注",
        "",
    ]
    lines += [f"- {note}" for note in notes]
    lines.append("")
    return "\n".join(lines)


def run(args) -> dict:
    horizons = tuple(sorted({int(item) for item in args.horizons.split(",") if item.strip()}))
    if not horizons:
        raise SystemExit("--horizons 为空")
    max_h = max(horizons)
    discovery_end = pd.Timestamp(args.discovery_end).normalize()
    oos_start = pd.Timestamp(args.oos_start).normalize()
    if discovery_end >= oos_start:
        raise SystemExit("--discovery-end 必须早于 --oos-start")

    panel_path = Path(args.panel)
    panel, load_meta = _load_panel(
        panel_path, oos_start, horizons, args.build_if_missing
    )
    selection_all, selection_dates, label_cutoff, discovery_dates = _selection_frame(
        panel, discovery_end, oos_start, max_h
    )
    last_sel_idx = int(np.searchsorted(discovery_dates, selection_dates[-1]))
    for h in horizons:
        if last_sel_idx + h > len(discovery_dates) - 1:
            raise RuntimeError(
                f"H={h} 标签越过发现期末日：selection index {last_sel_idx} + {h} "
                f"> discovery last index {len(discovery_dates) - 1}"
            )

    features_ac = list(V7_A_FEATURES) + list(V7_C_FEATURES)
    features_b = list(V7_B_FEATURES)
    missing = _validate_columns(selection_all, features_ac + features_b, horizons)
    if missing:
        raise SystemExit("面板缺列（Phase 1 无法继续）：" + ", ".join(missing))

    eligible = selection_all["eligible"].fillna(False).astype(bool)
    pool = selection_all[eligible].copy().reset_index(drop=True)
    if pool.empty:
        raise SystemExit("选样期无合格（eligible）行")
    pool_rows = int(len(pool))

    # 正交列仅在选样集上计算（OOS 行从未参与）
    pool = add_neutralized_columns(
        pool, features=features_ac, size_col="ln_float_mv",
        industry_col="industry", vol_col="vol_20d",
    )
    missing_orth = [f"{f}_orth" for f in features_ac if f"{f}_orth" not in pool.columns]
    if missing_orth:
        raise RuntimeError("add_neutralized_columns 未生成：" + ", ".join(missing_orth))

    folds = [np.sort(f) for f in np.array_split(np.asarray(selection_dates), 3)]
    track1 = _track1(pool, features_ac, horizons, folds, pool_rows)
    bins = _build_track2_bins(pool)
    track2 = _track2(pool, bins, horizons, folds)
    correlation = _correlation(pool, np.asarray(selection_dates))

    selected: list[str] = []
    for feat in features_ac:
        if track1["features"][feat]["condition1_pass"]:
            selected.append(feat)
    if track2["pass"]:
        selected.extend(features_b)
    selected = [f for f in V7_FEATURES if f in set(selected)]
    gate1_pass = bool(track1["pass"] or track2["pass"])
    gate1 = {
        "condition1": bool(track1["pass"]),
        "condition2": bool(track2["pass"]),
        "condition1_features": list(track1["condition1_features"]),
        "condition2_horizons": list(track2["pass_horizons"]),
        "pass": gate1_pass,
        "force_arm1": not gate1_pass,
        "reasons": [
            "condition1: " + ("PASS " + ", ".join(track1["condition1_features"])
                              if track1["pass"] else "FAIL (no A/C orth feature met "
                              "D10 top2 + annualized + 2/3 subfolds)"),
            "condition2: " + ("PASS H=" + ",".join(str(h) for h in track2["pass_horizons"])
                              if track2["pass"] else "FAIL (B target grid not met)"),
        ],
    }
    if gate1["force_arm1"]:
        gate1["reasons"].append(
            "Gate 1 全败：Phase 2 仍强制运行 Arm 1（12 维全包直通）做终极证伪。"
        )

    notes = [
        "OOS 行在加载后立即按 discovery_end 截断，选样另扣 max(H) embargo；"
        "本报告零 OOS 数字。",
        "条件 ① 只在 `_orth`（对 ln_float_mv + 行业哑变量 + vol_20d 正交）上判定，"
        "原始值仅作对照；禁止用 D1 负尾过关。",
        "`smart_money_q_15d` 在所有排序前取负向（越低越好），其余 A/C 原向。",
        "年化口径：H 日超额均值 × 252 / H；阈值 = 1.5 × 0.002 × 252 / H。",
        "Family B 压缩度按 `1 - 截面分位(squeeze ratio)` 聚合，"
        "即 squeeze 比值低 = 高压缩；冲击为三项截面分位均值。",
        "静态 tdxhy.cfg 行业快照非历史 PIT，行业前视风险沿用面板披露。",
        "相关性标记仅作提示，Phase 2 冻结前如需去冗余须显式预登记。",
        "全程离线、零 LLM、零网络、未读取 .env。",
    ]

    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    meta = {
        "created_at": created_at,
        "panel": str(panel_path),
        "built_in_memory": load_meta["built_in_memory"],
        "build_meta": load_meta["build_meta"],
        "panel_rows_after_filter": int((panel["trade_date"] <= discovery_end).sum()),
        "discovery_dates": [
            pd.Timestamp(discovery_dates[0]).strftime("%Y-%m-%d"),
            pd.Timestamp(discovery_dates[-1]).strftime("%Y-%m-%d"),
        ],
        "discovery_n_dates": int(len(discovery_dates)),
        "selection_dates": [
            pd.Timestamp(selection_dates[0]).strftime("%Y-%m-%d"),
            pd.Timestamp(selection_dates[-1]).strftime("%Y-%m-%d"),
        ],
        "selection_n_dates": int(len(selection_dates)),
        "label_cutoff": label_cutoff.strftime("%Y-%m-%d"),
        "embargo_days": int(max_h),
        "selection_rows": int(len(selection_all)),
        "selection_eligible_rows": pool_rows,
        "assertions": {
            "selection_has_no_oos_date": True,
            "selection_before_oos": True,
            "selection_dropped_dates": int(max_h),
            "labels_within_discovery": True,
        },
    }
    config = {
        "discovery_end": discovery_end.strftime("%Y-%m-%d"),
        "oos_start": oos_start.strftime("%Y-%m-%d"),
        "horizons": list(horizons),
        "max_horizon": int(max_h),
        "cost_per_period": COST_PER_PERIOD,
        "gate_multiplier": GATE_MULTIPLIER,
        "annualization": "H-day mean excess * 252 / H",
        "threshold_formula": "1.5 * 0.002 * 252 / H",
        "neutralization": {
            "features": features_ac,
            "size_col": "ln_float_mv",
            "industry_col": "industry",
            "vol_col": "vol_20d",
        },
        "orientation": {f: (-1.0 if f in NEGATIVE_FEATURES else 1.0) for f in features_ac},
        "track2_bins": track2["definition"],
        "correlation": {"stride": CORR_STRIDE, "flag_abs": CORR_FLAG_ABS},
        "subfolds": 3,
        "min_ic_obs": MIN_IC_OBS,
        "min_corr_obs": MIN_CORR_OBS,
    }
    features_catalog = {
        "A": list(V7_A_FEATURES),
        "B": features_b,
        "C": list(V7_C_FEATURES),
        "all": list(V7_FEATURES),
        "anchors": list(ANCHOR_FEATURES),
        "negative": list(NEGATIVE_FEATURES),
    }

    report = {
        "phase": "phase1_discovery",
        "meta": meta,
        "config": config,
        "features": features_catalog,
        "track1": track1,
        "track2": track2,
        "correlation": correlation,
        "gate1": gate1,
        "selected_features": selected,
        "notes": notes,
    }
    report = _clean(report)

    out_path = Path(args.out)
    _atomic_write_text(out_path, json.dumps(report, ensure_ascii=False, indent=2))

    if args.report is not None:
        md = _build_report(
            report["meta"], report["config"], report["track1"], report["track2"],
            report["correlation"], report["gate1"], report["selected_features"], notes,
        )
        _atomic_write_text(Path(args.report), md)

    _print_summary(report)
    print(f"\n已写入 {out_path}")
    if args.report is not None:
        print(f"已写入 {args.report}")
    return report


def _print_summary(report: dict) -> None:
    meta = report["meta"]
    gate = report["gate1"]
    print("=" * 78)
    print("GOT v7 Phase 1 Discovery 分轨体检")
    print("=" * 78)
    print(
        f"选样期 {meta['selection_dates'][0]}..{meta['selection_dates'][1]} "
        f"({meta['selection_n_dates']} 日, embargo={meta['embargo_days']}), "
        f"合格行 {meta['selection_eligible_rows']}"
    )
    print("\n[条件 ①] Family A/C 正交多头（年化/阈值，子折）")
    for feat, entry in report["track1"]["features"].items():
        best_h = entry.get("best_horizon")
        if best_h is None:
            print(f"  {feat:26s} 无有效指标")
            continue
        m = entry["orth"][f"H{best_h}"]
        print(
            f"  {feat:26s} H={best_h:<2d} D10 #{m['d10_rank']} "
            f"ann={_pct(m['d10_annualized_gross'])} "
            f"(thr {_pct(m['threshold_annualized'])}), sub={m['subfold_positive']}/3 "
            f"-> {'PASS' if entry['condition1_pass'] else 'FAIL'}"
        )
    print("\n[条件 ②] Family B 高压缩 × 温和冲击")
    for key, m in report["track2"]["by_horizon"].items():
        print(
            f"  {key:4s} coverage={_pct(m['coverage_overall'])} "
            f"ann={_pct(m['annualized_gross'])} "
            f"(thr {_pct(m['threshold_annualized'])}), sub={m['subfold_positive']}/3 "
            f"-> {'PASS' if m['condition2_pass'] else 'FAIL'}"
        )
    print("\n[相关性] |Spearman| > 0.70 标记")
    pairs = report["correlation"]["flagged_pairs"]
    if pairs:
        for pair in pairs[:10]:
            print(f"  {pair['a']:26s} vs {pair['b']:26s} r={pair['rho']:+.3f}")
        if len(pairs) > 10:
            print(f"  ... 共 {len(pairs)} 对")
    else:
        print("  无")
    print(
        f"\n[Gate 1] {'PASS' if gate['pass'] else 'FAIL'} | "
        f"force_arm1={str(gate['force_arm1']).lower()} | "
        f"selected={report['selected_features']}"
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="GOT v7 Phase 1 Discovery 分轨体检")
    parser.add_argument("--panel", default=DEFAULT_PANEL, help="v7 面板 parquet")
    parser.add_argument("--out", default=DEFAULT_OUT, help="Phase 1 JSON 输出")
    parser.add_argument("--discovery-end", default=DEFAULT_DISCOVERY_END)
    parser.add_argument("--oos-start", default=DEFAULT_OOS_START)
    parser.add_argument("--horizons", default=",".join(str(h) for h in DEFAULT_HORIZONS))
    parser.add_argument("--build-if-missing", action="store_true",
                        help="面板缺失时用 phase1_oos_guard 现场构建（仅内存）")
    parser.add_argument("--report", nargs="?", const=DEFAULT_REPORT, default=None,
                        help="可选：写 Phase 1 Markdown 报告（缺省路径 %s）" % DEFAULT_REPORT)
    args = parser.parse_args(argv)
    run(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
