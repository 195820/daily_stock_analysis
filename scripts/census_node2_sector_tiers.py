#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Stage 0：Node 2 板块三分类零标签普查（v5-defensive，2026-12-06）。

只做**无标签分布盘点**，不计算任何前向收益、不做阈值网格搜索：

- 用 `src/got/node2/defensive_supply.py` 的冻结口径，对过去 N 个交易日逐日输出
  `veto_shell / dormant / active_core` 家数、`distribution_risk >= 0.35` 板块数；
- 统计 P10/P50/P90 与 `veto_shell` / `dormant` 高频板块名单；
- 顺带核对 `data/got_daily/` 归档：`sector.json` 特征数、`capital.json` 是否含
  `evidence.sector_flow.sector_flow_metrics`（Stage 1 根因定位）。

用法：
    python scripts/census_node2_sector_tiers.py --days 60
    python scripts/census_node2_sector_tiers.py --start 2026-08-01 --end 2026-11-09
    python scripts/census_node2_sector_tiers.py --json data/_replay/node2_sector_tier_census.json

纪律：零 LLM、零网络、只读；`--start/--end` 只影响统计窗口，不参与任何收益寻优。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_PANEL = ROOT / "data" / "_replay" / "v7_panel.parquet"
DEFAULT_CONSTITUENTS = ROOT / "data" / "_replay" / "tdx_board_constituents.json"
DEFAULT_ARCHIVES = ROOT / "data" / "got_daily"
DEFAULT_JSON = ROOT / "data" / "_replay" / "node2_sector_tier_census.json"
DEFAULT_TDXHY = ROOT / "data" / "_replay" / "_v5_tdx_parts" / "tdxhy.cfg"
DEFAULT_DEBIAS_JSON = ROOT / "data" / "_replay" / "node2_sector_debias_census_v2.json"
_NON_LEAF_KEYS = frozenset({"T00", "T0703", "T0805"})
# 15 core sentinels frozen before the 2026-12-07 run; names are exact TDX names.
SENTINEL_INDUSTRY: dict[str, str] = {
    "880491": "半导体",
    "880490": "通信设备",
    "880493": "软件服务",
    "880391": "汽车整车",
    "880446": "电气设备",
    "880430": "航空",
    "880398": "医疗保健",
    "880472": "证券",
    "880471": "银行",
    "880302": "煤炭开采",
    "880325": "铜",
    "880336": "化工原料",
    "880381": "白酒",
}
SENTINEL_CONCEPT: dict[str, str] = {
    "880966": "消费电子概念",
    "880948": "人工智能",
    "880588": "MLCC概念",
    "880672": "存储芯片",
    "880670": "光通信",
    "880528": "军工信息化",
    "880557": "生物疫苗",
    "880960": "仿制药",
    "880973": "医美概念",
}

# Con-A2 protections: relative eff_amt cuts must not override a concept that
# has independent liquidity/quality. Both predicates are deliberately simple
# and k-free; a concept is kept when either one holds.
CON_A2_HIGH_PURITY_RATIO = 0.45
CON_A2_HIGH_PURITY_MEDIAN_AMT = 1.0e8
CON_A2_HIGH_PURITY_EFF_H = 3.5
CON_A2_WIDE_EFF_H = 5.0
CON_A2_WIDE_RATIO = 0.30

# 普查只需要 13:30 口径与卫生/反推所需列；缺列由 defensive_supply fail-open。
PANEL_COLUMNS = [
    "code", "name", "trade_date", "is_st", "limit_pct", "prev_close",
    "close_1330", "morning_amount", "turnover_1330", "float_shares",
    "turnover_full", "vol_20d", "vol_surge_ret_15d", "list_trading_days",
    "eligible", "masked",
]


def _panel_columns(path: Path) -> set[str]:
    try:
        import pyarrow.parquet as pq

        return set(pq.ParquetFile(path).schema.names)
    except Exception:  # noqa: BLE001 — 仅用于列裁剪，失败时退回空集
        return set()


def _load_panel(path: Path, start: Optional[str], end: Optional[str]) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"panel 不存在: {path}")
    available = _panel_columns(path)
    columns = [c for c in PANEL_COLUMNS if not available or c in available]
    frame = pd.read_parquet(path, columns=columns or None)
    frame = frame.rename(columns={"list_trading_days": "listed_days"})
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    if start:
        frame = frame.loc[frame["trade_date"] >= str(start)[:10]]
    if end:
        frame = frame.loc[frame["trade_date"] <= str(end)[:10]]
    return frame.reset_index(drop=True)


def _quantiles(values: list[float]) -> dict[str, float]:
    if not values:
        return {"p10": 0.0, "p50": 0.0, "p90": 0.0, "min": 0.0, "max": 0.0, "mean": 0.0}
    arr = np.asarray(values, dtype=float)
    return {
        "p10": round(float(np.percentile(arr, 10)), 2),
        "p50": round(float(np.percentile(arr, 50)), 2),
        "p90": round(float(np.percentile(arr, 90)), 2),
        "min": round(float(arr.min()), 2),
        "max": round(float(arr.max()), 2),
        "mean": round(float(arr.mean()), 2),
    }


