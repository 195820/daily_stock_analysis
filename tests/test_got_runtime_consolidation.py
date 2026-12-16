# -*- coding: utf-8 -*-
"""Consolidation behavior tests: event identity and catalyst alignment."""

from __future__ import annotations

import asyncio
import json
from datetime import date
from types import SimpleNamespace

from src.got.nodes.aggregator import AggregatorNode
from src.got.nodes.news_analysis import NewsAnalysisNode
from src.got.schemas import CatalystEvent


def _major_event(title, event_id=None):
    return SimpleNamespace(
        event_id=event_id, title=title, summary=title,
        impact_level="high", sentiment="positive",
        affected_sectors=["半导体"], affected_stocks=[],
    )


def test_major_event_id_prefers_persisted_identity():
    assert AggregatorNode._major_event_id(_major_event("x", "abc123")) == "abc123"
    fallback = AggregatorNode._major_event_id(_major_event("x"))
    assert fallback.startswith("major_")


def test_news_id_is_stable_and_rescue_independent():
    node = NewsAnalysisNode(use_mock=True)
    as_of = date(2026, 10, 29)
    first = node._generate_event_id("标题 A", "cls", as_of)
    second = node._generate_event_id("标题  A", "cls", as_of)
    assert first == second  # normalize_title 去空白
    assert first != node._generate_event_id("标题 A", "cls", date(2026, 10, 30))

    events = [
        SimpleNamespace(event_id=None, title="事件一", source_type="cls"),
        SimpleNamespace(event_id="keep", title="事件二", source_type="cls"),
    ]
    node._assign_stable_event_ids(events, as_of)
    assert events[0].event_id == node._generate_event_id("事件一", "cls", as_of)
    assert events[1].event_id == "keep"


def test_node4_analysis_has_no_concept_or_risk_llm(monkeypatch):
    node = NewsAnalysisNode(use_mock=True)
    calls = []

    def fake_call(prompt, *, temperature, max_tokens, task_id="node4.llm", max_retries=3):
        calls.append(task_id)
        if task_id == "node4.title_shortlist":
            return json.dumps({"selected": [{"index": 1}]})
        return json.dumps({"events": []})

    monkeypatch.setattr(node, "_call_llm", fake_call)
    asyncio.run(node._analyze_with_llm([{"title": "news", "snippet": "s"}]))
    assert calls == ["node4.title_shortlist", "node4.event_extraction"]
    assert not any("concept" in c or "risk" in c for c in calls)


def test_logical_narrative_dedupe_keeps_earliest():
    from src.got.catalyst_calendar import CatalystCalendarBuilder

    builder = CatalystCalendarBuilder()
    base = date(2026, 10, 29)
    e1 = CatalystEvent(
        event_id="a", event_date=base, event_type="narrative", title="t1",
        sector="半导体", source="llm_narrative", source_news="同一新闻",
    )
    e2 = CatalystEvent(
        event_id="b", event_date=date(2026, 10, 30), event_type="narrative", title="t1",
        sector="半导体", source="llm_narrative", source_news="同一新闻",
    )
    other = CatalystEvent(
        event_id="c", event_date=date(2026, 10, 30), event_type="narrative", title="t2",
        sector="半导体", source="llm_narrative", source_news="另一新闻",
    )
    kept = builder._dedupe_logical_narrative_events([e1, e2, other], base)
    assert [e.event_date for e in kept if e.event_id in ("a", "b")] == [base]
    assert any(e.event_id == "c" for e in kept)


def test_macro_alignment_keeps_deterministic_fanout():
    from src.got.catalyst_calendar import CatalystCalendarBuilder

    builder = CatalystCalendarBuilder()
    macro = CatalystEvent(
        event_id="m", event_date=date(2026, 10, 30), event_type="macro",
        title="PMI", sector="有色", source="macro_rule", affected_sectors=["有色"],
    )
    narrative = CatalystEvent(
        event_id="n", event_date=date(2026, 10, 30), event_type="narrative",
        title="n", sector="半导体", source="llm_narrative", affected_sectors=[],
    )
    result = builder._align_macro_rule_events([macro, narrative], {"有色", "贵金属"})
    assert "有色" in macro.affected_sectors
    assert narrative.affected_sectors == []  # 叙事扇出归 A6，不在此处解释


