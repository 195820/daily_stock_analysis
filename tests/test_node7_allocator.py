# -*- coding: utf-8 -*-
"""Node 7 v2.0 等权配仓（allocator）消费面回归。

覆盖：
- EXIT / REDUCE ``TradeAllocation`` 字段与跳过路径（数量<=0、价格<=0、非法减仓量）；
- 买入等权、100 股整手、单股 / 单板块硬上限、预算总量约束；
- 下游 ``UnifiedScoringResult`` 最小投影（持仓 + 全部候选、扁平分 50、五维键）；
- 摘要 / 警告 / 确定性 reasoning 中可被下游读取的事实。

全部纯本地：价格注入 ``price_fetcher``，无网络、无数据库。
"""

from __future__ import annotations

from datetime import date

import pytest

from src.got.node7.adapter import BoardSpec
from src.got.node7.allocator import (
    DIMENSION_KEYS,
    FLAT_COMPOSITE,
    NO_TRADE_SUMMARY,
    allocate,
)
from src.got.node7.holdings_review import HoldingDecision
from src.got.node7.risk import RiskPlan
from src.got.node7.selector import Candidate
from src.got.schemas import PortfolioRiskAssessment

AS_OF = date(2026, 12, 9)


def _risk(
    *,
    equity: float = 1_000_000.0,
    max_stock: float = 0.15,
    max_board: float = 0.30,
    stop_loss: float = -0.07,
    warnings=(),
) -> RiskPlan:
    assessment = PortfolioRiskAssessment(
        position_limit=0.80,
        current_position_ratio=0.10,
        stop_loss_threshold=stop_loss,
        constraint_reasoning="测试约束",
    )
    return RiskPlan(
        assessment=assessment,
        regime="bull",
        stop_loss_threshold=stop_loss,
        max_single_stock_pct=max_stock,
        max_single_board_pct=max_board,
        total_equity=equity,
        total_market_value=equity * 0.10,
        total_cash=equity,
        current_position_ratio=0.10,
        buy_frozen=False,
        equity_valid=True,
        warnings=tuple(warnings),
    )


def _holding(
    symbol: str,
    *,
    quantity: int = 1000,
    last_price: float = 10.0,
    action: str = "HOLD",
    reason_code: str = "no_alert",
    alert_level: str = "hold",
    reduce_quantity: int = 0,
    pnl: float = -0.02,
) -> HoldingDecision:
    return HoldingDecision(
        symbol=symbol,
        name=f"持仓{symbol}",
        quantity=quantity,
        avg_cost=10.0,
        last_price=last_price,
        pnl_pct_decimal=pnl,
        action=action,
        reason_code=reason_code,
        reason=f"{symbol} 确定性理由",
        alert_level=alert_level,
        freeze_add=False,
        reduce_quantity=reduce_quantity,
        target_quantity=quantity - reduce_quantity,
        thesis_state="intact",
        sector_name="合成板块",
    )


def _candidate(
    symbol: str,
    board_code: str = "BK001",
    board_name: str = "合成板块",
    avg_amt: float = 1_000_000_000.0,
    rank: int = 1,
) -> Candidate:
    return Candidate(
        symbol=symbol,
        name=f"候选{symbol}",
        board_code=board_code,
        board_name=board_name,
        avg_amt_20d=avg_amt,
        rank_in_board=rank,
    )


def _board_meta(*specs: BoardSpec) -> dict[str, BoardSpec]:
    return {spec.board_code: spec for spec in specs}


def _prices(mapping: dict[str, float]):
    def fetch(symbol: str) -> float:
        return mapping.get(symbol, 0.0)

    return fetch


# ── 卖出路径 ──────────────────────────────────────────────────────────────


