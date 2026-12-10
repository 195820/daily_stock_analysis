# -*- coding: utf-8 -*-
"""Node 7 空账户默认资金契约。

默认 10 万只在“无任何持仓且权益/现金<=0”时启用；有持仓但权益异常仍保持
fail-open 告警，不能用默认资金覆盖真实持仓。
"""

from __future__ import annotations

from types import SimpleNamespace

from src.got.node7.risk import build_risk_plan, compute_buy_budget
from src.got.nodes.portfolio_decision import (
    DEFAULT_ACCOUNT_CASH,
    PortfolioDecisionNode,
)
from src.services.portfolio_service import PortfolioService


def _snapshot(*, equity: float, cash: float, positions: list[dict]) -> dict:
    return {
        "total_equity": equity,
        "total_cash": cash,
        "total_market_value": 0.0,
        "accounts": [{"id": 1, "positions": positions}],
    }


def test_empty_account_negative_cash_defaults_to_100k(monkeypatch) -> None:
    monkeypatch.setattr(
        PortfolioService,
        "get_portfolio_snapshot",
        lambda self: _snapshot(equity=-8470.96, cash=-8470.96, positions=[]),
    )

    snapshot = PortfolioDecisionNode()._get_portfolio_snapshot()

    assert snapshot["default_cash"] is True
    assert snapshot["total_equity"] == DEFAULT_ACCOUNT_CASH == 100_000.0
    assert snapshot["total_cash"] == DEFAULT_ACCOUNT_CASH
    assert snapshot["default_cash_note"]

    plan = build_risk_plan(
        SimpleNamespace(
            market_regime={"regime": "bear"},
            final_position_limit=0.25,
        ),
        snapshot,
    )
    assert plan.equity_valid is True
    assert compute_buy_budget(plan) == 25_000.0
    assert any("默认资金" in warning for warning in plan.warnings)
    assert "默认资金" in plan.assessment.constraint_reasoning


def test_positions_with_invalid_equity_are_not_overridden(monkeypatch) -> None:
    monkeypatch.setattr(
        PortfolioService,
        "get_portfolio_snapshot",
        lambda self: _snapshot(
            equity=-1.0,
            cash=-1.0,
            positions=[{"symbol": "000001", "quantity": 100}],
        ),
    )

    snapshot = PortfolioDecisionNode()._get_portfolio_snapshot()

    assert not snapshot.get("default_cash")
    assert snapshot["total_equity"] == -1.0
    plan = build_risk_plan(
        SimpleNamespace(
            market_regime={"regime": "bear"},
            final_position_limit=0.25,
        ),
        snapshot,
    )
    assert plan.equity_valid is False
    assert compute_buy_budget(plan) == 0.0
