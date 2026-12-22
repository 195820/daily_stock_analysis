# -*- coding: utf-8 -*-
"""Node 7 v2.0 薄壳端到端兼容回归。

验证 ``PortfolioDecisionNode.run`` 在隔离 DB + 固定快照/价格下仍产出下游可读的
``PortfolioDecision``，并保留决策编排层（reconcile/assemble）与归档接线：
- 风险 / 统一评分 / allocation 均非空，轮动与拥挤字段为空；
- trade_plans 通过 ``decision_plan.assemble`` 落为 pending；
- ``archive_phase2`` 不抛异常并生成 portfolio_decision.json；
- ``narrative_agents._symbols_from_holdings`` 仍走 ``_all_positions`` 全账户合并。

全部离线：DB 指向 tmp_path，价格与持仓快照注入，PIT 成分表用内存 stub。
"""

from __future__ import annotations

import asyncio
import copy
from datetime import date
from types import SimpleNamespace

import pytest

from src.config import Config
from src.got import archive as archive_module
from src.got.node7.adapter import Phase2InputAdapter
from src.got.nodes.portfolio_decision import PortfolioDecisionNode
from src.got.schemas import (
    MarketRegime,
    SectorContext,
    SectorIntel,
    UnifiedContext,
)
from src.storage import DatabaseManager, TradePlanRecord

AS_OF = date(2026, 12, 9)

SNAPSHOT = {
    "total_equity": 200_000.0,
    "total_market_value": 18_000.0,
    "total_cash": 130_000.0,
    "accounts": [
        {
            "positions": [
                {
                    "symbol": "600001",
                    "name": "减持股",
                    "quantity": 1000,
                    "avg_cost": 10.0,
                    "last_price": 10.0,
                },
                {
                    "symbol": "600002",
                    "name": "告警股",
                    "quantity": 500,
                    "avg_cost": 10.0,
                    "last_price": 10.0,
                },
            ]
        },
        {
            "positions": [
                {
                    "symbol": "600003",
                    "name": "持有股",
                    "quantity": 300,
                    "avg_cost": 10.0,
                    "last_price": 10.0,
                }
            ]
        },
    ],
}

WATCH_ALERTS = [
    {
        "code": "600001",
        "level": "reduce",
        "name": "减持股",
        "sector_name": "合成板块A",
        "reasons": ["破位", "主力流出"],
    },
    {
        "code": "600002",
        "level": "alert",
        "name": "告警股",
        "sector_name": "合成板块B",
        "reasons": ["量价背离"],
    },
    {
        "code": "600003",
        "level": "hold",
        "name": "持有股",
        "sector_name": "合成板块C",
        "reasons": [],
    },
]

SUPPLY_STOCKS = {
    "600010": {
        "name": "候选甲",
        "avg_amt_20d": 2_000_000_000.0,
        "is_healthy_tradeable": True,
    },
    "600011": {
        "name": "候选乙",
        "avg_amt_20d": 1_500_000_000.0,
        "is_healthy_tradeable": True,
    },
    "600020": {
        "name": "候选丙",
        "avg_amt_20d": 1_800_000_000.0,
        "is_healthy_tradeable": True,
    },
    "600030": {
        "name": "不健康候选",
        "avg_amt_20d": 9_000_000_000.0,
        "is_healthy_tradeable": False,
    },
}

BOARD_MEMBERS = {
    "BK001": {"codes": ["600010", "600011", "600030"]},
    "BK002": {"codes": ["600020"]},
}


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "node7_shell.db"))
    monkeypatch.setenv("GOT_HOLDINGS_LLM_REVIEW_SHADOW", "0")
    monkeypatch.setenv("GOT_HOLDINGS_ONBOARDING_AGENT", "0")
    Config.reset_instance()
    DatabaseManager.reset_instance()
    db = DatabaseManager.get_instance()
    try:
        yield db
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def _unified() -> UnifiedContext:
    return UnifiedContext(
        status="normal",
        unified_signal="neutral",
        overall_confidence=0.8,
        final_position_limit=0.80,
        market_regime=MarketRegime(regime="bull", risk_budget=0.6),
        confirmed_sectors=[
            SectorIntel(
                sector_name="合成板块A",
                sector_code="BK001",
                classification="actionable",
                composite_score=85.0,
                sector_role="mainline",
            ),
            SectorIntel(
                sector_name="合成板块B",
                sector_code="BK002",
                classification="actionable",
                composite_score=70.0,
                sector_role="mainline",
            ),
            SectorIntel(
                sector_name="观察板块C",
                sector_code="BK003",
                classification="watch",
                composite_score=99.0,
                sector_role="mainline",
            ),
        ],
        node6_v5_meta={"watch_alerts": WATCH_ALERTS},
    )


