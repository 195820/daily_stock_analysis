# -*- coding: utf-8 -*-
"""Node 3 v2.0 Layer 3 净流交叉验证单测（零网络 / 零 LLM）。"""

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.got.node3.netflow import LAYER3_KEYS, build_layer3_netflow  # noqa: E402

LAYER3_KEY_SET = {
    "capital_flow_missing",
    "warmup",
    "flow_ratio",
    "inflow_breadth",
    "zscore_20d",
    "zscore_20d_n",
    "streak_days",
    "divergence_tag",
    "mapped_sector_name",
    "flow_source",
    "board_amount_yi",
    "zscore_blocked",
}

MARKET_TOTAL = 1_000_000_000_000.0  # 1 万亿元


def _board(code, name, today_change=None):
    return {"code": code, "name": name, "type": "concept", "today_change": today_change}


def _universe(count=314):
    return {
        f"88{i:04d}": _board(f"88{i:04d}", f"板块{i}", 0.5)
        for i in range(count)
    }


def _layer1(code, *, amt_share=0.05, pct60=0.5, board_ret=0.02):
    return {
        code: {
            "amt_share": amt_share,
            "amt_share_pct_60d": pct60,
            "board_ret": board_ret,
        }
    }


def _assert_no_nonfinite(row):
    for key, value in row.items():
        if isinstance(value, float):
            assert math.isfinite(value), f"{key} 非有限值: {value!r}"


class TestLayer3Emission(unittest.TestCase):
    def test_emits_exact_keys_for_314_boards(self):
        universe = _universe(314)
        result = build_layer3_netflow(
            universe,
            {},
            layer1={code: {"amt_share": 0.001} for code in universe},
            market_amount_total=MARKET_TOTAL,
        )
        self.assertEqual(set(result), set(universe))
        self.assertEqual(len(result), 314)
        self.assertEqual(list(result), sorted(result))
        for code, row in result.items():
            self.assertEqual(set(row), LAYER3_KEY_SET)
            self.assertEqual(row["capital_flow_missing"], True)
            self.assertEqual(row["flow_source"], "missing")
            self.assertEqual(row["divergence_tag"], "missing")
            self.assertIsNone(row["inflow_breadth"])
            _assert_no_nonfinite(row)

    def test_declared_keys_match_contract(self):
        self.assertEqual(set(LAYER3_KEYS), LAYER3_KEY_SET)
        self.assertEqual(len(LAYER3_KEYS), len(LAYER3_KEY_SET))


class TestLayer3Mapping(unittest.TestCase):
    def test_alias_name_maps_to_board_code(self):
        # Node 2 东财名「半导体」← 同花顺「半导体概念」
        result = build_layer3_netflow(
            {"880491": _board("880491", "半导体", 2.0)},
            {"半导体概念": 12.0},
            sector_flow_metrics={"半导体概念": {"zscore_20d": 1.2, "streak_days": 3}},
            layer1=_layer1("880491", amt_share=0.05, pct60=0.5, board_ret=0.02),
            gates={"concept_ok": True, "zscore_blocked": False},
            market_amount_total=MARKET_TOTAL,
        )["880491"]

        self.assertEqual(result["mapped_sector_name"], "半导体概念")
        self.assertEqual(result["flow_source"], "ths_sector")
        self.assertFalse(result["capital_flow_missing"])
        self.assertEqual(result["board_amount_yi"], 500.0)
        self.assertEqual(result["flow_ratio"], 0.024)
        self.assertEqual(result["zscore_20d"], 1.2)
        self.assertEqual(result["streak_days"], 3)
        self.assertFalse(result["warmup"])
        self.assertEqual(result["divergence_tag"], "aligned")
        _assert_no_nonfinite(result)

    def test_exact_name_maps(self):
        result = build_layer3_netflow(
            {"880512": _board("880512", "白酒", 1.0)},
            {"白酒": 3.5},
            layer1=_layer1("880512", amt_share=0.01, pct60=0.5, board_ret=0.01),
            market_amount_total=MARKET_TOTAL,
        )["880512"]
        self.assertEqual(result["mapped_sector_name"], "白酒")
        self.assertEqual(result["board_amount_yi"], 100.0)
        self.assertEqual(result["flow_ratio"], 0.035)

    def test_missing_flow_keeps_board_amount(self):
        result = build_layer3_netflow(
            {"880491": _board("880491", "半导体", 2.0)},
            {},
            layer1=_layer1("880491", amt_share=0.05),
            market_amount_total=MARKET_TOTAL,
        )["880491"]
        self.assertTrue(result["capital_flow_missing"])
        self.assertEqual(result["flow_source"], "missing")
        self.assertIsNone(result["mapped_sector_name"])
        self.assertEqual(result["board_amount_yi"], 500.0)
        self.assertIsNone(result["flow_ratio"])
        self.assertIsNone(result["zscore_20d"])
        self.assertIsNone(result["streak_days"])
        self.assertTrue(result["warmup"])
        self.assertEqual(result["divergence_tag"], "missing")

    def test_nonfinite_flow_is_missing(self):
        result = build_layer3_netflow(
            {"880491": _board("880491", "半导体", 2.0)},
            {"半导体": float("nan")},
            layer1=_layer1("880491"),
            market_amount_total=float("inf"),
        )["880491"]
        self.assertTrue(result["capital_flow_missing"])
        self.assertIsNone(result["board_amount_yi"])
        self.assertIsNone(result["flow_ratio"])
        _assert_no_nonfinite(result)


