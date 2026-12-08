# -*- coding: utf-8 -*-
"""Node 3 v2.0 Layer 2 单元测试：多主体博弈矩阵（position_game）。

覆盖：
1. 314 板块全覆盖 + LAYER2 精确键集
2. 五种 position_game_tag 分支
3. 大宗折溢率小数/百分数双口径
4. 两融 1d/3d 增速与历史基准
5. boards_by_code 优先与个股明细补全
6. 缺失板块 data_available=False、无 NaN/Infinity、确定性排序
"""

from __future__ import annotations

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.got.node3.position_game import build_layer2_game  # noqa: E402

LAYER2_KEYS = {
    "position_game_tag",
    "inst_net_buy_count",
    "inst_net_buy_amt",
    "inst_net_sell_flag",
    "inst_net_sell_count",
    "institution_net",
    "hot_money_board_count",
    "hot_money_concentration",
    "hot_money_net",
    "margin_growth_1d",
    "margin_growth_3d",
    "margin_balance",
    "margin_net",
    "block_trade_discount_amt",
    "block_trade_count",
    "block_trade_discount_alert",
    "position_date",
    "flow_layer_date",
    "stocks",
    "data_available",
}


def _board_code(index: int) -> str:
    return f"88{index:04d}"


def make_universe(size: int = 314) -> dict[str, dict]:
    return {
        _board_code(index): {
            "code": _board_code(index),
            "name": f"测试板块{index}",
            "type": "industry_t" if index <= 108 else "concept",
            "supply": {},
            "today_change": 0.0,
        }
        for index in range(1, size + 1)
    }


def make_position(
    stocks: dict[str, dict] | None = None,
    boards_by_code: dict[str, dict] | None = None,
) -> dict:
    return {
        "stocks": stocks or {},
        "boards_by_code": boards_by_code or {},
        "alignment": {
            "position_date": "2026-12-04",
            "flow_layer_date": "2026-12-05",
        },
        "as_of": {"leverage": "2026-12-04"},
    }


def make_supply(mapping: dict[str, list[str]]) -> dict:
    stocks = {
        code: {
            "code": code,
            "name": f"股票{code}",
            "board_codes": list(boards),
            "boards": [f"板块{board}" for board in boards],
            "is_healthy_tradeable": True,
        }
        for code, boards in mapping.items()
    }
    return {"stocks": stocks, "sectors": {}, "macro": {}}


class TestLayer2Contract(unittest.TestCase):
    def test_emits_all_314_boards_with_exact_keys(self) -> None:
        universe = make_universe(314)
        position = make_position()
        supply = make_supply({"000001": [_board_code(1)]})

        result = build_layer2_game(universe, position, supply)

        self.assertEqual(len(result), 314)
        self.assertEqual(list(result), sorted(universe))
        for board_code, row in result.items():
            self.assertEqual(set(row), LAYER2_KEYS, board_code)

    def test_board_without_position_key_is_unavailable(self) -> None:
        universe = make_universe(314)
        position = make_position()
        supply = make_supply({"000001": [_board_code(1)]})

        result = build_layer2_game(universe, position, supply)
        empty = result[_board_code(314)]

        self.assertFalse(empty["data_available"])
        self.assertEqual(empty["position_game_tag"], "neutral")
        self.assertEqual(empty["stocks"], 0)

    def test_dates_come_from_alignment(self) -> None:
        result = build_layer2_game(make_universe(314), make_position(), make_supply({}))
        row = result[_board_code(1)]

        self.assertEqual(row["position_date"], "2026-12-04")
        self.assertEqual(row["flow_layer_date"], "2026-12-05")

    def test_deterministic_repeat(self) -> None:
        universe = make_universe(314)
        position = make_position(
            stocks={"000001": {"institution": {"net": 1.0, "buy_seats": 1, "sell_seats": 0}}}
        )
        supply = make_supply({"000001": [_board_code(1)]})

        first = build_layer2_game(universe, position, supply)
        second = build_layer2_game(universe, position, supply)

        self.assertEqual(first, second)
        self.assertEqual(list(first), sorted(first))