def _archive_audit(archives: Path, start: Optional[str], end: Optional[str]) -> dict:
    rows: list[dict] = []
    if not archives.exists():
        return {"available": False, "reason": "archive root missing", "days": rows}
    for day_dir in sorted(archives.iterdir()):
        if not day_dir.is_dir() or not day_dir.name.isdigit():
            continue
        iso = f"{day_dir.name[:4]}-{day_dir.name[4:6]}-{day_dir.name[6:8]}"
        if start and iso < str(start)[:10]:
            continue
        if end and iso > str(end)[:10]:
            continue
        sector_path = day_dir / "sector.json"
        capital_path = day_dir / "capital.json"
        row: dict[str, Any] = {"date": iso, "archive": day_dir.name}
        if sector_path.exists():
            try:
                sector = json.loads(sector_path.read_text(encoding="utf-8"))
                if "features" in sector:
                    row["features"] = len(sector.get("features") or [])
                    row["universe"] = len(sector.get("candidate_universe") or [])
                    row["sector_schema"] = sector.get("schema_version")
                else:
                    # v1 归档：无 features，按硬桶计数（只读投影，不参与收益）。
                    buckets = {
                        key: len(sector.get(key) or [])
                        for key in ("active_mainline", "ambush", "cooling_down", "defensive", "watch")
                    }
                    row["v1_buckets"] = buckets
                    row["features"] = sum(buckets.values())
                    row["universe"] = row["features"]
                    row["sector_schema"] = "v1"
            except (OSError, json.JSONDecodeError):
                row["sector_error"] = True
        if capital_path.exists():
            try:
                capital = json.loads(capital_path.read_text(encoding="utf-8"))
                sf = ((capital.get("evidence") or {}).get("sector_flow") or {})
                row["has_sector_flow"] = bool(sf)
                row["has_sector_flow_metrics"] = "sector_flow_metrics" in sf
                row["has_market_flow"] = "market_flow" in sf
                row["sector_flow_keys"] = sorted(sf.keys())
            except (OSError, json.JSONDecodeError):
                row["capital_error"] = True
        if row.get("features") is not None or row.get("has_sector_flow") is not None:
            rows.append(row)
    metrics_present = sum(1 for row in rows if row.get("has_sector_flow_metrics"))
    return {
        "available": bool(rows),
        "days": rows,
        "n_archives": len(rows),
        "features_min": min((r.get("features", 0) for r in rows), default=0),
        "features_max": max((r.get("features", 0) for r in rows), default=0),
        "universe_min": min((r.get("universe", 0) for r in rows), default=0),
        "universe_max": max((r.get("universe", 0) for r in rows), default=0),
        "sector_flow_metrics_present_days": metrics_present,
        "sector_flow_metrics_missing_days": len(rows) - metrics_present,
        "root_cause_hint": (
            "全部归档日缺 sector_flow_metrics：当前源码 _score_sector_flow 已返回该键"
            "（commit 62f9105，2026-11-25）；先确认归档是否早于该提交，再以一次新生产运行/回放"
            "验证 capital.json 是否落盘；不要用历史 OOS 收益反推参数。"
            if rows and metrics_present == 0
            else "至少部分归档含 sector_flow_metrics；按存在日逐项核对 zscore_20d/streak_days。"
            if metrics_present
            else "无可用归档，无法判断。"
        ),
    }


def _board_frequency(
    daily_boards: dict[str, dict[str, dict]],
    *,
    top_n: int = 20,
) -> dict[str, list[dict]]:
    counts: dict[str, dict[str, int]] = {}
    days = len(daily_boards)
    for sectors in daily_boards.values():
        for code, row in sectors.items():
            tier = str(row.get("tier") or "unknown")
            slot = counts.setdefault(code, {"veto_shell": 0, "dormant": 0, "active_core": 0})
            if tier in slot:
                slot[tier] += 1
            counts[code].setdefault("name", row.get("name", code))  # type: ignore[arg-type]
    out: dict[str, list[dict]] = {"veto_shell": [], "dormant": [], "active_core": []}
    for code, slot in counts.items():
        name = str(slot.get("name", code))
        for tier in out:
            n = int(slot.get(tier, 0))
            if n:
                out[tier].append({
                    "code": code,
                    "name": name,
                    "days": n,
                    "share": round(n / max(days, 1), 3),
                })
    for tier, rows in out.items():
        rows.sort(key=lambda r: (-r["days"], r["code"]))
        out[tier] = rows[:top_n]
    return out


def run_census(
    *,
    panel_path: Path = DEFAULT_PANEL,
    constituents_path: Path = DEFAULT_CONSTITUENTS,
    archives_path: Path = DEFAULT_ARCHIVES,
    days: int = 60,
    start: Optional[str] = None,
    end: Optional[str] = None,
) -> dict:
    from src.got.node2.defensive_supply import (
        build_board_turnover_share_history,
        build_macro_context_readonly,
        build_sector_supply_table,
        build_stock_hygiene,
        load_board_members,
        prepare_panel,
    )

    panel = _load_panel(panel_path, start, end)
    if panel.empty:
        raise SystemExit("panel 在指定窗口内为空")
    prepared = prepare_panel(panel, history_days=120)
    members = load_board_members(constituents_path)
    if not members:
        raise SystemExit(f"成分表为空: {constituents_path}")
    board_history = build_board_turnover_share_history(prepared, members)

    all_dates = sorted(prepared["trade_date"].unique())
    if start:
        all_dates = [d for d in all_dates if d >= str(start)[:10]]
    if end:
        all_dates = [d for d in all_dates if d <= str(end)[:10]]
    if days and days > 0:
        all_dates = all_dates[-int(days):]
    if not all_dates:
        raise SystemExit("窗口内无交易日")

    daily_counts: list[dict] = []
    daily_boards: dict[str, dict[str, dict]] = {}
    for iso in all_dates:
        hygiene = build_stock_hygiene(prepared, as_of=iso)
        sectors = build_sector_supply_table(
            hygiene,
            members,
            as_of=iso,
            board_flow_history=board_history,
        )
        macro = build_macro_context_readonly(prepared, as_of=iso)
        daily_boards[iso] = sectors
        counts = {"date": iso, "veto_shell": 0, "dormant": 0, "active_core": 0,
                  "distribution_risk_ge_35": 0, "crowded_divergence": 0,
                  "capital_missing": 0, "ice_point": bool(macro.get("ice_point"))}
        for row in sectors.values():
            tier = str(row.get("tier") or "")
            if tier in counts:
                counts[tier] += 1
            if float(row.get("distribution_risk") or 0.0) >= 0.35:
                counts["distribution_risk_ge_35"] += 1
            if bool(row.get("crowded_divergence")):
                counts["crowded_divergence"] += 1
            if bool(row.get("capital_missing")):
                counts["capital_missing"] += 1
        daily_counts.append(counts)

    panel_quality = {}
    for column in (
        "close_1330", "prev_close", "morning_amount", "turnover_1330",
        "float_shares", "vol_20d", "vol_surge_ret_15d", "listed_days",
    ):
        if column in prepared.columns:
            panel_quality[column] = round(float(prepared[column].notna().mean() * 100), 2)
    summary = {
        "window": {"start": all_dates[0], "end": all_dates[-1], "days": len(all_dates)},
        "panel": {
            "path": str(panel_path),
            "constituents": str(constituents_path),
            "rows": int(len(prepared)),
            "boards": len(members),
            "history_basis": "静态 TDX 成分快照（2026-12-02），非逐日 PIT；仅用于无标签容量盘点",
            "quality_nonnull_pct": panel_quality,
        },
        "flow_metrics": {
            "provided": False,
            "note": "普查不传 Node 3 sector_flow_metrics；capital_missing=True 是预期口径，"
                    "不代表价格/成交量技术数据缺失。",
        },
        "daily_counts": daily_counts,
        "distributions": {
            key: _quantiles([float(row[key]) for row in daily_counts])
            for key in (
                "veto_shell", "dormant", "active_core",
                "distribution_risk_ge_35", "crowded_divergence",
                "capital_missing",
            )
        },
        "board_frequency": _board_frequency(daily_boards),
        "archive_audit": _archive_audit(archives_path, all_dates[0], all_dates[-1]),
        "guardrails": {
            "zero_labels": True,
            "no_forward_returns": True,
            "no_oos_threshold_search": True,
            "note": "只统计工程容量/分布；若需调阈值，必须另立预注册并用 fresh window。",
        },
    }
    return summary


