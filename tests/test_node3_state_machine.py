# -*- coding: utf-8 -*-
"""Node 3 v2.0 状态机 / 语义卡 / 持仓告警单测（零网络）。"""

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.got.node3.state_machine import (  # noqa: E402
    build_board_states,
    build_holdings_alerts,
    build_semantic_card,
)

STATE_KEYS = {
    "board_code",
    "board_name",
    "capital_phase",
    "phase_note",
    "phase_dwell_days",
    "phase_path",
    "phase_transition",
    "game_realization",
    "layer1_flow",
    "layer2_game",
    "layer3_netflow",
    "semantic_card",
}

ALERT_KEYS = {
    "symbol",
    "name",
    "board_code",
    "board_name",
    "trigger",
    "severity",
    "detail",
}


def _universe(count=314):
    return {
        f"88{i:04d}": {"code": f"88{i:04d}", "name": f"板块{i}", "type": "concept"}
        for i in range(count)
    }


def _state(phase="silent", name="板块0", divergence=None):
    return {
        "board_code": "88" + "0" * 4,
        "board_name": name,
        "capital_phase": phase,
        "layer1_flow": {},
        "layer2_game": {},
        "layer3_netflow": {"divergence_tag": divergence} if divergence else {},
        "semantic_card": "",
    }


