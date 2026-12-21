# -*- coding: utf-8 -*-
"""Node 4 v2.0 四桶抽取单测。

覆盖：四桶规则定性 / 方向判定 / 板块提及、分桶配额、314 白名单接地、
evidence_ids 闭包、多板展开、事件证据回连、截断修复与 fail-open。
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.got.node4.buckets import (
    BUCKET_META,
    BucketLLMError,
    _looks_truncated,
    extract_buckets,
    merge_bucket_events,
    route_news_to_buckets,
)
from src.got.node4.lexicon import (
    ANNOUNCEMENT_EVENT_TYPES,
    BUCKET_KEYS,
    COMMODITY_BOARD_KEYWORDS,
    classify_event_bucket,
    detect_direction,
    extract_board_mentions,
)
from src.got.node4.llm_json import extract_json, repair_truncated_json
from src.got.node4.vocabulary import load_board_vocabulary

AS_OF = "2026-12-08"


def _expected_event_id(title: str, board_code: str) -> str:
    digest = hashlib.sha1(f"{AS_OF}|{title}|{board_code}".encode("utf-8")).hexdigest()[:12]
    return f"ev:{digest}"


class LexiconTest(unittest.TestCase):
    def test_bucket_classification(self) -> None:
        self.assertEqual(classify_event_bucket("央行宣布降准0.5个百分点"), "macro_policy")
        self.assertEqual(classify_event_bucket("内蒙古煤矿停产整顿"), "supply_shock")
        self.assertEqual(classify_event_bucket("公司中标10亿元储能项目"), "earnings_breakthrough")
        self.assertEqual(classify_event_bucket("大股东拟减持不超3%股份"), "negative_risk")
        self.assertEqual(
            classify_event_bucket("某行业发布指导意见", event_type="policy"), "macro_policy"
        )
        self.assertIn(
            classify_event_bucket("公司发布日常经营公告"), BUCKET_KEYS
        )

    def test_direction_detection(self) -> None:
        self.assertEqual(detect_direction("公司业绩预增，股价大涨"), "positive")
        self.assertEqual(detect_direction("业绩预亏，股价大跌"), "negative")
        self.assertEqual(detect_direction("公司发布日常公告"), "neutral")
        self.assertEqual(detect_direction(""), "neutral")

    def test_controlled_lexicons(self) -> None:
        self.assertEqual(set(BUCKET_KEYS), set(BUCKET_META))
        self.assertIn("major_reduction", ANNOUNCEMENT_EVENT_TYPES)
        self.assertTrue(all(isinstance(value, tuple) for value in ANNOUNCEMENT_EVENT_TYPES.values()))
        self.assertIn("原油", COMMODITY_BOARD_KEYWORDS)


class BoardMentionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.vocab = load_board_vocabulary(as_of=AS_OF)

    def test_mentions_follow_text_order_and_cap(self) -> None:
        first = self.vocab.entries[1]
        second = self.vocab.entries[2]
        text = f"{second.name}板块走强，带动{first.name}同步上行"
        mentions = extract_board_mentions(text, self.vocab)
        self.assertEqual(mentions[0][0], second.code)
        self.assertEqual(mentions[1][0], first.code)
        self.assertEqual(
            len(extract_board_mentions(f"{first.name}{second.name}", self.vocab, max_boards=1)), 1
        )

    def test_alias_mention_resolves_to_canonical_board(self) -> None:
        aliased = next(entry for entry in self.vocab.entries if entry.aliases)
        mentions = extract_board_mentions(f"{aliased.aliases[0]}午后拉升", self.vocab)
        self.assertEqual(mentions, [(aliased.code, aliased.name)])

    def test_empty_text_returns_empty(self) -> None:
        self.assertEqual(extract_board_mentions("", self.vocab), [])


class RouteAndExtractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.vocab = load_board_vocabulary(as_of=AS_OF)
        cls.board_a = cls.vocab.entries[0]
        cls.board_b = cls.vocab.entries[1]

    def _items(self) -> list[dict]:
        return [
            {
                "id": "news:1",
                "title": "公司中标10亿元储能项目",
                "source": "cls",
                "url": "https://example.com/1",
                "published_date": "2026-12-08",
                "affected_stocks": ["600000"],
                "stock_code": "600001",
            },
            {
                "id": "news:2",
                "title": "央行宣布降准0.5个百分点",
                "source": "sina",
                "url": "https://example.com/2",
                "published_date": "2026-12-08",
            },
            {"id": "news:3", "title": "内蒙古煤矿停产整顿", "source": "cls"},
            {"id": "news:4", "title": "大股东拟减持不超3%股份", "source": "cls"},
            {"title": "无 ID 的普通产业公告", "source": "eastmoney"},
        ]

    def test_route_respects_per_bucket_cap(self) -> None:
        routed = route_news_to_buckets(self._items(), cap=1)
        self.assertEqual(set(routed), set(BUCKET_KEYS))
        for bucket, items in routed.items():
            self.assertLessEqual(len(items), 1, bucket)
        self.assertEqual(len(routed["earnings_breakthrough"]), 1)

    def test_extract_normalizes_and_attaches_evidence(self) -> None:
        calls: list[str] = []

        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            calls.append(task_id)
            self.assertIn("880", prompt)
            if task_id.endswith("earnings_breakthrough"):
                return json.dumps({
                    "events": [
                        {
                            "title": "公司中标10亿元储能项目",
                            "summary": "储能订单落地",
                            "board_code": self.board_a.code,
                            "direction": "positive",
                            "confidence": 0.86,
                            "propagation_path": "订单→储能装机→产业链景气" * 5,
                            "evidence_ids": ["news:1"],
                        }
                    ]
                })
            if task_id.endswith("macro_policy"):
                return json.dumps({
                    "events": [
                        {
                            "title": "央行宣布降准0.5个百分点",
                            "direction": "positive",
                            "confidence": 0.9,
                            "evidence_ids": ["news:2"],
                        }
                    ]
                })
            return json.dumps({"events": []})

        results = extract_buckets(self._items(), self.vocab, llm, as_of=AS_OF)
        self.assertEqual([result.bucket for result in results], list(BUCKET_KEYS))
        self.assertEqual(
            set(calls),
            {"node4.bucket.macro_policy", "node4.bucket.supply_shock",
             "node4.bucket.earnings_breakthrough", "node4.bucket.negative_risk"},
        )

        board_events, macro_events, normalized = merge_bucket_events(results)
        self.assertEqual(len(normalized), 2)
        self.assertEqual(len(macro_events), 1)
        self.assertIsNone(macro_events[0].get("board_code"))

        events = board_events[self.board_a.code]
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["board_name"], self.board_a.name)
        self.assertEqual(event["event_bucket"], "earnings_breakthrough")
        self.assertEqual(event["source_type"], "cls")
        self.assertEqual(event["source_url"], "https://example.com/1")
        self.assertEqual(event["published_at"], "2026-12-08")
        self.assertEqual(event["affected_stocks"], ["600000", "600001"])
        self.assertLessEqual(len(event["propagation_path"]), 30)
        self.assertEqual(event["event_id"], _expected_event_id(event["title"], self.board_a.code))

        meta = {result.bucket: result.stats for result in results}
        self.assertTrue(meta["earnings_breakthrough"]["parse_ok"])
        self.assertEqual(meta["earnings_breakthrough"]["output_items"], 1)
        self.assertFalse(meta["earnings_breakthrough"]["truncated"])

    def test_negative_bucket_normalizes_impact_scope(self) -> None:
        prompts: list[str] = []

        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            if task_id.endswith("negative_risk"):
                prompts.append(prompt)
                return json.dumps({
                    "events": [
                        {
                            "title": "行业政策收紧",
                            "board_code": self.board_a.code,
                            "direction": "negative",
                            "confidence": 0.8,
                            "impact_scope": "sector",
                            "evidence_ids": ["news:4"],
                        },
                        {
                            "title": "个股减持",
                            "board_code": self.board_a.code,
                            "direction": "negative",
                            "confidence": 0.8,
                            "impact_scope": "industry",
                            "evidence_ids": ["news:4"],
                        },
                        {
                            "title": "缺省范围",
                            "board_code": self.board_a.code,
                            "direction": "negative",
                            "confidence": 0.8,
                            "evidence_ids": ["news:4"],
                        },
                    ]
                })
            return json.dumps({"events": []})

        results = extract_buckets(self._items(), self.vocab, llm, as_of=AS_OF)
        negative = next(r for r in results if r.bucket == "negative_risk")
        scopes = {event["title"]: event["impact_scope"] for event in negative.events}
        self.assertEqual(scopes["行业政策收紧"], "sector")
        self.assertEqual(scopes["个股减持"], "company")
        self.assertEqual(scopes["缺省范围"], "company")
        self.assertTrue(prompts)
        self.assertIn("impact_scope", prompts[0])

    def test_negative_bucket_uses_compact_schema_quota_and_budget(self) -> None:
        seen: dict[str, tuple[str, int]] = {}

        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            seen[task_id] = (prompt, max_tokens)
            if task_id.endswith("negative_risk"):
                events = []
                for title, confidence in (
                    ("利空A", 0.72),
                    ("利空B", 0.95),
                    ("利空C", 0.80),
                    ("利空D", 0.60),
                ):
                    events.append({
                        "title": title,
                        "summary": f"{title}摘要",
                        "board_code": self.board_a.code,
                        "direction": "negative",
                        "confidence": confidence,
                        "evidence_ids": ["news:4"],
                    })
                return json.dumps({"events": events})
            return json.dumps({"events": []})

        results = extract_buckets(
            self._items(),
            self.vocab,
            llm,
            max_tokens=1600,
            negative_max_tokens=2400,
            negative_quota=2,
            as_of=AS_OF,
        )
        negative_prompt, negative_max_tokens = seen["node4.bucket.negative_risk"]
        self.assertEqual(negative_max_tokens, 2400)
        self.assertEqual(seen["node4.bucket.macro_policy"][1], 1600)
        self.assertIn("最多输出 2 条置信度最高的实质性利空事件", negative_prompt)
        self.assertIn("不要凑数", negative_prompt)
        for key in ("stock_code", "stock_name", "impact_scope", "evidence_ids"):
            self.assertIn(key, negative_prompt)
        self.assertNotIn("novelty", negative_prompt)
        self.assertNotIn("propagation_path", negative_prompt)

        negative = next(r for r in results if r.bucket == "negative_risk")
        self.assertEqual(
            [event["title"] for event in negative.events], ["利空B", "利空C"]
        )
        self.assertEqual(negative.stats["output_items"], 2)
        self.assertEqual(negative.stats["quota_trimmed"], 2)

    def test_negative_bucket_llm_error_records_truncation(self) -> None:
        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            if task_id.endswith("negative_risk"):
                raise BucketLLMError(
                    "finish_reason=length (truncated; no retry)",
                    truncated=True,
                    finish_reason="length",
                )
            return json.dumps({"events": []})

        results = extract_buckets(
            self._items(), self.vocab, llm, as_of=AS_OF,
            negative_max_tokens=2400, negative_quota=8,
        )
        stats = next(r.stats for r in results if r.bucket == "negative_risk")
        self.assertIn("finish_reason=length", stats["llm_error"])
        self.assertTrue(stats["truncated"])
        self.assertEqual(stats["finish_reason"], "length")
        self.assertFalse(stats["parse_ok"])

    def test_multi_board_event_expands_per_board(self) -> None:
        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            if task_id.endswith("earnings_breakthrough"):
                return json.dumps({
                    "events": [
                        {
                            "title": "产业政策推动两个板块",
                            "board_codes": [self.board_a.code, self.board_b.code],
                            "direction": "positive",
                            "evidence_ids": ["news:1"],
                        }
                    ]
                })
            return json.dumps({"events": []})

        items = [{
            "id": "news:1",
            "title": "公司中标10亿元储能项目",
            "source": "cls",
        }]
        results = extract_buckets(items, self.vocab, llm, as_of=AS_OF)
        board_events, _, normalized = merge_bucket_events(results)
        self.assertEqual(len(normalized), 2)
        self.assertEqual(set(board_events), {self.board_a.code, self.board_b.code})
        for code in (self.board_a.code, self.board_b.code):
            event = board_events[code][0]
            self.assertEqual(event["board_code"], code)
            self.assertNotIn("board_codes", event)
            self.assertEqual(event["event_id"], _expected_event_id(event["title"], code))

    def test_hallucinated_board_is_dropped(self) -> None:
        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            if task_id.endswith("earnings_breakthrough"):
                return json.dumps({
                    "events": [
                        {
                            "title": "公司中标10亿元储能项目",
                            "board_code": "999999",
                            "board_name": "不存在板块",
                            "direction": "positive",
                            "evidence_ids": ["news:1"],
                        }
                    ]
                })
            return json.dumps({"events": []})

        items = [{"id": "news:1", "title": "公司中标10亿元储能项目", "source": "cls"}]
        results = extract_buckets(items, self.vocab, llm, as_of=AS_OF)
        stats = next(r.stats for r in results if r.bucket == "earnings_breakthrough")
        self.assertEqual(stats["dropped_invalid_board"], 1)
        self.assertEqual(stats["output_items"], 0)

    def test_evidence_outside_prompt_is_dropped(self) -> None:
        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            if task_id.endswith("earnings_breakthrough"):
                return json.dumps({
                    "events": [
                        {
                            "title": "公司中标10亿元储能项目",
                            "board_code": self.board_a.code,
                            "evidence_ids": ["news:missing"],
                        },
                        {
                            "title": "另一条无证据事件",
                            "board_code": self.board_a.code,
                        },
                    ]
                })
            return json.dumps({"events": []})

        items = [{"id": "news:1", "title": "公司中标10亿元储能项目", "source": "cls"}]
        results = extract_buckets(items, self.vocab, llm, as_of=AS_OF)
        stats = next(r.stats for r in results if r.bucket == "earnings_breakthrough")
        self.assertEqual(stats["dropped_evidence"], 2)
        self.assertEqual(stats["output_items"], 0)

    def test_llm_failure_is_fail_open(self) -> None:
        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            raise RuntimeError("network down")

        items = [{"id": "news:1", "title": "公司中标10亿元储能项目", "source": "cls"}]
        results = extract_buckets(items, self.vocab, llm, as_of=AS_OF)
        earning = next(r for r in results if r.bucket == "earnings_breakthrough")
        self.assertEqual(earning.events, [])
        self.assertIn("network down", earning.stats["llm_error"])
        board_events, macro_events, normalized = merge_bucket_events(results)
        self.assertEqual((board_events, macro_events, normalized), ({}, [], []))


class LlmJsonTest(unittest.TestCase):
    def test_markdown_fence_is_stripped(self) -> None:
        self.assertEqual(extract_json('```json\n{"events": []}\n```'), {"events": []})

    def test_truncated_json_is_repaired(self) -> None:
        text = '{"events": [{"title": "a", "evidence_ids": ["news:1"]'
        repaired = repair_truncated_json(text)
        self.assertIsNotNone(repaired)
        self.assertEqual(repaired["events"][0]["title"], "a")
        self.assertEqual(extract_json(text), repaired)

    def test_invalid_text_returns_none(self) -> None:
        self.assertIsNone(extract_json(""))
        self.assertIsNone(extract_json("not json at all"))


class EmptyOutputDefenseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.vocab = load_board_vocabulary(as_of=AS_OF)

    def test_looks_truncated_treats_empty_and_whitespace_as_truncated(self) -> None:
        self.assertTrue(_looks_truncated(""))
        self.assertTrue(_looks_truncated("   \n\t "))
        self.assertTrue(_looks_truncated("```json\n```"))
        self.assertTrue(_looks_truncated('{"events": ['))
        self.assertFalse(_looks_truncated('{"events": []}'))
        self.assertFalse(_looks_truncated("```json\n{\"events\": []}\n```"))

    def test_extract_buckets_empty_output_marks_truncated_and_parse_failed(self) -> None:
        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            if task_id.endswith("macro_policy"):
                return ""
            return json.dumps({"events": []})

        items = [{
            "id": "news:1",
            "title": "央行宣布降准0.5个百分点",
            "source": "cls",
        }]
        results = extract_buckets(items, self.vocab, llm, as_of=AS_OF)
        stats = next(r.stats for r in results if r.bucket == "macro_policy")
        self.assertTrue(stats["truncated"])
        self.assertTrue(stats["llm_error"])
        self.assertFalse(stats["parse_ok"])
        self.assertEqual(stats["output_items"], 0)
        self.assertEqual(
            next(r.events for r in results if r.bucket == "macro_policy"), []
        )


if __name__ == "__main__":
    unittest.main()
