# -*- coding: utf-8 -*-
"""Node 7 ``Phase2InputAdapter`` 契约测试。

覆盖隔离输入的五项提取：regime/仓位上限、可买板块（sector_code 命名空间）、
持仓红灯去重、PIT 板块成分、个股卫生底表，以及畸形输入 fail-open。
全部测试纯本地：PIT 元数据一律 monkeypatch，不读 DB/网络/LLM。
"""

from __future__ import annotations

import json
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from src.got.node7.adapter import BoardAlertFact, Phase2InputAdapter


@pytest.fixture(autouse=True)
def _isolated_database(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "node7_adapter.db"))


def _patch_metadata(monkeypatch, members, captured=None):
    """把 ``load_tier_metadata`` 替换为返回固定 members 的桩。"""

    def fake_load_tier_metadata(as_of=None, **_kwargs):
        if captured is not None:
            captured.append(as_of)
        return {"members": members}

    monkeypatch.setattr(
        "src.got.node2.sector_tiers.load_tier_metadata",
        fake_load_tier_metadata,
    )


# ---------------------------------------------------------------------------
# 1. regime / final_position_limit
# ---------------------------------------------------------------------------


def test_regime_and_limit_are_extracted_and_clamped():
    unified = SimpleNamespace(
        market_regime=SimpleNamespace(regime=" Bear "),
        final_position_limit=1.35,
    )
    inputs = Phase2InputAdapter.from_contexts(unified, None)
    assert inputs.regime == "bear"
    assert inputs.final_position_limit == 1.0

    negative = SimpleNamespace(
        market_regime={"regime": "bull"},
        final_position_limit=-0.2,
    )
    inputs = Phase2InputAdapter.from_contexts(negative, None)
    assert inputs.regime == "bull"
    assert inputs.final_position_limit == 0.0


def test_missing_regime_and_limit_fall_back_safely():
    inputs = Phase2InputAdapter.from_contexts(SimpleNamespace(), None)
    assert inputs.regime == "transition"
    assert inputs.final_position_limit == 0.0

    malformed = SimpleNamespace(
        market_regime={"regime": ""},
        final_position_limit="not-a-number",
    )
    inputs = Phase2InputAdapter.from_contexts(malformed, None)
    assert inputs.regime == "transition"
    assert inputs.final_position_limit == 0.0


@pytest.mark.parametrize(
    "raw, expected",
    [
        (datetime(2026, 12, 9, 15, 30), date(2026, 12, 9)),
        ("20261209", date(2026, 12, 9)),
        ("2026-12-09", date(2026, 12, 9)),
    ],
)
def test_as_of_normalization(raw, expected):
    inputs = Phase2InputAdapter.from_contexts(SimpleNamespace(), None, as_of=raw)
    assert inputs.as_of == expected


# ---------------------------------------------------------------------------
# 2. 可买板块：仅 actionable + sector_code 命名空间
# ---------------------------------------------------------------------------


def test_actionable_boards_use_sector_code_only(monkeypatch):
    _patch_metadata(monkeypatch, {})
    unified = SimpleNamespace(
        market_regime={"regime": "bull"},
        final_position_limit=0.6,
        confirmed_sectors=[
            {
                "classification": "actionable",
                "sector_code": "881002",
                "sector_name": "B",
                "board_code": "WRONG-SHORT",
                "composite_score": "1.5",
            },
            {
                "classification": "actionable",
                "sector_code": "881001",
                "sector_name": "A",
                "composite_score": 3,
            },
            {
                "classification": "caution",
                "sector_code": "881003",
                "sector_name": "C",
                "composite_score": 99,
            },
            {
                "classification": "actionable",
                "board_code": "881004",
                "sector_name": "D",
                "composite_score": 99,
            },
            {
                "classification": "actionable",
                "sector_code": "881001",
                "sector_name": "A-high",
                "composite_score": 5,
            },
        ],
    )

    inputs = Phase2InputAdapter.from_contexts(unified, None)

    assert [board.board_code for board in inputs.actionable_boards] == ["881001", "881002"]
    assert [board.board_name for board in inputs.actionable_boards] == ["A-high", "B"]
    assert [board.composite_score for board in inputs.actionable_boards] == [5.0, 1.5]


