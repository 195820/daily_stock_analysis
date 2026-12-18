# -*- coding: utf-8 -*-
"""Node 3 v2.0 单元测试：北向死链摘除 / THS 分页门禁 / 314 board_code 资金状态机。

覆盖：
1. DIMENSION_WEIGHTS 仅 sector_flow=1.0，missing_dimensions 不再出现北向；
2. `_fetch_sector_fund_flow` 行业/概念行数门禁 + 指数退避重试 + degraded_industry_only；
3. 残缺日 zscore 阻断（sector_flow_metrics[*].zscore_20d 全空 + meta 标记）；
4. `_apply_game_engine`：314 板状态覆盖率、migration_summary、持仓告警接线、
   data_quality_metrics 契约键；`GOT_NODE3_GAME_ENGINE=0` 回退旧口径。
"""

import os
import sys
import unittest
from unittest.mock import patch

import pandas as pd

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.got.nodes import capital_analysis as ca  # noqa: E402
from src.got.schemas import (  # noqa: E402
    DataQuality,
    HoldingBrief,
    HoldingsContext,
    SectorContext,
    SectorDetail,
)

INDUSTRY_CODES = [f"881{i:03d}" for i in range(1, 109)]  # 108 叶级行业
CONCEPT_CODES = [f"882{i:03d}" for i in range(1, 207)]   # 206 概念


def _industry_name(index: int) -> str:
    return f"行业{index:03d}"


def _concept_name(index: int) -> str:
    return f"概念{index:03d}"


def _build_supply() -> dict:
    """314 板块 + 30 只个股的防御供数快照（board_code 口径）。"""
    sectors: dict[str, dict] = {}
    for i, code in enumerate(INDUSTRY_CODES, start=1):
        if i == 1:
            share, share_20d, pct60 = 0.005, 0.01, 0.5      # 失血 + 宽度不足 → fading
        elif i == 2:
            share, share_20d, pct60 = 0.006, 0.003, 0.4     # 蓄水 → probing
        else:
            share, share_20d, pct60 = 0.003, 0.003, 0.4
        sectors[code] = {
            "code": code,
            "name": _industry_name(i),
            "type": "industry_t",
            "n_members": 30,
            "healthy_tradeable_count": 30,
            "tier": "active_core",
            "turnover_share": share,
            "turnover_share_20d": share_20d,
            "turnover_share_pct60": pct60,
            "distribution_risk": 0.0,
        }
    for i, code in enumerate(CONCEPT_CODES, start=1):
        sectors[code] = {
            "code": code,
            "name": _concept_name(i),
            "type": "concept",
            "n_members": 10,
            "healthy_tradeable_count": 10,
            "tier": "active_core",
            "turnover_share": 0.002,
            "turnover_share_20d": 0.002,
            "turnover_share_pct60": 0.4,
            "distribution_risk": 0.0,
        }

    stocks: dict[str, dict] = {}
    for i in range(30):
        stock_code = f"600{i:03d}"
        industry = INDUSTRY_CODES[i % len(INDUSTRY_CODES)]
        concept = CONCEPT_CODES[i % len(CONCEPT_CODES)]
        ret = -0.03 if industry == INDUSTRY_CODES[0] else 0.01
        stocks[stock_code] = {
            "code": stock_code,
            "name": f"测试股{i:02d}",
            "board_codes": [industry, concept],
            "boards": [sectors[industry]["name"], sectors[concept]["name"]],
            "ret_1330": ret,
            "avg_amt_20d": 2.0e8,
            "is_healthy_tradeable": True,
            "is_st": False,
            "is_suspended": False,
            "float_mv": 1.0e10,
        }

    return {
        "as_of": "2026-12-08",
        "stocks": stocks,
        "sectors": sectors,
        "macro": {"amount_total": 1.2e12},
        "meta": {"n_stocks": len(stocks), "n_sectors": len(sectors)},
    }


def _build_sector_context(supply: dict) -> SectorContext:
    features = []
    tiers: dict[str, str] = {}
    tier_cycle = ("active_core", "dormant", "veto_shell")
    for idx, code in enumerate(INDUSTRY_CODES + CONCEPT_CODES):
        name = supply["sectors"][code]["name"]
        tiers[code] = tier_cycle[idx % 3]
        features.append(
            SectorDetail(
                code=code,
                name=name,
                strength_score=50.0,
                today_change=0.5 if code in INDUSTRY_CODES else -0.5,
            )
        )
    return SectorContext(
        features=features,
        sector_tiers=tiers,
        sector_tier_counts={"active_core": 105, "dormant": 105, "veto_shell": 104},
        defensive_supply=supply,
    )


