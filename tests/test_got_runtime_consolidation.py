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
