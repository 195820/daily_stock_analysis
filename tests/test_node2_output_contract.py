# -*- coding: utf-8 -*-
"""node2.v2 输出契约：SectorContext / Node2Diagnostics 序列化形状。

锁定三件事：
1. `sector.json` 只含 v2 键（旧桶键一个都不能出现）；
2. `features`/`candidate_universe`/`diagnostics` 各自承担「特征 / 高召回 / 观察」；
3. 观察清单非空且不参与候选（候选宇宙零阈值）。
"""

from __future__ import annotations

from datetime import date

from src.got.nodes.sector_analysis import SectorAnalysisNode
from src.got.schemas import DataQuality, LifecycleInfo, Node2Diagnostics, SectorContext, SectorDetail
from src.got.sector_lifecycle import PHASE_LAUNCH, PHASE_MATURE

D0 = date(2026, 11, 16)

LEGACY_KEYS = (
    "active_mainline", "ambush", "cooling_down", "exhausted_mainline",
    "defensive_rotation", "near_miss_ambush", "early_watch", "launch_watch",
    "accumulation_watch", "top_by_score",
)


def _lifecycle(phase: str, age: int = 4) -> LifecycleInfo:
    adapted = {PHASE_LAUNCH: "launch", PHASE_MATURE: "mature"}[phase]
    return LifecycleInfo(
        phase=adapted, days_since_launch=age, continuous_phase=phase,
        anchor_date=D0, phase_dwell=age, healthy_days=age, data_status="ok",
        time_weight=1.0,
    )


def _launch_board() -> SectorDetail:
    return SectorDetail(
        code="BK0001", name="启动板块", strength_score=72.0,
        indicators={"accumulation_score": 0.05, "pos_close": 10.0, "pos_high20": 10.4},
        lifecycle=_lifecycle(PHASE_LAUNCH), risk="normal", lane_hint="launch", tier_hint="A",
    )


def _ambush_board() -> SectorDetail:
    return SectorDetail(
        code="BK0002", name="低位吸筹", strength_score=48.0,
        indicators={"accumulation_score": 0.62},
        lifecycle=_lifecycle(PHASE_MATURE), risk="normal", lane_hint="ambush",
    )


def _build_context() -> SectorContext:
    node = SectorAnalysisNode(use_mock=True)
    boards = [_launch_board(), _ambush_board()]
    quality = DataQuality()
    return SectorContext(
        features=boards,
        candidate_universe=node._build_candidate_universe(boards, {b.code: 30 for b in boards}),
        diagnostics=node._build_diagnostics(boards, {"mode": "enabled"}, quality),
        strength_lookup={b.name: b.strength_score for b in boards},
    )


def test_serialized_context_has_no_legacy_bucket_keys():
    payload = _build_context().model_dump(mode="json")
    for key in LEGACY_KEYS:
        assert key not in payload, f"sector.json 不应再出现旧桶键 {key}"
    assert payload["schema_version"] == "node2.v2"


def test_serialized_context_carries_v2_blocks():
    payload = _build_context().model_dump(mode="json")
    assert payload["candidate_universe"] == ["BK0001", "BK0002"]
    assert {f["lane_hint"] for f in payload["features"]} == {"launch", "ambush"}
    for key in (
        "launch_watch", "accumulation_watch", "near_miss",
        "top_by_strength", "phase_data_quality", "degradation_notes",
    ):
        assert key in payload["diagnostics"]


def test_diagnostics_watchlists_non_empty_and_not_candidates():
    ctx = _build_context()
    assert ctx.diagnostics.launch_watch, "launch 相位必须留痕"
    assert ctx.diagnostics.accumulation_watch, "吸筹分>0 的板块必须进观察清单"
    assert ctx.diagnostics.top_by_strength
    # 观察清单不是候选：候选宇宙由数据有效性决定，观察成员不在其中也不影响
    assert set(ctx.candidate_universe) == {"BK0001", "BK0002"}


def test_diagnostics_model_is_explicit():
    diag = Node2Diagnostics()
    assert diag.launch_watch == []
    assert diag.near_miss == []
    assert diag.degradation_notes == []


def test_universe_is_sorted_and_threshold_free():
    node = SectorAnalysisNode(use_mock=True)
    weak = SectorDetail(
        code="BK9999", name="极弱", strength_score=0.5,
        indicators={"accumulation_score": 0.0},
        lifecycle=_lifecycle(PHASE_MATURE), risk="normal", lane_hint="neutral",
    )
    assert node._build_candidate_universe([weak], {"BK9999": 21}) == ["BK9999"]
