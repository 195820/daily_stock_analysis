# -*- coding: utf-8 -*-
"""Node 4 v2.0 全量标题批扫单测。

覆盖：四桶规则定性 / 方向判定 / 4 机制枚举、无 cap 截断、按批大小与输入预算切批、
314 白名单接地、evidence_ids 批内闭包、多板展开、negative 全局配额、截断/解析失败
fail-open 与空输出防御。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.got.node4.buckets import (
    BUCKET_META,
    DRIVER_LAYERS,
    ECONOMIC_DRIVERS,
    MAX_OUTPUT_TOKENS,
    NOVELTY_TYPES,
    PRICING_HORIZONS,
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
)
from src.got.node4.llm_json import extract_json, repair_truncated_json
from src.got.node4.vocabulary import load_board_vocabulary

AS_OF = "2026-12-08"


def _expected_event_id(title: str, board_code: str) -> str:
    digest = hashlib.sha1(f"{AS_OF}|{title}|{board_code}".encode("utf-8")).hexdigest()[:12]
    return f"ev:{digest}"


def _prompt_ids(prompt: str) -> list[str]:
    return re.findall(r"\[([^\]]+)\]\s", prompt)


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

    def test_mechanism_enum_whitelists_exported(self) -> None:
        for values in (NOVELTY_TYPES, ECONOMIC_DRIVERS, DRIVER_LAYERS, PRICING_HORIZONS):
            self.assertIn("unknown", values)
            self.assertIsInstance(values, tuple)


class RouteAndExtractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.vocab = load_board_vocabulary(as_of=AS_OF)
        cls.board_a = cls.vocab.entries[0]
        cls.board_b = cls.vocab.entries[1]
        cls.board_c = cls.vocab.entries[2]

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

    def test_route_default_no_cap_and_explicit_cap_compat(self) -> None:
        items = [
            {"id": f"news:{i}", "title": f"公司中标第{i}号储能项目", "source": "cls"}
            for i in range(70)
        ]
        routed = route_news_to_buckets(items)
        self.assertEqual(set(routed), set(BUCKET_KEYS))
        self.assertEqual(len(routed["earnings_breakthrough"]), 70)
        capped = route_news_to_buckets(items, cap=1)
        self.assertEqual(len(capped["earnings_breakthrough"]), 1)

    def test_extract_batch_normalizes_routes_and_enums(self) -> None:
        calls: list[tuple[str, int, str]] = []

        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            calls.append((task_id, max_tokens, prompt))
            self.assertIn("880", prompt)
            self.assertIn("novelty_type", prompt)
            self.assertIn("economic_driver", prompt)
            return json.dumps({
                "events": [
                    {
                        "title": "公司中标10亿元储能项目",
                        "summary": "储能订单落地",
                        "event_bucket": "earnings_breakthrough",
                        "board_code": self.board_a.code,
                        "direction": "positive",
                        "confidence": 0.86,
                        "propagation_path": "订单→储能装机→产业链景气" * 5,
                        "evidence_ids": ["news:1"],
                        "novelty_type": "first_seen",
                        "economic_driver": "supply",
                        "driver_layer": "fundamental",
                        "pricing_horizon": "long_term",
                    },
                    {
                        "title": "央行宣布降准0.5个百分点",
                        "event_bucket": "macro_policy",
                        "direction": "positive",
                        "confidence": 0.9,
                        "evidence_ids": ["news:2"],
                        "novelty_type": "not_an_enum",
                        "driver_layer": "fundamental",
                        "pricing_horizon": "intraday",
                    },
                    {
                        "title": "内蒙古煤矿停产整顿",
                        "signal_bucket": "supply_shock",
                        "board_codes": [self.board_c.code],
                        "direction": "neutral",
                        "confidence": 0.78,
                        "evidence_ids": ["news:3"],
                    },
                    {
                        "title": "大股东拟减持不超3%股份",
                        "event_bucket": "negative_risk",
                        "board_code": self.board_b.code,
                        "direction": "negative",
                        "confidence": 0.8,
                        "impact_scope": "industry",
                        "evidence_ids": ["news:4"],
                    },
                ]
            })

        results = extract_buckets(self._items(), self.vocab, llm, as_of=AS_OF, max_tokens=2000)
        self.assertEqual([result.bucket for result in results], list(BUCKET_KEYS))
        self.assertEqual(len(calls), 1)
        task_id, max_tokens, prompt = calls[0]
        self.assertEqual(task_id, "node4.scan.batch.1")
        self.assertEqual(max_tokens, 2000)
        self.assertIn("[news:1]", prompt)
        self.assertIn("event_bucket", prompt)

        board_events, macro_events, normalized = merge_bucket_events(results)
        self.assertEqual(len(normalized), 4)
        self.assertEqual(len(macro_events), 1)
        self.assertIsNone(macro_events[0].get("board_code"))

        event = board_events[self.board_a.code][0]
        self.assertEqual(event["board_name"], self.board_a.name)
        self.assertEqual(event["event_bucket"], "earnings_breakthrough")
        self.assertEqual(event["source_type"], "cls")
        self.assertEqual(event["source_url"], "https://example.com/1")
        self.assertEqual(event["published_at"], "2026-12-08")
        self.assertEqual(event["affected_stocks"], ["600000", "600001"])
        self.assertLessEqual(len(event["propagation_path"]), 30)
        self.assertEqual(event["event_id"], _expected_event_id(event["title"], self.board_a.code))
        self.assertEqual(event["novelty_type"], "first_seen")
        self.assertEqual(event["economic_driver"], "supply")
        self.assertEqual(event["driver_layer"], "fundamental")
        self.assertEqual(event["pricing_horizon"], "long_term")

        macro = macro_events[0]
        self.assertEqual(macro["novelty_type"], "unknown")
        self.assertEqual(macro["economic_driver"], "unknown")
        self.assertEqual(macro["driver_layer"], "fundamental")
        self.assertEqual(macro["pricing_horizon"], "intraday")

        supply = board_events[self.board_c.code][0]
        self.assertEqual(supply["event_bucket"], "supply_shock")
        for key in ("novelty_type", "economic_driver", "driver_layer", "pricing_horizon"):
            self.assertEqual(supply[key], "unknown", key)

        negative = board_events[self.board_b.code][0]
        self.assertEqual(negative["event_bucket"], "negative_risk")
        self.assertEqual(negative["impact_scope"], "company")

        meta = {result.bucket: result.stats for result in results}
        self.assertTrue(meta["earnings_breakthrough"]["parse_ok"])
        self.assertEqual(meta["earnings_breakthrough"]["batches"], 1)
        self.assertEqual(meta["earnings_breakthrough"]["input_items"], 5)
        self.assertEqual(meta["earnings_breakthrough"]["raw_items"], 1)
        self.assertEqual(meta["earnings_breakthrough"]["output_items"], 1)
        self.assertEqual(meta["earnings_breakthrough"]["parse_failures"], 0)
        self.assertFalse(meta["earnings_breakthrough"]["truncated"])
        # news:2（纯宏观无板）与末条未产出事件 → 未获任何 board 归属。
        self.assertEqual(meta["earnings_breakthrough"]["unmapped_count"], 2)
        self.assertAlmostEqual(meta["earnings_breakthrough"]["unmapped_rate"], 0.4)

    def test_multi_board_event_expands_per_board_and_keeps_enums(self) -> None:
        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            return json.dumps({
                "events": [
                    {
                        "title": "产业政策推动两个板块",
                        "event_bucket": "earnings_breakthrough",
                        "board_codes": [self.board_a.code, self.board_b.code],
                        "direction": "positive",
                        "evidence_ids": ["news:1"],
                        "novelty_type": "escalation",
                        "economic_driver": "policy",
                        "driver_layer": "policy",
                        "pricing_horizon": "medium_term",
                    }
                ]
            })

        items = [{"id": "news:1", "title": "公司中标10亿元储能项目", "source": "cls"}]
        results = extract_buckets(items, self.vocab, llm, as_of=AS_OF)
        board_events, _, normalized = merge_bucket_events(results)
        self.assertEqual(len(normalized), 2)
        self.assertEqual(set(board_events), {self.board_a.code, self.board_b.code})
        for code in (self.board_a.code, self.board_b.code):
            event = board_events[code][0]
            self.assertEqual(event["board_code"], code)
            self.assertNotIn("board_codes", event)
            self.assertEqual(event["event_id"], _expected_event_id(event["title"], code))
            self.assertEqual(event["novelty_type"], "escalation")
            self.assertEqual(event["economic_driver"], "policy")
            self.assertEqual(event["driver_layer"], "policy")
            self.assertEqual(event["pricing_horizon"], "medium_term")

    def test_invalid_bucket_falls_back_with_stat(self) -> None:
        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            return json.dumps({
                "events": [
                    {
                        "title": "公司中标10亿元储能项目",
                        "event_bucket": "made_up_bucket",
                        "board_code": self.board_a.code,
                        "direction": "positive",
                        "evidence_ids": ["news:1"],
                    }
                ]
            })

        items = [{"id": "news:1", "title": "公司中标10亿元储能项目", "source": "cls"}]
        results = extract_buckets(items, self.vocab, llm, as_of=AS_OF)
        by_bucket = {result.bucket: result for result in results}
        self.assertEqual(len(by_bucket["earnings_breakthrough"].events), 1)
        self.assertEqual(
            by_bucket["earnings_breakthrough"].stats["invalid_bucket_refs"], 1
        )

    def test_negative_scope_quota_global_across_batches(self) -> None:
        seen: dict[str, tuple[str, int]] = {}

        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            seen[task_id] = (prompt, max_tokens)
            ids = _prompt_ids(prompt)
            evidence_id = ids[0] if ids else "news:0"
            batch_index = int(task_id.rsplit(".", 1)[-1])
            events = {
                1: [
                    {"title": "利空A", "event_bucket": "negative_risk",
                     "board_code": self.board_a.code, "direction": "negative",
                     "confidence": 0.72, "impact_scope": "industry",
                     "evidence_ids": [evidence_id]},
                    {"title": "利空B", "event_bucket": "negative_risk",
                     "board_code": self.board_a.code, "direction": "negative",
                     "confidence": 0.95, "impact_scope": "sector",
                     "evidence_ids": [evidence_id]},
                ],
                2: [
                    {"title": "利空C", "event_bucket": "negative_risk",
                     "board_code": self.board_a.code, "direction": "negative",
                     "confidence": 0.80, "impact_scope": "industry",
                     "evidence_ids": [evidence_id]},
                    {"title": "利空D", "event_bucket": "negative_risk",
                     "board_code": self.board_a.code, "direction": "negative",
                     "confidence": 0.60, "evidence_ids": [evidence_id]},
                ],
                3: [
                    {"title": "利空E", "event_bucket": "negative_risk",
                     "board_code": self.board_a.code, "direction": "negative",
                     "confidence": 0.85, "evidence_ids": [evidence_id]},
                ],
            }[batch_index]
            return json.dumps({"events": events})

        items = [
            {"id": f"news:{i}", "title": f"公司公告事项{i}", "source": "cls"}
            for i in range(6)
        ]
        results = extract_buckets(
            items,
            self.vocab,
            llm,
            max_tokens=1000,
            negative_max_tokens=2400,
            negative_quota=2,
            as_of=AS_OF,
            batch_size=2,
            cap=1,  # 兼容旧参数，已废除截断：仍扫描全量 6 条
        )
        self.assertEqual(set(seen), {
            "node4.scan.batch.1", "node4.scan.batch.2", "node4.scan.batch.3"
        })
        for _, (_, max_tokens) in seen.items():
            self.assertEqual(max_tokens, 2400)
        self.assertNotIn("[news:2]", seen["node4.scan.batch.1"][0])
        self.assertIn("[news:2]", seen["node4.scan.batch.2"][0])

        negative = next(r for r in results if r.bucket == "negative_risk")
        self.assertEqual([e["title"] for e in negative.events], ["利空B", "利空E"])
        self.assertEqual(negative.stats["output_items"], 2)
        self.assertEqual(negative.stats["quota_trimmed"], 3)
        self.assertEqual(negative.stats["input_items"], 6)
        self.assertEqual(negative.stats["batches"], 3)
        scopes = {e["title"]: e["impact_scope"] for e in negative.events}
        self.assertEqual(scopes["利空B"], "sector")
        self.assertEqual(scopes["利空E"], "company")

    def test_output_budget_clamped_to_max_output_tokens(self) -> None:
        seen_tokens: list[int] = []

        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            seen_tokens.append(max_tokens)
            return json.dumps({"events": []})

        items = [{"id": "news:1", "title": "公司中标10亿元储能项目", "source": "cls"}]
        extract_buckets(
            items, self.vocab, llm, max_tokens=99999,
            negative_max_tokens=2400, as_of=AS_OF,
        )
        self.assertEqual(seen_tokens, [MAX_OUTPUT_TOKENS])

    def test_hallucinated_board_is_dropped(self) -> None:
        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            return json.dumps({
                "events": [
                    {
                        "title": "公司中标10亿元储能项目",
                        "event_bucket": "earnings_breakthrough",
                        "board_code": "999999",
                        "board_name": "不存在板块",
                        "direction": "positive",
                        "evidence_ids": ["news:1"],
                    }
                ]
            })

        items = [{"id": "news:1", "title": "公司中标10亿元储能项目", "source": "cls"}]
        results = extract_buckets(items, self.vocab, llm, as_of=AS_OF)
        stats = next(r.stats for r in results if r.bucket == "earnings_breakthrough")
        self.assertEqual(stats["dropped_invalid_board"], 1)
        self.assertEqual(stats["invalid_board_refs"], 2)
        self.assertEqual(stats["output_items"], 0)

    def test_evidence_outside_batch_is_dropped(self) -> None:
        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            if task_id.endswith(".1"):
                # 引用另一批的 news:2 + 无证据事件，均应被批内闭包拒绝。
                return json.dumps({
                    "events": [
                        {
                            "title": "跨批引用",
                            "event_bucket": "earnings_breakthrough",
                            "board_code": self.board_a.code,
                            "evidence_ids": ["news:2"],
                        },
                        {
                            "title": "无证据事件",
                            "event_bucket": "earnings_breakthrough",
                            "board_code": self.board_a.code,
                        },
                    ]
                })
            return json.dumps({"events": []})

        items = [
            {"id": "news:1", "title": "公司中标10亿元储能项目", "source": "cls"},
            {"id": "news:2", "title": "公司签署重大合同", "source": "sina"},
        ]
        results = extract_buckets(items, self.vocab, llm, as_of=AS_OF, batch_size=1)
        stats = next(r.stats for r in results if r.bucket == "earnings_breakthrough")
        self.assertEqual(stats["dropped_evidence"], 2)
        self.assertEqual(stats["output_items"], 0)

    def test_llm_error_truncation_continues_other_batches(self) -> None:
        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            if task_id.endswith(".1"):
                raise BucketLLMError(
                    "finish_reason=length (truncated; no retry)",
                    truncated=True,
                    finish_reason="length",
                )
            return json.dumps({
                "events": [
                    {
                        "title": "公司签署重大合同",
                        "event_bucket": "earnings_breakthrough",
                        "board_code": self.board_b.code,
                        "direction": "positive",
                        "confidence": 0.8,
                        "evidence_ids": ["news:2"],
                    }
                ]
            })

        items = [
            {"id": "news:1", "title": "公司中标10亿元储能项目", "source": "cls"},
            {"id": "news:2", "title": "公司签署重大合同", "source": "sina"},
        ]
        results = extract_buckets(items, self.vocab, llm, as_of=AS_OF, batch_size=1)
        stats = next(r.stats for r in results if r.bucket == "earnings_breakthrough")
        self.assertEqual(stats["batches"], 2)
        self.assertEqual(stats["parse_failures"], 1)
        self.assertFalse(stats["parse_ok"])
        self.assertTrue(stats["truncated"])
        self.assertEqual(stats["truncated_batches"], 1)
        self.assertEqual(stats["finish_reason"], "length")
        self.assertIn("finish_reason=length", stats["llm_error"])
        board_events, _, normalized = merge_bucket_events(results)
        self.assertEqual(len(normalized), 1)
        self.assertEqual(board_events[self.board_b.code][0]["title"], "公司签署重大合同")

    def test_truncated_batch_splits_and_recovers(self) -> None:
        calls: list[str] = []

        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            calls.append(task_id)
            if task_id == "node4.scan.batch.1":
                raise BucketLLMError(
                    "finish_reason=length (truncated; no retry)",
                    truncated=True,
                    finish_reason="length",
                )
            evidence_id = _prompt_ids(prompt)[0]
            return json.dumps({
                "events": [
                    {
                        "title": f"公司中标项目-{task_id}",
                        "event_bucket": "earnings_breakthrough",
                        "board_code": self.board_a.code,
                        "direction": "positive",
                        "confidence": 0.8,
                        "evidence_ids": [evidence_id],
                    }
                ]
            })

        items = [
            {"id": f"news:{i}", "title": f"公司中标项目{i}", "source": "cls"}
            for i in range(24)
        ]
        results = extract_buckets(items, self.vocab, llm, as_of=AS_OF, batch_size=24)
        stats = next(r.stats for r in results if r.bucket == "earnings_breakthrough")
        self.assertEqual(calls, [
            "node4.scan.batch.1",
            "node4.scan.batch.1.s1a",
            "node4.scan.batch.1.s1b",
        ])
        self.assertEqual(stats["split_retries"], 1)
        self.assertEqual(stats["batches"], 3)
        self.assertEqual(stats["parse_failures"], 0)
        self.assertFalse(stats["truncated"])
        self.assertTrue(stats["parse_ok"])
        self.assertIsNone(stats["llm_error"])
        _, _, normalized = merge_bucket_events(results)
        self.assertEqual(len(normalized), 2)

    def test_batch_prompt_has_hard_caps_and_budget(self) -> None:
        captured: dict[str, object] = {}

        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            captured["prompt"] = prompt
            captured["max_tokens"] = max_tokens
            return '{"events": []}'

        items = [{"id": "news:1", "title": "公司中标10亿元储能项目", "source": "cls"}]
        extract_buckets(
            items,
            self.vocab,
            llm,
            max_tokens=8000,
            negative_max_tokens=8000,
            negative_quota=8,
            as_of=AS_OF,
        )
        prompt = str(captured["prompt"])
        self.assertEqual(captured["max_tokens"], 8000)
        self.assertIn("本批硬性上限", prompt)
        self.assertIn("本批 events 总数硬性上限 18 条", prompt)
        self.assertIn("negative_risk≤4", prompt)
        self.assertIn("输出 token 上限 8000", prompt)

    def test_json_parse_failure_continues_other_batches(self) -> None:
        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            if task_id.endswith(".1"):
                return "not json at all"
            return json.dumps({
                "events": [
                    {
                        "title": "公司签署重大合同",
                        "event_bucket": "earnings_breakthrough",
                        "board_code": self.board_a.code,
                        "direction": "positive",
                        "evidence_ids": ["news:2"],
                    }
                ]
            })

        items = [
            {"id": "news:1", "title": "公司中标10亿元储能项目", "source": "cls"},
            {"id": "news:2", "title": "公司签署重大合同", "source": "sina"},
        ]
        results = extract_buckets(items, self.vocab, llm, as_of=AS_OF, batch_size=1)
        stats = next(r.stats for r in results if r.bucket == "earnings_breakthrough")
        self.assertEqual(stats["parse_failures"], 1)
        self.assertFalse(stats["parse_ok"])
        self.assertEqual(stats["llm_error"], "json_parse_failed")
        _, _, normalized = merge_bucket_events(results)
        self.assertEqual(len(normalized), 1)

    def test_llm_exception_is_fail_open(self) -> None:
        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            raise RuntimeError("network down")

        items = [{"id": "news:1", "title": "公司中标10亿元储能项目", "source": "cls"}]
        results = extract_buckets(items, self.vocab, llm, as_of=AS_OF)
        earning = next(r for r in results if r.bucket == "earnings_breakthrough")
        self.assertEqual(earning.events, [])
        self.assertIn("network down", earning.stats["llm_error"])
        self.assertEqual(earning.stats["parse_failures"], 1)
        board_events, macro_events, normalized = merge_bucket_events(results)
        self.assertEqual((board_events, macro_events, normalized), ({}, [], []))

    def test_char_budget_splits_smaller_batches(self) -> None:
        calls: list[str] = []

        def llm(prompt: str, task_id: str, max_tokens: int) -> str:
            calls.append(task_id)
            return json.dumps({"events": []})

        snippet = "很长的摘要" * 40
        items = [
            {
                "id": f"news:{i}",
                "title": f"公司中标第{i}号储能项目",
                "summary": snippet,
                "source": "cls",
            }
            for i in range(130)
        ]
        results = extract_buckets(
            items, self.vocab, llm, as_of=AS_OF, batch_size=150
        )
        stats = results[0].stats
        self.assertGreater(stats["batches"], 1)
        self.assertEqual(len(calls), stats["batches"])
        self.assertEqual(stats["input_items"], 130)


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
            return ""

        items = [{
            "id": "news:1",
            "title": "央行宣布降准0.5个百分点",
            "source": "cls",
        }]
        results = extract_buckets(items, self.vocab, llm, as_of=AS_OF)
        for bucket in BUCKET_KEYS:
            stats = next(r.stats for r in results if r.bucket == bucket)
            self.assertTrue(stats["truncated"])
            self.assertTrue(stats["llm_error"])
            self.assertFalse(stats["parse_ok"])
            self.assertEqual(stats["output_items"], 0)
            self.assertEqual(
                next(r.events for r in results if r.bucket == bucket), []
            )


if __name__ == "__main__":
    unittest.main()
