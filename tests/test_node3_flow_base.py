# -*- coding: utf-8 -*-
"""Node 3 v2.0 Layer 1 单测：universe / 跨日归档 / 份额迁移 / 广度 / 迁移摘要。

全部使用合成供数，零网络、零 LLM、零数据库。断言直接对齐公式，防止常量漂移。
"""

import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.got.node3.flow_base import (  # noqa: E402
    V2_HISTORY_DAYS,
    build_layer1_flow,
    build_migration_summary,
    load_board_state_history,
    resolve_board_universe,
)
from src.got.node3.netflow import (  # noqa: E402
    ZSCORE_HISTORY_DAYS,
    build_layer3_netflow,
)

LAYER1_KEYS = {
    "amt_share",
    "amt_share_delta_3d",
    "amt_share_delta_3d_basis",
    "amt_share_delta_5d",
    "amt_share_delta_5d_basis",
    "amt_share_pct_60d",
    "amt_ratio_20d",
    "board_ret",
    "board_ret_basis",
    "board_ret_member_count",
    "up_breadth",
    "ex_top2_median_ret",
    "leader_continuity_3d",
    "leader_continuity_basis",
    "leader_code",
    "leader_ret",
    "pv_confirm_score",
    "pv_confirm_tag",
    "history_rows",
    "history_latest_date",
    "history_stale_days",
    "history_basis",
    "member_count",
    "healthy_count",
    "data_available",
}

SECTOR_ROWS = {
    "880001": {
        "name": "半导体",
        "type": "industry_t",
        "turnover_share": 0.12,
        "turnover_share_20d": 0.10,
        "turnover_share_pct60": 0.95,
    },
    "880002": {
        "name": "银行",
        "type": "industry_t",
        "turnover_share": 0.08,
        "turnover_share_20d": 0.09,
        "turnover_share_pct60": 0.40,
    },
    "880003": {
        "name": "白酒",
        "type": "concept",
        "turnover_share": 0.05,
        "turnover_share_20d": 0.02,
        "turnover_share_pct60": 0.72,
    },
    "880004": {
        "name": "机器人",
        "type": "concept",
        "turnover_share": 0.0625,
        "turnover_share_20d": 0.05,
        "turnover_share_pct60": 0.30,
    },
    "880005": {
        "name": "电力",
        "type": "industry_t",
        "turnover_share": 0.02,
        "turnover_share_20d": 0.02,
        "turnover_share_pct60": 0.55,
    },
}

FEATURE_CHANGES = {
    "880001": 2.5,
    "880002": -1.2,
    "880003": 0.8,
    "880004": -2.0,
    "880005": 0.2,
}


def _stock(code, boards, ret, amt, healthy=True):
    return {
        "code": code,
        "name": code,
        "board_codes": list(boards),
        "boards": [],
        "ret_1330": ret,
        "avg_amt_20d": amt,
        "is_healthy_tradeable": healthy,
        "is_st": False,
        "is_suspended": False,
        "float_mv": 1.0e10,
    }


def _stocks():
    return {
        # 880001: 5 只健康股，去头 2 只后中位数 = 0.0
        "000001": _stock("000001", ["880001"], 0.03, 1.0e9),
        "000002": _stock("000002", ["880001"], 0.01, 5.0e8),
        "000003": _stock("000003", ["880001"], -0.01, 4.0e8),
        "000004": _stock("000004", ["880001"], 0.02, 3.0e8),
        "000005": _stock("000005", ["880001"], 0.00, 2.0e8),
        # 880002: 仅 2 只，去头 2 只后为空
        "000006": _stock("000006", ["880002"], 0.005, 6.0e8),
        "000007": _stock("000007", ["880002"], -0.02, 5.0e8),
        # 880003
        "000008": _stock("000008", ["880003"], 0.02, 7.0e8),
        "000009": _stock("000009", ["880003"], -0.01, 3.0e8),
        # 880004: 龙头 000010 跌 2%，去头 2 只后剩 000012
        "000010": _stock("000010", ["880004"], -0.02, 8.0e8),
        "000011": _stock("000011", ["880004"], 0.01, 6.0e8),
        "000012": _stock("000012", ["880004"], -0.01, 2.0e8),
        # 880005
        "000013": _stock("000013", ["880005"], -0.01, 4.0e8),
        # 停牌/ST 不计入健康广度
        "000014": _stock("000014", ["880001"], 0.09, 9.0e9, healthy=False),
    }


