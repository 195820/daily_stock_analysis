# -*- coding: utf-8 -*-
"""decision_plan 装配/对账的会话生命周期回归。

生产接线（portfolio_decision.py:419-437）在 assemble()/reconcile() 返回**之后**才调用
assemble_log_lines()/reconcile_log_lines()；而这两个函数自建 session 并在返回前 commit+close。
若 ORM 属性在 commit 时被过期（sessionmaker 缺省 expire_on_commit=True），日志层读取会抛
DetachedInstanceError，于是「装配成功、日志报失败」——2026-10-27 13:20 生产实跑复现：
trade_plans 两行已落库，trade_plan_log 却写着「当日计划装配失败（不阻断）:
Instance <TradePlanRecord …> is not bound to a Session」。
"""

from __future__ import annotations

import os
import sqlite3
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from src.config import Config
from src.got.decision_plan import (
    allocation_notional,
    assemble,
    assemble_log_lines,
    reconcile,
    reconcile_log_lines,
)
from src.storage import (
    DatabaseManager,
    HoldingThesisRecord,
    TradePlanRecord,
)


@pytest.fixture()
def isolated_db(tmp_path):
    old_database_path = os.environ.get("DATABASE_PATH")
    os.environ["DATABASE_PATH"] = str(tmp_path / "decision_plan_session.db")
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


def _allocation(**overrides) -> SimpleNamespace:
    fields = dict(
        symbol="600519",
        name="贵州茅台",
        action="buy",
        target_quantity=100,
        target_value=150000.0,
        price_range=[1500.0, 1520.0],
        is_ambush_entry=False,
    )
    fields.update(overrides)
    return SimpleNamespace(**fields)


def _decision(allocation) -> SimpleNamespace:
    return SimpleNamespace(allocation=allocation, unified_scoring=[])


def test_assemble_records_readable_after_session_close(isolated_db) -> None:
    written = assemble(
        _decision([_allocation()]), SimpleNamespace(), date(2026, 10, 27)
    )

    # 返回值必须能喂给日志层（生产接线顺序），且不得退化成「装配失败」
    lines = assemble_log_lines(written)
    assert lines[0] == "当日计划装配: 1 条写入 trade_plans"
    assert not any("失败" in line for line in lines)
    assert "600519 buy 100股" in lines[1]

    with isolated_db.get_session() as session:
        rows = session.query(TradePlanRecord).all()
    assert len(rows) == 1
    assert rows[0].execution_status == "pending"


def test_reconcile_records_readable_after_session_close(isolated_db) -> None:
    yesterday = date(2026, 10, 26)
    session = isolated_db.get_session()
    session.add(
        TradePlanRecord(
            plan_date=yesterday,
            symbol="600519",
            name="贵州茅台",
            lane="mainline",
            action="buy",
            target_quantity=100.0,
            target_value=150000.0,
            execution_status="pending",
            valid_until=yesterday + timedelta(days=3),
        )
    )
    session.commit()
    session.close()

    updated = reconcile(yesterday, {"600519": 100})

    lines = reconcile_log_lines(yesterday, updated)
    assert lines[0] == "昨日对账(2026-10-26): 1 条状态回填"
    assert not any("失败" in line for line in lines)
    assert "→ executed" in lines[1]

    with isolated_db.get_session() as check:
        assert check.query(TradePlanRecord).one().execution_status == "executed"


def test_reconcile_log_lines_include_plan_id_and_date(isolated_db) -> None:
    as_of = date(2026, 10, 26)
    session = isolated_db.get_session()
    session.add(
        TradePlanRecord(
            plan_date=as_of,
            symbol="600519",
            name="贵州茅台",
            lane="mainline",
            action="buy",
            target_quantity=100.0,
            target_value=150000.0,
            execution_status="pending",
            valid_until=as_of + timedelta(days=3),
        )
    )
    session.commit()
    session.close()

    updated = reconcile(as_of, {"600519": 100})
    lines = reconcile_log_lines(as_of, updated)
    with isolated_db.get_session() as check:
        plan_id = check.query(TradePlanRecord).one().id

    assert lines == [
        "昨日对账(2026-10-26): 1 条状态回填",
        f"- [mainline] 600519 buy → executed (id={plan_id}, plan_date=2026-10-26)",
    ]


