# -*- coding: utf-8 -*-
"""持仓 `board_codes` 确定性反查（Node 6 v2.0 审计项 #2）。

覆盖：
- PIT 成分表反转后按 code 升序填充；
- 纯数字成分代码补足 6 位；
- 表内无此持仓代码 → 空列表；
- 空持仓 / 持仓读取失败路径不读取成分表；
- 成分表加载异常 → 全空但不抛。
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from src.got import holdings_context
from src.got.node2 import sector_tiers
from src.got.schemas import HoldingBrief, SectorIntel


def _portfolio(*symbols: str) -> dict:
    return {
        "accounts": [
            {
                "positions": [
                    {
                        "symbol": symbol,
                        "name": symbol,
                        "quantity": 100,
                        "avg_cost": 10.0,
                        "last_price": 11.0,
                        "market_value": 1100.0,
                    }
                    for symbol in symbols
                ]
            }
        ]
    }


@pytest.fixture()
def isolated_io(monkeypatch):
    """隔离 SQLite 读取，只保留 board_codes 反查这一条被测链路。"""
    monkeypatch.setattr(holdings_context, "_load_theses", lambda symbols, session=None: {})
    monkeypatch.setattr(holdings_context, "_load_ambush_symbols", lambda symbols, session=None: set())


def _patch_loader(monkeypatch, members=None, error=None):
    calls: dict = {}

    def fake_loader(as_of=None):
        calls["as_of"] = as_of
        if error is not None:
            raise error
        return SimpleNamespace(members=members or {})

    monkeypatch.setattr(sector_tiers, "load_tier_metadata", fake_loader, raising=False)
    return calls


def test_board_codes_filled_sorted_and_zero_filled(monkeypatch, isolated_io):
    calls = _patch_loader(
        monkeypatch,
        {
            "BK002": {"codes": ["600519", "1"]},
            "BK001": {"codes": ["600519"]},
            "BK003": {"codes": [1]},
        },
    )

    ctx = holdings_context.build_holdings_context(
        portfolio=_portfolio("600519", "000001", "300750"),
        as_of=date(2026, 12, 9),
    )

    by_symbol = {p.symbol: p.board_codes for p in ctx.positions}
    assert ctx.status == "normal"
    assert by_symbol["600519"] == ["BK001", "BK002"]
    # 成分表里的纯数字 1 / "1" 均归一化为 000001
    assert by_symbol["000001"] == ["BK002", "BK003"]
    assert by_symbol["300750"] == []
    assert calls["as_of"] == date(2026, 12, 9)


def test_unknown_symbol_gets_empty_board_codes(monkeypatch, isolated_io):
    _patch_loader(monkeypatch, {"BK001": {"codes": ["600519"]}})

    ctx = holdings_context.build_holdings_context(
        portfolio=_portfolio("300750"),
        as_of=date(2026, 12, 9),
    )

    assert [p.board_codes for p in ctx.positions] == [[]]


def test_empty_portfolio_skips_loader(monkeypatch, isolated_io):
    def boom(as_of=None):
        raise AssertionError("空持仓路径不得读取 PIT 成分表")

    monkeypatch.setattr(sector_tiers, "load_tier_metadata", boom, raising=False)

    ctx = holdings_context.build_holdings_context(
        portfolio=_portfolio(),
        as_of=date(2026, 12, 9),
    )

    assert ctx.status == "empty"
    assert ctx.positions == []


def test_snapshot_failure_skips_loader(monkeypatch, isolated_io):
    def boom_snapshot():
        raise RuntimeError("持仓快照读取失败")

    def boom_loader(as_of=None):
        raise AssertionError("降级路径不得读取 PIT 成分表")

    monkeypatch.setattr(holdings_context, "_fetch_snapshot", boom_snapshot)
    monkeypatch.setattr(sector_tiers, "load_tier_metadata", boom_loader, raising=False)

    ctx = holdings_context.build_holdings_context(as_of=date(2026, 12, 9))

    assert ctx.status == "degraded"
    assert "持仓快照读取失败" in (ctx.error or "")


def test_loader_exception_degrades_to_empty_without_raising(monkeypatch, isolated_io):
    _patch_loader(monkeypatch, error=RuntimeError("PIT 快照缺失"))

    ctx = holdings_context.build_holdings_context(
        portfolio=_portfolio("600519"),
        as_of=date(2026, 12, 9),
    )

    assert ctx.status == "normal"
    assert [p.board_codes for p in ctx.positions] == [[]]


def test_schema_new_fields_default_backward_compatible():
    brief_a = HoldingBrief(symbol="600519")
    brief_b = HoldingBrief(symbol="000001")
    assert brief_a.board_codes == []
    assert brief_b.board_codes == []
    assert brief_a.board_codes is not brief_b.board_codes

    intel = SectorIntel(sector_name="半导体")
    assert intel.tech_supply_card is None
    assert intel.capital_game_card is None
    assert intel.crowding_tag is None
    assert intel.verify_label is None
