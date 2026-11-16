# -*- coding: utf-8 -*-
"""Node 2 相位路由（node2.v2）：相位→标签、候选宇宙、观察清单、单次计权。

v1 的桶路由/`state` 分支已随 cutover 删除，本文件锁定 v2 契约：
`_apply_lifecycle_state_machine` 的相位映射语义不变，出口改为 `derive_labels` 的
`(risk, lane_hint, tier_hint)`，桶/分组/截断归 Node 6（`_build_groups_from_features`）。
"""

from __future__ import annotations

import os
from datetime import date
from types import SimpleNamespace
from unittest import TestCase, mock

import pandas as pd

from src.got.node2.routing import derive_labels
from src.got.nodes.sector_analysis import SectorAnalysisNode
from src.got.schemas import (
    AmbushCandidate,
    DataQuality,
    LifecycleInfo,
    Node2Diagnostics,
    SectorContext,
    SectorDetail,
)
from src.got.sector_lifecycle import (
    PHASE_DECLINE,
    PHASE_DORMANT,
    PHASE_EXPANSION,
    PHASE_LAUNCH,
    PHASE_MATURE,
    LifecycleEvidence,
    LifecycleState,
    build_lifecycle_evidence,
    is_trend_broken,
)

D0 = date(2026, 11, 3)


def lc_state(phase: str, age: int = 2, weak_days: int = 0, anchor: date | None = D0,
             data_status: str = "ok") -> LifecycleState:
    return LifecycleState(
        phase=phase,
        anchor_date=anchor,
        phase_age=age,
        phase_dwell=1,
        healthy_days=1 if weak_days == 0 else 0,
        weak_days=weak_days,
        peak_close=100.0,
        last_observation_date=D0,
        transition_reason="phase_advance",
        data_status=data_status,
    )


def ev(**kw) -> LifecycleEvidence:
    base = dict(
        trade_date=D0, bar_complete=True, r5=0.05, r10=0.08, r5_pct=0.9,
        above_ma20=True, high20_dist=-0.005, high20_pos=0.995, strength=80.0,
        close=100.0, rrg_quadrant="leading", overheat_level="normal",
        trend_broken=False, score_drop=0.0,
    )
    base.update(kw)
    return LifecycleEvidence(**base)


def detail(code: str, name: str, strength: float = 80.0,
           lifecycle: LifecycleInfo | None = None, indicators: dict | None = None,
           accumulation: float | None = None, lane_hint: str | None = "mainline",
           tier_hint: str | None = "A") -> SectorDetail:
    ind = dict(indicators or {})
    if accumulation is not None:
        ind["accumulation_score"] = accumulation
    return SectorDetail(
        code=code, name=name, strength_score=strength,
        lifecycle=lifecycle, indicators=ind,
        lane_hint=lane_hint, tier_hint=tier_hint,
    )


def launch_info(score: float = 0.5, age: int = 2, phase: str = PHASE_LAUNCH) -> LifecycleInfo:
    adapted = {
        PHASE_LAUNCH: "launch",
        PHASE_EXPANSION: "acceleration",
        PHASE_MATURE: "mature",
        PHASE_DECLINE: "mature_exhausted",
        PHASE_DORMANT: None,
    }[phase]
    return LifecycleInfo(
        phase=adapted, days_since_launch=age, continuous_phase=phase,
        anchor_date=D0, phase_dwell=age, healthy_days=age, weak_days=0,
        transition_reason="launch_start", data_status="ok",
        time_weight=1.0, launch_score=score,
    )


