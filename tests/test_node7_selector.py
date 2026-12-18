# -*- coding: utf-8 -*-
"""Node 7 ``node7.selector`` 契约测试。

覆盖预算闸门、已持仓排除、健康可交易硬条件、板块内排序/截断、主次轮交错、
cap 截断、缺口不补位与非有限均额归零。全部为纯函数测试，不触 DB/网络/LLM。
"""

from __future__ import annotations

from datetime import date

import pytest

from src.got.node7.adapter import BoardSpec, Phase2Inputs
from src.got.node7.selector import (
    Candidate,
    select_candidates,
    select_watchlist_candidates,
)


@pytest.fixture(autouse=True)
def _isolated_database(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "node7_selector.db"))


def _board(code, name, score=0.0):
    return BoardSpec(
        board_code=code,
        board_name=name,
        composite_score=score,
    )


def _inputs(boards, members, supply, blocked_symbols=()):
    return Phase2Inputs(
        as_of=date(2026, 12, 9),
        regime="bull",
        final_position_limit=0.8,
        actionable_boards=tuple(boards),
        board_members=members,
        supply_stocks=supply,
        watch_alerts={},
        blocked_symbols=tuple(blocked_symbols),
    )


def _row(amount=1.0, name=None, healthy=True):
    row = {"avg_amt_20d": amount, "is_healthy_tradeable": healthy}
    if name is not None:
        row["name"] = name
    return row


# ---------------------------------------------------------------------------
# 闸门
# ---------------------------------------------------------------------------


def test_zero_or_negative_budget_returns_empty():
    inputs = _inputs(
        [_board("B1", "Board 1")],
        {"B1": ("000001",)},
        {"000001": _row(10.0, "A")},
    )

    assert select_candidates(inputs, set(), 0.0) == []
    assert select_candidates(inputs, set(), -5.0) == []


def test_zero_cap_or_no_boards_returns_empty():
    inputs = _inputs(
        [_board("B1", "Board 1")],
        {"B1": ("000001",)},
        {"000001": _row(10.0, "A")},
    )
    assert select_candidates(inputs, set(), 100.0, max_new_positions=0) == []

    empty_boards = _inputs([], {}, {})
    assert select_candidates(empty_boards, set(), 100.0) == []


# ---------------------------------------------------------------------------
# 已持仓 / 健康可交易
# ---------------------------------------------------------------------------


def test_held_symbols_are_excluded_and_ranks_are_compacted():
    inputs = _inputs(
        [_board("B1", "Board 1")],
        {"B1": ("000001", "000002")},
        {
            "000001": _row(100.0, "Best"),
            "000002": _row(50.0, "Second"),
        },
    )

    picked = select_candidates(inputs, {"000001"}, 100.0)

    assert [candidate.symbol for candidate in picked] == ["000002"]
    assert picked[0].rank_in_board == 1


def test_only_strict_true_is_healthy_tradeable():
    members = ("000001", "000002", "000003", "000004", "000005")
    supply = {
        "000001": _row(10.0, "True", healthy=True),
        "000002": _row(9.0, "One", healthy=1),
        "000003": _row(8.0, "Str", healthy="true"),
        "000004": _row(7.0, "False", healthy=False),
        "000005": {"avg_amt_20d": 6.0},  # 缺 is_healthy_tradeable
    }
    inputs = _inputs([_board("B1", "Board 1")], {"B1": members}, supply)

    picked = select_candidates(inputs, set(), 100.0)

    assert [candidate.symbol for candidate in picked] == ["000001"]


# ---------------------------------------------------------------------------
# 板块内排序 / 截断 / 名称
# ---------------------------------------------------------------------------


def test_per_board_sort_by_amount_desc_then_code_asc():
    inputs = _inputs(
        [_board("B1", "Board 1")],
        {"B1": ("000001", "000002", "000003")},
        {
            "000001": _row(5.0, "Low"),
            "000002": _row(10.0, "High-B"),
            "000003": _row(10.0, "High-C"),
        },
    )

    picked = select_candidates(inputs, set(), 100.0)

    assert [candidate.symbol for candidate in picked] == ["000002", "000003"]
    assert [candidate.avg_amt_20d for candidate in picked] == [10.0, 10.0]
    assert [candidate.rank_in_board for candidate in picked] == [1, 2]
    assert [candidate.name for candidate in picked] == ["High-B", "High-C"]


def test_at_most_two_picks_per_board():
    inputs = _inputs(
        [_board("B1", "Board 1")],
        {"B1": ("000001", "000002", "000003", "000004")},
        {
            "000001": _row(40.0),
            "000002": _row(30.0),
            "000003": _row(20.0),
            "000004": _row(10.0),
        },
    )

    picked = select_candidates(inputs, set(), 100.0, max_new_positions=10)

    assert [candidate.symbol for candidate in picked] == ["000001", "000002"]
    assert [candidate.rank_in_board for candidate in picked] == [1, 2]