def test_screener_uses_relations_and_flags_missing(monkeypatch):
    from src.services.stock_screener import StockScreenerPipeline

    pipeline = StockScreenerPipeline.__new__(StockScreenerPipeline)
    monkeypatch.setattr(pipeline, "_get_all_sector_names", lambda ctx: {"半导体", "银行", "煤炭"})
    news = {"major_events": [{"title": "t", "affected_sectors": ["煤炭"], "sentiment": "positive", "impact_level": "high"}]}
    got = {"semantic_relations": {
        "半导体": {"signal": 0.5}, "银行": {"signal": -0.4},
    }}
    candidates = [
        {"code": "1", "sector": "半导体"},
        {"code": "2", "sector": "银行"},
        {"code": "3", "sector": "煤炭"},
    ]
    scores, avail = pipeline._score_news(candidates, news, {}, got_context=got)
    assert scores["1"] == 70.0
    assert scores["2"] == 16.0
    assert scores["3"] == 100.0  # fallback 子串匹配仍给分
    assert avail["1"] is True and avail["2"] is True
    assert avail["3"] is False
    assert candidates[2]["news_relation_missing"] is True


class _CapturingRunNode:
    def __init__(self, result):
        self.result = result
        self.kwargs = None

    async def run(self, **kwargs):
        self.kwargs = kwargs
        return self.result


def test_orchestrator_tech_path_forwards_business_date_and_bar_complete():
    from src.got.orchestrator import GOTOrchestrator

    orch = GOTOrchestrator.__new__(GOTOrchestrator)
    market_ctx = SimpleNamespace(tech_growth=SimpleNamespace(trend="bullish"))
    sector_ctx = SimpleNamespace(status="ok", features=[], candidate_universe=[])
    capital_ctx = SimpleNamespace(institutional_attitude="neutral")
    orch.market_node = _CapturingRunNode(market_ctx)
    orch.sector_node = _CapturingRunNode(sector_ctx)
    orch.capital_node = _CapturingRunNode(capital_ctx)
    holdings = SimpleNamespace(status="ok")
    day = date(2026, 12, 8)

    result = asyncio.run(
        orch._run_tech_path(holdings, target_date=day, bar_complete=False)
    )

    assert result == (market_ctx, sector_ctx, capital_ctx)
    assert orch.market_node.kwargs == {"as_of": day, "bar_complete": False}
    assert orch.sector_node.kwargs == {
        "market_context": market_ctx,
        "holdings": holdings,
        "as_of": day,
        "bar_complete": False,
    }
    assert orch.capital_node.kwargs == {
        "market_context": market_ctx,
        "sector_context": sector_ctx,
        "holdings": holdings,
    }


def test_orchestrator_run_forwards_target_date_to_tech_path(monkeypatch):
    from src.got import orchestrator as orchestrator_module
    from src.got.orchestrator import GOTOrchestrator

    day = date(2026, 12, 8)
    captured = {}
    orch = GOTOrchestrator.__new__(GOTOrchestrator)
    orch.use_mock = True
    orch.got_runtime = None
    for attr in (
        "market_node", "sector_node", "capital_node", "news_node", "sentiment_node",
    ):
        setattr(orch, attr, SimpleNamespace())

    market_ctx, sector_ctx, capital_ctx = SimpleNamespace(), SimpleNamespace(), SimpleNamespace()
    news_ctx, sentiment_ctx = SimpleNamespace(), SimpleNamespace()
    unified = SimpleNamespace(unified_signal="neutral")

    async def _tech_path(holdings=None, target_date=None, bar_complete=True):
        captured["target_date"] = target_date
        captured["bar_complete"] = bar_complete
        return market_ctx, sector_ctx, capital_ctx

    async def _data_path(bar_complete=True, as_of=None, holdings_ctx=None):
        return news_ctx, sentiment_ctx

    class _AggregatorStub:
        async def run(self, **kwargs):
            return unified

    orch._run_tech_path = _tech_path
    orch._run_data_path = _data_path
    orch.aggregator = _AggregatorStub()
    monkeypatch.setattr(orchestrator_module, "_is_bar_complete", lambda d, now: False)

    result = asyncio.run(orch.run(check_date=day))

    assert result is unified
    assert captured == {"target_date": day, "bar_complete": False}


