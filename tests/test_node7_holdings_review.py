# -*- coding: utf-8 -*-
"""Node 7 v2.0 持仓防御纯函数 / 四态落库 / LLM 影子回归。

覆盖消费者可见行为：
- ``review_holdings`` 的确定性优先级（硬止损严格小于、reduce 减半整手、alert 冻结、
  hold 维持）与 P&L 小数回算兜底；
- ``apply_thesis_states`` 的四态写回、同日买入 UPSERT 与 ``is_open`` 派生；
- ``review_holdings_llm_shadow`` 的开关、异常隔离、上限截断与零决策改动。

全部用例离线、确定性；数据库一律指向 ``tmp_path`` 独立文件。
"""

from __future__ import annotations

import dataclasses
import json
import os
from datetime import date
from types import SimpleNamespace

import pytest

from src.config import Config
from src.got.node7.adapter import BoardAlertFact
from src.got.node7.holdings_review import (
    HoldingDecision,
    apply_thesis_states,
    close_orphan_theses,
    review_holdings,
    review_holdings_llm_shadow,
)
from src.storage import DatabaseManager, HoldingThesisRecord


# ── 通用构造 ──────────────────────────────────────────────────────────────


def _position(
    symbol: str,
    quantity: int = 1000,
    avg_cost: float = 10.0,
    last_price: float = 10.0,
    name: str = "",
    **extra,
):
    return SimpleNamespace(
        symbol=symbol,
        quantity=quantity,
        avg_cost=avg_cost,
        last_price=last_price,
        name=name,
        **extra,
    )


def _alert(
    level: str,
    reasons=("破位",),
    sector_name: str = "合成板块",
    board_facts=(),
    **extra,
):
    return SimpleNamespace(
        level=level,
        reasons=reasons,
        sector_name=sector_name,
        board_facts=board_facts,
        **extra,
    )


def _name_resolver(symbol: str, raw_name) -> str:
    """测试内不触碰离线股票索引，名称回退保持确定性。"""
    return str(raw_name or symbol)


def _board_card(
    board_name: str = "",
    capital_phase: str = "",
    *,
    crowded: bool = False,
    sector_negative: bool = False,
    excluded_reason: str = "",
    distribution_risk=None,
    soft_downgrade: bool = False,
    capital_card: str = "",
    tech_supply_card: str = "",
    crowding_tag: str = "",
    semantic_card: str = "",
    phase: str = "",
    ma60_position: str = "",
    composite_score=None,
):
    return {
        "board_code": "",
        "board_name": board_name,
        "phase": phase,
        "composite_score": composite_score,
        "capital_phase": capital_phase,
        "capital_card": capital_card,
        "tech_supply_card": tech_supply_card,
        "crowding_tag": crowding_tag,
        "semantic_card": semantic_card,
        "crowded_divergence": crowded,
        "sector_negative": sector_negative,
        "excluded_reason": excluded_reason,
        "distribution_risk": distribution_risk,
        "soft_downgrade": soft_downgrade,
        "ma60_position": ma60_position,
    }


def _decision(
    symbol: str,
    action: str = "HOLD",
    alert_level: str = "hold",
    reason_code: str = "no_alert",
    **extra,
) -> HoldingDecision:
    fields = dict(
        symbol=symbol,
        name=symbol,
        quantity=1000,
        avg_cost=10.0,
        last_price=10.0,
        pnl_pct_decimal=0.0,
        action=action,
        reason_code=reason_code,
        reason=f"{symbol} 确定性理由",
        alert_level=alert_level,
        freeze_add=False,
        reduce_quantity=0,
        target_quantity=1000,
        thesis_state="intact",
    )
    fields.update(extra)
    return HoldingDecision(**fields)


@pytest.fixture()
def isolated_db(tmp_path):
    old_database_path = os.environ.get("DATABASE_PATH")
    os.environ["DATABASE_PATH"] = str(tmp_path / "node7_holdings.db")
    Config.reset_instance()
    DatabaseManager.reset_instance()
    db = DatabaseManager.get_instance()
    try:
        yield db
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        if old_database_path is None:
            os.environ.pop("DATABASE_PATH", None)
        else:
            os.environ["DATABASE_PATH"] = old_database_path


def _add_thesis(db, symbol: str, **overrides) -> HoldingThesisRecord:
    fields = dict(
        symbol=symbol,
        sector_name="初始板块",
        family_name="初始家族",
        entry_date=date(2026, 12, 1),
        entry_price=10.0,
        composite_at_entry=50.0,
        source="got_buy",
        lifecycle_state="intact",
        is_open=True,
    )
    fields.update(overrides)
    session = db.get_session()
    record = HoldingThesisRecord(**fields)
    session.add(record)
    session.commit()
    session.close()
    return record


# ── review_holdings ──────────────────────────────────────────────────────


def test_hard_stop_uses_strict_less_than() -> None:
    """pnl 恰好等于阈值不触发止损；再低一点才 EXIT 且压过告警。"""
    threshold = -0.05
    at_line = _position("600001", avg_cost=100.0, last_price=95.0)
    below_line = _position("600002", avg_cost=100.0, last_price=94.99)

    decisions = review_holdings(
        [at_line, below_line],
        {"600001": _alert("reduce"), "600002": _alert("reduce")},
        threshold,
        name_resolver=_name_resolver,
    )
    by_symbol = {d.symbol: d for d in decisions}

    assert by_symbol["600001"].action == "REDUCE"
    assert by_symbol["600001"].reason_code == "watch_reduce"

    stopped = by_symbol["600002"]
    assert stopped.action == "EXIT"
    assert stopped.reason_code == "stop_loss"
    assert stopped.alert_level == "reduce"  # 告警仍如实留痕
    assert stopped.target_quantity == 0
    assert stopped.reduce_quantity == stopped.quantity
    assert stopped.thesis_state == "closed"
    assert stopped.pnl_pct_decimal < threshold


def test_reduce_alert_sells_half_in_100_lot_units() -> None:
    decisions = review_holdings(
        [_position("600001", quantity=750)],
        {"600001": _alert("reduce", reasons=("主力流出", "跌破平台"))},
        -0.07,
        name_resolver=_name_resolver,
    )

    decision = decisions[0]
    assert decision.action == "REDUCE"
    assert decision.reason_code == "watch_reduce"
    # 750 * 0.5 = 375 → 向下取整 3 手 = 300 股
    assert decision.reduce_quantity == 300
    assert decision.target_quantity == 450
    assert decision.freeze_add is False
    assert decision.thesis_state == "thesis_broken"
    assert decision.sector_name == "合成板块"
    assert "主力流出" in decision.reason and "跌破平台" in decision.reason
    assert "减半仓 300 股" in decision.reason


def test_reduce_when_less_than_one_lot_clears_position() -> None:
    decisions = review_holdings(
        [_position("600001", quantity=150)],
        {"600001": _alert("reduce")},
        -0.07,
        name_resolver=_name_resolver,
    )

    decision = decisions[0]
    assert decision.action == "EXIT"
    assert decision.reason_code == "reduce_to_zero"
    assert decision.reduce_quantity == 150
    assert decision.target_quantity == 0
    assert decision.thesis_state == "closed"
    assert "不足 1 手" in decision.reason