def test_reconcile_cancelled_buy_closes_open_anchors(isolated_db) -> None:
    """I-4：买入计划 cancelled 后，对应 open thesis 必须关闭。

    Node 7 v2.0 已无埋伏快照锚（ambush_position_snapshots 不再由 Phase 2 写入），
    对账收敛为只关 thesis。
    """
    yesterday = date(2026, 10, 26)
    session = isolated_db.get_session()
    session.add_all([
        TradePlanRecord(
            plan_date=yesterday,
            symbol="002741",
            name="光华科技",
            lane="ambush",
            action="buy",
            target_quantity=100.0,
            target_value=1000.0,
            execution_status="pending",
            valid_until=yesterday + timedelta(days=3),
        ),
        HoldingThesisRecord(
            symbol="002741",
            sector_name="机器人",
            family_name="机器人",
            entry_date=date(2026, 10, 25),
            entry_price=10.0,
            source="got_buy",
            lifecycle_state="intact",
            is_open=True,
        ),
        # 对照：没有 cancelled buy plan 的 open thesis 不得被误关
        HoldingThesisRecord(
            symbol="600519",
            sector_name="白酒",
            family_name="消费",
            entry_date=date(2026, 10, 25),
            entry_price=1500.0,
            source="got_buy",
            lifecycle_state="intact",
            is_open=True,
        ),
    ])
    session.commit()
    session.close()

    # 可信非空快照中不含 002741 → actual_qty=0（票消失）；空 dict 不可信不得误判清仓
    updated = reconcile(yesterday, {"000001": 100})
    assert len(updated) == 1

    with isolated_db.get_session() as check:
        assert check.query(TradePlanRecord).one().execution_status == "cancelled"
        thesis = check.query(HoldingThesisRecord).filter_by(symbol="002741").one()
        assert thesis.is_open is False
        assert thesis.lifecycle_state == "closed"
        control = check.query(HoldingThesisRecord).filter_by(symbol="600519").one()
        assert control.is_open is True


def test_assemble_sell_writes_action_quantity_and_notional(isolated_db) -> None:
    """EXIT 写卖出股数/名义金额与 holding_exit（无触发价）；REDUCE 写减仓数量。"""
    exit_alloc = _allocation(
        symbol="600001",
        name="测试清仓",
        action="sell",
        current_quantity=4200,
        target_quantity=0,
        quantity_delta=-4200,
        target_value=0.0,
        price_range=(6.5645, 6.91),
    )
    reduce_alloc = _allocation(
        symbol="600002",
        name="测试减仓",
        action="sell",
        current_quantity=1000,
        target_quantity=700,
        quantity_delta=-300,
        target_value=7000.0,
        price_range=(9.8, 10.0),
    )
    plan_date = date(2026, 10, 27)
    written = assemble(
        _decision([exit_alloc, reduce_alloc]),
        SimpleNamespace(),
        plan_date,
    )
    assert len(written) == 2
    assert allocation_notional(exit_alloc) == pytest.approx(4200 * 6.91)
    assert allocation_notional(reduce_alloc) == pytest.approx(300 * 10.0)

    with isolated_db.get_session() as session:
        exit_row = (
            session.query(TradePlanRecord)
            .filter_by(symbol="600001")
            .one()
        )
        assert exit_row.lane == "holding_exit"
        assert exit_row.target_quantity == pytest.approx(4200.0)
        assert exit_row.target_value == pytest.approx(29022.0)
        assert exit_row.trigger_price is None
        assert exit_row.execution_mode == "immediate"
        assert exit_row.valid_until == plan_date
        assert exit_row.fill_price is None
        assert exit_row.executed_at is None
        assert exit_row.base_quantity == pytest.approx(4200.0)
        reduce_row = (
            session.query(TradePlanRecord)
            .filter_by(symbol="600002")
            .one()
        )
        assert reduce_row.lane == "holding_reduce"
        assert reduce_row.target_quantity == pytest.approx(300.0)
        assert reduce_row.target_value == pytest.approx(3000.0)
        assert reduce_row.base_quantity == pytest.approx(1000.0)
        assert reduce_row.trigger_price == pytest.approx(9.8)
        assert reduce_row.execution_mode == "conditional"
        assert reduce_row.valid_until > plan_date