def test_node2_run_propagates_business_date_and_bar_complete(monkeypatch):
    from src.got.node2 import engine as engine_module
    from src.got.node2.engine import SectorAnalysisNode
    from src.got.schemas import (
        MarketContext,
        KeyLevels,
        Node2Diagnostics,
        RegimeMetadata,
        Signal,
        StyleSignal,
        TechGrowthSignal,
        TimeframeGOTResult,
        TimeframeSignals,
    )

    monkeypatch.delenv("GOT_DEFENSIVE_SUPPLY_DATE", raising=False)
    monkeypatch.delenv("GOT_NODE2_TIER_DATE", raising=False)

    day = date(2026, 12, 12)
    node = SectorAnalysisNode(use_mock=False)
    calls = {}

    klines = []
    for i in range(60):
        close = 12.0 if i == 59 else 10.0
        klines.append({
            "date": f"2026-01-{i + 1:02d}" if i < 31 else f"2026-02-{i - 30:02d}",
            "open": close - 0.02, "high": close + 0.05, "low": close - 0.05,
            "close": close, "volume": 1_000_000 + i, "amount": 1_000_000.0,
            "up_count": 60, "down_count": 40,
        })
    sectors_raw = [{
        "code": "BK0001", "name": "测试板块", "klines": klines,
        "up_count": 60, "down_count": 40, "today_change": 1.0,
    }]
    market_ctx = MarketContext(
        tech_growth=TechGrowthSignal(
            trend="bullish", score=0.6,
            signals=TimeframeSignals(
                short_term=Signal(trend="bullish", score=0.5),
                medium_term=Signal(trend="bullish", score=0.5),
                long_term=Signal(trend="bullish", score=0.5),
            ),
            timeframe_got=TimeframeGOTResult(unified_trend="bullish", unified_score=0.6),
            regime_metadata=RegimeMetadata(
                adx_value=25.0, regime="trending", volatility_regime="normal",
            ),
        ),
        mid_small_cap=StyleSignal(
            trend="bullish", score=0.5,
            signals=TimeframeSignals(
                short_term=Signal(trend="bullish", score=0.5),
                medium_term=Signal(trend="bullish", score=0.5),
                long_term=Signal(trend="bullish", score=0.5),
            ),
        ),
        large_cap=StyleSignal(
            trend="bullish", score=0.5,
            signals=TimeframeSignals(
                short_term=Signal(trend="bullish", score=0.5),
                medium_term=Signal(trend="bullish", score=0.5),
                long_term=Signal(trend="bullish", score=0.5),
            ),
        ),
        position_limit=0.6, confidence=0.7, key_levels=KeyLevels(),
    )

    async def _fetch_ths_hot_sectors():
        return {}

    async def _fetch_sector_data(quality):
        return sectors_raw

    async def _fetch_industry(quality):
        return []

    async def _track_holdings(**kwargs):
        return [], None

    def _load_all(sectors, as_of=None):
        calls["load_as_of"] = as_of
        return {}

    def _ensure_calendar(anchors, trade_date):
        calls["calendar_date"] = trade_date
        return [trade_date]

    def _prefetch(sectors, prev_trends):
        return None

    def _build_theme_families(analyzed, raw):
        return []

    def _build_diagnostics(*args, **kwargs):
        return Node2Diagnostics()

    def _save_trends(sectors, lifecycle_override=None, as_of=None, bar_complete=True):
        calls["save_as_of"] = as_of
        calls["save_bar_complete"] = bar_complete

    async def _family_embed(boards, run_date, **kwargs):
        calls["embed_date"] = run_date
        return {"mode": "off"}

    def _load_supply(run_date, *args, **kwargs):
        calls["supply_date"] = run_date
        return None

    original_build = engine_module.build_lifecycle_evidence
    captured_evidence = []

    def _capture_build(trade_date, bar_complete=True, **kwargs):
        captured_evidence.append((trade_date, bar_complete))
        return original_build(trade_date, bar_complete=bar_complete, **kwargs)

    monkeypatch.setattr(node, "_fetch_ths_hot_sectors", _fetch_ths_hot_sectors)
    monkeypatch.setattr(node, "_fetch_sector_data", _fetch_sector_data)
    monkeypatch.setattr(node, "_load_all_sector_trends", _load_all)
    monkeypatch.setattr(node, "_ensure_lifecycle_calendar", _ensure_calendar)
    monkeypatch.setattr(node, "_prefetch_constituent_stats", _prefetch)
    monkeypatch.setattr(node, "_build_theme_families", _build_theme_families)
    monkeypatch.setattr(node, "_detect_family_crowding", lambda analyzed: [])
    monkeypatch.setattr(
        node, "_build_candidate_universe",
        lambda analyzed, bars, **kwargs: [],
    )
    monkeypatch.setattr(node, "_fetch_and_score_industry_boards", _fetch_industry)
    monkeypatch.setattr(node, "_track_holdings_sectors", _track_holdings)
    monkeypatch.setattr(node, "_build_diagnostics", _build_diagnostics)
    monkeypatch.setattr(node, "_save_sector_trends", _save_trends)
    monkeypatch.setattr(
        "src.got.node2.defensive_supply.load_supply_snapshot", _load_supply,
    )
    monkeypatch.setattr(
        engine_module.family_embed, "resolve_family_overrides", _family_embed,
    )
    monkeypatch.setattr(
        engine_module, "build_lifecycle_evidence", _capture_build,
    )

    result = asyncio.run(
        node.run(market_ctx, as_of=day, bar_complete=False)
    )

    assert result.features
    assert calls["load_as_of"] == day
    assert calls["calendar_date"] == day
    assert calls["supply_date"] == day
    assert calls["embed_date"] == day
    assert calls["save_as_of"] == day
    assert calls["save_bar_complete"] is False
    assert len(captured_evidence) == 2
    assert all(item == (day, False) for item in captured_evidence)