def test_alert_holds_freezes_add_and_enters_drift_watch() -> None:
    decisions = review_holdings(
        [_position("600001", quantity=800)],
        {"600001": _alert("alert", reasons=("量价背离",))},
        -0.07,
        name_resolver=_name_resolver,
    )

    decision = decisions[0]
    assert decision.action == "HOLD"
    assert decision.reason_code == "watch_alert"
    assert decision.alert_level == "alert"
    assert decision.freeze_add is True
    assert decision.reduce_quantity == 0
    assert decision.target_quantity == 800
    assert decision.thesis_state == "drift_watch"
    assert "冻结加仓" in decision.reason


def test_no_alert_holds_with_intact_thesis() -> None:
    decisions = review_holdings(
        [_position("600001", quantity=500)],
        {},
        -0.07,
        name_resolver=_name_resolver,
    )

    decision = decisions[0]
    assert decision.action == "HOLD"
    assert decision.reason_code == "no_alert"
    assert decision.alert_level == "hold"
    assert decision.freeze_add is False
    assert decision.target_quantity == 500
    assert decision.thesis_state == "intact"


def test_pnl_decimal_prefers_snapshot_then_price_fallback() -> None:
    """快照百分比优先；非法/缺失时用价格回算；成本<=0 时为 0。"""
    snapshot = _position(
        "600001",
        avg_cost=20.0,
        last_price=5.0,
        unrealized_pnl_pct=-20.0,
    )
    fallback = _position("600002", avg_cost=20.0, last_price=15.0)
    invalid = _position(
        "600003",
        avg_cost=20.0,
        last_price=15.0,
        unrealized_pnl_pct="not-a-number",
    )
    no_cost = _position("600004", avg_cost=0.0, last_price=15.0)

    decisions = review_holdings(
        [snapshot, fallback, invalid, no_cost],
        {},
        -0.07,
        name_resolver=_name_resolver,
    )
    by_symbol = {d.symbol: d for d in decisions}

    assert by_symbol["600001"].pnl_pct_decimal == pytest.approx(-0.20)
    assert by_symbol["600002"].pnl_pct_decimal == pytest.approx(-0.25)
    assert by_symbol["600003"].pnl_pct_decimal == pytest.approx(-0.25)
    assert by_symbol["600004"].pnl_pct_decimal == 0.0


def test_time_stop_exits_after_20_trading_days_when_not_profitable() -> None:
    """买入满 20 个交易日仍浮亏（pnl <= 0）触发时间止损；19 日不触发。"""
    position = _position("600001", quantity=1000, avg_cost=10.0, last_price=9.8)
    thesis = SimpleNamespace(
        entry_date="2026-10-30",
        drift_watch_since=None,
        sector_name="合成板块",
    )
    triggered = review_holdings(
        [position],
        {},
        -0.07,
        theses={"600001": thesis},
        name_resolver=_name_resolver,
        as_of=date(2026, 11, 27),  # 10-30 后第 20 个交易日
    )[0]

    assert triggered.action == "EXIT"
    assert triggered.reason_code == "time_stop"
    assert triggered.thesis_state == "closed"
    assert triggered.reduce_quantity == 1000
    assert triggered.target_quantity == 0
    assert triggered.alert_level == "hold"
    assert "20 个交易日" in triggered.reason

    not_yet = review_holdings(
        [position],
        {},
        -0.07,
        theses={"600001": thesis},
        name_resolver=_name_resolver,
        as_of=date(2026, 11, 26),  # 第 19 个交易日
    )[0]
    assert not_yet.action == "HOLD"
    assert not_yet.reason_code == "no_alert"


def test_time_stop_ignores_positive_pnl_but_triggers_on_zero_pnl() -> None:
    positive = _position("600001", quantity=1000, avg_cost=10.0, last_price=10.2)
    flat = _position("600002", quantity=1000, avg_cost=10.0, last_price=10.0)
    theses = {
        "600001": {"entry_date": date(2026, 10, 30)},
        "600002": {"entry_date": date(2026, 10, 30)},
    }

    decisions = review_holdings(
        [positive, flat],
        {},
        -0.07,
        theses=theses,
        name_resolver=_name_resolver,
        as_of=date(2026, 11, 27),
    )
    by_symbol = {d.symbol: d for d in decisions}

    assert by_symbol["600001"].action == "HOLD"
    assert by_symbol["600001"].reason_code == "no_alert"
    assert by_symbol["600001"].thesis_state == "intact"

    assert by_symbol["600002"].action == "EXIT"
    assert by_symbol["600002"].reason_code == "time_stop"
    assert by_symbol["600002"].thesis_state == "closed"
    assert by_symbol["600002"].reduce_quantity == 1000
    assert by_symbol["600002"].target_quantity == 0


def test_drift_timeout_at_5_trading_days_and_weekend_aware_age() -> None:
    """漂移观察满 5 个交易日清仓；周五到下周四仅 4 个交易日不触发。"""
    position = _position("600001", quantity=1000, avg_cost=10.0, last_price=10.2)
    timed_out = review_holdings(
        [position],
        {},
        -0.07,
        theses={
            "600001": SimpleNamespace(
                entry_date=None,
                drift_watch_since=date(2026, 11, 2),
                sector_name="合成板块",
            )
        },
        name_resolver=_name_resolver,
        as_of=date(2026, 11, 9),  # 11-02 后第 5 个交易日
    )[0]

    assert timed_out.action == "EXIT"
    assert timed_out.reason_code == "drift_timeout"
    assert timed_out.thesis_state == "closed"
    assert timed_out.reduce_quantity == 1000
    assert timed_out.target_quantity == 0
    assert timed_out.alert_level == "hold"

    # 周五进入漂移，下周四自然日 6 天但仅 4 个交易日，不得按自然日误触发
    not_yet = review_holdings(
        [position],
        {},
        -0.07,
        theses={
            "600001": SimpleNamespace(
                entry_date=None,
                drift_watch_since=date(2026, 11, 6),
                sector_name="合成板块",
            )
        },
        name_resolver=_name_resolver,
        as_of=date(2026, 11, 12),
    )[0]
    assert not_yet.action == "HOLD"
    assert not_yet.reason_code == "no_alert"
    assert not_yet.thesis_state == "intact"


def test_hard_stop_wins_over_time_stop_drift_and_decay_context() -> None:
    position = _position("600001", quantity=1000, avg_cost=10.0, last_price=8.0)
    thesis = SimpleNamespace(
        entry_date=date(2026, 1, 5),
        drift_watch_since=date(2026, 1, 6),
        sector_name="半导体",
    )

    decision = review_holdings(
        [position],
        {},
        -0.07,
        theses={"600001": thesis},
        name_resolver=_name_resolver,
        as_of=date(2026, 12, 2),
        sector_weak_days={"半导体": 10},
        catalyst_stale={"600001": True},
    )[0]

    assert decision.action == "EXIT"
    assert decision.reason_code == "stop_loss"
    assert decision.thesis_state == "closed"
    assert decision.reduce_quantity == 1000
    assert decision.target_quantity == 0