@pytest.mark.parametrize(
    "current_quantity, expected_status",
    [
        (0, "executed"),
        (4200, "cancelled"),
        (2000, "partial"),
    ],
)
def test_reconcile_immediate_exit_uses_holdings_snapshot(
    isolated_db, current_quantity, expected_status
) -> None:
    yesterday = date(2026, 10, 26)
    session = isolated_db.get_session()
    session.add(
        TradePlanRecord(
            plan_date=yesterday,
            symbol="600001",
            name="测试清仓",
            lane="holding_exit",
            action="sell",
            target_quantity=4200.0,
            target_value=29022.0,
            trigger_price=None,
            execution_status="pending",
            # 即使 valid_until 已早于 as_of，holding_exit 也不得被过期，仍按持仓评估
            valid_until=yesterday - timedelta(days=1),
        )
    )
    session.commit()
    session.close()

    updated = reconcile(yesterday, {"600001": current_quantity})
    assert len(updated) == 1
    assert updated[0].execution_status == expected_status
    with isolated_db.get_session() as check:
        assert check.query(TradePlanRecord).one().execution_status == expected_status


def test_assemble_writes_execution_mode_and_immediate_valid_until(isolated_db) -> None:
    buy_alloc = _allocation()
    plan_date = date(2026, 10, 27)
    written = assemble(_decision([buy_alloc]), SimpleNamespace(), plan_date)
    assert len(written) == 1
    assert written[0].execution_mode == "conditional"
    assert written[0].valid_until > plan_date
    assert written[0].base_quantity is None

    # 同日重跑更新路径也必须写入 execution_mode / valid_until（旧行原为 NULL/远期）
    session = isolated_db.get_session()
    session.add(
        TradePlanRecord(
            plan_date=plan_date,
            symbol="600519",
            name="贵州茅台",
            lane="holding_exit",
            action="sell",
            target_quantity=100.0,
            target_value=150000.0,
            execution_status="pending",
            valid_until=plan_date + timedelta(days=5),
        )
    )
    session.commit()
    session.close()
    exit_alloc = _allocation(
        symbol="600519",
        action="sell",
        current_quantity=100,
        target_quantity=0,
        quantity_delta=-100,
        target_value=0.0,
        price_range=(1500.0, 1520.0),
    )
    updated_written = assemble(_decision([exit_alloc]), SimpleNamespace(), plan_date)
    assert len(updated_written) == 1
    assert updated_written[0].execution_mode == "immediate"
    assert updated_written[0].valid_until == plan_date
    assert updated_written[0].base_quantity == pytest.approx(100.0)


def test_reconcile_conditional_expired_before_holdings_evaluation(isolated_db) -> None:
    """plan_date 早于昨日且 valid_until < as_of 的 pending 条件计划 → expired（不先看持仓）。"""
    as_of = date(2026, 10, 26)
    old_plan_date = date(2026, 10, 20)
    session = isolated_db.get_session()
    session.add(
        TradePlanRecord(
            plan_date=old_plan_date,
            symbol="600519",
            name="贵州茅台",
            lane="mainline",
            action="buy",
            target_quantity=100.0,
            target_value=150000.0,
            execution_status="pending",
            execution_mode="conditional",
            valid_until=as_of - timedelta(days=1),
        )
    )
    session.commit()
    session.close()

    # 持仓已满足买入条件，但过期判据必须先于持仓评估
    updated = reconcile(as_of, {"600519": 100})
    assert len(updated) == 1
    assert updated[0].execution_status == "expired"
    with isolated_db.get_session() as check:
        assert check.query(TradePlanRecord).one().execution_status == "expired"


