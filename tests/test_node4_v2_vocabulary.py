# -*- coding: utf-8 -*-
"""Node 4 v2.0 314 板块词表单测。

覆盖：Node 2 定稿口径（108 leaf industry + 206 concept = 314，无父级/风格板）、
code/name/alias 解析、prompt 行格式、成分股反查与 fail-open。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.got.node4.vocabulary import (
    BOARD_TYPE_CONCEPT,
    BOARD_TYPE_INDUSTRY,
    load_board_vocabulary,
)


class BoardVocabularyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.vocab = load_board_vocabulary(as_of="2026-12-08")

    def test_universe_is_exactly_314(self) -> None:
        self.assertEqual(self.vocab.status.get("status"), "ok")
        self.assertEqual(len(self.vocab.entries), 314)
        self.assertEqual(self.vocab.status.get("industry"), 108)
        self.assertEqual(self.vocab.status.get("concept"), 206)
        partition = self.vocab.status.get("partition") or {}
        self.assertEqual(partition.get("raw_hierarchy"), 21)
        self.assertEqual(partition.get("excluded_meta"), 4)

    def test_entries_have_only_industry_and_concept_types(self) -> None:
        types = {entry.board_type for entry in self.vocab.entries}
        self.assertEqual(types, {BOARD_TYPE_INDUSTRY, BOARD_TYPE_CONCEPT})
        industry = [entry for entry in self.vocab.entries if entry.board_type == BOARD_TYPE_INDUSTRY]
        concept = [entry for entry in self.vocab.entries if entry.board_type == BOARD_TYPE_CONCEPT]
        self.assertEqual(len(industry), 108)
        self.assertEqual(len(concept), 206)

    def test_codes_and_names_are_unique(self) -> None:
        codes = [entry.code for entry in self.vocab.entries]
        names = [entry.name for entry in self.vocab.entries]
        self.assertEqual(len(codes), len(set(codes)))
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(codes), set(self.vocab.by_code))
        self.assertEqual(set(names), set(self.vocab.by_name))
        for code, entry in self.vocab.by_code.items():
            self.assertEqual(entry.code, code)

    def test_resolve_by_code_name_and_alias(self) -> None:
        entry = self.vocab.entries[0]
        self.assertIs(self.vocab.resolve(entry.code), entry)
        self.assertIs(self.vocab.resolve(entry.name), entry)
        aliased = next((item for item in self.vocab.entries if item.aliases), None)
        self.assertIsNotNone(aliased, "314 词表应至少有一个已知别名条目录入")
        alias = aliased.aliases[0]
        resolved = self.vocab.resolve(alias)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.code, aliased.code)
        self.assertIsNone(self.vocab.resolve("not-a-board"))
        self.assertIsNone(self.vocab.resolve(""))

    def test_validate_checks_code_and_optional_name(self) -> None:
        entry = self.vocab.entries[0]
        self.assertTrue(self.vocab.validate(entry.code))
        self.assertTrue(self.vocab.validate(entry.code, entry.name))
        self.assertFalse(self.vocab.validate(entry.code, "不存在的板块"))
        self.assertFalse(self.vocab.validate("999999"))
        aliased = next(item for item in self.vocab.entries if item.aliases)
        self.assertTrue(self.vocab.validate(aliased.code, aliased.aliases[0]))

    def test_prompt_lines_format_and_order(self) -> None:
        lines = self.vocab.prompt_lines()
        self.assertEqual(len(lines), 314)
        for line in lines:
            parts = line.split(" | ")
            self.assertEqual(len(parts), 3)
            self.assertRegex(parts[0], r"^\d{6}$")
            self.assertTrue(parts[1])
            self.assertIn(parts[2], {BOARD_TYPE_INDUSTRY, BOARD_TYPE_CONCEPT})
        # 行业先于概念，便于 LLM 稳定阅读。
        self.assertTrue(lines[0].endswith("| industry"))
        self.assertTrue(lines[-1].endswith("| concept"))

    def test_board_members_and_stock_reverse_index(self) -> None:
        entry = next(item for item in self.vocab.entries if self.vocab.board_members.get(item.code))
        members = self.vocab.board_members[entry.code]
        self.assertTrue(members)
        self.assertEqual(members, sorted(members))
        stock = members[0]
        self.assertIn(entry.code, self.vocab.stock_to_boards[stock])

    def test_fail_open_on_missing_sources(self) -> None:
        missing = Path("Z:/definitely-not-here")
        vocab = load_board_vocabulary(members_path=missing, tdxhy_path=missing)
        self.assertEqual(vocab.entries, [])
        self.assertEqual(vocab.prompt_lines(), [])
        self.assertNotEqual(vocab.status.get("status"), "ok")
        self.assertIsNone(vocab.resolve("880302"))


if __name__ == "__main__":
    unittest.main()
