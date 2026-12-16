# -*- coding: utf-8 -*-
"""Node 4 新闻快照采集（GOT 之外，零 LLM）单测。

覆盖：正常采集计数、空采集不抛错、只采滚动新闻线（禁采论坛/热榜/Intelligence）、
采集异常向上传播，以及「采集路径禁止调用 LLM」的硬断言。
"""

from __future__ import annotations

import asyncio
import os
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.got.news_collector import (
    EXPECTED_ROLLING_SOURCES,
    collect_news_snapshot,
    compute_rolling_source_coverage,
)
from src.got.nodes.news_analysis import NewsAnalysisNode
from src.got.schemas import DataQuality


class TestNewsCollector(unittest.TestCase):
    def _collect(self, fetch_return, persist_return=(0, 0)):
        with patch.object(
            NewsAnalysisNode, "_fetch_news", new=AsyncMock(return_value=fetch_return),
        ), patch.object(
            NewsAnalysisNode, "_persist_raw_news", return_value=persist_return,
        ) as persist, patch.object(
            NewsAnalysisNode, "_call_llm",
            side_effect=AssertionError("采集路径禁止 LLM"),
        ):
            stats = asyncio.run(collect_news_snapshot())
        return stats, persist

    def test_snapshot_returns_persist_counts(self):
        raw = [{"title": "标题A", "source": "sina"}, {"title": "标题B", "source": "cls"}]
        pool = raw + [{"title": "热榜丙", "source": "微博", "platform": "weibo", "rank": 1}]
        quality = DataQuality(available_fields=["sina_feed"], missing_fields=["cls_telegraph"])
        stats, persist = self._collect((raw, pool, quality), persist_return=(1, 1))
        self.assertEqual(stats["raw"], 3)
        self.assertEqual(stats["persisted"], 1)
        self.assertEqual(stats["updated"], 1)
        self.assertEqual(stats["available_fields"], ["sina_feed"])
        self.assertEqual(stats["missing_fields"], ["cls_telegraph"])
        persist.assert_called_once_with(pool)

    def test_empty_fetch_returns_zero_counts(self):
        with self.assertLogs("src.got.news_collector", level="WARNING"):
            stats, persist = self._collect(([], [], DataQuality()))
        self.assertEqual(stats["raw"], 0)
        self.assertEqual(stats["persisted"], 0)
        self.assertEqual(stats["updated"], 0)
        self.assertEqual(stats["available_fields"], [])
        self.assertEqual(stats["missing_fields"], [])
        coverage = stats["source_coverage"]
        self.assertEqual(coverage["expected"], list(EXPECTED_ROLLING_SOURCES))
        self.assertEqual(coverage["missing"], list(EXPECTED_ROLLING_SOURCES))
        self.assertEqual(coverage["counts"], {s: 0 for s in EXPECTED_ROLLING_SOURCES})
        self.assertEqual(coverage["cls_count"], 0)
        self.assertTrue(coverage["cls_gap"])
        persist.assert_not_called()

    def test_snapshot_reports_source_coverage_and_warns_on_missing(self):
        raw = [
            {"title": "新浪1", "source": "sina", "source_type": "sina"},
            {"title": "财联社1", "source": "cls", "source_type": "cls"},
            {"title": "见闻1", "source": "华尔街见闻", "source_type": "wallstreetcn"},
        ]
        with self.assertLogs("src.got.news_collector", level="WARNING") as logs:
            stats, persist = self._collect((raw, raw, DataQuality()), persist_return=(3, 0))
        coverage = stats["source_coverage"]
        self.assertEqual(coverage["counts"]["sina"], 1)
        self.assertEqual(coverage["counts"]["cls"], 1)
        self.assertEqual(coverage["counts"]["wallstreetcn"], 1)
        self.assertEqual(coverage["missing"], ["eastmoney", "newsnow"])
        self.assertEqual(coverage["cls_count"], 1)
        self.assertTrue(coverage["cls_gap"])
        joined = "\n".join(logs.output)
        self.assertIn("eastmoney", joined)
        self.assertIn("财联社", joined)
        persist.assert_called_once_with(raw)

    def test_snapshot_coverage_full_wires_no_gap(self):
        raw = [
            {"title": "新浪1", "source": "sina", "source_type": "sina"},
            {"title": "财联社1", "source": "cls", "source_type": "cls"},
            {"title": "财联社2", "source": "cls", "source_type": "cls"},
            {"title": "财联社3", "source": "cls", "source_type": "cls"},
            {"title": "见闻1", "source": "wallstreetcn", "source_type": "wallstreetcn"},
            {"title": "东财1", "source": "某媒体", "source_type": "eastmoney"},
            {"title": "微博热榜", "source": "微博", "source_type": "newsnow"},
        ]
        stats, _ = self._collect((raw, raw, DataQuality()), persist_return=(len(raw), 0))
        coverage = stats["source_coverage"]
        self.assertEqual(
            coverage["counts"],
            {"sina": 1, "cls": 3, "wallstreetcn": 1, "eastmoney": 1, "newsnow": 1},
        )
        self.assertEqual(coverage["missing"], [])
        self.assertEqual(coverage["cls_count"], 3)
        self.assertFalse(coverage["cls_gap"])
        self.assertEqual(coverage["warnings"], [])

    def test_compute_rolling_source_coverage_ignores_malformed_items(self):
        coverage = compute_rolling_source_coverage([
            None, "bad", 123, {"source_type": 42}, {"source": "sina"},
        ])
        self.assertEqual(coverage["counts"]["sina"], 1)
        self.assertEqual(coverage["counts"]["cls"], 0)
        self.assertTrue(coverage["cls_gap"])

    def test_snapshot_skips_forum_hotlists_and_intelligence(self):
        """每小时跑的快照只采滚动新闻线；论坛/热榜/情报热榜禁采（反爬 + 非时效源）。"""
        calls = {}

        def fake_fetch_all(skip_sources=()):
            calls["skip"] = tuple(skip_sources)
            return [], [], {}

        with patch(
            "src.got.nodes.news_analysis.fetch_all_news_pool", side_effect=fake_fetch_all,
        ), patch.object(
            NewsAnalysisNode, "_fetch_intelligence",
            new=AsyncMock(side_effect=AssertionError("快照禁采 Intelligence 热榜")),
        ), patch.object(
            NewsAnalysisNode, "_persist_raw_news",
        ) as persist:
            stats = asyncio.run(collect_news_snapshot())

        self.assertEqual(calls["skip"], ("nga_forum", "ths_hot"))
        self.assertEqual(stats["raw"], 0)
        persist.assert_not_called()

    def test_fetch_failure_propagates(self):
        with patch.object(
            NewsAnalysisNode, "_fetch_news",
            new=AsyncMock(side_effect=RuntimeError("all sources down")),
        ):
            with self.assertRaises(RuntimeError):
                asyncio.run(collect_news_snapshot())


