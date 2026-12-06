#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v7.5 Step 2：模块三板块微观聚合与 T3 触发 2026 OOS 审计。

口径源：``docs/got/plans/GOT_V7_5_RESIDUAL_VALUE_PREREGISTRATION.md`` §3。
纯离线只读；行业使用面板内 ``tdxhy`` 稳定行业映射，不读取 ``block_gn.dat``。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.v7_5.loader import (  # noqa: E402
    attach_adj_factor,
    load_adj_factor,
    load_panel,
)
from src.got.v7_5.sector_micro import (  # noqa: E402
    add_labels,
    add_sector_time_features,
    aggregate_sector_micro,
    build_stock_features,
    hybrid_selection,
    overlap_rate,
    recall_at_k,
    style_switch_days,
    top_codes,
)

DEFAULT_PANEL = "data/_replay/v7_panel.parquet"
DEFAULT_ADJ = "data/_replay/v7_5_adj_factor.parquet"
DEFAULT_OUT = "data/_replay/v7_5_sector_micro.json"
DEFAULT_REPORT = "docs/got/plans/GOT_V7_5_SECTOR_MICRO_REPORT.md"
OOS_START = "2026-01-01"
OOS_END = "2026-11-09"
K = 10
SENSITIVITY_K = 20
MIN_SECTOR_SIZE = 5
STYLE_FRACTION = 0.20
GATE_OVERLAP_MAX = 0.40
GATE_GAIN_MIN = 0.05
POST_1330_COLUMNS = (
    "ret",
    "amplitude",
    "turnover_full",
    "daily_vwap_adj",
    "entry_vwap",
    "entry_adj",
)


def _clean(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, Mapping):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_clean(item) for item in value]
    if isinstance(value, pd.Series):
        return [_clean(item) for item in value.tolist()]
    return str(value)


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(_clean(payload), ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _mean(values: Sequence[float]) -> float | None:
    clean = [value for item in values if (value := _finite(item)) is not None]
    return float(np.mean(clean)) if clean else None


def _pct(value: Any, digits: int = 2) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number * 100:.{digits}f}%"


def _num(value: Any, digits: int = 3) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number:.{digits}f}"


def _daily_stats(sector: pd.DataFrame, k: int) -> dict[str, Any]:
    overlaps: list[float] = []
    ma_recalls: list[float] = []
    t3_recalls: list[float] = []
    hybrid_recalls: list[float] = []
    union_recalls: list[float] = []
    days_with_labels = 0
    for day, block in sector.groupby("trade_date", sort=True):
        ma = top_codes(block, "ma60_bias_sector", k)
        t3 = top_codes(block, "t3_score", k)
        overlap = overlap_rate(ma, t3)
        if overlap is not None:
            overlaps.append(overlap)
        labels = block.loc[
            block["u5"].notna() & block["Y_high"].fillna(False).astype(bool),
            "industry",
        ].astype(str)
        if labels.empty:
            continue
        days_with_labels += 1
        hybrid = hybrid_selection(block, k=k)
        ma_recalls.append(recall_at_k(ma, labels) or 0.0)
        t3_recalls.append(recall_at_k(t3, labels) or 0.0)
        hybrid_recalls.append(recall_at_k(hybrid, labels) or 0.0)
        union_recalls.append(recall_at_k(list(set(ma) | set(t3)), labels) or 0.0)
    return {
        "overlap_avg": _mean(overlaps),
        "overlap_days": len(overlaps),
        "recall_ma60": _mean(ma_recalls),
        "recall_t3": _mean(t3_recalls),
        "recall_hybrid": _mean(hybrid_recalls),
        "recall_union": _mean(union_recalls),
        "days_with_labels": days_with_labels,
    }


def _style_switch_stats(
    sector: pd.DataFrame,
    switch_days: Sequence[str],
    k: int,
) -> dict[str, Any]:
    pure: list[float] = []
    hybrid: list[float] = []
    t3: list[float] = []
    cases: list[dict[str, Any]] = []
    by_day = {str(day): block for day, block in sector.groupby("trade_date", sort=True)}
    for day in switch_days:
        block = by_day.get(str(day))
        if block is None:
            continue
        labels = block.loc[
            block["u5"].notna() & block["Y_high"].fillna(False).astype(bool),
            "industry",
        ].astype(str)
        if labels.empty:
            continue
        ma = top_codes(block, "ma60_bias_sector", k)
        t3_top = top_codes(block, "t3_score", k)
        hybrid_sel = hybrid_selection(block, k=k)
        pure_value = recall_at_k(ma, labels) or 0.0
        t3_value = recall_at_k(t3_top, labels) or 0.0
        hybrid_value = recall_at_k(hybrid_sel, labels) or 0.0
        pure.append(pure_value)
        t3.append(t3_value)
        hybrid.append(hybrid_value)
        hits = sorted({str(item) for item in hybrid_sel} - {str(item) for item in ma})
        label_set = {str(item) for item in labels}
        cases.append(
            {
                "trade_date": str(day),
                "ma60_recall": pure_value,
                "t3_recall": t3_value,
                "hybrid_recall": hybrid_value,
                "gain": hybrid_value - pure_value,
                "hybrid_new_hits": [item for item in hits if item in label_set],
                "hybrid_new_all": [str(item) for item in hits],
            }
        )
    gains = [h - p for p, h in zip(pure, hybrid)]
    cases.sort(key=lambda item: (-float(item["gain"]), str(item["trade_date"])))
    return {
        "days": len(gains),
        "recall_ma60": _mean(pure),
        "recall_t3": _mean(t3),
        "recall_hybrid": _mean(hybrid),
        "gain": _mean(gains),
        "top_cases": cases[:10],
    }