def test_name_falls_back_to_symbol_when_missing_or_blank():
    inputs = _inputs(
        [
            _board("B1", "Board 1"),
            _board("B2", "Board 2"),
            _board("B3", "Board 3"),
        ],
        {
            "B1": ("000001",),
            "B2": ("000002",),
            "B3": ("000003",),
        },
        {
            "000001": {"avg_amt_20d": 3.0, "is_healthy_tradeable": True},
            "000002": _row(2.0, "   "),
            "000003": _row(1.0, "Alpha"),
        },
    )

    picked = select_candidates(inputs, set(), 100.0)

    assert [candidate.name for candidate in picked] == ["000001", "000002", "Alpha"]
    assert [candidate.board_name for candidate in picked] == [
        "Board 1",
        "Board 2",
        "Board 3",
    ]


# ---------------------------------------------------------------------------
# 主次轮交错 / cap / 不补位
# ---------------------------------------------------------------------------


def _two_boards_two_picks_each():
    return _inputs(
        [_board("B1", "Board 1"), _board("B2", "Board 2")],
        {
            "B1": ("000001", "000002"),
            "B2": ("600000", "600001"),
        },
        {
            "000001": _row(10.0),
            "000002": _row(8.0),
            "600000": _row(9.0),
            "600001": _row(7.0),
        },
    )


@pytest.mark.parametrize(
    "cap, expected_symbols, expected_ranks",
    [
        (1, ["000001"], [1]),
        (2, ["000001", "600000"], [1, 1]),
        (3, ["000001", "600000", "000002"], [1, 1, 2]),
        (4, ["000001", "600000", "000002", "600001"], [1, 1, 2, 2]),
    ],
)
def test_primary_then_secondary_ordering_and_cap(cap, expected_symbols, expected_ranks):
    picked = select_candidates(
        _two_boards_two_picks_each(),
        set(),
        100.0,
        max_new_positions=cap,
    )

    assert [candidate.symbol for candidate in picked] == expected_symbols
    assert [candidate.rank_in_board for candidate in picked] == expected_ranks
    assert [candidate.board_code for candidate in picked] == [
        "B1" if symbol.startswith("000") else "B2" for symbol in expected_symbols
    ]


def test_boards_without_healthy_names_do_not_pad():
    inputs = _inputs(
        [
            _board("B1", "Board 1"),
            _board("B2", "Board 2"),
            _board("B3", "Board 3"),
        ],
        {
            "B1": ("000001",),          # 唯一成员不健康
            "B2": ("600000",),          # 唯一健康成员
            # B3 无成员键
        },
        {
            "000001": _row(100.0, healthy=False),
            "600000": _row(1.0, "Healthy"),
        },
    )

    picked = select_candidates(inputs, set(), 100.0, max_new_positions=3)

    assert [candidate.symbol for candidate in picked] == ["600000"]
    assert picked[0].board_code == "B2"
    assert picked[0].rank_in_board == 1


# ---------------------------------------------------------------------------
# 非有限均额
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("amount", [float("nan"), float("inf"), float("-inf"), "nan", None])
def test_non_finite_amount_is_zero(amount):
    inputs = _inputs(
        [_board("B1", "Board 1")],
        {"B1": ("000001",)},
        {"000001": {"avg_amt_20d": amount, "is_healthy_tradeable": True}},
    )

    picked = select_candidates(inputs, set(), 100.0)

    assert len(picked) == 1
    assert picked[0].avg_amt_20d == 0.0


def test_non_finite_amounts_sort_after_finite_and_tiebreak_by_code():
    inputs = _inputs(
        [_board("B1", "Board 1")],
        {"B1": ("000004", "000003", "000002")},
        {
            "000004": {"avg_amt_20d": float("inf"), "is_healthy_tradeable": True},
            "000003": {"avg_amt_20d": float("nan"), "is_healthy_tradeable": True},
            "000002": _row(3.0),
        },
    )

    picked = select_candidates(inputs, set(), 100.0)

    assert [candidate.symbol for candidate in picked] == ["000002", "000003"]
    assert [candidate.avg_amt_20d for candidate in picked] == [3.0, 0.0]


def test_returns_candidate_dataclass_instances():
    inputs = _inputs(
        [_board("B1", "Board 1")],
        {"B1": ("000001",)},
        {"000001": _row(10.0, "Alpha")},
    )

    picked = select_candidates(inputs, set(), 100.0)

    assert isinstance(picked[0], Candidate)
    assert picked[0] == Candidate(
        symbol="000001",
        name="Alpha",
        board_code="B1",
        board_name="Board 1",
        avg_amt_20d=10.0,
        rank_in_board=1,
    )


# ---------------------------------------------------------------------------
# 买入冷却过滤
# ---------------------------------------------------------------------------