def test_time_stop_precedes_reduce_alert_and_preserves_alert_level() -> None:
    decision = review_holdings(
        [_position("600001", quantity=750, avg_cost=10.0, last_price=9.8)],
        {"600001": _alert("reduce")},
        -0.07,
        theses={
            "600001": SimpleNamespace(
                entry_date=date(2026, 10, 30),
                drift_watch_since=None,
                sector_name="合成板块",
            )
        },
        name_resolver=_name_resolver,
        as_of=date(2026, 11, 27),
    )[0]

    assert decision.action == "EXIT"
    assert decision.reason_code == "time_stop"
    assert decision.alert_level == "reduce"
    assert decision.thesis_state == "closed"


def test_sector_decay_reduces_half_and_exits_below_one_lot_with_negative_pnl() -> None:
    thesis = {"entry_date": "2026-12-01", "sector_name": "半导体"}
    reduced = review_holdings(
        [_position("600001", quantity=750, avg_cost=10.0, last_price=9.8)],
        {"600001": _alert("alert", reasons=("量价背离",), sector_name="半导体")},
        -0.07,
        theses={"600001": thesis},
        name_resolver=_name_resolver,
        as_of=date(2026, 12, 2),
        sector_weak_days={"半导体": 3},
    )[0]

    assert reduced.action == "REDUCE"
    assert reduced.reason_code == "sector_decay_reduce"
    assert reduced.reduce_quantity == 300
    assert reduced.target_quantity == 450
    assert reduced.freeze_add is True
    assert reduced.thesis_state == "thesis_broken"
    assert reduced.alert_level == "alert"  # 原有告警级别如实保留
    assert reduced.sector_name == "半导体"
    assert "连续 3 个交易日" in reduced.reason
    assert "半导体" in reduced.reason

    cleared = review_holdings(
        [_position("600002", quantity=150, avg_cost=10.0, last_price=9.8)],
        {},
        -0.07,
        theses={"600002": thesis},
        name_resolver=_name_resolver,
        as_of=date(2026, 12, 2),
        sector_weak_days={"半导体": 3},
    )[0]

    assert cleared.action == "EXIT"
    assert cleared.reason_code == "sector_decay_to_zero"
    assert cleared.reduce_quantity == 150
    assert cleared.target_quantity == 0
    assert cleared.freeze_add is True
    assert cleared.thesis_state == "closed"
    assert "连续 3 个交易日" in cleared.reason
    assert "半导体" in cleared.reason


def test_sector_decay_holds_when_pnl_non_negative_or_symbol_days_below_threshold() -> None:
    thesis = {"entry_date": "2026-12-01", "sector_name": "半导体"}
    positions = [
        _position("600001", quantity=750, avg_cost=10.0, last_price=10.2),
        _position("600002", quantity=750, avg_cost=10.0, last_price=10.0),
    ]
    theses = {"600001": thesis, "600002": thesis}
    decisions = review_holdings(
        positions,
        {},
        -0.07,
        theses=theses,
        name_resolver=_name_resolver,
        as_of=date(2026, 12, 2),
        sector_weak_days={"半导体": 5},
    )
    assert [d.action for d in decisions] == ["HOLD", "HOLD"]
    assert all(d.reason_code == "no_alert" for d in decisions)
    assert all(d.thesis_state == "intact" for d in decisions)

    # symbol 优先：标的自身仅 1 天时不回退到板块 5 天
    symbol_first = review_holdings(
        [_position("600003", quantity=750, avg_cost=10.0, last_price=9.8)],
        {},
        -0.07,
        theses={"600003": {"entry_date": "2026-12-01", "sector_name": "半导体"}},
        name_resolver=_name_resolver,
        as_of=date(2026, 12, 2),
        sector_weak_days={"600003": 1, "半导体": 5},
    )[0]
    assert symbol_first.action == "HOLD"
    assert symbol_first.reason_code == "no_alert"


def test_catalyst_stale_reduces_half_and_exits_below_one_lot_with_negative_pnl() -> None:
    positions = [
        _position("600001", quantity=750, avg_cost=10.0, last_price=9.8),
        _position("600002", quantity=150, avg_cost=10.0, last_price=9.8),
        _position("600003", quantity=750, avg_cost=10.0, last_price=10.2),
        _position("600004", quantity=750, avg_cost=10.0, last_price=9.8),
    ]
    stale = {
        "600001": True,
        "600002": True,
        "600003": True,
        "600004": False,
    }
    decisions = review_holdings(
        positions,
        {},
        -0.07,
        name_resolver=_name_resolver,
        as_of=date(2026, 12, 2),
        catalyst_stale=stale,
    )
    by_symbol = {d.symbol: d for d in decisions}

    reduced = by_symbol["600001"]
    assert reduced.action == "REDUCE"
    assert reduced.reason_code == "catalyst_stale_reduce"
    assert reduced.reduce_quantity == 300
    assert reduced.target_quantity == 450
    assert reduced.freeze_add is True
    assert reduced.thesis_state == "thesis_broken"

    cleared = by_symbol["600002"]
    assert cleared.action == "EXIT"
    assert cleared.reason_code == "catalyst_stale_to_zero"
    assert cleared.reduce_quantity == 150
    assert cleared.target_quantity == 0
    assert cleared.freeze_add is True
    assert cleared.thesis_state == "closed"

    # 非负盈亏或催化未过期均维持持有
    assert by_symbol["600003"].action == "HOLD"
    assert by_symbol["600003"].reason_code == "no_alert"
    assert by_symbol["600003"].thesis_state == "intact"
    assert by_symbol["600004"].action == "HOLD"
    assert by_symbol["600004"].reason_code == "no_alert"
    assert by_symbol["600004"].thesis_state == "intact"


def test_as_of_none_disables_time_logic_and_decay_paths() -> None:
    thesis = SimpleNamespace(
        entry_date=date(2026, 1, 5),
        drift_watch_since=date(2026, 1, 6),
        sector_name="半导体",
    )
    context = dict(
        theses={"600001": thesis},
        name_resolver=_name_resolver,
        sector_weak_days={"半导体": 10},
        catalyst_stale={"600001": True},
    )
    position = _position("600001", quantity=750, avg_cost=10.0, last_price=9.8)

    held = review_holdings([position], {}, -0.07, **context)[0]
    assert held.action == "HOLD"
    assert held.reason_code == "no_alert"
    assert held.thesis_state == "intact"
    assert held.freeze_add is False

    # 未提供 as_of 时既有 reduce 告警行为保持原样
    reduced = review_holdings(
        [position],
        {"600001": _alert("reduce")},
        -0.07,
        **context,
    )[0]
    assert reduced.action == "REDUCE"
    assert reduced.reason_code == "watch_reduce"
    assert reduced.thesis_state == "thesis_broken"


def test_invalid_or_missing_thesis_dates_are_ignored() -> None:
    thesis = SimpleNamespace(
        entry_date="not-a-date",
        drift_watch_since="2026-13-40",
        sector_name="合成板块",
    )
    decision = review_holdings(
        [_position("600001", quantity=500, avg_cost=10.0, last_price=9.8)],
        {},
        -0.07,
        theses={"600001": thesis},
        name_resolver=_name_resolver,
        as_of=date(2026, 12, 2),
    )[0]

    assert decision.action == "HOLD"
    assert decision.reason_code == "no_alert"
    assert decision.thesis_state == "intact"


