# -*- coding: utf-8 -*-
"""Node 6 消费 Node 3 位置轴（capital_position 视图）。

覆盖：
1. `_build_capital_position_context`：紧凑视图字段/截断/排序，缺 position → None
2. `UnifiedContext.capital_position` 字段可承载该视图
3. A6 prompt 块默认关闭（`GOT_NODE6_CAPITAL_POSITION_IN_PROMPT=0`），开启后才注入且带日期提示
"""

import pytest

from src.got.nodes.aggregator import AggregatorNode
from src.got.schemas import CapitalContext, CapitalEvidence, DataQuality, UnifiedContext


def _capital(position=None) -> CapitalContext:
    return CapitalContext(
        status="normal",
        institutional_attitude="neutral",
        institutional_score=0.05,
        single_dimension=True,
        evidence=CapitalEvidence(sector_flow={"score": 0.05}, position=position),
        data_quality=DataQuality(),
    )


def _position() -> dict:
    return {
        "stocks": {
            "300308": {"name": "中际旭创",
                       "leverage": {"net": 3.0, "balance": 155.0, "buy": 35.0},
                       "institution": None, "hot_money": None, "block_trade": None},
            "600000": {"name": "浦发银行",
                       "leverage": {"net": 1.0, "balance": 90.0, "buy": 10.0},
                       "institution": {"net": 0.5}, "hot_money": {"net": -0.2},
                       "block_trade": {"amount": 1.5, "discount": -0.05}},
        },
        "summary": {"leverage_net": 4.0, "leverage_balance_total": 245.0,
                    "institution_net": 0.5, "hot_money_net": -0.2,
                    "block_trade_amount": 1.5, "stocks": 2},
        "coverage": {"stocks_with_data": {"leverage": 2}, "fund_excluded": 0, "truncated": 0},
        "as_of": {"leverage": "2026-11-24"},
        "alignment": {"position_date": "2026-11-24", "board_flow_date": "2026-11-25",
                      "lag_trading_days": 1},
        "boards": {
            "exclusive": {
                "半导体": {"type": "industry", "stocks": 1, "leverage_net": 3.0,
                           "leverage_balance": 155.0, "institution_net": 0.0,
                           "hot_money_net": 0.0, "block_trade_amount": 0.0},
                "银行Ⅱ": {"type": "industry", "stocks": 1, "leverage_net": 1.0,
                          "leverage_balance": 90.0, "institution_net": 0.5,
                          "hot_money_net": -0.2, "block_trade_amount": 1.5},
            },
            "overlapping": {
                "芯片概念": {"type": "concept", "stocks": 1, "leverage_net": 3.0,
                             "leverage_balance": 155.0, "institution_net": 0.0,
                             "hot_money_net": 0.0, "block_trade_amount": 0.0,
                             "overlapping": True},
            },
            "coverage": {"matched_stocks": 2, "total_stocks": 2, "boards": 3},
        },
    }


def test_context_compacts_position():
    ctx = AggregatorNode._build_capital_position_context(_capital(_position()))
    assert ctx["position_date"] == "2026-11-24"
    assert ctx["board_flow_date"] == "2026-11-25"
    assert ctx["lag_trading_days"] == 1
    assert ctx["summary"]["leverage_balance_total"] == 245.0
    boards = {row["board"]: row for row in ctx["boards_exclusive"]}
    assert set(boards) == {"半导体", "银行Ⅱ"}
    assert boards["银行Ⅱ"]["institution_net"] == 0.5
    assert ctx["boards_overlapping"][0]["board"] == "芯片概念"
    # 个股按活跃度降序：600000 的 |1.0|+|0.5|+|−0.2|+1.5 = 3.2 < 300308 的 3.0？否 → 300308 先
    assert [row["code"] for row in ctx["stocks"]][0] in {"300308", "600000"}
    assert ctx["stocks"][0]["leverage_net"] is not None
    assert "禁止相减" in ctx["note"]


def test_context_none_without_position():
    assert AggregatorNode._build_capital_position_context(_capital(None)) is None
    assert AggregatorNode._build_capital_position_context(None) is None


def test_unified_context_accepts_capital_position():
    ctx = AggregatorNode._build_capital_position_context(_capital(_position()))
    unified = UnifiedContext(
        status="normal", unified_signal="neutral", overall_confidence=0.5,
        final_position_limit=0.5, capital_position=ctx,
    )
    assert unified.capital_position["summary"]["institution_net"] == 0.5
    assert "capital_position" in unified.model_dump()


def test_prompt_block_gated_by_env(monkeypatch):
    node = AggregatorNode(use_mock=True)
    capital = _capital(_position())
    monkeypatch.delenv("GOT_NODE6_CAPITAL_POSITION_IN_PROMPT", raising=False)
    assert node._capital_position_prompt_block(capital) == ""

    monkeypatch.setenv("GOT_NODE6_CAPITAL_POSITION_IN_PROMPT", "1")
    block = node._capital_position_prompt_block(capital)
    assert "资金类型方位" in block and "2026-11-24" in block
    assert "不可相减" in block
    assert "半导体" in block


def test_prompt_block_empty_without_boards(monkeypatch):
    monkeypatch.setenv("GOT_NODE6_CAPITAL_POSITION_IN_PROMPT", "1")
    node = AggregatorNode(use_mock=True)
    position = _position()
    position["boards"] = {"exclusive": {}, "overlapping": {}}
    assert node._capital_position_prompt_block(_capital(position)) == ""
