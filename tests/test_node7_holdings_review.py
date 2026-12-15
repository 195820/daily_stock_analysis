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
from src.got.node7.holdings_review import (
    HoldingDecision,
    apply_thesis_states,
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


def _alert(level: str, reasons=("破位",), sector_name: str = "合成板块"):
    return SimpleNamespace(level=level, reasons=reasons, sector_name=sector_name)


def _name_resolver(symbol: str, raw_name) -> str:
    """测试内不触碰离线股票索引，名称回退保持确定性。"""
    return str(raw_name or symbol)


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