# ── apply_thesis_states ──────────────────────────────────────────────────


def test_apply_thesis_states_writes_four_states(isolated_db) -> None:
    as_of = date(2026, 12, 9)
    _add_thesis(
        isolated_db,
        "600001",
        drift_watch_since=date(2026, 11, 1),
        drift_family="旧家族",
    )
    _add_thesis(isolated_db, "600002")
    _add_thesis(isolated_db, "600003", drift_watch_since=date(2026, 12, 2))
    _add_thesis(isolated_db, "600004")

    states = {
        "600001": "intact",
        "600002": "drift_watch",
        "600003": "thesis_broken",
        "600004": "closed",
    }
    decisions = [
        SimpleNamespace(symbol=symbol, thesis_state=state)
        for symbol, state in states.items()
    ]

    result = apply_thesis_states(decisions, [], as_of)

    assert result["errors"] == []
    assert result["updated"] == 4
    assert result["closed"] == 1

    session = isolated_db.get_session()
    try:
        rows = {
            row.symbol: row
            for row in session.query(HoldingThesisRecord).all()
        }
    finally:
        session.close()

    assert rows["600001"].lifecycle_state == "intact"
    assert rows["600001"].is_open is True
    assert rows["600001"].drift_watch_since is None
    assert rows["600001"].drift_family is None

    assert rows["600002"].lifecycle_state == "drift_watch"
    assert rows["600002"].is_open is True
    assert rows["600002"].drift_watch_since == as_of

    assert rows["600003"].lifecycle_state == "thesis_broken"
    assert rows["600003"].is_open is True
    assert rows["600003"].drift_watch_since == date(2026, 12, 2)

    assert rows["600004"].lifecycle_state == "closed"
    assert rows["600004"].is_open is False


def test_same_day_buy_upsert_updates_existing_and_avoids_duplicates(isolated_db) -> None:
    as_of = date(2026, 12, 9)
    _add_thesis(
        isolated_db,
        "600010",
        entry_date=as_of,
        sector_name="旧板块",
        family_name="旧家族",
        entry_price=9.0,
        source="drift_watch",
        lifecycle_state="drift_watch",
        drift_watch_since=as_of,
    )

    entries = [
        {
            "symbol": "600010",
            "sector_name": "新板块",
            "family_name": "新家族",
            "entry_price": 10.5,
            "composite_at_entry": 55.0,
            "catalyst_event_id": "evt-1",
        },
        {
            "symbol": "600020",
            "sector_name": "候选板块",
            "family_name": "候选家族",
            "entry_price": 8.8,
            "composite_at_entry": 50.0,
        },
        # 同日重复买入同一 symbol：UPSERT 而非插入第二行
        {
            "symbol": "600020",
            "sector_name": "候选板块",
            "family_name": "候选家族",
            "entry_price": 8.9,
            "composite_at_entry": 50.0,
        },
    ]

    result = apply_thesis_states([], entries, as_of)

    assert result["errors"] == []
    assert result["created"] == 1
    assert result["updated"] == 0

    session = isolated_db.get_session()
    try:
        same_day = session.query(HoldingThesisRecord).filter(
            HoldingThesisRecord.entry_date == as_of
        ).all()
        by_symbol = {row.symbol: row for row in same_day}
    finally:
        session.close()

    assert len(same_day) == 2
    assert set(by_symbol) == {"600010", "600020"}

    updated = by_symbol["600010"]
    assert updated.sector_name == "新板块"
    assert updated.family_name == "新家族"
    assert updated.entry_price == pytest.approx(10.5)
    assert updated.composite_at_entry == pytest.approx(55.0)
    assert updated.source == "got_buy"
    assert updated.lifecycle_state == "intact"
    assert updated.is_open is True
    assert updated.drift_watch_since is None
    assert updated.catalyst_event_id == "evt-1"

    created = by_symbol["600020"]
    assert created.entry_price == pytest.approx(8.9)  # 最后一条同日买入生效
    assert created.source == "got_buy"
    assert created.lifecycle_state == "intact"
    assert created.is_open is True


# ── close_orphan_theses ──────────────────────────────────────────────────


def test_close_orphan_theses_closes_only_omitted_symbols(isolated_db) -> None:
    _add_thesis(
        isolated_db,
        "688598",
        drift_watch_since=date(2026, 12, 2),
        drift_family="孤儿家族",
    )
    _add_thesis(isolated_db, "600519")

    result = close_orphan_theses({" 600519 ", ""}, date(2026, 12, 9))

    assert result == {"closed": 1, "symbols": ["688598"], "errors": []}

    session = isolated_db.get_session()
    try:
        rows = {row.symbol: row for row in session.query(HoldingThesisRecord).all()}
    finally:
        session.close()

    orphan = rows["688598"]
    assert orphan.is_open is False
    assert orphan.lifecycle_state == "closed"
    # 保留既有复盘/漂移字段
    assert orphan.sector_name == "初始板块"
    assert orphan.entry_price == pytest.approx(10.0)
    assert orphan.drift_watch_since == date(2026, 12, 2)
    assert orphan.drift_family == "孤儿家族"

    active = rows["600519"]
    assert active.is_open is True
    assert active.lifecycle_state == "intact"


def test_close_orphan_theses_empty_active_closes_all_and_is_idempotent(
    isolated_db,
) -> None:
    _add_thesis(isolated_db, "688598")
    _add_thesis(isolated_db, "600519")

    first = close_orphan_theses([], date(2026, 12, 9))
    assert first == {
        "closed": 2,
        "symbols": ["600519", "688598"],
        "errors": [],
    }

    second = close_orphan_theses([], date(2026, 12, 9))
    assert second == {"closed": 0, "symbols": [], "errors": []}


def test_close_orphan_theses_external_session_not_committed_by_helper(
    isolated_db,
) -> None:
    _add_thesis(isolated_db, "688598")
    _add_thesis(isolated_db, "600519")

    session = isolated_db.get_session()
    try:
        result = close_orphan_theses({"600519"}, date(2026, 12, 9), session=session)
        assert result == {"closed": 1, "symbols": ["688598"], "errors": []}
        # flush 后调用方 session 可见
        orphan = (
            session.query(HoldingThesisRecord)
            .filter(HoldingThesisRecord.symbol == "688598")
            .one()
        )
        assert orphan.is_open is False
        assert orphan.lifecycle_state == "closed"

        # helper 未提交：回滚后数据库仍为 open
        session.rollback()
    finally:
        session.close()

    verify = isolated_db.get_session()
    try:
        still_open = (
            verify.query(HoldingThesisRecord)
            .filter(HoldingThesisRecord.symbol == "688598")
            .one()
        )
        assert still_open.is_open is True
        assert still_open.lifecycle_state == "intact"
    finally:
        verify.close()


def test_close_orphan_theses_fail_open_on_db_exception() -> None:
    class _BrokenSession:
        def query(self, *args, **kwargs):
            raise RuntimeError("db down")

    result = close_orphan_theses({"600519"}, date(2026, 12, 9), session=_BrokenSession())

    assert result["closed"] == 0
    assert result["symbols"] == []
    assert any("db down" in err for err in result["errors"])


