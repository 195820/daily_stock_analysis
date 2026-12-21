# -*- coding: utf-8 -*-
"""Node 4 v2.0 schema / storage / config 契约测试（2026-12-08）。

只验证向后兼容与静态契约：不构造 LLM、不访问网络、不写数据库。
覆盖：
1. 旧 NewsContext(status/overall_impact/impact_score) 构造仍合法，新字段默认空；
2. NewsEvent / DataQuality / CatalystEvent v2 字段默认值与范围约束；
3. Node4BoardLedgerRecord 表名、列集合、唯一键与索引；
4. catalyst_config 的 GOT_NODE4_* 名称存在、缺省值与回滚开关（测试结束恢复进程环境）。
"""
import importlib
import os
import unittest
from unittest import mock

from pydantic import ValidationError

import src.got.catalyst_config as catalyst_config
from src.got.schemas import CatalystEvent, DataQuality, NewsContext, NewsEvent
from src.storage import Node4BoardLedgerRecord

NODE4_V2_CONFIG_NAMES = (
    "GOT_NODE4_V2_ENABLED",
    "GOT_NODE4_LEDGER_DAYS",
    "GOT_NODE4_FERMENT_LOOKBACK_DAYS",
    "GOT_NODE4_FERMENT_MIN_MENTIONS",
    "GOT_NODE4_BUCKET_ITEM_CAP",
    "GOT_NODE4_BUCKET_MAX_TOKENS",
    "GOT_NODE4_NEGATIVE_MIN_CONFIDENCE",
    "GOT_NODE4_LEADER_TOP_N",
    "GOT_NODE4_LEADER_WEIGHT_PCT",
    "GOT_NODE4_CLUSTER_MIN_STOCKS",
    "GOT_NODE4_ANNOUNCEMENTS_ENABLED",
    "GOT_NODE4_COMMODITY_ENABLED",
    "GOT_NODE4_COMMODITY_THRESHOLD_PCT",
    "GOT_NODE4_COMMODITY_HARD_EXCLUDE_PCT",
    "GOT_NODE4_COMMODITY_HISTORY_PATH",
    "GOT_NODE4_PULL_LOOKBACK_DAYS",
    "GOT_NODE4_PULL_MAX_BOARDS",
)


class TestNewsContextBackwardCompatibility(unittest.TestCase):
    def test_legacy_three_field_constructor_still_valid(self):
        ctx = NewsContext(status="normal", overall_impact="neutral", impact_score=0.1)
        self.assertEqual(ctx.status, "normal")
        self.assertEqual(ctx.overall_impact, "neutral")
        self.assertAlmostEqual(ctx.impact_score, 0.1)
        self.assertEqual(ctx.major_events, [])

    def test_v2_fields_default_empty(self):
        ctx = NewsContext(overall_impact="neutral", impact_score=0.0)
        self.assertEqual(ctx.board_events, {})
        self.assertEqual(ctx.negative_alerts, [])
        self.assertEqual(ctx.fermenting_clusters, [])
        self.assertEqual(ctx.macro_events, [])
        self.assertEqual(ctx.commodity_signals, [])
        self.assertEqual(ctx.board_ledger_evidence, {})
        self.assertIsNone(ctx.node4_v2_meta)
        # 默认工厂不共享可变对象
        self.assertIsNot(ctx.board_events, NewsContext(overall_impact="neutral", impact_score=0.0).board_events)

    def test_v2_fields_accept_payload(self):
        ctx = NewsContext(
            overall_impact="positive",
            impact_score=0.4,
            board_events={"BK0001": [{"board_code": "BK0001", "event_bucket": "supply_shock"}]},
            negative_alerts=[{"board_code": "BK0002", "alert_scope": "holding"}],
            fermenting_clusters=[{"board_code": "BK0003", "mention_count": 4}],
            macro_events=[{"event_bucket": "macro_policy"}],
            commodity_signals=[{"board_code": "BK0004", "title": "原油涨价"}],
            board_ledger_evidence={"BK0001": [{"item_id": "x", "title": "t"}]},
            node4_v2_meta={"bucket_counts": {"macro_policy": 1}},
        )
        self.assertEqual(ctx.board_events["BK0001"][0]["event_bucket"], "supply_shock")
        self.assertEqual(ctx.commodity_signals[0]["board_code"], "BK0004")
        self.assertEqual(ctx.node4_v2_meta["bucket_counts"]["macro_policy"], 1)


