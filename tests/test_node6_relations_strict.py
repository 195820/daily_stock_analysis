# -*- coding: utf-8 -*-
"""Stage 2 relations-only 加固单测：严格提示词、分段、置信度过滤（零网络、零 LLM）。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from src.got.node6.recall import (
    RELATIONS_BATCH_EVENTS,
    RELATIONS_MAX_TOKENS,
    RELATIONS_MIN_CONFIDENCE,
    build_relations_prompt,
    parse_relations,
    plan_relations_batches,
)


def _event(event_id: str, confidence: float, title: str) -> SimpleNamespace:
    return SimpleNamespace(
        event_id=event_id,
        event_date="2026-12-05",
        event_type="policy",
        title=title,
        sector="半导体",
        impact_level="high",
        direction="positive",
        confidence=confidence,
        source="cailian",
        source_news=title,
        affected_sectors=["半导体"],
    )


def _news(events: list) -> SimpleNamespace:
    return SimpleNamespace(
        catalyst_calendar=SimpleNamespace(events=events),
        major_events=[],
    )


def _capital() -> SimpleNamespace:
    return SimpleNamespace(
        evidence=SimpleNamespace(sector_flow={"sector_flow_all_3d": {"半导体": 3.2}}),
        institutional_score=0.6,
    )


def _sentiment() -> SimpleNamespace:
    return SimpleNamespace(
        overall_sentiment="neutral",
        sentiment_score=0.5,
        sentiment_stage="neutral",
        forum_mood="",
        market_temperature=0.5,
        fear_greed_index=0.5,
        news_drift="neutral",
        hot_topics=[],
    )


def _universe(n: int = 80) -> dict:
    return {f"88{i:04d}": {"code": f"88{i:04d}", "name": f"板块{i}"} for i in range(n)}


def _prompt(universe, events, **kwargs) -> str:
    return build_relations_prompt(
        universe, _news(events), _capital(), _sentiment(), **kwargs
    )


def test_stage2_constants_frozen():
    assert RELATIONS_MAX_TOKENS == 8000
    assert RELATIONS_BATCH_EVENTS == 40
    assert RELATIONS_MIN_CONFIDENCE == pytest.approx(0.70)


def test_strict_prompt_contains_hardening_rules_and_default_cap():
    universe = _universe(80)
    events = [
        _event("ev_hi", 0.90, "先进封装订单落地"),
        _event("ev_eq", 0.70, "恰等于阈值事件"),
        _event("ev_lo", 0.65, "低置信传闻"),
    ]

    prompt = _prompt(universe, events, strict=True)

    # 高置信 / 传导链长度 / 玄学剔除 / 仅 relations 四条硬规则
    assert "confidence >= 0.70" in prompt
    assert "30 个汉字" in prompt
    assert "玄学" in prompt
    assert "无产业逻辑" in prompt
    assert '"relations"' in prompt
    # 显式禁止 strengths/narrative 等非 relations 输出，且输出 schema 不含这些块
    assert "禁止输出 strengths" in prompt
    assert "narrative" in prompt
    assert '"strengths"' not in prompt
    assert '"narrative"' not in prompt
    # 缺省条数 = min(60, max(10, 80 // 8)) = 10
    assert "最多输出 10 条 relations" in prompt
    # 低于阈值的催化事件不进入 strict 输入块，恰等于阈值则保留
    assert "先进封装订单落地" in prompt
    assert "恰等于阈值事件" in prompt
    assert "低置信传闻" not in prompt


def test_strict_prompt_cap_60_and_override():
    events = [_event("ev_hi", 0.90, "先进封装订单落地")]
    big_universe = _universe(1000)  # 1000 // 8 = 125 → 封顶 60
    assert "最多输出 60 条 relations" in _prompt(big_universe, events, strict=True)

    small_universe = _universe(40)  # 40 // 8 = 5 → max(10, 5) = 10
    assert "最多输出 10 条 relations" in _prompt(small_universe, events, strict=True)

    assert "最多输出 7 条 relations" in _prompt(
        _universe(80), events, strict=True, max_relations=7
    )


def test_strict_prompt_differs_from_legacy_and_legacy_is_byte_compatible():
    universe = _universe(80)
    events = [_event("ev_hi", 0.90, "先进封装订单落地")]

    legacy = _prompt(universe, events)
    strict = _prompt(universe, events, strict=True)

    assert legacy != strict
    assert "confidence >= 0.70" not in legacy
    assert "30 个汉字" not in legacy
    # 非 strict 模式下 max_relations 必须被忽略，输出与旧实现逐字节一致
    assert _prompt(universe, events, max_relations=3) == legacy
    assert _prompt(universe, events, strict=False, max_relations=3) == legacy


def test_plan_relations_batches_deterministic_and_order_preserving():
    events = [{"i": i} for i in range(95)]

    chunks = plan_relations_batches(events)

    assert [len(chunk) for chunk in chunks] == [40, 40, 15]
    assert [item["i"] for chunk in chunks for item in chunk] == list(range(95))
    assert plan_relations_batches(events) == chunks
    assert plan_relations_batches([]) == []
    with pytest.raises(ValueError):
        plan_relations_batches(events, max_events=0)


def _relation(
    event_id: str,
    confidence: float,
    *,
    board_code: str = "880491",
    evidence: tuple[str, ...] = ("ev_ok",),
    path: tuple[str, ...] = ("公司A", "半导体"),
) -> dict:
    return {
        "event_id": event_id,
        "board_code": board_code,
        "strength": 0.6,
        "direction": "positive",
        "confidence": confidence,
        "propagation_path": list(path),
        "evidence_ids": list(evidence),
    }


def test_parse_relations_confidence_filter_and_legacy_default():
    universe = {"880491": {"code": "880491", "name": "半导体"}}
    closure = {"ev_ok"}
    raw = json.dumps(
        {
            "relations": [
                _relation("ev_a", 0.90),
                _relation("ev_b", 0.70),  # 恰好等于阈值 → 保留
                _relation("ev_c", 0.50),
                _relation("ev_d", 0.95, evidence=()),  # 无证据 → clamp 0.5 → 丢弃
            ]
        },
        ensure_ascii=False,
    )

    kept, counters = parse_relations(raw, universe, closure, min_confidence=0.70)

    assert [relation["event_id"] for relation in kept] == ["ev_a", "ev_b"]
    assert counters["confidence_dropped"] == 2
    assert counters["n_out"] == 2

    # 默认 min_confidence=0 时行为与旧实现一致，且不新增 counter 键
    legacy, legacy_counters = parse_relations(raw, universe, closure)
    assert [relation["event_id"] for relation in legacy] == [
        "ev_a",
        "ev_b",
        "ev_c",
        "ev_d",
    ]
    assert legacy_counters == {
        "board_total": 4,
        "board_dropped": 0,
        "evidence_dropped": 0,
        "n_out": 4,
    }