def _sector_context() -> SectorContext:
    return SectorContext(defensive_supply={"stocks": SUPPLY_STOCKS})


def _patch_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(
        PortfolioDecisionNode,
        "_get_portfolio_snapshot",
        lambda self: copy.deepcopy(SNAPSHOT),
    )
    monkeypatch.setattr(
        PortfolioDecisionNode,
        "_get_realtime_price",
        lambda self, symbol: 10.0,
    )
    monkeypatch.setattr(
        "src.got.node2.sector_tiers.load_tier_metadata",
        lambda as_of=None, **kwargs: SimpleNamespace(members=copy.deepcopy(BOARD_MEMBERS)),
    )
    archive_dir = tmp_path / "got_daily"
    monkeypatch.setattr(archive_module, "_default_base_dir", lambda: archive_dir)
    return archive_dir


def test_shell_run_produces_decision_and_pending_trade_plans(
    isolated_db, tmp_path, monkeypatch
) -> None:
    archive_dir = _patch_runtime(monkeypatch, tmp_path)

    node = PortfolioDecisionNode()
    decision = asyncio.run(
        node.run(
            _unified(),
            None,  # v2.0 不消费 MarketContext
            _sector_context(),
            None,  # v2.0 不消费 CapitalContext
            None,  # v2.0 不消费 NewsContext
            None,  # v2.0 不消费 SentimentContext
            bar_complete=True,
            as_of=AS_OF,
        )
    )

    # ── 风险 / 评分 / 配仓均被填充 ──
    assert decision.status == "normal"
    assert decision.risk_assessment.position_limit == pytest.approx(0.80)
    assert decision.risk_assessment.current_position_ratio == pytest.approx(0.09)
    assert decision.risk_assessment.stop_loss_threshold == pytest.approx(-0.10)

    scored_symbols = [row.symbol for row in decision.unified_scoring]
    assert scored_symbols == ["600001", "600002", "600003", "600010", "600020", "600011"]
    assert sum(1 for row in decision.unified_scoring if row.is_holding) == 3

    allocations = {item.symbol: item for item in decision.allocation}
    assert set(allocations) == {"600001", "600010", "600020", "600011"}
    # reduce 告警 → 减半 1000 → 500 股，卖出动作
    assert allocations["600001"].action == "sell"
    assert allocations["600001"].quantity_delta == -500
    assert allocations["600001"].target_quantity == 500
    # alert / hold 持仓不产生交易
    assert "600002" not in allocations
    assert "600003" not in allocations
    for symbol in ("600010", "600020", "600011"):
        assert allocations[symbol].action == "buy"
        assert allocations[symbol].is_ambush_entry is False
    assert sum(
        item.target_value for item in decision.allocation if item.action == "buy"
    ) <= 130_000.0
    assert "卖出 1 笔、买入 3 笔" in decision.summary

    # ── 预算>0 时只读观察池保持空 ──
    assert decision.frozen_buy_watchlist == []

    # ── v2.0 已退役字段保持空 ──
    assert decision.rotation_signals == []
    assert decision.crowding_warnings == []
    assert decision.ambush_exit_signals == []

    # ── LLM 影子开关关闭：留痕但零调用 ──
    assert decision.holdings_llm_review_shadow["enabled"] is False
    assert decision.holdings_llm_review_shadow["items"] == []

    # ── decision_plan.assemble 已落 trade_plans ──
    assert any(
        "当日计划装配: 4 条写入 trade_plans" in line
        for line in decision.trade_plan_log
    )
    session = isolated_db.get_session()
    try:
        plans = [
            (plan.symbol, plan.action, plan.execution_status)
            for plan in session.query(TradePlanRecord)
            .filter(TradePlanRecord.plan_date == AS_OF)
            .all()
        ]
    finally:
        session.close()

    assert len(plans) == 4
    assert {symbol for symbol, _, _ in plans} == set(allocations)
    assert all(status == "pending" for _, _, status in plans)

    # ── archive_phase2 不抛异常并落 portfolio_decision.json ──
    archive_module.archive_phase2(decision, AS_OF)
    archived = archive_dir / AS_OF.strftime("%Y%m%d") / "portfolio_decision.json"
    assert archived.is_file()
    assert "portfolio_decision.json" in {p.name for p in archived.parent.iterdir()}