# ── review_holdings_llm_shadow ───────────────────────────────────────────


def test_llm_shadow_disabled_returns_no_items(monkeypatch) -> None:
    monkeypatch.setenv("GOT_HOLDINGS_LLM_REVIEW_SHADOW", "0")
    decision = _decision("600001", action="REDUCE", alert_level="reduce")

    called = []
    result = review_holdings_llm_shadow(
        [decision], "bull", llm_call=lambda prompt: called.append(prompt)
    )

    assert called == []
    assert result["enabled"] is False
    assert result["reviewed"] == 0
    assert result["items"] == []
    assert "GOT_HOLDINGS_LLM_REVIEW_SHADOW=0" in result["note"]


def test_llm_shadow_invalid_json_and_exception_do_not_mutate_decisions(
    monkeypatch,
) -> None:
    monkeypatch.setenv("GOT_HOLDINGS_LLM_REVIEW_SHADOW", "1")
    invalid = _decision(
        "600001", action="REDUCE", alert_level="reduce", reason_code="watch_reduce"
    )
    broken = _decision(
        "600002", action="HOLD", alert_level="alert", reason_code="watch_alert"
    )
    before = [dataclasses.asdict(invalid), dataclasses.asdict(broken)]

    def fake_llm(prompt: str) -> str:
        if "600001" in prompt:
            return "这不是 JSON"
        raise RuntimeError("llm timeout")

    result = review_holdings_llm_shadow([invalid, broken], "bear", llm_call=fake_llm)

    assert result["enabled"] is True
    assert result["reviewed"] == 2
    assert len(result["items"]) == 2

    first, second = result["items"]
    assert first["symbol"] == "600001"
    assert first["shadow_action"] is None
    assert first["error"]
    assert first["deterministic_action"] == "REDUCE"

    assert second["symbol"] == "600002"
    assert second["shadow_action"] is None
    assert "llm timeout" in second["error"]
    assert second["deterministic_action"] == "HOLD"

    after = [dataclasses.asdict(invalid), dataclasses.asdict(broken)]
    assert after == before


def test_llm_shadow_only_targets_red_alerts_and_respects_max_targets(
    monkeypatch,
) -> None:
    monkeypatch.setenv("GOT_HOLDINGS_LLM_REVIEW_SHADOW", "1")
    decisions = [
        _decision("600001", action="REDUCE", alert_level="reduce"),
        _decision("600002", action="HOLD", alert_level="alert"),
        _decision("600003", action="HOLD", alert_level="hold"),
        _decision(
            "600004",
            action="EXIT",
            alert_level="reduce",
            reason_code="stop_loss",
        ),
    ]

    result = review_holdings_llm_shadow(
        decisions,
        "bull",
        llm_call=lambda prompt: '```json\n{"action":"HOLD","reason":"安全垫足够"}\n```',
        max_targets=10,
    )

    # hold 与硬止损均不进入 LLM 复核
    assert result["reviewed"] == 2
    assert [item["symbol"] for item in result["items"]] == ["600001", "600002"]
    assert result["skipped"] == "0"
    assert result["skipped_stop_loss"] == "1"
    assert "硬止损跳过 1 只（600004）" in result["skipped_reason"]
    for item in result["items"]:
        assert item["shadow_action"] == "HOLD"
        assert item["shadow_reason"] == "安全垫足够"
        assert item["error"] is None
        assert item["deterministic_action"] in {"REDUCE", "HOLD"}

    capped = review_holdings_llm_shadow(
        decisions,
        "bull",
        llm_call=lambda prompt: json.dumps({"action": "REDUCE", "reason": "减仓"}),
        max_targets=1,
    )
    assert capped["reviewed"] == 1
    assert capped["skipped"] == "1"
    assert "max_targets=1" in capped["skipped_reason"]
    assert [item["symbol"] for item in capped["items"]] == ["600001"]
    assert capped["items"][0]["deterministic_action"] == "REDUCE"
    assert capped["items"][0]["shadow_action"] == "REDUCE"


# ── L1/L2/L3 驱动板评估 ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "card_kwargs, expected_flag",
    [
        ({"capital_phase": "fading"}, "fading"),
        ({"crowded": True}, "crowded"),
        ({"sector_negative": True}, "sector_negative"),
        ({"excluded_reason": "negative_catalyst: 利空"}, "sector_negative"),
    ],
)
def test_l2_primary_decay_escalates_hold_to_alert(
    monkeypatch, card_kwargs, expected_flag
) -> None:
    monkeypatch.delenv("GOT_HOLDING_PRIMARY_BOARD_READ", raising=False)
    thesis = SimpleNamespace(
        entry_date=None,
        drift_watch_since=None,
        sector_name="旧板块",
        primary_board_code="880001",
    )
    card = _board_card(board_name="半导体", **card_kwargs)
    decision = review_holdings(
        [_position("600001", quantity=1000, avg_cost=10.0, last_price=10.2)],
        {},
        -0.07,
        theses={"600001": thesis},
        name_resolver=_name_resolver,
        holding_board_cards={"600001": {"880001": card}},
    )[0]

    assert decision.action == "HOLD"
    assert decision.reason_code == "watch_alert"
    assert decision.alert_level == "alert"
    assert decision.freeze_add is True
    assert decision.thesis_state == "drift_watch"
    assert decision.primary_board_code == "880001"
    assert decision.primary_board_name == "半导体"
    assert decision.primary_board_status == "warning"
    assert "L2主驱动板告警" in decision.reason
    assert expected_flag in decision.reason


def test_unknown_primary_never_infers_alert_sector_and_never_l2_escalates(
    monkeypatch,
) -> None:
    monkeypatch.delenv("GOT_HOLDING_PRIMARY_BOARD_READ", raising=False)
    thesis = SimpleNamespace(
        entry_date=None,
        drift_watch_since=None,
        sector_name="合成板块",
    )
    cards = {
        "600001": {
            "880999": _board_card(
                board_name="合成板块", capital_phase="fading", crowded=True
            )
        }
    }
    decision = review_holdings(
        [_position("600001", quantity=1000, avg_cost=10.0, last_price=10.2)],
        {"600001": _alert("hold")},
        -0.07,
        theses={"600001": thesis},
        name_resolver=_name_resolver,
        holding_board_cards=cards,
    )[0]

    assert decision.action == "HOLD"
    assert decision.reason_code == "no_alert"
    assert decision.alert_level == "hold"
    assert decision.primary_board_code is None
    assert decision.primary_board_status == "unknown_primary"
    assert decision.secondary_board_codes == ()
    assert "L2主驱动板告警" not in decision.reason