class TestGameTags(unittest.TestCase):
    def test_margin_chasing_risk(self) -> None:
        code = _board_code(1)
        position = make_position(
            stocks={
                "000001": {
                    "leverage": {"balance": 100.0, "net": 4.0},
                    "institution": {
                        "net": -1.0,
                        "buy_seats": 1,
                        "sell_seats": 3,
                    },
                }
            }
        )
        supply = make_supply({"000001": [code]})

        row = build_layer2_game(make_universe(314), position, supply)[code]

        self.assertEqual(row["position_game_tag"], "margin_chasing_risk")
        self.assertAlmostEqual(row["margin_growth_1d"], 0.04, places=6)
        self.assertTrue(row["inst_net_sell_flag"])

    def test_inst_led(self) -> None:
        code = _board_code(2)
        position = make_position(
            stocks={
                "000002": {"institution": {"net": 1.0, "buy_seats": 2, "sell_seats": 0}},
                "000003": {"institution": {"net": 1.5, "buy_seats": 2, "sell_seats": 0}},
            }
        )
        supply = make_supply({"000002": [code], "000003": [code]})

        row = build_layer2_game(make_universe(314), position, supply)[code]

        self.assertEqual(row["position_game_tag"], "inst_led")
        self.assertEqual(row["inst_net_buy_count"], 2)
        self.assertAlmostEqual(row["inst_net_buy_amt"], 2.5, places=6)
        self.assertAlmostEqual(row["institution_net"], 2.5, places=6)

    def test_mixed_resonance(self) -> None:
        code = _board_code(3)
        position = make_position(
            stocks={
                "000004": {
                    "institution": {"net": 1.0, "buy_seats": 1, "sell_seats": 0},
                    "leverage": {"balance": 100.0, "net": 1.0},
                },
                "000005": {"hot_money": {"net": 2.0, "lhb_net": 2.0, "reason_count": 1}},
            }
        )
        supply = make_supply({"000004": [code], "000005": [code]})

        row = build_layer2_game(make_universe(314), position, supply)[code]

        self.assertEqual(row["position_game_tag"], "mixed_resonance")
        self.assertEqual(row["inst_net_buy_count"], 1)
        self.assertAlmostEqual(row["hot_money_net"], 2.0, places=6)
        self.assertAlmostEqual(row["margin_growth_1d"], 0.01, places=6)

    def test_hot_money_relay_and_concentration(self) -> None:
        code = _board_code(4)
        position = make_position(
            stocks={
                "000006": {"hot_money": {"net": 2.0}},
                "000007": {"hot_money": {"net": 1.0}},
            }
        )
        supply = make_supply({"000006": [code], "000007": [code]})

        row = build_layer2_game(make_universe(314), position, supply)[code]

        self.assertEqual(row["position_game_tag"], "hot_money_relay")
        self.assertEqual(row["hot_money_board_count"], 2)
        self.assertAlmostEqual(row["hot_money_concentration"], 2.0 / 3.0, places=6)

    def test_neutral(self) -> None:
        code = _board_code(5)
        position = make_position(
            stocks={"000008": {"leverage": {"balance": 100.0, "net": -1.0}}}
        )
        supply = make_supply({"000008": [code]})

        row = build_layer2_game(make_universe(314), position, supply)[code]

        self.assertEqual(row["position_game_tag"], "neutral")
        self.assertAlmostEqual(row["margin_growth_1d"], -0.01, places=6)


class TestSellFlag(unittest.TestCase):
    def _row(self, code: str, slot: dict) -> dict:
        position = make_position(stocks={"000010": slot})
        supply = make_supply({"000010": [code]})
        return build_layer2_game(make_universe(314), position, supply)[code]

    def test_net_sell_at_threshold_flags(self) -> None:
        row = self._row(
            _board_code(10),
            {"institution": {"net": -0.5, "buy_seats": 1, "sell_seats": 0}},
        )
        self.assertTrue(row["inst_net_sell_flag"])
        self.assertEqual(row["inst_net_sell_count"], 1)

    def test_seat_imbalance_flags(self) -> None:
        row = self._row(
            _board_code(11),
            {"institution": {"net": -0.2, "buy_seats": 1, "sell_seats": 5}},
        )
        self.assertTrue(row["inst_net_sell_flag"])

    def test_small_net_sell_without_imbalance_does_not_flag(self) -> None:
        row = self._row(
            _board_code(12),
            {"institution": {"net": -0.2, "buy_seats": 5, "sell_seats": 1}},
        )
        self.assertFalse(row["inst_net_sell_flag"])
        self.assertEqual(row["inst_net_sell_count"], 1)


class TestMargins(unittest.TestCase):
    def test_growth_3d_uses_three_back_history(self) -> None:
        code = _board_code(20)
        position = make_position(
            stocks={"000020": {"leverage": {"balance": 110.0, "net": 0.0}}}
        )
        supply = make_supply({"000020": [code]})
        history = {
            code: [
                {"date": "20261201", "margin_balance": 90.0},
                {"date": "20261202", "margin_balance": 95.0},
                {"date": "20261203", "margin_balance": 100.0},
                {"date": "20261204", "margin_balance": 110.0},
            ]
        }

        row = build_layer2_game(make_universe(314), position, supply, history=history)[code]

        # position_date=2026-12-04 的当日条目被剔除；3 个交易日前 = 12-01 的 90
        self.assertAlmostEqual(row["margin_growth_3d"], 110.0 / 90.0 - 1.0, places=6)

    def test_growth_3d_none_when_history_short(self) -> None:
        code = _board_code(21)
        position = make_position(
            stocks={"000021": {"leverage": {"balance": 110.0, "net": 0.0}}}
        )
        supply = make_supply({"000021": [code]})
        history = {code: [{"date": "20261203", "margin_balance": 100.0}]}

        row = build_layer2_game(make_universe(314), position, supply, history=history)[code]

        self.assertIsNone(row["margin_growth_3d"])

    def test_growth_1d_none_when_balance_zero(self) -> None:
        code = _board_code(22)
        position = make_position(
            stocks={"000022": {"leverage": {"balance": 0.0, "net": 1.0}}}
        )
        supply = make_supply({"000022": [code]})

        row = build_layer2_game(make_universe(314), position, supply)[code]

        self.assertIsNone(row["margin_growth_1d"])