def test_exit_allocation_fields() -> None:
    decision = _holding(
        "600001",
        quantity=1000,
        last_price=12.5,
        action="EXIT",
        reason_code="stop_loss",
        alert_level="reduce",
        reduce_quantity=1000,
        pnl=-0.10,
    )

    result = allocate(
        _risk(),
        [decision],
        [],
        {},
        0.0,
        _prices({}),
        AS_OF,
        _board_meta(),
    )

    assert len(result.allocations) == 1
    allocation = result.allocations[0]
    assert allocation.symbol == "600001"
    assert allocation.name == "持仓600001"
    assert allocation.action == "sell"
    assert allocation.target_quantity == 0
    assert allocation.target_value == 0.0
    assert allocation.current_quantity == 1000
    assert allocation.quantity_delta == -1000
    assert allocation.price_range[0] == pytest.approx(12.5 * 0.95)
    assert allocation.price_range[1] == pytest.approx(12.5)
    assert allocation.expected_return == pytest.approx(-0.10)
    assert allocation.stop_loss == 0.0
    assert allocation.risk_reward_ratio == 0.0
    assert allocation.confidence == pytest.approx(0.9)
    assert allocation.is_ambush_entry is False
    assert allocation.reasoning == decision.reason


def test_reduce_allocation_keeps_remaining_position() -> None:
    decision = _holding(
        "600001",
        quantity=1000,
        last_price=10.0,
        action="REDUCE",
        reason_code="watch_reduce",
        alert_level="reduce",
        reduce_quantity=300,
    )

    result = allocate(
        _risk(stop_loss=-0.07),
        [decision],
        [],
        {},
        0.0,
        _prices({}),
        AS_OF,
        _board_meta(),
    )

    allocation = result.allocations[0]
    assert allocation.action == "sell"
    assert allocation.target_quantity == 700
    assert allocation.target_value == pytest.approx(7000.0)
    assert allocation.current_quantity == 1000
    assert allocation.quantity_delta == -300
    assert allocation.price_range[0] == pytest.approx(9.8)
    assert allocation.price_range[1] == pytest.approx(10.0)
    assert allocation.stop_loss == pytest.approx(9.3)  # 10 * (1 - 0.07)
    assert allocation.confidence == pytest.approx(0.8)
    assert allocation.is_ambush_entry is False


def test_sell_skip_paths_emit_warnings() -> None:
    decisions = [
        _holding(
            "600001",
            action="REDUCE",
            alert_level="reduce",
            reduce_quantity=0,
        ),
        _holding(
            "600002",
            action="REDUCE",
            alert_level="reduce",
            reduce_quantity=1000,
        ),
        _holding("600003", quantity=0, action="EXIT", reduce_quantity=0),
        _holding("600004", quantity=100, last_price=0.0, action="EXIT"),
    ]

    result = allocate(
        _risk(),
        decisions,
        [],
        {},
        0.0,
        _prices({}),
        AS_OF,
        _board_meta(),
    )

    assert result.allocations == []
    joined = " | ".join(result.warnings)
    assert "持仓 600001 减仓跳过：减仓股数<=0" in joined
    assert "持仓 600002 减仓跳过：减仓股数>=持仓股数" in joined
    assert "持仓 600003 数量<=0" in joined
    assert "持仓 600004(持仓600004) 价格缺失" in joined


# ── 买入路径 ──────────────────────────────────────────────────────────────


def test_equal_weight_buys_and_budget_total() -> None:
    candidates = [
        _candidate("600010", board_code="BK001", board_name="板块甲"),
        _candidate("600020", board_code="BK002", board_name="板块乙"),
    ]
    holding = _holding("600001", quantity=500)

    result = allocate(
        _risk(equity=1_000_000.0),
        [holding],
        candidates,
        {},
        60_000.0,
        _prices({"600010": 10.0, "600020": 10.0}),
        AS_OF,
        _board_meta(
            BoardSpec("BK001", "板块甲"),
            BoardSpec("BK002", "板块乙"),
        ),
    )

    assert result.bought_symbols == ["600010", "600020"]
    buys = [a for a in result.allocations if a.action == "buy"]
    assert len(buys) == 2
    for allocation in buys:
        assert allocation.target_quantity == 3000  # 每只 30,000 / 10
        assert allocation.target_value == pytest.approx(30_000.0)
        assert allocation.quantity_delta == 3000
        assert allocation.current_quantity == 0
        assert allocation.is_ambush_entry is False
        assert allocation.sector_limit_detail["branch"] == "equal_weight"
        assert allocation.sector_limit_detail["stock_limit"] == pytest.approx(0.15)
        assert allocation.intraday_snapshot is False

    assert sum(a.target_value for a in buys) <= 60_000.0