def test_single_decaying_secondary_only_hints_without_escalation(monkeypatch) -> None:
    monkeypatch.delenv("GOT_HOLDING_PRIMARY_BOARD_READ", raising=False)
    thesis = SimpleNamespace(
        entry_date=None,
        drift_watch_since=None,
        sector_name="合成板块",
        primary_board_code="880001",
        secondary_driver_codes='["880002", "880003"]',
    )
    cards = {
        "600001": {
            "880001": _board_card(board_name="主驱动板", capital_phase="confirming"),
            "880002": _board_card(board_name="辅板A", capital_phase="fading"),
            "880003": _board_card(board_name="辅板B", capital_phase="confirming"),
        }
    }
    decision = review_holdings(
        [_position("600001", quantity=1000, avg_cost=10.0, last_price=10.2)],
        {},
        -0.07,
        theses={"600001": thesis},
        name_resolver=_name_resolver,
        holding_board_cards=cards,
    )[0]

    assert decision.action == "HOLD"
    assert decision.reason_code == "no_alert"
    assert decision.alert_level == "hold"
    assert decision.freeze_add is False
    assert decision.secondary_board_codes == ("880002", "880003")
    assert "L3辅板提示" in decision.reason
    assert "单一辅板走弱" in decision.reason


def test_two_decaying_secondaries_resonance_escalates(monkeypatch) -> None:
    monkeypatch.delenv("GOT_HOLDING_PRIMARY_BOARD_READ", raising=False)
    thesis = SimpleNamespace(
        entry_date=None,
        drift_watch_since=None,
        sector_name="合成板块",
        primary_board_code="880001",
        secondary_driver_codes=["880002", "880003"],
    )
    cards = {
        "600001": {
            "880001": _board_card(board_name="主驱动板", capital_phase="confirming"),
            "880002": _board_card(board_name="辅板A", capital_phase="fading"),
            "880003": _board_card(board_name="辅板B", crowded=True),
        }
    }
    decision = review_holdings(
        [_position("600001", quantity=1000, avg_cost=10.0, last_price=10.2)],
        {},
        -0.07,
        theses={"600001": thesis},
        name_resolver=_name_resolver,
        holding_board_cards=cards,
    )[0]

    assert decision.action == "HOLD"
    assert decision.reason_code == "watch_alert"
    assert decision.alert_level == "alert"
    assert decision.freeze_add is True
    assert decision.thesis_state == "drift_watch"
    assert "共振退潮" in decision.reason


def test_primary_switch_escalates(monkeypatch) -> None:
    monkeypatch.delenv("GOT_HOLDING_PRIMARY_BOARD_READ", raising=False)
    thesis = SimpleNamespace(
        entry_date=None,
        drift_watch_since=None,
        sector_name="合成板块",
        primary_board_code="880001",
        secondary_driver_codes=["880002"],
    )
    cards = {
        "600001": {
            "880001": _board_card(board_name="主驱动板", capital_phase="fading"),
            "880002": _board_card(board_name="辅板A", capital_phase="confirming"),
        }
    }
    decision = review_holdings(
        [_position("600001", quantity=1000, avg_cost=10.0, last_price=10.25)],
        {},
        -0.07,
        theses={"600001": thesis},
        name_resolver=_name_resolver,
        holding_board_cards=cards,
    )[0]

    assert decision.action == "HOLD"
    assert decision.reason_code == "watch_alert"
    assert decision.alert_level == "alert"
    assert "主驱动板切换" in decision.reason

    # thesis 漂移标记同样触发 L3 升级
    drift_thesis = SimpleNamespace(
        entry_date=None,
        drift_watch_since=None,
        sector_name="合成板块",
        primary_board_code="880001",
        secondary_driver_codes=["880002"],
        primary_board_drift="drift",
    )
    drift_decision = review_holdings(
        [_position("600002", quantity=1000, avg_cost=10.0, last_price=10.25)],
        {},
        -0.07,
        theses={"600002": drift_thesis},
        name_resolver=_name_resolver,
        holding_board_cards={
            "600002": {
                "880001": _board_card(board_name="主驱动板", capital_phase="confirming"),
                "880002": _board_card(board_name="辅板A", capital_phase="confirming"),
            }
        },
    )[0]
    assert drift_decision.alert_level == "alert"
    assert "主驱动板切换" in drift_decision.reason


def test_env_rollback_disables_primary_and_secondary_board_reads(monkeypatch) -> None:
    monkeypatch.setenv("GOT_HOLDING_PRIMARY_BOARD_READ", "0")
    thesis = SimpleNamespace(
        entry_date=None,
        drift_watch_since=None,
        sector_name="合成板块",
        primary_board_code="880001",
        secondary_driver_codes=["880002", "880003"],
    )
    cards = {
        "600001": {
            "880001": _board_card(board_name="主驱动板", capital_phase="fading"),
            "880002": _board_card(board_name="辅板A", capital_phase="fading"),
            "880003": _board_card(board_name="辅板B", capital_phase="fading"),
        }
    }
    decision = review_holdings(
        [_position("600001", quantity=1000, avg_cost=10.0, last_price=10.2)],
        {},
        -0.07,
        theses={"600001": thesis},
        name_resolver=_name_resolver,
        holding_board_cards=cards,
    )[0]

    assert decision.action == "HOLD"
    assert decision.reason_code == "no_alert"
    assert decision.alert_level == "hold"
    assert decision.primary_board_code is None
    assert decision.primary_board_status == "unknown_primary"
    assert decision.secondary_board_codes == ()
    assert "L2主驱动板告警" not in decision.reason
    assert "L3辅板提示" not in decision.reason


def test_board_fields_set_on_stop_loss_branch(monkeypatch) -> None:
    monkeypatch.delenv("GOT_HOLDING_PRIMARY_BOARD_READ", raising=False)
    thesis = SimpleNamespace(
        entry_date=None,
        drift_watch_since=None,
        sector_name="合成板块",
        primary_board_code="880001",
    )
    decision = review_holdings(
        [_position("600001", quantity=1000, avg_cost=10.0, last_price=8.0)],
        {},
        -0.07,
        theses={"600001": thesis},
        name_resolver=_name_resolver,
        holding_board_cards={
            "600001": {
                "880001": _board_card(board_name="主驱动板", capital_phase="fading")
            }
        },
    )[0]

    assert decision.action == "EXIT"
    assert decision.reason_code == "stop_loss"
    assert decision.primary_board_code == "880001"
    assert decision.primary_board_name == "主驱动板"
    assert decision.primary_board_status == "warning"


# ── 结构化按板告警（board_facts）与旧版兼容 ───────────────────────────────


def test_structured_unknown_primary_single_fading_board_is_alert_not_reduce(
    monkeypatch,
) -> None:
    monkeypatch.delenv("GOT_HOLDING_PRIMARY_BOARD_READ", raising=False)
    thesis = SimpleNamespace(
        entry_date=None,
        drift_watch_since=None,
        sector_name="人形机器人",
    )
    facts = (
        BoardAlertFact(
            code="880703",
            name="人形机器人",
            fading=True,
            reasons=("capital_phase_fading",),
        ),
    )
    decision = review_holdings(
        [_position("002009", quantity=1000, avg_cost=10.0, last_price=10.2)],
        {"002009": _alert("alert", board_facts=facts)},
        -0.07,
        theses={"002009": thesis},
        name_resolver=_name_resolver,
    )[0]

    assert decision.action == "HOLD"
    assert decision.reason_code == "watch_alert"
    assert decision.alert_level == "alert"
    assert decision.freeze_add is True
    assert decision.thesis_state == "drift_watch"
    assert decision.primary_board_code is None
    assert decision.primary_board_status == "unknown_primary"
    assert "仅告警不减仓" in decision.reason
    assert decision.l3_text and "880703" in decision.l3_text