def _supply(sector_rows=None):
    rows = SECTOR_ROWS if sector_rows is None else sector_rows
    stocks = _stocks()
    sectors = {}
    for code, row in rows.items():
        member_codes = [
            code_ for code_, stock in stocks.items()
            if code in (stock.get("board_codes") or [])
        ]
        healthy = [
            code_ for code_ in member_codes
            if stocks[code_].get("is_healthy_tradeable")
        ]
        sectors[code] = {
            **row,
            "code": code,
            "n_members": len(member_codes),
            "healthy_tradeable_count": len(healthy),
        }
    return {
        "as_of": "2026-01-09",
        "stocks": stocks,
        "sectors": sectors,
        "macro": {"amount_total": 1.0e12},
        "meta": {},
    }


def _taxonomy_supply():
    """339 行 supply：314 有效板块 + 25 个父级行业（模拟旧回退会多收的层级）。"""
    sectors = {}
    for i in range(314):
        code = f"88{i:04d}"
        sectors[code] = {
            "name": f"板块{i}",
            "type": "concept",
            "turnover_share": 0.001,
            "turnover_share_20d": 0.001,
        }
    for i in range(25):
        code = f"77{i:04d}"
        sectors[code] = {
            "name": f"父级行业{i}",
            "type": "industry_t",
            "turnover_share": 0.001,
            "turnover_share_20d": 0.001,
        }
    return {
        "as_of": "2026-01-09",
        "sectors": sectors,
        "stocks": _stocks(),
        "macro": {"amount_total": 1.0e12},
        "meta": {},
    }


def _context(tiers=None, features=None):
    if tiers is None:
        tiers = {code: "active_core" for code in SECTOR_ROWS}
    if features is None:
        features = [
            SimpleNamespace(
                code=code,
                name=SECTOR_ROWS[code]["name"],
                today_change=FEATURE_CHANGES[code],
            )
            for code in SECTOR_ROWS
        ]
    return SimpleNamespace(sector_tiers=tiers, features=features)


def _history():
    return {
        "880001": [
            {"date": "20260102", "amt_share": 0.10, "leader_code": "000001",
             "leader_ret": 0.02, "clean": True},
            {"date": "20260105", "amt_share": 0.11, "leader_code": "000001",
             "leader_ret": 0.01, "clean": True},
        ],
        "880003": [
            {"date": "20260102", "amt_share": 0.020, "leader_code": "000008", "clean": True},
            {"date": "20260103", "amt_share": 0.021, "leader_code": "000008", "clean": True},
            {"date": "20260104", "amt_share": 0.022, "leader_code": "000008", "clean": True},
            {"date": "20260105", "amt_share": 0.023, "leader_code": "000008", "clean": True},
            {"date": "20260106", "amt_share": 0.024, "leader_code": "000008", "clean": True},
        ],
        "880004": [
            {"date": "20260104", "amt_share": 0.065, "leader_code": "000099", "clean": True},
            {"date": "20260105", "amt_share": 0.066, "leader_code": "000098", "clean": True},
            {"date": "20260106", "amt_share": 0.064, "leader_code": "000097", "clean": True},
        ],
    }


