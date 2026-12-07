# -*- coding: utf-8 -*-
"""Stage 2 小池语义核验单测：prompt 约束、白名单解析、标签落盘（零网络、零 LLM）。"""

from __future__ import annotations

import json

from src.got.node6.semantic_verify import (
    REASON_MAX_CHARS,
    VERIFY_LABELS,
    apply_verify_labels,
    build_verify_prompt,
    parse_verify_response,
)

CARDS = [
    {
        "board_code": "880491",
        "board_name": "半导体",
        "semantic_card": (
            "状态:active_core | 位置:MA60+8% | 健康股:12/15 | 派发占比:18%(安全) | "
            "资金:3日连流(Z=+1.2)"
        ),
        "evidence_score": 0.82,
    },
    {
        "board_code": "880552",
        "board_name": "数字概念",
        "semantic_card": (
            "状态:dormant | 位置:MA60+2% | 健康股:5/9 | 派发占比:52%(警戒) | "
            "资金:1日连流(Z=-0.4)"
        ),
        "evidence_score": 0.35,
    },
]


def test_build_verify_prompt_constraints_and_facts():
    prompt = build_verify_prompt(
        CARDS,
        [{"event_id": "ev_1", "title": "利好兑现", "impact_level": "high"}],
        {"zscore_20d": -0.8, "streak_days": 1},
    )

    for label in VERIFY_LABELS:
        assert label in prompt
    assert "880491" in prompt
    assert "880552" in prompt
    # 只读卡片+事件/资金，不输出数值分数/排名
    assert "不要输出数值分数或排名" in prompt
    assert "证据不足" in prompt
    assert str(REASON_MAX_CHARS) in prompt
    # 事实块进入 prompt
    assert "派发占比:52%(警戒)" in prompt
    assert "利好兑现" in prompt
    assert "-0.8" in prompt


def test_parse_verify_response_whitelist_truncate_dedupe():
    long_reason = "一" * 60
    raw = json.dumps(
        {
            "verdicts": [
                {
                    "board_code": "880491",
                    "label": "resonance_confirm",
                    "reason": "逻辑成立",
                },
                {
                    "board_code": "999999",
                    "label": "resonance_confirm",
                    "reason": "未知板块",
                },
                {
                    "board_code": "880491",
                    "label": "logic_divergence_downgrade",
                    "reason": "重复板块",
                },
                {
                    "board_code": "880552",
                    "label": "make_believe",
                    "reason": "非法标签",
                },
                {
                    "board_code": "880552",
                    "label": "mystic_reject",
                    "reason": long_reason,
                },
                {
                    "board_code": "880552",
                    "label": "insufficient_evidence_watch",
                    "reason": "重复标签",
                },
            ]
        },
        ensure_ascii=False,
    )

    verdicts, counters = parse_verify_response(raw, {"880491", "880552"})

    assert verdicts == [
        {"board_code": "880491", "label": "resonance_confirm", "reason": "逻辑成立"},
        {
            "board_code": "880552",
            "label": "mystic_reject",
            "reason": long_reason[:REASON_MAX_CHARS],
        },
    ]
    assert len(verdicts[1]["reason"]) == REASON_MAX_CHARS
    assert counters == {
        "total": 6,
        "kept": 2,
        "code_dropped": 1,
        "label_dropped": 1,
        "duplicate_dropped": 2,
        "reason_truncated": 1,
    }


def test_parse_verify_response_malformed_is_safe():
    for raw in ("not json", "", "{broken", json.dumps({"wrong": []})):
        verdicts, counters = parse_verify_response(raw, {"880491"})
        assert verdicts == []
        assert "error" in counters


def test_parse_verify_response_accepts_json_fence():
    raw = (
        "```json\n"
        + json.dumps(
            {
                "verdicts": [
                    {
                        "board_code": "880491",
                        "label": "insufficient_evidence_watch",
                        "reason": "卡片信息不足",
                    }
                ]
            },
            ensure_ascii=False,
        )
        + "\n```"
    )

    verdicts, counters = parse_verify_response(raw, {"880491"})

    assert verdicts == [
        {
            "board_code": "880491",
            "label": "insufficient_evidence_watch",
            "reason": "卡片信息不足",
        }
    ]
    assert counters["kept"] == 1
    assert "error" not in counters


def test_apply_verify_labels_mapping_and_summary_counts():
    actionable = ["880491", "880552", "880600", "880601", "880602"]
    verdicts = [
        {"board_code": "880491", "label": "resonance_confirm"},
        {"board_code": "880552", "label": "logic_divergence_downgrade"},
        {"board_code": "880600", "label": "mystic_reject"},
        {"board_code": "880601", "label": "insufficient_evidence_watch"},
        {"board_code": "777777", "label": "mystic_reject"},  # 不在 actionable 池，忽略
    ]

    mapping, summary = apply_verify_labels(actionable, verdicts)

    assert mapping == {
        "880491": "actionable",
        "880552": "caution",
        "880600": "caution",
        "880601": "actionable",  # 证据不足：保持 actionable，仅记 watch
        "880602": "actionable",  # 无判定：默认 actionable
    }
    assert summary["n"] == 5
    assert summary["actionable"] == 3
    assert summary["caution"] == 2
    assert summary["watch"] == 1
    assert summary["watch_codes"] == ["880601"]
    assert summary["labels"] == {
        "resonance_confirm": 1,
        "logic_divergence_downgrade": 1,
        "mystic_reject": 1,
        "insufficient_evidence_watch": 1,
    }
