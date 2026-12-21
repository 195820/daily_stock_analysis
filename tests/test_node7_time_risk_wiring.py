# -*- coding: utf-8 -*-
"""Batch 3 Node 7 时间/风险接线回归。

覆盖 Phase 2 薄壳：
- Node 3 板块连续弱势天数（phase_path 尾部 / dwell 兜底 / 冲突取 max）
  与催化剂过期标记传入 ``review_holdings``；
- ``build_risk_plan(as_of=...)``、``apply_overweight_trim`` 结果流入配仓与 reasoning；
- 当日硬止损 + 近 5 交易日 DB 清仓计划进入 ``cooldown_symbols`` 且选择器排除；
- 缺失字段与 DB 异常 fail-open，不阻断 Phase 2。

全部离线：临时 DB、固定快照/价格、mock 掉 LLM 复核。
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from src.config import Config
from src.got.node7.adapter import BoardSpec, Phase2Inputs
from src.got.node7.holdings_review import HoldingDecision
from src.got.node7.risk import build_risk_plan as real_build_risk_plan
from src.got.nodes import portfolio_decision as pd_module
from src.got.nodes.portfolio_decision import (
    COOLDOWN_TRADING_DAYS,
    PortfolioDecisionNode,
    build_catalyst_stale,
    build_cooldown_symbols,
    build_sector_weak_days,
    cooldown_cutoff,
)
from src.got.schemas import MarketRegime, SectorContext, UnifiedContext
from src.storage import DatabaseManager, TradePlanRecord

AS_OF = date(2026, 12, 16)  # 周三，前后均为常规交易日


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "node7_wiring.db"))
    monkeypatch.setenv("GOT_HOLDINGS_LLM_REVIEW_SHADOW", "0")
    monkeypatch.setenv("GOT_HOLDINGS_ONBOARDING_AGENT", "0")
    Config.reset_instance()
    DatabaseManager.reset_instance()
    db = DatabaseManager.get_instance()
    try:
        yield db, tmp_path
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
        confirmed_sectors=[],
    )


def _portfolio() -> dict:
    return {
        "total_equity": 200_000.0,
        "total_market_value": 10_000.0,
        "total_cash": 150_000.0,
        "accounts": [
            {
                "positions": [
                    {
                        "symbol": "600001",
                        "name": "持仓甲",
                        "quantity": 1000,
                        "avg_cost": 10.0,
                        "last_price": 10.0,
                    }
                ]
            }
        ],
    }


def _decision(
    symbol: str,
    *,
    action: str = "HOLD",
    reason_code: str = "no_alert",
    reason: str = "确定性理由",
    quantity: int = 1000,
    reduce_quantity: int = 0,
) -> HoldingDecision:
    return HoldingDecision(
        symbol=symbol,
        name=symbol,
        quantity=quantity,
        avg_cost=10.0,
        last_price=10.0,
        pnl_pct_decimal=0.0,
        action=action,
        reason_code=reason_code,
        reason=reason,
        alert_level="hold",
        freeze_add=False,
        reduce_quantity=reduce_quantity,
        target_quantity=quantity - reduce_quantity,
        thesis_state="intact",
    )


def _patch_shell(
    monkeypatch,
    tmp_path,
    *,
    review_result=None,
    trim_fn=None,
    select_fn=None,
    theses=None,
):
    captured: dict = {}

    monkeypatch.setattr(
        PortfolioDecisionNode,
        "_get_portfolio_snapshot",
        lambda self: copy.deepcopy(_portfolio()),
    )
    monkeypatch.setattr(
        PortfolioDecisionNode, "_get_realtime_price", lambda self, symbol: 10.0
    )
    monkeypatch.setattr(
        pd_module, "close_orphan_theses", lambda *a, **k: {"closed": 0, "errors": []}
    )
    monkeypatch.setattr(
        pd_module,
        "load_open_theses",
        lambda symbols, *a, **k: dict(theses or {}),
    )
    monkeypatch.setattr(
        pd_module,
        "apply_thesis_states",
        lambda *a, **k: {"updated": 0, "created": 0, "errors": []},
    )
    monkeypatch.setattr(
        "src.got.node2.sector_tiers.load_tier_metadata",
        lambda as_of=None, **kwargs: SimpleNamespace(members={}),
    )

    def fake_build(unified, portfolio, *, as_of=None, state_path=None):
        captured["risk_as_of"] = as_of
        captured["risk_state_path"] = state_path
        return real_build_risk_plan(
            unified,
            portfolio,
            as_of=as_of,
            state_path=tmp_path / "overweight_state.json",
        )

    monkeypatch.setattr(pd_module, "build_risk_plan", fake_build)

    def fake_review(
        portfolio,
        watch_alerts,
        stop_loss_threshold,
        theses_arg=None,
        name_resolver=None,
        *,
        as_of=None,
        sector_weak_days=None,
        catalyst_stale=None,
    ):
        captured["review_as_of"] = as_of
        captured["sector_weak_days"] = sector_weak_days
        captured["catalyst_stale"] = catalyst_stale
        captured["review_theses"] = theses_arg
        if review_result is None:
            return [_decision("600001")]
        return list(review_result)

    monkeypatch.setattr(pd_module, "review_holdings", fake_review)

    def fake_trim(decisions, risk):
        captured["trim_risk"] = risk
        captured["trim_input"] = list(decisions)
        if trim_fn is not None:
            return trim_fn(decisions, risk)
        return list(decisions)

    monkeypatch.setattr(pd_module, "apply_overweight_trim", fake_trim)

    def fake_select(inputs, held_symbols, buy_budget, *, cooldown_symbols=None):
        captured["select_cooldown"] = cooldown_symbols
        if select_fn is not None:
            return select_fn(
                inputs,
                held_symbols,
                buy_budget,
                cooldown_symbols=cooldown_symbols,
            )
        return []

    monkeypatch.setattr(pd_module, "select_candidates", fake_select)
    return captured


def _run(node: PortfolioDecisionNode, capital=None, news=None, as_of=AS_OF):
    return asyncio.run(
        node.run(
            _unified(),
            None,
            SectorContext(defensive_supply={"stocks": {}}),
            capital,
            news,
            None,
            as_of=as_of,
        )
    )


# ---------------------------------------------------------------------------
# 纯函数：弱势天数 / 催化剂过期
# ---------------------------------------------------------------------------


def test_build_sector_weak_days_path_dwell_and_collision_max() -> None:
    capital = SimpleNamespace(
        board_capital_state={
            "BK1": SimpleNamespace(
                board_code="BK1",
                board_name="板块A",
                capital_phase="silent",
                phase_path=[
                    {"phase": "probing"},
                    {"phase": "silent"},
                    {"phase": "fading"},
                    "SILENT",
                ],
                phase_dwell_days=9,
            ),
            "BK2": {
                "board_code": "BK2",
                "board_name": "板块B",
                "capital_phase": "fading",
                "phase_path": [],
                "phase_dwell_days": 4,
            },
            "BK3": {
                "board_code": "BK3",
                "board_name": "板块C",
                "capital_phase": "confirming",
                "phase_path": ["confirming", "silent"],
                "phase_dwell_days": 5,
            },
            # 与板块A同名：冲突取 max
            "BK4": {
                "board_code": "BK4",
                "board_name": "板块A",
                "capital_phase": "fading",
                "phase_path": ["fading", "fading"],
            },
        }
    )

    weak = build_sector_weak_days(capital)

    assert weak["BK1"] == 3
    assert weak["板块A"] == 3
    assert weak["BK2"] == 4
    assert weak["板块B"] == 4
    assert weak["BK3"] == 0
    assert weak["板块C"] == 0
    # dwell 0 且无路径 -> 下限 1
    dwell_zero = build_sector_weak_days(
        {
            "board_capital_state": {
                "BK5": {
                    "board_code": "BK5",
                    "board_name": "板块E",
                    "capital_phase": "silent",
                    "phase_dwell_days": 0,
                }
            }
        }
    )
    assert dwell_zero["BK5"] == 1


def test_build_sector_weak_days_missing_or_empty_returns_empty() -> None:
    assert build_sector_weak_days(None) == {}
    assert build_sector_weak_days(SimpleNamespace()) == {}
    assert build_sector_weak_days({"board_capital_state": {}}) == {}
    assert build_sector_weak_days({}) == {}


def test_build_catalyst_stale_marks_only_missing_active_events() -> None:
    theses = {
        "600001": SimpleNamespace(catalyst_event_id="evt-active"),
        "600002": {"catalyst_event_id": "evt-missing"},
        "600003": SimpleNamespace(catalyst_event_id=""),
        "600004": SimpleNamespace(catalyst_event_id="evt-active2"),
    }
    news = SimpleNamespace(
        catalyst_calendar=SimpleNamespace(
            events=[
                {"event_id": "evt-active"},
                SimpleNamespace(event_id="evt-active2"),
            ]
        )
    )

    assert build_catalyst_stale(theses, news) == {"600002": True}

    # 日历年存在但事件为空：所有绑定事件均视为过期
    empty_calendar = SimpleNamespace(catalyst_calendar=SimpleNamespace(events=[]))
    assert build_catalyst_stale({"600001": theses["600001"]}, empty_calendar) == {
        "600001": True
    }

    # 缺日历 / 缺 events / 缺 context：不做 stale 判定
    assert build_catalyst_stale(theses, None) == {}
    assert build_catalyst_stale(theses, SimpleNamespace(catalyst_calendar=None)) == {}
    assert build_catalyst_stale(theses, SimpleNamespace()) == {}
    assert (
        build_catalyst_stale(
            theses, SimpleNamespace(catalyst_calendar=SimpleNamespace(events=None))
        )
        == {}
    )
    assert build_catalyst_stale(None, news) == {}


# ---------------------------------------------------------------------------
# Phase 2 壳：kwargs 透传 / 超配渐减 / 冷却
# ---------------------------------------------------------------------------


def test_shell_passes_as_of_weak_days_catalyst_stale_and_stop_cooldown(
    isolated_env, monkeypatch
) -> None:
    _db, tmp_path = isolated_env
    capital = SimpleNamespace(
        board_capital_state={
            "BK1": {
                "board_code": "BK1",
                "board_name": "板块A",
                "capital_phase": "silent",
                "phase_path": ["probing", "silent", "fading"],
            },
            "BK2": {
                "board_code": "BK2",
                "board_name": "板块B",
                "capital_phase": "fading",
                "phase_dwell_days": 6,
            },
        }
    )
    news = SimpleNamespace(
        catalyst_calendar=SimpleNamespace(
            events=[SimpleNamespace(event_id="evt-active")]
        )
    )
    theses = {
        "600001": SimpleNamespace(catalyst_event_id="evt-active"),
        "600002": SimpleNamespace(catalyst_event_id="evt-gone"),
    }
    decisions = [
        _decision("600001", action="EXIT", reason_code="stop_loss", reason="硬止损"),
        _decision("600003"),
    ]
    captured = _patch_shell(
        monkeypatch,
        tmp_path,
        review_result=decisions,
        theses=theses,
    )

    decision = _run(PortfolioDecisionNode(), capital=capital, news=news)

    assert decision.status == "normal"
    assert captured["risk_as_of"] == AS_OF
    assert captured["review_as_of"] == AS_OF
    assert captured["sector_weak_days"] == {
        "BK1": 2,
        "板块A": 2,
        "BK2": 6,
        "板块B": 6,
    }
    assert captured["catalyst_stale"] == {"600002": True}
    assert captured["trim_risk"] is not None
    assert [d.symbol for d in captured["trim_input"]] == ["600001", "600003"]
    assert captured["select_cooldown"] == {"600001"}


def test_shell_overweight_trim_flows_into_allocation_and_reasoning(
    isolated_env, monkeypatch
) -> None:
    _db, tmp_path = isolated_env

    def trim(decisions, risk):
        assert hasattr(risk, "overweight_de_risk")
        assert hasattr(risk, "overweight_trim_fraction")
        out = []
        for item in decisions:
            if item.symbol == "600001":
                out.append(
                    dataclasses.replace(
                        item,
                        action="REDUCE",
                        reason_code="overweight_trim",
                        reason="超配渐减：单股超上限，卖出 300 股",
                        reduce_quantity=300,
                        target_quantity=item.quantity - 300,
                    )
                )
            else:
                out.append(item)
        return out

    captured = _patch_shell(
        monkeypatch,
        tmp_path,
        review_result=[_decision("600001", reason="原始未超配持有")],
        trim_fn=trim,
    )

    decision = _run(PortfolioDecisionNode())

    assert decision.status == "normal"
    assert captured["select_cooldown"] == set()
    assert captured["trim_risk"] is not None
    sell = [a for a in decision.allocation if a.symbol == "600001"]
    assert len(sell) == 1
    assert sell[0].action == "sell"
    assert sell[0].quantity_delta == -300
    assert sell[0].target_quantity == 700
    assert "超配渐减" in sell[0].reasoning
    assert "超配渐减" in decision.reasoning


def test_shell_selector_excludes_recent_db_hard_stop_cooldown(
    isolated_env, monkeypatch
) -> None:
    db, tmp_path = isolated_env
    _patch_shell(monkeypatch, tmp_path, review_result=[])

    # 用真实 Phase2Inputs 调真实 select_candidates，验证冷却符号被排除。
    inputs = Phase2Inputs(
        as_of=AS_OF,
        regime="bull",
        final_position_limit=0.80,
        actionable_boards=(BoardSpec(board_code="BK001", board_name="板块A"),),
        board_members={"BK001": ("600010", "600011")},
        supply_stocks={
            "600010": {
                "name": "冷却候选",
                "avg_amt_20d": 9_000_000_000.0,
                "is_healthy_tradeable": True,
            },
            "600011": {
                "name": "正常候选",
                "avg_amt_20d": 1_000_000_000.0,
                "is_healthy_tradeable": True,
            },
        },
        watch_alerts={},
    )
    monkeypatch.setattr(
        pd_module.Phase2InputAdapter,
        "from_contexts",
        classmethod(lambda cls, *a, **k: inputs),
    )

    # 真实 select_candidates 取代 mock，仅检查最终配仓
    from src.got.node7.selector import select_candidates as real_select

    monkeypatch.setattr(
        pd_module,
        "select_candidates",
        lambda inp, held, budget, *, cooldown_symbols=None: real_select(
            inp, held, budget, cooldown_symbols=cooldown_symbols
        ),
    )

    session = db.get_session()
    try:
        session.add(
            TradePlanRecord(
                plan_date=AS_OF - timedelta(days=1),
                symbol="600010",
                name="冷却候选",
                lane="holding_exit",
                action="sell",
                target_quantity=100.0,
                execution_status="executed",
                execution_mode="immediate",
            )
        )
        # cancelled / expired 与窗口外记录不得进入冷却
        session.add(
            TradePlanRecord(
                plan_date=AS_OF - timedelta(days=1),
                symbol="600012",
                name="已撤单",
                lane="holding_exit",
                action="sell",
                target_quantity=100.0,
                execution_status="cancelled",
                execution_mode="immediate",
            )
        )
        session.add(
            TradePlanRecord(
                plan_date=AS_OF - timedelta(days=30),
                symbol="600013",
                name="过期老单",
                lane="holding_exit",
                action="sell",
                target_quantity=100.0,
                execution_status="executed",
                execution_mode="immediate",
            )
        )
        session.commit()
    finally:
        session.close()

    decision = _run(PortfolioDecisionNode())
    buy_symbols = [a.symbol for a in decision.allocation if a.action == "buy"]

    assert decision.status == "normal"
    assert buy_symbols == ["600011"]


def test_missing_capital_and_news_fields_fall_back_to_empty_maps(
    isolated_env, monkeypatch
) -> None:
    _db, tmp_path = isolated_env
    captured = _patch_shell(monkeypatch, tmp_path, review_result=[_decision("600001")])

    decision = _run(
        PortfolioDecisionNode(),
        capital=SimpleNamespace(),  # 无 board_capital_state
        news=SimpleNamespace(),  # 无 catalyst_calendar
    )

    assert decision.status == "normal"
    assert captured["sector_weak_days"] == {}
    assert captured["catalyst_stale"] == {}


def test_cooldown_db_error_fails_open_to_current_stop_loss(monkeypatch) -> None:
    def broken(_as_of):
        raise RuntimeError("db down")

    monkeypatch.setattr(pd_module, "_load_recent_hard_stop_symbols", broken)

    cooldown = build_cooldown_symbols(
        [
            _decision("600001", action="EXIT", reason_code="stop_loss"),
            _decision("600002", action="REDUCE", reason_code="watch_reduce"),
        ],
        AS_OF,
    )

    assert cooldown == {"600001"}


def test_cooldown_cutoff_uses_trading_days(monkeypatch) -> None:
    # 固定为仅周末休市，避免真实节假日影响边界
    monkeypatch.setattr(
        pd_module, "_is_cn_trading_day", lambda d: d.weekday() < 5
    )
    # AS_OF=2026-12-16（周三）往前 5 个交易日 -> 2026-12-09（周三）
    assert COOLDOWN_TRADING_DAYS == 5
    assert cooldown_cutoff(AS_OF) == date(2026, 12, 9)
