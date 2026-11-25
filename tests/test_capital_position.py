# -*- coding: utf-8 -*-
"""Node 3 资金位置轴（capital_position）：三类资金的个股级净进出。

覆盖：
1. 两融 SSE/SZSE 合并 + 代码归一 + Δ余额（缺前值时退 买入−偿还）
2. 龙虎榜/机构/大宗的规范化（去重、|净额| 取大、成交额加权折溢率）
3. build_position_block：游资 = 龙虎榜净买 − 机构净买（仅同日）、summary 汇总、单位换算
"""

from datetime import date

import pandas as pd
import pytest

from src.got import capital_position as cp


# ─────────────────────────── 规范化 ───────────────────────────

def test_merge_margin_frames_both_markets():
    sse = pd.DataFrame({
        "信用交易日期": ["20261123", "20261123"],
        "标的证券代码": ["000001", "600000"],
        "标的证券简称": ["平安银行", "浦发银行"],
        "融资余额": [1_000_000_000.0, 8e8],
        "融资买入额": [2e8, 1e8],
        "融资偿还额": [1e8, 0.5e8],
    })
    szse = pd.DataFrame({
        "证券代码": ["300001"],
        "证券简称": ["特锐德"],
        "融资余额": [3e8],
        "融资买入额": [0.5e8],
    })
    merged = cp._merge_margin_frames([("sse", sse), ("szse", szse)])
    assert set(merged) == {"000001", "600000", "300001"}
    assert merged["000001"]["balance"] == pytest.approx(1e9)
    assert merged["000001"]["buy"] == pytest.approx(2e8)
    assert merged["300001"]["repay"] is None  # SZSE 无偿还列


def test_norm_billboard_dedup_keeps_largest():
    df = pd.DataFrame({
        "股票代码": ["000530", "000530", "301622"],
        "股票名称": ["冰山冷热", "冰山冷热", "英思特"],
        "龙虎榜净买额": [-1e7, -4e7, 2e7],
        "上榜原因": ["原因A", "原因B", "原因C"],
    })
    rows = cp._norm_billboard(df)
    assert rows["000530"]["net"] == pytest.approx(-4e7)
    assert rows["000530"]["reason_count"] == 2
    assert rows["301622"]["net"] == pytest.approx(2e7)


def test_norm_institution_dedup_and_seats():
    df = pd.DataFrame({
        "代码": ["000530", "000530"],
        "名称": ["冰山冷热", "冰山冷热"],
        "机构买入净额": [1.5e8, 1.75e8],
        "机构买入总额": [2.1e8, 2.9e8],
        "机构卖出总额": [0.6e8, 1.15e8],
        "买方机构数": [2, 2],
        "卖方机构数": [1, 0],
    })
    rows = cp._norm_institution(df)
    assert rows["000530"]["net"] == pytest.approx(1.75e8)
    assert rows["000530"]["buy_seats"] == 2
    assert rows["000530"]["sell_seats"] == 0


def test_norm_block_trade_weighted_discount():
    df = pd.DataFrame({
        "证券代码": ["301622", "301622"],
        "证券简称": ["英思特", "英思特"],
        "折溢率": [-0.09, -0.05],
        "成交总额": [5000.0, 5000.0],
        "成交笔数": [2, 1],
    })
    rows = cp._norm_block_trade(df)
    assert rows["301622"]["amount"] == pytest.approx(10000.0)
    assert rows["301622"]["deals"] == 3
    assert rows["301622"]["discount"] == pytest.approx(-0.07)


# ─────────────────────────── 组装 ───────────────────────────

def _as_of(lhb="2026-11-24", inst="2026-11-24") -> dict:
    return {"leverage": "2026-11-21", "lhb": lhb, "institution": inst, "block_trade": "2026-11-24"}


def _build(**overrides):
    args = dict(
        margin={
            "000001": {"name": "平安银行", "balance": 1e9, "buy": 2e8, "repay": 1e8},
            "000002": {"name": "万科A", "balance": 5e8, "buy": 1e8, "repay": 0.4e8},
        },
        margin_prev={"000001": {"name": "平安银行", "balance": 9e8, "buy": None, "repay": None}},
        billboard={"000001": {"name": "平安银行", "net": 4e8, "reason_count": 1}},
        institution={
            "000001": {"name": "平安银行", "net": 3e8, "buy": 5e8, "sell": 2e8,
                       "buy_seats": 2, "sell_seats": 1},
        },
        block_trade={"000001": {"name": "平安银行", "amount": 10000.0, "discount": -0.07, "deals": 3}},
        as_of=_as_of(),
    )
    args.update(overrides)
    return cp.build_position_block(**args)