def test_cooldown_excludes_blocked_symbols_and_does_not_consume_cap():
    inputs = _inputs(
        [_board("B1", "Board 1"), _board("B2", "Board 2")],
        {"B1": ("000001", "000002", "000003"), "B2": ("600000",)},
        {
            "000001": _row(100.0, "Blocked"),
            "000002": _row(90.0, "Next"),
            "000003": _row(80.0, "Third"),
            "600000": _row(70.0, "Other"),
        },
    )

    picked = select_candidates(
        inputs, set(), 100.0, max_new_positions=2, cooldown_symbols={"000001"}
    )

    assert [candidate.symbol for candidate in picked] == ["000002", "600000"]
    assert [candidate.rank_in_board for candidate in picked] == [1, 1]


def test_cooldown_none_or_empty_preserves_exact_output():
    inputs = _inputs(
        [_board("B1", "Board 1")],
        {"B1": ("000001", "000002")},
        {"000001": _row(10.0, "A"), "000002": _row(20.0, "B")},
    )
    baseline = select_candidates(inputs, set(), 100.0)

    assert select_candidates(inputs, set(), 100.0, cooldown_symbols=None) == baseline
    assert select_candidates(inputs, set(), 100.0, cooldown_symbols=[]) == baseline
    assert select_candidates(inputs, set(), 100.0, cooldown_symbols=set()) == baseline
    assert select_candidates(inputs, set(), 100.0, cooldown_symbols=["  "]) == baseline


def test_cooldown_normalizes_whitespace_case_and_dedupes():
    inputs = _inputs(
        [_board("B1", "Board 1")],
        {"B1": ("sh600000", "000001", "000002")},
        {
            "sh600000": _row(100.0, "A"),
            "000001": _row(90.0, "B"),
            "000002": _row(80.0, "C"),
        },
    )

    picked = select_candidates(
        inputs,
        set(),
        100.0,
        cooldown_symbols=[" SH600000 ", "sh600000", " 000001 ", "000001", "  "],
    )

    assert [candidate.symbol for candidate in picked] == ["000002"]
    assert picked[0].rank_in_board == 1


# ---------------------------------------------------------------------------
# 黑名单（news_context.blocked_symbols）与只读观察池
# ---------------------------------------------------------------------------


def test_blocked_symbols_excluded_and_do_not_consume_cap():
    inputs = _inputs(
        [_board("B1", "Board 1"), _board("B2", "Board 2")],
        {"B1": ("000001", "000002", "000003"), "B2": ("600000",)},
        {
            "000001": _row(100.0, "Blocked"),
            "000002": _row(90.0, "Next"),
            "000003": _row(80.0, "Third"),
            "600000": _row(70.0, "Other"),
        },
        blocked_symbols=(" 000001 ", "000001"),
    )

    picked = select_candidates(
        inputs,
        set(),
        100.0,
        max_new_positions=2,
        cooldown_symbols={"000002"},
    )

    assert [candidate.symbol for candidate in picked] == ["000003", "600000"]
    assert [candidate.rank_in_board for candidate in picked] == [1, 1]


def test_watchlist_ignores_budget_and_respects_filters_and_cap():
    inputs = _inputs(
        [_board("B1", "Board 1"), _board("B2", "Board 2")],
        {"B1": ("000001", "000002", "000003"), "B2": ("600000",)},
        {
            "000001": _row(100.0, "Held"),
            "000002": _row(90.0, "Blocked"),
            "000003": _row(80.0, "Cooldown"),
            "600000": _row(70.0, "Pick"),
        },
        blocked_symbols=("000002",),
    )

    picked = select_watchlist_candidates(
        inputs,
        {"000001"},
        max_new_positions=3,
        cooldown_symbols={"000003"},
    )
    assert [candidate.symbol for candidate in picked] == ["600000"]
    assert picked[0].rank_in_board == 1

    capped = select_watchlist_candidates(inputs, set(), max_new_positions=0)
    assert capped == []
    assert select_watchlist_candidates(_inputs([], {}, {}), set()) == []


def test_watchlist_shares_ordering_and_cap_with_executable_selection():
    inputs = _inputs(
        [_board("B1", "Board 1"), _board("B2", "Board 2")],
        {"B1": ("000001", "000002"), "B2": ("600000",)},
        {
            "000001": _row(10.0, "A"),
            "000002": _row(20.0, "B"),
            "600000": _row(15.0, "C"),
        },
    )

    expected = select_candidates(inputs, set(), 100.0, max_new_positions=2)
    watchlist = select_watchlist_candidates(inputs, set(), max_new_positions=2)
    assert watchlist == expected
    assert [candidate.symbol for candidate in watchlist] == ["000002", "600000"]
    assert select_candidates(inputs, set(), 0.0, max_new_positions=2) == []