def test_reconcile_scans_older_pending_plans_still_valid(isolated_db) -> None:
    """plan_date 早于昨日但 valid_until >= as_of 的 pending 计划仍会被对账。"""
    as_of = date(2026, 10, 26)
    session = isolated_db.get_session()
    session.add(
        TradePlanRecord(
            plan_date=as_of - timedelta(days=5),
            symbol="600519",
            name="贵州茅台",
            lane="mainline",
            action="buy",
            target_quantity=100.0,
            target_value=150000.0,
            execution_status="pending",
            execution_mode="conditional",
            valid_until=as_of + timedelta(days=1),
        )
    )
    session.commit()
    session.close()

    updated = reconcile(as_of, {"600519": 100})
    assert len(updated) == 1
    assert updated[0].execution_status == "executed"
    with isolated_db.get_session() as check:
        assert check.query(TradePlanRecord).one().execution_status == "executed"


def test_assemble_sell_expires_older_pending_sell_plans(isolated_db) -> None:
    """新卖单装配时过期同标的更早 pending 卖单，保留买单/他标的/当日行。"""
    today = date(2026, 11, 5)
    session = isolated_db.get_session()
    session.add_all([
        # 002311 旧减仓单：应被新卖单过期
        TradePlanRecord(
            plan_date=today - timedelta(days=2),
            symbol="002311",
            name="海大集团",
            lane="holding_reduce",
            action="sell",
            target_quantity=100.0,
            target_value=1000.0,
            execution_status="pending",
            execution_mode="conditional",
            valid_until=today + timedelta(days=1),
        ),
        # 002311 旧清仓单：应被新卖单过期
        TradePlanRecord(
            plan_date=today - timedelta(days=1),
            symbol="002311",
            name="海大集团",
            lane="holding_exit",
            action="sell",
            target_quantity=200.0,
            target_value=2000.0,
            execution_status="pending",
            execution_mode="immediate",
            valid_until=today - timedelta(days=1),
        ),
        # 002311 旧买单：不得被动
        TradePlanRecord(
            plan_date=today - timedelta(days=1),
            symbol="002311",
            name="海大集团",
            lane="mainline",
            action="buy",
            target_quantity=100.0,
            target_value=1000.0,
            execution_status="pending",
            valid_until=today + timedelta(days=2),
        ),
        # 其他标的旧卖单：不得被动
        TradePlanRecord(
            plan_date=today - timedelta(days=1),
            symbol="000858",
            name="五粮液",
            lane="holding_reduce",
            action="reduce",
            target_quantity=50.0,
            target_value=500.0,
            execution_status="pending",
            execution_mode="conditional",
            valid_until=today + timedelta(days=1),
        ),
    ])
    session.commit()
    session.close()

    alloc = _allocation(
        symbol="002311",
        name="海大集团",
        action="sell",
        current_quantity=1000,
        target_quantity=800,
        quantity_delta=-200,
        target_value=2000.0,
        price_range=(10.0, 10.5),
    )
    written = assemble(_decision([alloc]), SimpleNamespace(), today)
    assert len(written) == 1
    assert written[0].lane == "holding_reduce"
    assert written[0].execution_status == "pending"

    with isolated_db.get_session() as check:
        old_reduce = check.query(TradePlanRecord).filter_by(
            symbol="002311", plan_date=today - timedelta(days=2)
        ).one()
        assert old_reduce.lane == "holding_reduce"
        assert old_reduce.execution_status == "expired"
        old_exit = check.query(TradePlanRecord).filter_by(
            symbol="002311",
            lane="holding_exit",
            plan_date=today - timedelta(days=1),
        ).one()
        assert old_exit.execution_status == "expired"
        old_buy = check.query(TradePlanRecord).filter_by(
            symbol="002311",
            lane="mainline",
            plan_date=today - timedelta(days=1),
        ).one()
        assert old_buy.execution_status == "pending"
        other_sell = check.query(TradePlanRecord).filter_by(symbol="000858").one()
        assert other_sell.execution_status == "pending"
        current = check.query(TradePlanRecord).filter_by(
            symbol="002311", plan_date=today
        ).one()
        assert current.execution_status == "pending"
        current_id = current.id

    # 同日重跑不得把当日新卖单自己过期
    rerun = assemble(_decision([alloc]), SimpleNamespace(), today)
    assert len(rerun) == 1
    assert rerun[0].execution_status == "pending"
    with isolated_db.get_session() as check:
        current_rows = check.query(TradePlanRecord).filter_by(
            symbol="002311", plan_date=today
        ).all()
        assert len(current_rows) == 1
        assert current_rows[0].id == current_id
        assert current_rows[0].execution_status == "pending"