def _build_frames(concept_rows: int = 320, industry_rows: int = 90):
    concept_df = pd.DataFrame({
        "名称": [_concept_name(i % len(CONCEPT_CODES) + 1) for i in range(concept_rows)],
        "今日净额": [2.0] * concept_rows,
    })
    industry_df = pd.DataFrame({
        "名称": [_industry_name(i % len(INDUSTRY_CODES) + 1) for i in range(industry_rows)],
        "今日净额": [1.0] * industry_rows,
    })
    return concept_df, industry_df


def _ok_gates(concept_rows: int = 320, industry_rows: int = 90) -> dict:
    return {
        "industry_rows": industry_rows,
        "concept_rows": concept_rows,
        "industry_ok": True,
        "concept_ok": True,
        "attempts": {"industry": 1, "concept": 1},
        "zscore_blocked": False,
    }


def _position_payload() -> dict:
    return {
        "stocks": {
            "600000": {
                "name": "测试股00",
                "leverage": {"net": 0.5, "balance": 10.0, "buy": 1.0},
                "institution": None,
                "hot_money": None,
                "block_trade": None,
            },
        },
        "boards_by_code": {
            INDUSTRY_CODES[0]: {
                "stocks": 1,
                "leverage_net": 0.5,
                "leverage_balance": 10.0,
                "institution_net": 0.0,
                "institution_buy_count": 0,
                "institution_sell_count": 0,
                "institution_buy_amt": 0.0,
                "institution_sell_amt": 0.0,
                "hot_money_net": 0.0,
                "hot_money_count": 0,
                "block_trade_amount": 0.0,
                "block_trade_discount_amt": 0.0,
                "block_trade_count": 0,
            },
        },
        "alignment": {
            "position_date": "2026-12-05",
            "flow_layer_date": "2026-12-05",
        },
        "as_of": {"leverage": "2026-12-05"},
        "summary": {"leverage_net": 0.5},
        "coverage": {},
        "sse_margin_missing": False,
    }


class _FakeFetcher:
    def __init__(self, concept_df, industry_df):
        self._concept = concept_df
        self._industry = industry_df
        self.concept_calls = 0
        self.industry_calls = 0

    def get_sector_fund_flow_concept(self):
        self.concept_calls += 1
        return self._concept

    def get_sector_fund_flow_industry(self):
        self.industry_calls += 1
        return self._industry


class TestNorthboundRemoved(unittest.TestCase):
    def test_dimension_weights_only_sector_flow(self):
        self.assertEqual(ca.DIMENSION_WEIGHTS, {"sector_flow": 1.0})
        self.assertNotIn("northbound_realtime", ca.DIMENSION_LABELS)
        self.assertNotIn("北向资金(实时)", ca.DIMENSION_LABELS.values())

    def test_missing_dimensions_exclude_northbound(self):
        node = ca.CapitalAnalysisNode()
        ctx = node._calculate_institutional_score(
            {"sector_flow": None}, DataQuality(), None,
        )
        self.assertEqual(ctx.missing_dimensions, ["板块资金流"])
        self.assertEqual(ctx.status, "failed")

    def test_fetch_all_dimensions_has_single_key(self):
        node = ca.CapitalAnalysisNode()
        with patch.object(
            node, "_fetch_sector_fund_flow",
            new=lambda quality: _async_value({"concept": None, "industry": None}),
        ):
            import asyncio
            raw = asyncio.run(node._fetch_all_dimensions(DataQuality()))
        self.assertEqual(set(raw), {"sector_flow"})


async def _async_value(value):
    return value


