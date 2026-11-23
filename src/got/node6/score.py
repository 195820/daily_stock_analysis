# -*- coding: utf-8 -*-
"""Node 6 v3 单一评分：证据项等权平均 + 逐项贡献（计划 §2.1）。

缺失 = 0.5、固定分母；`strength` 不进评分；tie-break 用短名单顺序。
`MODE_TERMS` 在此定义，`evidence.build_evidence_package` 直接调用
`score_evidence`——评分实现只有这一份（A5）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.got.indicators import clip

if TYPE_CHECKING:  # pragma: no cover — 仅类型，避免 evidence ↔ score 循环导入
    from src.got.node6.evidence import BoardEvidence

MODE_TERMS = {
    "R": ("capital", "catalyst", "sentiment"),
    "G": ("a6_strength",),
    "H": ("capital", "catalyst", "sentiment", "a6_residual"),
}


@dataclass(frozen=True)
class ScoreResult:
    evidence_score: float
    contributions: dict[str, float]
    missing_terms: tuple[str, ...]
    denominator: int


def score_evidence(
    terms: dict[str, float],
    *,
    mode: str = "R",
    missing_value: float = 0.5,
) -> ScoreResult:
    slots = MODE_TERMS.get((mode or "R").upper(), MODE_TERMS["R"])
    denominator = max(1, len(slots))
    contributions: dict[str, float] = {}
    missing: list[str] = []
    total = 0.0
    for term in slots:
        if term in terms and terms[term] is not None:
            value = float(terms[term])
        else:
            value = missing_value
            missing.append(term)
        value = clip(value, 0.0, 1.0)
        total += value
        contributions[term] = round(value / denominator, 4)
    return ScoreResult(
        evidence_score=round(clip(total / denominator, 0.0, 1.0), 4),
        contributions=contributions,
        missing_terms=tuple(missing),
        denominator=denominator,
    )


def score_board(board: "BoardEvidence") -> ScoreResult:
    return score_evidence(board.terms, mode=board.mode)
