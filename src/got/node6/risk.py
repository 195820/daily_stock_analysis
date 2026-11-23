# -*- coding: utf-8 -*-
"""Node 6 v3 风险层：回测否决集 + 风险特征 + 家族上限输入（计划 §2.1/§6.2）。

否决集由 `Node6V3Policy.veto_pack` 显式解析（A1）；`pending` 且空集 = 报错，
不得把“未冻结”静默当成 no-veto。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable, Optional

from src.got.node2.constants import _entry_distance, get_mainline_entry_max_dist
from src.got.node6.evidence import BoardEvidence
from src.got.node6.policy import resolve_veto_set

OVERHEAT_ADMISSION_LIMIT = 0.3
HARD_EXCLUDE_SCORE = 40.0
DEFAULT_ENTRY_MAX_DIST = -0.02
# `unknown`/空 = 生命周期未成立，不是停牌/无效；只有显式失败态才否决。
INVALID_DATA_STATUSES = frozenset({"invalid", "suspended", "failed", "missing"})


@dataclass
class VetoResult:
    code: str
    vetoed: bool = False
    reasons: list[str] = field(default_factory=list)
    features: dict = field(default_factory=dict)


def _normalize_name(name: str) -> str:
    return (name or "").strip().replace("概念", "").replace("板块", "")


def _name_matches(left: str, right: str) -> bool:
    a, b = _normalize_name(left), _normalize_name(right)
    if not a or not b:
        return False
    return a == b or (len(a) >= 3 and a in b) or (len(b) >= 3 and b in a)


def _event_is_negative(event: Any) -> bool:
    return (
        getattr(event, "direction", "") == "negative"
        and float(getattr(event, "confidence", 0.0) or 0.0) >= 0.7
    )


def apply_vetoes(
    evidence: BoardEvidence,
    events: Iterable[Any],
    *,
    hot_sectors: Iterable[str] = (),
    as_of: Optional[date] = None,
    policy: Any = None,
    veto_set: Optional[Iterable[str]] = None,
) -> VetoResult:
    """按显式 veto 集合逐项判定；返回命中原因（用于归档）。

    `veto_set` 已给出时直接使用（engine 解析一次后复用）；否则从 policy 解析，
    `pending` + 空集抛错。
    """
    enabled = set(veto_set) if veto_set is not None else set(resolve_veto_set(policy))
    detail = evidence.detail
    result = VetoResult(code=evidence.code)
    events = list(events or [])
    hot = list(hot_sectors or [])
    as_of = as_of or date.today()

    lifecycle = getattr(detail, "lifecycle", None) if detail is not None else None
    phase = str(getattr(lifecycle, "phase", "") or "") if lifecycle else ""
    data_status = str(getattr(lifecycle, "data_status", "") or "") if lifecycle else ""
    strength = float(getattr(detail, "strength_score", 0.0) or 0.0) if detail is not None else 0.0
    overheat = float(getattr(detail, "overheat_severity", 0.0) or 0.0) if detail is not None else 0.0
    negative_events = [event for event in events if _event_is_negative(event)]

    result.features = {
        "strength_score": strength,
        "phase": phase,
        "data_status": data_status,
        "overheat_severity": overheat,
        "event_count": len(events),
        "negative_event_count": len(negative_events),
    }

    if "g1_negative_catalyst" in enabled:
        for event in events:
            if getattr(event, "impact_level", 0) >= 3 and _event_is_negative(event):
                result.reasons.append(
                    f"g1_negative_catalyst: {getattr(event, 'title', '')}"
                )
                break

    if "invalid_data_or_suspended" in enabled:
        if detail is None or data_status in INVALID_DATA_STATUSES:
            result.reasons.append(f"invalid_data_or_suspended: data_status={data_status or 'missing'}")

    if "overheat_admission" in enabled and overheat > OVERHEAT_ADMISSION_LIMIT:
        result.reasons.append(f"overheat_admission: {overheat:.2f}>{OVERHEAT_ADMISSION_LIMIT}")

    if "crowded_blacklist" in enabled:
        for hot_name in hot:
            if _name_matches(evidence.name, hot_name):
                result.reasons.append(f"crowded_blacklist: {hot_name}")
                break

    if "anti_top_buy" in enabled:
        attention = sum(1 for hot_name in hot if _name_matches(evidence.name, hot_name))
        if attention >= 3:
            result.reasons.append(f"anti_top_buy: attention={attention}")
        qualified = [
            event for event in events
            if float(getattr(event, "confidence", 0.0) or 0.0) >= 0.7
            and getattr(event, "direction", "") != "negative"
        ]
        if len(qualified) >= 2:
            earliest = min(getattr(event, "event_date", as_of) for event in qualified)
            if (as_of - earliest).days >= 5:
                result.reasons.append(
                    f"anti_top_buy: fermented {(as_of - earliest).days}d"
                )

    if "hard_exclude" in enabled:
        if strength < HARD_EXCLUDE_SCORE:
            result.reasons.append(f"hard_exclude: strength<{HARD_EXCLUDE_SCORE:g}")
        elif phase in ("late_stage", "mature_exhausted") and negative_events:
            result.reasons.append(f"hard_exclude: {phase}+negative_news")

    if "entry_at_high" in enabled:
        max_dist = get_mainline_entry_max_dist()
        if max_dist is None:
            max_dist = DEFAULT_ENTRY_MAX_DIST
        dist = _entry_distance(detail) if detail is not None else None
        if dist is not None and dist > max_dist:
            result.reasons.append(f"entry_at_high: dist={dist:.3f}>{max_dist:.3f}")
        result.features["entry_distance"] = dist

    result.vetoed = bool(result.reasons)
    return result