class TestStateMapping(TestCase):
    node = SectorAnalysisNode(use_mock=True)

    def map(self, state: LifecycleState, **kw) -> str:
        return self.node._apply_lifecycle_state_machine(state, ev(**kw))

    def test_launch_maps_to_active_mainline(self):
        self.assertEqual(self.map(lc_state(PHASE_LAUNCH)), "active_mainline")

    def test_launch_with_unknown_break_maps_to_neutral(self):
        self.assertEqual(self.map(lc_state(PHASE_LAUNCH), trend_broken=None), "neutral")

    def test_launch_exhausted_never_ambush(self):
        self.assertEqual(
            self.map(lc_state(PHASE_LAUNCH), overheat_level="exhausted"), "neutral",
        )

    def test_expansion_maps_to_active(self):
        self.assertEqual(self.map(lc_state(PHASE_EXPANSION, age=6)), "active_mainline")
        self.assertEqual(self.map(lc_state(PHASE_EXPANSION), trend_broken=None), "neutral")

    def test_mature_unknown_break_maps_to_neutral(self):
        self.assertEqual(self.map(lc_state(PHASE_MATURE, age=12), trend_broken=None), "neutral")

    def test_mature_rrg_weakening_cools(self):
        self.assertEqual(
            self.map(lc_state(PHASE_MATURE, age=12), rrg_quadrant="weakening"),
            "high_position_cooling",
        )
        self.assertEqual(
            self.map(lc_state(PHASE_MATURE, age=12), rrg_quadrant="leading"),
            "active_mainline",
        )

    def test_mature_weak_day_cools_without_phase_change(self):
        self.assertEqual(
            self.map(lc_state(PHASE_MATURE, age=12, weak_days=1)), "high_position_cooling",
        )

    def test_decline_always_exhausted(self):
        self.assertEqual(
            self.map(lc_state(PHASE_DECLINE, age=12), trend_broken=False), "exhausted_mainline",
        )
        self.assertEqual(
            self.map(lc_state(PHASE_DECLINE, age=12), trend_broken=None), "exhausted_mainline",
        )

    def test_defensive_only_covers_mature_and_dormant(self):
        self.assertEqual(self.map(lc_state(PHASE_DORMANT), is_defensive=True), "defensive_rotation")
        self.assertEqual(self.map(lc_state(PHASE_MATURE, age=12), is_defensive=True), "defensive_rotation")
        # launch/expansion 不被 defensive 抢成 neutral
        self.assertEqual(self.map(lc_state(PHASE_LAUNCH), is_defensive=True), "active_mainline")
        self.assertEqual(self.map(lc_state(PHASE_EXPANSION), is_defensive=True), "active_mainline")
        # dormant 未防守 → neutral
        self.assertEqual(self.map(lc_state(PHASE_DORMANT)), "neutral")


class TestDeriveLabels(TestCase):
    """相位机结果 → (risk, lane_hint, tier_hint)；不产生列表/桶。"""

    def derive(self, route: str, phase: str = PHASE_EXPANSION, **kw):
        return derive_labels(
            route_state=route,
            lifecycle=lc_state(phase),
            is_defensive=kw.get("is_defensive", False),
            accumulation_score=kw.get("accumulation"),
            tier=kw.get("tier", "A"),
        )

    def test_mainline_and_launch_split(self):
        self.assertEqual(self.derive("active_mainline", PHASE_EXPANSION),
                         ("normal", "mainline", "A"))
        self.assertEqual(self.derive("active_mainline", PHASE_LAUNCH),
                         ("normal", "launch", "A"))

    def test_risk_labels(self):
        self.assertEqual(self.derive("high_position_cooling", PHASE_MATURE)[:2],
                         ("cooling", "cooling"))
        self.assertEqual(self.derive("exhausted_mainline", PHASE_DECLINE)[:2],
                         ("exhausted", "exhausted"))
        self.assertEqual(self.derive("defensive_rotation", PHASE_DORMANT)[:2],
                         ("defensive", "defensive"))

    def test_neutral_branch_ambush_needs_floor(self):
        self.assertEqual(self.derive("neutral", PHASE_DORMANT, accumulation=0.31)[1], "ambush")
        self.assertEqual(self.derive("neutral", PHASE_DORMANT, accumulation=0.29)[1], "neutral")
        # 非 dormant 不标 ambush
        self.assertEqual(self.derive("neutral", PHASE_EXPANSION, accumulation=0.9)[1], "neutral")

    def test_defensive_flag_wins_over_ambush(self):
        self.assertEqual(
            self.derive("neutral", PHASE_DORMANT, accumulation=0.9, is_defensive=True)[1],
            "defensive",
        )

    def test_tier_hint_only_for_mainline_family(self):
        self.assertIsNone(self.derive("neutral", PHASE_DORMANT)[2])
        self.assertEqual(self.derive("high_position_cooling", PHASE_MATURE)[2], "A")