def test_actionable_boards_sort_is_monotonic_with_code_tiebreak(monkeypatch):
    _patch_metadata(monkeypatch, {})
    unified = SimpleNamespace(
        confirmed_sectors=[
            {"classification": "actionable", "sector_code": "882000", "composite_score": 5},
            {"classification": "actionable", "sector_code": "881000", "composite_score": 5},
            {"classification": "actionable", "sector_code": "883000", "composite_score": 7},
        ]
    )

    boards = Phase2InputAdapter.from_contexts(unified, None).actionable_boards

    assert [board.board_code for board in boards] == ["883000", "881000", "882000"]
    scores = [board.composite_score for board in boards]
    assert scores == sorted(scores, reverse=True)


def test_confirmed_sectors_malformed_is_empty(monkeypatch):
    _patch_metadata(monkeypatch, {})
    for confirmed in ("not-a-list", {"sector_code": "881001"}, 123):
        inputs = Phase2InputAdapter.from_contexts(
            SimpleNamespace(confirmed_sectors=confirmed),
            None,
        )
        assert inputs.actionable_boards == ()


# ---------------------------------------------------------------------------
# 3. 持仓红灯：过滤 hold，reduce 优先去重
# ---------------------------------------------------------------------------


def test_watch_alerts_filter_hold_and_dedup_reduce_over_alert():
    unified = SimpleNamespace(
        node6_v5_meta={
            "watch_alerts": [
                {"code": "1", "level": "hold", "name": "ignored"},
                {
                    "code": "600000.SH",
                    "level": "alert",
                    "name": "浦发银行",
                    "sector_name": "银行",
                    "reasons": "r1",
                },
                {
                    "code": "000002",
                    "level": "REDUCE",
                    "name": "万科A",
                    "sector_name": "地产",
                    "reasons": ["r2", "", None],
                },
                {"code": 2, "level": "alert", "name": "万科A-low", "reasons": ["late"]},
                {"code": "", "level": "reduce"},
                {"code": "3", "level": "weird"},
            ]
        }
    )

    alerts = Phase2InputAdapter.from_contexts(unified, None).watch_alerts

    assert set(alerts) == {"600000", "000002"}
    assert alerts["600000"].level == "alert"
    assert alerts["600000"].name == "浦发银行"
    assert alerts["600000"].sector_name == "银行"
    assert alerts["600000"].reasons == ("r1",)

    assert alerts["000002"].level == "reduce"
    assert alerts["000002"].name == "万科A"
    assert alerts["000002"].reasons == ("r2",)


def test_watch_alerts_malformed_is_empty():
    for meta in (None, {"watch_alerts": {"code": "000001", "level": "reduce"}}):
        unified = SimpleNamespace(node6_v5_meta=meta)
        assert Phase2InputAdapter.from_contexts(unified, None).watch_alerts == {}


def test_watch_alerts_parse_board_facts_tolerantly():
    unified = SimpleNamespace(
        node6_v5_meta={
            "watch_alerts": [
                {
                    "code": "002009",
                    "level": "alert",
                    "name": "天奇股份",
                    "sector_name": "人形机器人",
                    "reasons": ["板级衰减"],
                    "board_facts": [
                        {
                            "board_code": "880703",
                            "board_name": "人形机器人",
                            "capital_phase": "FADING",
                            "fading": "true",
                            "crowded_divergence": 0,
                            "distribution_risk": 0.4,
                            "sector_negative": "false",
                            "sector_veto_shell": True,
                            "capital_distributing": "1",
                            "capital_alert": True,
                            "capital_alert_high": 0,
                            "reasons": ["capital_phase_fading", "", None],
                        },
                        {"board_code": "", "board_name": "坏行"},
                        "not-a-fact",
                        {
                            "code": "880447",
                            "name": "工程机械",
                            "crowded_divergence": "true",
                        },
                    ],
                },
                {
                    "code": "600001",
                    "level": "alert",
                    "name": "旧版告警",
                    "board_facts": "not-a-list",
                },
                {"code": "600002", "level": "alert", "name": "无 facts"},
            ]
        }
    )

    alerts = Phase2InputAdapter.from_contexts(unified, None).watch_alerts

    facts = alerts["002009"].board_facts
    assert len(facts) == 2
    assert isinstance(facts[0], BoardAlertFact)
    assert facts[0].code == "880703"
    assert facts[0].name == "人形机器人"
    assert facts[0].capital_phase == "fading"
    assert facts[0].fading is True
    assert facts[0].crowded_divergence is False
    assert facts[0].distribution_risk is True
    assert facts[0].sector_negative is False
    assert facts[0].sector_veto_shell is True
    assert facts[0].capital_distributing is True
    assert facts[0].capital_alert is True
    assert facts[0].capital_alert_high is False
    assert facts[0].reasons == ("capital_phase_fading",)
    assert facts[1].code == "880447"
    assert facts[1].name == "工程机械"
    assert facts[1].crowded_divergence is True

    assert alerts["600001"].board_facts == ()
    assert alerts["600002"].board_facts == ()


