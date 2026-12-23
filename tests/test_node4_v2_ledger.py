# -*- coding: utf-8 -*-
"""Node 4 v2.0 板块台账测试（临时 SQLite，无网络/LLM）。

覆盖：100% 挂载（含未挂载行）、多板扇出与 4 板封顶、跨日去重/mention 累加、
窗口修剪、发酵簇门禁、查询返回形状、批量拉取与总量统计。
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from src.got.node4 import ledger
from src.storage import DatabaseManager, Node4BoardLedgerRecord

BOARD_CODES = {
    "半导体": "881001",
    "白酒": "881002",
    "银行": "881003",
    "券商": "881004",
    "保险": "881005",
}


class _Entry:
    def __init__(self, code, name):
        self.code = code
        self.name = name
        self.aliases = ()
        self.board_type = "industry"


class _FakeVocab:
    """最小词汇表桩：by_code / by_name / resolve 与 BoardVocabulary 同形。"""

    def __init__(self):
        self.entries = [_Entry(code, name) for name, code in BOARD_CODES.items()]
        self.by_code = {entry.code: entry for entry in self.entries}
        self.by_name = {entry.name: entry for entry in self.entries}
        self.stock_to_boards = {}
        self.board_members = {}
        self.status = "ok"

    def resolve(self, ref):
        text = str(ref or "").strip()
        if text in self.by_code:
            return self.by_code[text]
        return self.by_name.get(text)

    def validate(self, code, name=""):
        return str(code or "") in self.by_code

    def prompt_lines(self):
        return []


class Node4LedgerTest(unittest.TestCase):

    def setUp(self):
        DatabaseManager.reset_instance()
        self._tmpdir = tempfile.TemporaryDirectory()
        db_path = os.path.join(self._tmpdir.name, "ledger.db")
        self.db = DatabaseManager(db_url=f"sqlite:///{db_path}")
        self.vocab = _FakeVocab()
        self.day = date(2026, 12, 8)

        self._patches = [
            patch.object(ledger, "classify_event_bucket", return_value="macro_policy"),
            patch.object(ledger, "detect_direction", return_value="positive"),
            patch.object(ledger, "_config_int", side_effect=self._config_int),
        ]
        for patcher in self._patches:
            patcher.start()

    def tearDown(self):
        for patcher in self._patches:
            patcher.stop()
        DatabaseManager.reset_instance()
        self._tmpdir.cleanup()

    # ── 测试辅助 ──

    def _config_int(self, name, default):
        """固定台账窗口/发酵门禁，隔离运行环境变量。"""
        overrides = {
            "GOT_NODE4_LEDGER_DAYS": 30,
            "GOT_NODE4_FERMENT_MIN_MENTIONS": 3,
        }
        return overrides.get(name, default)

    def _mount(self, items, as_of=None, event_kind=None):
        if event_kind:
            return ledger.mount_events(
                items, self.vocab, as_of or self.day, event_kind=event_kind
            )
        return ledger.mount_raw_news(items, self.vocab, as_of or self.day)

    def _db_rows(self):
        with self.db.get_session() as session:
            rows = (
                session.query(Node4BoardLedgerRecord)
                .order_by(Node4BoardLedgerRecord.id)
                .all()
            )
            return [
                {
                    "item_id": row.item_id,
                    "event_kind": row.event_kind,
                    "board_code": row.board_code,
                    "board_name": row.board_name,
                    "title": row.title,
                    "summary": row.summary,
                    "signal_bucket": row.signal_bucket,
                    "direction": row.direction,
                    "confidence": row.confidence,
                    "trigger_terms": row.trigger_terms,
                    "mention_count": row.mention_count,
                    "first_seen_date": row.first_seen_date,
                    "last_seen_date": row.last_seen_date,
                    "content_tag": row.content_tag,
                }
                for row in rows
            ]

    def _insert_row(
        self, item_id, title, board_code, day, *, content_tag=None,
        event_kind="raw_news", direction="positive",
    ):
        with self.db.get_session() as session:
            session.add(
                Node4BoardLedgerRecord(
                    item_id=item_id,
                    event_kind=event_kind,
                    board_code=board_code,
                    board_name="半导体" if board_code == "881001" else "白酒",
                    title=title,
                    signal_bucket="macro_policy",
                    direction=direction,
                    confidence=0.5,
                    mention_count=1,
                    first_seen_date=day,
                    last_seen_date=day,
                    content_tag=content_tag,
                )
            )
            session.commit()

    def _news(self, title, source="cls", **extra):
        """构造测试条目：按标题关键词注入显式 board_codes（模拟上游扫描归属）。"""
        item = {"title": title, "source": source, "summary": ""}
        has_explicit = any(
            key in extra
            for key in ("board_code", "board_codes", "board_name", "board_names")
        )
        if not has_explicit:
            codes = [
                code for keyword, code in BOARD_CODES.items()
                if keyword in (title or "") and code in self.vocab.by_code
            ]
            if codes:
                item["board_codes"] = codes
        item.update(extra)
        return item

    # ── item_id 与默认置信度 ──

    def test_item_id_schemes_and_confidence(self):
        raw = ledger.build_ledger_rows(
            [self._news("半导体设备订单爆发")], self.vocab, self.day
        )
        self.assertEqual(len(raw), 1)
        self.assertTrue(raw[0]["item_id"].startswith("news:cls:"))
        self.assertEqual(len(raw[0]["item_id"]), len("news:cls:") + 12)
        self.assertEqual(raw[0]["confidence"], 0.5)

        announce = ledger.build_ledger_rows(
            [{"art_code": "AN2026", "title": "年报预亏", "board_code": "881001"}],
            self.vocab,
            self.day,
            event_kind="announcement",
        )
        self.assertEqual(announce[0]["item_id"], "ann:AN2026")
        self.assertEqual(announce[0]["confidence"], 1.0)

        commodity = ledger.build_ledger_rows(
            [
                {
                    "code": "RB0",
                    "title": "螺纹钢主力异动",
                    "date": "2026-12-08",
                    "board_code": "881003",
                }
            ],
            self.vocab,
            self.day,
            event_kind="commodity",
        )
        self.assertEqual(commodity[0]["item_id"], "commodity:RB0:2026-12-08")
        self.assertEqual(commodity[0]["confidence"], 0.7)

    def test_announcement_art_code_from_evidence_ids(self):
        rows = ledger.build_ledger_rows(
            [
                {
                    "title": "股东减持计划",
                    "evidence_ids": ["ann:A1B2C3"],
                    "board_code": "881002",
                }
            ],
            self.vocab,
            self.day,
            event_kind="announcement",
        )
        self.assertEqual(rows[0]["item_id"], "ann:A1B2C3")

    # ── 100% 挂载 ──

    def test_mounting_includes_unmapped_row(self):
        stats = self._mount(
            [
                self._news("半导体设备订单爆发"),
                self._news("今日晴转多云，适合出行", source="sina"),
            ]
        )
        self.assertEqual(stats["rows"], 2)
        self.assertEqual(stats["inserted"], 2)
        self.assertEqual(stats["unmapped"], 1)

        rows = self._db_rows()
        self.assertEqual(len(rows), 2)
        unmapped = [row for row in rows if row["board_code"] == ""]
        self.assertEqual(len(unmapped), 1)
        self.assertEqual(unmapped[0]["board_name"], "unmapped")

    def test_multi_board_fanout_capped_at_four(self):
        stats = self._mount([self._news("半导体 白酒 银行 券商 保险 全线联动")])
        self.assertEqual(stats["inserted"], 4)
        self.assertEqual(stats["unmapped"], 0)
        codes = {row["board_code"] for row in self._db_rows()}
        self.assertEqual(codes, {"881001", "881002", "881003", "881004"})

    # ── 原始新闻噪声过滤 ──

    def test_raw_news_noise_filtered_normal_news_still_mounts(self):
        stats = self._mount(
            [
                self._news("珍珠奶茶的珍珠是塑料做的？谣言", source="今日头条"),
                self._news("半导体 网传扩产受阻", source="sina"),
                self._news("半导体 重大消息？", source="今日头条"),
                self._news("半导体 突发新闻", source="抖音"),
                self._news("半导体 突发新闻二", source="快手"),
                self._news("半导体 突发新闻三", source="小红书"),
                self._news("半导体 突发新闻四", source="B站热搜"),
                self._news("半导体 突发新闻五", source="百度热搜"),
                self._news("半导体 订单爆发", source="sina"),
                self._news("半导体 龙头业绩向好", source="今日头条"),
                self._news("今日晴转多云，适合出行", source="sina"),
            ]
        )
        self.assertEqual(stats["rows"], 3)
        self.assertEqual(stats["inserted"], 3)
        self.assertEqual(stats["unmapped"], 1)

        titles = {row["title"] for row in self._db_rows()}
        self.assertEqual(
            titles,
            {"半导体 订单爆发", "半导体 龙头业绩向好", "今日晴转多云，适合出行"},
        )

    def test_raw_news_noise_filter_skips_non_raw_kinds(self):
        rows = ledger.build_ledger_rows(
            [
                {
                    "event_id": "evt-noise",
                    "title": "网传半导体扩产？",
                    "source": "抖音",
                    "board_code": "881001",
                }
            ],
            self.vocab,
            self.day,
            event_kind="bucket_event",
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["item_id"], "evt:evt-noise")

    # ── 宏观综述 / 程序性问询回执软打标 ──

    def test_macro_digest_titles_mounted_with_tag_and_excluded_from_clusters(self):
        day1 = self.day - timedelta(days=1)
        day2 = self.day
        self._mount(
            [
                self._news("投资避雷针：半导体资金动向"),
                self._news("午评：半导体板块异动", source="sina"),
                self._news("半导体 订单爆发"),
            ],
            as_of=day1,
        )
        self._mount([self._news("14点快评：半导体拉升")], as_of=day2)

        rows = self._db_rows()
        self.assertEqual(len(rows), 4)
        tags = {row["title"]: row["content_tag"] for row in rows}
        self.assertEqual(tags["投资避雷针：半导体资金动向"], "macro_digest")
        self.assertEqual(tags["午评：半导体板块异动"], "macro_digest")
        self.assertEqual(tags["14点快评：半导体拉升"], "macro_digest")
        self.assertIsNone(tags["半导体 订单爆发"])

        # 归档事实保留，查询项带 content_tag 供消费侧识别。
        queried = ledger.query_board_ledger("881001", 14, day2)
        self.assertEqual(queried["count"], 4)
        self.assertEqual(
            {item["title"]: item["content_tag"] for item in queried["items"]},
            tags,
        )

        # 3 条 digest 跨 2 天本可成簇；过滤后仅剩 1 条正常事件 → 无簇。
        clusters = ledger.fermenting_clusters(
            day2, lookback_days=14, min_mentions=3
        )
        self.assertEqual(clusters, [])

    def test_legacy_untagged_macro_digest_titles_excluded_from_clusters(self):
        day1 = self.day - timedelta(days=1)
        day2 = self.day
        for idx, title in enumerate(
            ["投资避雷针：白酒资金流向", "午评：白酒板块异动", "14点快评：白酒拉升"]
        ):
            self._insert_row(
                f"legacy-noise-{idx}",
                title,
                "881002",
                day1 if idx < 2 else day2,
                content_tag=None,
            )
        for idx, title in enumerate(["银行 订单增长一", "银行 订单增长二", "银行 订单增长三"]):
            self._insert_row(
                f"legacy-normal-{idx}",
                title,
                "881003",
                day1 if idx < 2 else day2,
                content_tag=None,
            )

        clusters = ledger.fermenting_clusters(
            day2, lookback_days=14, min_mentions=3
        )
        self.assertEqual([item["board_code"] for item in clusters], ["881003"])
        self.assertEqual(clusters[0]["mentions"], 3)
        self.assertEqual(clusters[0]["ferment_days"], 2)

    def test_procedural_inquiry_reply_tagged_and_excluded_from_clusters(self):
        day1 = self.day - timedelta(days=1)
        day2 = self.day
        self._mount(
            [
                self._news("半导体 问询函回复公告"),
                self._news("半导体 问询函核查意见", source="sina"),
                self._news("半导体 收到问询函"),
            ],
            as_of=day1,
        )
        self._mount([self._news("半导体 问询函评估报告")], as_of=day2)

        rows = self._db_rows()
        self.assertEqual(len(rows), 4)
        tags = {row["title"]: row["content_tag"] for row in rows}
        self.assertEqual(tags["半导体 问询函回复公告"], "macro_digest")
        self.assertEqual(tags["半导体 问询函核查意见"], "macro_digest")
        self.assertEqual(tags["半导体 问询函评估报告"], "macro_digest")
        self.assertIsNone(tags["半导体 收到问询函"])

        clusters = ledger.fermenting_clusters(
            day2, lookback_days=14, min_mentions=3
        )
        self.assertEqual(clusters, [])

    # ── 去重与 mention 累加 ──

    def test_dedupe_and_mention_increment_across_days(self):
        item = self._news("储能招标放量")
        day1 = self.day - timedelta(days=1)

        first = self._mount([item], as_of=day1)
        self.assertEqual(first["inserted"], 1)
        self.assertEqual(first["updated"], 0)

        second = self._mount([item], as_of=self.day)
        self.assertEqual(second["inserted"], 0)
        self.assertEqual(second["updated"], 1)

        third = self._mount([item], as_of=self.day)
        self.assertEqual(third["updated"], 1)

        rows = self._db_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["mention_count"], 2)
        self.assertEqual(rows[0]["first_seen_date"], day1)
        self.assertEqual(rows[0]["last_seen_date"], self.day)

    def test_prune_drops_rows_older_than_ledger_days(self):
        old_day = self.day - timedelta(days=40)
        self._mount([self._news("旧闻一条", source="sina")], as_of=old_day)
        self.assertEqual(len(self._db_rows()), 1)

        stats = self._mount([self._news("新闻一条", source="sina")], as_of=self.day)
        self.assertEqual(stats["pruned"], 1)

        rows = self._db_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "新闻一条")

    # ── 发酵簇 ──

    def test_fermenting_cluster_requires_three_items_and_two_days(self):
        day1 = self.day - timedelta(days=1)
        day2 = self.day

        # 881001：3 个不同条目，跨 2 天 → 发酵簇
        self._mount(
            [
                self._news("半导体 扩产一"),
                self._news("半导体 扩产二", source="sina"),
            ],
            as_of=day1,
        )
        self._mount(
            [
                self._news("半导体 扩产三"),
                self._news("半导体 扩产一"),
            ],
            as_of=day2,
        )
        # 881002：2 个不同条目，跨 2 天 → 未达门禁
        self._mount([self._news("白酒 动销一")], as_of=day1)
        self._mount([self._news("白酒 动销二")], as_of=day2)

        cluster = ledger.query_board_ledger("881001", 14, day2)
        self.assertTrue(cluster["fermenting_cluster"])
        self.assertEqual(cluster["ferment_days"], 2)

        quiet = ledger.query_board_ledger("881002", 14, day2)
        self.assertFalse(quiet["fermenting_cluster"])
        self.assertEqual(quiet["ferment_days"], 2)

        clusters = ledger.fermenting_clusters(day2, lookback_days=14, min_mentions=3)
        self.assertEqual([item["board_code"] for item in clusters], ["881001"])
        top = clusters[0]
        self.assertEqual(top["mentions"], 3)
        self.assertEqual(top["ferment_days"], 2)
        self.assertEqual(len(top["titles"]), 3)
        self.assertEqual(top["first_seen"], day1.isoformat())
        self.assertEqual(top["last_seen"], day2.isoformat())
        self.assertEqual(top["direction"], "positive")
        self.assertEqual(top["direction_counts"], {"positive": 3})
        self.assertAlmostEqual(top["positive_ratio"], 1.0)

    def test_fermenting_cluster_tie_direction_resolves_neutral(self):
        day1 = self.day - timedelta(days=1)
        day2 = self.day
        self._mount(
            [
                self._news("半导体 扩产一", direction="positive"),
                self._news("半导体 扩产二", direction="negative"),
            ],
            as_of=day1,
        )
        self._mount(
            [
                self._news("半导体 扩产三", direction="positive"),
                self._news("半导体 扩产四", direction="negative"),
            ],
            as_of=day2,
        )

        clusters = ledger.fermenting_clusters(day2, lookback_days=14, min_mentions=3)
        self.assertEqual(len(clusters), 1)
        top = clusters[0]
        self.assertEqual(top["board_code"], "881001")
        self.assertEqual(top["direction"], "neutral")
        self.assertEqual(top["direction_counts"], {"positive": 2, "negative": 2})
        self.assertAlmostEqual(top["positive_ratio"], 0.5)

    def test_fermenting_cluster_excludes_broad_market_titles(self):
        day1 = self.day - timedelta(days=1)
        day2 = self.day
        self._mount(
            [
                self._news("午评：半导体 拉升"),
                self._news("盘前大涨：半导体 走强"),
            ],
            as_of=day1,
        )
        self._mount([self._news("收评：半导体 回落")], as_of=day2)

        clusters = ledger.fermenting_clusters(day2, lookback_days=14, min_mentions=3)
        self.assertEqual(clusters, [])

    def test_fermenting_cluster_density_raises_threshold(self):
        day1 = self.day - timedelta(days=1)
        day2 = self.day
        self._mount(
            [
                self._news("半导体 扩产一"),
                self._news("半导体 扩产二"),
            ],
            as_of=day1,
        )
        self._mount(
            [
                self._news("半导体 扩产三"),
                self._news("白酒 动销一"),
                self._news("白酒 动销二"),
                self._news("白酒 动销三"),
                self._news("白酒 动销四"),
                self._news("白酒 动销五"),
            ],
            as_of=day2,
        )

        baseline = ledger.fermenting_clusters(
            day2, lookback_days=14, min_mentions=3
        )
        self.assertEqual([item["board_code"] for item in baseline], ["881001"])

        with patch.object(ledger, "CLUSTER_DENSITY_DIVISOR", 2):
            clusters = ledger.fermenting_clusters(
                day2, lookback_days=14, min_mentions=3
            )
        self.assertEqual(clusters, [])
        self.assertEqual(ledger.CLUSTER_DENSITY_DIVISOR, 500)

    # ── 查询形状 ──

    def test_query_excludes_negated_announcement_rows_but_keeps_followup_plan(self):
        day1 = self.day - timedelta(days=1)
        day2 = self.day
        exempted_title = (
            "开普检测:关于公司部分大股东、董事减持计划期限届满未减持公司股份的公告"
        )
        followup_title = "关于股东减持计划期限届满未减持及后续拟减持的公告"
        self._insert_row(
            "ann:4939",
            exempted_title,
            "880520",
            day1,
            event_kind="announcement",
            direction="negative",
        )
        self._insert_row(
            "ann:keep",
            followup_title,
            "880520",
            day2,
            event_kind="announcement",
            direction="negative",
        )
        self._insert_row(
            "ann:bad1",
            "关于控股股东取消减持计划的公告",
            "880520",
            day1,
            event_kind="announcement",
            direction="negative",
        )
        self._insert_row(
            "ann:bad2",
            "关于股东提前终止减持计划的公告",
            "880520",
            day2,
            event_kind="announcement",
            direction="negative",
        )

        queried = ledger.query_board_ledger("880520", 14, day2)
        self.assertEqual(
            [item["title"] for item in queried["items"]], [followup_title],
        )
        self.assertEqual(queried["count"], 1)
        self.assertFalse(queried["fermenting_cluster"])

        pulled = ledger.pull_ledger_for_boards(["880520"], day2, lookback_days=14)
        self.assertEqual(
            [item["title"] for item in pulled["880520"]["items"]],
            [followup_title],
        )
        self.assertEqual(
            ledger.fermenting_clusters(day2, lookback_days=14, min_mentions=3),
            [],
        )
        self.assertEqual(ledger.ledger_total_items(day2, days=30), 1)

    def test_query_result_shape(self):
        self._mount(
            [
                self._news(
                    "半导体 订单饱满",
                    url="https://example.com/n1",
                    time="2026-12-08 09:30",
                )
            ]
        )
        result = ledger.query_board_ledger("881001", 14, self.day)

        for key in (
            "board_code",
            "lookback_days",
            "items",
            "count",
            "fermenting_cluster",
            "ferment_days",
            "first_seen",
            "last_seen",
        ):
            self.assertIn(key, result)
        self.assertEqual(result["board_code"], "881001")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["first_seen"], self.day.isoformat())
        self.assertEqual(result["last_seen"], self.day.isoformat())

        item = result["items"][0]
        for key in (
            "item_id",
            "event_kind",
            "title",
            "summary",
            "source",
            "url",
            "published_at",
            "stock_code",
            "signal_bucket",
            "direction",
            "confidence",
            "trigger_terms",
            "mention_count",
            "first_seen",
            "last_seen",
        ):
            self.assertIn(key, item)
        self.assertEqual(item["trigger_terms"], ["半导体"])
        self.assertIsInstance(item["trigger_terms"], list)
        self.assertEqual(item["url"], "https://example.com/n1")
        self.assertEqual(item["mention_count"], 1)

    # ── 批量拉取 / 总量 ──

    def test_pull_ledger_for_boards(self):
        self._mount([self._news("半导体 白酒 齐涨")])

        result = ledger.pull_ledger_for_boards(
            ["881001", "881002", "999999"], self.day
        )
        self.assertEqual(set(result), {"881001", "881002", "999999"})
        self.assertEqual(result["881001"]["count"], 1)
        self.assertEqual(result["881002"]["count"], 1)
        self.assertEqual(result["999999"]["count"], 0)
        self.assertEqual(result["999999"]["items"], [])

    def test_ledger_total_items_counts_distinct_events(self):
        self._mount(
            [
                self._news("半导体 新闻"),
                self._news("今日天气晴朗", source="sina"),
            ]
        )
        self.assertEqual(ledger.ledger_total_items(self.day, days=30), 2)
        # 同日重跑不增加 distinct item 数
        self._mount([self._news("半导体 新闻")])
        self.assertEqual(ledger.ledger_total_items(self.day, days=30), 2)

    def test_text_mentions_without_explicit_board_stay_unmapped(self):
        """规则词表映射已废除：标题含板块名但无显式 board 字段时落 unmapped 行。"""
        stats = self._mount(
            [{"title": "半导体 订单爆发", "source": "cls", "summary": ""}]
        )
        self.assertEqual(stats["rows"], 1)
        self.assertEqual(stats["unmapped"], 1)
        rows = self._db_rows()
        self.assertEqual(rows[0]["board_code"], "")
        self.assertEqual(rows[0]["board_name"], "unmapped")

    def test_explicit_board_name_and_codes_resolve_via_vocab(self):
        rows = ledger.build_ledger_rows(
            [
                {
                    "title": "显式板块名称",
                    "source": "cls",
                    "board_names": ["半导体", "白酒"],
                },
                {
                    "title": "显式板块代码",
                    "source": "sina",
                    "board_codes": {"881003": "银行"},
                },
            ],
            self.vocab,
            self.day,
        )
        name_codes = {
            row["board_code"] for row in rows if row["title"] == "显式板块名称"
        }
        self.assertEqual(name_codes, {"881001", "881002"})
        code_rows = [row for row in rows if row["title"] == "显式板块代码"]
        self.assertEqual([row["board_code"] for row in code_rows], ["881003"])

    # ── mount_events 显式板块 ──

    def test_mount_events_fans_out_explicit_boards(self):
        stats = self._mount(
            [
                {
                    "event_id": "evt-1",
                    "title": "政策发布",
                    "summary": "供给侧收紧",
                    "board_codes": ["881001", "881002"],
                    "signal_bucket": "supply_shock",
                    "direction": "negative",
                }
            ],
            event_kind="bucket_event",
        )
        self.assertEqual(stats["inserted"], 2)

        rows = self._db_rows()
        self.assertEqual({row["board_code"] for row in rows}, {"881001", "881002"})
        for row in rows:
            self.assertEqual(row["item_id"], "evt:evt-1")
            self.assertEqual(row["event_kind"], "bucket_event")
            self.assertEqual(row["signal_bucket"], "supply_shock")
            self.assertEqual(row["direction"], "negative")

    # ── v3.0 元数据字段 ──

    def test_v3_fields_roundtrip_and_sources_seen_json(self):
        self._mount(
            [
                self._news(
                    "半导体 先进封装产能扩张",
                    cluster_id="c-001",
                    is_macro_only=True,
                    sources_seen=["sina", "cls", "cls"],
                    relevance_tier="high",
                    magnitude_tier="major",
                    is_scheduled=True,
                    is_quantified=True,
                    horizon_type="mid",
                    is_trend_innovation=True,
                    physical_chain="AI芯片→先进封装",
                )
            ]
        )
        with self.db.get_session() as session:
            row = session.query(Node4BoardLedgerRecord).one()
            self.assertEqual(row.sources_seen, json.dumps(["cls", "sina"]))
            self.assertEqual(json.loads(row.sources_seen), ["cls", "sina"])
            self.assertTrue(row.is_macro_only)
            self.assertTrue(row.is_scheduled)
            self.assertTrue(row.is_quantified)
            self.assertTrue(row.is_trend_innovation)

        item = ledger.query_board_ledger("881001", 14, self.day)["items"][0]
        self.assertEqual(item["board_code"], "881001")
        self.assertEqual(item["board_name"], "半导体")
        self.assertEqual(item["cluster_id"], "c-001")
        self.assertTrue(item["is_macro_only"])
        self.assertEqual(item["sources_seen"], ["cls", "sina"])
        self.assertTrue(item["is_scheduled"])
        self.assertTrue(item["is_quantified"])
        self.assertTrue(item["is_trend_innovation"])
        self.assertEqual(item["relevance_tier"], "high")
        self.assertEqual(item["magnitude_tier"], "major")
        self.assertEqual(item["horizon_type"], "mid")
        self.assertEqual(item["physical_chain"], "AI芯片→先进封装")

    def test_v3_fields_safe_defaults_when_absent(self):
        self._mount([self._news("半导体 普通新闻")])

        with self.db.get_session() as session:
            row = session.query(Node4BoardLedgerRecord).one()
            self.assertEqual(row.sources_seen, "[]")
            self.assertFalse(row.is_macro_only)

        item = ledger.query_board_ledger("881001", 14, self.day)["items"][0]
        self.assertIsNone(item["cluster_id"])
        self.assertFalse(item["is_macro_only"])
        self.assertEqual(item["sources_seen"], [])
        self.assertIsNone(item["relevance_tier"])
        self.assertIsNone(item["magnitude_tier"])
        self.assertFalse(item["is_scheduled"])
        self.assertFalse(item["is_quantified"])
        self.assertIsNone(item["horizon_type"])
        self.assertFalse(item["is_trend_innovation"])
        self.assertIsNone(item["physical_chain"])

    def test_v3_cluster_id_prefers_cluster_id_and_accepts_event_cluster_id(self):
        rows = ledger.build_ledger_rows(
            [
                self._news("半导体 事件甲", event_cluster_id="c-evt"),
                self._news(
                    "半导体 事件乙",
                    cluster_id="c-main",
                    event_cluster_id="c-evt",
                ),
            ],
            self.vocab,
            self.day,
        )
        by_title = {row["title"]: row for row in rows}
        self.assertEqual(by_title["半导体 事件甲"]["cluster_id"], "c-evt")
        self.assertEqual(by_title["半导体 事件乙"]["cluster_id"], "c-main")

    def test_v3_update_propagates_fields_and_preserves_cluster_id_when_empty(self):
        day1 = self.day - timedelta(days=1)
        day2 = self.day
        day3 = self.day + timedelta(days=1)
        self._mount(
            [
                self._news(
                    "半导体 封装涨价",
                    cluster_id="c-keep",
                    sources_seen=["cls"],
                    is_macro_only=False,
                    relevance_tier="low",
                )
            ],
            as_of=day1,
        )
        self._mount(
            [
                self._news(
                    "半导体 封装涨价",
                    sources_seen={"sina", "cls"},
                    is_macro_only=True,
                    is_quantified=True,
                    relevance_tier="high",
                    magnitude_tier="major",
                    is_scheduled=True,
                    horizon_type="short",
                    is_trend_innovation=True,
                    physical_chain="基板→封装",
                )
            ],
            as_of=day2,
        )

        item = ledger.query_board_ledger("881001", 14, day2)["items"][0]
        self.assertEqual(item["cluster_id"], "c-keep")
        self.assertEqual(item["sources_seen"], ["cls", "sina"])
        self.assertTrue(item["is_macro_only"])
        self.assertTrue(item["is_scheduled"])
        self.assertTrue(item["is_quantified"])
        self.assertTrue(item["is_trend_innovation"])
        self.assertEqual(item["relevance_tier"], "high")
        self.assertEqual(item["magnitude_tier"], "major")
        self.assertEqual(item["horizon_type"], "short")
        self.assertEqual(item["physical_chain"], "基板→封装")
        self.assertEqual(item["mention_count"], 2)

        self._mount(
            [self._news("半导体 封装涨价", cluster_id="c-new", sources_seen=["cs"])],
            as_of=day3,
        )
        item = ledger.query_board_ledger("881001", 14, day3)["items"][0]
        self.assertEqual(item["cluster_id"], "c-new")
        self.assertEqual(item["sources_seen"], ["cs"])
        self.assertFalse(item["is_macro_only"])
        self.assertEqual(item["mention_count"], 3)

    def test_v3_row_model_mapping_roundtrip(self):
        rows = ledger.build_ledger_rows(
            [
                self._news(
                    "半导体 映射回环",
                    cluster_id="c-map",
                    is_macro_only=True,
                    sources_seen=("sina", "cls"),
                    relevance_tier="mid",
                    magnitude_tier="minor",
                    is_scheduled=True,
                    is_quantified=False,
                    horizon_type="long",
                    is_trend_innovation=True,
                    physical_chain="上游→下游",
                )
            ],
            self.vocab,
            self.day,
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            row["sources_seen"], json.dumps(["cls", "sina"], ensure_ascii=False)
        )

        record = Node4BoardLedgerRecord(**ledger._model_kwargs(row))
        restored = ledger._row_to_item(record)
        self.assertIsNotNone(restored)
        for key in (
            "cluster_id",
            "is_macro_only",
            "relevance_tier",
            "magnitude_tier",
            "is_scheduled",
            "is_quantified",
            "horizon_type",
            "is_trend_innovation",
            "physical_chain",
            "board_code",
            "board_name",
        ):
            self.assertEqual(restored[key], row[key], key)
        self.assertEqual(restored["sources_seen"], ["cls", "sina"])


if __name__ == "__main__":
    unittest.main()