def test_assemble_same_day_rerun_resets_cancelled_plan_to_pending(
    isolated_db,
) -> None:
    today = date(2026, 10, 27)
    session = isolated_db.get_session()
    session.add(
        TradePlanRecord(
            plan_date=today,
            symbol="002311",
            name="海大集团",
            lane="holding_reduce",
            action="sell",
            target_quantity=200.0,
            target_value=2000.0,
            base_quantity=2400.0,
            execution_status="cancelled",
            execution_mode="conditional",
            valid_until=today + timedelta(days=3),
        )
    )
    session.commit()
    session.close()

    alloc = _allocation(
        symbol="002311",
        name="海大集团",
        action="sell",
        current_quantity=2400,
        target_quantity=2200,
        quantity_delta=-200,
        target_value=3410.0,
        price_range=(17.05, 17.4),
    )
    written = assemble(_decision([alloc]), SimpleNamespace(), today)
    assert len(written) == 1
    assert written[0].execution_status == "pending"
    assert "pending" in assemble_log_lines(written)[1]
    with isolated_db.get_session() as check:
        row = check.query(TradePlanRecord).filter_by(
            symbol="002311", plan_date=today
        ).one()
        assert row.execution_status == "pending"
        assert row.base_quantity == pytest.approx(2400.0)


def test_assemble_same_day_rerun_preserves_executed_and_partial_status(
    isolated_db,
) -> None:
    """同日重跑不得把已对账的 executed / partial 计划覆盖回 pending。"""
    today = date(2026, 10, 27)
    session = isolated_db.get_session()
    session.add_all([
        TradePlanRecord(
            plan_date=today,
            symbol="002311",
            name="海大集团",
            lane="holding_reduce",
            action="sell",
            target_quantity=200.0,
            target_value=2000.0,
            base_quantity=2400.0,
            execution_status="executed",
            execution_mode="conditional",
            valid_until=today + timedelta(days=3),
        ),
        TradePlanRecord(
            plan_date=today,
            symbol="000858",
            name="五粮液",
            lane="holding_reduce",
            action="sell",
            target_quantity=100.0,
            target_value=1500.0,
            base_quantity=1000.0,
            execution_status="partial",
            execution_mode="conditional",
            valid_until=today + timedelta(days=3),
        ),
    ])
    session.commit()
    session.close()

    allocs = [
        _allocation(
            symbol="002311",
            name="海大集团",
            action="sell",
            current_quantity=2200,
            target_quantity=2000,
            quantity_delta=-200,
            target_value=3410.0,
            price_range=(17.05, 17.4),
        ),
        _allocation(
            symbol="000858",
            name="五粮液",
            action="sell",
            current_quantity=950,
            target_quantity=900,
            quantity_delta=-50,
            target_value=750.0,
            price_range=(15.0, 15.5),
        ),
    ]
    written = assemble(_decision(allocs), SimpleNamespace(), today)
    by_symbol = {r.symbol: r.execution_status for r in written}
    assert by_symbol == {"002311": "executed", "000858": "partial"}

    with isolated_db.get_session() as check:
        rows = {
            r.symbol: r.execution_status
            for r in check.query(TradePlanRecord).filter_by(plan_date=today).all()
        }
        assert rows == {"002311": "executed", "000858": "partial"}