class TestBlockTrade(unittest.TestCase):
    def test_discount_fraction_and_percent_units(self) -> None:
        code = _board_code(30)
        position = make_position(
            stocks={
                # 小数口径 -0.05 == 折价 5%
                "000030": {"block_trade": {"amount": 2.0, "discount": -0.05, "deals": 3}},
                # 百分数口径 -6.0
                "000031": {"block_trade": {"amount": 1.0, "discount": -6.0, "deals": 2}},
                # 折价 4%：不计入高折价
                "000032": {"block_trade": {"amount": 5.0, "discount": -4.0, "deals": 10}},
            }
        )
        supply = make_supply(
            {"000030": [code], "000031": [code], "000032": [code]}
        )

        row = build_layer2_game(make_universe(314), position, supply)[code]

        self.assertAlmostEqual(row["block_trade_discount_amt"], 3.0, places=6)
        self.assertEqual(row["block_trade_count"], 15)
        self.assertTrue(row["block_trade_discount_alert"])

    def test_no_high_discount_no_alert(self) -> None:
        code = _board_code(31)
        position = make_position(
            stocks={"000033": {"block_trade": {"amount": 5.0, "discount": -4.0, "deals": 1}}}
        )
        supply = make_supply({"000033": [code]})

        row = build_layer2_game(make_universe(314), position, supply)[code]

        self.assertAlmostEqual(row["block_trade_discount_amt"], 0.0, places=6)
        self.assertFalse(row["block_trade_discount_alert"])


class TestBoardsByCode(unittest.TestCase):
    def test_prefers_aggregate_row(self) -> None:
        code = _board_code(40)
        boards_by_code = {
            code: {
                "stocks": 3,
                "leverage_net": 5.0,
                "leverage_balance": 500.0,
                "institution_net": 2.0,
                "institution_buy_count": 2,
                "institution_buy_amt": 2.5,
                "institution_sell_count": 0,
                "institution_sell_amt": 0.0,
                "hot_money_net": 1.0,
                "hot_money_count": 1,
                "block_trade_amount": 8.0,
                "block_trade_discount_amt": 0.5,
                "block_trade_count": 4,
            }
        }
        position = make_position(stocks={}, boards_by_code=boards_by_code)
        supply = make_supply({"999999": [_board_code(100)]})

        row = build_layer2_game(make_universe(314), position, supply)[code]

        self.assertTrue(row["data_available"])
        self.assertEqual(row["stocks"], 3)
        self.assertEqual(row["position_game_tag"], "inst_led")
        self.assertEqual(row["inst_net_buy_count"], 2)
        self.assertAlmostEqual(row["inst_net_buy_amt"], 2.5, places=6)
        self.assertAlmostEqual(row["margin_growth_1d"], 0.01, places=6)
        self.assertAlmostEqual(row["hot_money_net"], 1.0, places=6)
        self.assertEqual(row["block_trade_count"], 4)
        self.assertAlmostEqual(row["block_trade_discount_amt"], 0.5, places=6)
        self.assertTrue(row["block_trade_discount_alert"])

    def test_missing_row_fields_completed_from_members(self) -> None:
        code = _board_code(41)
        position = make_position(
            stocks={
                "000041": {"institution": {"net": 1.0, "buy_seats": 1, "sell_seats": 0}},
                "000042": {"institution": {"net": 2.0, "buy_seats": 1, "sell_seats": 0}},
            },
            boards_by_code={code: {"stocks": 2, "institution_net": 3.0}},
        )
        supply = make_supply({"000041": [code], "000042": [code]})

        row = build_layer2_game(make_universe(314), position, supply)[code]

        self.assertEqual(row["position_game_tag"], "inst_led")
        self.assertEqual(row["inst_net_buy_count"], 2)
        self.assertAlmostEqual(row["inst_net_buy_amt"], 3.0, places=6)
        self.assertAlmostEqual(row["institution_net"], 3.0, places=6)


class TestFiniteOutput(unittest.TestCase):
    def test_nan_and_infinity_are_normalized(self) -> None:
        code = _board_code(50)
        position = make_position(
            stocks={
                "000050": {
                    "leverage": {"balance": float("nan"), "net": float("inf")},
                    "institution": {"net": float("nan"), "buy_seats": 1, "sell_seats": 0},
                    "hot_money": {"net": float("inf")},
                    "block_trade": {"amount": float("nan"), "discount": -0.05, "deals": 1},
                }
            }
        )
        supply = make_supply({"000050": [code]})

        row = build_layer2_game(make_universe(314), position, supply)[code]

        for key, value in row.items():
            if isinstance(value, float):
                self.assertTrue(math.isfinite(value), f"{key} not finite: {value}")
            if isinstance(value, str):
                self.assertNotIn("nan", value.lower(), key)
                self.assertNotIn("inf", value.lower(), key)


if __name__ == "__main__":
    unittest.main()
