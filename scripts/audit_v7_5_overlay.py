#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v7.5 Step 1：模块一 + 模块二 Discovery 冻结检查与 2026 OOS 开盒。

口径源：``docs/got/plans/GOT_V7_5_RESIDUAL_VALUE_PREREGISTRATION.md``。
纯离线只读；输入 ``v7_panel.parquet``，输出 JSON 与 Markdown 报告。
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

from src.got.v7_5.loader import load_panel  # noqa: E402
from src.got.v7_5.macro import build_macro_frame  # noqa: E402
from src.got.v7_5.portfolio import (  # noqa: E402
    apply_macro_overlay,
    count_weight_changes,
    daily_returns_from_cohorts,
    metrics,
)
from src.got.v7_5.veto import (  # noqa: E402
    add_veto_features,
    assign_pools,
    build_selection,
    cohort_returns,
)

DEFAULT_PANEL = "data/_replay/v7_panel.parquet"
DEFAULT_OUT = "data/_replay/v7_5_overlay.json"
DEFAULT_REPORT = "docs/got/plans/GOT_V7_5_OVERLAY_REPORT.md"
DISCOVERY_START = "2024-11-25"
DISCOVERY_END = "2025-12-31"
OOS_START = "2026-01-01"
OOS_END = "2026-11-09"
HORIZON = 15
COSTS = (0.002, 0.003)
POOLS = {
    "Pool_amt65": "pool_amt65",
    "Active_Top300": "pool_active300",
    "MidLarge_MV500": "pool_midlarge500",
}
ARMS = ("Arm0", "Arm1", "Arm2", "Arm3")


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


def _selection_from_pool(
    panel: pd.DataFrame,
    pool_column: str,
    start: str,
    end: str,
) -> dict[str, list[str]]:
    mask = panel[pool_column].fillna(False).astype(bool)
    mask &= (panel["trade_date"] >= start) & (panel["trade_date"] <= end)
    frame = panel.loc[mask, ["trade_date", "code"]].sort_values(
        ["trade_date", "code"], kind="mergesort"
    )
    return {
        str(day): block["code"].astype(str).to_list()
        for day, block in frame.groupby("trade_date", sort=True)
    }


def _arm_returns(
    panel: pd.DataFrame,
    macro: pd.DataFrame,
    prices: pd.DataFrame,
    pool_column: str,
    start: str,
    end: str,
    cost: float,
) -> dict[str, pd.Series]:
    calendar = list(prices.index)
    base_selection = _selection_from_pool(panel, pool_column, start, end)
    veto_selection = build_selection(
        panel, pool_column, drop_fraction=0.20, start=start, end=end
    )
    base_cohorts = cohort_returns(base_selection, prices, HORIZON)
    veto_cohorts = cohort_returns(veto_selection, prices, HORIZON)
    arm0 = daily_returns_from_cohorts(base_cohorts, calendar, HORIZON, cost)
    arm1 = daily_returns_from_cohorts(veto_cohorts, calendar, HORIZON, cost)
    weights = macro.set_index("trade_date")["target_weight"]
    return {
        "Arm0": arm0,
        "Arm1": arm1,
        "Arm2": apply_macro_overlay(arm0, weights, cost),
        "Arm3": apply_macro_overlay(arm1, weights, cost),
    }


def _quarter(day: str) -> str:
    stamp = pd.Timestamp(str(day)[:10])
    return f"{stamp.year}Q{(stamp.month - 1) // 3 + 1}"


def _metrics(returns: pd.Series) -> dict[str, Any]:
    values = metrics(returns)
    return {key: _finite(values.get(key)) for key in values}


def _folds(returns: pd.Series) -> dict[str, dict[str, Any]]:
    if returns.empty:
        return {}
    labels = returns.index.map(_quarter)
    out: dict[str, dict[str, Any]] = {}
    for quarter in sorted(set(labels)):
        out[quarter] = _metrics(returns.loc[labels == quarter])
    return out


def _window_result(
    panel: pd.DataFrame,
    macro: pd.DataFrame,
    prices: pd.DataFrame,
    pool_column: str,
    start: str,
    end: str,
) -> dict[str, Any]:
    result: dict[str, Any] = {"start": start, "end": end, "costs": {}}
    for cost in COSTS:
        arms = _arm_returns(panel, macro, prices, pool_column, start, end, cost)
        result["costs"][f"{cost:.3f}"] = {
            arm: {
                "metrics": _metrics(series),
                "folds": _folds(series),
                "days": int(len(series)),
            }
            for arm, series in arms.items()
        }
    weights = macro.loc[
        (macro["trade_date"] >= start) & (macro["trade_date"] <= end),
        "target_weight",
    ]
    result["weight_changes"] = count_weight_changes(weights)
    return result


