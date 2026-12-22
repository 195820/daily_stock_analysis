# -*- coding: utf-8 -*-
"""Node 6 v5-defensive 薄壳 run() 冒烟。

覆盖：replay 路径不产生持久化/防御产物、v5 结果拆分（confirmed vs holdings）、
退役字段安全空默认、A6 语义关系为空、mock 输出仍可用。
"""

from __future__ import annotations

import asyncio
from datetime import date
from types import SimpleNamespace

import src.got.nodes.aggregator as agg
from src.got.node6.v5_defensive import V5Result
from src.got.schemas import MarketRegime, SectorIntel


D0 = date(2026, 12, 4)

REGIME = MarketRegime(regime="bull", risk_budget=0.6, macro_overlay="smoke")


def _intel(
    name: str,
    code: str,
    *,
    role: str,
    classification: str,
    confidence: float,
    crowding_tag: str | None = None,
) -> SectorIntel:
    return SectorIntel(
        sector_name=name,
        sector_code=code,
        sector_role=role,
        classification=classification,
        confidence=confidence,
        composite_score=70.0 if classification == "actionable" else 40.0,
        frame_group="测试家族",
        policy_version="v5_defensive",
        reasoning=f"{name}: 测试判定链",
        crowding_tag=crowding_tag,
    )


def _v5_result() -> V5Result:
    # 一条 actionable（主线）+ 一条 watch（持仓角色）→ 验证 holdings 拆分。
    return V5Result(
        intels=[
            _intel(
                "板块甲", "880001", role="mainline", classification="actionable",
                confidence=0.8, crowding_tag="榜单前3",
            ),
            _intel("板块乙", "880002", role="holding", classification="watch", confidence=0.4),
        ],
        watch_alerts=[
            {
                "code": "000001",
                "name": "持仓股",
                "level": "alert",
                "reasons": ["stock_veto_red"],
            },
        ],
        meta={
            "status": "ok",
            "counts": {"actionable": 1, "caution": 0, "watch": 1, "exclude": 0},
            "capital_state_mode": "confirming",
            "capital_coverage": 0.75,
            "capital_degraded": False,
            "verify": {"status": "resonance_confirm", "llm_status": "ok"},
            "woken_dormant": ["板块乙"],
            "soft_downgrade": [],
            "aperture_size": 2,
            "features_size": 2,
            "holdings_size": 1,
            "excluded": {},
        },
        position_limit=0.6,
    )


def _contexts():
    market = SimpleNamespace(position_limit=0.6)
    sector = SimpleNamespace(
        defensive_supply={"stocks": {}}, features=[], sector_tiers={},
    )
    capital = SimpleNamespace(
        status="normal", evidence=None, board_capital_state=None,
    )
    news = SimpleNamespace(
        status="normal", key_risks=["风险A"], macro_events=[], concept_suggestions=[],
    )
    sentiment = SimpleNamespace(status="normal")
    holdings = SimpleNamespace(positions=[SimpleNamespace(symbol="000001", name="持仓股")])
    return market, sector, capital, news, sentiment, holdings


def test_run_replay_builds_v5_unified_context(monkeypatch):
    calls = {"write": [], "payload": []}

    def _fake_build(**kwargs):
        return _v5_result()

    monkeypatch.setattr(agg, "build_v5_defensive", _fake_build)
    monkeypatch.setattr(agg, "compute_market_regime", lambda *args: REGIME)
    monkeypatch.setattr(
        agg, "write_defensive_artifact",
        lambda *args, **kwargs: calls["write"].append((args, kwargs)),
    )
    monkeypatch.setattr(
        agg, "build_artifact_payload",
        lambda *args, **kwargs: calls["payload"].append((args, kwargs)) or {},
    )

    market, sector, capital, news, sentiment, holdings = _contexts()
    node = agg.AggregatorNode(use_mock=False)
    unified = asyncio.run(node.run(
        market, sector, capital, news, sentiment,
        replay_mode=True, run_date=D0, holdings=holdings,
    ))

    # 主产物
    assert unified.node6_policy_version == "v5_defensive"
    assert unified.node6_v3_meta is None
    assert unified.glue_status == "a6_retired"
    assert unified.glue_consumed is False
    assert unified.unified_signal == "bullish"
    assert unified.final_position_limit == 0.6
    assert unified.overall_confidence == 0.8  # 仅 actionable 参与
    assert [i.sector_name for i in unified.confirmed_sectors] == ["板块甲"]
    assert [i.sector_name for i in unified.holdings_intel] == ["板块乙"]
    assert unified.node6_v5_meta["status"] == "ok"
    assert unified.node6_v5_meta["watch_alerts"][0]["level"] == "alert"
    assert {row["code"] for row in unified.board_identity} == {"880001", "880002"}
    assert any("持仓alert" in risk or "stock_veto_red" in risk for risk in unified.key_risks)

    # 退役字段安全空默认
    assert unified.contradictions == []
    assert unified.common_root_cause is None
    assert unified.temporal_inconsistencies == []
    assert unified.ambush_pool == []
    assert unified.ambush_reservoir == []
    assert unified.ambush_veto_log == []
    assert unified.ambush_gate_funnel is None
    assert unified.ambush_reservoir_overflow is None
    assert unified.crowded_families == []
    assert unified.mainline_endurance == []
    assert unified.family_suppression == []
    assert unified.cross_node_signals == []
    assert unified.capital_divergence is None
    assert unified.market_theme is None

    # A6 已退役，语义关系保持空。
    assert node._semantic_relations == {}
    # replay 不落防御产物、不构造 payload。
    assert calls == {"write": [], "payload": []}


def test_node6_reasoning_renders_internal_logic():
    res = _v5_result()
    res.meta["excluded"] = {
        "880101": "negative_catalyst:算力监管趋严; negative_alert:板块A(880101)",
        "880102": "negative_catalyst:算力监管趋严; negative_alert:板块B(880102)",
    }
    text = agg.AggregatorNode._build_reasoning(REGIME, res)

    assert "输入与门控" in text
    assert "排除原因" in text
    assert "- `negative_catalyst:算力监管趋严`: 2" in text
    assert "确认板块明细（1）" in text
    assert "其他候选概览（caution 0 / watch 1）" in text
    assert "板块甲" in text and "板块乙" in text
    assert "判定链:" not in text
    assert "- 热榜热度: 榜单前3" in text
    assert "- 拥挤:" not in text
    assert "持仓告警" in text
    assert "alert 1" in text


def test_mock_output_still_valid():
    node = agg.AggregatorNode(use_mock=True)
    unified = node._mock_output()
    assert unified.node6_policy_version == "v5_defensive"
    assert unified.glue_status == "a6_retired"
    assert len(unified.confirmed_sectors) == 2
    assert unified.confirmed_sectors[0].policy_version == "v5_defensive"
    assert 0.0 <= unified.final_position_limit <= 1.0
