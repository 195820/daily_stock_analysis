# -*- coding: utf-8 -*-
"""Node 7 ``node7.risk`` 契约测试。

覆盖回撤分级缩放、权益无效 fail-open、买入冻结、买入预算、原始/截断仓位比、
体制止损与板块敞口上限。全部使用内存 dict / SimpleNamespace，不触 DB/网络。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.got.node7.risk import (
    DRAWDOWN_FLOOR,
    MAX_SINGLE_BOARD_PCT,
    MAX_SINGLE_STOCK_PCT,
    STOP_LOSS_BY_REGIME,
    apply_drawdown_scaling,
    build_risk_plan,
    compute_buy_budget,
)


@pytest.fixture(autouse=True)
def _isolated_database(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "node7_risk.db"))


def _unified(regime="bull", limit=0.8, sectors=None):
    unified = SimpleNamespace(
        market_regime={"regime": regime},
        final_position_limit=limit,
    )
    if sectors is not None:
        unified.confirmed_sectors = sectors
    return unified


def _portfolio(equity=1000.0, market_value=0.0, cash=0.0, positions=None):
    portfolio = {
        "total_equity": equity,
        "total_market_value": market_value,
        "total_cash": cash,
    }
    if positions is not None:
        portfolio["accounts"] = [{"positions": positions}]
    return portfolio


# ---------------------------------------------------------------------------
# 回撤分级缩放
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "drawdown, base, expected",
    [
        (0.04, 0.8, 0.8),
        (0.05, 0.8, 0.8),
        (0.10, 0.8, 0.6),
        (0.12, 0.8, 0.52),
        (0.15, 0.8, 0.4),
        (0.30, 0.8, 0.4),
        (-0.50, 0.8, 0.8),
    ],
)
def test_drawdown_bands(drawdown, base, expected):
    assert apply_drawdown_scaling(drawdown, base) == pytest.approx(expected)


def test_drawdown_floor_and_zero_base():
    assert DRAWDOWN_FLOOR == 0.20
    assert apply_drawdown_scaling(0.30, 0.30) == pytest.approx(0.20)
    # 基础上限低于下限时不得被抬高
    assert apply_drawdown_scaling(0.30, 0.10) == pytest.approx(0.10)
    # 基础 0 保持 0
    assert apply_drawdown_scaling(0.00, 0.00) == 0.0
    assert apply_drawdown_scaling(0.30, 0.00) == 0.0
    assert apply_drawdown_scaling(0.30, -0.5) == 0.0


# ---------------------------------------------------------------------------
# 权益无效 fail-open
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("equity", [0, -100, "bad", float("nan"), float("inf")])
def test_invalid_equity_skips_scaling_warns_and_zero_budget(equity):
    plan = build_risk_plan(
        _unified(limit=0.5),
        _portfolio(equity=equity, market_value=100.0, cash=50.0),
    )

    assert plan.equity_valid is False
    assert plan.assessment.position_limit == pytest.approx(0.5)  # 未做回撤缩放
    assert plan.current_position_ratio == 0.0
    assert plan.buy_frozen is False
    assert any("回撤缩放回退为无缩放" in warning for warning in plan.warnings)
    assert compute_buy_budget(plan) == 0.0


def test_non_dict_portfolio_fails_open():
    plan = build_risk_plan(_unified(limit=0.5), None)

    assert plan.equity_valid is False
    assert plan.total_equity == 0.0
    assert plan.assessment.position_limit == pytest.approx(0.5)
    assert compute_buy_budget(plan) == 0.0


# ---------------------------------------------------------------------------
# 买入冻结
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "market_value, expected_frozen",
    [
        (500.0, False),
        (500.01, True),
        (600.0, True),
    ],
)
def test_buy_frozen_when_market_value_exceeds_effective_limit(
    market_value, expected_frozen
):
    plan = build_risk_plan(
        _unified(limit=0.5),
        _portfolio(equity=1000.0, market_value=market_value, cash=1000.0),
    )

    assert plan.buy_frozen is expected_frozen
    if expected_frozen:
        assert any("买入冻结" in warning for warning in plan.warnings)
        assert compute_buy_budget(plan) == 0.0
    else:
        assert not any("买入冻结" in warning for warning in plan.warnings)


# ---------------------------------------------------------------------------
# 买入预算：min(目标仓位缺口, 现金)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "limit, market_value, cash, expected",
    [
        (0.5, 200.0, 100.0, 100.0),   # 缺口 300，现金约束
        (0.5, 200.0, 1000.0, 300.0),  # 缺口约束
        (0.8, 600.0, 1000.0, 200.0),  # 未冻结（600 < 800），缺口 200
        (0.8, 600.0, 50.0, 50.0),     # 现金约束
        (0.5, 500.0, 1000.0, 0.0),    # 缺口为 0
    ],
)
def test_compute_buy_budget_takes_min_of_gap_and_cash(
    limit, market_value, cash, expected
):
    plan = build_risk_plan(
        _unified(limit=limit),
        _portfolio(equity=1000.0, market_value=market_value, cash=cash),
    )

    assert plan.buy_frozen is False
    assert compute_buy_budget(plan) == pytest.approx(expected)


# ---------------------------------------------------------------------------
# 原始 vs 截断仓位比
# ---------------------------------------------------------------------------


def test_raw_position_ratio_is_kept_while_current_ratio_is_clipped():
    plan = build_risk_plan(
        _unified(limit=1.0),
        _portfolio(equity=1000.0, market_value=1500.0, cash=0.0),
    )

    assert plan.current_position_ratio == 1.0
    assert plan.assessment.current_position_ratio == 1.0
    assert plan.assessment.raw_position_ratio == pytest.approx(1.5)
    assert plan.buy_frozen is True


def test_negative_market_value_does_not_produce_negative_ratio():
    plan = build_risk_plan(
        _unified(limit=0.5),
        _portfolio(equity=1000.0, market_value=-100.0, cash=100.0),
    )

    assert plan.current_position_ratio == 0.0
    assert plan.assessment.raw_position_ratio == 0.0
    assert plan.buy_frozen is False


def test_build_risk_plan_applies_drawdown_scaling_to_limit():
    positions = [
        {"symbol": "000001", "avg_cost": 10.0, "quantity": 100.0, "last_price": 9.0}
    ]
    plan = build_risk_plan(
        _unified(limit=0.8),
        _portfolio(
            equity=1000.0,
            market_value=900.0,
            cash=100.0,
            positions=positions,
        ),
    )

    # 回撤 10% -> 倍数 0.75，0.8 * 0.75 = 0.6
    assert plan.assessment.position_limit == pytest.approx(0.6)
    assert plan.current_position_ratio == pytest.approx(0.9)
    assert plan.buy_frozen is True  # 900 > 0.6*1000
    assert any("回撤" in warning for warning in plan.warnings)


# ---------------------------------------------------------------------------
# 体制止损
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "regime, expected",
    [
        ("bear", -0.05),
        ("transition", -0.07),
        ("bull", -0.10),
        (None, -0.07),
        ("sideways", -0.07),
    ],
)
def test_stop_loss_threshold_by_regime(regime, expected):
    if regime is None:
        unified = SimpleNamespace(market_regime=None, final_position_limit=0.5)
    else:
        unified = _unified(regime=regime, limit=0.5)

    plan = build_risk_plan(unified, _portfolio(equity=1000.0))

    assert plan.regime == (regime if regime in STOP_LOSS_BY_REGIME else "transition")
    assert plan.stop_loss_threshold == pytest.approx(expected)
    assert plan.assessment.stop_loss_threshold == pytest.approx(expected)


# ---------------------------------------------------------------------------
# 板块敞口上限
# ---------------------------------------------------------------------------


def test_sector_exposure_map_only_actionable_named_boards():
    sectors = [
        {"classification": "actionable", "sector_name": "Alpha"},
        {"classification": "actionable", "sector_name": "Alpha"},
        {"classification": "actionable", "sector_name": "   "},
        {"classification": "caution", "sector_name": "Beta"},
        SimpleNamespace(classification="actionable", sector_name="Gamma"),
    ]

    plan = build_risk_plan(_unified(limit=0.5, sectors=sectors), _portfolio())

    assert plan.assessment.sector_exposure_limits == {
        "Alpha": MAX_SINGLE_BOARD_PCT,
        "Gamma": MAX_SINGLE_BOARD_PCT,
    }
    assert plan.max_single_board_pct == MAX_SINGLE_BOARD_PCT
    assert plan.max_single_stock_pct == MAX_SINGLE_STOCK_PCT


def test_sector_exposure_map_malformed_is_empty():
    unified = _unified(limit=0.5)
    unified.confirmed_sectors = "not-a-list"

    plan = build_risk_plan(unified, _portfolio())

    assert plan.assessment.sector_exposure_limits == {}