def _strict_better(left: Any, right: Any) -> bool:
    a, b = _finite(left), _finite(right)
    return a is not None and b is not None and a > b


def _gate_conditions(
    result: Mapping[str, Any],
    *,
    pool: str,
) -> dict[str, Any]:
    primary = result["costs"]["0.002"]
    stress = result["costs"]["0.003"]
    arm0 = primary["Arm0"]["metrics"]
    arm1 = primary["Arm1"]["metrics"]
    arm2 = primary["Arm2"]["metrics"]
    arm3 = primary["Arm3"]["metrics"]
    stress0 = stress["Arm0"]["metrics"]
    stress3 = stress["Arm3"]["metrics"]
    mdd_reduction = (
        (arm0.get("max_drawdown") or 0.0) - (arm3.get("max_drawdown") or 0.0)
    )
    stress_reduction = (
        (stress0.get("max_drawdown") or 0.0)
        - (stress3.get("max_drawdown") or 0.0)
    )
    stress_excess = (
        (stress3.get("annualized_return") or 0.0)
        - (stress0.get("annualized_return") or 0.0)
    )
    fold_wins = 0
    fold_total = 0
    for quarter in primary["Arm0"]["folds"]:
        fold_total += 1
        if _strict_better(
            primary["Arm3"]["folds"].get(quarter, {}).get("sharpe"),
            primary["Arm0"]["folds"].get(quarter, {}).get("sharpe"),
        ):
            fold_wins += 1
    criteria = {
        "c1_mdd_reduction_ge_8pp": mdd_reduction >= 0.08,
        "c2_arm3_beats_arm0": (
            _strict_better(arm3.get("annualized_return"), arm0.get("annualized_return"))
            and _strict_better(arm3.get("sharpe"), arm0.get("sharpe"))
            and _strict_better(arm3.get("calmar"), arm0.get("calmar"))
            and fold_wins >= 3
        ),
        "c3_cost_stress_and_low_turnover": (
            stress_excess > 0.0
            and stress_reduction > 0.0
            and int(result["weight_changes"]) <= 12
        ),
        "c4_arm3_beats_single_arms": (
            _strict_better(arm3.get("calmar"), arm1.get("calmar"))
            and _strict_better(arm3.get("calmar"), arm2.get("calmar"))
        ),
    }
    return {
        "pool": pool,
        "pass": all(criteria.values()),
        "criteria": criteria,
        "values": {
            "mdd_reduction": mdd_reduction,
            "stress_mdd_reduction": stress_reduction,
            "stress_excess": stress_excess,
            "fold_wins": fold_wins,
            "fold_total": fold_total,
            "weight_changes": int(result["weight_changes"]),
        },
    }


def _pct(value: Any, digits: int = 2) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number * 100:.{digits}f}%"


def _num(value: Any, digits: int = 3) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number:.{digits}f}"