# ---------------------------------------------------------------------------
# v2.1 debias audit (read-only)
# ---------------------------------------------------------------------------


def _load_members_raw(path: Path) -> dict[str, dict]:
    """Load TDX members while retaining ``join`` metadata for leaf folding."""
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    boards = payload.get("boards") if isinstance(payload, dict) else None
    if not isinstance(boards, dict):
        return {}
    out: dict[str, dict] = {}
    for code, row in boards.items():
        if not isinstance(row, dict):
            continue
        out[str(code)] = {
            "name": str(row.get("name") or code),
            "type": str(row.get("type") or ""),
            "codes": [str(item) for item in (row.get("codes") or [])],
            "join": row.get("join") or {},
            "sources": row.get("sources") or [],
        }
    return out


def _load_leaf_codes(path: Path) -> tuple[set[str], dict[str, int]]:
    """Return non-empty TDX industry codes and row-count metadata."""
    codes: set[str] = set()
    rows: dict[str, int] = {}
    empty_rows = 0
    if not path.exists():
        return codes, {"rows": 0, "empty_rows": 0}
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        parts = line.split("|")
        if len(parts) < 3:
            continue
        code = parts[2].strip()
        if not code:
            empty_rows += 1
            continue
        codes.add(code)
        rows[code] = rows.get(code, 0) + 1
    return codes, {"rows": sum(rows.values()) + empty_rows, "empty_rows": empty_rows, "by_code": rows}


def split_universe(
    members: dict[str, dict],
    leaf_codes: set[str],
) -> dict[str, object]:
    """Split 339 boards into leaf industry / raw hierarchy / concept / meta."""
    leaf: dict[str, dict] = {}
    raw: dict[str, dict] = {}
    concept: dict[str, dict] = {}
    excluded: dict[str, dict] = {}
    used_keys: set[str] = set()
    for code, payload in members.items():
        board_type = str(payload.get("type") or "")
        key = str((payload.get("join") or {}).get("key") or "")
        if board_type == "industry_t":
            if key:
                used_keys.add(key)
            if key in leaf_codes and key not in _NON_LEAF_KEYS:
                leaf[code] = payload
            else:
                raw[code] = payload
        elif board_type == "concept":
            concept[code] = payload
        elif board_type in {"style", "industry_x"}:
            excluded[code] = payload
    unmapped_codes = sorted(leaf_codes - used_keys)
    return {
        "leaf_industry": leaf,
        "raw_hierarchy": raw,
        "concept_universe": concept,
        "excluded_meta": excluded,
        "unmapped_codes": unmapped_codes,
        "partition": {
            "leaf_industry": len(leaf),
            "raw_hierarchy": len(raw),
            "concept_universe": len(concept),
            "excluded_meta": len(excluded),
            "total": len(members),
        },
    }


def concept_k_map(members: dict[str, dict], concept_codes: Iterable[str]) -> dict[str, int]:
    """Count the number of concept boards containing each stock."""
    k: dict[str, int] = {}
    for board_code in concept_codes:
        payload = members.get(board_code) or {}
        for stock_code in set(payload.get("codes") or []):
            k[str(stock_code)] = k.get(str(stock_code), 0) + 1
    return k


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def _stock_map(hygiene: pd.DataFrame) -> dict[str, dict]:
    return {
        str(row.get("code")): row
        for row in hygiene.to_dict("records")
        if str(row.get("code") or "").strip()
    }


