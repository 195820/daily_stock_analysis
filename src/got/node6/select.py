# -*- coding: utf-8 -*-
"""Node 6 v3 选择：排名 / 分类 / 家族上限 / 仓位公式（计划 §2.1）。"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from src.got.indicators import clip
from src.got.node6.evidence import BoardEvidence
from src.got.node6.risk import VetoResult

PROVISIONAL_N = 10  # 回测冻结前仅用于机制测试/影子，不写入生产默认


@dataclass
class Selection:
    code: str
    name: str
    selection_rank: Optional[int]
    classification: str          # actionable / caution / exclude / watch
    veto_reason: str = ""
    family: str = ""
    evidence_score: float = 0.5
    source: str = "shortlist"


@dataclass
class SelectionResult:
    selections: dict[str, Selection] = field(default_factory=dict)
    n_used: int = 0
    provisional_n: bool = False
    family_cap_trimmed: int = 0


def select_boards(
    boards: Iterable[BoardEvidence],
    vetoes: dict[str, VetoResult],
    *,
    n: Optional[int] = None,
    family_cap: int = 2,
    provisional_n: int = PROVISIONAL_N,
) -> SelectionResult:
    """按 evidence_score 排名取前 N；家族集中度上限；持仓只标注不参与新买。"""
    rows = list(boards or [])
    provisional = n is None
    n_used = max(1, int(n if n is not None else provisional_n))
    ordered = sorted(
        rows,
        key=lambda row: (
            -float(row.evidence_score),
            row.shortlist_rank if row.shortlist_rank is not None else 10**6,
            row.name,
        ),
    )
    result = SelectionResult(n_used=n_used, provisional_n=provisional)
    family_counts: dict[str, int] = {}
    selected = 0
    for row in ordered:
        veto = vetoes.get(row.code) or VetoResult(code=row.code)
        if veto.vetoed:
            result.selections[row.code] = Selection(
                code=row.code, name=row.name, selection_rank=None,
                classification="exclude", veto_reason="; ".join(veto.reasons),
                family=row.family, evidence_score=row.evidence_score, source=row.source,
            )
            continue
        if row.source == "holdings":
            result.selections[row.code] = Selection(
                code=row.code, name=row.name, selection_rank=None,
                classification="watch", family=row.family,
                evidence_score=row.evidence_score, source=row.source,
            )
            continue
        family = (row.family or "").strip()
        capped = family and family not in ("其他", "无归属")
        if capped and family_counts.get(family, 0) >= max(1, int(family_cap)):
            result.family_cap_trimmed += 1
            result.selections[row.code] = Selection(
                code=row.code, name=row.name, selection_rank=None,
                classification="caution", family=row.family,
                evidence_score=row.evidence_score, source=row.source,
            )
            continue
        if selected >= n_used:
            result.selections[row.code] = Selection(
                code=row.code, name=row.name, selection_rank=None,
                classification="caution", family=row.family,
                evidence_score=row.evidence_score, source=row.source,
            )
            continue
        selected += 1
        if capped:
            family_counts[family] = family_counts.get(family, 0) + 1
        result.selections[row.code] = Selection(
            code=row.code, name=row.name, selection_rank=selected,
            classification="actionable", family=row.family,
            evidence_score=row.evidence_score, source=row.source,
        )
    return result


def _finite(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def v3_position(
    market: Any,
    regime: Any,
    *,
    cap: float = 0.8,
    transition_penalty: float = 0.8,
    transition_min_count: int = 5,
    missing_fallback: float = 0.5,
) -> float:
    """v3 仓位公式（计划 §2.1 H3）：Node 1 position_limit 接线、与行动数解耦。

    删除 `actionable_count` / `avg_confidence`；不乘 Node 6 dwell（Node 1 已含
    regime_scale，避免双计）；只保留 transition 惩罚与上限裁剪。

    缺失语义（A4）：`None`/NaN → fallback；显式 `0.0` 或负数 → 返回 0（崩盘/
    风控零仓不得被抬回 0.5）。
    """
    raw = getattr(market, "position_limit", None)
    pos = _finite(raw)
    budget = _finite(getattr(regime, "risk_budget", None))
    if pos is None:
        pos = min(missing_fallback, budget if budget is not None else missing_fallback)
    elif pos <= 0.0:
        return 0.0
    if int(getattr(regime, "transition_count", 0) or 0) >= transition_min_count:
        pos *= transition_penalty
    pos = min(pos, budget if budget is not None else pos, cap)
    return clip(pos, 0.0, 1.0)
