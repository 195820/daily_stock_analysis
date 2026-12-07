# -*- coding: utf-8 -*-
"""Aggregator v5-defensive 接线：影子默认降级 v2 / 显式生效 / 缺供数 fail-fast。"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from src.got.node6.policy import POLICY_VERSION_V2, POLICY_VERSION_V5_DEFENSIVE
from src.got.nodes.aggregator import AggregatorNode
from src.got.schemas import SectorContext, SectorDetail

D0 = date(2026, 12, 4)


def _detail(code: str, name: str, *, strength: float = 60.0) -> SectorDetail:
    return SectorDetail(
        code=code,
        name=name,
        strength_score=strength,
        lane_hint="mainline",
        frame_group="测试家族",
        indicators={"ma60_bias": 0.05},
        lifecycle=None,
    )


def _sector(*, with_supply: bool = True) -> SectorContext:
    details = [_detail("880001", "板块甲"), _detail("880002", "板块乙")]
    supply = None
    if with_supply:
        supply = {
            "as_of": D0.isoformat(),
            "stocks": {
                "000001": {
                    "code": "000001", "name": "持仓股", "board_codes": ["880001"],
                    "boards": ["板块甲"], "veto_red": False, "veto_score": 0.1,
                    "hard_filter_reasons": [], "is_healthy_tradeable": True,
                },
            },
            "sectors": {
                "880001": {
                    "code": "880001", "name": "板块甲", "type": "concept",
                    "tier": "active_core", "healthy_tradeable_count": 5,
                    "distribution_risk": 0.0, "soft_downgrade": False,
                    "crowded_divergence": None, "semantic_card": "状态:active_core",
                },
                "880002": {
                    "code": "880002", "name": "板块乙", "type": "concept",
                    "tier": "veto_shell", "healthy_tradeable_count": 1,
                    "distribution_risk": 0.0, "soft_downgrade": False,
                    "crowded_divergence": None, "semantic_card": "状态:veto_shell",
                },
            },
            "macro": {"ice_point": False, "readonly_context_only": True},
            "meta": {"n_stocks": 1, "n_sectors": 2},
        }
    return SectorContext(
        features=details,
        candidate_universe=[d.code for d in details],
        defensive_supply=supply,
    )


def _inputs():
    capital = SimpleNamespace(evidence=SimpleNamespace(sector_flow={}), institutional_score=0.0)
    news = SimpleNamespace(
        catalyst_calendar=SimpleNamespace(events=[]),
        board_news_evidence={},
        major_events=[],
    )
    sentiment = SimpleNamespace(status="normal", hot_topics=[], sentiment_score=0.0)
    market = SimpleNamespace(position_limit=0.6)
    regime = SimpleNamespace(risk_budget=0.8, transition_count=0)
    holdings = SimpleNamespace(positions=[SimpleNamespace(symbol="000001", name="持仓股")])
    return capital, news, sentiment, market, regime, holdings


def test_v5_requests_shadow_v2_by_default(monkeypatch):
    monkeypatch.setenv("GOT_NODE6_CORE", POLICY_VERSION_V5_DEFENSIVE)
    monkeypatch.delenv("GOT_NODE6_SHADOW", raising=False)
    node = AggregatorNode(use_mock=True)
    assert node._node6_policy_version == POLICY_VERSION_V2
    assert node._node6_v5_shadow is True


def test_v5_can_switch_effective_core(monkeypatch):
    monkeypatch.setenv("GOT_NODE6_CORE", POLICY_VERSION_V5_DEFENSIVE)
    monkeypatch.setenv("GOT_NODE6_SHADOW", "0")
    node = AggregatorNode(use_mock=True)
    assert node._node6_policy_version == POLICY_VERSION_V5_DEFENSIVE
    assert node._node6_v5_shadow is False


def test_aggregator_v5_result_deletes_shell_and_alerts_holding(monkeypatch):
    monkeypatch.setenv("GOT_NODE6_CORE", POLICY_VERSION_V5_DEFENSIVE)
    monkeypatch.delenv("GOT_NODE6_SHADOW", raising=False)
    node = AggregatorNode(use_mock=True)
    capital, news, sentiment, market, regime, holdings = _inputs()
    result = node._build_v5_result(
        _sector(), capital, news, sentiment, None, market, regime,
        holdings=holdings, as_of=D0,
    )
    assert result.meta["status"] == "ok"
    names = {intel.sector_name for intel in result.intels}
    assert "板块甲" in names
    assert "板块乙" not in names  # veto_shell 硬删
    assert result.watch_alerts and result.watch_alerts[0]["code"] == "000001"


def test_aggregator_v5_live_missing_supply_fails_fast(monkeypatch):
    monkeypatch.setenv("GOT_NODE6_CORE", POLICY_VERSION_V5_DEFENSIVE)
    monkeypatch.setenv("GOT_NODE6_SHADOW", "0")
    node = AggregatorNode(use_mock=True)
    capital, news, sentiment, market, regime, holdings = _inputs()
    with pytest.raises(RuntimeError, match="defensive_supply"):
        node._build_sector_intel_v5(
            _sector(with_supply=False), capital, news, sentiment, None, market, regime,
            holdings=holdings, as_of=D0,
        )
