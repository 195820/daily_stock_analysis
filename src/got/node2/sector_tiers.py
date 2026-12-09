# -*- coding: utf-8 -*-
"""Node 2 定稿分级：Ind-1 + Con-A2（2026-12-08 本地替换）。

这是 ``scripts/census_node2_sector_tiers.py --debias-audit`` 的纯计算部分，
不读网络、不写文件、不做前向收益：

* ``Ind-1``：叶级行业按总早盘成交额切后 30%，空壳保持 ``veto_shell``；
* ``Con-A2``：概念按交叉稀释早盘成交额切后 40%，``Con-0`` 已休眠不复活，
  后 40% 里满足高纯度或独立宽度的概念保活；
* 两轨合并后 ``active_core`` 就是 Node 2 的候选板集合；``dormant`` /
  ``veto_shell`` 不进入新买候选。

输入来自 ``DefensiveSupply`` 快照（``sectors`` / ``stocks``）与本地 TDX
成分表 + ``tdxhy.cfg``；缺失任一项时调用方应保持旧 v2 行为，不得静默把
整个候选池清空。

词表元数据（Node 2/3/4/6 共用单一入口）：``load_tier_metadata`` 优先读
``data/pit/tdx/<as_of>``，缺失时显式回退 ``data/_replay`` 并打标
``replay_fallback:<as_of>``；未传 ``as_of`` 时保持旧 replay 口径。

环境开关（由 ``SectorAnalysisNode`` 读取）：
- ``GOT_NODE2_TIER_SCHEME``：缺省 ``ind1_cona2``；``v2`` / ``off`` 回退旧候选池。
- ``GOT_NODE2_BOARD_MEMBERS`` / ``GOT_NODE2_TDXHY``：覆盖本地元数据路径。
- ``GOT_DEFENSIVE_SUPPLY_DATE`` / ``GOT_NODE2_TIER_DATE``：指定供数快照日期。
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import numpy as np

SCHEME_IND1_CONA2 = "ind1_cona2"
SUPPORTED_SCHEMES = (SCHEME_IND1_CONA2,)

TIER_ACTIVE = "active_core"
TIER_DORMANT = "dormant"
TIER_VETO = "veto_shell"
TIERS = (TIER_ACTIVE, TIER_DORMANT, TIER_VETO)

_NON_LEAF_KEYS = frozenset({"T00", "T0703", "T0805"})

# Con-A2 保护底线（与只读普查冻结口径一致）
CON_A2_HIGH_PURITY_RATIO = 0.45
CON_A2_HIGH_PURITY_MEDIAN_AMT = 1.0e8
CON_A2_HIGH_PURITY_EFF_H = 3.5
CON_A2_WIDE_EFF_H = 5.0
CON_A2_WIDE_RATIO = 0.30

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_BOARD_MEMBERS = ROOT / "data" / "_replay" / "tdx_board_constituents.json"
DEFAULT_TDXHY = ROOT / "data" / "_replay" / "_v5_tdx_parts" / "tdxhy.cfg"
DEFAULT_PIT_ROOT = ROOT / "data" / "pit" / "tdx"
PIT_BOARD_MEMBERS_NAME = "tdx_board_constituents.json"
PIT_TDXHY_NAME = "tdxhy.cfg"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TierMetadata:
    """某一交易日的板块词表元数据（成分表 + 叶级行业键 + 来源标记）。"""

    members: dict[str, dict]
    leaf_codes: set[str]
    source: str
    as_of: Optional[str] = None


@dataclass(frozen=True)
class SectorTierReport:
    """一次 Ind-1+Con-A2 分级的完整结果。"""

    scheme: str
    tiers: dict[str, str]
    counts: dict[str, int]
    industry_counts: dict[str, int]
    concept_counts: dict[str, int]
    active_codes: frozenset[str]
    downgraded_codes: tuple[str, ...]
    restored_dormant_count: int
    metadata_source: str = "unknown"
    as_of: Optional[str] = None


def _as_of_str(value: Any) -> Optional[str]:
    """把 date/datetime/str 归一为 ``YYYY-MM-DD``；无法解析返回 None。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return None
    digits = "".join(ch for ch in text[:10] if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


def pit_tier_paths(
    as_of: Any,
    pit_root: Optional[str | Path] = None,
) -> tuple[Path, Path]:
    """返回交易日 PIT 元数据路径 ``(成分表, tdxhy.cfg)``。

    ``pit_root`` 为日期目录的父目录，缺省 ``ROOT/data/pit/tdx``。
    """
    day = _as_of_str(as_of)
    if day is None:
        raise ValueError(f"invalid as_of for PIT tier paths: {as_of!r}")
    root = Path(pit_root) if pit_root is not None else DEFAULT_PIT_ROOT
    base = root / day
    return base / PIT_BOARD_MEMBERS_NAME, base / PIT_TDXHY_NAME


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _norm_code(value: Any) -> str:
    text = str(value).strip()
    if not text:
        return text
    if text.isdigit():
        return text.zfill(6)
    return text


def load_board_members_raw(
    path: Optional[str | Path] = None,
    *,
    as_of: Any = None,
) -> dict[str, dict]:
    """读取 TDX 成分表，保留 ``join`` 元数据供叶级行业折叠。

    ``path=None`` 时经 ``load_tier_metadata(as_of=...)`` 统一裁决（PIT 优先、
    replay 回退打标）；显式 ``path`` 保持旧语义。
    """
    if path is None:
        return dict(load_tier_metadata(as_of=as_of).members)
    source = Path(path)
    if not source.exists():
        return {}
    payload = json.loads(source.read_text(encoding="utf-8"))
    boards = payload.get("boards") if isinstance(payload, dict) else None
    if not isinstance(boards, dict):
        return {}
    out: dict[str, dict] = {}
    for code, row in boards.items():
        if not isinstance(row, dict):
            continue
        out[_norm_code(code)] = {
            "name": str(row.get("name") or code),
            "type": str(row.get("type") or ""),
            "codes": [_norm_code(item) for item in (row.get("codes") or [])],
            "join": row.get("join") or {},
            "sources": row.get("sources") or [],
        }
    return out


def load_leaf_industry_codes(
    path: Optional[str | Path] = None,
    *,
    as_of: Any = None,
) -> set[str]:
    """读取 ``tdxhy.cfg`` 的非空行业代码集合。

    ``path=None`` 时经 ``load_tier_metadata(as_of=...)`` 统一裁决；
    显式 ``path`` 保持旧语义。
    """
    if path is None:
        return set(load_tier_metadata(as_of=as_of).leaf_codes)
    source = Path(path)
    if not source.exists():
        return set()
    codes: set[str] = set()
    for line in source.read_text(encoding="utf-8", errors="ignore").splitlines():
        parts = line.split("|")
        if len(parts) < 3:
            continue
        code = parts[2].strip()
        if code:
            codes.add(code)
    return codes


def load_tier_metadata(
    as_of: Any = None,
    members_path: Optional[str | Path] = None,
    tdxhy_path: Optional[str | Path] = None,
    pit_root: Optional[str | Path] = None,
) -> TierMetadata:
    """加载板块词表元数据（Node 2/3/4/6 单一入口）。

    裁决顺序：

    1. 显式 ``members_path`` / ``tdxhy_path`` 任一给出 → 显式路径优先
       （source=``explicit``，缺省一侧用 replay 默认路径补齐）；
    2. 给定 ``as_of`` → 优先 ``data/pit/tdx/<YYYY-MM-DD>``，两个文件都在时
       source=``pit:<date>``；
    3. PIT 缺失 → 回退 replay 默认路径并 ``logger.warning``，
       source=``replay_fallback:<date>``；
    4. 未给 ``as_of`` → 旧 replay 口径，source=``replay``。

    文件缺失时不抛异常，返回空字典/空集合，由调用方决定降级。
    """
    day = _as_of_str(as_of)
    if members_path is not None or tdxhy_path is not None:
        members = load_board_members_raw(
            members_path if members_path is not None else DEFAULT_BOARD_MEMBERS
        )
        leaf_codes = load_leaf_industry_codes(
            tdxhy_path if tdxhy_path is not None else DEFAULT_TDXHY
        )
        return TierMetadata(
            members=members,
            leaf_codes=leaf_codes,
            source="explicit",
            as_of=day,
        )
    if day is not None:
        pit_members, pit_tdxhy = pit_tier_paths(day, pit_root=pit_root)
        if pit_members.is_file() and pit_tdxhy.is_file():
            return TierMetadata(
                members=load_board_members_raw(pit_members),
                leaf_codes=load_leaf_industry_codes(pit_tdxhy),
                source=f"pit:{day}",
                as_of=day,
            )
        logger.warning(
            "[sector_tiers] PIT 词表缺失（%s: %s / %s），回退 replay 元数据",
            day,
            pit_members,
            pit_tdxhy,
        )
        return TierMetadata(
            members=load_board_members_raw(DEFAULT_BOARD_MEMBERS),
            leaf_codes=load_leaf_industry_codes(DEFAULT_TDXHY),
            source=f"replay_fallback:{day}",
            as_of=day,
        )
    return TierMetadata(
        members=load_board_members_raw(DEFAULT_BOARD_MEMBERS),
        leaf_codes=load_leaf_industry_codes(DEFAULT_TDXHY),
        source="replay",
        as_of=None,
    )


def split_universe(
    members: Mapping[str, Mapping[str, Any]],
    leaf_codes: Iterable[str],
) -> dict[str, object]:
    """按 TDX 类型拆成 leaf industry / raw hierarchy / concept / meta。"""
    leaf_set = set(leaf_codes)
    leaf: dict[str, dict] = {}
    raw: dict[str, dict] = {}
    concept: dict[str, dict] = {}
    excluded: dict[str, dict] = {}
    used_keys: set[str] = set()
    for code, payload in members.items():
        board_type = str(payload.get("type") or "")
        join = payload.get("join") or {}
        key = str(join.get("key") or "") if isinstance(join, Mapping) else ""
        if board_type == "industry_t":
            if key:
                used_keys.add(key)
            if key in leaf_set and key not in _NON_LEAF_KEYS:
                leaf[str(code)] = dict(payload)
            else:
                raw[str(code)] = dict(payload)
        elif board_type == "concept":
            concept[str(code)] = dict(payload)
        elif board_type in {"style", "industry_x"}:
            excluded[str(code)] = dict(payload)
    return {
        "leaf_industry": leaf,
        "raw_hierarchy": raw,
        "concept_universe": concept,
        "excluded_meta": excluded,
        "unmapped_codes": sorted(leaf_set - used_keys),
        "partition": {
            "leaf_industry": len(leaf),
            "raw_hierarchy": len(raw),
            "concept_universe": len(concept),
            "excluded_meta": len(excluded),
            "total": len(members),
        },
    }


def concept_k_map(
    members: Mapping[str, Mapping[str, Any]],
    concept_codes: Iterable[str],
) -> dict[str, int]:
    """每只股票被多少个概念板包含（交叉稀释分母）。"""
    counts: dict[str, int] = {}
    for board_code in concept_codes:
        payload = members.get(board_code) or {}
        for stock_code in set(payload.get("codes") or []):
            key = _norm_code(stock_code)
            counts[key] = counts.get(key, 0) + 1
    return counts


def board_metrics(
    board_code: str,
    members: Mapping[str, Mapping[str, Any]],
    stocks: Mapping[str, Mapping[str, Any]],
    *,
    k_map: Optional[Mapping[str, int]] = None,
) -> dict[str, Any]:
    """板块指标；与只读普查的 ``board_metrics`` 逐字段一致。"""
    payload = members.get(board_code) or {}
    codes = [_norm_code(code) for code in (payload.get("codes") or [])]
    records = [stocks[code] for code in codes if code in stocks]
    tradable = [
        record
        for record in records
        if not bool(record.get("is_st")) and not bool(record.get("is_suspended"))
    ]
    healthy = [record for record in records if bool(record.get("is_healthy_tradeable"))]
    amounts = [
        (amount, _norm_code(record.get("code")))
        for record in tradable
        for amount in [_finite(record.get("avg_amt_20d"))]
        if amount is not None
    ]
    amounts.sort(key=lambda item: (-item[0], item[1]))
    total_amt = float(sum(amount for amount, _ in amounts))
    top3_amt = float(sum(amount for amount, _ in amounts[:3]))
    top3_share = top3_amt / total_amt if total_amt > 0.0 else 0.0
    healthy_codes = {_norm_code(record.get("code")) for record in healthy}
    ex_top3_healthy = (
        sum(1 for _, code in amounts[3:] if code in healthy_codes)
        if len(amounts) > 3
        else 0
    )
    med = float(np.median([amount for amount, _ in amounts])) if amounts else None
    tradable_count = len(tradable)
    healthy_count = len(healthy)
    n_members = len(codes)
    eff_healthy = 0.0
    eff_amt = 0.0
    for record in records:
        code = _norm_code(record.get("code"))
        k = max(int(k_map.get(code, 1)) if k_map is not None else 1, 1)
        if bool(record.get("is_healthy_tradeable")):
            eff_healthy += 1.0 / k
        amount = _finite(record.get("avg_amt_20d"))
        if amount is not None:
            eff_amt += amount / k
    valid_close = 0
    for record in records:
        close = _finite(record.get("close"))
        float_mv = _finite(record.get("float_mv"))
        if (close is not None and close > 0.0) or (
            float_mv is not None and float_mv > 0.0
        ):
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


def _tier_counts(tiers: Mapping[str, str]) -> dict[str, int]:
    counts = {TIER_VETO: 0, TIER_DORMANT: 0, TIER_ACTIVE: 0}
    for tier in tiers.values():
        if tier in counts:
            counts[tier] += 1
    return counts


def classify_ind1(
    sectors: Mapping[str, Mapping[str, Any]],
    members: Mapping[str, Mapping[str, Any]],
    stocks: Mapping[str, Mapping[str, Any]],
    leaf_codes: Iterable[str],
) -> dict[str, Any]:
    """Ind-1：叶级行业独立切后 30%，空壳保持硬删。"""
    leaf = [code for code in leaf_codes if code in sectors]
    tiers0 = {code: str(sectors[code].get("tier") or "") for code in leaf}
    metrics = {code: board_metrics(code, members, stocks) for code in leaf}
    non_shell = [code for code in leaf if tiers0[code] != TIER_VETO]
    amounts = [metrics[code]["total_morning_amt_20d"] for code in non_shell]
    threshold = float(np.quantile(amounts, 0.30)) if amounts else None
    tiers: dict[str, str] = {}
    for code in leaf:
        if tiers0[code] == TIER_VETO:
            tiers[code] = TIER_VETO
        elif threshold is not None and metrics[code]["total_morning_amt_20d"] <= threshold:
            tiers[code] = TIER_DORMANT
        else:
            tiers[code] = TIER_ACTIVE
    return {"tiers": tiers, "counts": _tier_counts(tiers)}


def _concept_a2_protected(row: Mapping[str, Any]) -> bool:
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


def classify_con_a2(
    sectors: Mapping[str, Mapping[str, Any]],
    members: Mapping[str, Mapping[str, Any]],
    stocks: Mapping[str, Mapping[str, Any]],
    concept_codes: Iterable[str],
    k_map: Mapping[str, int],
) -> dict[str, Any]:
    """Con-A2：概念独立切后 40% + 保护底线 + 零放回。"""
    concepts = [code for code in concept_codes if code in sectors]
    tiers0 = {code: str(sectors[code].get("tier") or "") for code in concepts}
    metrics = {
        code: board_metrics(code, members, stocks, k_map=k_map)
        for code in concepts
    }
    non_shell = [code for code in concepts if tiers0[code] != TIER_VETO]
    eff_amts = [metrics[code]["eff_morning_amt_20d"] for code in non_shell]
    threshold = float(np.quantile(eff_amts, 0.40)) if eff_amts else None
    tiers: dict[str, str] = {}
    for code in concepts:
        if tiers0[code] == TIER_VETO:
            tiers[code] = TIER_VETO
        elif tiers0[code] == TIER_DORMANT:
            # 零放回：Con-0 已休眠的概念不因保护底线复活。
            tiers[code] = TIER_DORMANT
        elif (
            threshold is not None
            and metrics[code]["eff_morning_amt_20d"] <= threshold
            and not _concept_a2_protected(metrics[code])
        ):
            tiers[code] = TIER_DORMANT
        else:
            tiers[code] = TIER_ACTIVE
    restored = sum(
        1
        for code in concepts
        if tiers[code] == TIER_ACTIVE and tiers0[code] == TIER_DORMANT
    )
    return {
        "tiers": tiers,
        "counts": _tier_counts(tiers),
        "restored_dormant_count": restored,
        "metrics": metrics,
    }


def build_sector_tier_report(
    sectors: Mapping[str, Mapping[str, Any]],
    stocks: Mapping[str, Mapping[str, Any]],
    members: Mapping[str, Mapping[str, Any]],
    leaf_codes: Iterable[str],
    *,
    scheme: str = SCHEME_IND1_CONA2,
    metadata_source: str = "unknown",
    as_of: Any = None,
) -> SectorTierReport:
    """执行 Ind-1 + Con-A2，返回可直接挂到 Node 2 的分级。"""
    if scheme not in SUPPORTED_SCHEMES:
        raise ValueError(f"unsupported Node 2 tier scheme: {scheme}")
    universe = split_universe(members, leaf_codes)
    industry = classify_ind1(
        sectors, members, stocks, universe["leaf_industry"].keys()
    )
    concepts = universe["concept_universe"].keys()
    concept = classify_con_a2(
        sectors, members, stocks, concepts, concept_k_map(members, concepts)
    )
    tiers = {**industry["tiers"], **concept["tiers"]}
    counts = _tier_counts(tiers)
    con0_active = {
        code
        for code, payload in universe["concept_universe"].items()
        if str((sectors.get(code) or {}).get("tier") or "") == TIER_ACTIVE
    }
    downgraded = tuple(
        sorted(
            code
            for code in con0_active
            if concept["tiers"].get(code) == TIER_DORMANT
        )
    )
    return SectorTierReport(
        scheme=scheme,
        tiers=tiers,
        counts=counts,
        industry_counts=industry["counts"],
        concept_counts=concept["counts"],
        active_codes=frozenset(
            code for code, tier in tiers.items() if tier == TIER_ACTIVE
        ),
        downgraded_codes=downgraded,
        restored_dormant_count=int(concept["restored_dormant_count"]),
        metadata_source=metadata_source,
        as_of=_as_of_str(as_of),
    )


__all__ = [
    "SCHEME_IND1_CONA2",
    "TIER_ACTIVE",
    "TIER_DORMANT",
    "TIER_VETO",
    "TierMetadata",
    "SectorTierReport",
    "build_sector_tier_report",
    "classify_con_a2",
    "classify_ind1",
    "board_metrics",
    "concept_k_map",
    "load_board_members_raw",
    "load_leaf_industry_codes",
    "load_tier_metadata",
    "pit_tier_paths",
    "split_universe",
]
