# -*- coding: utf-8 -*-
"""Node 7 ``node7.risk`` 契约测试。

覆盖回撤分级缩放、权益无效 fail-open、买入冻结、买入预算、原始/截断仓位比、
体制止损与板块敞口上限。全部使用内存 dict / SimpleNamespace，不触 DB/网络。
"""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import pytest

from src.got.node7.holdings_review import HoldingDecision
from src.got.node7.risk import (
    DRAWDOWN_FLOOR,
    MAX_SINGLE_BOARD_PCT,
    MAX_SINGLE_STOCK_PCT,
    OVERWEIGHT_MULTIPLE,
    OVERWEIGHT_STREAK_DAYS,
    OVERWEIGHT_TRIM_CAP,
    OVERWEIGHT_TRIM_STEP,
    STOP_LOSS_BY_REGIME,
    apply_drawdown_scaling,
    apply_overweight_trim,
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


# ---------------------------------------------------------------------------
# 持续超配渐进降仓
# ---------------------------------------------------------------------------


def _overweight_inputs():
    return _unified(limit=0.5), _portfolio(equity=1000.0, market_value=1200.0, cash=0.0)


def _safe_inputs():
    return _unified(limit=0.5), _portfolio(equity=1000.0, market_value=400.0, cash=600.0)


def test_overweight_constants_have_expected_contract():
    assert OVERWEIGHT_MULTIPLE == 2.0
    assert OVERWEIGHT_STREAK_DAYS == 3
    assert OVERWEIGHT_TRIM_STEP == 0.10
    assert OVERWEIGHT_TRIM_CAP == 0.30


def test_build_risk_plan_without_as_of_keeps_defaults_and_no_state_io(tmp_path):
    state_path = tmp_path / "nested" / "risk_state.json"
    unified, portfolio = _overweight_inputs()

    plan = build_risk_plan(unified, portfolio, state_path=state_path)

    assert plan.overweight_days == 0
    assert plan.overweight_de_risk is False
    assert plan.overweight_trim_fraction == 0.0
    assert not state_path.exists()
    assert not state_path.parent.exists()
    assert any("2 倍" in warning for warning in plan.warnings)


def test_overweight_streak_progresses_trim_and_same_day_is_idempotent(tmp_path):
    state_path = tmp_path / "risk_state.json"
    unified, portfolio = _overweight_inputs()
    dates = [date(2026, 12, d) for d in range(1, 6)]
    expected_trims = {1: 0.0, 2: 0.0, 3: 0.1, 4: 0.2, 5: 0.3}

    for day, as_of in enumerate(dates, start=1):
        plan = build_risk_plan(
            unified, portfolio, as_of=as_of, state_path=state_path
        )
        assert plan.overweight_days == day
        assert plan.overweight_de_risk is (day >= 3)
        assert plan.overweight_trim_fraction == pytest.approx(expected_trims[day])
        if day >= 3:
            assert any("渐进降仓" in warning for warning in plan.warnings)
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        expected_saved = {
            "as_of": as_of.isoformat(),
            "streak": day,
            "buffered_position_limit": 0.5,
        }
        if day >= 2:
            expected_saved["prev_buffered_position_limit"] = 0.5
        assert saved == expected_saved

        # 同一交易日重复运行：幂等，不重复累加（必须在推进到下一交易日之前）
        rerun = build_risk_plan(
            unified, portfolio, as_of=as_of, state_path=state_path
        )
        assert rerun.overweight_days == day
        assert rerun.overweight_de_risk is (day >= 3)
        assert rerun.overweight_trim_fraction == pytest.approx(expected_trims[day])
        assert json.loads(state_path.read_text(encoding="utf-8")) == saved


def test_overweight_streak_resets_when_no_longer_overweight(tmp_path):
    state_path = tmp_path / "risk_state.json"
    over_unified, over_portfolio = _overweight_inputs()
    safe_unified, safe_portfolio = _safe_inputs()

    for day in range(1, 5):
        build_risk_plan(
            over_unified,
            over_portfolio,
            as_of=date(2026, 12, day),
            state_path=state_path,
        )

    reset = build_risk_plan(
        safe_unified,
        safe_portfolio,
        as_of=date(2026, 12, 5),
        state_path=state_path,
    )
    assert reset.overweight_days == 0
    assert reset.overweight_de_risk is False
    assert reset.overweight_trim_fraction == 0.0
    assert json.loads(state_path.read_text(encoding="utf-8")) == {
        "as_of": "2026-12-05",
        "streak": 0,
        "buffered_position_limit": 0.5,
        "prev_buffered_position_limit": 0.5,
    }

    restart = build_risk_plan(
        over_unified,
        over_portfolio,
        as_of=date(2026, 12, 6),
        state_path=state_path,
    )
    assert restart.overweight_days == 1
    assert restart.overweight_de_risk is False


@pytest.mark.parametrize(
    "payload",
    [
        "{not-json",
        "[]",
        json.dumps({"as_of": "not-a-date", "streak": 5}),
        json.dumps({"as_of": "2026-12-01", "streak": -3}),
        json.dumps({"as_of": "2026-12-01", "streak": "five"}),
        json.dumps({"as_of": "2026-12-20", "streak": 9}),
    ],
)
def test_invalid_or_future_state_is_fail_open(tmp_path, payload):
    state_path = tmp_path / "risk_state.json"
    state_path.write_text(payload, encoding="utf-8")
    unified, portfolio = _overweight_inputs()

    plan = build_risk_plan(
        unified,
        portfolio,
        as_of=date(2026, 12, 10),
        state_path=state_path,
    )

    assert plan.overweight_days == 1
    assert plan.overweight_de_risk is False
    assert plan.overweight_trim_fraction == 0.0
    assert json.loads(state_path.read_text(encoding="utf-8")) == {
        "as_of": "2026-12-10",
        "streak": 1,
        "buffered_position_limit": 0.5,
    }


def test_zero_limit_with_positive_market_value_is_overweight(tmp_path):
    state_path = tmp_path / "risk_state.json"
    unified = _unified(limit=0.0)
    portfolio = _portfolio(equity=1000.0, market_value=10.0, cash=0.0)

    plan = build_risk_plan(
        unified,
        portfolio,
        as_of=date(2026, 12, 1),
        state_path=state_path,
    )

    assert plan.overweight_days == 1
    assert plan.overweight_de_risk is False


def test_state_path_env_override_is_used(tmp_path, monkeypatch):
    env_state = tmp_path / "override" / "risk_state.json"
    monkeypatch.setenv("GOT_NODE7_RISK_STATE_PATH", str(env_state))
    monkeypatch.chdir(tmp_path)
    unified, portfolio = _overweight_inputs()

    first = build_risk_plan(
        unified, portfolio, as_of=date(2026, 12, 1)
    )
    second = build_risk_plan(
        unified, portfolio, as_of=date(2026, 12, 2)
    )

    assert first.overweight_days == 1
    assert second.overweight_days == 2
    assert json.loads(env_state.read_text(encoding="utf-8")) == {
        "as_of": "2026-12-02",
        "streak": 2,
        "buffered_position_limit": 0.5,
        "prev_buffered_position_limit": 0.5,
    }
    assert not (tmp_path / "data" / "got_node7" / "risk_state.json").exists()


def _decision(
    symbol="000001",
    action="HOLD",
    quantity=1000,
    reason="未触发红灯，维持持有",
    reason_code="no_alert",
    alert_level="hold",
    thesis_state="intact",
    sector_name="Alpha",
):
    return HoldingDecision(
        symbol=symbol,
        name=f"Name-{symbol}",
        quantity=quantity,
        avg_cost=10.0,
        last_price=11.0,
        pnl_pct_decimal=0.1,
        action=action,
        reason_code=reason_code,
        reason=reason,
        alert_level=alert_level,
        freeze_add=False,
        reduce_quantity=0,
        target_quantity=quantity,
        thesis_state=thesis_state,
        sector_name=sector_name,
    )


def _trim_risk(de_risk=True, fraction=0.1):
    return SimpleNamespace(
        overweight_de_risk=de_risk,
        overweight_trim_fraction=fraction,
    )


def test_apply_overweight_trim_noop_returns_copy_when_disabled():
    decisions = [_decision()]

    for risk in (_trim_risk(de_risk=False), _trim_risk(fraction=0.0)):
        result = apply_overweight_trim(decisions, risk)
        assert result == decisions
        assert result is not decisions
        assert result[0] is decisions[0]
        assert decisions[0].action == "HOLD"


def test_apply_overweight_trim_only_trims_hold_and_preserves_fields():
    hold = _decision(symbol="000001", quantity=1000, reason="原始理由")
    reduce = _decision(symbol="000002", action="REDUCE", quantity=800)
    exit_ = _decision(symbol="000003", action="EXIT", quantity=500)
    tiny = _decision(symbol="000004", quantity=100)
    odd_lot = _decision(
        symbol="000005",
        quantity=1050,
        alert_level="alert",
        thesis_state="drift_watch",
        sector_name="Beta",
    )
    decisions = [hold, reduce, exit_, tiny, odd_lot]

    result = apply_overweight_trim(decisions, _trim_risk(fraction=0.1))

    assert [item.symbol for item in result] == [
        "000001",
        "000002",
        "000003",
        "000004",
        "000005",
    ]
    trimmed = result[0]
    assert trimmed is not hold
    assert hold.action == "HOLD" and hold.reduce_quantity == 0  # 原对象不被改动
    assert trimmed.action == "REDUCE"
    assert trimmed.reason_code == "overweight_trim"
    assert trimmed.reason.startswith("原始理由")
    assert "10%" in trimmed.reason and "减仓 100 股" in trimmed.reason
    assert trimmed.alert_level == "hold"
    assert trimmed.freeze_add is True
    assert trimmed.reduce_quantity == 100
    assert trimmed.target_quantity == 900
    assert trimmed.thesis_state == "intact"
    assert trimmed.sector_name == "Alpha"
    assert trimmed.quantity == 1000 and trimmed.avg_cost == 10.0
    assert trimmed.last_price == 11.0 and trimmed.pnl_pct_decimal == 0.1

    assert result[1] is reduce
    assert result[2] is exit_
    assert result[3] is tiny  # 100 股按整手取整后不足 1 手，不触发减仓
    assert tiny.action == "HOLD"

    odd_trimmed = result[4]
    assert odd_trimmed.action == "REDUCE"
    assert odd_trimmed.reduce_quantity == 100
    assert odd_trimmed.target_quantity == 950
    assert odd_trimmed.alert_level == "alert"
    assert odd_trimmed.thesis_state == "drift_watch"
    assert odd_trimmed.sector_name == "Beta"


def test_apply_overweight_trim_respects_cap_fraction():
    decision = _decision(quantity=1000)

    result = apply_overweight_trim([decision], _trim_risk(fraction=0.3))

    assert result[0].action == "REDUCE"
    assert result[0].reduce_quantity == 300
    assert result[0].target_quantity == 700


def test_apply_overweight_trim_empty_decisions():
    assert apply_overweight_trim([], _trim_risk()) == []