class TestThsPaginationGate(unittest.IsolatedAsyncioTestCase):
    async def test_short_concept_retries_and_degrades_industry_only(self):
        concept_df, industry_df = _build_frames(concept_rows=50, industry_rows=90)
        fetcher = _FakeFetcher(concept_df, industry_df)
        node = ca.CapitalAnalysisNode()
        node._fetcher_manager = fetcher

        with patch("time.sleep"):
            data = await node._fetch_sector_fund_flow(DataQuality())

        self.assertIsNotNone(data)
        gates = data["gates"]
        self.assertEqual(gates["concept_rows"], 50)
        self.assertEqual(gates["industry_rows"], 90)
        self.assertFalse(gates["concept_ok"])
        self.assertTrue(gates["industry_ok"])
        self.assertTrue(gates["zscore_blocked"])
        self.assertEqual(gates["attempts"], {"industry": 1, "concept": 3})
        self.assertEqual(fetcher.concept_calls, 3)
        self.assertEqual(fetcher.industry_calls, 1)

        ctx = node._calculate_institutional_score(
            {"sector_flow": data}, DataQuality(), None,
        )
        self.assertEqual(ctx.status, "degraded_industry_only")

    async def test_short_industry_degrades_concept_only(self):
        concept_df, industry_df = _build_frames(concept_rows=320, industry_rows=20)
        fetcher = _FakeFetcher(concept_df, industry_df)
        node = ca.CapitalAnalysisNode()
        node._fetcher_manager = fetcher

        with patch("time.sleep"):
            data = await node._fetch_sector_fund_flow(DataQuality())

        gates = data["gates"]
        self.assertTrue(gates["concept_ok"])
        self.assertFalse(gates["industry_ok"])
        ctx = node._calculate_institutional_score(
            {"sector_flow": data}, DataQuality(), None,
        )
        self.assertEqual(ctx.status, "degraded_concept_only")

    async def test_both_sides_fail_returns_none(self):
        concept_df, industry_df = _build_frames(concept_rows=10, industry_rows=10)
        node = ca.CapitalAnalysisNode()
        node._fetcher_manager = _FakeFetcher(concept_df, industry_df)
        with patch("time.sleep"):
            data = await node._fetch_sector_fund_flow(DataQuality())
        self.assertIsNone(data)


class TestZscoreBlocked(unittest.TestCase):
    @staticmethod
    def _series():
        return {
            "AI视频": [(f"202601{i:02d}", float(i)) for i in range(1, 21)],
        }

    def test_blocked_day_nulls_zscore_and_marks_meta(self):
        node = ca.CapitalAnalysisNode()
        concept_df = pd.DataFrame({"名称": ["AI视频"], "今日净额": [42.0]})
        data = {
            "concept": concept_df,
            "timestamp": "mock",
            "gates": {
                "industry_rows": 90,
                "concept_rows": 120,
                "industry_ok": True,
                "concept_ok": False,
                "attempts": {"industry": 1, "concept": 3},
                "zscore_blocked": True,
            },
        }
        with patch.dict(os.environ, {"DISABLE_NODE3_MULTIDAY": "false"}), patch(
            "src.got.persistence.load_capital_flow_series",
            return_value=(self._series(), []),
        ):
            _, ev = node._score_sector_flow(data, sector_context=None)

        metrics = ev["sector_flow_metrics"]["AI视频"]
        self.assertIsNone(metrics["zscore_20d"])
        self.assertTrue(metrics["zscore_blocked"])
        self.assertIsNone(metrics["zscore_20d"])
        self.assertTrue(ev["flow_metrics_meta"]["zscore_blocked"])
        self.assertEqual(ev["flow_metrics_meta"]["zscore_ready"], 0)
        self.assertEqual(ev["gates"]["concept_rows"], 120)