def board_metrics(
    board_code: str,
    members: dict[str, dict],
    stocks: Mapping[str, Mapping[str, Any]],
    *,
    k_map: Optional[Mapping[str, int]] = None,
) -> dict[str, Any]:
    """Deterministic board metrics used by the four diagnostic arms."""
    payload = members.get(board_code) or {}
    codes = [str(code) for code in (payload.get("codes") or [])]
    records = [stocks[code] for code in codes if code in stocks]
    tradable = [
        record
        for record in records
        if not bool(record.get("is_st")) and not bool(record.get("is_suspended"))
    ]
    healthy = [record for record in records if bool(record.get("is_healthy_tradeable"))]
    amounts = [
        (amount, str(record.get("code")))
        for record in tradable
        for amount in [_finite(record.get("avg_amt_20d"))]
        if amount is not None
    ]
    amounts.sort(key=lambda item: (-item[0], item[1]))
    total_amt = float(sum(amount for amount, _ in amounts))
    top3_amt = float(sum(amount for amount, _ in amounts[:3]))
    top3_share = top3_amt / total_amt if total_amt > 0.0 else 0.0
    healthy_codes = {str(record.get("code")) for record in healthy}
    ex_top3_healthy = sum(
        1 for _, code in amounts[3:] if code in healthy_codes
    ) if len(amounts) > 3 else 0
    med = float(np.median([amount for amount, _ in amounts])) if amounts else None
    tradable_count = len(tradable)
    healthy_count = len(healthy)
    n_members = len(codes)
    denominator_k = 1
    if k_map is not None:
        # Concept membership multiplicity is only defined for concept boards.
        denominator_k = 1
    eff_healthy = 0.0
    eff_amt = 0.0
    for record in records:
        code = str(record.get("code"))
        k = int(k_map.get(code, 1)) if k_map is not None else 1
        k = max(k, 1)
        if bool(record.get("is_healthy_tradeable")):
            eff_healthy += 1.0 / k
        amount = _finite(record.get("avg_amt_20d"))
        if amount is not None:
            eff_amt += amount / k
    valid_close = 0
    for record in records:
        close = _finite(record.get("close"))
        float_mv = _finite(record.get("float_mv"))
        if (close is not None and close > 0.0) or (float_mv is not None and float_mv > 0.0):
            valid_close += 1
    ratio_tradable = healthy_count / tradable_count if tradable_count else 0.0
    ratio_all = healthy_count / n_members if n_members else 0.0
    return {
        "code": board_code,
        "name": str(payload.get("name") or board_code),
        "type": str(payload.get("type") or ""),
        "n_members": n_members,
        "present_count": len(records),
        "valid_close_count": valid_close,
        "tradable_constituent_count": tradable_count,
        "healthy_tradeable_count": healthy_count,
        "healthy_ratio_tradable": round(ratio_tradable, 6),
        "healthy_ratio": round(ratio_tradable, 6),
        "healthy_ratio_all": round(ratio_all, 6),
        "median_morning_amt_20d": None if med is None else round(med, 2),
        "top3_amt_share": round(top3_share, 6),
        "ex_top3_healthy_count": int(ex_top3_healthy),
        "total_morning_amt_20d": round(total_amt, 2),
        "eff_healthy_count": round(eff_healthy, 6),
        "eff_morning_amt_20d": round(eff_amt, 2),
    }