def _assert_finite(value):
    if isinstance(value, dict):
        for item in value.values():
            _assert_finite(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _assert_finite(item)
    elif isinstance(value, float):
        assert math.isfinite(value), value


class TestResolveBoardUniverse(unittest.TestCase):
    def test_tiers_priority_and_full_coverage(self):
        tiers = {code: "active_core" for code in SECTOR_ROWS}
        universe = resolve_board_universe(_context(tiers=tiers), _supply())
        self.assertEqual(set(universe), set(tiers))
        self.assertEqual(len(universe), 5)

    def test_feature_merge_name_and_today_change(self):
        features = [
            SimpleNamespace(code="880001", name="半导体特征", today_change=2.5),
        ]
        tiers = {"880001": "active_core"}
        universe = resolve_board_universe(
            _context(tiers=tiers, features=features), _supply()
        )
        self.assertEqual(universe["880001"]["name"], "半导体特征")
        self.assertAlmostEqual(universe["880001"]["today_change"], 2.5)
        self.assertEqual(universe["880001"]["type"], "industry_t")

    def test_include_code_without_supply_row(self):
        tiers = {"889999": "dormant"}
        universe = resolve_board_universe(
            _context(tiers=tiers, features=[]), _supply()
        )
        self.assertIn("889999", universe)
        self.assertIsNone(universe["889999"]["supply"])
        self.assertEqual(universe["889999"]["name"], "889999")
        self.assertEqual(universe["889999"]["type"], "unknown")

    def test_fallback_to_supply_sector_types(self):
        supply = _supply(
            {
                "880001": {"name": "半导体", "type": "industry_t",
                           "turnover_share": 0.1, "turnover_share_20d": 0.1},
                "880003": {"name": "白酒", "type": "concept",
                           "turnover_share": 0.1, "turnover_share_20d": 0.1},
                "889900": {"name": "风格", "type": "style",
                           "turnover_share": 0.1, "turnover_share_20d": 0.1},
            }
        )
        with patch(
            "src.got.node2.sector_tiers.load_board_members_raw", return_value={}
        ), patch(
            "src.got.node2.sector_tiers.load_leaf_industry_codes", return_value=set()
        ), patch(
            "src.got.node2.sector_tiers.build_sector_tier_report",
            return_value=SimpleNamespace(tiers={}),
        ):
            universe = resolve_board_universe(
                _context(tiers={}, features=[]), supply
            )
        self.assertEqual(set(universe), {"880001", "880003"})

    def test_empty_tiers_uses_314_tier_report(self):
        supply = _taxonomy_supply()
        report = SimpleNamespace(
            tiers={f"88{i:04d}": "active_core" for i in range(314)}
        )
        members = {"880000": {"name": "板块0", "type": "concept", "codes": []}}
        leaf_codes = {"880000"}
        with patch(
            "src.got.node2.sector_tiers.load_board_members_raw",
            return_value=members,
        ), patch(
            "src.got.node2.sector_tiers.load_leaf_industry_codes",
            return_value=leaf_codes,
        ), patch(
            "src.got.node2.sector_tiers.build_sector_tier_report",
            return_value=report,
        ) as build:
            universe = resolve_board_universe(
                _context(tiers={}, features=[]), supply
            )
        self.assertEqual(len(universe), 314)
        self.assertEqual(set(universe), set(report.tiers))
        self.assertNotIn("770000", universe)
        args, _kwargs = build.call_args
        self.assertIs(args[0], supply["sectors"])
        self.assertIs(args[1], supply["stocks"])
        self.assertEqual(args[2], members)
        self.assertEqual(args[3], leaf_codes)

    def test_tier_report_exception_falls_back_to_supply_types(self):
        supply = _taxonomy_supply()
        with patch(
            "src.got.node2.sector_tiers.load_board_members_raw", return_value={}
        ), patch(
            "src.got.node2.sector_tiers.load_leaf_industry_codes", return_value=set()
        ), patch(
            "src.got.node2.sector_tiers.build_sector_tier_report",
            side_effect=OSError("tdx metadata missing"),
        ):
            universe = resolve_board_universe(
                _context(tiers={}, features=[]), supply
            )
        self.assertEqual(len(universe), 339)
        self.assertIn("770000", universe)


class TestLayer1Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.universe = resolve_board_universe(_context(), _supply())
        cls.layer1 = build_layer1_flow(cls.universe, _supply(), history=_history())

    def test_all_keys_and_finite(self):
        self.assertEqual(set(self.layer1), set(self.universe))
        for row in self.layer1.values():
            self.assertTrue(LAYER1_KEYS.issubset(set(row)))
        _assert_finite(self.layer1)
        _assert_finite(self.universe)

    def test_amt_share_pct60_and_ratio(self):
        row = self.layer1["880001"]
        self.assertAlmostEqual(row["amt_share"], 0.12)
        self.assertAlmostEqual(row["amt_share_pct_60d"], 0.95)
        self.assertAlmostEqual(row["amt_ratio_20d"], 1.2)
        self.assertAlmostEqual(row["board_ret"], 0.025)

    def test_history_delta_3d_and_5d(self):
        row = self.layer1["880001"]
        self.assertAlmostEqual(row["amt_share_delta_3d"], 0.015)
        self.assertAlmostEqual(row["amt_share_delta_5d"], 0.015)
        self.assertEqual(row["amt_share_delta_3d_basis"], "history")
        self.assertEqual(row["amt_share_delta_5d_basis"], "history")

    def test_history_window_sizes(self):
        row = self.layer1["880003"]
        self.assertAlmostEqual(
            row["amt_share_delta_3d"],
            0.05 - (0.022 + 0.023 + 0.024) / 3.0,
        )
        self.assertAlmostEqual(
            row["amt_share_delta_5d"],
            0.05 - (0.020 + 0.021 + 0.022 + 0.023 + 0.024) / 5.0,
        )

    def test_delta_baseline_fallback(self):
        row = self.layer1["880002"]
        self.assertAlmostEqual(row["amt_share_delta_3d"], -0.01)
        self.assertEqual(row["amt_share_delta_3d_basis"], "20d_baseline")
        self.assertEqual(row["amt_share_delta_5d_basis"], "20d_baseline")
        row = self.layer1["880005"]
        self.assertAlmostEqual(row["amt_share_delta_3d"], 0.0)

    def test_dirty_history_still_counts_for_share_delta(self):
        # clean=False 表示 THS 流向残缺，Layer 1 的 amt_share 来自 mootdx，仍可用。
        history = {
            "880001": [
                {"date": "20260105", "amt_share": 0.10, "clean": False},
            ]
        }
        layer1 = build_layer1_flow(self.universe, _supply(), history=history)
        self.assertAlmostEqual(layer1["880001"]["amt_share_delta_3d"], 0.02)
        self.assertEqual(
            layer1["880001"]["amt_share_delta_3d_basis"], "single_point"
        )
        self.assertEqual(layer1["880001"]["history_basis"], "single_point")
        self.assertEqual(layer1["880001"]["history_rows"], 1)

    def test_board_ret_members_median_fallback(self):
        universe = resolve_board_universe(_context(features=[]), _supply())
        layer1 = build_layer1_flow(universe, _supply(), history={})
        self.assertIsNone(universe["880001"]["today_change"])
        row = layer1["880001"]
        self.assertAlmostEqual(row["board_ret"], 0.01)
        self.assertEqual(row["board_ret_basis"], "members_median")
        self.assertEqual(row["board_ret_member_count"], 5)

    def test_missing_price_is_volume_only_tag(self):
        universe = {
            "889999": {
                "code": "889999",
                "name": "无价板块",
                "type": "concept",
                "supply": {
                    "turnover_share": 0.5,
                    "turnover_share_20d": 0.1,
                    "turnover_share_pct60": 0.4,
                },
                "today_change": None,
            }
        }
        supply = {"as_of": "2026-01-09", "sectors": {}, "stocks": {}}
        row = build_layer1_flow(universe, supply, history={})["889999"]
        self.assertIsNone(row["board_ret"])
        self.assertEqual(row["board_ret_basis"], "missing")
        self.assertEqual(row["pv_confirm_tag"], "missing_price")
        self.assertGreater(row["pv_confirm_score"], 0.15)

    def test_history_fields_single_point_and_stale_days(self):
        universe = resolve_board_universe(_context(), _supply())
        history = {
            "880001": [{"date": "2026-01-05", "amt_share": 0.10, "clean": True}]
        }
        row = build_layer1_flow(universe, _supply(), history=history)["880001"]
        self.assertEqual(row["history_rows"], 1)
        self.assertEqual(row["history_latest_date"], "2026-01-05")
        self.assertEqual(row["history_stale_days"], 4)
        self.assertEqual(row["history_basis"], "single_point")
        row = build_layer1_flow(
            universe, _supply(), history=history, as_of="2026-01-12"
        )["880001"]
        self.assertEqual(row["history_stale_days"], 7)

    def test_breadth_ex_top2_leader(self):
        row = self.layer1["880001"]
        self.assertAlmostEqual(row["up_breadth"], 0.6)
        self.assertAlmostEqual(row["ex_top2_median_ret"], 0.0)
        self.assertEqual(row["leader_code"], "000001")
        self.assertAlmostEqual(row["leader_ret"], 0.03)
        self.assertIs(row["leader_continuity_3d"], True)
        self.assertEqual(row["leader_continuity_basis"], "history")
        self.assertEqual(row["member_count"], 6)
        self.assertEqual(row["healthy_count"], 5)

    def test_leader_intraday_without_history(self):
        row = self.layer1["880002"]
        self.assertEqual(row["leader_code"], "000006")
        self.assertIs(row["leader_continuity_3d"], True)
        self.assertEqual(row["leader_continuity_basis"], "intraday")
        self.assertIsNone(row["ex_top2_median_ret"])
        self.assertAlmostEqual(row["up_breadth"], 0.5)

    def test_leader_continuity_history_mismatch(self):
        row = self.layer1["880004"]
        self.assertEqual(row["leader_code"], "000010")
        self.assertIs(row["leader_continuity_3d"], False)
        self.assertEqual(row["leader_continuity_basis"], "history")

    def test_pv_confirm_tags(self):
        self.assertAlmostEqual(
            self.layer1["880001"]["pv_confirm_score"],
            0.5 * 0.2 + 0.5 * (0.025 / 0.03),
            places=6,
        )
        self.assertEqual(self.layer1["880001"]["pv_confirm_tag"], "aligned")
        self.assertEqual(self.layer1["880004"]["pv_confirm_tag"], "distribution")
        self.assertAlmostEqual(
            self.layer1["880004"]["pv_confirm_score"], -0.208333, places=6
        )
        self.assertEqual(self.layer1["880002"]["pv_confirm_tag"], "weak")
        self.assertEqual(self.layer1["880005"]["pv_confirm_tag"], "mixed")

    def test_missing_supply_no_nan(self):
        tiers = {f"8899{i:02d}": "dormant" for i in range(20)}
        universe = resolve_board_universe(
            _context(tiers=tiers, features=[]), _supply()
        )
        layer1 = build_layer1_flow(universe, _supply(), history={})
        self.assertEqual(len(layer1), 20)
        for row in layer1.values():
            self.assertTrue(LAYER1_KEYS.issubset(set(row)))
            self.assertIsNone(row["amt_share"])
            self.assertIsNone(row["pv_confirm_score"])
            self.assertIs(row["data_available"], False)
        _assert_finite(layer1)

    def test_314_coverage(self):
        tiers = {f"88{i:04d}": "active_core" for i in range(314)}
        universe = resolve_board_universe(
            _context(tiers=tiers, features=[]), _supply()
        )
        layer1 = build_layer1_flow(universe, _supply(), history={})
        self.assertEqual(len(universe), 314)
        self.assertEqual(len(layer1), 314)
        for code in tiers:
            self.assertIn(code, layer1)
            self.assertTrue(LAYER1_KEYS.issubset(set(layer1[code])))


class TestMigrationSummary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.universe = resolve_board_universe(_context(), _supply())
        cls.layer1 = build_layer1_flow(cls.universe, _supply(), history=_history())
        cls.summary = build_migration_summary(cls.universe, cls.layer1)

    def test_leaf_industry_ranking(self):
        inflow = self.summary["top_inflow"]
        outflow = self.summary["top_outflow"]
        self.assertEqual(inflow[0]["code"], "880001")
        self.assertAlmostEqual(inflow[0]["delta_5d"], 0.015)
        self.assertEqual([item["code"] for item in outflow], ["880002"])
        self.assertAlmostEqual(outflow[0]["delta_3d"], -0.01)
        self.assertNotIn("880005", [item["code"] for item in inflow])
        self.assertNotIn("880005", [item["code"] for item in outflow])
        self.assertEqual(
            set(inflow[0]), {"code", "name", "delta_3d", "delta_5d", "amt_share"}
        )
        self.assertEqual(
            self.summary["top_inflow_industries"], self.summary["top_inflow"]
        )

    def test_leaf_override(self):
        summary = build_migration_summary(
            self.universe, self.layer1, leaf_industry_codes={"880003"}
        )
        self.assertEqual([item["code"] for item in summary["top_inflow"]], ["880003"])
        self.assertEqual(summary["top_outflow"], [])
        self.assertEqual(summary["coverage"]["leaf_industries"], 1)

    def test_style_tilt_and_coverage(self):
        style = self.summary["style_tilt"]
        self.assertAlmostEqual(style["科技成长"], 0.015)
        self.assertAlmostEqual(style["顺周期"], -0.01)
        self.assertAlmostEqual(style["防御红利"], 0.0)
        self.assertEqual(style["label"], "科技成长")
        coverage = self.summary["coverage"]
        self.assertEqual(coverage["universe"], 5)
        self.assertEqual(coverage["leaf_industries"], 3)
        self.assertEqual(coverage["leaf_with_delta"], 3)
        self.assertEqual(coverage["with_delta_3d"], 5)
        self.assertEqual(coverage["with_amt_share"], 5)
        self.assertEqual(coverage["style_matched"], 3)
        _assert_finite(self.summary)


class TestLoadBoardStateHistory(unittest.TestCase):
    def _write(self, root: Path, date_str: str, payload: dict) -> None:
        day = root / date_str
        day.mkdir(parents=True, exist_ok=True)
        with open(day / "capital.json", "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)

    @staticmethod
    def _payload(share=0.1, status="normal", blocked=False):
        return {
            "status": status,
            "data_quality_metrics": {"zscore_blocked": blocked},
            "board_capital_state": {
                "880001": {
                    "layer1_flow": {
                        "amt_share": share,
                        "leader_code": "000001",
                        "leader_ret": 0.03,
                    },
                    "layer2_game": {"margin_balance": 5.0},
                    "layer3_netflow": {"flow_ratio": 0.2},
                }
            },
        }

    def test_reads_skips_dirty_and_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root, "20260105", self._payload(0.10))
            self._write(root, "20260106", self._payload(0.11, status="degraded_industry_only"))
            self._write(root, "20260107", self._payload(0.12, blocked=True))
            self._write(root, "20260108", self._payload(0.13, status="failed"))
            self._write(root, "20260109", {"status": "normal", "board_capital_state": {}})
            hist = load_board_state_history(
                ["880001", "880002"], days=6, archive_dir=root
            )
        self.assertEqual(
            [row["date"] for row in hist["880001"]],
            ["20260105", "20260106", "20260107"],
        )
        self.assertEqual([row["clean"] for row in hist["880001"]], [True, False, False])
        self.assertEqual(hist["880002"], [])
        first = hist["880001"][0]
        self.assertAlmostEqual(first["amt_share"], 0.10)
        self.assertEqual(first["leader_code"], "000001")
        self.assertAlmostEqual(first["leader_ret"], 0.03)
        self.assertAlmostEqual(first["margin_balance"], 5.0)
        self.assertAlmostEqual(first["flow_ratio"], 0.2)
        self.assertIsNone(first["capital_phase"])
        self.assertIsNone(first["position_game_tag"])

    def test_exposes_capital_phase_and_position_game_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with_phase = self._payload(0.10)
            state = with_phase["board_capital_state"]["880001"]
            state["capital_phase"] = "confirming"
            state["layer2_game"]["position_game_tag"] = "inst_led"
            self._write(root, "20260105", with_phase)
            self._write(root, "20260106", self._payload(0.11))
            hist = load_board_state_history(["880001"], days=6, archive_dir=root)
        first, second = hist["880001"]
        self.assertEqual(first["capital_phase"], "confirming")
        self.assertEqual(first["position_game_tag"], "inst_led")
        self.assertIsNone(second["capital_phase"])
        self.assertIsNone(second["position_game_tag"])

    def test_days_limit_keeps_latest_ascending(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root, "20260105", self._payload(0.10))
            self._write(root, "20260106", self._payload(0.11))
            self._write(root, "20260107", self._payload(0.12))
            hist = load_board_state_history(["880001"], days=2, archive_dir=root)
        self.assertEqual([row["date"] for row in hist["880001"]], ["20260106", "20260107"])

    def test_explicit_date_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root, "20260105", self._payload(0.10))
            hist = load_board_state_history(
                ["880001"], days=6, archive_dir=root / "20260105"
            )
        self.assertEqual([row["date"] for row in hist["880001"]], ["20260105"])

    def test_empty_and_invalid_days(self):
        self.assertEqual(load_board_state_history([], days=6), {})
        self.assertEqual(
            load_board_state_history(["880001"], days=0, archive_dir=Path(tempfile.gettempdir())),
            {"880001": []},
        )

    def test_default_days_remains_six(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i in range(8):
                self._write(root, f"202602{i + 1:02d}", self._payload(0.10 + i * 0.001))
            hist = load_board_state_history(["880001"], archive_dir=root)
        self.assertEqual(
            [row["date"] for row in hist["880001"]],
            ["20260203", "20260204", "20260205", "20260206", "20260207", "20260208"],
        )


class TestLayer3ZscoreHistoryWindow(unittest.TestCase):
    """Node 3 v2.0 Layer 3：cross-day z-score 使用最多 20 个干净历史观测 + 当日。"""

    BOARD = "880491"
    BOARD_NAME = "算力"
    MARKET_TOTAL = 1.0e12
    AMT_SHARE = 0.05
    CURRENT_NET = 7.0  # flow_ratio = 7 / (0.05 * 1e12 / 1e8) = 0.014
    CURRENT_RATIO = 0.014

    def _write(self, root: Path, date_str: str, flow_ratio: float, *, clean: bool = True) -> None:
        day = root / date_str
        day.mkdir(parents=True, exist_ok=True)
        payload = {
            "status": "normal" if clean else "degraded_industry_only",
            "data_quality_metrics": {"zscore_blocked": not clean},
            "board_capital_state": {
                self.BOARD: {
                    "layer1_flow": {"amt_share": self.AMT_SHARE},
                    "layer2_game": {},
                    "layer3_netflow": {"flow_ratio": flow_ratio},
                }
            },
        }
        with open(day / "capital.json", "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)

    def _load(self, root: Path, *, days: int) -> list[dict]:
        return load_board_state_history(
            [self.BOARD], days=days, archive_dir=root
        )[self.BOARD]

    def _layer3(self, history: list[dict]) -> dict:
        universe = {
            self.BOARD: {
                "code": self.BOARD,
                "name": self.BOARD_NAME,
                "type": "concept",
                "supply": None,
                "today_change": 0.5,
            }
        }
        return build_layer3_netflow(
            universe,
            {self.BOARD_NAME: self.CURRENT_NET},
            layer1={
                self.BOARD: {
                    "amt_share": self.AMT_SHARE,
                    "amt_share_pct_60d": 0.5,
                    "board_ret": 0.02,
                }
            },
            gates={"concept_ok": True, "zscore_blocked": False},
            history={self.BOARD: history},
            market_amount_total=self.MARKET_TOTAL,
        )[self.BOARD]

    @staticmethod
    def _expected_zscore(history_ratios: list[float], current: float) -> float:
        observations = list(history_ratios) + [current]
        mean = sum(observations) / len(observations)
        variance = sum((value - mean) ** 2 for value in observations) / (
            len(observations) - 1
        )
        return round((current - mean) / math.sqrt(variance), 4)

    def test_twenty_clean_history_days_plus_current(self):
        ratios = [round(0.01 * (i + 1), 4) for i in range(20)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i, ratio in enumerate(ratios, start=1):
                self._write(root, f"202601{i:02d}", ratio)
            history = self._load(root, days=V2_HISTORY_DAYS)
            row = self._layer3(history)
        self.assertEqual(len(history), 20)
        self.assertEqual(row["zscore_20d_n"], 21)
        self.assertFalse(row["warmup"])
        self.assertAlmostEqual(
            row["zscore_20d"],
            self._expected_zscore(ratios, self.CURRENT_RATIO),
            places=4,
        )
        _assert_finite(row)

    def test_dirty_days_excluded_from_clean_zscore(self):
        clean_ratios = [round(0.01 * (i + 1), 4) for i in range(20)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i, ratio in enumerate(clean_ratios, start=1):
                self._write(root, f"202601{i:02d}", ratio)
            for i in range(5):
                self._write(root, f"202601{21 + i:02d}", 9.0, clean=False)
            history = self._load(root, days=V2_HISTORY_DAYS)
            row = self._layer3(history)
        self.assertEqual(sum(1 for item in history if not item["clean"]), 5)
        self.assertEqual(row["zscore_20d_n"], 21)
        self.assertFalse(row["warmup"])
        self.assertAlmostEqual(
            row["zscore_20d"],
            self._expected_zscore(clean_ratios, self.CURRENT_RATIO),
            places=4,
        )
        _assert_finite(row)

    def test_fewer_than_five_clean_observations_stays_warmup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i, ratio in enumerate((0.01, 0.02, 0.03), start=1):
                self._write(root, f"202601{i:02d}", ratio)
            for i in range(2):
                self._write(root, f"202601{4 + i:02d}", 9.0, clean=False)
            history = self._load(root, days=V2_HISTORY_DAYS)
            row = self._layer3(history)
        # 3 个干净历史 + 当日 = 4 < ZSCORE_MIN_OBS(5)
        self.assertEqual(row["zscore_20d_n"], 4)
        self.assertIsNone(row["zscore_20d"])
        self.assertTrue(row["warmup"])

    def test_more_than_twenty_clean_days_caps_at_latest_twenty(self):
        ratios = [round(0.01 * (i + 1), 4) for i in range(25)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i, ratio in enumerate(ratios, start=1):
                self._write(root, f"202601{i:02d}", ratio)
            history = self._load(root, days=V2_HISTORY_DAYS)
            row = self._layer3(history)
        self.assertEqual(len(history), 25)
        self.assertEqual(row["zscore_20d_n"], ZSCORE_HISTORY_DAYS + 1)
        self.assertAlmostEqual(
            row["zscore_20d"],
            self._expected_zscore(ratios[-ZSCORE_HISTORY_DAYS:], self.CURRENT_RATIO),
            places=4,
        )


if __name__ == "__main__":
    unittest.main()