# ---------------------------------------------------------------------------
# 4. PIT 板块成分股
# ---------------------------------------------------------------------------


def test_board_members_loaded_from_patched_metadata(monkeypatch):
    captured = []
    _patch_metadata(
        monkeypatch,
        {
            "881001": {"codes": ["000001", "1", "600000.SH", "000001"]},
            "881002.SH": {"codes": "300001"},
            "999999": {"codes": ["000999"]},
        },
        captured=captured,
    )
    unified = SimpleNamespace(
        confirmed_sectors=[
            {"classification": "actionable", "sector_code": "881001", "composite_score": 2},
            {"classification": "actionable", "sector_code": "881002", "composite_score": 1},
        ]
    )

    inputs = Phase2InputAdapter.from_contexts(
        unified,
        None,
        as_of="2026-12-09",
    )

    assert captured == [date(2026, 12, 9)]
    assert inputs.board_members["881001"] == ("000001", "600000")
    assert inputs.board_members["881002"] == ("300001",)
    assert "999999" not in inputs.board_members


def test_one_malformed_board_does_not_wipe_other_boards(monkeypatch):
    class _ExplodingPayload:
        @property
        def codes(self):
            raise RuntimeError("boom")

    _patch_metadata(
        monkeypatch,
        {
            "881001": {"codes": ["000001", "000002"]},
            "881002": {"codes": 123},
            "881003": _ExplodingPayload(),
            "881004": None,
        },
    )
    unified = SimpleNamespace(
        confirmed_sectors=[
            {"classification": "actionable", "sector_code": code}
            for code in ("881001", "881002", "881003", "881004")
        ]
    )

    inputs = Phase2InputAdapter.from_contexts(unified, None)

    assert inputs.board_members["881001"] == ("000001", "000002")
    assert inputs.board_members["881002"] == ()
    assert inputs.board_members["881004"] == ()
    assert "881003" not in inputs.board_members


def test_metadata_failure_degrades_to_empty_members(monkeypatch):
    def boom(**_kwargs):
        raise RuntimeError("metadata unavailable")

    monkeypatch.setattr("src.got.node2.sector_tiers.load_tier_metadata", boom)
    unified = SimpleNamespace(
        confirmed_sectors=[{"classification": "actionable", "sector_code": "881001"}]
    )

    assert Phase2InputAdapter.from_contexts(unified, None).board_members == {}


def test_no_boards_skips_metadata_loading(monkeypatch):
    def must_not_call(**_kwargs):
        raise AssertionError("load_tier_metadata should not be called without boards")

    monkeypatch.setattr("src.got.node2.sector_tiers.load_tier_metadata", must_not_call)

    inputs = Phase2InputAdapter.from_contexts(SimpleNamespace(), None)
    assert inputs.board_members == {}


# ---------------------------------------------------------------------------
# 5. 个股卫生底表
# ---------------------------------------------------------------------------


def test_supply_stocks_dict_and_model_rows_are_normalized():
    sector_context = SimpleNamespace(
        defensive_supply={
            "stocks": {
                "1": {"name": "A", "is_healthy_tradeable": True},
                "600000.SH": SimpleNamespace(model_dump=lambda: {"name": "B"}),
                2.0: 123,  # 行结构不可读 -> 跳过
            }
        }
    )

    supply = Phase2InputAdapter.from_contexts(None, sector_context).supply_stocks

    assert set(supply) == {"000001", "600000"}
    assert supply["000001"]["name"] == "A"
    assert supply["600000"]["name"] == "B"