def pair_metrics(
    codes_a: Iterable[str],
    codes_b: Iterable[str],
    stocks: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Set and amount overlap for two boards; empty sets return null metrics."""
    set_a = {
        str(code) for code in codes_a
        if str(code) in stocks
        and not bool(stocks[str(code)].get("is_st"))
        and not bool(stocks[str(code)].get("is_suspended"))
    }
    set_b = {
        str(code) for code in codes_b
        if str(code) in stocks
        and not bool(stocks[str(code)].get("is_st"))
        and not bool(stocks[str(code)].get("is_suspended"))
    }
    inter = set_a & set_b
    union = set_a | set_b
    overlap = len(inter) / min(len(set_a), len(set_b)) if set_a and set_b else None
    jaccard = len(inter) / len(union) if union else None
    amt_a = sum(_finite(stocks[code].get("avg_amt_20d")) or 0.0 for code in set_a)
    amt_inter = sum(_finite(stocks[code].get("avg_amt_20d")) or 0.0 for code in inter)
    return {
        "n_a": len(set_a),
        "n_b": len(set_b),
        "n_intersection": len(inter),
        "overlap": None if overlap is None else round(overlap, 6),
        "jaccard": None if jaccard is None else round(jaccard, 6),
        "amt_overlap_a_to_b": (
            None if amt_a <= 0.0 else round(amt_inter / amt_a, 6)
        ),
    }


def classify_pair(metrics: Mapping[str, Any]) -> str:
    overlap = metrics.get("overlap")
    jaccard = metrics.get("jaccard")
    n_inter = int(metrics.get("n_intersection") or 0)
    if n_inter == 0:
        return "disjoint"
    if overlap is not None and jaccard is not None and overlap >= 0.95 and jaccard < 0.70:
        return "parent"
    if jaccard is not None and jaccard >= 0.70:
        return "synonym"
    if overlap is not None and jaccard is not None and 0.0 < overlap < 0.95 and jaccard < 0.70:
        return "cross"
    return "other"


def _tier_counts(tiers: Mapping[str, str]) -> dict[str, int]:
    counts = {"veto_shell": 0, "dormant": 0, "active_core": 0}
    for tier in tiers.values():
        if tier in counts:
            counts[tier] += 1
    return counts


def _arm_summary(values: list[int]) -> dict[str, float]:
    if not values:
        return {"p10": 0.0, "p50": 0.0, "p90": 0.0, "mean": 0.0}
    arr = np.asarray(values, dtype=float)
    return {
        "p10": round(float(np.percentile(arr, 10)), 2),
        "p50": round(float(np.percentile(arr, 50)), 2),
        "p90": round(float(np.percentile(arr, 90)), 2),
        "mean": round(float(arr.mean()), 2),
    }


def classify_ind_day(
    sectors: Mapping[str, dict],
    members: dict[str, dict],
    stocks: Mapping[str, Mapping[str, Any]],
    leaf_codes: Iterable[str],
) -> dict[str, Any]:
    leaf = [code for code in leaf_codes if code in sectors]
    tiers0 = {code: str(sectors[code].get("tier") or "") for code in leaf}
    metrics = {
        code: board_metrics(code, members, stocks)
        for code in leaf
    }
    non_shell = [code for code in leaf if tiers0[code] != "veto_shell"]
    amounts = [metrics[code]["total_morning_amt_20d"] for code in non_shell]
    threshold = float(np.quantile(amounts, 0.30)) if amounts else None
    tiers1: dict[str, str] = {}
    for code in leaf:
        if tiers0[code] == "veto_shell":
            tiers1[code] = "veto_shell"
        elif threshold is not None and metrics[code]["total_morning_amt_20d"] <= threshold:
            tiers1[code] = "dormant"
        else:
            tiers1[code] = "active_core"
    tiers2 = dict(tiers1)
    for code, tier in tiers1.items():
        if tier != "active_core":
            continue
        row = metrics[code]
        if (
            row["healthy_ratio_tradable"] < 0.25
            or row["ex_top3_healthy_count"] < 2
        ):
            tiers2[code] = "dormant"
    return {
        "Ind-0": {"tiers": tiers0, "counts": _tier_counts(tiers0)},
        "Ind-1": {"tiers": tiers1, "counts": _tier_counts(tiers1)},
        "Ind-2": {
            "tiers": tiers2,
            "counts": _tier_counts(tiers2),
            "restored_dormant_count": 0,
        },
    }


def _concept_quality(row: Mapping[str, Any]) -> bool:
    return bool(
        row["healthy_ratio_tradable"] < 0.25
        or (
            row["top3_amt_share"] > 0.60
            and row["ex_top3_healthy_count"] < 3
        )
        or row["eff_healthy_count"] < 2.0
    )


def _concept_a2_protected(row: Mapping[str, Any]) -> bool:
    """Whether Con-A2 must ignore the relative eff_amt cut for this concept.

    A: high purity / single-name liquidity (protects MLCC-like names diluted
    by k). B: independent width (protects broad, temporarily cold industries).
    """
    high_purity = bool(
        row["healthy_ratio_tradable"] >= CON_A2_HIGH_PURITY_RATIO
        and row["median_morning_amt_20d"] >= CON_A2_HIGH_PURITY_MEDIAN_AMT
        and row["eff_healthy_count"] >= CON_A2_HIGH_PURITY_EFF_H
    )
    wide = bool(
        row["eff_healthy_count"] >= CON_A2_WIDE_EFF_H
        and row["healthy_ratio_tradable"] >= CON_A2_WIDE_RATIO
    )
    return high_purity or wide


def classify_con_day(
    sectors: Mapping[str, dict],
    members: dict[str, dict],
    stocks: Mapping[str, Mapping[str, Any]],
    concept_codes: Iterable[str],
    k_map: Mapping[str, int],
) -> dict[str, Any]:
    concepts = [code for code in concept_codes if code in sectors]
    tiers0 = {code: str(sectors[code].get("tier") or "") for code in concepts}
    metrics = {
        code: board_metrics(code, members, stocks, k_map=k_map)
        for code in concepts
    }
    non_shell = [code for code in concepts if tiers0[code] != "veto_shell"]
    eff_amts = [metrics[code]["eff_morning_amt_20d"] for code in non_shell]
    threshold = float(np.quantile(eff_amts, 0.40)) if eff_amts else None
    tiers_a: dict[str, str] = {}
    for code in concepts:
        if tiers0[code] == "veto_shell":
            tiers_a[code] = "veto_shell"
        elif threshold is not None and metrics[code]["eff_morning_amt_20d"] <= threshold:
            tiers_a[code] = "dormant"
        else:
            tiers_a[code] = "active_core"
    tiers_a2: dict[str, str] = {}
    for code in concepts:
        if tiers0[code] == "veto_shell":
            tiers_a2[code] = "veto_shell"
        elif tiers0[code] == "dormant":
            # Con-A2 never resurrects a Con-0 sleeper.
            tiers_a2[code] = "dormant"
        elif (
            threshold is not None
            and metrics[code]["eff_morning_amt_20d"] <= threshold
            and not _concept_a2_protected(metrics[code])
        ):
            tiers_a2[code] = "dormant"
        else:
            tiers_a2[code] = "active_core"
    tiers_b = dict(tiers0)
    for code, tier in tiers0.items():
        if tier == "active_core" and _concept_quality(metrics[code]):
            tiers_b[code] = "dormant"
    # Con-C uses the 35% independent cut, then the same quality append.
    non_shell_c = [code for code in concepts if tiers0[code] != "veto_shell"]
    eff_amts_c = [metrics[code]["eff_morning_amt_20d"] for code in non_shell_c]
    threshold_c = float(np.quantile(eff_amts_c, 0.35)) if eff_amts_c else None
    tiers_c: dict[str, str] = {}
    for code in concepts:
        if tiers0[code] == "veto_shell":
            tiers_c[code] = "veto_shell"
        elif threshold_c is not None and metrics[code]["eff_morning_amt_20d"] <= threshold_c:
            tiers_c[code] = "dormant"
        else:
            tiers_c[code] = "active_core"
    for code, tier in list(tiers_c.items()):
        if tier == "active_core" and _concept_quality(metrics[code]):
            tiers_c[code] = "dormant"
    restored_a = sum(
        1 for code in concepts
        if tiers_a[code] == "active_core" and tiers0[code] == "dormant"
    )
    restored_a2 = sum(
        1 for code in concepts
        if tiers_a2[code] == "active_core" and tiers0[code] == "dormant"
    )
    restored_c = sum(
        1 for code in concepts
        if tiers_c[code] == "active_core" and tiers0[code] == "dormant"
    )
    return {
        "Con-0": {"tiers": tiers0, "counts": _tier_counts(tiers0)},
        "Con-A": {
            "tiers": tiers_a,
            "counts": _tier_counts(tiers_a),
            "restored_dormant_count": restored_a,
        },
        "Con-A2": {
            "tiers": tiers_a2,
            "counts": _tier_counts(tiers_a2),
            "restored_dormant_count": restored_a2,
        },
        "Con-B": {
            "tiers": tiers_b,
            "counts": _tier_counts(tiers_b),
            "restored_dormant_count": 0,
        },
        "Con-C": {
            "tiers": tiers_c,
            "counts": _tier_counts(tiers_c),
            "restored_dormant_count": restored_c,
        },
        "metrics": metrics,
    }


def _sector_snapshot(
    prepared: pd.DataFrame,
    members: dict[str, dict],
    board_history: dict,
    as_of: str,
    *,
    lookback_days: int = 60,
) -> tuple[dict[str, dict], dict[str, dict]]:
    from src.got.node2.defensive_supply import (
        build_sector_supply_table,
        build_stock_hygiene,
    )

    # build_stock_hygiene re-prepares its input; give it only the required
    # 60-day lookback instead of the full 180-day audit panel.
    dates = sorted(str(day) for day in prepared["trade_date"].unique())
    if as_of in dates:
        end_index = dates.index(as_of)
        keep = set(dates[max(0, end_index - lookback_days + 1): end_index + 1])
        panel_for_asof = prepared.loc[prepared["trade_date"].isin(keep)]
    else:
        panel_for_asof = prepared
    hygiene = build_stock_hygiene(panel_for_asof, as_of=as_of)
    sectors = build_sector_supply_table(
        hygiene,
        members,
        as_of=as_of,
        board_flow_history=board_history,
    )
    return sectors, _stock_map(hygiene)


def _downloaded_top25(
    members: dict[str, dict],
    metrics: Mapping[str, Mapping[str, Any]],
    base_tiers: Mapping[str, str],
    arm_tiers: Mapping[str, str],
    *,
    limit: Optional[int] = 25,
) -> list[dict[str, Any]]:
    rows = []
    for code, row in metrics.items():
        if base_tiers.get(code) == "active_core" and arm_tiers.get(code) == "dormant":
            rows.append(
                {
                    "code": code,
                    "name": row["name"],
                    "n_members": row["n_members"],
                    "tradable_constituent_count": row["tradable_constituent_count"],
                    "valid_close_count": row["valid_close_count"],
                    "healthy_ratio_tradable": row["healthy_ratio_tradable"],
                    "healthy_ratio": row["healthy_ratio"],
                    "healthy_ratio_all": row["healthy_ratio_all"],
                    "eff_healthy_count": row["eff_healthy_count"],
                    "median_morning_amt_20d": row["median_morning_amt_20d"],
                    "top3_amt_share": row["top3_amt_share"],
                    "ex_top3_healthy_count": row["ex_top3_healthy_count"],
                }
            )
    rows.sort(key=lambda row: (row["eff_healthy_count"], row["code"]))
    return rows if limit is None else rows[:limit]


def run_debias_audit(
    *,
    panel_path: Path = DEFAULT_PANEL,
    constituents_path: Path = DEFAULT_CONSTITUENTS,
    tdxhy_path: Path = DEFAULT_TDXHY,
    days: int = 120,
    start: Optional[str] = None,
    end: Optional[str] = None,
    concept_membership_date: str = "2026-12-02",
    concept_market_date: str = "2026-11-09",
) -> dict:
    """Run the v2.1 read-only debias audit; never touches production logic."""
    from src.got.node2.defensive_supply import (
        build_board_turnover_share_history,
        prepare_panel,
    )

    # Keep pre-window history for 20d amount/health features; only filter the
    # reported dates afterwards. This is required for a 11-03 smoke on a
    # 120-day panel.
    panel = _load_panel(panel_path, None, end)
    if panel.empty:
        raise SystemExit("panel 在指定窗口内为空")
    prepared = prepare_panel(panel, history_days=120)
    members = _load_members_raw(constituents_path)
    if not members:
        raise SystemExit(f"成分表为空: {constituents_path}")

    # Keep only the report window plus 60 trading days of lookback. Loading
    # the full panel into every build_stock_hygiene call is prohibitively slow
    # for a 120-day audit; 60 days is enough for avg_amt_20d and board history.
    available_dates = sorted(str(day) for day in prepared["trade_date"].unique())
    report_dates = [
        day for day in available_dates
        if (not start or day >= str(start)[:10])
        and (not end or day <= str(end)[:10])
    ]
    if days and days > 0:
        report_dates = report_dates[-int(days):]
    if not report_dates:
        raise SystemExit("窗口内无交易日")
    first_report = report_dates[0]
    lookback = [day for day in available_dates if day < first_report][-60:]
    keep_dates = set(lookback) | set(report_dates)
    if concept_market_date in available_dates:
        keep_dates.add(concept_market_date)
    prepared = prepared.loc[prepared["trade_date"].isin(keep_dates)].copy()
    leaf_codes, tdxhy_meta = _load_leaf_codes(tdxhy_path)
    universe = split_universe(members, leaf_codes)
    leaf = universe["leaf_industry"]
    raw = universe["raw_hierarchy"]
    concept = universe["concept_universe"]
    board_history = build_board_turnover_share_history(prepared, members)

    all_dates = sorted(prepared["trade_date"].unique())
    if start:
        all_dates = [day for day in all_dates if day >= str(start)[:10]]
    if end:
        all_dates = [day for day in all_dates if day <= str(end)[:10]]
    if days and days > 0:
        all_dates = all_dates[-int(days):]
    if not all_dates:
        raise SystemExit("窗口内无交易日")

    sentinel_acc: dict[str, dict[str, list[str]]] = {
        arm: {code: [] for code in SENTINEL_INDUSTRY}
        for arm in ("Ind-0", "Ind-1", "Ind-2")
    }
    ind_daily: list[dict[str, Any]] = []
    for iso in all_dates:
        sectors, stocks = _sector_snapshot(prepared, members, board_history, iso)
        arms = classify_ind_day(sectors, members, stocks, leaf.keys())
        for arm, payload in arms.items():
            for code in SENTINEL_INDUSTRY:
                sentinel_acc[arm][code].append(
                    str(payload["tiers"].get(code) or "")
                )
        ind_daily.append(
            {
                "date": iso,
                **{
                    arm: {
                        "counts": payload["counts"],
                        **(
                            {"restored_dormant_count": payload["restored_dormant_count"]}
                            if "restored_dormant_count" in payload
                            else {}
                        ),
                    }
                    for arm, payload in arms.items()
                },
            }
        )

    if concept_market_date not in all_dates:
        # A concept audit is a single static cross-section; use the requested
        # date if it exists in the panel, otherwise fail loudly.
        available = sorted(prepared["trade_date"].unique())
        if concept_market_date not in available:
            raise SystemExit(
                f"concept-market-date {concept_market_date} 不在面板可用日期内"
            )
    sectors_static, stocks_static = _sector_snapshot(
        prepared, members, board_history, concept_market_date
    )
    k_map = concept_k_map(members, concept.keys())
    con_arms = classify_con_day(
        sectors_static, members, stocks_static, concept.keys(), k_map
    )
    con_metrics = con_arms.pop("metrics")
    con_0 = con_arms["Con-0"]["tiers"]

    sentinel_industry = []
    for code, name in SENTINEL_INDUSTRY.items():
        row: dict[str, Any] = {"code": code, "name": name}
        for arm in ("Ind-0", "Ind-1", "Ind-2"):
            values = sentinel_acc[arm][code]
            active_days = sum(1 for value in values if value == "active_core")
            row[arm] = {
                "active_days": active_days,
                "total_days": len(values),
                "retention": round(active_days / len(values), 4) if values else 0.0,
            }
        sentinel_industry.append(row)
    sentinel_concept = [
        {
            "code": code,
            "name": name,
            **{
                arm: con_arms[arm]["tiers"].get(code, "missing")
                for arm in ("Con-0", "Con-A", "Con-A2", "Con-B", "Con-C")
            },
        }
        for code, name in SENTINEL_CONCEPT.items()
    ]

    # Parent/child, synonym, and cross-family diagnostics on the static section.
    industry_codes = list(leaf.keys()) + list(raw.keys())
    parent_pairs = []
    for idx, code_a in enumerate(industry_codes):
        for code_b in industry_codes[idx + 1:]:
            pair = pair_metrics(
                members[code_a].get("codes") or [],
                members[code_b].get("codes") or [],
                stocks_static,
            )
            if classify_pair(pair) == "parent":
                parent_pairs.append(
                    {
                        "a": code_a,
                        "a_name": members[code_a].get("name", code_a),
                        "b": code_b,
                        "b_name": members[code_b].get("name", code_b),
                        **pair,
                    }
                )
    concept_codes = list(concept.keys())
    synonym_pairs = []
    for idx, code_a in enumerate(concept_codes):
        for code_b in concept_codes[idx + 1:]:
            pair = pair_metrics(
                members[code_a].get("codes") or [],
                members[code_b].get("codes") or [],
                stocks_static,
            )
            if classify_pair(pair) == "synonym":
                synonym_pairs.append(
                    {
                        "a": code_a,
                        "a_name": members[code_a].get("name", code_a),
                        "b": code_b,
                        "b_name": members[code_b].get("name", code_b),
                        **pair,
                    }
                )
    synonym_pairs.sort(key=lambda item: (-(item["jaccard"] or 0.0), item["a"], item["b"]))
    cross_pairs = []
    for leaf_code, leaf_payload in leaf.items():
        for concept_code, concept_payload in concept.items():
            pair = pair_metrics(
                leaf_payload.get("codes") or [],
                concept_payload.get("codes") or [],
                stocks_static,
            )
            if (
                pair["overlap"] is not None
                and pair["overlap"] < 0.95
                and pair["amt_overlap_a_to_b"] is not None
                and pair["amt_overlap_a_to_b"] >= 0.30
            ):
                cross_pairs.append(
                    {
                        "industry": leaf_code,
                        "industry_name": leaf_payload.get("name", leaf_code),
                        "concept": concept_code,
                        "concept_name": concept_payload.get("name", concept_code),
                        **pair,
                    }
                )
    cross_pairs.sort(
        key=lambda item: (-(item["amt_overlap_a_to_b"] or 0.0), item["industry"], item["concept"])
    )

    ind_summary = {}
    for arm in ("Ind-0", "Ind-1", "Ind-2"):
        ind_summary[arm] = {
            key: _arm_summary([row[arm]["counts"][key] for row in ind_daily])
            for key in ("veto_shell", "dormant", "active_core")
        }
    con_report = {}
    for arm in ("Con-0", "Con-A", "Con-A2", "Con-B", "Con-C"):
        con_report[arm] = {
            "counts": con_arms[arm]["counts"],
            "restored_dormant_count": int(
                con_arms[arm].get("restored_dormant_count", 0)
            ),
            "downgraded": _downloaded_top25(
                members,
                con_metrics,
                con_0,
                con_arms[arm]["tiers"],
                limit=None,
            ),
            "downgraded_top25": _downloaded_top25(
                members,
                con_metrics,
                con_0,
                con_arms[arm]["tiers"],
            ),
        }

    return {
        "window": {
            "start": all_dates[0],
            "end": all_dates[-1],
            "days": len(all_dates),
        },
        "universe": {
            **universe["partition"],
            "unmapped_codes": universe["unmapped_codes"],
            "tdxhy_rows": tdxhy_meta.get("rows", 0),
            "tdxhy_empty_rows": tdxhy_meta.get("empty_rows", 0),
        },
        "ind_daily": ind_daily,
        "ind_summary": ind_summary,
        "sentinels": {
            "industry": sentinel_industry,
            "concept": sentinel_concept,
        },
        "concept_snapshot": {
            "membership_date": concept_membership_date,
            "market_date": concept_market_date,
            "concept_count": len(concept),
            "arms": con_report,
            "con_a2_protection": {
                "high_purity_ratio_min": CON_A2_HIGH_PURITY_RATIO,
                "high_purity_median_amt_min": CON_A2_HIGH_PURITY_MEDIAN_AMT,
                "high_purity_eff_healthy_min": CON_A2_HIGH_PURITY_EFF_H,
                "wide_eff_healthy_min": CON_A2_WIDE_EFF_H,
                "wide_ratio_min": CON_A2_WIDE_RATIO,
                "logic": "keep_active_if_high_purity_or_wide",
            },
        },
        "overlap": {
            "parent_pairs_count": len(parent_pairs),
            "parent_pairs_sample": parent_pairs[:25],
            "synonym_pairs_count": len(synonym_pairs),
            "synonym_pairs_sample": synonym_pairs[:25],
            "cross_family_count": len(cross_pairs),
            "cross_family_top20": cross_pairs[:20],
        },
        "pit_scope": "stable_tdxhy_leaf_only; concept snapshot is static non-PIT",
        "pit_warning": "STATIC_CONCEPT_SNAPSHOT_NON_PIT_NO_PROMOTION",
        "guardrails": {
            "zero_labels": True,
            "no_forward_returns": True,
            "no_oos_threshold_search": True,
        },
    }


def _print_debias_summary(result: dict) -> None:
    window = result["window"]
    universe = result["universe"]
    print(f"== Node 2 去偏诊断 {window['start']} → {window['end']}（{window['days']} 日）==")
    print(
        f"宇宙: leaf={universe['leaf_industry']} raw={universe['raw_hierarchy']} "
        f"concept={universe['concept_universe']} excluded={universe['excluded_meta']} "
        f"total={universe['total']}"
    )
    print(f"unmapped: {universe.get('unmapped_codes')}")
    for arm, summary in result["ind_summary"].items():
        active = summary["active_core"]
        print(
            f"- {arm} active: P10={active['p10']} P50={active['p50']} "
            f"P90={active['p90']} mean={active['mean']}"
        )
    snapshot = result["concept_snapshot"]
    print(
        f"概念静态截面 {snapshot['membership_date']} / market {snapshot['market_date']}:"
    )
    for arm, payload in snapshot["arms"].items():
        counts = payload["counts"]
        print(
            f"  {arm}: active={counts['active_core']} dormant={counts['dormant']} "
            f"shell={counts['veto_shell']} restored={payload['restored_dormant_count']}"
        )
    overlap = result["overlap"]
    print(
        f"overlap: parent={overlap['parent_pairs_count']} "
        f"synonym={overlap['synonym_pairs_count']} cross={overlap['cross_family_count']}"
    )


def _print_summary(result: dict) -> None:
    window = result["window"]
    print(f"== Node 2 板块三分类普查 {window['start']} → {window['end']}（{window['days']} 日）==")
    print(f"板块数: {result['panel']['boards']}；面板行: {result['panel']['rows']}")
    for key in ("veto_shell", "dormant", "active_core", "distribution_risk_ge_35"):
        q = result["distributions"][key]
        print(
            f"- {key}: P10={q['p10']} P50={q['p50']} P90={q['p90']} "
            f"[min={q['min']}, max={q['max']}, mean={q['mean']}]"
        )
    freq = result["board_frequency"]
    print("\n veto_shell 高频板块（前 8）:")
    for row in freq["veto_shell"][:8]:
        print(f"  {row['code']} {row['name']}: {row['days']}/{window['days']} 日 ({row['share']:.0%})")
    print("\n dormant 高频板块（前 8）:")
    for row in freq["dormant"][:8]:
        print(f"  {row['code']} {row['name']}: {row['days']}/{window['days']} 日 ({row['share']:.0%})")
    audit = result["archive_audit"]
    print(
        f"\n归档核对: {audit.get('n_archives', 0)} 日；sector.features "
        f"{audit.get('features_min')}–{audit.get('features_max')}；"
        f"sector_flow_metrics 缺失 {audit.get('sector_flow_metrics_missing_days')} 日"
    )
    print(f"根因提示: {audit.get('root_cause_hint')}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Node 2 板块三分类零标签普查（v5-defensive Stage 0）")
    parser.add_argument("--days", type=int, default=120, help="统计最近 N 个交易日（默认 120，计划窗口 60–120）")
    parser.add_argument("--start", default=None, help="起始日期 YYYY-MM-DD")
    parser.add_argument("--end", default=None, help="结束日期 YYYY-MM-DD")
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL, help="13:30 面板 parquet")
    parser.add_argument("--constituents", type=Path, default=DEFAULT_CONSTITUENTS, help="TDX 成分表 JSON")
    parser.add_argument("--archives", type=Path, default=DEFAULT_ARCHIVES, help="GOT 归档根目录")
    parser.add_argument("--json", type=Path, default=DEFAULT_JSON, help="输出 JSON 路径")
    parser.add_argument("--debias-audit", action="store_true", help="运行 v2.1 去偏诊断（只读）")
    parser.add_argument("--tdxhy", type=Path, default=DEFAULT_TDXHY, help="tdxhy.cfg 稳定行业分类")
    parser.add_argument("--concept-membership-date", default="2026-12-02", help="静态概念成员表日期（元数据）")
    parser.add_argument("--concept-market-date", default="2026-11-09", help="概念静态截面行情日期")
    parser.add_argument("--debias-json", type=Path, default=DEFAULT_DEBIAS_JSON, help="去偏诊断输出 JSON")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.debias_audit:
        result = run_debias_audit(
            panel_path=args.panel,
            constituents_path=args.constituents,
            tdxhy_path=args.tdxhy,
            days=args.days,
            start=args.start,
            end=args.end,
            concept_membership_date=args.concept_membership_date,
            concept_market_date=args.concept_market_date,
        )
        args.debias_json.parent.mkdir(parents=True, exist_ok=True)
        args.debias_json.write_text(
            json.dumps(result, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        _print_debias_summary(result)
        print(f"\nJSON: {args.debias_json}")
        return 0
    result = run_census(
        panel_path=args.panel,
        constituents_path=args.constituents,
        archives_path=args.archives,
        days=args.days,
        start=args.start,
        end=args.end,
    )
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    _print_summary(result)
    print(f"\nJSON: {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