def test_shell_zero_buy_budget_emits_readonly_frozen_watchlist(
    isolated_db, tmp_path, monkeypatch
) -> None:
    """满仓/预算为 0：只读观察池仅展示，不进入 allocation/trade_plans。"""
    _patch_runtime(monkeypatch, tmp_path)
    full_snapshot = copy.deepcopy(SNAPSHOT)
    full_snapshot["total_market_value"] = 180_000.0
    full_snapshot["total_cash"] = 20_000.0
    monkeypatch.setattr(
        PortfolioDecisionNode,
        "_get_portfolio_snapshot",
        lambda self: copy.deepcopy(full_snapshot),
    )

    node = PortfolioDecisionNode()
    decision = asyncio.run(
        node.run(
            _unified(),
            None,
            _sector_context(),
            None,
            None,
            None,
            as_of=AS_OF,
        )
    )

    frozen = decision.frozen_buy_watchlist
    assert frozen
    assert {row["symbol"] for row in frozen} == {"600010", "600011", "600020"}
    assert set(frozen[0]) == {
        "symbol",
        "name",
        "board_code",
        "board_name",
        "board_rank",
        "avg_amt_20d",
        "rank_in_board",
        "ref_price",
        "theoretical_stop_loss",
        "executable",
    }
    assert all(row["executable"] is False for row in frozen)
    assert frozen[0]["board_rank"] == 1
    frozen_symbols = {row["symbol"] for row in frozen}

    assert all(item.action != "buy" for item in decision.allocation)
    assert frozen_symbols.isdisjoint({item.symbol for item in decision.allocation})
    assert "无可买候选" not in decision.reasoning
    assert "只读观察池 3 只" in decision.reasoning

    session = isolated_db.get_session()
    try:
        plans = [
            plan.symbol
            for plan in session.query(TradePlanRecord)
            .filter(TradePlanRecord.plan_date == AS_OF)
            .all()
        ]
    finally:
        session.close()
    assert "600020" not in plans
    assert frozen_symbols.isdisjoint(set(plans))


def test_shell_skips_boards_without_pit_members(isolated_db, tmp_path, monkeypatch) -> None:
    """只有 BK001 有 PIT 成分：即便 BK002 可操作也不得凭空造候选。"""
    _patch_runtime(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "src.got.node2.sector_tiers.load_tier_metadata",
        lambda as_of=None, **kwargs: SimpleNamespace(
            members={"BK001": {"codes": ["600010"]}}
        ),
    )

    node = PortfolioDecisionNode()
    decision = asyncio.run(
        node.run(
            _unified(),
            None,
            _sector_context(),
            None,
            None,
            None,
            as_of=AS_OF,
        )
    )

    buys = [item for item in decision.allocation if item.action == "buy"]
    assert [item.symbol for item in buys] == ["600010"]
    assert "600020" not in {row.symbol for row in decision.unified_scoring}


def test_shell_adapter_members_come_from_patched_pit(monkeypatch) -> None:
    """适配器确实消费注入的 PIT 成员/供数表（防止 shell 测试空跑）。"""
    monkeypatch.setattr(
        "src.got.node2.sector_tiers.load_tier_metadata",
        lambda as_of=None, **kwargs: SimpleNamespace(members=copy.deepcopy(BOARD_MEMBERS)),
    )

    inputs = Phase2InputAdapter.from_contexts(_unified(), _sector_context(), AS_OF)

    assert [board.board_code for board in inputs.actionable_boards] == ["BK001", "BK002"]
    assert inputs.board_members["BK001"] == ("600010", "600011", "600030")
    assert inputs.board_members["BK002"] == ("600020",)
    assert inputs.supply_stocks["600010"]["is_healthy_tradeable"] is True
    assert set(inputs.watch_alerts) == {"600001", "600002"}
    assert inputs.watch_alerts["600001"].level == "reduce"


def test_narrative_holdings_still_uses_all_positions(monkeypatch) -> None:
    from src.got import narrative_agents

    calls = []
    original = PortfolioDecisionNode._all_positions

    def tracking(portfolio):
        calls.append(portfolio)
        return original(portfolio)

    monkeypatch.setattr(
        PortfolioDecisionNode, "_all_positions", staticmethod(tracking)
    )

    snapshot = copy.deepcopy(SNAPSHOT)
    rows = narrative_agents._symbols_from_holdings(snapshot)

    assert calls == [snapshot]
    assert [row["symbol"] for row in rows] == ["600001", "600002", "600003"]
    assert rows[0]["name"] == "减持股"