class TestHotListMetadata(unittest.TestCase):
    """P0-1：热榜元数据在采集层透传（platform / rank / heat），不改 source_type。"""

    def test_newsnow_items_carry_platform_and_rank(self):
        from src.got import news_feeds

        resp = MagicMock()
        resp.json.return_value = {
            "items": [
                {"title": "热榜甲", "url": "https://s.n/1"},
                {"title": "热榜乙", "url": "https://s.n/2"},
            ],
        }
        with patch.object(news_feeds.requests, "get", return_value=resp):
            items = news_feeds.fetch_newsnow_hot()

        self.assertEqual(len(items), len(news_feeds._NEWSNOW_PLATFORMS) * 2)
        self.assertTrue(all(it["source_type"] == "newsnow" for it in items))
        self.assertTrue(all(it["platform"] for it in items))
        self.assertEqual([it["rank"] for it in items[:2]], [1, 2], "响应数组顺序即榜单名次")
        self.assertEqual(items[0]["platform"], news_feeds._NEWSNOW_PLATFORMS[0][0])

    def test_ths_items_carry_platform_rank_heat(self):
        from src.got import news_feeds

        topics = [
            {"title": "话题一", "description": "描述", "heat": 900, "order": 2,
             "related_stocks": [], "jump_url": ""},
            {"title": "话题二", "description": "", "order": 0},
        ]
        with patch("src.services.ths_hot_list.fetch_hot_topics", return_value=topics):
            items = news_feeds.fetch_ths_hot_topics()

        self.assertEqual(items[0]["platform"], "ths")
        self.assertEqual(items[0]["rank"], 2)
        self.assertEqual(items[0]["heat"], 900)
        self.assertIsNone(items[1]["rank"], "order 缺失 → 名次未知存 None，不冒充第一名")


if __name__ == "__main__":
    unittest.main()
