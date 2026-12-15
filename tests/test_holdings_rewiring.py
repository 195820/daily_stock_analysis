# -*- coding: utf-8 -*-
"""持仓模块供数接线（H1）回归（Node 7 v2.0 收敛后）。

覆盖：
- H1 供数：HoldingsContext 构建（全账户去重 + thesis 入口锚）、板块名解析、
  Node 3 持仓板块资金流索引
- Node 7 v2.0 局部 LLM 复核影子开关的缺省值 / 影子登记表条目

H2/H3（`assess_holding` / `lookup_decision_history`）已随 Node 7 v2.0 删除，
判定改由 ``node7.holdings_review.review_holdings`` 确定性动作表承载，
历史回查不再进入 Phase 2 决策链。

DB 相关用 DATABASE_PATH 隔离临时库；其余为纯函数/静态方法。
"""

from __future__ import annotations

import os
from datetime import date

import pytest

from src.config import Config
from src.got.schemas import HoldingBrief, HoldingsContext
from src.storage import (
    AmbushPositionSnapshotRecord,
    DatabaseManager,
    HoldingThesisRecord,
)


@pytest.fixture()
def isolated_db(tmp_path):
    old_database_path = os.environ.get("DATABASE_PATH")
    os.environ["DATABASE_PATH"] = str(tmp_path / "holdings_rewiring.db")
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


# =============================================================================
# H1：供数（context builder / 解析 / 索引）
# =============================================================================

def test_build_holdings_context_merges_accounts_and_theses(isolated_db):
    from src.got.holdings_context import build_holdings_context

    with isolated_db.get_session() as session:
        session.add(HoldingThesisRecord(
            symbol="600519", sector_name="白酒", family_name="消费",
            entry_date=date(2026, 10, 20), entry_price=1500.0, source="got_buy",
            catalyst_event_id="evt-1", is_open=True,
        ))
        session.commit()

    portfolio = {
        "accounts": [
            {"positions": [
                {"symbol": "600519", "name": "贵州茅台", "quantity": 100,
                 "avg_cost": 1500.0, "last_price": 1600.0, "unrealized_pnl_pct": 6.7},
                {"symbol": "000001", "name": "平安银行", "quantity": 200,
                 "avg_cost": 10.0, "last_price": 9.5, "unrealized_pnl_pct": -5.0},
            ]},
            {"positions": [
                {"symbol": "600519", "name": "贵州茅台", "quantity": 100},
            ]},
        ],
    }
    ctx = build_holdings_context(as_of=date(2026, 10, 27), portfolio=portfolio)

    assert ctx.status == "normal"
    assert ctx.symbols == ["600519", "000001"]        # 全账户去重
    assert ctx.sector_wishes == ["白酒"]
    assert ctx.catalyst_ids == ["evt-1"]
    assert ctx.entry_source_counts == {"thesis": 1, "ambush": 0, "none": 1}
    by_symbol = {p.symbol: p for p in ctx.positions}
    assert by_symbol["600519"].sector_name == "白酒"
    assert by_symbol["000001"].entry_source == "none"


def test_board_code_index_filters_to_314_vocabulary(monkeypatch):
    from types import SimpleNamespace
    import src.got.node2.sector_tiers as sector_tiers
    from src.got.holdings_context import _board_code_index

    members = {
        "880001": {"name": "叶行业", "type": "industry_t", "join": {"key": "T01"}, "codes": ["600001"]},
        "880002": {"name": "父行业", "type": "industry_t", "join": {"key": "T99"}, "codes": ["600001"]},
        "880003": {"name": "概念", "type": "concept", "codes": ["600001"]},
        "880004": {"name": "风格", "type": "style", "codes": ["600001"]},
    }
    monkeypatch.setattr(
        sector_tiers,
        "load_tier_metadata",
        lambda as_of=None, **kwargs: SimpleNamespace(
            members=members, leaf_codes={"T01"},
        ),
    )
    assert _board_code_index(date(2026, 12, 15))["600001"] == ["880001", "880003"]


def test_build_holdings_context_empty_accounts():
    from src.got.holdings_context import build_holdings_context

    ctx = build_holdings_context(portfolio={"accounts": []})
    assert ctx.status == "empty"
    assert ctx.positions == []


def test_build_holdings_context_ignores_legacy_ambush_snapshot(isolated_db):
    """B2-c：thesis 是唯一入场锚；历史埋伏快照不再产生 ambush 入口来源。"""
    from src.got.holdings_context import build_holdings_context

    with isolated_db.get_session() as session:
        session.add(AmbushPositionSnapshotRecord(
            symbol="300750", sector_name="锂电", category_tag="drift",
            entry_date=date(2026, 10, 22), entry_price=200.0, is_open=True,
        ))
        session.commit()

    ctx = build_holdings_context(
        portfolio={"accounts": [{"positions": [{"symbol": "300750", "quantity": 100}]}]}
    )
    assert ctx.entry_source_counts["ambush"] == 0
    assert ctx.entry_source_counts["none"] == 1
    assert ctx.sector_wishes == []   # 无 thesis → 无板块诉求


