# -*- coding: utf-8 -*-
"""Node 7 ``Phase2InputAdapter`` 契约测试。

覆盖隔离输入的五项提取：regime/仓位上限、可买板块（sector_code 命名空间）、
持仓红灯去重、PIT 板块成分、个股卫生底表，以及畸形输入 fail-open。
全部测试纯本地：PIT 元数据一律 monkeypatch，不读 DB/网络/LLM。
"""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace

import pytest

from src.got.node7.adapter import Phase2InputAdapter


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
