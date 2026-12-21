# -*- coding: utf-8 -*-
"""Stage 2 小池语义核验单测：双卡 prompt、证据闭包解析、严格 Fail-Closed 落盘。"""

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
        "tech_supply_card": "状态:active_core | 位置:MA60+8% | 派发占比:18%(安全)",
        "capital_game_card": "相位:confirming | 3日连流(Z=+1.2)",
        "event_timeline": [
            {"date": "2026-12-08", "title": "国产替代招标落地"},
        ],
        "crowding": {"level": "low", "pct": 0.2},
    },
    {
        "board_code": "880552",
        "board_name": "数字概念",
        "tech_supply_card": "状态:dormant | 派发占比:52%(警戒)",
        "capital_game_card": "相位:fading | 1日连流(Z=-0.4)",
        "event_timeline": [],
        "crowding": {"level": "high", "pct": 0.85},
    },
]

EVENTS = [
    {"event_id": "ev_1", "title": "利好兑现", "impact_level": "high"},
]
CAPITAL = {"zscore_20d": -0.8, "streak_days": 1}
MIGRATION = {
    "style": "科技",
    "top_inflow": [{"code": "880491", "delta_5d": 0.12}],
    "top_outflow": [{"code": "880552", "delta_5d": -0.08}],
}
EVIDENCE = [
    {"evidence_id": "ledger:101", "title": "半导体招标落地", "source": "announcement"},
    {"evidence_id": "push:202", "title": "数字概念降温", "source": "news"},
]


def _raw(verdicts: list[dict]) -> str:
    return json.dumps({"verdicts": verdicts}, ensure_ascii=False)


def test_build_verify_prompt_dual_cards_migration_and_evidence_index():
    prompt = build_verify_prompt(CARDS, EVENTS, CAPITAL, MIGRATION, EVIDENCE)

    for label in VERIFY_LABELS:
        assert label in prompt
    assert "880491" in prompt
    assert "880552" in prompt
    # 双卡并列，不互相覆盖
    assert "tech_supply_card" in prompt
    assert "capital_game_card" in prompt
    assert "派发占比:52%(警戒)" in prompt
    assert "相位:confirming" in prompt
    assert "国产替代招标落地" in prompt
    # 全局迁移摘要
    assert "migration_summary" in prompt
    assert "top_inflow" in prompt
    assert "科技" in prompt
    # 证据索引逐条列出 ID / 标题 / 来源，并要求 verdict 闭包
    assert "ledger:101" in prompt
    assert "push:202" in prompt
    assert "半导体招标落地" in prompt
    assert "来源: announcement" in prompt
    assert "evidence_ids 必须是该列表的子集" in prompt
    # 只读事实，不输出数值分数/排名
    assert "不要输出数值分数或排名" in prompt
    assert "证据不足" in prompt
    assert str(REASON_MAX_CHARS) in prompt
    assert "-0.8" in prompt


def test_build_verify_prompt_accepts_legacy_three_positional_args():
    prompt = build_verify_prompt(CARDS, EVENTS, CAPITAL)
    assert "880491" in prompt
    assert "tech_supply_card" in prompt
    assert "（无）" in prompt  # 无迁移摘要 / 无证据索引
    assert "evidence_ids 输出空列表" in prompt