class TestCandidateUniverse(TestCase):
    node = SectorAnalysisNode(use_mock=True)

    def test_zero_threshold_universe(self):
        """宇宙只卡数据有效性，不卡 strength/lane/accumulation。"""
        boards = [
            detail("880001", "弱主线", strength=5.0, lifecycle=launch_info(phase=PHASE_EXPANSION)),
            detail("880002", "低位吸筹", strength=50.0, accumulation=0.9,
                   lifecycle=launch_info(phase=PHASE_DORMANT), lane_hint="ambush"),
            detail("880003", "防守", strength=30.0,
                   lifecycle=launch_info(phase=PHASE_DORMANT), lane_hint="defensive"),
        ]
        bars = {b.code: 30 for b in boards}
        self.assertEqual(
            self.node._build_candidate_universe(boards, bars),
            ["880001", "880002", "880003"],
        )

    def test_universe_excludes_short_history_and_unknown_status(self):
        short = detail("880010", "短史", lifecycle=launch_info(phase=PHASE_EXPANSION))
        unknown = detail("880011", "缺相位", lifecycle=launch_info(phase=PHASE_DORMANT))
        unknown.lifecycle.data_status = "unknown"
        no_lifecycle = detail("880012", "无相位", lifecycle=None)
        bars = {"880010": 12, "880011": 40, "880012": 40}
        self.assertEqual(
            self.node._build_candidate_universe([short, unknown, no_lifecycle], bars), [],
        )

    def test_universe_sorted_by_code(self):
        boards = [
            detail("880003", "c", lifecycle=launch_info(phase=PHASE_EXPANSION)),
            detail("880001", "a", lifecycle=launch_info(phase=PHASE_EXPANSION)),
            detail("880002", "b", lifecycle=launch_info(phase=PHASE_EXPANSION)),
        ]
        bars = {b.code: 25 for b in boards}
        self.assertEqual(
            self.node._build_candidate_universe(boards, bars),
            ["880001", "880002", "880003"],
        )


class TestDiagnostics(TestCase):
    node = SectorAnalysisNode(use_mock=True)

    def test_launch_watch_marks_lane_output(self):
        board = detail("880004", "兜底", lifecycle=launch_info(score=0.6),
                       indicators={"pos_close": 94.0, "pos_high20": 100.0},
                       lane_hint="launch")
        rows = self.node._build_launch_watch([board])
        self.assertTrue(rows[0]["in_output"])
        self.assertIsNone(rows[0]["dropped_reason"])
        self.assertEqual(rows[0]["lane_hint"], "launch")

    def test_launch_watch_dropped_reason_not_mainline(self):
        board = detail("880005", "未入道", lifecycle=launch_info(),
                       lane_hint="neutral")
        rows = self.node._build_launch_watch([board])
        self.assertFalse(rows[0]["in_output"])
        self.assertEqual(rows[0]["dropped_reason"], "not_mainline")

    def test_launch_watch_dropped_reason_entry_dist(self):
        board = detail("880006", "贴高兜底", lifecycle=launch_info(), lane_hint="neutral",
                       indicators={"pos_close": 99.5, "pos_high20": 100.0})
        with mock.patch.dict(os.environ, {"GOT_MAINLINE_ENTRY_MAX_DIST": "-0.02"}):
            rows = self.node._build_launch_watch([board])
        self.assertEqual(rows[0]["dropped_reason"], "mainline_entry_dist")

    def test_accumulation_watch_sorted_and_capped(self):
        boards = [
            detail(f"88{i:04d}", f"吸筹{i}", accumulation=0.10 + i * 0.01)
            for i in range(20)
        ]
        rows = self.node._build_accumulation_watch(boards)
        self.assertEqual(len(rows), 16)
        self.assertGreater(rows[0]["accumulation_score"], rows[-1]["accumulation_score"])
        self.assertEqual(rows[0]["code"], "880019")

    def test_near_miss_is_diagnostic_only(self):
        boards = [
            detail("880030", "差一点", accumulation=0.25),
            detail("880031", "达标", accumulation=0.31),
            detail("880032", "太弱", accumulation=0.20),
        ]
        rows = self.node._build_near_miss(boards)
        self.assertEqual([r["code"] for r in rows], ["880030"])

    def test_build_diagnostics_bundles_watchlists(self):
        boards = [
            detail("880040", "启动", lifecycle=launch_info(), lane_hint="launch"),
            detail("880041", "吸筹", accumulation=0.4, lane_hint="ambush"),
        ]
        quality = DataQuality()
        diagnostics = self.node._build_diagnostics(boards, {"mode": "enabled"}, quality)
        self.assertIsInstance(diagnostics, Node2Diagnostics)
        self.assertEqual(diagnostics.phase_data_quality["launch_started"], 1)
        self.assertTrue(diagnostics.launch_watch)
        self.assertTrue(diagnostics.accumulation_watch)
        self.assertTrue(diagnostics.top_by_strength)


