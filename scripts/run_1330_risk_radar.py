#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v7.5 Step 3：13:30 只读风控雷达（离线快照，不写生产链路）。

输出三合一：
1. 模块一宏观总仓位建议；
2. 模块二持仓/自选股尾部排雷红区；
3. 模块三板块微观起爆雷达。

输入仅 ``data/_replay`` 的 v7 面板与 PIT 复权因子；不联网、不调用 LLM、
不写 GOT 归档 / SQLite / 通知。Gate 结果从审计 JSON 读取，仅作标注。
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
from src.got.v7_5.macro import build_macro_frame  # noqa: E402
from src.got.v7_5.sector_micro import (  # noqa: E402
    add_sector_time_features,
    aggregate_sector_micro,
    build_stock_features,
)
from src.got.v7_5.veto import add_veto_features, veto_score  # noqa: E402

DEFAULT_PANEL = "data/_replay/v7_panel.parquet"
DEFAULT_ADJ = "data/_replay/v7_5_adj_factor.parquet"
DEFAULT_OVERLAY_GATE = "data/_replay/v7_5_overlay.json"
DEFAULT_SECTOR_GATE = "data/_replay/v7_5_sector_micro.json"
DEFAULT_JSON = "data/_replay/v7_5_radar_{date}.json"
STATE_LABELS = {2: "满仓进攻", 1: "中性半仓", 0: "冰点防守", None: "无状态"}
HIGH_RISK_PERCENTILE = 0.80
CROWDED_PERCENTILE = 0.80
# 模块二/三只需 60 日回看；宏观状态机仍需全历史，故分开截断。
SECTOR_HISTORY_DAYS = 90
PANEL_COLUMNS = (
    "trade_date",
    "code",
    "name",
    "industry",
    "eligible",
    "is_st",
    "masked",
    "limit_pct",
    "prev_close",
    "close_1330",
    "morning_volume",
    "morning_amount",
    "float_shares",
    "turnover_1330",
    "vol_20d",
    "vol_surge_ret_15d",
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
    if isinstance(value, Mapping):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_clean(item) for item in value]
    return str(value)


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(_clean(payload), ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _load_gate(path: str | Path, key: str) -> bool | None:
    file = Path(path)
    if not file.exists():
        return None
    try:
        payload = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    value = payload.get(key)
    if isinstance(value, Mapping):
        value = value.get("pass")
    return bool(value) if isinstance(value, bool) else None


def _parse_symbols(text: str | None, file: str | None) -> list[str]:
    raw: list[str] = []
    if text:
        raw.extend(part for part in text.replace("，", ",").split(",") if part.strip())
    if file:
        content = Path(file).read_text(encoding="utf-8").strip()
        if content.startswith("["):
            payload = json.loads(content)
            if isinstance(payload, list):
                raw.extend(str(item) for item in payload)
        else:
            raw.extend(content.splitlines())
    out: list[str] = []
    for item in raw:
        core = str(item).strip().split(".")[0]
        if core and core not in out:
            out.append(core)
    return out


def _macro_block(macro: pd.DataFrame, day: str) -> dict[str, Any]:
    row = macro.loc[macro["trade_date"] == day]
    if row.empty:
        return {"trade_date": day, "state": None, "target_weight": None}
    item = row.iloc[-1]
    state = item["state"]
    state = int(state) if pd.notna(state) else None
    return {
        "trade_date": day,
        "macro_score_1330": _finite(item.get("macro_score_1330")),
        "state": state,
        "state_label": STATE_LABELS.get(state, "未知"),
        "target_weight": _finite(item.get("target_weight")),
        "panic": bool(item.get("panic")) if pd.notna(item.get("panic")) else False,
        "breadth_ma20_1330": _finite(item.get("breadth_ma20_1330")),
        "breadth_ma60_1330": _finite(item.get("breadth_ma60_1330")),
        "lu_strength_1330": _finite(item.get("lu_strength_1330")),
        "prev_lu_prem_1330": _finite(item.get("prev_lu_prem_1330")),
        "mkt_amt_pct60_1330": _finite(item.get("mkt_amt_pct60_1330")),
        "mkt_vol20_med": _finite(item.get("mkt_vol20_med")),
        "limit_down_ratio": _finite(item.get("limit_down_ratio")),
    }


def _holdings_block(
    stock: pd.DataFrame,
    day: str,
    symbols: Sequence[str],
    *,
    top_n: int = 5,
) -> dict[str, Any]:
    block = stock.loc[stock["trade_date"] == day].copy()
    valid = block.loc[block["_valid"]].copy()
    if valid.empty:
        return {"trade_date": day, "items": [], "universe": 0}
    scores = veto_score(valid)
    valid["veto_score"] = scores
    valid["veto_percentile"] = scores.rank(method="average", pct=True)
    for column in ("vol_20d", "abn_turn_5_60", "negative_surge_ret_15d"):
        valid[f"_rank_{column}"] = valid[column].rank(method="average", pct=True)
    if not symbols:
        picks = valid.dropna(subset=["veto_score"]).nlargest(top_n, "veto_score")
    else:
        picks = valid.loc[valid["code"].isin([str(item) for item in symbols])]
    items: list[dict[str, Any]] = []
    for _, row in picks.iterrows():
        triggers: list[str] = []
        details: dict[str, Any] = {}
        for column, label in (
            ("vol_20d", "高波动"),
            ("abn_turn_5_60", "异常换手"),
            ("negative_surge_ret_15d", "30m放量派发"),
        ):
            rank = _finite(row.get(f"_rank_{column}"))
            details[column] = {
                "value": _finite(row.get(column)),
                "rank": rank,
            }
            if rank is not None and rank >= HIGH_RISK_PERCENTILE:
                triggers.append(label)
        percentile = _finite(row.get("veto_percentile"))
        items.append(
            {
                "code": str(row.get("code")),
                "name": str(row.get("name") or ""),
                "industry": str(row.get("industry") or ""),
                "veto_score": _finite(row.get("veto_score")),
                "veto_percentile": percentile,
                "high_risk": bool(
                    percentile is not None and percentile >= HIGH_RISK_PERCENTILE
                ),
                "triggers": triggers,
                "details": details,
            }
        )
    items.sort(
        key=lambda item: (
            not item["high_risk"],
            -(item["veto_percentile"] or 0.0),
            item["code"],
        )
    )
    return {"trade_date": day, "items": items, "universe": int(len(valid))}


def _leaders(stock: pd.DataFrame, day: str, industry: str) -> list[dict[str, Any]]:
    block = stock.loc[
        (stock["trade_date"] == day)
        & (stock["industry"] == industry)
        & (stock["_valid"])
    ]
    if block.empty:
        return []
    top_ret = block.nlargest(2, "pct_1330")
    top_amt = block.nlargest(2, "morning_amount")
    codes = list(dict.fromkeys(list(top_ret["code"]) + list(top_amt["code"])))
    out: list[dict[str, Any]] = []
    for code in codes[:4]:
        row = block.loc[block["code"] == code].iloc[0]
        out.append(
            {
                "code": str(code),
                "name": str(row.get("name") or ""),
                "pct_1330": _finite(row.get("pct_1330")),
                "morning_amount": _finite(row.get("morning_amount")),
            }
        )
    return out


def _sector_block(
    stock: pd.DataFrame,
    sector: pd.DataFrame,
    day: str,
    top_n: int,
) -> dict[str, Any]:
    block = sector.loc[sector["trade_date"] == day].copy()
    if block.empty:
        return {"trade_date": day, "top": [], "top_pioneer": [], "top_turn": []}
    block["crowded_rank"] = pd.to_numeric(
        block["crowded_penalty"], errors="coerce"
    ).rank(method="average", pct=True)
    ranked = block.dropna(subset=["t3_score"]).nlargest(top_n, "t3_score")
    records: list[dict[str, Any]] = []
    for _, row in ranked.iterrows():
        crowded_rank = _finite(row.get("crowded_rank"))
        records.append(
            {
                "industry": str(row.get("industry")),
                "t3_score": _finite(row.get("t3_score")),
                "pioneer_density": _finite(row.get("pioneer_density")),
                "pioneer_z20": _finite(row.get("pioneer_z20")),
                "leader_top2_excess": _finite(row.get("leader_top2_excess")),
                "sector_turn_surprise": _finite(row.get("sector_turn_surprise")),
                "sector_vwap_breadth": _finite(row.get("sector_vwap_breadth")),
                "crowded_penalty": _finite(row.get("crowded_penalty")),
                "crowded_rank": crowded_rank,
                "crowded_high": bool(
                    crowded_rank is not None and crowded_rank >= CROWDED_PERCENTILE
                ),
                "leaders": _leaders(stock, day, str(row.get("industry"))),
            }
        )
    pioneer = block.dropna(subset=["pioneer_z20"]).nlargest(top_n, "pioneer_z20")
    turn = block.dropna(subset=["sector_turn_surprise"]).nlargest(
        top_n, "sector_turn_surprise"
    )
    return {
        "trade_date": day,
        "top": records,
        "top_pioneer": [str(item) for item in pioneer["industry"]],
        "top_turn": [str(item) for item in turn["industry"]],
    }


def _fmt(value: Any, digits: int = 3) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number:.{digits}f}"