def test_supply_stocks_object_with_stocks_attribute():
    supply_obj = SimpleNamespace(stocks={"3": {"name": "C"}})
    sector_context = SimpleNamespace(defensive_supply=supply_obj)

    supply = Phase2InputAdapter.from_contexts(None, sector_context).supply_stocks

    assert set(supply) == {"000003"}
    assert supply["000003"]["name"] == "C"


def test_supply_stocks_object_with_to_dict():
    class _Supply:
        stocks = None

        def to_dict(self):
            return {"stocks": {"4": {"name": "D"}}}

    sector_context = SimpleNamespace(defensive_supply=_Supply())

    supply = Phase2InputAdapter.from_contexts(None, sector_context).supply_stocks

    assert set(supply) == {"000004"}
    assert supply["000004"]["name"] == "D"


def test_supply_stocks_malformed_is_empty():
    for defensive_supply in (None, {"stocks": []}, {"stocks": "bad"}, 123):
        inputs = Phase2InputAdapter.from_contexts(
            None,
            SimpleNamespace(defensive_supply=defensive_supply),
        )
        assert inputs.supply_stocks == {}


# ---------------------------------------------------------------------------
# 6. 全空 / 畸形 context fail-open
# ---------------------------------------------------------------------------


def test_empty_contexts_fail_open():
    inputs = Phase2InputAdapter.from_contexts(None, None)

    assert inputs.as_of == date.today()
    assert inputs.regime == "transition"
    assert inputs.final_position_limit == 0.0
    assert inputs.actionable_boards == ()
    assert inputs.board_members == {}
    assert inputs.supply_stocks == {}
    assert inputs.watch_alerts == {}
    assert inputs.holding_board_cards == {}
    assert inputs.blocked_symbols == ()


# ---------------------------------------------------------------------------
# 7. 持仓驱动板卡片 / blocked_symbols
# ---------------------------------------------------------------------------


