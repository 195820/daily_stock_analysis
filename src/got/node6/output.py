# -*- coding: utf-8 -*-
"""Node 6 v3 输出：BoardEvidence/Selection → SectorIntel（兼容 v2 下游字段）。"""

from __future__ import annotations

import math
from typing import Any, Optional

from src.got.indicators import clip
from src.got.node6.evidence import BoardEvidence
from src.got.node6.risk import VetoResult
from src.got.node6.select import Selection
from src.got.schemas import SectorIntel


def role_for_lane(lane: Optional[str], source: str) -> str:
    """单一角色映射（A3）：holdings/ambush/cooling/mainline，其余→watch。

    仅描述用途；`watch` 行不参与新买（select 只对 shortlist 排名）。
    """
    if source == "holdings":
        return "holding"
    if lane == "ambush":
        return "ambush"
    if lane == "cooling":
        return "cooling"
    if lane == "mainline":
        return "mainline"
    return "watch"


def _role_of(lane: Optional[str], source: str) -> str:
    return role_for_lane(lane, source)


def _ma60_bias(detail: Any) -> Optional[float]:
    if detail is None:
        return None
    raw = (getattr(detail, "indicators", None) or {}).get("ma60_bias")
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def build_intel(
    board: BoardEvidence,
    selection: Selection,
    veto: VetoResult,
    *,
    policy_version: str = "v3",
) -> SectorIntel:
    detail = board.detail
    lane = getattr(detail, "lane_hint", None) if detail is not None else None
    lifecycle = getattr(detail, "lifecycle", None) if detail is not None else None
    terms = board.terms or {}
    term_count = max(1, len(terms))
    coverage = 1.0 - len(board.missing_terms) / term_count
    confidence = clip(0.5 + 0.5 * coverage, 0.0, 1.0)
    reasoning = (
        f"{board.name}: {selection.classification}, evidence={board.evidence_score:.2f}"
        f" (rank={selection.selection_rank if selection.selection_rank is not None else '-'})"
        f" [policy={policy_version} mode={board.mode} missing={','.join(board.missing_terms) or '-'}]"
    )
    if selection.veto_reason:
        reasoning += f" [veto {selection.veto_reason}]"
    return SectorIntel(
        sector_name=board.name,
        sector_code=board.code,
        sector_type="concept",
        phase=getattr(lifecycle, "continuous_phase", None) if lifecycle else None,
        sector_role=_role_of(lane, board.source),
        lane_hint=lane,
        tech_score=round(float(getattr(detail, "strength_score", 0.0) or 0.0), 1) if detail else 0.0,
        tech_detail=f"lane={lane or '-'}, source={board.source}",
        capital_check="neutral",
        news_check="neutral",
        sentiment_check="missing",
        composite_score=round(clip(board.evidence_score * 100.0, 0.0, 100.0), 1),
        confidence=round(confidence, 3),
        classification=selection.classification,
        reasoning=reasoning,
        overheat_severity=getattr(detail, "overheat_severity", None) if detail else None,
        frame_group=board.family or None,
        momentum_state=getattr(detail, "momentum_state", None) if detail else None,
        rs_mom_decay_2d=getattr(detail, "rs_mom_decay_2d", None) if detail else None,
        selection_source=board.source,
        shortlist_rank=board.shortlist_rank,
        ma60_bias=_ma60_bias(detail),
        policy_version=policy_version,
        evidence_score=board.evidence_score,
        score_contributions=dict(board.contributions),
        selection_rank=selection.selection_rank,
        veto_reason=selection.veto_reason or None,
    )