class TestMainlineEntryConstraint(TestCase):
    """主线入口位置约束（v2：Node 6 `_build_groups_from_features`）：贴高不进新主线。"""

    @staticmethod
    def _agg():
        from src.got.nodes.aggregator import AggregatorNode

        return AggregatorNode(use_mock=True)

    def _board(self, code: str, name: str, close: float, high20: float,
               lane: str = "mainline") -> SectorDetail:
        return detail(code, name, strength=90.0, lane_hint=lane,
                      indicators={"pos_close": close, "pos_high20": high20})

    def test_at_high_excluded_pullback_kept(self):
        high = self._board("880001", "贴高", 99.5, 100.0)      # dist = -0.5%
        pull = self._board("880002", "回调", 94.0, 100.0)      # dist = -6.0%
        with mock.patch.dict(os.environ, {"GOT_MAINLINE_ENTRY_MAX_DIST": "-0.02"}):
            groups = self._agg()._build_groups_from_features([high, pull], attack_power=0.5)
        names = [m.name for g in groups for m in g.members]
        self.assertEqual(names, ["回调"])

    def test_missing_position_fields_fail_open(self):
        board = detail("880003", "缺字段", strength=90.0, indicators={})
        with mock.patch.dict(os.environ, {"GOT_MAINLINE_ENTRY_MAX_DIST": "-0.02"}):
            groups = self._agg()._build_groups_from_features([board], attack_power=0.5)
        self.assertEqual(len(groups), 1)

    def test_off_disables_constraint(self):
        high = self._board("880004", "贴高", 99.9, 100.0)
        with mock.patch.dict(os.environ, {"GOT_MAINLINE_ENTRY_MAX_DIST": "off"}):
            groups = self._agg()._build_groups_from_features([high], attack_power=0.5)
        self.assertEqual(len(groups), 1)

    def test_all_at_high_yields_empty_mainline(self):
        boards = [self._board(f"88001{i}", f"贴高{i}", 99.0, 100.0) for i in range(3)]
        with mock.patch.dict(os.environ, {"GOT_MAINLINE_ENTRY_MAX_DIST": "-0.02"}):
            groups = self._agg()._build_groups_from_features(boards, attack_power=0.5)
        self.assertEqual(groups, [])

    def test_launch_member_stays_observation_only(self):
        """launch 自 2026-11-16 起降级观察：不进主线组（P1 未过 BH-FDR + 前向无正超额）。"""
        launch_board = self._board("880020", "兜底", 94.0, 100.0, lane="launch")
        ambush_board = detail("880021", "低位", strength=60.0, accumulation=0.6,
                              lane_hint="ambush")
        groups = self._agg()._build_groups_from_features(
            [launch_board, ambush_board], attack_power=0.5,
        )
        self.assertEqual(groups, [])