def _coverage(stock: pd.DataFrame, sector: pd.DataFrame) -> dict[str, Any]:
    valid = stock.loc[stock["_valid"]]
    counts = (
        valid.groupby(["trade_date", "industry"]).size().rename("n").reset_index()
    )
    expected_all = len(counts)
    expected_min = int((counts["n"] >= MIN_SECTOR_SIZE).sum())
    included = len(sector)
    return {
        "groups_all": expected_all,
        "groups_min5": expected_min,
        "included": included,
        "coverage_all": included / expected_all if expected_all else None,
        "coverage_min5": included / expected_min if expected_min else None,
    }


def _leakage_check(panel: pd.DataFrame, adj: pd.DataFrame, dates: Sequence[str]) -> dict[str, Any]:
    raw = pd.read_parquet(panel)
    raw["trade_date"] = raw["trade_date"].astype(str).str.slice(0, 10)
    raw["code"] = raw["code"].astype(str)
    selected = sorted({str(day) for day in dates})[-30:]
    raw = raw.loc[raw["trade_date"].isin(selected)].copy()
    raw = attach_adj_factor(raw, adj)
    original = aggregate_sector_micro(build_stock_features(raw))
    mutated = raw.copy()
    rng = np.random.default_rng(7)
    for column in POST_1330_COLUMNS:
        if column not in mutated.columns:
            continue
        values = pd.to_numeric(mutated[column], errors="coerce").to_numpy(dtype="float64")
        scale = np.nanmedian(np.abs(values))
        if not math.isfinite(scale) or scale <= 0.0:
            scale = 1.0
        noise = rng.normal(0.0, 5.0 * scale, size=len(values))
        mutated[column] = values + noise
    changed = aggregate_sector_micro(build_stock_features(mutated))
    keys = ["trade_date", "industry"]
    left = original.sort_values(keys).reset_index(drop=True)
    right = changed.sort_values(keys).reset_index(drop=True)
    numeric = [
        column
        for column in left.columns
        if column not in keys and pd.api.types.is_numeric_dtype(left[column])
    ]
    max_delta = 0.0
    if not left.empty and not right.empty and left[keys].equals(right[keys]):
        for column in numeric:
            delta = np.nanmax(
                np.abs(
                    left[column].to_numpy(dtype="float64")
                    - right[column].to_numpy(dtype="float64")
                )
            )
            if math.isfinite(delta):
                max_delta = max(max_delta, float(delta))
    else:
        max_delta = float("inf")
    return {
        "rows": int(len(left)),
        "columns": numeric,
        "max_abs_delta": max_delta,
        "pass": max_delta == 0.0,
    }


def _gate(
    main: Mapping[str, Any],
    sensitivity: Mapping[str, Any],
    style: Mapping[str, Any],
    leakage: Mapping[str, Any],
    coverage: Mapping[str, Any],
) -> dict[str, Any]:
    overlap = _finite(main.get("overlap_avg"))
    gain = _finite(style.get("gain"))
    criteria = {
        "c1_overlap_lt_40pct": overlap is not None and overlap < GATE_OVERLAP_MAX,
        "c2_style_gain_ge_5pp": gain is not None and gain >= GATE_GAIN_MIN,
        "c3_zero_leakage_and_coverage": (
            bool(leakage.get("pass"))
            and _finite(coverage.get("coverage_min5")) is not None
            and float(coverage["coverage_min5"]) >= 1.0
        ),
    }
    return {
        "pass": all(criteria.values()),
        "criteria": criteria,
        "values": {
            "overlap_avg": overlap,
            "style_gain": gain,
            "leakage_max_abs_delta": leakage.get("max_abs_delta"),
            "coverage_min5": coverage.get("coverage_min5"),
            "sensitivity_k": SENSITIVITY_K,
            "sensitivity_overlap": sensitivity.get("overlap_avg"),
            "sensitivity_style_gain": sensitivity_style_gain(sensitivity),
        },
    }