def test_100_share_floor_and_price_unavailable_rejection() -> None:
    candidates = [
        _candidate("600010", board_code="BK001", board_name="板块甲"),
        _candidate("600020", board_code="BK002", board_name="板块乙"),
    ]

    result = allocate(
        _risk(),
        [],
        candidates,
        {},
        20_000.0,
        _prices({"600010": 33.0, "600020": 0.0}),
        AS_OF,
        _board_meta(
            BoardSpec("BK001", "板块甲"),
            BoardSpec("BK002", "板块乙"),
        ),
    )

    assert result.bought_symbols == ["600010"]
    buy = result.allocations[0]
    # 10,000 / 33 = 303.03 → 向下取整到 3 手 = 300 股
    assert buy.target_quantity == 300
    assert buy.target_value == pytest.approx(9_900.0)
    assert buy.target_value <= 10_000.0
    assert any("600020" in warning and "价格无效" in warning for warning in result.warnings)


def test_stock_and_board_caps_limit_each_buy() -> None:
    # 三个候选同属一个板块；单股 15%、单板块 20% 应先于等权预算生效。
    candidates = [
        _candidate("600010", rank=1),
        _candidate("600020", rank=2),
        _candidate("600030", rank=3),
    ]

    result = allocate(
        _risk(equity=100_000.0, max_stock=0.15, max_board=0.20),
        [],
        candidates,
        {},
        90_000.0,
        _prices({"600010": 10.0, "600020": 10.0, "600030": 10.0}),
        AS_OF,
        _board_meta(BoardSpec("BK001", "合成板块")),
    )

    buys = [a for a in result.allocations if a.action == "buy"]
    assert result.bought_symbols == ["600010", "600020"]

    # 单股上限 15,000 → 1,500 股；板块剩余额度 5,000 → 500 股
    assert buys[0].target_value == pytest.approx(15_000.0)
    assert buys[0].target_quantity == 1500
    assert buys[1].target_value == pytest.approx(5_000.0)
    assert buys[1].target_quantity == 500
    assert sum(a.target_value for a in buys) == pytest.approx(20_000.0)
    assert sum(a.target_value for a in buys) <= 0.20 * 100_000.0

    assert any(
        "600030" in warning and "可用额度<=0" in warning
        for warning in result.warnings
    )

    rejected_row = next(
        row for row in result.unified_scoring if row.symbol == "600030"
    )
    assert rejected_row.is_holding is False
    assert "未配仓" in rejected_row.reasoning


def test_stock_cap_binds_when_budget_is_large() -> None:
    result = allocate(
        _risk(equity=100_000.0, max_stock=0.10, max_board=0.90),
        [],
        [_candidate("600010")],
        {},
        100_000.0,
        _prices({"600010": 10.0}),
        AS_OF,
        _board_meta(BoardSpec("BK001", "合成板块")),
    )

    buy = result.allocations[0]
    assert buy.target_value == pytest.approx(10_000.0)  # 10% * 100,000
    assert buy.target_quantity == 1000
    assert buy.sector_limit_detail["stock_limit"] == pytest.approx(0.10)


def test_unified_scoring_projects_holdings_and_all_candidates() -> None:
    holding = _holding(
        "600001",
        action="REDUCE",
        reason_code="watch_reduce",
        alert_level="reduce",
        reduce_quantity=500,
    )
    candidates = [
        _candidate("600010", board_code="BK001", board_name="板块甲"),
        _candidate("600020", board_code="BK002", board_name="板块乙"),
    ]

    result = allocate(
        _risk(),
        [holding],
        candidates,
        {},
        20_000.0,
        _prices({"600010": 10.0, "600020": 1_000_000.0}),
        AS_OF,
        _board_meta(
            BoardSpec("BK001", "板块甲"),
            BoardSpec("BK002", "板块乙"),
        ),
    )

    assert [row.symbol for row in result.unified_scoring] == [
        "600001",
        "600010",
        "600020",
    ]

    holding_row = result.unified_scoring[0]
    assert holding_row.is_holding is True
    assert holding_row.composite_score == FLAT_COMPOSITE
    assert holding_row.dimension_scores == {key: 0.0 for key in DIMENSION_KEYS}
    assert holding_row.action_recommendation == "reduce"
    assert holding_row.action_reason_code == "watch_reduce"
    assert holding_row.sector_name == "合成板块"

    first_candidate = result.unified_scoring[1]
    assert first_candidate.is_holding is False
    assert first_candidate.composite_score == FLAT_COMPOSITE
    assert first_candidate.dimension_scores == {key: 0.0 for key in DIMENSION_KEYS}
    assert first_candidate.action_recommendation == "buy_trend"
    assert first_candidate.sector_name == "板块甲"
    assert first_candidate.sector_classification == "actionable"

    # 整手不足被拒的候选仍留在评分投影里，并带可读拒绝原因
    rejected = result.unified_scoring[2]
    assert rejected.symbol == "600020"
    assert "未配仓" in rejected.reasoning
    assert "100 股需" in rejected.reasoning