class TestUniversePercentile(TestCase):
    node = SectorAnalysisNode(use_mock=True)

    def test_percentile_uses_full_universe(self):
        boards = [{"code": f"{i:06d}", "name": f"B{i}"} for i in range(60)]
        quick = {
            f"{i:06d}": {"change_1d": 0.0, "change_3d": 0.01, "change_5d": i / 100,
                         "has_crash": False}
            for i in range(60)
        }
        pct_map, dq = self.node._r5_percentile_map(quick, boards)
        self.assertEqual(dq["data_status"], "ok")
        self.assertEqual(dq["quick_valid_count"], 60)
        self.assertAlmostEqual(pct_map["000059"], 1.0, places=6)
        self.assertAlmostEqual(pct_map["000000"], 1 / 60, places=6)

    def test_small_universe_is_unavailable(self):
        boards = [{"code": f"{i:06d}", "name": f"B{i}"} for i in range(10)]
        quick = {
            f"{i:06d}": {"change_1d": 0.0, "change_3d": 0.01, "change_5d": 0.01,
                         "has_crash": False}
            for i in range(10)
        }
        pct_map, dq = self.node._r5_percentile_map(quick, boards)
        self.assertEqual(pct_map, {})
        self.assertEqual(dq["data_status"], "unavailable")
        self.assertIn("quick_universe_below_min", dq["unavailable_reasons"])

    def test_high_missing_ratio_is_unavailable(self):
        boards = [{"code": f"{i:06d}", "name": f"B{i}"} for i in range(100)]
        quick = {
            f"{i:06d}": ({"change_1d": 0.0, "change_3d": 0.01, "change_5d": 0.01,
                          "has_crash": False} if i < 60 else {"change_1d": 0.0})
            for i in range(100)
        }
        pct_map, dq = self.node._r5_percentile_map(quick, boards)
        self.assertEqual(pct_map, {})
        self.assertIn("quick_missing_ratio_exceeded", dq["unavailable_reasons"])

    def test_launch_channel_is_budget_bounded(self):
        # 70 个板块全部 3/5 日同向 → 70 个候选；分位不再截断，只有抓取预算（120）
        boards = [{"code": f"{i:06d}", "name": f"B{i}"} for i in range(70)]
        quick = {}
        for i in range(70):
            change_5d = 0.50 if i >= 30 else 0.01
            quick[f"{i:06d}"] = {
                "change_1d": 0.0, "change_3d": 0.01, "change_5d": change_5d,
                "has_crash": False,
            }
        quality = DataQuality()
        selected, dq = self.node._discover_launch_boards(boards, quick, quality)
        self.assertEqual(len(selected), 70)
        self.assertEqual(dq["launch_candidates"], 70)
        self.assertEqual(selected[0]["code"], "000030")  # 按 change_5d 降序

    def test_noise_filter_and_crash_excluded(self):
        boards = [{"code": f"{i:06d}", "name": f"B{i}"} for i in range(60)]
        quick = {
            f"{i:06d}": {"change_1d": 0.0, "change_3d": 0.01, "change_5d": 0.2,
                         "has_crash": False}
            for i in range(60)
        }
        quick["000000"]["has_crash"] = True
        quick["000001"]["change_3d"] = -0.01
        quality = DataQuality()
        selected, _ = self.node._discover_launch_boards(boards, quick, quality)
        codes = {b["code"] for b in selected}
        self.assertNotIn("000000", codes)
        self.assertNotIn("000001", codes)


class TestSingleTimeWeight(TestCase):
    """时间权重只在 Node 6 composite 计一次；Node 2/Node 7 不再另乘或另加减分。"""

    def test_compute_sector_scores_is_pure_strength(self):
        from src.got.nodes.aggregator import AggregatorNode

        agg = AggregatorNode.__new__(AggregatorNode)
        d = detail("880001", "加速", strength=70.0,
                   lifecycle=LifecycleInfo(phase="acceleration", days_since_launch=5,
                                           continuous_phase=PHASE_EXPANSION, time_weight=0.98))
        score, *_ = agg._compute_sector_scores("加速", d)
        self.assertAlmostEqual(score, 70.0, places=4)

    def test_time_weight_applied_once_when_ranking_enabled(self):
        from src.got.nodes.aggregator import AggregatorNode

        d = detail("880001", "成熟", strength=80.0,
                   lifecycle=LifecycleInfo(phase="mature", days_since_launch=15,
                                           continuous_phase=PHASE_MATURE, time_weight=0.73))
        row = ("成熟", 90.0, "neutral", "neutral", d, "mainline",
               {"role": "mainline", "tier": "A", "quality": "strong", "mainline_days": 15}, {})
        with mock.patch.dict(os.environ, {"GOT_NODE2_TIME_WEIGHT_RANKING": "1"}):
            patched = AggregatorNode._apply_lifecycle_time_weight([row])
        self.assertAlmostEqual(patched[0][1], 90.0 * 0.73, places=4)
        self.assertEqual(patched[0][-1]["_lifecycle_time_weight"], 0.73)
        agg = AggregatorNode.__new__(AggregatorNode)
        base, *_ = agg._compute_sector_scores("成熟", d)
        self.assertAlmostEqual(base, 80.0, places=4)
        self.assertAlmostEqual(base * d.lifecycle.time_weight, 58.4, places=4)

    def test_classify_orders_by_composite_only(self):
        from src.got.nodes.aggregator import AggregatorNode

        agg = AggregatorNode.__new__(AggregatorNode)
        old = detail("880001", "老波", strength=90.0)
        new = detail("880002", "新波", strength=85.0)
        cands = [
            ("老波", 90.0, "neutral", "neutral", old, "mainline"),
            ("新波", 85.0, "neutral", "neutral", new, "mainline"),
        ]
        classification = agg._classify_all_sectors(list(cands), top_n=1)
        self.assertEqual(classification.get("老波"), "actionable")
        self.assertEqual(classification.get("新波"), "caution")

    def test_missing_lifecycle_weight_is_one(self):
        from src.got.nodes.aggregator import AggregatorNode

        d = detail("880002", "中性", strength=60.0, lane_hint="neutral")
        row = ("中性", 60.0, "neutral", "neutral", d, "mainline", {}, {})
        patched = AggregatorNode._apply_lifecycle_time_weight([row])
        self.assertAlmostEqual(patched[0][1], 60.0, places=4)