def test_match_board_code_resolution_levels():
    from src.got.nodes.sector_analysis import SectorAnalysisNode

    mapping = {
        "半导体": "880001",
        "半导体概念": "880001b",
        "光伏设备": "880002",
        "银行": "880003",
        "银行保险": "880004",
    }
    assert SectorAnalysisNode._match_board_code("半导体", mapping) == "880001"
    assert SectorAnalysisNode._match_board_code("半导体概念", mapping) == "880001b"
    assert SectorAnalysisNode._match_board_code("光伏", {"光伏概念": "880002"}) == "880002"
    # 子串命中多个 → 放弃（不猜）
    assert SectorAnalysisNode._match_board_code("银行", {"银行A": "1", "银行B": "2"}) is None
    assert SectorAnalysisNode._match_board_code("茅台", mapping) is None


def test_build_holdings_flow_index_alias_match_and_miss():
    from src.got.nodes.capital_analysis import CapitalAnalysisNode

    holdings = HoldingsContext(
        sector_wishes=["白酒", "半导体", "银行"],
        positions=[HoldingBrief(symbol="600519")],
    )
    evidence = {
        "sector_flow_all": {"白酒": 10.0, "半导体概念": 5.0},
        "sector_flow_all_3d": {"白酒": 8.0, "半导体概念": 4.0},
        "sector_flow_all_5d": {"白酒": 6.0},
    }
    index = CapitalAnalysisNode._build_holdings_flow_index(evidence, holdings)

    assert index["hit_count"] == 2
    assert index["index"]["白酒"]["matched_key"] == "白酒"
    assert index["index"]["半导体"]["matched_key"] == "半导体概念"   # 别名变体
    assert index["index"]["半导体"]["flow"] == 5.0
    assert index["index"]["银行"]["matched"] is False
    assert index["miss"] == ["银行"]


def test_build_holdings_flow_index_holding_bridge():
    """002009：thesis=动力电池，资金流真实键=动力电池回收，必须经桥接命中。"""
    from src.got.nodes.capital_analysis import CapitalAnalysisNode

    holdings = HoldingsContext(
        sector_wishes=["动力电池"],
        positions=[HoldingBrief(symbol="002009")],
    )
    evidence = {
        "sector_flow_all": {"动力电池回收": 6.05},
        "sector_flow_all_3d": {"动力电池回收": 6.12},
        "sector_flow_all_5d": {"动力电池回收": 5.80},
    }
    index = CapitalAnalysisNode._build_holdings_flow_index(evidence, holdings)

    row = index["index"]["动力电池"]
    assert row["matched"] is True
    assert row["matched_key"] == "动力电池回收"
    assert row["bridge_from"] == "动力电池"
    assert row["flow"] == 6.05
    assert row["flow_3d"] == 6.12
    assert index["hit_count"] == 1
    assert index["miss"] == []
    assert "口径桥接" in index["note"]


def test_build_holdings_flow_index_none_without_wishes():
    from src.got.nodes.capital_analysis import CapitalAnalysisNode

    assert CapitalAnalysisNode._build_holdings_flow_index({}, None) is None
    assert CapitalAnalysisNode._build_holdings_flow_index({}, HoldingsContext()) is None


# =============================================================================
# Node 7 v2.0：局部 LLM 复核影子开关
# =============================================================================

def test_holdings_llm_review_shadow_default_on_and_registered(monkeypatch):
    """缺省开启（纯影子留痕），并在 shadow_registry 登记治理元数据。"""
    from src.got import shadow_registry
    from src.got.node7 import holdings_review

    monkeypatch.delenv(holdings_review.SHADOW_ENV_KEY, raising=False)

    record = shadow_registry.SHADOW_REGISTRY[holdings_review.SHADOW_ENV_KEY]
    assert record.default == "1"
    assert record.status == "shadow"
    assert record.kind == "gate"

    # 默认开启：空决策表不调用 LLM，也返回 enabled 影子结构
    out = holdings_review.review_holdings_llm_shadow(
        [], "bull", llm_call=lambda prompt: '{"action":"HOLD","reason":"x"}',
    )
    assert out["enabled"] is True
    assert out["reviewed"] == 0

    monkeypatch.setenv(holdings_review.SHADOW_ENV_KEY, "0")
    off = holdings_review.review_holdings_llm_shadow(
        [], "bull", llm_call=lambda prompt: '{"action":"HOLD","reason":"x"}',
    )
    assert off["enabled"] is False