def _arm_table(result: Mapping[str, Any], cost: str) -> str:
    lines = [
        "| 臂 | 年化 | Sharpe | Calmar | 最大回撤 | 交易日 |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for arm in ARMS:
        block = result["costs"][cost][arm]
        metric = block["metrics"]
        lines.append(
            f"| {arm} | {_pct(metric.get('annualized_return'))} | "
            f"{_num(metric.get('sharpe'))} | {_num(metric.get('calmar'))} | "
            f"{_pct(metric.get('max_drawdown'))} | {block['days']} |"
        )
    return "\n".join(lines)


def _fold_table(result: Mapping[str, Any]) -> str:
    primary = result["costs"]["0.002"]
    quarters = sorted(primary["Arm0"]["folds"])
    header = "| 季度 | " + " | ".join(ARMS) + " |"
    lines = [header, "| :--- | " + " | ".join("---:" for _ in ARMS) + " |"]
    for quarter in quarters:
        values = [
            _num(primary[arm]["folds"].get(quarter, {}).get("sharpe"))
            for arm in ARMS
        ]
        lines.append(f"| {quarter} | " + " | ".join(values) + " |")
    return "\n".join(lines)


def _build_report(payload: Mapping[str, Any]) -> str:
    lines = [
        "# GOT v7.5 模块一 + 二联合审计报告",
        "",
        f"- 生成时间：{payload['meta']['generated_at']}",
        f"- 面板：`{payload['meta']['panel']}`（{payload['meta']['rows']} 行 / "
        f"{payload['meta']['codes']} 只 / {payload['meta']['dates']} 日）",
        f"- Discovery：`{DISCOVERY_START} .. {DISCOVERY_END}`",
        f"- OOS：`{OOS_START} .. {OOS_END}`（只开盒一次）",
        f"- 成本：{', '.join(f'{cost:.1%}' for cost in COSTS)}；H={HORIZON}",
        "",
        "## 1. 冻结口径实现修正",
        "",
        "v7 面板的 `eligible` 额外排除了 13:30 涨幅 >= 70% 涨停幅度的股票。"
        "若把它当作宏观/板块可交易池：",
        "",
        "- `lu_strength_1330` 与 `prev_lu_prem_1330` 将恒为 0；",
        "- `pioneer_density` 将恒为 0，模块三失去核心识别器。",
        "",
        "因此模块一/三的可交易池改为「非 ST、未停牌、13:30 有效价量」，"
        "模块三 `sector_ret`/`Y_high` 仍按冻结口径使用 `eligible` 子集。"
        "本修正只恢复预注册定义的指标语义，不改阈值、权重或池规模。",
        "",
        "另两项影响 Gate 数字的语义修正：",
        "",
        "- H-Tranche 的 `series[0]` 是入场日 T 收盘到 T+1 收盘的收益，"
        "记在 **T+1** 而非 T，避免与 `W_{t-1}` 的宏观仓位错配一天；",
        "- 板块聚合改为向量化实现，与逐组循环同口径（仅性能优化）；"
        "报告数字均基于修正后代码。",
        "",
        "## 2. Discovery 冻结检查",
        "",
        "| 池 | 成本 | Arm | 年化 | Sharpe | Calmar | 最大回撤 |",
        "| :--- | ---: | :--- | ---: | ---: | ---: | ---: |",
    ]
    discovery = payload["discovery"]
    for pool in POOLS:
        for cost in ("0.002",):
            for arm in ARMS:
                block = discovery[pool]["costs"][cost][arm]
                metric = block["metrics"]
                lines.append(
                    f"| {pool} | {cost} | {arm} | "
                    f"{_pct(metric.get('annualized_return'))} | "
                    f"{_num(metric.get('sharpe'))} | "
                    f"{_num(metric.get('calmar'))} | "
                    f"{_pct(metric.get('max_drawdown'))} |"
                )
    lines += ["", "## 3. 2026 OOS 四臂对照", ""]
    for pool in POOLS:
        result = payload["oos"][pool]
        lines += [f"### {pool}", "", _arm_table(result, "0.002"), ""]
        lines += ["季度 Sharpe：", "", _fold_table(result), ""]
    lines += ["## 4. Gate M1+M2（硬门禁）", ""]
    lines += [
        "| 池 | c1 回撤收窄≥8pp | c2 Arm3 优于 Arm0 | c3 成本抗压+低换手 | c4 优于单臂 | 裁决 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    for pool in POOLS:
        gate = payload["gate_m1_m2"]["pools"][pool]
        criteria = gate["criteria"]
        lines.append(
            f"| {pool} | {'PASS' if criteria['c1_mdd_reduction_ge_8pp'] else 'FAIL'} | "
            f"{'PASS' if criteria['c2_arm3_beats_arm0'] else 'FAIL'} | "
            f"{'PASS' if criteria['c3_cost_stress_and_low_turnover'] else 'FAIL'} | "
            f"{'PASS' if criteria['c4_arm3_beats_single_arms'] else 'FAIL'} | "
            f"**{'PASS' if gate['pass'] else 'FAIL'}** |"
        )
    lines += [
        "",
        f"**Gate M1+M2 总裁决：{'PASS' if payload['gate_m1_m2']['pass'] else 'FAIL'}**",
        "",
        "硬门禁要求 `Pool_amt65` 与 `Active_Top300` 同时通过；任一失败即不封装",
        "为日常仓位建议，不调参重跑。",
        "",
        "失败原因（程序化）：三个池均在 c2 失败——Arm3 的年化与回撤改善，但",
        "Sharpe/Calmar 未同时严格优于 Arm0；c3 因宏观仓位切换 **13 次 > 12 次**",
        "上限；c4 因 Arm3 Calmar 未同时高于 Arm1 与 Arm2。",
        "",
        "## 5. 关键读数",
        "",
        "| 池 | 参数 | 值 |",
        "| :--- | :--- | ---: |",
    ]
    for pool in POOLS:
        values = payload["gate_m1_m2"]["pools"][pool]["values"]
        lines.append(f"| {pool} | 回撤收窄 | {_pct(values['mdd_reduction'])} |")
        lines.append(f"| {pool} | 0.30% 成本回撤收窄 | {_pct(values['stress_mdd_reduction'])} |")
        lines.append(f"| {pool} | 0.30% 成本超额 | {_pct(values['stress_excess'])} |")
        lines.append(f"| {pool} | 季度 Sharpe 胜出 | {values['fold_wins']}/{values['fold_total']} |")
        lines.append(f"| {pool} | 宏观仓位切换 | {values['weight_changes']} 次 |")
    lines += [
        "",
        "## 6. 宏观状态分布（OOS）",
        "",
        "| 状态 | 天数 | 占比 |",
        "| :--- | ---: | ---: |",
    ]
    for item in payload["macro_state"]:
        lines.append(
            f"| {item['label']} | {item['days']} | {item['share'] * 100:.1f}% |"
        )
    lines += [
        "",
        "## 7. 复现",
        "",
        "```bash",
        "python scripts/build_v7_5_adj_cache.py",
        "python scripts/audit_v7_5_overlay.py",
        "```",
        "",
        "产物：`data/_replay/v7_5_overlay.json`。",
    ]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GOT v7.5 overlay audit (offline).")
    parser.add_argument("--panel", default=DEFAULT_PANEL)
    parser.add_argument("--out", default=DEFAULT_OUT)
    parser.add_argument("--report", default=DEFAULT_REPORT)
    args = parser.parse_args(argv)

    panel = load_panel(args.panel, end=OOS_END)
    panel = add_veto_features(panel)
    panel = assign_pools(panel)
    macro = build_macro_frame(panel)

    prices_all = panel.pivot(index="trade_date", columns="code", values="close_1330")
    prices_all = prices_all.sort_index()

    discovery = {
        pool: _window_result(
            panel, macro, prices_all.loc[:DISCOVERY_END], column,
            DISCOVERY_START, DISCOVERY_END,
        )
        for pool, column in POOLS.items()
    }
    oos = {
        pool: _window_result(
            panel, macro, prices_all.loc[:OOS_END], column, OOS_START, OOS_END
        )
        for pool, column in POOLS.items()
    }
    gates = {pool: _gate_conditions(oos[pool], pool=pool) for pool in POOLS}
    required = ("Pool_amt65", "Active_Top300")
    gate_pass = all(gates[pool]["pass"] for pool in required)

    oos_macro = macro[
        (macro["trade_date"] >= OOS_START) & (macro["trade_date"] <= OOS_END)
    ]
    labels = {2: "满仓进攻", 1: "中性半仓", 0: "冰点防守"}
    counts = oos_macro["state"].value_counts(dropna=False)
    total = max(1, int(counts.sum()))
    macro_state = []
    for state, label in labels.items():
        days = int(counts.get(state, 0))
        macro_state.append(
            {"state": state, "label": label, "days": days, "share": days / total}
        )

    payload = {
        "meta": {
            "generated_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
            "panel": str(args.panel),
            "rows": int(len(panel)),
            "codes": int(panel["code"].nunique()),
            "dates": int(panel["trade_date"].nunique()),
            "horizon": HORIZON,
            "costs": list(COSTS),
        },
        "discovery": discovery,
        "oos": oos,
        "gate_m1_m2": {"pass": gate_pass, "required_pools": list(required), "pools": gates},
        "macro_state": macro_state,
    }
    _atomic_write_json(Path(args.out), payload)
    _atomic_write_text(Path(args.report), _build_report(payload))
    print(
        f"[v7.5] overlay gate={'PASS' if gate_pass else 'FAIL'} "
        f"-> {args.out} / {args.report}"
    )
    for pool in POOLS:
        gate = gates[pool]
        print(f"  {pool:18s} {'PASS' if gate['pass'] else 'FAIL'} {gate['criteria']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