class TestNewsEventV2Defaults(unittest.TestCase):
    def _legacy_event(self, **overrides):
        payload = dict(
            event_type="industry",
            title="某产业事件",
            summary="摘要",
            impact_level="medium",
            sentiment="positive",
        )
        payload.update(overrides)
        return NewsEvent(**payload)

    def test_legacy_constructor_still_valid(self):
        event = self._legacy_event()
        self.assertEqual(event.affected_sectors, [])
        self.assertIsNone(event.event_bucket)

    def test_v2_defaults(self):
        event = self._legacy_event()
        self.assertEqual(event.board_codes, [])
        self.assertEqual(event.evidence_ids, [])
        self.assertIsNone(event.event_bucket)
        self.assertIsNone(event.novelty)
        self.assertIsNone(event.ferment_days)
        self.assertIsNone(event.confidence)
        self.assertIsNone(event.novelty_type)
        self.assertIsNone(event.economic_driver)
        self.assertIsNone(event.driver_layer)
        self.assertIsNone(event.pricing_horizon)

    def test_mechanism_enums_accept_values(self) -> None:
        event = self._legacy_event(
            novelty_type="first_seen",
            economic_driver="technology",
            driver_layer="fundamental",
            pricing_horizon="long_term",
        )
        self.assertEqual(event.novelty_type, "first_seen")
        self.assertEqual(event.economic_driver, "technology")
        self.assertEqual(event.driver_layer, "fundamental")
        self.assertEqual(event.pricing_horizon, "long_term")

    def test_confidence_bounds(self):
        self.assertAlmostEqual(self._legacy_event(confidence=0.0).confidence, 0.0)
        self.assertAlmostEqual(self._legacy_event(confidence=1.0).confidence, 1.0)
        with self.assertRaises(ValidationError):
            self._legacy_event(confidence=1.01)
        with self.assertRaises(ValidationError):
            self._legacy_event(confidence=-0.01)

    def test_catalyst_event_board_code_optional(self):
        legacy = CatalystEvent(
            event_id="e1",
            event_date="2026-12-08",
            event_type="macro",
            title="事件",
            sector="有色金属",
            source="macro_rule",
        )
        self.assertIsNone(legacy.board_code)
        grounded = legacy.model_copy(update={"board_code": "BK0478"})
        self.assertEqual(grounded.board_code, "BK0478")


class TestDataQualityV2Defaults(unittest.TestCase):
    def test_all_v2_fields_optional(self):
        dq = DataQuality()
        for name in (
            "llm_truncation_rate",
            "board_hallucination_rate",
            "evidence_dropped",
            "bucket_counts",
            "negative_alerts_by_scope",
            "ledger_total_items_30d",
            "feed_status",
            "hk_routine_filtered",
        ):
            self.assertIsNone(getattr(dq, name), name)

    def test_v2_fields_accept_payload(self):
        dq = DataQuality(
            llm_truncation_rate=0.25,
            board_hallucination_rate=0.0,
            evidence_dropped=2,
            bucket_counts={"macro_policy": 1, "supply_shock": 2},
            negative_alerts_by_scope={"holding": 1},
            ledger_total_items_30d=42,
            feed_status="ok",
            hk_routine_filtered=3,
        )
        self.assertEqual(dq.bucket_counts["supply_shock"], 2)
        self.assertEqual(dq.hk_routine_filtered, 3)
        self.assertEqual(dq.ledger_total_items_30d, 42)
        self.assertEqual(dq.feed_status, "ok")

    def test_rate_bounds(self):
        with self.assertRaises(ValidationError):
            DataQuality(llm_truncation_rate=1.5)