def sensitivity_style_gain(sensitivity: Mapping[str, Any]) -> Any:
    return sensitivity.get("style_gain")


def _build_report(payload: Mapping[str, Any]) -> str:
    main = payload["oos_k10"]
    style = payload["style_switch_k10"]
    sensitivity = payload["oos_k20"]
    gate = payload["gate_m3"]
    lines = [
        "# GOT v7.5 模块三板块微观审计报告",
        "",
        f"- 生成时间：{payload['meta']['generated_at']}",
        f"- 面板：`{payload['meta']['panel']}`（{payload['meta']['rows']} 行 / "
        f"{payload['meta']['industries']} 个行业 / {payload['meta']['dates']} 日）",
        f"- OOS：`{OOS_START} .. {OOS_END}`；主 K={K}，敏感性 K={SENSITIVITY_K}",
        "",
        "## 1. 实现修正",
        "",
        "v7 面板的 `eligible` 排除了 13:30 涨幅 >= 70% 涨停幅度的股票。"
        "模块三若沿用它，`pioneer_density` 与龙头识别会恒为 0。实现改为：",
        "",
        "- 微观特征池：非 ST、未停牌、13:30 有效价量（含涨停/接近涨停）；",
        "- `sector_ret` 与 `Y_high`：仍按冻结口径使用 `eligible` 子集；",
        "- `adj_factor` 从日线缓存独立生成，不依赖 13:35–14:00 盘中 bar；",
        "- 板块聚合改为向量化实现，与逐组循环同口径（仅性能优化）；",
        "- 行业使用 `tdxhy` 静态快照（`pit_safe=True` 的稳定行业表，"
        "但非历史逐日 PIT），仅用于 OOS 对照，结论不外推到概念板块历史回推。",
        "",
        "## 2. 指标分布（OOS）",
        "",
        "| 指标 | 均值 | 中位数 | 非空日 |",
        "| :--- | ---: | ---: | ---: |",
    ]
    for item in payload["distribution"]:
        lines.append(
            f"| {item['name']} | {_num(item['mean'], 4)} | {_num(item['median'], 4)} | "
            f"{item['days']} |"
        )
    lines += [
        "",
        "## 3. T3 与 ma60_bias 异质性",
        "",
        "| 口径 | Top10 日均重合度 | ma60 Recall | T3 Recall | 混合 Recall | 并集 Recall | 标签日 |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
        f"| K=10 | {_pct(main.get('overlap_avg'))} | {_pct(main.get('recall_ma60'))} | "
        f"{_pct(main.get('recall_t3'))} | {_pct(main.get('recall_hybrid'))} | "
        f"{_pct(main.get('recall_union'))} | {main.get('days_with_labels')} |",
        f"| K=20（敏感性） | {_pct(sensitivity.get('overlap_avg'))} | "
        f"{_pct(sensitivity.get('recall_ma60'))} | {_pct(sensitivity.get('recall_t3'))} | "
        f"{_pct(sensitivity.get('recall_hybrid'))} | {_pct(sensitivity.get('recall_union'))} | "
        f"{sensitivity.get('days_with_labels')} |",
        "",
        "## 4. 风格剧烈切换日（等容量替换）",
        "",
        f"- 切换日：{style.get('days')} 天（OOS 行业排名 5 日 Spearman 最低 20%）",
        f"- 纯 ma60 Top10 Recall：{_pct(style.get('recall_ma60'))}",
        f"- T3 Top10 Recall：{_pct(style.get('recall_t3'))}",
        f"- 混合 Top10 Recall：{_pct(style.get('recall_hybrid'))}",
        f"- 净提升：**{_pct(style.get('gain'))}**（门禁要求 ≥ +5pp）",
        "",
        "| 交易日 | ma60 Recall | T3 Recall | 混合 Recall | 净提升 | 新增命中行业 |",
        "| :--- | ---: | ---: | ---: | ---: | :--- |",
    ]
    for case in style.get("top_cases", []):
        hits = "、".join(case.get("hybrid_new_hits") or []) or "—"
        lines.append(
            f"| {case['trade_date']} | {_pct(case['ma60_recall'])} | "
            f"{_pct(case['t3_recall'])} | {_pct(case['hybrid_recall'])} | "
            f"{_pct(case['gain'])} | {hits} |"
        )
    lines += [
        "",
        "## 5. 无损与覆盖",
        "",
        "| 检查 | 读数 | 判定 |",
        "| :--- | ---: | :---: |",
        f"| 篡改 13:35–15:00 后聚合 max|Δ| | {gate['values']['leakage_max_abs_delta']} | "
        f"{'PASS' if payload['leakage']['pass'] else 'FAIL'} |",
        f"| 行业组覆盖（≥5 只） | {_pct(payload['coverage']['coverage_min5'])} | "
        f"{'PASS' if (payload['coverage']['coverage_min5'] or 0) >= 1.0 else 'FAIL'} |",
        f"| 行业组覆盖（全部） | {_pct(payload['coverage']['coverage_all'])} | 参考 |",
        f"| 有效行业组 / 输出组 | {payload['coverage']['groups_min5']} / "
        f"{payload['coverage']['included']} | — |",
        "",
        "## 6. Gate M3（硬门禁）",
        "",
        "| 条件 | 读数 | 判定 |",
        "| :--- | ---: | :---: |",
        f"| c1 重合度 < 40% | {_pct(main.get('overlap_avg'))} | "
        f"{'PASS' if gate['criteria']['c1_overlap_lt_40pct'] else 'FAIL'} |",
        f"| c2 切换日净提升 ≥ +5pp | {_pct(style.get('gain'))} | "
        f"{'PASS' if gate['criteria']['c2_style_gain_ge_5pp'] else 'FAIL'} |",
        f"| c3 零泄漏 + 覆盖 100% | Δ={gate['values']['leakage_max_abs_delta']} / "
        f"{_pct(gate['values']['coverage_min5'])} | "
        f"{'PASS' if gate['criteria']['c3_zero_leakage_and_coverage'] else 'FAIL'} |",
        "",
        f"**Gate M3 总裁决：{'PASS' if gate['pass'] else 'FAIL'}**",
        "",
        "任一失败 → 不接入 Node 6 `[T3 微观触发]`；不调参重跑。",
        "",
        "## 7. 复现",
        "",
        "```bash",
        "python scripts/build_v7_5_adj_cache.py",
        "python scripts/audit_v7_5_sector_micro.py",
        "```",
        "",
        "产物：`data/_replay/v7_5_sector_micro.json`。",
    ]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="GOT v7.5 sector-micro audit (offline)."
    )
    parser.add_argument("--panel", default=DEFAULT_PANEL)
    parser.add_argument("--adj", default=DEFAULT_ADJ)
    parser.add_argument("--out", default=DEFAULT_OUT)
    parser.add_argument("--report", default=DEFAULT_REPORT)
    args = parser.parse_args(argv)

    panel = load_panel(args.panel, end=OOS_END)
    adj = load_adj_factor(args.adj)
    panel = attach_adj_factor(panel, adj)
    stock = build_stock_features(panel)
    sector = aggregate_sector_micro(stock)
    sector = add_sector_time_features(sector)
    sector = add_labels(sector)
    sector["trade_date"] = sector["trade_date"].astype(str).str.slice(0, 10)
    oos = sector.loc[
        (sector["trade_date"] >= OOS_START) & (sector["trade_date"] <= OOS_END)
    ].copy()

    main = _daily_stats(oos, K)
    sensitivity = _daily_stats(oos, SENSITIVITY_K)
    switch_days = style_switch_days(oos, STYLE_FRACTION)
    style = _style_switch_stats(oos, switch_days, K)
    sensitivity["style_gain"] = _style_switch_stats(oos, switch_days, SENSITIVITY_K)[
        "gain"
    ]
    coverage = _coverage(stock, sector)
    leakage = _leakage_check(args.panel, adj, list(oos["trade_date"].unique()))

    distribution = []
    for name in (
        "pioneer_density",
        "pioneer_z20",
        "leader_top2_excess",
        "sector_turn_surprise",
        "sector_vwap_breadth",
        "crowded_penalty",
        "t3_score",
    ):
        values = pd.to_numeric(oos[name], errors="coerce")
        distribution.append(
            {
                "name": name,
                "mean": _finite(values.mean()),
                "median": _finite(values.median()),
                "days": int(values.notna().sum()),
            }
        )

    gate = _gate(main, sensitivity, style, leakage, coverage)
    payload = {
        "meta": {
            "generated_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
            "panel": str(args.panel),
            "rows": int(len(panel)),
            "industries": int(oos["industry"].nunique()),
            "dates": int(oos["trade_date"].nunique()),
            "k": K,
            "sensitivity_k": SENSITIVITY_K,
        },
        "oos_k10": main,
        "oos_k20": sensitivity,
        "style_switch_k10": style,
        "switch_days": list(switch_days),
        "distribution": distribution,
        "coverage": coverage,
        "leakage": leakage,
        "gate_m3": gate,
    }
    _atomic_write_json(Path(args.out), payload)
    _atomic_write_text(Path(args.report), _build_report(payload))
    print(
        f"[v7.5] sector gate={'PASS' if gate['pass'] else 'FAIL'} "
        f"overlap={_pct(main.get('overlap_avg'))} gain={_pct(style.get('gain'))} "
        f"leak={leakage['max_abs_delta']} -> {args.out} / {args.report}"
    )
    print(f"  criteria={gate['criteria']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