def _pct(value: Any, digits: int = 2) -> str:
    number = _finite(value)
    return "—" if number is None else f"{number * 100:.{digits}f}%"


def _render(payload: Mapping[str, Any]) -> str:
    macro = payload["macro"]
    lines = [
        "=" * 72,
        f"GOT v7.5 13:30 风控雷达  {payload['trade_date']}",
        f"Gate M1+M2: {payload['gates']['m1_m2']}   Gate M3: {payload['gates']['m3']}",
        "=" * 72,
        "",
        "【模块一】宏观总仓位",
        f"  状态：{macro.get('state_label')}（W={_fmt(macro.get('target_weight'), 2)}）"
        f"  macro_score={_fmt(macro.get('macro_score_1330'))}  "
        f"恐慌熔断={'是' if macro.get('panic') else '否'}",
        f"  breadth_ma20={_pct(macro.get('breadth_ma20_1330'))}  "
        f"breadth_ma60={_pct(macro.get('breadth_ma60_1330'))}  "
        f"lu_strength={_fmt(macro.get('lu_strength_1330'))}",
        f"  昨日涨停溢价={_pct(macro.get('prev_lu_prem_1330'))}  "
        f"量能分位={_fmt(macro.get('mkt_amt_pct60_1330'))}  "
        f"vol20中位={_fmt(macro.get('mkt_vol20_med'), 4)}  "
        f"跌停占比={_pct(macro.get('limit_down_ratio'))}",
        "",
        "【模块二】持仓 / 自选排雷",
    ]
    holdings = payload["holdings"]["items"]
    if not holdings:
        lines.append("  （未提供 symbols，且当日无可评分股票）")
    for item in holdings:
        flag = "高风险红区" if item["high_risk"] else "正常"
        triggers = "、".join(item["triggers"]) or "—"
        lines.append(
            f"  {item['code']} {item['name'] or '':8s} {item['industry']:8s} "
            f"veto={_fmt(item['veto_score'])} pct={_pct(item['veto_percentile'], 1)} "
            f"[{flag}] 触发：{triggers}"
        )
    lines += ["", "【模块三】板块微观起爆雷达"]
    for item in payload["sectors"]["top"]:
        crowded = "过热" if item["crowded_high"] else "未过热"
        leaders = "、".join(
            f"{leader['code']} {leader['name']}({_pct(leader['pct_1330'])})"
            for leader in item["leaders"]
        )
        lines.append(
            f"  {item['industry']:10s} t3={_fmt(item['t3_score'], 2)} "
            f"pioneer_z={_fmt(item['pioneer_z20'], 2)} "
            f"turn_surprise={_fmt(item['sector_turn_surprise'], 2)} "
            f"vwap_breadth={_pct(item['sector_vwap_breadth'])} [{crowded}]"
        )
        if leaders:
            lines.append(f"      先锋：{leaders}")
    if payload["sectors"]["top_pioneer"]:
        lines.append(
            "  pioneer_z20 Top："
            + "、".join(payload["sectors"]["top_pioneer"])
        )
    if payload["sectors"]["top_turn"]:
        lines.append(
            "  turn_surprise Top："
            + "、".join(payload["sectors"]["top_turn"])
        )
    lines += [
        "",
        "口径：离线 13:30 快照；Gate 为审计产物标注，FAIL 模块不得用于实盘建议。",
        "=" * 72,
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="GOT v7.5 13:30 read-only risk radar (offline)."
    )
    parser.add_argument("--panel", default=DEFAULT_PANEL)
    parser.add_argument("--adj", default=DEFAULT_ADJ)
    parser.add_argument("--date", default=None, help="YYYY-MM-DD；默认面板最新日")
    parser.add_argument("--symbols", default=None, help="逗号分隔持仓/自选代码")
    parser.add_argument("--symbols-file", default=None)
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--json", default=None, help="JSON 输出路径")
    parser.add_argument("--overlay-gate", default=DEFAULT_OVERLAY_GATE)
    parser.add_argument("--sector-gate", default=DEFAULT_SECTOR_GATE)
    args = parser.parse_args(argv)

    panel = load_panel(args.panel, columns=PANEL_COLUMNS)
    if panel.empty:
        raise SystemExit("panel is empty")
    dates = sorted(panel["trade_date"].unique())
    target = str(args.date)[:10] if args.date else str(dates[-1])
    available = [day for day in dates if day <= target]
    if not available:
        raise SystemExit(f"no trading day <= {target}")
    day = str(available[-1])
    if day != target:
        print(f"[v7.5] {target} 无快照，回退到 {day}", file=sys.stderr)
    panel = panel.loc[panel["trade_date"] <= day].copy()
    macro = build_macro_frame(panel)

    history = (
        available[-SECTOR_HISTORY_DAYS:]
        if len(available) > SECTOR_HISTORY_DAYS
        else available
    )
    recent = panel.loc[panel["trade_date"] >= str(history[0])].copy()
    recent = attach_adj_factor(recent, load_adj_factor(args.adj))
    recent = add_veto_features(recent)
    stock = build_stock_features(recent)
    sector = aggregate_sector_micro(stock)
    sector = add_sector_time_features(sector)
    sector["trade_date"] = sector["trade_date"].astype(str).str.slice(0, 10)

    symbols = _parse_symbols(args.symbols, args.symbols_file)
    payload = {
        "trade_date": day,
        "gates": {
            "m1_m2": _gate_text(_load_gate(args.overlay_gate, "gate_m1_m2")),
            "m3": _gate_text(_load_gate(args.sector_gate, "gate_m3")),
        },
        "macro": _macro_block(macro, day),
        "holdings": _holdings_block(stock, day, symbols, top_n=min(args.top, 20)),
        "sectors": _sector_block(stock, sector, day, max(1, args.top)),
        "meta": {
            "panel": str(args.panel),
            "adj": str(args.adj),
            "symbols": symbols,
            "note": "offline/read-only; no production writes, no LLM, no network",
        },
    }
    out = Path(args.json) if args.json else Path(DEFAULT_JSON.format(date=day))
    _atomic_write_json(out, payload)
    print(_render(payload))
    print(f"[v7.5] JSON -> {out}")
    return 0


def _gate_text(value: bool | None) -> str:
    if value is True:
        return "PASS"
    if value is False:
        return "FAIL"
    return "UNKNOWN"


if __name__ == "__main__":
    raise SystemExit(main())