def test_reconcile_legacy_holding_reduce_expires_while_exit_control_evaluates(
    isolated_db,
) -> None:
    """legacy holding_reduce(target_quantity<=0, execution_mode=NULL) 过期优先；
    holding_exit immediate 对照仍按持仓快照评估（票消失 → executed）。
    """
    as_of = date(2026, 11, 6)
    old_date = date(2026, 11, 5)
    session = isolated_db.get_session()
    session.add_all([
        TradePlanRecord(
            plan_date=old_date,
            symbol="002311",
            name="海大集团",
            lane="holding_reduce",
            action="sell",
            target_quantity=0.0,
            target_value=0.0,
            execution_status="pending",
            execution_mode=None,
            valid_until=as_of - timedelta(days=1),
        ),
        TradePlanRecord(
            plan_date=old_date,
            symbol="600001",
            name="测试清仓",
            lane="holding_exit",
            action="sell",
            target_quantity=4200.0,
            target_value=29022.0,
            execution_status="pending",
            execution_mode=None,
            valid_until=as_of - timedelta(days=1),
        ),
    ])
    session.commit()
    session.close()

    # 可信非空快照不含 600001 → 清仓票消失 → executed
    updated = reconcile(as_of, {"000001": 100})
    assert {plan.symbol: plan.execution_status for plan in updated} == {
        "002311": "expired",
        "600001": "executed",
    }
    with isolated_db.get_session() as check:
        legacy = check.query(TradePlanRecord).filter_by(symbol="002311").one()
        assert legacy.execution_status == "expired"
        control = check.query(TradePlanRecord).filter_by(symbol="600001").one()
        assert control.execution_status == "executed"


def test_migration_adds_trade_plan_timing_columns_idempotently(tmp_path) -> None:
    """旧库 trade_plans 缺 execution_mode/fill_price/executed_at 时初始化自动补列且可重跑。"""
    db_path = tmp_path / "legacy_trade_plans.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE trade_plans ("
        "id INTEGER PRIMARY KEY, "
        "plan_date DATE NOT NULL, "
        "symbol VARCHAR(16) NOT NULL, "
        "action VARCHAR(16), "
        "execution_status VARCHAR(20)"
        ")"
    )
    conn.execute(
        "INSERT INTO trade_plans (plan_date, symbol, action, execution_status) "
        "VALUES ('2026-10-20', '600519', 'buy', 'pending')"
    )
    conn.commit()
    conn.close()

    old_database_path = os.environ.get("DATABASE_PATH")
    os.environ["DATABASE_PATH"] = str(db_path)
    Config.reset_instance()
    DatabaseManager.reset_instance()
    try:
        db = DatabaseManager.get_instance()
        with db.get_session() as session:
            columns = {
                row[1]
                for row in session.execute(
                    text("PRAGMA table_info(trade_plans)")
                ).fetchall()
            }
        assert {"execution_mode", "fill_price", "executed_at", "base_quantity"} <= columns

        # 幂等：再次执行迁移不报错、不破坏存量行
        db._migrate_trade_plan_timing_columns()
        with db.get_session() as session:
            columns_again = {
                row[1]
                for row in session.execute(
                    text("PRAGMA table_info(trade_plans)")
                ).fetchall()
            }
            legacy_row = session.execute(
                text(
                    "SELECT symbol, execution_mode, base_quantity FROM trade_plans "
                    "WHERE plan_date = '2026-10-20'"
                )
            ).one()
        assert columns_again == columns
        assert legacy_row.symbol == "600519"
        assert legacy_row.execution_mode is None
        assert legacy_row.base_quantity is None
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        if old_database_path is None:
            os.environ.pop("DATABASE_PATH", None)
        else:
            os.environ["DATABASE_PATH"] = old_database_path


