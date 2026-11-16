# -*- coding: utf-8 -*-
"""Phase 2 新契约消费：强度/生命周期映射覆盖全量特征行，选股池名单单列透传。

锁定计划 §6：
1. `_build_sector_strength_map` 遍历 `features`（不再展开输出桶）；
2. `_build_extended_lifecycle_map` 覆盖全量特征行 + 持仓兜底行；
3. `_build_got_context` 不再重写 Node 2 上下文，只加 `actionable_names`；
4. `_stype_to_role` 用 `lane_hint` 词表（mainline/launch → mainline）。
"""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from src.got.nodes.portfolio_decision import PortfolioDecisionNode, _stype_to_role
from src.got.schemas import LifecycleInfo, SectorContext, SectorDetail
from src.got.sector_lifecycle import PHASE_EXPANSION, PHASE_MATURE

D0 = date(2026, 11, 16)


def _lifecycle(phase: str = PHASE_EXPANSION, age: int = 6) -> LifecycleInfo:
    return LifecycleInfo(
        phase="acceleration" if phase == PHASE_EXPANSION else "mature",
        days_since_launch=age, continuous_phase=phase, anchor_date=D0,
        phase_dwell=age, healthy_days=age, data_status="ok", time_weight=0.95,
    )


def _detail(code: str, name: str, *, strength: float = 60.0, lane: str = "mainline",
            risk: str = "normal", phase: str = PHASE_EXPANSION,
            overheat: float | None = None) -> SectorDetail:
    return SectorDetail(
        code=code, name=name, strength_score=strength, lane_hint=lane, risk=risk,
        lifecycle=_lifecycle(phase), overheat_severity=overheat,
        indicators={"accumulation_score": 0.0},
    )


def _node() -> PortfolioDecisionNode:
    return PortfolioDecisionNode(use_mock=True)


def test_stype_to_role_uses_lane_vocabulary():
    assert _stype_to_role("mainline") == "mainline"
    assert _stype_to_role("launch") == "mainline"
    assert _stype_to_role("ambush") == "ambush"
    for unknown in ("", None, "active_mainline", "cooling", "neutral"):
        assert _stype_to_role(unknown) == "unknown"


def test_strength_map_covers_all_features():
    ctx = SectorContext(
        features=[
            _detail("A1", "主线甲", strength=88.0),
            _detail("A2", "埋伏乙", strength=52.0, lane="ambush"),
            _detail("A3", "衰竭丙", strength=31.0, lane="exhausted", risk="exhausted"),
        ],
        holdings_sectors=[_detail("H1", "持仓丁", strength=44.0, lane="neutral")],
    )
    strength_map = _node()._build_sector_strength_map(ctx)
    assert strength_map == {"主线甲": 88.0, "埋伏乙": 52.0, "衰竭丙": 31.0, "持仓丁": 44.0}


def test_extended_lifecycle_map_covers_features_and_holdings():
    ctx = SectorContext(
        features=[
            _detail("A1", "主线甲", lane="mainline"),
            _detail("A2", "降温乙", lane="cooling", risk="cooling", phase=PHASE_MATURE),
            _detail("A3", "衰竭丙", lane="exhausted", risk="exhausted"),
        ],
        holdings_sectors=[_detail("H1", "持仓丁", lane="neutral")],
    )
    lifecycle_map = _node()._build_extended_lifecycle_map(ctx)
    assert set(lifecycle_map) == {"主线甲", "降温乙", "衰竭丙", "持仓丁"}
    assert lifecycle_map["降温乙"]["risk"] == "cooling"
    assert lifecycle_map["降温乙"]["lane_hint"] == "cooling"
    assert lifecycle_map["降温乙"]["lifecycle_phase"] == "mature"
    assert "state" not in lifecycle_map["主线甲"]
    assert "recommended_action" not in lifecycle_map["主线甲"]


def test_extract_lifecycle_from_detail_has_no_legacy_fields():
    row = PortfolioDecisionNode._extract_lifecycle_from_detail(_detail("A1", "主线甲"))
    assert row["lane_hint"] == "mainline"
    assert row["risk"] == "normal"
    assert row["lifecycle_phase"] == "acceleration"
    assert row["lifecycle_day"] == 6
    assert "state" not in row
    assert "recommended_action" not in row


def test_build_got_context_passes_v2_context_and_actionable_names():
    """Node 2 上下文原样透传；选股资格单列 `actionable_names`（含埋伏池板块）。"""
    import asyncio

    from src.got.schemas import AmbushCandidate, SectorIntel, UnifiedContext

    node = _node()
    sector = SectorContext(
        features=[
            _detail("A1", "主线甲", lane="mainline"),
            _detail("A2", "埋伏乙", lane="ambush"),
            _detail("A3", "降温丙", lane="cooling", risk="cooling"),
        ],
        candidate_universe=["A1", "A2", "A3"],
        strength_lookup={"主线甲": 60.0, "埋伏乙": 58.0, "降温丙": 57.0},
    )
    pool = [AmbushCandidate(sector_name="池外板块", sector_code="Z1",
                            catalyst_score=0.4, category_tag="drift")]
    actionable_intel = SectorIntel(
        sector_name="主线甲", sector_role="mainline", classification="actionable",
    )
    unified = UnifiedContext(
        status="normal", unified_signal="neutral", overall_confidence=0.5,
        final_position_limit=0.5, ambush_pool=pool,
        confirmed_sectors=[actionable_intel],
    )
    captured = {}

    screener = MagicMock()
    screener._extract_got_universe.side_effect = lambda ctx: captured.update(ctx) or []
    screener._filter_got_finalists.return_value = []

    market = MagicMock()
    market.model_dump.return_value = {}
    with patch("src.services.stock_screener.StockScreenerPipeline", return_value=screener):
        results = asyncio.run(node._score_candidates(
            sector, MagicMock(model_dump=lambda **_: {}),
            MagicMock(model_dump=lambda **_: {}), market, unified, None,
        ))

    assert results == []
    assert captured["sector_context"]["schema_version"] == "node2.v2"
    assert "features" in captured["sector_context"]
    assert "active_mainline" not in captured["sector_context"]
    assert "ambush" not in captured["sector_context"]
    assert captured["actionable_names"] == ["主线甲", "池外板块"]