def test_leverage_uses_balance_delta_or_buy_minus_repay():
    block = _build()
    assert block["stocks"]["000001"]["leverage"]["net"] == pytest.approx(1.0)      # 1e9-9e8
    assert block["stocks"]["000001"]["leverage"]["balance"] == pytest.approx(10.0)
    # 无前值 → 退 买入−偿还 = 1e8-0.4e8 = 0.6亿
    assert block["stocks"]["000002"]["leverage"]["net"] == pytest.approx(0.6)


def test_hot_money_is_lhb_minus_institution():
    block = _build()
    slot = block["stocks"]["000001"]
    assert slot["institution"]["net"] == pytest.approx(3.0)
    assert slot["hot_money"]["lhb_net"] == pytest.approx(4.0)
    assert slot["hot_money"]["net"] == pytest.approx(1.0)


def test_hot_money_none_when_dates_differ():
    block = _build(as_of=_as_of(lhb="2026-11-24", inst="2026-11-21"))
    assert block["stocks"]["000001"]["hot_money"] is None
    assert block["summary"]["hot_money_net"] is None


def test_block_trade_wan_to_yi_and_summary():
    block = _build()
    trade = block["stocks"]["000001"]["block_trade"]
    assert trade["amount"] == pytest.approx(1.0)
    assert trade["discount"] == pytest.approx(-0.07)
    summary = block["summary"]
    assert summary["leverage_net"] == pytest.approx(1.6)
    assert summary["institution_net"] == pytest.approx(3.0)
    assert summary["hot_money_net"] == pytest.approx(1.0)
    assert summary["block_trade_amount"] == pytest.approx(1.0)
    assert summary["stocks"] == 2


def test_leverage_position_and_balance_total():
    """位置层：融资余额存量为「起点方位」，net 为当日增量。"""
    block = _build()
    assert block["summary"]["leverage_balance_total"] == pytest.approx(15.0)
    positions = block["positions"]["leverage"]
    assert positions["total_balance"] == pytest.approx(15.0)
    assert [row["code"] for row in positions["top"]] == ["000001", "000002"]
    assert positions["top"][0]["share"] == pytest.approx(10.0 / 15.0, abs=1e-6)


def test_alignment_contract_declares_lag_and_no_subtraction(monkeypatch):
    """跨日契约：position_date/flow_date/lag 显式，且写明禁止相减。"""
    monkeypatch.setattr(cp, "trading_days_between", lambda s, e: 1)
    block = cp.build_position_block(
        margin={"000001": {"name": "平安银行", "balance": 1e9, "buy": 2e8, "repay": 1e8}},
        margin_prev={"000001": {"balance": 9e8}},
        billboard={}, institution={}, block_trade={},
        as_of=_as_of(), flow_date=date(2026, 11, 24),
    )
    alignment = block["alignment"]
    assert alignment["position_date"] == "2026-11-21"
    assert alignment["board_flow_date"] == "2026-11-24"
    assert alignment["lag_trading_days"] == 1
    assert alignment["comparable_layers"]["position"] == ["leverage.balance", "leverage.net"]
    assert "禁止相减" in alignment["rule"]
    assert "leverage.net" in alignment["rule"]


def test_alignment_without_flow_date():
    block = _build()
    assert block["alignment"]["board_flow_date"] is None
    assert block["alignment"]["lag_trading_days"] is None
    # 三类流量同日 → flow_layer_date 有值；与板块日缺失时 flow_lag 为 None
    assert block["alignment"]["flow_layer_date"] == "2026-11-24"
    assert block["alignment"]["flow_lag_trading_days"] is None


def test_alignment_flow_layer_same_day_detected(monkeypatch):
    """三类流量同日 → flow_layer_date 有值；与板块日不一致时给出 flow_lag。"""
    monkeypatch.setattr(cp, "trading_days_between", lambda s, e: 1 if s and e and s != e else 0)
    block = cp.build_position_block(
        margin={}, margin_prev={},
        billboard={"000530": {"name": "冰山冷热", "net": 4e7, "reason_count": 1}},
        institution={"000530": {"name": "冰山冷热", "net": 2e7, "buy": 3e7, "sell": 1e7,
                                "buy_seats": 1, "sell_seats": 0}},
        block_trade={},
        as_of={"leverage": None, "lhb": "2026-11-24", "institution": "2026-11-24",
               "block_trade": None},
        flow_date=date(2026, 11, 25),
    )
    alignment = block["alignment"]
    assert alignment["flow_layer_date"] == "2026-11-24"
    assert alignment["flow_dates"] == {"lhb": "2026-11-24", "institution": "2026-11-24"}
    assert alignment["flow_lag_trading_days"] == 1
    # 同日 → 游资仍可算
    assert block["stocks"]["000530"]["hot_money"]["net"] == pytest.approx(0.2)