def _seed_base_sell_plan(
    isolated_db,
    *,
    base_quantity: float = 4700.0,
    target_quantity: float = 2300.0,
    plan_date: date = date(2026, 10, 26),
    valid_until: date = date(2026, 10, 29),
    created_at: datetime = datetime(2026, 10, 26, 9, 0),
    execution_mode: str = "conditional",
    lane: str = "holding_reduce",
) -> None:
    session = isolated_db.get_session()
    session.add(
        TradePlanRecord(
            plan_date=plan_date,
            symbol="600001",
            name="测试减仓",
            lane=lane,
            action="sell",
            target_quantity=target_quantity,
            target_value=23000.0,
            base_quantity=base_quantity,
            execution_status="pending",
            execution_mode=execution_mode,
            valid_until=valid_until,
            created_at=created_at,
        )
    )
    session.commit()
    session.close()


@pytest.mark.parametrize(
    "actual_qty, expected_status",
    [
        (2400, "executed"),   # 4700 → 2400，reduced=2300 == target=2300
        (3500, "partial"),    # 4700 → 3500，reduced=1200 < target=2300
    ],
)
def test_reconcile_base_sell_delta_marks_executed_or_partial(
    isolated_db, actual_qty, expected_status
) -> None:
    """截图差值对账：按 base_quantity - actual_qty 判 executed/partial。"""
    _seed_base_sell_plan(isolated_db)
    as_of = date(2026, 10, 27)

    updated = reconcile(as_of, {"600001": actual_qty})

    assert len(updated) == 1
    assert updated[0].execution_status == expected_status
    with isolated_db.get_session() as check:
        assert check.query(TradePlanRecord).one().execution_status == expected_status


def test_reconcile_base_sell_unchanged_stays_pending_until_updated_or_valid_until(
    isolated_db,
) -> None:
    """4700→4700 未变且快照未更新、未到期：保持 pending；到达 valid_until 才 cancelled。"""
    _seed_base_sell_plan(
        isolated_db,
        plan_date=date(2026, 10, 26),
        valid_until=date(2026, 10, 29),
        created_at=datetime(2026, 10, 26, 13, 30),
    )

    # 无快照时间戳且未到期 → 保持 pending
    updated = reconcile(date(2026, 10, 27), {"600001": 4700})
    assert updated == []
    with isolated_db.get_session() as check:
        assert check.query(TradePlanRecord).one().execution_status == "pending"

    # 快照时间戳不晚于计划创建时间且未到期 → 保持 pending
    updated_stale = reconcile(
        date(2026, 10, 27),
        {"600001": 4700, "__snapshot_updated_at__": "2026-10-26T13:30:00"},
    )
    assert updated_stale == []
    with isolated_db.get_session() as check:
        assert check.query(TradePlanRecord).one().execution_status == "pending"

    # 到达 valid_until 仍未变 → cancelled
    updated_due = reconcile(date(2026, 10, 29), {"600001": 4700})
    assert len(updated_due) == 1
    assert updated_due[0].execution_status == "cancelled"
    with isolated_db.get_session() as check:
        assert check.query(TradePlanRecord).one().execution_status == "cancelled"


def test_reconcile_base_sell_unchanged_cancelled_when_snapshot_newer(
    isolated_db,
) -> None:
    """4700→4700 未变但快照更新时间晚于计划创建时间：直接判 cancelled。"""
    _seed_base_sell_plan(
        isolated_db,
        plan_date=date(2026, 10, 26),
        valid_until=date(2026, 10, 29),
        created_at=datetime(2026, 10, 26, 13, 30),
    )

    updated = reconcile(
        date(2026, 10, 27),
        {"600001": 4700},
        snapshot_updated_at=datetime(2026, 10, 27, 9, 45),
    )
    assert len(updated) == 1
    assert updated[0].execution_status == "cancelled"
    with isolated_db.get_session() as check:
        assert check.query(TradePlanRecord).one().execution_status == "cancelled"