def test_parse_verify_response_whitelist_truncate_dedupe_and_evidence():
    long_reason = "一" * 60
    raw = _raw(
        [
            {
                "board_code": "880491",
                "label": "resonance_confirm",
                "evidence_ids": ["ledger:101", "bogus:9"],
                "reason": "逻辑成立",
            },
            {
                "board_code": "999999",
                "label": "resonance_confirm",
                "evidence_ids": ["ledger:101"],
                "reason": "未知板块",
            },
            {
                "board_code": "880491",
                "label": "logic_divergence_downgrade",
                "evidence_ids": ["ledger:101"],
                "reason": "重复板块",
            },
            {
                "board_code": "880552",
                "label": "make_believe",
                "evidence_ids": ["push:202"],
                "reason": "非法标签",
            },
            {
                "board_code": "880552",
                "label": "mystic_reject",
                "evidence_ids": "push:202",
                "reason": long_reason,
            },
            {
                "board_code": "880552",
                "label": "insufficient_evidence_watch",
                "evidence_ids": [],
                "reason": "重复板块",
            },
        ]
    )

    verdicts, counters = parse_verify_response(
        raw, {"880491", "880552"}, {"ledger:101", "push:202"}
    )

    assert verdicts == [
        {
            "board_code": "880491",
            "label": "resonance_confirm",
            "evidence_ids": ["ledger:101"],
            "reason": "逻辑成立",
        },
        {
            "board_code": "880552",
            "label": "mystic_reject",
            "evidence_ids": ["push:202"],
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
        "evidence_dropped": 1,
        "cross_board_dropped": 0,
        "resonance_without_evidence": 0,
        "capital_only_downgrade": 0,
        "empty_index_downgrade": 0,
    }


def test_parse_verify_response_resonance_without_valid_evidence_downgrades():
    raw = _raw(
        [
            {
                "board_code": "880491",
                "label": "resonance_confirm",
                "evidence_ids": ["bogus:9"],
                "reason": "声量很大",
            },
            {
                "board_code": "880552",
                "label": "resonance_confirm",
                "evidence_ids": [],
                "reason": "无证据",
            },
        ]
    )

    verdicts, counters = parse_verify_response(
        raw, {"880491", "880552"}, EVIDENCE
    )

    assert [verdict["label"] for verdict in verdicts] == [
        "insufficient_evidence_watch",
        "insufficient_evidence_watch",
    ]
    assert [verdict["evidence_ids"] for verdict in verdicts] == [[], []]
    assert all(
        verdict["reason"].startswith("[no_valid_evidence]") for verdict in verdicts
    )
    assert all(len(verdict["reason"]) <= REASON_MAX_CHARS for verdict in verdicts)
    assert counters["kept"] == 2
    assert counters["evidence_dropped"] == 1
    assert counters["resonance_without_evidence"] == 2


def test_parse_verify_response_without_evidence_index_keeps_resonance():
    raw = _raw(
        [
            {
                "board_code": "880491",
                "label": "resonance_confirm",
                "evidence_ids": "ledger:101",
                "reason": "逻辑成立",
            }
        ]
    )

    verdicts, counters = parse_verify_response(raw, {"880491"})

    assert verdicts[0]["label"] == "resonance_confirm"
    assert verdicts[0]["evidence_ids"] == ["ledger:101"]
    assert counters["evidence_dropped"] == 0
    assert counters["resonance_without_evidence"] == 0


def test_parse_verify_response_malformed_is_safe():
    expected_keys = {
        "total",
        "kept",
        "code_dropped",
        "label_dropped",
        "duplicate_dropped",
        "reason_truncated",
        "evidence_dropped",
        "cross_board_dropped",
        "resonance_without_evidence",
        "capital_only_downgrade",
        "empty_index_downgrade",
        "error",
    }
    for raw in ("not json", "", "{broken", json.dumps({"wrong": []})):
        verdicts, counters = parse_verify_response(
            raw, {"880491"}, {"ledger:101"}
        )
        assert verdicts == []
        assert set(counters) == expected_keys
        assert "error" in counters


def test_parse_verify_response_accepts_json_fence():
    raw = (
        "```json\n"
        + _raw(
            [
                {
                    "board_code": "880491",
                    "label": "insufficient_evidence_watch",
                    "evidence_ids": ["ledger:101"],
                    "reason": "卡片信息不足",
                }
            ]
        )
        + "\n```"
    )

    verdicts, counters = parse_verify_response(
        raw, {"880491"}, {"ledger:101"}
    )

    assert verdicts == [
        {
            "board_code": "880491",
            "label": "insufficient_evidence_watch",
            "evidence_ids": ["ledger:101"],
            "reason": "卡片信息不足",
        }
    ]
    assert counters["kept"] == 1
    assert "error" not in counters


def test_apply_verify_labels_is_strict_fail_closed():
    actionable = ["880491", "880552", "880600", "880601", "880602", "880603"]
    verdicts = [
        {
            "board_code": "880491",
            "label": "resonance_confirm",
            "evidence_ids": ["ledger:101"],
        },
        {
            "board_code": "880552",
            "label": "resonance_confirm",
            "evidence_ids": ["bogus:9"],
        },
        {"board_code": "880600", "label": "mystic_reject", "evidence_ids": []},
        {
            "board_code": "880601",
            "label": "insufficient_evidence_watch",
            "evidence_ids": [],
        },
        {
            "board_code": "880602",
            "label": "logic_divergence_downgrade",
            "evidence_ids": ["push:202"],
        },
        {"board_code": "777777", "label": "resonance_confirm"},  # 不在小池，忽略
    ]

    mapping, summary = apply_verify_labels(
        actionable, verdicts, EVIDENCE
    )

    assert mapping == {
        "880491": "actionable",  # 唯一带合法证据的 resonance
        "880552": "caution",  # resonance 但证据闭包失败
        "880600": "caution",  # mystic_reject
        "880601": "watch",  # 证据不足
        "880602": "caution",  # 逻辑背离
        "880603": "caution",  # 无判定：默认 caution
    }
    assert summary["n"] == 6
    assert summary["actionable"] == 1
    assert summary["caution"] == 4
    assert summary["watch"] == 1
    assert summary["watch_codes"] == ["880601"]
    assert summary["labels"] == {
        "resonance_confirm": 2,
        "logic_divergence_downgrade": 1,
        "mystic_reject": 1,
        "insufficient_evidence_watch": 1,
    }
    assert summary["missing_verdict"] == 1
    assert summary["evidence_closure_failures"] == 1


def test_apply_verify_labels_without_evidence_index_only_resonance_actionable():
    mapping, summary = apply_verify_labels(
        ["880491", "880552", "880600", "880601"],
        [
            {"board_code": "880491", "label": "resonance_confirm"},
            {"board_code": "880552", "label": "insufficient_evidence_watch"},
            {"board_code": "880600", "label": "mystic_reject"},
        ],
    )

    assert mapping == {
        "880491": "actionable",
        "880552": "watch",
        "880600": "caution",
        "880601": "caution",
    }
    assert summary["actionable"] == 1
    assert summary["caution"] == 2
    assert summary["watch"] == 1
    assert summary["missing_verdict"] == 1
    assert summary["evidence_closure_failures"] == 0


def test_apply_verify_labels_defaults_every_code_to_caution():
    mapping, summary = apply_verify_labels(["880491", "880552"], [])

    assert mapping == {"880491": "caution", "880552": "caution"}
    assert summary["actionable"] == 0
    assert summary["caution"] == 2
    assert summary["watch"] == 0
    assert summary["missing_verdict"] == 2
    assert summary["evidence_closure_failures"] == 0


# ---------------------------------------------------------------------------
# D6：资本 ID 护栏 / 板块归属闭包 / 空索引 Fail-Closed
# ---------------------------------------------------------------------------


def _rich_index() -> dict:
    return {
        "cap:880491": {
            "board_code": "880491",
            "kind": "capital",
            "phase": "confirming",
            "title": "资金:确认 | 宽度:55% | 3日份额:+1.20%",
            "source": "capital",
            "date": "2026-12-09",
            "summary": "资金确认",
        },
        "cap:880552": {
            "board_code": "880552",
            "kind": "capital",
            "phase": "probing",
            "title": "资金:试探 | 宽度:30% | 3日份额:+0.20%",
            "source": "capital",
            "date": "2026-12-09",
            "summary": "资金试探",
        },
        "news:semis": {
            "board_code": "880491",
            "kind": "news",
            "title": "半导体招标落地",
            "source": "中证报",
            "date": "2026-12-09",
            "summary": "国产替代招标落地",
        },
        "news:digital": {
            "board_code": "880552",
            "kind": "news",
            "title": "数字概念降温",
            "source": "财联社",
            "date": "2026-12-09",
            "summary": "题材降温",
        },
    }


def test_parse_cap_only_confirming_resonance_is_actionable():
    raw = _raw(
        [
            {
                "board_code": "880491",
                "label": "resonance_confirm",
                "evidence_ids": ["cap:880491"],
                "reason": "资金确认且宽度走强",
            }
        ]
    )

    verdicts, counters = parse_verify_response(raw, {"880491"}, _rich_index())

    assert verdicts[0]["label"] == "resonance_confirm"
    assert verdicts[0]["evidence_ids"] == ["cap:880491"]
    assert counters["capital_only_downgrade"] == 0
    assert counters["cross_board_dropped"] == 0

    mapping, summary = apply_verify_labels(["880491"], verdicts, _rich_index())
    assert mapping == {"880491": "actionable"}
    assert summary["actionable"] == 1
    assert summary["capital_only_downgrade"] == 0


def test_parse_cap_only_probing_resonance_downgrades_to_watch():
    raw = _raw(
        [
            {
                "board_code": "880552",
                "label": "resonance_confirm",
                "evidence_ids": ["cap:880552"],
                "reason": "仅资金相位试探",
            }
        ]
    )

    verdicts, counters = parse_verify_response(raw, {"880552"}, _rich_index())

    assert verdicts[0]["label"] == "insufficient_evidence_watch"
    assert verdicts[0]["evidence_ids"] == ["cap:880552"]
    assert counters["capital_only_downgrade"] == 1

    mapping, summary = apply_verify_labels(
        ["880552"],
        [{
            "board_code": "880552",
            "label": "resonance_confirm",
            "evidence_ids": ["cap:880552"],
        }],
        _rich_index(),
    )
    assert mapping == {"880552": "watch"}
    assert summary["capital_only_downgrade"] == 1


def test_parse_cross_board_evidence_is_dropped_and_downgraded():
    raw = _raw(
        [
            {
                "board_code": "880491",
                "label": "resonance_confirm",
                "evidence_ids": ["news:digital"],
                "reason": "引用他板证据",
            }
        ]
    )

    verdicts, counters = parse_verify_response(raw, {"880491"}, _rich_index())

    assert verdicts[0]["label"] == "insufficient_evidence_watch"
    assert verdicts[0]["evidence_ids"] == []
    assert counters["cross_board_dropped"] == 1
    assert counters["resonance_without_evidence"] == 1

    mapping, summary = apply_verify_labels(
        ["880491"],
        [{
            "board_code": "880491",
            "label": "resonance_confirm",
            "evidence_ids": ["news:digital"],
        }],
        _rich_index(),
    )
    assert mapping == {"880491": "caution"}
    assert summary["cross_board_dropped"] == 1
    assert summary["evidence_closure_failures"] == 1


def test_empty_index_fails_closed_for_all_verdicts():
    raw = _raw(
        [
            {
                "board_code": "880491",
                "label": "resonance_confirm",
                "evidence_ids": ["cap:880491"],
                "reason": "声量很大",
            },
            {
                "board_code": "880552",
                "label": "logic_divergence_downgrade",
                "evidence_ids": [],
                "reason": "高位背离",
            },
        ]
    )

    verdicts, counters = parse_verify_response(raw, {"880491", "880552"}, [])

    assert [verdict["label"] for verdict in verdicts] == [
        "insufficient_evidence_watch",
        "insufficient_evidence_watch",
    ]
    assert [verdict["evidence_ids"] for verdict in verdicts] == [[], []]
    assert counters["empty_index_downgrade"] == 2

    mapping, summary = apply_verify_labels(
        ["880491", "880552"], verdicts, []
    )
    assert mapping == {"880491": "watch", "880552": "watch"}
    assert summary["actionable"] == 0
    assert summary["empty_index_downgrade"] == 2


def test_build_verify_prompt_rich_index_renders_ownership_and_capital_rules():
    prompt = build_verify_prompt(CARDS, EVENTS, CAPITAL, MIGRATION, _rich_index())

    assert "news:semis" in prompt
    assert "半导体招标落地" in prompt
    assert "来源: 中证报" in prompt
    assert "板块: 880491" in prompt
    assert "类型: capital" in prompt
    assert "相位: confirming" in prompt
    assert "资金:确认 | 宽度:55% | 3日份额:+1.20%" in prompt
    # cap 护栏 + 板块归属规则进入 prompt
    assert "禁止跨板块引用" in prompt
    assert "仅引用 cap: 资金 ID 最多判" in prompt


def test_build_verify_prompt_empty_index_requires_all_watch():
    prompt = build_verify_prompt(CARDS, EVENTS, CAPITAL, MIGRATION, [])

    assert "本期证据索引为空" in prompt
    assert "一律输出 insufficient_evidence_watch" in prompt


def test_cap_only_dormant_woken_confirming_still_downgrades():
    index = _rich_index()
    index["cap:880600"] = {
        "board_code": "880600",
        "kind": "capital",
        "phase": "confirming",
        "status": "dormant_woken",
        "title": "资金:确认 | 宽度:52% | 3日份额:+0.90%",
        "source": "capital",
        "date": "2026-12-09",
        "summary": "资金确认",
    }
    raw = _raw(
        [
            {
                "board_code": "880600",
                "label": "resonance_confirm",
                "evidence_ids": ["cap:880600"],
                "reason": "冷门板块仅资金确认",
            }
        ]
    )

    verdicts, counters = parse_verify_response(raw, {"880600"}, index)

    assert verdicts[0]["label"] == "insufficient_evidence_watch"
    assert counters["capital_only_downgrade"] == 1

    mapping, summary = apply_verify_labels(
        ["880600"],
        [{
            "board_code": "880600",
            "label": "resonance_confirm",
            "evidence_ids": ["cap:880600"],
        }],
        index,
    )
    assert mapping == {"880600": "watch"}
    assert summary["capital_only_downgrade"] == 1


def test_build_verify_prompt_exposes_lead_lag_card_and_evidence():
    cards = [dict(CARDS[0], lead_lag="news_first_early")]
    index = {
        "cap:880491": {
            "board_code": "880491",
            "kind": "capital",
            "phase": "confirming",
            "title": "资金:确认 | 宽度:55% | 3日份额:+1.20%",
            "source": "capital",
            "date": "2026-12-09",
            "summary": "资金确认",
            "lead_lag": "price_ahead_priced_in",
        },
    }

    prompt = build_verify_prompt(cards, EVENTS, CAPITAL, MIGRATION, index)

    assert '"lead_lag": "news_first_early"' in prompt
    assert "时序: price_ahead_priced_in" in prompt
    assert "price_ahead_priced_in=价格领先/已计价" in prompt


def test_build_verify_prompt_exposes_mechanism_enums_without_hard_scoring():
    cards = [
        dict(
            CARDS[0],
            novelty_type="policy",
            economic_driver="demand",
            driver_layer="macro",
            pricing_horizon="short",
        ),
    ]
    index = {
        "news:mech": {
            "board_code": "880491",
            "kind": "news",
            "title": "政策催化",
            "source": "announcement",
            "date": "2026-12-09",
            "novelty_type": "policy",
            "economic_driver": "demand",
            "driver_layer": "macro",
            "pricing_horizon": "short",
            "days_to_event": "2",
            "event_phase": "pre_run",
        },
    }

    prompt = build_verify_prompt(cards, EVENTS, CAPITAL, MIGRATION, index)

    assert '"novelty_type": "policy"' in prompt
    assert '"economic_driver": "demand"' in prompt
    assert '"driver_layer": "macro"' in prompt
    assert '"pricing_horizon": "short"' in prompt
    assert "novelty_type=policy" in prompt
    assert "economic_driver=demand" in prompt
    assert "driver_layer=macro" in prompt
    assert "pricing_horizon=short" in prompt
    assert "novelty_type / economic_driver / driver_layer / pricing_horizon" in prompt
    assert "不硬写" not in prompt  # prompt 使用自然语言约束，不出现实现自述
    assert "不得据此自行套用确定性扣分或加减分公式" in prompt
