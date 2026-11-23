# -*- coding: utf-8 -*-
"""Node 6 v3 选择引擎：孔径 → 身份 → 证据 → 否决 → 选择 → SectorIntel。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable, Optional

from src.got.node6.aperture import build_aperture
from src.got.node6.evidence import board_events, build_evidence_package
from src.got.node6.identity import IdentityIndex
from src.got.node6.output import build_intel
from src.got.node6.policy import resolve_veto_set
from src.got.node6.risk import apply_vetoes
from src.got.node6.select import SelectionResult, select_boards, v3_position
from src.got.schemas import SectorIntel


@dataclass
class V3Result:
    intels: list[SectorIntel] = field(default_factory=list)
    selection: Optional[SelectionResult] = None
    meta: dict = field(default_factory=dict)
    position_limit: float = 0.0


def build_v3_selection(
    *,
    shortlist: Iterable[Any],
    holdings_sectors: Iterable[Any] = (),
    sector: Any,
    capital: Any,
    news: Any,
    sentiment: Any,
    glue: Any,
    market: Any,
    regime: Any,
    as_of: Optional[date] = None,
    policy: Any = None,
) -> V3Result:
    """执行 v3 选择核心；不读写归档，纯函数式（编排/回测共用）。"""
    as_of = as_of or date.today()
    mode = str(getattr(policy, "scoring_mode", "R") or "R").upper()
    aperture = build_aperture(shortlist, holdings_sectors)
    identity = IdentityIndex(aperture.entries)
    package = build_evidence_package(
        aperture, sector, capital, news, sentiment, glue,
        mode=mode, as_of=as_of, identity=identity, policy=policy,
    )
    hot_sectors = list((getattr(sector, "ths_hot_sectors", None) or {}).keys())
    veto_set = resolve_veto_set(policy)
    vetoes = {
        board.code: apply_vetoes(
            board, board_events(news, board.code, board.name, identity),
            hot_sectors=hot_sectors, as_of=as_of, policy=policy, veto_set=veto_set,
        )
        for board in package
    }
    selection = select_boards(
        package, vetoes,
        n=getattr(policy, "select_n", None),
        family_cap=int(getattr(policy, "family_cap", 2) or 2),
    )
    intels = [
        build_intel(
            board, selection.selections[board.code], vetoes[board.code],
            policy_version=str(getattr(policy, "policy_version", "v3")),
        )
        for board in package
    ]
    intels.sort(key=lambda intel: (-intel.composite_score, intel.sector_name))
    n_used = selection.n_used
    tie_rate = (
        sum(1 for board in package if board.evidence_score == 0.5) / len(package)
        if package else 0.0
    )
    coverage_by_term: dict[str, float] = {}
    if package:
        coverage_by_term = dict(
            package[0].match_meta.get("_coverage", {}).get("by_term") or {}
        )
    snapshot = policy.snapshot() if hasattr(policy, "snapshot") else {}
    meta = {
        "policy_version": getattr(policy, "policy_version", "v3"),
        "mode": mode,
        "aperture_size": len(aperture.entries),
        "aperture_codes": aperture.codes,
        "shortlist_size": aperture.shortlist_size,
        "holdings_size": aperture.holdings_size,
        "n_used": n_used,
        "provisional_n": selection.provisional_n,
        "family_cap_trimmed": selection.family_cap_trimmed,
        "veto_pack": getattr(policy, "veto_pack", "pending"),
        "veto_set": list(veto_set),
        "vetoed": sum(1 for veto in vetoes.values() if veto.vetoed),
        "coverage_by_term": coverage_by_term,
        "tie_rate": round(tie_rate, 4),
        "ambush_pool_mode": "exit_only",
        "policy_snapshot": snapshot,
        "evidence_missing_terms": {
            board.code: list(board.missing_terms) for board in package if board.missing_terms
        },
    }
    return V3Result(
        intels=intels,
        selection=selection,
        meta=meta,
        position_limit=v3_position(
            market, regime,
            cap=float(getattr(policy, "position_cap", 0.8) or 0.8),
            transition_penalty=float(getattr(policy, "transition_penalty", 0.8) or 0.8),
            transition_min_count=int(getattr(policy, "transition_penalty_min_count", 5) or 5),
            missing_fallback=float(getattr(policy, "position_missing_fallback", 0.5) or 0.5),
        ),
    )