def test_holding_board_cards_from_all_sources_and_pit_inverse(monkeypatch):
    _patch_metadata(
        monkeypatch,
        {
            "880001": {"codes": ["600001"]},
            "880009": {"codes": ["600002"]},
        },
    )
    unified = SimpleNamespace(
        confirmed_sectors=[
            {
                "sector_code": "880001",
                "sector_name": "半导体",
                "phase": "expansion",
                "classification": "actionable",
                "composite_score": 82.0,
                "lane_hint": "mainline",
                "capital_phase": "fading",
                "capital_game_card": "资金卡-半导体",
                "tech_supply_card": "供给卡-半导体",
                "crowding_tag": "高位拥挤",
                "verify_label": "logic_divergence_downgrade",
            },
            {
                "sector_code": "880009",
                "sector_name": "PIT板",
                "classification": "watch",
                "composite_score": 50.0,
            },
        ],
        holdings_intel=[
            {
                "sector_code": "880002",
                "sector_name": "白酒",
                "classification": "watch",
                "lane_hint": "ambush",
                "capital_phase": "confirming",
                "capital_semantic_card": "语义卡-白酒",
            }
        ],
        node6_v5_meta={
            "excluded": {"880003": "negative_catalyst: 监管处罚"},
            "soft_downgrade": ["880002"],
        },
    )
    sector_context = SimpleNamespace(
        defensive_supply={
            "sectors": {
                "880004": {
                    "code": "880004",
                    "name": "银行",
                    "tier": "active_core",
                    "ma60_position": "above",
                    "ma60_bias_pct": 2.5,
                    "distribution_risk": 0.4,
                    "semantic_card": "供给语义卡-银行",
                    "soft_downgrade": True,
                    "crowded_divergence": True,
                    "turnover_share_pct60": 0.12,
                }
            },
            "stocks": {},
        },
        features=[
            {
                "code": "880001",
                "name": "半导体",
                "lane_hint": "mainline",
                "strength_score": 71.0,
                "lifecycle": {"phase": "expansion"},
            }
        ],
    )
    holdings = {
        "accounts": [
            {
                "positions": [
                    {"symbol": "600001", "quantity": 100, "board_codes": ["880004"]},
                    {"symbol": "600002", "quantity": 100},
                    {"symbol": "600003", "quantity": 100},
                ]
            }
        ]
    }
    theses = {
        "600001": {"primary_board_code": "880001"},
        "600003": {
            "sector_name": "白酒",
            "primary_board_code": "880003",
            "secondary_driver_codes": '["880002"]',
        },
    }

    inputs = Phase2InputAdapter.from_contexts(
        unified,
        sector_context,
        "2026-12-09",
        holdings=holdings,
        theses=theses,
    )
    cards = inputs.holding_board_cards

    # 600001：持仓 boards + thesis 主驱动板；confirmed/features/supply 合并
    semi = cards["600001"]["880001"]
    assert semi["board_name"] == "半导体"
    assert semi["phase"] == "expansion"
    assert semi["classification"] == "actionable"
    assert semi["composite_score"] == 82.0
    assert semi["lane_hint"] == "mainline"
    assert semi["capital_phase"] == "fading"
    assert semi["capital_card"] == "资金卡-半导体"
    assert semi["tech_supply_card"] == "供给卡-半导体"
    assert semi["crowding_tag"] == "高位拥挤"
    assert semi["soft_downgrade"] is False
    assert semi["sector_negative"] is False

    bank = cards["600001"]["880004"]
    assert bank["board_name"] == "银行"
    assert bank["tier"] == "active_core"
    assert bank["ma60_position"] == "above"
    assert bank["ma60_bias_pct"] == 2.5
    assert bank["distribution_risk"] == 0.4
    assert bank["crowded_divergence"] is True
    assert bank["soft_downgrade"] is True
    assert bank["semantic_card"] == "供给语义卡-银行"

    # 600002：无持仓 board_codes，经 PIT 成分反查得到 880009
    assert set(cards["600002"]) == {"880009"}
    assert cards["600002"]["880009"]["board_name"] == "PIT板"

    # 600003：无持仓/PIT 板块时回退 thesis 主/辅板与 names 匹配
    assert {"880003", "880002"} <= set(cards["600003"])
    excluded = cards["600003"]["880003"]
    assert excluded["sector_negative"] is True
    assert "negative_catalyst" in excluded["excluded_reason"]
    holding = cards["600003"]["880002"]
    assert holding["board_name"] == "白酒"
    assert holding["lane_hint"] == "ambush"
    assert holding["capital_card"] == "语义卡-白酒"
    assert holding["soft_downgrade"] is True
    assert holding["sector_negative"] is False

    # 卡片必须可 JSON 序列化
    json.dumps(cards, ensure_ascii=False)


def test_blocked_symbols_from_news_context_are_normalized_and_deduped():
    news = SimpleNamespace(blocked_symbols=["600001.SH", "600001", "1", "", None])
    inputs = Phase2InputAdapter.from_contexts(None, None, news_context=news)
    assert inputs.blocked_symbols == ("600001", "000001")

    as_dict = Phase2InputAdapter.from_contexts(
        None, None, news_context={"blocked_symbols": ["000002", "000002.SZ"]}
    )
    assert as_dict.blocked_symbols == ("000002",)

    assert Phase2InputAdapter.from_contexts(None, None).blocked_symbols == ()


def test_holding_board_cards_empty_without_holdings():
    unified = SimpleNamespace(
        confirmed_sectors=[{"sector_code": "880001", "sector_name": "半导体"}]
    )
    assert Phase2InputAdapter.from_contexts(unified, None).holding_board_cards == {}


def test_actionable_boards_respect_selection_rank_over_board_code():
    unified = SimpleNamespace(
        confirmed_sectors=[
            {
                "sector_code": "880340",
                "sector_name": "低代码无排名",
                "classification": "actionable",
                "composite_score": 85.0,
            },
            {
                "sector_code": "880948",
                "sector_name": "高代码第一名",
                "classification": "actionable",
                "composite_score": 85.0,
                "selection_rank": 1,
            },
            {
                "sector_code": "880500",
                "sector_name": "中代码第二名",
                "classification": "actionable",
                "composite_score": 85.0,
                "selection_rank": 2,
            },
        ]
    )
    inputs = Phase2InputAdapter.from_contexts(unified, None)
    assert [b.board_code for b in inputs.actionable_boards] == ["880948", "880500", "880340"]
    assert [b.selection_rank for b in inputs.actionable_boards] == [1, 2, None]