# ── 摘要 / 警告 / 推理 ─────────────────────────────────────────────────────


def test_summary_warnings_and_reasoning_contain_consumer_facts() -> None:
    sell = _holding(
        "600001",
        action="EXIT",
        reason_code="stop_loss",
        alert_level="reduce",
        reduce_quantity=1000,
        pnl=-0.12,
    )
    buy_candidate = _candidate("600010", board_code="BK001", board_name="合成板块")

    result = allocate(
        _risk(warnings=("风险计划告警",), stop_loss=-0.07),
        [sell],
        [buy_candidate],
        {},
        10_000.0,
        _prices({"600010": 33.0}),
        AS_OF,
        _board_meta(BoardSpec("BK001", "合成板块")),
    )

    assert result.summary == "卖出 1 笔、买入 1 笔（买入金额合计 ¥9,900）。"
    assert result.warnings[0] == "风险计划告警"
    alert_warnings = [
        warning
        for warning in result.warnings
        if "持仓 600001 触发告警 reduce" in warning
    ]
    assert alert_warnings
    assert "stop_loss" in alert_warnings[0]
    assert "处置见【持仓处置】" in alert_warnings[0]
    assert "600001 确定性理由" not in alert_warnings[0]

    reasoning = result.reasoning
    assert "Node 7 v2.0 确定性配仓（2026-12-09）" in reasoning
    assert "体制=bull" in reasoning
    assert "单股上限=15%" in reasoning
    assert "单板块上限=30%" in reasoning
    assert "【持仓处置】" in reasoning
    assert "600001" in reasoning and "EXIT" in reasoning
    assert "【板块粗选】" in reasoning
    assert "合成板块（BK001）" in reasoning
    assert "【配仓】" in reasoning
    assert "等权每只预算 ¥10,000" in reasoning
    assert "买入 300 股" in reasoning
    assert "买入金额 ¥9,900" in reasoning


def test_no_budget_uses_no_trade_summary_and_reasoning() -> None:
    candidate = _candidate("600010", board_code="BK001", board_name="合成板块")

    result = allocate(
        _risk(),
        [],
        [candidate],
        {},
        0.0,
        _prices({"600010": 10.0}),
        AS_OF,
        _board_meta(BoardSpec("BK001", "合成板块")),
    )

    assert result.allocations == []
    assert result.bought_symbols == []
    assert result.summary == NO_TRADE_SUMMARY
    assert "买入预算为 0" in result.reasoning
    assert "无持仓处置" in result.reasoning
    # 候选仍进入统一评分投影，供下游展示“看过但没买”
    assert [row.symbol for row in result.unified_scoring] == ["600010"]


def test_zero_budget_reasoning_skips_unbuyable_line_and_reports_frozen_watchlist() -> None:
    result = allocate(
        _risk(),
        [],
        [],
        {},
        0.0,
        _prices({}),
        AS_OF,
        _board_meta(BoardSpec("BK001", "合成板块")),
        frozen_watchlist_count=3,
    )

    reasoning = result.reasoning
    assert "无可买候选" not in reasoning
    assert "只读观察池 3 只" in reasoning
    assert "frozen_buy_watchlist" in reasoning
    assert "不进入 allocation/trade_plans" in reasoning
    assert "买入预算为 0" in reasoning