class TestNode4BoardLedgerRecord(unittest.TestCase):
    def test_table_name(self):
        self.assertEqual(Node4BoardLedgerRecord.__tablename__, "node4_board_ledger")

    def test_required_columns(self):
        expected = {
            "id", "item_id", "event_kind", "board_code", "board_name", "title", "summary",
            "source", "url", "published_at", "stock_code", "signal_bucket", "direction",
            "trigger_terms", "confidence", "mention_count", "first_seen_date",
            "last_seen_date", "created_at", "updated_at",
        }
        actual = set(Node4BoardLedgerRecord.__table__.columns.keys())
        self.assertEqual(expected - actual, set())
        self.assertTrue(expected <= actual)

    def test_unique_key_and_indexes(self):
        table = Node4BoardLedgerRecord.__table__
        unique_sets = {
            tuple(sorted(constraint.columns.keys()))
            for constraint in table.constraints
            if constraint.__class__.__name__ == "UniqueConstraint"
        }
        self.assertIn(("board_code", "event_kind", "item_id"), unique_sets)

        indexed = set()
        for index in table.indexes:
            indexed.update(column.name for column in index.columns)
        for column in (
            "item_id", "board_code", "stock_code", "signal_bucket",
            "first_seen_date", "last_seen_date",
        ):
            self.assertIn(column, indexed, column)


class TestNode4V2Config(unittest.TestCase):
    def tearDown(self):
        # 测试内 reload 过模块：按真实进程环境重建，避免污染其它测试
        importlib.reload(catalyst_config)

    def test_all_names_exist(self):
        for name in NODE4_V2_CONFIG_NAMES:
            self.assertTrue(hasattr(catalyst_config, name), name)

    def test_defaults_and_rollback_switch(self):
        cleared = {name: os.environ.pop(name) for name in NODE4_V2_CONFIG_NAMES if name in os.environ}
        try:
            mod = importlib.reload(catalyst_config)
            self.assertTrue(mod.GOT_NODE4_V2_ENABLED)
            self.assertEqual(mod.GOT_NODE4_LEDGER_DAYS, 30)
            self.assertEqual(mod.GOT_NODE4_FERMENT_LOOKBACK_DAYS, 14)
            self.assertEqual(mod.GOT_NODE4_FERMENT_MIN_MENTIONS, 3)
            self.assertEqual(mod.GOT_NODE4_BUCKET_ITEM_CAP, 60)
            self.assertEqual(mod.GOT_NODE4_BUCKET_MAX_TOKENS, 8000)
            self.assertEqual(mod.GOT_NODE4_NEGATIVE_MAX_TOKENS, 8000)
            self.assertAlmostEqual(mod.GOT_NODE4_NEGATIVE_MIN_CONFIDENCE, 0.70)
            self.assertEqual(mod.GOT_NODE4_LEADER_TOP_N, 3)
            self.assertAlmostEqual(mod.GOT_NODE4_LEADER_WEIGHT_PCT, 0.10)
            self.assertEqual(mod.GOT_NODE4_CLUSTER_MIN_STOCKS, 3)
            self.assertTrue(mod.GOT_NODE4_ANNOUNCEMENTS_ENABLED)
            self.assertTrue(mod.GOT_NODE4_COMMODITY_ENABLED)
            self.assertAlmostEqual(mod.GOT_NODE4_COMMODITY_THRESHOLD_PCT, 3.0)
            self.assertAlmostEqual(mod.GOT_NODE4_COMMODITY_HARD_EXCLUDE_PCT, 8.0)
            self.assertEqual(
                mod.GOT_NODE4_COMMODITY_HISTORY_PATH.replace("\\", "/"),
                "data/got_node4/commodity_history.json",
            )
            self.assertEqual(mod.GOT_NODE4_PULL_LOOKBACK_DAYS, 14)
            self.assertEqual(mod.GOT_NODE4_PULL_MAX_BOARDS, 40)
        finally:
            os.environ.update(cleared)
            importlib.reload(catalyst_config)

    def test_switch_accepts_false_and_truthy_forms(self):
        with mock.patch.dict(os.environ, {"GOT_NODE4_V2_ENABLED": "0"}, clear=False):
            self.assertFalse(importlib.reload(catalyst_config).GOT_NODE4_V2_ENABLED)
        with mock.patch.dict(os.environ, {"GOT_NODE4_V2_ENABLED": "on"}, clear=False):
            self.assertTrue(importlib.reload(catalyst_config).GOT_NODE4_V2_ENABLED)
        # tearDown 会 reload 回到真实环境


if __name__ == "__main__":
    unittest.main()