def test_structured_unknown_primary_two_boards_resonance_triggers_reduce(
    monkeypatch,
) -> None:
    monkeypatch.delenv("GOT_HOLDING_PRIMARY_BOARD_READ", raising=False)
    thesis = SimpleNamespace(
        entry_date=None,
        drift_watch_since=None,
        sector_name="人形机器人",
    )
    # 一板来自 board_facts，另一板来自 PIT/持仓窗口卡片，验证两源并集计数
    facts = (
        BoardAlertFact(
            code="880703",
            name="人形机器人",
            fading=True,
            reasons=("capital_phase_fading",),
        ),
    )
    cards = {
        "002009": {
            "880447": _board_card(board_name="工程机械", crowded=True),
        }
    }
    decision = review_holdings(
        [_position("002009", quantity=1000, avg_cost=10.0, last_price=10.2)],
        {"002009": _alert("alert", board_facts=facts)},
        -0.07,
        theses={"002009": thesis},
        name_resolver=_name_resolver,
        holding_board_cards=cards,
    )[0]

    assert decision.alert_level == "reduce"
    assert decision.action == "REDUCE"
    assert decision.reason_code == "watch_reduce"
    assert decision.reduce_quantity == 500
    assert decision.target_quantity == 500
    assert decision.thesis_state == "thesis_broken"
    assert "共振退潮" in decision.reason
    assert "880703" in decision.reason and "880447" in decision.reason


def test_structured_known_primary_l2_fact_alerts_and_never_inherits_legacy_reduce(
    monkeypatch,
) -> None:
    monkeypatch.delenv("GOT_HOLDING_PRIMARY_BOARD_READ", raising=False)
    thesis = SimpleNamespace(
        entry_date=None,
        drift_watch_since=None,
        sector_name="人形机器人",
        primary_board_code="880703",
    )
    facts = (
        BoardAlertFact(
            code="880703",
            name="人形机器人",
            fading=True,
            crowded_divergence=True,
            reasons=("capital_phase_fading",),
        ),
    )
    decision = review_holdings(
        [_position("002009", quantity=1000, avg_cost=10.0, last_price=10.2)],
        {"002009": _alert("reduce", reasons=("旧OR",), board_facts=facts)},
        -0.07,
        theses={"002009": thesis},
        name_resolver=_name_resolver,
    )[0]

    assert decision.action == "HOLD"
    assert decision.reason_code == "watch_alert"
    assert decision.alert_level == "alert"
    assert decision.freeze_add is True
    assert decision.primary_board_code == "880703"
    assert decision.primary_board_name == "人形机器人"
    assert decision.primary_board_status == "warning"
    assert "L2主驱动板告警" in decision.reason
    assert decision.reduce_quantity == 0
    assert decision.l2_text and "880703" in decision.l2_text


def test_structured_known_primary_l3_resonance_only_alerts(monkeypatch) -> None:
    monkeypatch.delenv("GOT_HOLDING_PRIMARY_BOARD_READ", raising=False)
    thesis = SimpleNamespace(
        entry_date=None,
        drift_watch_since=None,
        sector_name="人形机器人",
        primary_board_code="880703",
        secondary_driver_codes=["880447", "880534"],
    )
    facts = (
        BoardAlertFact(code="880703", name="人形机器人", capital_phase="confirming"),
        BoardAlertFact(code="880447", name="工程机械", fading=True),
        BoardAlertFact(code="880534", name="锂电池概念", crowded_divergence=True),
    )
    decision = review_holdings(
        [_position("002009", quantity=1000, avg_cost=10.0, last_price=10.2)],
        {"002009": _alert("alert", board_facts=facts)},
        -0.07,
        theses={"002009": thesis},
        name_resolver=_name_resolver,
    )[0]

    assert decision.alert_level == "alert"
    assert decision.action == "HOLD"
    assert decision.reason_code == "watch_alert"
    assert decision.reduce_quantity == 0
    assert "共振退潮" in decision.reason
    assert decision.l3_text and "880447" in decision.l3_text


def test_hold_alert_board_escalation_uses_l2_detail_once(monkeypatch) -> None:
    monkeypatch.delenv("GOT_HOLDING_PRIMARY_BOARD_READ", raising=False)
    thesis = SimpleNamespace(
        entry_date=None,
        drift_watch_since=None,
        sector_name="人形机器人",
        primary_board_code="880703",
    )
    facts = (
        BoardAlertFact(
            code="880703",
            name="人形机器人",
            fading=True,
            reasons=("capital_phase_fading",),
        ),
    )
    decision = review_holdings(
        [_position("002009", quantity=1000, avg_cost=10.0, last_price=10.2)],
        {"002009": _alert("hold", reasons=(), board_facts=facts)},
        -0.07,
        theses={"002009": thesis},
        name_resolver=_name_resolver,
    )[0]

    assert decision.action == "HOLD"
    assert decision.reason_code == "watch_alert"
    assert decision.alert_level == "alert"
    assert decision.l2_text and "880703" in decision.l2_text
    assert "无明细" not in decision.reason
    assert decision.reason.count(decision.l2_text) == 1


def test_no_alert_300759_keeps_no_alert_disposition() -> None:
    decision = review_holdings(
        [_position("300759", quantity=1000, avg_cost=10.0, last_price=10.2)],
        {},
        -0.07,
        name_resolver=_name_resolver,
    )[0]

    assert decision.action == "HOLD"
    assert decision.reason_code == "no_alert"
    assert decision.alert_level == "hold"
    assert decision.thesis_state == "intact"
    assert "未触发红灯" in decision.reason
    assert "无明细" not in decision.reason


def test_legacy_alert_without_board_facts_keeps_reduce(monkeypatch) -> None:
    monkeypatch.delenv("GOT_HOLDING_PRIMARY_BOARD_READ", raising=False)
    decision = review_holdings(
        [_position("600001", quantity=1000, avg_cost=10.0, last_price=10.2)],
        {"600001": _alert("reduce", reasons=("旧15板OR",))},
        -0.07,
        name_resolver=_name_resolver,
    )[0]

    assert decision.alert_level == "reduce"
    assert decision.action == "REDUCE"
    assert decision.reason_code == "watch_reduce"
    assert decision.reduce_quantity == 500


