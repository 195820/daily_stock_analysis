# -*- coding: utf-8 -*-
"""影子模式观测段（reasoning.md 末尾）渲染测试。

当前只渲染生效中的观测/影子线：主题观察账本 trace、持仓数据供给、Node 7 持仓 LLM 复核影子。
已退役的历史影子线不再渲染。
"""
from __future__ import annotations

from datetime import date

from src.got.archive import (
    SHADOW_SECTION_TITLE,
    _render_shadow_holdings_llm_review,
    _render_shadow_section,
)


def _theme_watch_shadow(as_of: str = "2026-12-12") -> dict:
    return {
        "as_of": as_of,
        "observation_count": 2,
        "watch_count": 1,
        "dropped_count": 0,
        "entries": [
            {
                "board_code": "880550",
                "board_name": "PCB概念",
                "age_days": 3,
                "strength": 0.72,
                "status": "active",
                "in_active_output": True,
                "in_ambush_output": False,
                "in_near_miss_output": False,
                "in_top_output": True,
            }
        ],
    }


def _holdings_supply() -> dict:
    return {
        "coverage": {
            "wishes": ["半导体"],
            "covered": ["半导体"],
            "tracked": [],
            "missing": [],
            "status": "ok",
        },
        "flow": {"hit_count": 1, "wishes": ["半导体"]},
        "intel": [
            {
                "name": "半导体",
                "lifecycle": "expansion",
                "day": 5,
                "strength": 66,
            }
        ],
    }


def _holdings_llm_review() -> dict:
    return {
        "mode": "shadow",
        "enabled": True,
        "reviewed": 2,
        "skipped_reason": "",
        "items": [
            {
                "symbol": "600519",
                "name": "贵州茅台",
                "alert_level": "reduce",
                "deterministic_action": "REDUCE",
                "shadow_action": "HOLD",
                "shadow_reason": "安全垫足够",
                "error": None,
            },
            {
                "symbol": "000001",
                "name": "000001",
                "alert_level": "alert",
                "deterministic_action": "EXIT",
                "shadow_action": None,
                "shadow_reason": "",
                "error": "timeout",
            },
        ],
        "note": "纯影子：仅留痕供前瞻审计，不改变 allocation/持仓处置",
    }


def test_shadow_section_renders_only_current_lines() -> None:
    text = "\n".join(
        _render_shadow_section(
            unified={
                "theme_watch_shadow": _theme_watch_shadow(),
                "conflict_summary_shadow": {"conflict_type": "none"},
            },
            holdings_supply=_holdings_supply(),
            holdings_llm_review_shadow=_holdings_llm_review(),
            run_date=date(2026, 12, 12),
        )
    )
    assert SHADOW_SECTION_TITLE in text
    assert "主题观察提醒" in text and "PCB概念" in text and "active,top" in text
    assert "持仓数据供给" in text and "半导体" in text
    assert "持仓 LLM 复核影子" in text
    assert "贵州茅台" in text and "HOLD" in text and "安全垫足够" in text
    assert "错误 `timeout`" in text
    # 旧版已退役影子线不再披露
    for legacy in ("3b 分歧摘要", "4.1 超限减仓", "GATE-1", "T1-H", "A6 glue"):
        assert legacy not in text


def test_theme_watch_stale_date_note_and_empty_inputs() -> None:
    text = "\n".join(
        _render_shadow_section(
            unified={"theme_watch_shadow": _theme_watch_shadow(as_of="2026-12-11")},
            run_date=date(2026, 12, 12),
        )
    )
    assert "T-1 或更早" in text
    empty = "\n".join(_render_shadow_section(unified={}))
    assert SHADOW_SECTION_TITLE in empty
    assert "持仓数据供给" not in empty
    assert "**持仓 LLM 复核影子**" not in empty


def test_holdings_supply_renders_capital_card_for_current_schema() -> None:
    text = "\n".join(
        _render_shadow_section(
            holdings_supply={
                "intel": [
                    {
                        "name": "白酒概念",
                        "capital_phase": "silent",
                        "capital_card": "阶段:静默 | 流动:3日蓄水(占比P93) | 净流:Z=-0.98",
                        "lifecycle": None,
                        "strength": 0.0,
                    }
                ]
            }
        )
    )
    assert "白酒概念(阶段:静默 | 流动:3日蓄水(占比P93) | 净流:Z=-0.98)" in text
    assert "无phase" not in text


def test_holdings_supply_renders_explicit_no_flow_line() -> None:
    text = "\n".join(
        _render_shadow_section(
            holdings_supply={
                "coverage": {"wishes": [], "covered": [], "tracked": [], "missing": []},
                "flow": None,
            }
        )
    )
    assert "- Node 3 资金流索引：无持仓诉求 / open thesis 缺失" in text
    assert "命中 0/0" not in text
    assert "持仓资金告警" not in text


def test_holdings_supply_renders_flow_alerts_separately() -> None:
    text = "\n".join(
        _render_shadow_section(
            holdings_supply={
                "flow": {"hit_count": 1, "wishes": ["半导体"]},
                "flow_alerts": [
                    {
                        "symbol": "600000",
                        "name": "测试股",
                        "board_name": "半导体",
                        "trigger": "board_fading",
                    },
                    {
                        "symbol": "600001",
                        "name": "测试股2",
                        "board_name": "消费",
                        "trigger": "distributing_divergence",
                    },
                ],
            }
        )
    )
    assert "Node 3 资金流索引：命中 1/1 个持仓板块" in text
    assert "- Node 3 持仓资金告警 2 条：半导体、消费" in text
    assert "2/1" not in text


def test_holdings_supply_intel_over_eight_shows_explicit_cap() -> None:
    intel = [
        {"name": f"板块{i}", "capital_phase": "probing", "strength": 50.0}
        for i in range(10)
    ]
    text = "\n".join(_render_shadow_section(holdings_supply={"intel": intel}))
    assert "Node 6 持仓专属情报 10 个：" in text
    assert "（展示 8/10）" in text
    assert "板块7(阶段:probing)" in text
    assert "板块8(" not in text


def test_holdings_llm_review_disabled_or_missing_returns_empty() -> None:
    assert _render_shadow_holdings_llm_review(None) == []
    assert _render_shadow_holdings_llm_review({"mode": "shadow", "enabled": False}) == []