def test_funds_excluded_from_leverage(monkeypatch):
    assert cp.is_fund_code("159915", "创业板ETF")
    assert cp.is_fund_code("513180", "恒指科技")
    assert not cp.is_fund_code("300308", "中际旭创")
    block = cp.build_position_block(
        margin={
            "159915": {"name": "创业板ETF", "balance": 1e9, "buy": 2e8, "repay": 0.0},
            "300308": {"name": "中际旭创", "balance": 1e9, "buy": 2e8, "repay": 1e8},
        },
        margin_prev={"159915": {"balance": 5e8}, "300308": {"balance": 9e8}},
        billboard={}, institution={}, block_trade={}, as_of=_as_of(),
    )
    assert "159915" not in block["stocks"]
    assert block["coverage"]["fund_excluded"] == 1
    assert block["summary"]["leverage_net"] == pytest.approx(1.0)


def test_rare_types_survive_truncation():
    """龙虎榜/机构/大宗个股数量有限，不得被两融大票按活跃度挤掉。"""
    margin = {f"{i:06d}": {"name": f"股{i}", "balance": 1e10 * (i + 1), "buy": None, "repay": None}
              for i in range(cp.MAX_STOCKS + 10)}
    margin_prev = {code: {"balance": 0.0} for code in margin}
    block = cp.build_position_block(
        margin=margin, margin_prev=margin_prev,
        billboard={"000530": {"name": "冰山冷热", "net": 4e7, "reason_count": 1}},
        institution={"000530": {"name": "冰山冷热", "net": 2e7, "buy": 3e7, "sell": 1e7,
                                "buy_seats": 1, "sell_seats": 0}},
        block_trade={"301622": {"name": "英思特", "amount": 3668.9, "discount": -0.1, "deals": 1}},
        as_of=_as_of(),
    )
    assert "000530" in block["stocks"]
    assert "301622" in block["stocks"]
    assert len(block["stocks"]) == cp.MAX_STOCKS


def test_empty_inputs_return_none():
    assert cp.build_position_block(margin={}, margin_prev={}, billboard={}, institution={},
                                   block_trade={}, as_of=_as_of()) is None


def test_truncation_keeps_summary_full():
    margin = {f"{i:06d}": {"name": f"股{i}", "balance": 1e8 * (i + 1), "buy": None, "repay": None}
              for i in range(cp.MAX_STOCKS + 5)}
    margin_prev = {code: {"balance": 0.0} for code in margin}
    block = cp.build_position_block(margin=margin, margin_prev=margin_prev, billboard={},
                                    institution={}, block_trade={}, as_of=_as_of())
    assert len(block["stocks"]) == cp.MAX_STOCKS
    assert block["coverage"]["truncated"] == 5
    assert block["summary"]["stocks"] == cp.MAX_STOCKS + 5


# ─────────────────────────── IO 编排（无网络） ───────────────────────────

def test_compute_position_block_degrades_per_source(monkeypatch):
    monkeypatch.setattr(cp, "prev_trading_day", lambda d: date(2026, 11, 21))

    def _boom():
        raise RuntimeError("billboard down")

    block = cp.compute_position_block(
        date(2026, 11, 24),
        fetch_margin=False,
        fetch_billboard=_boom,
        fetch_institution=lambda ymd: pd.DataFrame({
            "代码": ["000530"], "名称": ["冰山冷热"],
            "机构买入净额": [1.75e8], "机构买入总额": [2.9e8], "机构卖出总额": [1.15e8],
            "买方机构数": [2], "卖方机构数": [0],
        }),
        fetch_block_trade=lambda ymd: pd.DataFrame(),
    )
    assert block is not None
    assert block["stocks"]["000530"]["institution"]["net"] == pytest.approx(1.75)
    assert block["as_of"]["lhb"] is None and block["as_of"]["leverage"] is None