class TestBuildBoardStates(unittest.TestCase):
    def test_emits_every_universe_code(self):
        universe = _universe(314)
        states = build_board_states(universe, {}, {}, {})
        self.assertEqual(len(states), 314)
        self.assertEqual(set(states), set(universe))
        for code, state in states.items():
            self.assertEqual(set(state), STATE_KEYS)
            self.assertEqual(state["board_code"], code)
            self.assertEqual(state["board_name"], universe[code]["name"])
            self.assertEqual(state["capital_phase"], "silent")
            self.assertEqual(state["phase_dwell_days"], 1)
            self.assertEqual(
                state["phase_path"], [{"date": None, "phase": "silent"}]
            )
            self.assertEqual(state["phase_transition"], "steady")
            realization = state["game_realization"]
            self.assertEqual(realization["status"], "missing")
            self.assertIsNone(realization["realized"])
            self.assertIsNone(realization["yesterday_game_tag"])
            self.assertIsNone(realization["date"])
            self.assertIsNone(realization["expectation"])
            self.assertIsNone(realization["today_flow_ratio"])
            self.assertIsNone(realization["today_board_ret"])
            self.assertEqual(state["layer1_flow"], {})
            self.assertEqual(state["layer2_game"], {})
            self.assertEqual(state["layer3_netflow"], {})
            self.assertIsInstance(state["semantic_card"], str)
            self.assertTrue(state["semantic_card"])

    def test_embeds_supplied_layer_dicts(self):
        universe = {"880001": {"code": "880001", "name": "半导体", "type": "concept"}}
        l1 = {"880001": {"amt_share_delta_3d": 0.01, "amt_share_pct_60d": 0.5}}
        l2 = {"880001": {"position_game_tag": "inst_led"}}
        l3 = {"880001": {"zscore_20d": 1.2}}
        state = build_board_states(universe, l1, l2, l3)["880001"]
        self.assertEqual(state["layer1_flow"], l1["880001"])
        self.assertEqual(state["layer2_game"], l2["880001"])
        self.assertEqual(state["layer3_netflow"], l3["880001"])

    def test_climax_beats_all(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_pct_60d": 0.95,
                "amt_ratio_20d": 1.5,
                "amt_share_delta_3d": -0.02,
                "up_breadth": 0.3,
                "board_ret": 0.01,
                "leader_continuity_3d": False,
            }
        }
        l2 = {"880001": {"position_game_tag": "margin_chasing_risk"}}
        l3 = {"880001": {"divergence_tag": "distributing"}}
        state = build_board_states(universe, l1, l2, l3)["880001"]
        self.assertEqual(state["capital_phase"], "climax")
        self.assertIsNone(state["phase_note"])

    def test_climax_via_margin_chasing_tag(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_pct_60d": 0.91,
                "amt_ratio_20d": 1.0,
                "board_ret": 0.01,
            }
        }
        l2 = {"880001": {"position_game_tag": "margin_chasing_risk"}}
        state = build_board_states(universe, l1, l2, {})["880001"]
        self.assertEqual(state["capital_phase"], "climax")

    def test_climax_direction_failure_returns_fading(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_pct_60d": 0.95,
                "amt_ratio_20d": 1.5,
                "up_breadth": 0.3,
                "board_ret": -0.02,
            }
        }
        l2 = {"880001": {"position_game_tag": "margin_chasing_risk"}}
        state = build_board_states(universe, l1, l2, {})["880001"]
        self.assertEqual(state["capital_phase"], "fading")
        self.assertEqual(state["phase_note"], "distribution_climax")
        self.assertIn("派发", state["semantic_card"])

    def test_fading_leader_break(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "leader_continuity_3d": False,
                "amt_share_delta_3d": -0.01,
                "up_breadth": 0.6,
                "amt_share_pct_60d": 0.5,
            }
        }
        state = build_board_states(universe, l1, {}, {})["880001"]
        self.assertEqual(state["capital_phase"], "fading")

    def test_fading_distributing_divergence_only(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l3 = {"880001": {"divergence_tag": "distributing", "zscore_20d": -1.2}}
        state = build_board_states(universe, {}, {}, l3)["880001"]
        self.assertEqual(state["capital_phase"], "fading")

    def test_fading_outflow_with_weak_breadth(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {"880001": {"amt_share_delta_3d": -0.005, "up_breadth": 0.44}}
        state = build_board_states(universe, l1, {}, {})["880001"]
        self.assertEqual(state["capital_phase"], "fading")

    def test_fading_beats_confirming_when_diverging(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_delta_3d": 0.02,
                "pv_confirm_score": 0.4,
                "up_breadth": 0.7,
                "ex_top2_median_ret": 0.02,
                "leader_continuity_3d": True,
                "amt_share_pct_60d": 0.6,
            }
        }
        l3 = {"880001": {"divergence_tag": "distributing"}}
        state = build_board_states(universe, l1, {}, l3)["880001"]
        self.assertEqual(state["capital_phase"], "fading")

    def test_confirming(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_delta_3d": 0.01,
                "pv_confirm_score": 0.3,
                "board_ret": 0.01,
                "up_breadth": 0.68,
                "ex_top2_median_ret": 0.018,
                "leader_continuity_3d": True,
                "amt_share_pct_60d": 0.72,
            }
        }
        l2 = {"880001": {"position_game_tag": "inst_led"}}
        state = build_board_states(universe, l1, l2, {})["880001"]
        self.assertEqual(state["capital_phase"], "confirming")

    def test_confirming_allows_unknown_leader(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_delta_3d": 0.01,
                "pv_confirm_score": 0.2,
                "board_ret": 0.01,
                "up_breadth": 0.56,
                "ex_top2_median_ret": 0.001,
                "amt_share_pct_60d": 0.5,
            }
        }
        state = build_board_states(universe, l1, {}, {})["880001"]
        self.assertEqual(state["capital_phase"], "confirming")

    def test_confirming_requires_price(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_delta_3d": 0.01,
                "pv_confirm_score": 0.3,
                "pv_confirm_tag": "missing_price",
                "up_breadth": 0.68,
                "ex_top2_median_ret": 0.018,
                "leader_continuity_3d": True,
                "amt_share_pct_60d": 0.5,
            }
        }
        state = build_board_states(universe, l1, {}, {})["880001"]
        self.assertNotEqual(state["capital_phase"], "confirming")

    def test_confirming_requires_non_negative_ex_top2(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_delta_3d": 0.01,
                "pv_confirm_score": 0.3,
                "board_ret": 0.01,
                "up_breadth": 0.6,
                "ex_top2_median_ret": -0.001,
                "leader_continuity_3d": True,
                "amt_share_pct_60d": 0.5,
            }
        }
        state = build_board_states(universe, l1, {}, {})["880001"]
        self.assertNotEqual(state["capital_phase"], "confirming")

    def test_confirming_allows_high_pct60_without_volume_expansion(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_delta_3d": 0.01,
                "amt_share_pct_60d": 0.983,
                "amt_ratio_20d": 1.193,
                "pv_confirm_score": 0.3,
                "board_ret": 0.01,
                "up_breadth": 0.68,
                "ex_top2_median_ret": 0.018,
                "leader_continuity_3d": True,
            }
        }
        state = build_board_states(universe, l1, {}, {})["880001"]
        self.assertEqual(state["capital_phase"], "confirming")

    def test_high_pct60_with_volume_expansion_stays_climax_or_fading(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        base = {
            "amt_share_delta_3d": 0.01,
            "amt_share_pct_60d": 0.983,
            "amt_ratio_20d": 1.5,
            "pv_confirm_score": 0.3,
            "board_ret": 0.01,
            "up_breadth": 0.68,
            "ex_top2_median_ret": 0.018,
            "leader_continuity_3d": True,
        }
        state = build_board_states(universe, {"880001": base}, {}, {})["880001"]
        self.assertEqual(state["capital_phase"], "climax")
        failing = dict(base, board_ret=-0.02, up_breadth=0.3)
        state = build_board_states(universe, {"880001": failing}, {}, {})["880001"]
        self.assertEqual(state["capital_phase"], "fading")

    def test_high_pct60_missing_ratio_stays_silent(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_delta_3d": 0.01,
                "amt_share_pct_60d": 0.983,
                "pv_confirm_score": 0.3,
                "board_ret": 0.01,
                "up_breadth": 0.68,
                "ex_top2_median_ret": 0.018,
                "leader_continuity_3d": True,
            }
        }
        state = build_board_states(universe, l1, {}, {})["880001"]
        self.assertEqual(state["capital_phase"], "silent")

    def test_confirming_high_pct60_leader_false_still_blocked(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_delta_3d": 0.01,
                "amt_share_pct_60d": 0.983,
                "amt_ratio_20d": 0.95,
                "pv_confirm_score": 0.3,
                "board_ret": 0.01,
                "up_breadth": 0.68,
                "ex_top2_median_ret": 0.018,
                "leader_continuity_3d": False,
            }
        }
        state = build_board_states(universe, l1, {}, {})["880001"]
        self.assertNotEqual(state["capital_phase"], "confirming")

    def test_confirming_beats_probing(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_delta_3d": 0.01,
                "pv_confirm_score": 0.3,
                "board_ret": 0.01,
                "up_breadth": 0.6,
                "ex_top2_median_ret": 0.01,
                "amt_share_pct_60d": 0.6,
            }
        }
        state = build_board_states(universe, l1, {}, {})["880001"]
        self.assertEqual(state["capital_phase"], "confirming")

    def test_probing(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_delta_3d": 0.01,
                "pv_confirm_score": 0.0,
                "up_breadth": 0.4,
                "amt_share_pct_60d": 0.5,
            }
        }
        state = build_board_states(universe, l1, {}, {})["880001"]
        self.assertEqual(state["capital_phase"], "probing")

    def test_zero_breadth_without_price_is_not_probing(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_delta_3d": 0.01,
                "up_breadth": 0.0,
                "amt_share_pct_60d": 0.5,
            }
        }
        state = build_board_states(universe, l1, {}, {})["880001"]
        self.assertEqual(state["capital_phase"], "silent")

    def test_probing_uses_market_relative_floor(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_delta_3d": 0.01,
                "board_ret": -0.005,
                "amt_share_pct_60d": 0.5,
            }
        }
        state = build_board_states(universe, l1, {}, {}, market_ret=-0.01)["880001"]
        self.assertEqual(state["capital_phase"], "probing")
        state = build_board_states(universe, l1, {}, {}, market_ret=0.0)["880001"]
        self.assertEqual(state["capital_phase"], "silent")

    def test_silent_when_no_signal(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        state = build_board_states(universe, {}, {}, {})["880001"]
        self.assertEqual(state["capital_phase"], "silent")

    def test_silent_on_nan_and_none(self):
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        l1 = {
            "880001": {
                "amt_share_pct_60d": float("nan"),
                "amt_share_delta_3d": None,
                "up_breadth": float("inf"),
                "leader_continuity_3d": None,
            }
        }
        state = build_board_states(universe, l1, {}, {})["880001"]
        self.assertEqual(state["capital_phase"], "silent")
        self.assertIsNone(state["layer1_flow"]["amt_share_pct_60d"])
        self.assertIsNone(state["layer1_flow"]["up_breadth"])


BOARD = "880001"
SINGLE_UNIVERSE = {
    BOARD: {"code": BOARD, "name": "半导体", "type": "concept"}
}


def _confirming_l1(board_ret=0.01):
    return {
        BOARD: {
            "amt_share_delta_3d": 0.01,
            "pv_confirm_score": 0.3,
            "board_ret": board_ret,
            "up_breadth": 0.6,
            "ex_top2_median_ret": 0.01,
            "leader_continuity_3d": True,
            "amt_share_pct_60d": 0.6,
        }
    }


def _hist(date_str, phase, *, clean=True, tag=None, flow_ratio=None):
    row = {
        "date": date_str,
        "capital_phase": phase,
        "clean": clean,
        "flow_ratio": flow_ratio,
    }
    if tag is not None:
        row["position_game_tag"] = tag
    return row


class TestPhaseTrajectory(unittest.TestCase):
    def test_dwell_stops_at_dirty_or_mismatch_or_missing(self):
        rows = [
            _hist("20261201", "confirming"),
            _hist("20261202", "confirming", clean=False),
            _hist("20261203", "confirming"),
            _hist("20261204", "confirming"),
        ]
        state = build_board_states(
            SINGLE_UNIVERSE,
            _confirming_l1(),
            {},
            {},
            history={BOARD: rows},
            as_of="2026-12-08",
        )[BOARD]
        self.assertEqual(state["phase_dwell_days"], 3)

        rows_mismatch = [
            _hist("20261203", "confirming"),
            _hist("20261204", "probing"),
            _hist("20261205", "confirming"),
        ]
        state = build_board_states(
            SINGLE_UNIVERSE,
            _confirming_l1(),
            {},
            {},
            history={BOARD: rows_mismatch},
            as_of="2026-12-08",
        )[BOARD]
        self.assertEqual(state["phase_dwell_days"], 2)

        rows_missing = [
            _hist("20261204", "confirming"),
            {"date": "20261205", "clean": True},
        ]
        state = build_board_states(
            SINGLE_UNIVERSE,
            _confirming_l1(),
            {},
            {},
            history={BOARD: rows_missing},
            as_of="2026-12-08",
        )[BOARD]
        # 最新一行缺 capital_phase：按契约在首个缺失阶段处停止，不继续向前计数。
        self.assertEqual(state["phase_dwell_days"], 1)

    def test_path_keeps_last_five_and_normalizes_dates(self):
        rows = [
            _hist("20261201", "silent"),
            _hist("20261202", "silent"),
            _hist("20261203", "probing"),
            _hist("20261204", "probing"),
            _hist("20261205", "confirming"),
            _hist("20261206", "confirming"),
        ]
        state = build_board_states(
            SINGLE_UNIVERSE,
            _confirming_l1(),
            {},
            {},
            history={BOARD: rows},
            as_of="20261208",
        )[BOARD]
        self.assertEqual(
            state["phase_path"],
            [
                {"date": "2026-12-03", "phase": "probing"},
                {"date": "2026-12-04", "phase": "probing"},
                {"date": "2026-12-05", "phase": "confirming"},
                {"date": "2026-12-06", "phase": "confirming"},
                {"date": "2026-12-08", "phase": "confirming"},
            ],
        )

        invalid_as_of = build_board_states(
            SINGLE_UNIVERSE,
            _confirming_l1(),
            {},
            {},
            history={BOARD: rows},
            as_of="not-a-date",
        )[BOARD]
        self.assertIsNone(invalid_as_of["phase_path"][-1]["date"])

    def test_startup_when_confirming_after_silent_probing(self):
        rows = [_hist("20261204", "silent"), _hist("20261205", "probing")]
        state = build_board_states(
            SINGLE_UNIVERSE,
            _confirming_l1(),
            {},
            {},
            history={BOARD: rows},
            as_of="2026-12-08",
        )[BOARD]
        self.assertEqual(state["phase_transition"], "startup")

    def test_reacceleration_when_confirming_after_climax_or_fading(self):
        for prior_phase in ("climax", "fading"):
            with self.subTest(prior_phase=prior_phase):
                rows = [_hist("20261205", prior_phase)]
                state = build_board_states(
                    SINGLE_UNIVERSE,
                    _confirming_l1(),
                    {},
                    {},
                    history={BOARD: rows},
                    as_of="2026-12-08",
                )[BOARD]
                self.assertEqual(state["phase_transition"], "reacceleration")

    def test_steady_without_confirming_or_prior_progression(self):
        non_confirming = build_board_states(
            SINGLE_UNIVERSE,
            {"880001": {"board_ret": -0.01}},
            {},
            {},
            history={BOARD: [_hist("20261205", "climax")]},
            as_of="2026-12-08",
        )[BOARD]
        self.assertEqual(non_confirming["phase_transition"], "steady")

        no_history = build_board_states(
            SINGLE_UNIVERSE, _confirming_l1(), {}, {}, as_of="2026-12-08"
        )[BOARD]
        self.assertEqual(no_history["phase_transition"], "steady")

        only_confirming = build_board_states(
            SINGLE_UNIVERSE,
            _confirming_l1(),
            {},
            {},
            history={BOARD: [_hist("20261205", "confirming")]},
            as_of="2026-12-08",
        )[BOARD]
        self.assertEqual(only_confirming["phase_transition"], "steady")


class TestGameRealization(unittest.TestCase):
    def test_bullish_confirmed_and_diverged(self):
        rows = [_hist("20261205", "confirming", tag="inst_led", flow_ratio=0.1)]
        confirmed = build_board_states(
            SINGLE_UNIVERSE,
            _confirming_l1(board_ret=0.01),
            {},
            {},
            history={BOARD: rows},
            as_of="2026-12-08",
        )[BOARD]["game_realization"]
        self.assertEqual(confirmed["yesterday_game_tag"], "inst_led")
        self.assertEqual(confirmed["date"], "2026-12-05")
        self.assertEqual(confirmed["expectation"], "bullish")
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertTrue(confirmed["realized"])
        self.assertAlmostEqual(confirmed["today_board_ret"], 0.01)
        self.assertIsNone(confirmed["today_flow_ratio"])

        diverged = build_board_states(
            SINGLE_UNIVERSE,
            {"880001": {"board_ret": -0.01}},
            {},
            {},
            history={BOARD: rows},
            as_of="2026-12-08",
        )[BOARD]["game_realization"]
        self.assertEqual(diverged["expectation"], "bullish")
        self.assertEqual(diverged["status"], "diverged")
        self.assertFalse(diverged["realized"])

    def test_bullish_flow_ratio_fallback_when_price_missing(self):
        rows = [
            _hist("20261205", "silent", tag="hot_money_relay", flow_ratio=0.1)
        ]
        realization = build_board_states(
            SINGLE_UNIVERSE,
            {},
            {},
            {BOARD: {"flow_ratio": 0.3}},
            history={BOARD: rows},
            as_of="2026-12-08",
        )[BOARD]["game_realization"]
        self.assertEqual(realization["expectation"], "bullish")
        self.assertEqual(realization["status"], "confirmed")
        self.assertTrue(realization["realized"])
        self.assertIsNone(realization["today_board_ret"])
        self.assertAlmostEqual(realization["today_flow_ratio"], 0.3)

    def test_fragile_margin_chasing_confirmed_and_diverged(self):
        rows = [
            _hist("20261205", "climax", tag="margin_chasing_risk", flow_ratio=0.1)
        ]
        confirmed = build_board_states(
            SINGLE_UNIVERSE,
            {"880001": {"board_ret": -0.02}},
            {},
            {},
            history={BOARD: rows},
            as_of="2026-12-08",
        )[BOARD]["game_realization"]
        self.assertEqual(confirmed["expectation"], "fragile")
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertTrue(confirmed["realized"])

        diverged = build_board_states(
            SINGLE_UNIVERSE,
            {"880001": {"board_ret": 0.02}},
            {},
            {},
            history={BOARD: rows},
            as_of="2026-12-08",
        )[BOARD]["game_realization"]
        self.assertEqual(diverged["expectation"], "fragile")
        self.assertEqual(diverged["status"], "diverged")
        self.assertFalse(diverged["realized"])

        flow_fallback = build_board_states(
            SINGLE_UNIVERSE,
            {},
            {},
            {BOARD: {"flow_ratio": -0.2}},
            history={BOARD: rows},
            as_of="2026-12-08",
        )[BOARD]["game_realization"]
        self.assertEqual(flow_fallback["expectation"], "fragile")
        self.assertEqual(flow_fallback["status"], "confirmed")
        self.assertTrue(flow_fallback["realized"])

    def test_missing_cases(self):
        no_tag = build_board_states(
            SINGLE_UNIVERSE,
            _confirming_l1(),
            {},
            {},
            history={BOARD: [_hist("20261205", "confirming", flow_ratio=0.1)]},
            as_of="2026-12-08",
        )[BOARD]["game_realization"]
        self.assertEqual(no_tag["status"], "missing")
        self.assertIsNone(no_tag["yesterday_game_tag"])
        self.assertIsNone(no_tag["expectation"])
        self.assertIsNone(no_tag["realized"])

        rows = [_hist("20261205", "confirming", tag="mixed_resonance")]
        both_missing = build_board_states(
            SINGLE_UNIVERSE,
            {},
            {},
            {},
            history={BOARD: rows},
            as_of="2026-12-08",
        )[BOARD]["game_realization"]
        self.assertEqual(both_missing["expectation"], "bullish")
        self.assertEqual(both_missing["status"], "missing")
        self.assertIsNone(both_missing["realized"])

        neutral = build_board_states(
            SINGLE_UNIVERSE,
            _confirming_l1(),
            {},
            {},
            history={BOARD: [_hist("20261205", "confirming", tag="neutral")]},
            as_of="2026-12-08",
        )[BOARD]["game_realization"]
        self.assertEqual(neutral["expectation"], "neutral")
        self.assertEqual(neutral["status"], "missing")
        self.assertIsNone(neutral["realized"])

    def test_uses_latest_clean_tag_bearing_row_and_finite_values(self):
        rows = [
            _hist("20261203", "silent", tag="inst_led"),
            _hist("20261204", "climax", tag="margin_chasing_risk", clean=False),
            _hist("20261205", "confirming"),
        ]
        realization = build_board_states(
            SINGLE_UNIVERSE,
            {"880001": {"board_ret": float("nan")}},
            {},
            {BOARD: {"flow_ratio": float("inf")}},
            history={BOARD: rows},
            as_of="2026-12-08",
        )[BOARD]["game_realization"]
        self.assertEqual(realization["yesterday_game_tag"], "inst_led")
        self.assertEqual(realization["date"], "2026-12-03")
        self.assertEqual(realization["status"], "missing")
        self.assertIsNone(realization["today_board_ret"])
        self.assertIsNone(realization["today_flow_ratio"])
        self.assertIsNone(realization["realized"])


class TestCapitalAnalysisPersistence(unittest.TestCase):
    def test_v2_path_persists_trajectory_fields(self):
        from unittest.mock import patch

        from src.got.nodes.capital_analysis import CapitalAnalysisNode
        from src.got.schemas import (
            CapitalContext,
            SectorContext,
            SectorDetail,
        )

        supply = {
            "as_of": "2026-12-08",
            "macro": {"amount_total": 1.0e12},
            "sectors": {
                BOARD: {
                    "code": BOARD,
                    "name": "半导体",
                    "type": "industry_t",
                    "n_members": 0,
                    "healthy_tradeable_count": 0,
                    "tier": "active_core",
                    "turnover_share": 0.003,
                    "turnover_share_20d": 0.003,
                    "turnover_share_pct60": 0.4,
                    "distribution_risk": 0.0,
                },
            },
            "stocks": {},
            "meta": {"n_stocks": 0, "n_sectors": 1},
        }
        sector_context = SectorContext(
            features=[
                SectorDetail(
                    code=BOARD,
                    name="半导体",
                    strength_score=50.0,
                    today_change=0.5,
                )
            ],
            sector_tiers={BOARD: "active_core"},
            defensive_supply=supply,
        )
        result = CapitalContext(
            status="normal",
            institutional_attitude="neutral",
            institutional_score=0.0,
        )
        result.evidence.sector_flow = {
            "gates": {
                "industry_rows": 90,
                "concept_rows": 320,
                "industry_ok": True,
                "concept_ok": True,
                "zscore_blocked": False,
            },
            "sector_flow_all": {},
        }
        history = {
            BOARD: [
                {
                    "date": "20261205",
                    "capital_phase": "silent",
                    "position_game_tag": "inst_led",
                    "flow_ratio": 0.2,
                    "clean": True,
                }
            ]
        }
        node = CapitalAnalysisNode(use_mock=False)
        with patch.dict(os.environ, {"GOT_NODE3_GAME_ENGINE": "1"}), patch(
            "src.got.node3.flow_base.load_board_state_history",
            return_value=history,
        ):
            out = node._apply_game_engine(result, sector_context)

        state = out.board_capital_state[BOARD]
        self.assertEqual(state.phase_dwell_days, 2)
        self.assertEqual(
            state.phase_path,
            [
                {"date": "2026-12-05", "phase": "silent"},
                {"date": "2026-12-08", "phase": "silent"},
            ],
        )
        self.assertEqual(state.phase_transition, "steady")
        self.assertEqual(state.game_realization["status"], "confirmed")
        self.assertEqual(state.game_realization["yesterday_game_tag"], "inst_led")


class TestSemanticCard(unittest.TestCase):
    def test_card_bounded_and_clean(self):
        state = {
            "capital_phase": "confirming",
            "layer1_flow": {
                "amt_share": 0.0482,
                "amt_share_delta_3d": 0.0065,
                "amt_share_pct_60d": 0.72,
                "up_breadth": 0.68,
                "ex_top2_median_ret": 0.018,
                "leader_continuity_3d": True,
            },
            "layer2_game": {
                "position_game_tag": "inst_led",
                "inst_net_buy_count": 4,
                "margin_growth_3d": 0.014,
            },
            "layer3_netflow": {
                "capital_flow_missing": False,
                "flow_ratio": 0.031,
                "zscore_20d": 1.85,
                "streak_days": 3,
                "divergence_tag": "aligned",
            },
        }
        card = build_semantic_card(state)
        self.assertLessEqual(len(card), 80)
        self.assertIn("阶段:确认", card)
        self.assertIn("净流:3日连入(Z=+1.85)", card)
        self.assertNotIn("流动:", card)
        for token in ("None", "none", "NaN", "nan", "inf"):
            self.assertNotIn(token, card)
        self.assertFalse(card.endswith("|"))
        self.assertFalse(card.endswith(" "))

    def test_card_truncation_priority_keeps_netflow_and_phase_note(self):
        state = {
            "capital_phase": "fading",
            "phase_note": "distribution_climax",
            "layer1_flow": {
                "amt_share_delta_3d": -0.01,
                "amt_share_pct_60d": 0.92,
                "up_breadth": 0.68,
                "ex_top2_median_ret": 0.018,
            },
            "layer2_game": {
                "position_game_tag": "inst_led",
                "inst_net_buy_count": 4,
                "margin_growth_1d": 0.04,
                "block_trade_discount_alert": True,
            },
            "layer3_netflow": {
                "divergence_tag": "distributing",
                "zscore_20d": -1.4,
            },
        }
        card = build_semantic_card(state)
        self.assertLessEqual(len(card), 80)
        self.assertIn("阶段:退潮", card)
        self.assertIn("派发:高潮拥挤", card)
        self.assertIn("净流:派发背离(Z=-1.40)", card)
        self.assertNotIn("流动:", card)

    def test_card_omits_unavailable_segments(self):
        card = build_semantic_card({"capital_phase": "silent"})
        self.assertEqual(card, "阶段:静默")

    def test_card_uses_real_history_basis_date(self):
        state = {
            "capital_phase": "probing",
            "layer1_flow": {
                "amt_share_delta_3d": 0.01,
                "amt_share_pct_60d": 0.68,
                "history_rows": 1,
                "history_latest_date": "2026-11-09",
                "history_basis": "single_point",
            },
        }
        card = build_semantic_card(state)
        self.assertIn("较 2026-11-09", card)
        self.assertNotIn("3日蓄水", card)

    def test_card_percentages_are_ints_and_z_signed(self):
        state = {
            "capital_phase": "probing",
            "layer1_flow": {
                "amt_share_delta_3d": 0.01,
                "amt_share_pct_60d": 0.68,
                "up_breadth": 0.678,
                "ex_top2_median_ret": 0.0184,
            },
            "layer2_game": {},
            "layer3_netflow": {"streak_days": 3, "zscore_20d": 1.85},
        }
        card = build_semantic_card(state)
        self.assertIn("占比P68", card)
        self.assertIn("68%上涨", card)
        self.assertIn("去头+1.8%", card)
        self.assertIn("净流:3日连入(Z=+1.85)", card)
        self.assertLessEqual(len(card), 80)

    def test_card_never_leaks_nan(self):
        state = {
            "capital_phase": "climax",
            "layer1_flow": {
                "amt_share_delta_3d": float("nan"),
                "amt_share_pct_60d": float("inf"),
                "up_breadth": float("nan"),
                "ex_top2_median_ret": float("nan"),
            },
            "layer2_game": {"margin_growth_1d": float("nan")},
            "layer3_netflow": {"zscore_20d": float("nan"), "streak_days": None},
        }
        card = build_semantic_card(state)
        self.assertEqual(card, "阶段:高潮")
        self.assertLessEqual(len(card), 80)

    def test_card_distributing_and_margin_labels(self):
        state = {
            "capital_phase": "fading",
            "layer1_flow": {"amt_share_delta_3d": -0.01, "amt_share_pct_60d": 0.92},
            "layer2_game": {
                "position_game_tag": "margin_chasing_risk",
                "margin_growth_1d": 0.04,
                "block_trade_discount_alert": True,
            },
            "layer3_netflow": {
                "divergence_tag": "distributing",
                "zscore_20d": -1.4,
            },
        }
        card = build_semantic_card(state)
        self.assertIn("阶段:退潮", card)
        self.assertIn("流动:3日失血(占比P92)", card)
        self.assertIn("融资接盘", card)
        self.assertIn("派发背离", card)
        self.assertLessEqual(len(card), 80)


class TestHoldingsAlerts(unittest.TestCase):
    def test_empty_holdings(self):
        self.assertEqual(build_holdings_alerts({"positions": []}, {}), [])
        self.assertEqual(build_holdings_alerts(None, {}), [])

    def test_fading_board_alert_from_supply(self):
        holdings = {"positions": [{"symbol": "000001", "name": "平安银行"}]}
        states = {"880001": _state(phase="fading", name="银行")}
        supply = {"stocks": {"000001": {"board_codes": ["880001"]}}}
        alerts = build_holdings_alerts(holdings, states, supply=supply)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(set(alerts[0]), ALERT_KEYS)
        self.assertEqual(alerts[0]["symbol"], "000001")
        self.assertEqual(alerts[0]["board_code"], "880001")
        self.assertEqual(alerts[0]["board_name"], "银行")
        self.assertEqual(alerts[0]["trigger"], "board_fading")

    def test_distributing_divergence_alert(self):
        holdings = {"positions": [{"symbol": "000001"}]}
        states = {"880001": _state(name="银行", divergence="distributing")}
        supply = {"stocks": {"000001": {"board_codes": ["880001"]}}}
        alerts = build_holdings_alerts(holdings, states, supply=supply)
        triggers = {a["trigger"] for a in alerts}
        self.assertIn("distributing_divergence", triggers)

    def test_dedupe_symbol_trigger_across_boards(self):
        holdings = {"positions": [{"symbol": "000001"}]}
        states = {
            "880001": _state(phase="fading", name="银行"),
            "880002": _state(phase="fading", name="金融"),
        }
        supply = {"stocks": {"000001": {"board_codes": ["880002", "880001"]}}}
        alerts = build_holdings_alerts(holdings, states, supply=supply)
        fading = [a for a in alerts if a["trigger"] == "board_fading"]
        self.assertEqual(len(fading), 1)
        self.assertEqual(fading[0]["board_code"], "880001")  # 排序后首个

    def test_sector_name_fallback_with_alias(self):
        holdings = {
            "positions": [{"symbol": "000001", "sector_name": "半导体概念"}]
        }
        universe = {"880001": {"code": "880001", "name": "半导体"}}
        states = {"880001": _state(phase="fading", name="半导体")}
        alerts = build_holdings_alerts(
            holdings, states, universe=universe, supply={"stocks": {}}
        )
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["trigger"], "board_fading")
        self.assertEqual(alerts[0]["board_code"], "880001")

    def test_block_trade_fraction_discount(self):
        holdings = {"positions": [{"symbol": "000001"}]}
        position = {
            "stocks": {
                "000001": {
                    "block_trade": {"amount": 1.2, "discount": -0.052, "deals": 3}
                }
            }
        }
        alerts = build_holdings_alerts(holdings, {}, position=position)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["trigger"], "block_trade_discount")

    def test_block_trade_percent_discount(self):
        holdings = {"positions": [{"symbol": "000001"}]}
        position = {
            "stocks": {"000001": {"block_trade": {"amount": 2.0, "discount": -5.2}}}
        }
        alerts = build_holdings_alerts(holdings, {}, position=position)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["trigger"], "block_trade_discount")

    def test_block_trade_shallow_or_zero_amount_skipped(self):
        position = {
            "stocks": {
                "000001": {"block_trade": {"amount": 1.0, "discount": -3.0}},
                "000002": {"block_trade": {"amount": 0.0, "discount": -9.0}},
            }
        }
        holdings = {"positions": [{"symbol": "000001"}, {"symbol": "000002"}]}
        alerts = build_holdings_alerts(holdings, {}, position=position)
        self.assertEqual(alerts, [])

    def test_institution_net_sell(self):
        holdings = {"positions": [{"symbol": "000001"}]}
        position = {
            "stocks": {
                "000001": {
                    "institution": {
                        "net": -0.6,
                        "buy_seats": 2,
                        "sell_seats": 3,
                        "buy": 1.0,
                        "sell": 1.6,
                    }
                }
            }
        }
        alerts = build_holdings_alerts(holdings, {}, position=position)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["trigger"], "inst_net_sell")

    def test_institution_requires_seat_majority(self):
        holdings = {"positions": [{"symbol": "000001"}]}
        position = {
            "stocks": {
                "000001": {
                    "institution": {"net": -0.8, "buy_seats": 4, "sell_seats": 2}
                }
            }
        }
        alerts = build_holdings_alerts(holdings, {}, position=position)
        self.assertEqual(alerts, [])

    def test_dedupe_same_symbol_duplicate_positions(self):
        holdings = {
            "positions": [
                {"symbol": "000001"},
                {"symbol": "000001", "name": "平安银行"},
            ]
        }
        position = {
            "stocks": {"000001": {"block_trade": {"amount": 1.5, "discount": -6.0}}}
        }
        alerts = build_holdings_alerts(holdings, {}, position=position)
        self.assertEqual(len(alerts), 1)

    def test_alert_keys_are_exact(self):
        holdings = {"positions": [{"symbol": "000001"}]}
        states = {"880001": _state(phase="fading")}
        supply = {"stocks": {"000001": {"board_codes": ["880001"]}}}
        alerts = build_holdings_alerts(holdings, states, supply=supply)
        for alert in alerts:
            self.assertEqual(set(alert), ALERT_KEYS)


if __name__ == "__main__":
    unittest.main()