class TestShortHistoryBreakSignals(TestCase):
    """<20 根 K 线时 MA20/20 日高不可算 → None，不误判破位。"""

    node = SectorAnalysisNode(use_mock=True)

    @staticmethod
    def _df(n: int) -> pd.DataFrame:
        return pd.DataFrame({"close": [100.0 + i for i in range(n)]})

    def test_15_bars_ma20_unknown(self):
        chg, above, high20, level = self.node._compute_break_signals(
            self._df(15), {"name": "新概念"},
            overheat=SimpleNamespace(level="normal"),
        )
        self.assertIsNotNone(chg)
        self.assertIsNone(above)
        self.assertIsNone(high20)
        self.assertIsNone(is_trend_broken(chg, above, high20, level, 0.0))

    def test_20_bars_ma20_known(self):
        chg, above, high20, level = self.node._compute_break_signals(
            self._df(20), {"name": "老板块"},
            overheat=SimpleNamespace(level="normal"),
        )
        self.assertIsNotNone(above)
        self.assertIsNotNone(high20)
        self.assertFalse(is_trend_broken(chg, above, high20, level, 0.0))

    def test_3_bars_all_unknown(self):
        chg, above, high20, level = self.node._compute_break_signals(
            self._df(3), {"name": "数据不足"},
            overheat=SimpleNamespace(level="normal"),
        )
        self.assertIsNone(chg)
        self.assertIsNone(above)
        self.assertIsNone(high20)
        self.assertIsNone(is_trend_broken(chg, above, high20, level, 0.0))

    def test_short_history_evidence_is_unknown_not_broken(self):
        evidence = build_lifecycle_evidence(
            D0, bar_complete=True,
            trend_window={"r5": 0.045, "r10": 0.09, "high20_dist": -0.02, "close": 115.0},
            break_signals={
                "price_chg_5d": 0.045, "above_ma20": None, "high20_pos": None,
                "overheat_level": "normal", "score_drop": 0.0,
            },
        )
        self.assertIsNone(evidence.trend_broken)


class TestPoolDetailBackfill(TestCase):
    def test_phase_lookup_backfills_synthetic_detail(self):
        from src.got.nodes.aggregator import AggregatorNode

        info = launch_info(score=0.7, age=3)
        sector = SectorContext(
            strength_lookup={"池外启动": 62.0},
            phase_lookup={"池外启动": info.model_dump(mode="json")},
        )
        cand = AmbushCandidate(
            sector_name="池外启动", sector_code="880999",
            catalyst_score=0.0, category_tag="test", accumulation_detail="test",
        )
        resolved = AggregatorNode._resolve_pool_sector_detail(sector, cand)
        self.assertIsNotNone(resolved)
        self.assertIsNotNone(resolved.lifecycle)
        self.assertEqual(resolved.lifecycle.continuous_phase, PHASE_LAUNCH)
        self.assertEqual(resolved.lifecycle.days_since_launch, 3)
        self.assertEqual(resolved.lane_hint, "ambush")


if __name__ == "__main__":
    import unittest

    unittest.main()