def test_002009_known_primary_never_attributes_other_board_facts(monkeypatch) -> None:
    monkeypatch.setenv("GOT_HOLDINGS_LLM_REVIEW_SHADOW", "1")
    monkeypatch.delenv("GOT_HOLDING_PRIMARY_BOARD_READ", raising=False)
    thesis = SimpleNamespace(
        entry_date=None,
        drift_watch_since=None,
        sector_name="人形机器人",
        primary_board_code="880703",
    )
    facts = (
        BoardAlertFact(code="880703", name="人形机器人", capital_phase="confirming"),
        BoardAlertFact(
            code="880447", name="工程机械", fading=True, crowded_divergence=True
        ),
        BoardAlertFact(
            code="880534", name="锂电池概念", fading=True, crowded_divergence=True
        ),
    )
    decision = review_holdings(
        [_position("002009", quantity=1000, avg_cost=10.0, last_price=10.2)],
        {
            "002009": _alert(
                "alert",
                reasons=("板级告警",),
                sector_name="",
                board_facts=facts,
            )
        },
        -0.07,
        theses={"002009": thesis},
        name_resolver=_name_resolver,
    )[0]

    assert decision.sector_name == "人形机器人"
    assert decision.primary_board_code == "880703"
    assert decision.primary_board_name == "人形机器人"
    assert "880447" not in decision.reason
    assert "880534" not in decision.reason
    assert "工程机械" not in decision.reason
    assert "锂电池" not in decision.reason

    prompts: list[str] = []
    shadow = review_holdings_llm_shadow(
        [decision],
        "bull",
        llm_call=lambda prompt: prompts.append(prompt)
        or '{"action":"HOLD","reason":"维持"}',
    )
    item = shadow["items"][0]
    assert item["primary_board_code"] == "880703"
    assert item["primary_board_name"] == "人形机器人"
    assert item["primary_board_status"] == "located"
    assert item["l2_text"] == ""
    assert item["l3_text"] == ""
    assert "880447" not in prompts[0]
    assert "880534" not in prompts[0]


def test_llm_shadow_items_include_board_columns(monkeypatch) -> None:
    monkeypatch.setenv("GOT_HOLDINGS_LLM_REVIEW_SHADOW", "1")
    decision = _decision(
        "600001",
        action="HOLD",
        alert_level="alert",
        reason_code="watch_alert",
        primary_board_code="880001",
        primary_board_name="半导体",
        primary_board_status="warning",
        l2_text="L2主驱动板告警（880001: fading）",
        l3_text="L3辅板提示：单一辅板走弱（880002）",
    )
    result = review_holdings_llm_shadow(
        [decision],
        "bull",
        llm_call=lambda prompt: '{"action":"HOLD","reason":"维持"}',
    )
    item = result["items"][0]
    assert item["primary_board_code"] == "880001"
    assert item["primary_board_name"] == "半导体"
    assert item["primary_board_status"] == "warning"
    assert item["l2_text"] == "L2主驱动板告警（880001: fading）"
    assert item["l3_text"] == "L3辅板提示：单一辅板走弱（880002）"


# ── 主/辅板落库与 LLM 影子三列证据 ───────────────────────────────────────


def test_apply_thesis_states_persists_and_preserves_primary_board_fields(
    isolated_db,
) -> None:
    as_of = date(2026, 12, 9)
    _add_thesis(isolated_db, "600001")
    entries = [
        {
            "symbol": "600001",
            "sector_name": "半导体",
            "family_name": "科技",
            "entry_price": 10.0,
            "primary_board_code": "880001",
            "secondary_driver_codes": ["880002", "880003"],
        },
        {
            "symbol": "600002",
            "sector_name": "白酒",
            "family_name": "消费",
            "entry_price": 20.0,
            "primary_board_code": "880010",
            "secondary_driver_codes": [],
        },
    ]

    result = apply_thesis_states([], entries, as_of)
    assert result["errors"] == []

    session = isolated_db.get_session()
    try:
        rows = {
            row.symbol: row
            for row in session.query(HoldingThesisRecord)
            .filter(HoldingThesisRecord.entry_date == as_of)
            .all()
        }
    finally:
        session.close()

    assert rows["600001"].primary_board_code == "880001"
    assert json.loads(rows["600001"].secondary_driver_codes) == ["880002", "880003"]
    assert rows["600002"].primary_board_code == "880010"
    assert json.loads(rows["600002"].secondary_driver_codes) == []

    # 同日重跑省略主/辅板字段：保留既有值
    rerun = apply_thesis_states(
        [],
        [
            {
                "symbol": "600001",
                "sector_name": "半导体",
                "family_name": "科技",
                "entry_price": 10.5,
            }
        ],
        as_of,
    )
    assert rerun["errors"] == []
    session = isolated_db.get_session()
    try:
        row = (
            session.query(HoldingThesisRecord)
            .filter(
                HoldingThesisRecord.symbol == "600001",
                HoldingThesisRecord.entry_date == as_of,
            )
            .one()
        )
    finally:
        session.close()
    assert row.entry_price == pytest.approx(10.5)
    assert row.primary_board_code == "880001"
    assert json.loads(row.secondary_driver_codes) == ["880002", "880003"]


def test_llm_shadow_prompt_has_three_column_evidence_and_no_mutation(
    monkeypatch,
) -> None:
    monkeypatch.setenv("GOT_HOLDINGS_LLM_REVIEW_SHADOW", "1")
    decision = _decision(
        "600001",
        action="HOLD",
        alert_level="alert",
        reason_code="watch_alert",
        primary_board_code="880001",
        primary_board_name="半导体",
        primary_board_status="warning",
        secondary_board_codes=("880002",),
    )
    before = dataclasses.asdict(decision)
    cards = {
        "600001": {
            "880001": _board_card(
                board_name="半导体",
                capital_phase="fading",
                capital_card="资金卡-半导体",
                tech_supply_card="供给卡-半导体",
                crowding_tag="高位拥挤",
                phase="mature",
                ma60_position="above",
                composite_score=77.5,
            ),
            "880002": _board_card(
                board_name="辅板", capital_phase="confirming", crowded=False
            ),
        }
    }
    prompts: list[str] = []

    def fake_llm(prompt: str) -> str:
        prompts.append(prompt)
        return '{"action":"HOLD","reason":"证据充分"}'

    result = review_holdings_llm_shadow(
        [decision],
        "bull",
        llm_call=fake_llm,
        holding_board_cards=cards,
    )

    assert result["enabled"] is True
    assert result["reviewed"] == 1
    assert len(prompts) == 1
    prompt = prompts[0]
    assert "主驱动板: 半导体(880001)" in prompt
    assert "热度:" in prompt and "供给卡-半导体" in prompt
    assert "phase=mature" in prompt
    assert "MA60位置=above" in prompt
    assert "综合评分=77.5" in prompt
    assert "资金:" in prompt and "资金卡-半导体" in prompt
    assert "相位=fading" in prompt
    assert "拥挤标签=高位拥挤" in prompt
    assert "辅板提示:" in prompt and "880002" in prompt
    assert '"action":"HOLD|REDUCE|EXIT"' in prompt
    assert dataclasses.asdict(decision) == before


def test_llm_shadow_prompt_marks_unknown_primary(monkeypatch) -> None:
    monkeypatch.setenv("GOT_HOLDINGS_LLM_REVIEW_SHADOW", "1")
    decision = _decision(
        "600001", action="REDUCE", alert_level="reduce", reason_code="watch_reduce"
    )
    prompts: list[str] = []
    review_holdings_llm_shadow(
        [decision],
        "bull",
        llm_call=lambda prompt: prompts.append(prompt)
        or '{"action":"REDUCE","reason":"维持"}',
    )
    assert "unknown_primary（仅展示提示）" in prompts[0]
    assert "主驱动板:" in prompts[0]
    assert "热度:" in prompts[0]
    assert "资金:" in prompts[0]
