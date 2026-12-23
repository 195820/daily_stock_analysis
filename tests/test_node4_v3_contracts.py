# -*- coding: utf-8 -*-
"""Node 4 v3.0 Phase 0 契约字段回归（默认值隔离 + 持仓主驱动板注入）。"""

from __future__ import annotations

from types import SimpleNamespace

from src.got import holdings_context
from src.got.schemas import CatalystEvent, HoldingBrief, HoldingsContext, NewsContext


def test_news_context_old_constructor_and_v3_defaults_isolated():
    a = NewsContext(overall_impact="neutral", impact_score=0.0)
    b = NewsContext(overall_impact="positive", impact_score=0.5)

    assert a.feed_diagnostics == {}
    assert a.fast_catalysts == []
    assert a.slow_burn_radar == []
    assert a.commodity_snapshot == {}
    assert a.macro_only_cluster_ids == []
    assert a.macro_only_normalized_titles == []
    assert a.node4_v3_meta is None

    a.feed_diagnostics["x"] = 1
    a.fast_catalysts.append({"title": "t"})
    a.slow_burn_radar.append({"id": "c"})
    a.commodity_snapshot["gold"] = 1
    a.macro_only_cluster_ids.append("c1")
    a.macro_only_normalized_titles.append("宏观标题")

    assert b.feed_diagnostics == {}
    assert b.fast_catalysts == []
    assert b.slow_burn_radar == []
    assert b.commodity_snapshot == {}
    assert b.macro_only_cluster_ids == []
    assert b.macro_only_normalized_titles == []
    assert b.node4_v3_meta is None


def test_catalyst_event_and_holding_brief_v3_defaults():
    ev = CatalystEvent(
        event_id="e1",
        event_date="2026-12-22",
        event_type="earnings",
        title="t",
        sector="s",
        source="macro_rule",
    )
    assert ev.is_scheduled is False
    assert ev.is_quantified is False
    assert ev.schedule_basis == ""
    assert ev.last_matched_cluster_id is None
    assert ev.matched_evidence_ids == []

    brief = HoldingBrief(symbol="600519")
    assert brief.primary_board_code == ""

    ctx = HoldingsContext()
    assert ctx.primary_board_coverage == {}


def _patch_io(monkeypatch, raw_positions):
    monkeypatch.setattr(holdings_context, "_merge_positions", lambda snapshot: list(raw_positions))
    monkeypatch.setattr(holdings_context, "_board_code_index", lambda as_of: {})
    logger_info = []
    monkeypatch.setattr(holdings_context.logger, "info", lambda *a, **k: logger_info.append(a))
    return logger_info


def test_build_holdings_context_injects_primary_board_and_coverage(monkeypatch):
    raw = [
        {"symbol": "600519", "name": "贵州茅台", "quantity": 100, "avg_cost": 10.0},
        {"symbol": "000001", "name": "平安银行", "quantity": 200, "avg_cost": 5.0},
    ]
    _patch_io(monkeypatch, raw)
    theses = {
        "600519": SimpleNamespace(
            sector_name="白酒",
            catalyst_event_id="cat1",
            primary_board_code="BK001",
        ),
        "000001": SimpleNamespace(
            sector_name="银行",
            catalyst_event_id="",
            primary_board_code=None,
        ),
    }
    monkeypatch.setattr(
        holdings_context, "_load_theses", lambda symbols, session=None: theses
    )

    ctx = holdings_context.build_holdings_context(portfolio={"accounts": []})

    assert ctx.status == "normal"
    by_symbol = {p.symbol: p for p in ctx.positions}
    assert by_symbol["600519"].primary_board_code == "BK001"
    assert by_symbol["000001"].primary_board_code == ""
    assert ctx.primary_board_coverage == {
        "positions_total": 2,
        "primary_board_present": 1,
        "coverage": 0.5,
    }


def test_build_holdings_context_without_thesis_keeps_empty_primary_board(monkeypatch):
    raw = [{"symbol": "300750", "name": "宁德时代"}]
    _patch_io(monkeypatch, raw)
    monkeypatch.setattr(
        holdings_context, "_load_theses", lambda symbols, session=None: {}
    )

    ctx = holdings_context.build_holdings_context(portfolio={"accounts": []})

    assert ctx.positions[0].primary_board_code == ""
    assert ctx.positions[0].entry_source == "none"
    assert ctx.primary_board_coverage == {
        "positions_total": 1,
        "primary_board_present": 0,
        "coverage": 0.0,
    }