class TestLayer3DivergenceTaxonomy(unittest.TestCase):
    def _build(self, **overrides):
        code = "880491"
        return build_layer3_netflow(
            {code: _board(code, "算力", overrides.get("today_change", 0.0))},
            overrides.get("flow", {"算力": 6.0}),
            sector_flow_metrics=overrides.get("metrics"),
            layer1=_layer1(
                code,
                amt_share=overrides.get("amt_share", 0.02),
                pct60=overrides.get("pct60", 0.5),
                board_ret=overrides.get("board_ret", 0.02),
            ),
            gates=overrides.get("gates", {"concept_ok": True, "zscore_blocked": False}),
            history=overrides.get("history"),
            market_amount_total=MARKET_TOTAL,
        )[code]

    def test_accumulating_low_position_with_streak(self):
        result = self._build(
            pct60=0.30,
            board_ret=0.0,
            flow={"算力": 6.0},
            history={
                "880491": [
                    {"date": "20261204", "flow_ratio": 0.01, "clean": True},
                    {"date": "20261205", "flow_ratio": 0.02, "clean": True},
                ]
            },
        )
        self.assertEqual(result["divergence_tag"], "accumulating")
        self.assertEqual(result["streak_days"], 3)

    def test_distributing_high_position_negative_zscore(self):
        result = self._build(
            pct60=0.80,
            board_ret=0.03,
            flow={"算力": -4.0},
            metrics={"算力": {"zscore_20d": -1.0, "streak_days": 0}},
        )
        self.assertEqual(result["divergence_tag"], "distributing")
        self.assertEqual(result["zscore_20d"], -1.0)

    def test_aligned_same_sign(self):
        result = self._build(
            pct60=0.50,
            board_ret=0.02,
            flow={"算力": 4.0},
            metrics={"算力": {"zscore_20d": 0.2, "streak_days": 2}},
        )
        self.assertEqual(result["divergence_tag"], "aligned")

    def test_aligned_zero_return_with_inflow(self):
        result = self._build(pct60=0.50, board_ret=0.0, flow={"算力": 4.0})
        self.assertEqual(result["divergence_tag"], "aligned")

    def test_diverging_opposite_sign(self):
        result = self._build(
            pct60=0.50,
            board_ret=0.02,
            flow={"算力": -3.0},
            metrics={"算力": {"zscore_20d": 0.2, "streak_days": 0}},
        )
        self.assertEqual(result["divergence_tag"], "diverging")


class TestLayer3GatesAndHistory(unittest.TestCase):
    def _build(self, **overrides):
        code = "880491"
        return build_layer3_netflow(
            {code: _board(code, "算力", 0.0)},
            {"算力": overrides.get("net", 5.0)},
            sector_flow_metrics=overrides.get("metrics"),
            layer1=_layer1(code, amt_share=0.05, pct60=0.5, board_ret=0.02),
            gates=overrides.get("gates", {"concept_ok": True, "zscore_blocked": False}),
            history=overrides.get("history"),
            market_amount_total=MARKET_TOTAL,
        )[code]

    def test_concept_gate_failure_blocks_zscore(self):
        result = self._build(
            metrics={"算力": {"zscore_20d": 2.0, "streak_days": 5}},
            gates={"concept_ok": False, "zscore_blocked": False},
            history={
                "880491": [
                    {"date": "20261204", "flow_ratio": 0.01, "clean": True},
                    {"date": "20261205", "flow_ratio": 0.01, "clean": True},
                ]
            },
        )
        self.assertIsNone(result["zscore_20d"])
        self.assertTrue(result["warmup"])
        self.assertTrue(result["zscore_blocked"])
        self.assertEqual(result["streak_days"], 3)  # 仅干净历史重算

    def test_zscore_blocked_gate(self):
        result = self._build(
            metrics={"算力": {"zscore_20d": 2.0, "streak_days": 5}},
            gates={"concept_ok": True, "zscore_blocked": True},
        )
        self.assertIsNone(result["zscore_20d"])
        self.assertTrue(result["warmup"])
        self.assertTrue(result["zscore_blocked"])
        self.assertEqual(result["streak_days"], 1)  # 当日为正，无干净历史

    def test_history_fallback_zscore_and_streak(self):
        result = self._build(
            metrics=None,
            history={
                "880491": [
                    {"date": "20261201", "flow_ratio": 0.01, "clean": True},
                    {"date": "20261202", "flow_ratio": 0.02, "clean": True},
                    {"date": "20261203", "flow_ratio": 0.03, "clean": True},
                    {"date": "20261204", "flow_ratio": 0.04, "clean": True},
                    {"date": "20261205", "flow_ratio": 0.05, "clean": True},
                ]
            },
        )
        self.assertIsNotNone(result["zscore_20d"])
        self.assertFalse(result["warmup"])
        self.assertEqual(result["streak_days"], 6)
        _assert_no_nonfinite(result)

    def test_history_fallback_requires_five_observations(self):
        result = self._build(
            metrics=None,
            history={
                "880491": [
                    {"date": "20261204", "flow_ratio": 0.01, "clean": True},
                    {"date": "20261205", "flow_ratio": 0.02, "clean": True},
                ]
            },
        )
        self.assertIsNone(result["zscore_20d"])
        self.assertTrue(result["warmup"])

    def test_unclean_history_breaks_streak(self):
        result = self._build(
            metrics=None,
            history={
                "880491": [
                    {"date": "20261204", "flow_ratio": 0.01, "clean": True},
                    {"date": "20261205", "flow_ratio": 0.02, "clean": True},
                    {"date": "20261206", "flow_ratio": 0.03, "clean": False},
                ]
            },
        )
        # 最新历史日不干净 → 连续计数立即中断，仅当日 1 天
        self.assertEqual(result["streak_days"], 1)


if __name__ == "__main__":
    unittest.main()