class TestGameEngine(unittest.IsolatedAsyncioTestCase):
    def _build_node(self, supply, concept_rows=320, industry_rows=90):
        node = ca.CapitalAnalysisNode(use_mock=False)

        async def _fake_fetch_dimensions(quality):
            concept_df, industry_df = _build_frames(concept_rows, industry_rows)
            return {
                "sector_flow": {
                    "concept": concept_df,
                    "industry": industry_df,
                    "timestamp": "test",
                    "gates": _ok_gates(concept_rows, industry_rows),
                },
            }

        async def _fake_fetch_position(sector_context=None):
            return _position_payload()

        node._fetch_all_dimensions = _fake_fetch_dimensions
        node._fetch_position = _fake_fetch_position
        return node

    @staticmethod
    def _holdings() -> HoldingsContext:
        return HoldingsContext(
            symbols=["600000"],
            positions=[
                HoldingBrief(
                    symbol="600000",
                    name="测试股00",
                    sector_name=_industry_name(1),
                ),
            ],
            sector_wishes=[_industry_name(1)],
        )

    async def test_314_states_migration_alerts_and_metrics(self):
        supply = _build_supply()
        sector_context = _build_sector_context(supply)
        node = self._build_node(supply)

        with patch.dict(os.environ, {"GOT_NODE3_GAME_ENGINE": "1"}), patch(
            "src.got.node3.flow_base.load_board_state_history",
            return_value={},
        ):
            result = await node.run(None, sector_context, self._holdings())

        self.assertEqual(result.status, "normal")
        self.assertEqual(len(result.board_capital_state), 314)
        self.assertEqual(set(result.board_capital_state), set(sector_context.sector_tiers))

        state = result.board_capital_state[INDUSTRY_CODES[0]]
        self.assertEqual(state.board_code, INDUSTRY_CODES[0])
        self.assertEqual(state.capital_phase, "fading")
        self.assertTrue(state.semantic_card)
        self.assertLessEqual(len(state.semantic_card), 80)
        self.assertNotIn("None", state.semantic_card)
        self.assertNotIn("nan", state.semantic_card)

        self.assertIsInstance(result.migration_summary, dict)
        self.assertIn("top_inflow", result.migration_summary)

        alerts = result.holdings_capital_alerts
        self.assertTrue(alerts)
        self.assertEqual(
            {row["trigger"] for row in alerts},
            {"board_fading"},
        )
        self.assertIsNotNone(result.evidence.holdings_flow_index)
        self.assertNotIn("alerts", result.evidence.holdings_flow_index)
        self.assertEqual(result.holdings_capital_alerts, alerts)

        metrics = result.data_quality_metrics
        self.assertEqual(set(metrics), {
            "status",
            "layer1_coverage",
            "layer2_coverage",
            "layer3_mapped_count",
            "sse_margin_missing",
            "ths_industry_rows",
            "ths_concept_rows",
            "zscore_blocked",
            "game_engine",
            "universe_size",
            "history_rows_max",
            "history_latest_date",
            "history_basis",
            "history_window_gap",
        })
        self.assertEqual(metrics["game_engine"], "on")
        self.assertEqual(metrics["universe_size"], 314)
        self.assertEqual(metrics["ths_industry_rows"], 90)
        self.assertEqual(metrics["ths_concept_rows"], 320)
        self.assertFalse(metrics["sse_margin_missing"])
        self.assertGreater(metrics["layer1_coverage"], 0.0)
        self.assertGreater(metrics["layer3_mapped_count"], 0)

        # 旧字段仍在（回滚链路可消费）
        self.assertIsNotNone(result.institutional_score)
        self.assertIsNotNone(result.institutional_attitude)
        self.assertIsNotNone(result.evidence.sector_flow)
        self.assertNotIn("北向资金(实时)", result.missing_dimensions)

        # 规则 reasoning 追加 v2 读数（迁徙/阶段/告警）
        self.assertIn("资金迁徙蓄水行业", result.reasoning)
        self.assertIn("板块资金阶段", result.reasoning)
        self.assertIn("持仓资金告警", result.reasoning)

    async def test_no_wishes_leaves_flow_index_none_without_alerts_key(self):
        supply = _build_supply()
        sector_context = _build_sector_context(supply)
        node = self._build_node(supply)
        holdings = HoldingsContext(
            symbols=["600000"],
            positions=[
                HoldingBrief(
                    symbol="600000",
                    name="测试股00",
                    sector_name=_industry_name(1),
                ),
            ],
        )

        with patch.dict(os.environ, {"GOT_NODE3_GAME_ENGINE": "1"}), patch(
            "src.got.node3.flow_base.load_board_state_history",
            return_value={},
        ):
            result = await node.run(None, sector_context, holdings)

        self.assertTrue(result.holdings_capital_alerts)
        self.assertIsNone(result.evidence.holdings_flow_index)

    async def test_migration_uses_leaf_industries_only(self):
        """父级层级行（type=industry_t）不得进入 migration 叶行业口径。"""
        supply = _build_supply()
        parent_code = "880001"
        supply["sectors"][parent_code] = {
            "code": parent_code,
            "name": "制造业",
            "type": "industry_t",
            "n_members": 30,
            "healthy_tradeable_count": 30,
            "tier": "dormant",
            "turnover_share": 0.004,
            "turnover_share_20d": 0.004,
            "turnover_share_pct60": 0.5,
            "distribution_risk": 0.0,
        }
        sector_context = _build_sector_context(supply)
        sector_context.sector_tiers[parent_code] = "dormant"
        sector_context.features.append(
            SectorDetail(
                code=parent_code,
                name="制造业",
                strength_score=50.0,
                today_change=0.0,
            )
        )

        members: dict[str, dict] = {}
        leaf_keys: set[str] = set()
        for i, code in enumerate(INDUSTRY_CODES, start=1):
            key = f"K{i:03d}"
            leaf_keys.add(key)
            members[code] = {
                "name": _industry_name(i),
                "type": "industry_t",
                "codes": [],
                "join": {"key": key},
            }
        # 父级层级：join.key 不在 leaf 集合 → split_universe 归入 raw_hierarchy
        members[parent_code] = {
            "name": "制造业",
            "type": "industry_t",
            "codes": [],
            "join": {"key": "KPARENT"},
        }

        node = self._build_node(supply)
        from src.got.node3 import flow_base as flow_base_mod

        captured: dict[str, list[str]] = {}
        real_build = flow_base_mod.build_migration_summary

        def _spy(universe, layer1, *, leaf_industry_codes=None):
            captured["leaf"] = list(leaf_industry_codes or [])
            return real_build(universe, layer1, leaf_industry_codes=leaf_industry_codes)

        with patch.dict(os.environ, {"GOT_NODE3_GAME_ENGINE": "1"}), patch(
            "src.got.node2.sector_tiers.load_board_members_raw",
            return_value=members,
        ), patch(
            "src.got.node2.sector_tiers.load_leaf_industry_codes",
            return_value=leaf_keys,
        ), patch(
            "src.got.node3.flow_base.build_migration_summary", side_effect=_spy,
        ), patch(
            "src.got.node3.flow_base.load_board_state_history",
            return_value={},
        ):
            result = await node.run(None, sector_context, self._holdings())

        self.assertEqual(len(captured["leaf"]), 108)
        self.assertEqual(set(captured["leaf"]), set(INDUSTRY_CODES))
        self.assertNotIn(parent_code, captured["leaf"])
        self.assertEqual(len(result.board_capital_state), 315)

    async def test_no_supply_only_layer3_marks_degraded(self):
        """无供数快照：Layer 1/2 诚实为空，仅 Layer 3 映射 → degraded（非 normal）。"""
        supply = _build_supply()
        sector_context = _build_sector_context(supply)
        sector_context.defensive_supply = None
        node = self._build_node(supply)

        async def _no_position(sector_context=None):
            return None

        node._fetch_position = _no_position

        with patch.dict(os.environ, {"GOT_NODE3_GAME_ENGINE": "1"}), patch(
            "src.got.node2.defensive_supply.load_supply_snapshot",
            return_value=None,
        ), patch(
            "src.got.node3.flow_base.load_board_state_history",
            return_value={},
        ):
            result = await node.run(None, sector_context, self._holdings())

        self.assertEqual(result.status, "degraded")
        self.assertEqual(result.data_quality_metrics["status"], "degraded")
        self.assertEqual(result.data_quality_metrics["layer1_coverage"], 0.0)
        self.assertEqual(result.data_quality_metrics["layer2_coverage"], 0.0)
        self.assertGreater(result.data_quality_metrics["layer3_mapped_count"], 0)
        self.assertEqual(len(result.board_capital_state), 314)
        self.assertEqual(result.missing_dimensions, [])

    async def test_disabled_engine_keeps_legacy(self):
        supply = _build_supply()
        sector_context = _build_sector_context(supply)
        node = self._build_node(supply)

        with patch.dict(os.environ, {"GOT_NODE3_GAME_ENGINE": "0"}):
            result = await node.run(None, sector_context, self._holdings())

        self.assertEqual(result.board_capital_state, {})
        self.assertIsNone(result.migration_summary)
        self.assertEqual(result.holdings_capital_alerts, [])
        self.assertEqual(result.data_quality_metrics["game_engine"], "disabled")
        self.assertIsNotNone(result.evidence.sector_flow)

    async def test_degraded_no_netflow_keeps_not_failed(self):
        supply = _build_supply()
        sector_context = _build_sector_context(supply)
        node = self._build_node(supply, concept_rows=10, industry_rows=20)

        # 门禁全失败 → 旧逻辑 failed；但位置轴已供数，层 1/2 存在 → degraded_no_netflow
        async def _fake_fetch_dimensions(quality):
            return {"sector_flow": None}

        node._fetch_all_dimensions = _fake_fetch_dimensions

        with patch.dict(os.environ, {"GOT_NODE3_GAME_ENGINE": "1"}), patch(
            "src.got.node3.flow_base.load_board_state_history",
            return_value={},
        ):
            result = await node.run(None, sector_context, self._holdings())

        self.assertEqual(result.status, "degraded_no_netflow")
        self.assertEqual(result.institutional_score, 0.0)
        self.assertEqual(result.institutional_attitude, "neutral")
        # 层 1/2 俱在 → 可用层数 2 > 1，single_dimension=False
        self.assertFalse(result.single_dimension)
        self.assertEqual(len(result.board_capital_state), 314)


if __name__ == "__main__":
    unittest.main()