def test_reconcile_base_sell_unchanged_expired_after_valid_until(
    isolated_db,
) -> None:
    """4700→4700 未变且已超过 valid_until：判 expired。"""
    _seed_base_sell_plan(
        isolated_db,
        plan_date=date(2026, 10, 26),
        valid_until=date(2026, 10, 29),
        created_at=datetime(2026, 10, 26, 13, 30),
    )

    updated = reconcile(date(2026, 10, 30), {"600001": 4700})
    assert len(updated) == 1
    assert updated[0].execution_status == "expired"
    with isolated_db.get_session() as check:
        assert check.query(TradePlanRecord).one().execution_status == "expired"


@pytest.mark.parametrize(
    "snapshot",
    [
        None,
        {},
        {"600001": None},
        {"__snapshot_updated_at__": "2026-10-27T09:00:00"},
    ],
)
def test_reconcile_missing_or_untrusted_snapshot_does_not_falsely_clear(
    isolated_db, snapshot
) -> None:
    """快照缺失/为空/不可信：不得把标的缺失当成已清仓，保持 pending。"""
    _seed_base_sell_plan(isolated_db)
    as_of = date(2026, 10, 27)

    updated = reconcile(as_of, snapshot)

    assert updated == []
    with isolated_db.get_session() as check:
        assert check.query(TradePlanRecord).one().execution_status == "pending"


def test_reconcile_untrusted_snapshot_still_expires_after_valid_until(
    isolated_db,
) -> None:
    """快照不可信但已超过 valid_until：仍按过期结案。"""
    _seed_base_sell_plan(isolated_db, valid_until=date(2026, 10, 25))
    as_of = date(2026, 10, 27)

    updated = reconcile(as_of, {})

    assert len(updated) == 1
    assert updated[0].execution_status == "expired"


def test_assemble_commit_failure_does_not_report_written(
    isolated_db, monkeypatch
) -> None:
    """自建 session commit 失败：rollback 且返回空列表，不得误报 written。"""
    session = isolated_db.get_session()
    original_rollback = session.rollback
    rollback_calls = {"count": 0}

    def _fail_commit():
        raise RuntimeError("commit failed")

    def _tracking_rollback():
        rollback_calls["count"] += 1
        return original_rollback()

    monkeypatch.setattr(session, "commit", _fail_commit)
    monkeypatch.setattr(session, "rollback", _tracking_rollback)
    original_get_session = isolated_db.get_session
    monkeypatch.setattr(isolated_db, "get_session", lambda: session)

    written = assemble(
        _decision([_allocation()]), SimpleNamespace(), date(2026, 10, 27)
    )

    monkeypatch.setattr(isolated_db, "get_session", original_get_session)
    assert written == []
    assert rollback_calls["count"] == 1
    with original_get_session() as check:
        assert check.query(TradePlanRecord).count() == 0


def test_assemble_external_session_defers_commit_to_caller(
    isolated_db, monkeypatch
) -> None:
    """外部传入 session：assemble 不代替调用方 commit，仅 flush 校验并返回记录。"""
    session = isolated_db.get_session()
    commit_calls = []
    original_commit = session.commit

    def _spy_commit():
        commit_calls.append(1)
        return original_commit()

    monkeypatch.setattr(session, "commit", _spy_commit)
    written = assemble(
        _decision([_allocation()]),
        SimpleNamespace(),
        date(2026, 10, 27),
        session=session,
    )

    assert len(written) == 1
    assert written[0].execution_status == "pending"
    assert commit_calls == []
    session.commit()
    session.close()
    with isolated_db.get_session() as check:
        assert check.query(TradePlanRecord).count() == 1
