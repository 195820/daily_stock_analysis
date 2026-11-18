# -*- coding: utf-8 -*-
"""node2.v2 特征行契约：标签推导、候选宇宙、吸筹分载体。

fixture 三板：launch 相位 / dormant+吸筹 / dormant+防守——三者都必须进候选宇宙
（零阈值），车道标签分别 launch / ambush / defensive，诊断清单不得反向改变候选。
"""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from src.got.node2.constants import ACCUMULATION_WATCH_FLOOR
from src.got.node2.routing import derive_labels
from src.got.nodes.sector_analysis import SectorAnalysisNode
from src.got.schemas import (
    DataQuality,
    KeyLevels,
    LifecycleInfo,
    MarketContext,
    RegimeMetadata,
    SectorContext,
    SectorDetail,
    Signal,
    StyleSignal,
    TechGrowthSignal,
    TimeframeGOTResult,
    TimeframeSignals,
)
from src.got.sector_lifecycle import (
    PHASE_DORMANT,
    PHASE_LAUNCH,
    PHASE_MATURE,
    LifecycleState,
)

D0 = date(2026, 11, 16)


def _lc_state(phase: str, age: int = 3, anchor: date | None = D0) -> LifecycleState:
    return LifecycleState(
        phase=phase, anchor_date=anchor, phase_age=age, phase_dwell=age,
        healthy_days=age, weak_days=0, peak_close=10.0,
        last_observation_date=D0, transition_reason="test", data_status="ok",
    )


def _lifecycle(phase: str, age: int = 3) -> LifecycleInfo:
    adapted = {PHASE_LAUNCH: "launch", PHASE_MATURE: "mature", PHASE_DORMANT: None}[phase]
    return LifecycleInfo(
        phase=adapted, days_since_launch=age, continuous_phase=phase,
        anchor_date=D0, phase_dwell=age, healthy_days=age, data_status="ok",
    )


def _board(code: str, name: str, *, phase: str, strength: float = 60.0,
           accumulation: float = 0.0, is_defensive: bool = False,
           lane: str = "neutral", risk: str = "normal") -> SectorDetail:
    return SectorDetail(
        code=code, name=name, strength_score=strength,
        indicators={"accumulation_score": accumulation, "price_momentum": 0.5},
        lifecycle=_lifecycle(phase),
        risk=risk, lane_hint=lane, tier_hint=None, is_defensive=is_defensive,
    )


def _three_boards() -> list[SectorDetail]:
    return [
        _board("BK0001", "启动板块", phase=PHASE_LAUNCH, strength=70.0,
               accumulation=0.10, lane="launch"),
        _board("BK0002", "低位吸筹", phase=PHASE_DORMANT, strength=45.0,
               accumulation=ACCUMULATION_WATCH_FLOOR + 0.05, lane="ambush"),
        _board("BK0003", "防守板块", phase=PHASE_DORMANT, strength=40.0,
               is_defensive=True, lane="defensive", risk="defensive"),
    ]


def test_three_fixture_boards_all_in_candidate_universe():
    node = SectorAnalysisNode(use_mock=True)
    boards = _three_boards()
    bars = {b.code: 40 for b in boards}
    assert node._build_candidate_universe(boards, bars) == ["BK0001", "BK0002", "BK0003"]


def test_lane_hint_mapping_for_fixture_boards():
    launch_board, ambush_board, defensive_board = _three_boards()
    assert launch_board.lane_hint == "launch"
    assert ambush_board.lane_hint == "ambush"
    assert defensive_board.lane_hint == "defensive"


def test_derive_labels_launch_and_ambush_and_defensive():
    assert derive_labels(
        route_state="active_mainline", lifecycle=_lc_state(PHASE_LAUNCH),
        is_defensive=False, accumulation_score=0.1, tier="A",
    ) == ("normal", "launch", "A")
    assert derive_labels(
        route_state="neutral", lifecycle=_lc_state(PHASE_DORMANT),
        is_defensive=False, accumulation_score=ACCUMULATION_WATCH_FLOOR, tier="B",
    )[1] == "ambush"
    assert derive_labels(
        route_state="defensive_rotation", lifecycle=_lc_state(PHASE_DORMANT),
        is_defensive=True, accumulation_score=0.0, tier="B",
    ) == ("defensive", "defensive", None)


def test_accumulation_score_lives_in_indicators():
    """v2 删除 `SectorDetail.accumulation_score` 字段，改由 indicators 承载。"""
    detail = _board("BK0009", "吸筹", phase=PHASE_DORMANT, accumulation=0.42)
    assert "accumulation_score" not in detail.model_dump()
    assert detail.indicators["accumulation_score"] == 0.42


def test_sector_detail_has_no_removed_fields():
    dumped = SectorDetail(code="BK1", name="x", strength_score=1.0).model_dump()
    for removed in (
        "state", "lane", "tier", "mainline_quality", "recommended_action", "entry_role",
        "mainline_days", "wave_days", "wave_start_date", "wave_peak_strength",
        "near_miss_conditions", "exit_pressure_days",
    ):
        assert removed not in dumped, f"{removed} 应已从 SectorDetail 删除"


def test_diagnostics_do_not_change_candidate_universe():
    """观察清单非空，但候选宇宙只由数据有效性决定（不被诊断截断）。"""
    from src.got.schemas import DataQuality

    node = SectorAnalysisNode(use_mock=True)
    boards = _three_boards()
    diagnostics = node._build_diagnostics(boards, {"mode": "enabled"}, DataQuality())
    assert diagnostics.accumulation_watch  # 吸筹分>0 的板块进观察清单
    assert node._build_candidate_universe(boards, {b.code: 30 for b in boards}) == [
        "BK0001", "BK0002", "BK0003",
    ]


def test_context_defaults_to_v2_schema_version():
    ctx = SectorContext()
    assert ctx.schema_version == "node2.v2"
    dumped = ctx.model_dump()
    for legacy in (
        "active_mainline", "exhausted_mainline", "ambush", "near_miss_ambush",
        "defensive_rotation", "cooling_down", "top_by_score", "early_watch",
        "launch_watch", "accumulation_watch",
    ):
        assert legacy not in dumped, f"{legacy} 应已从 SectorContext 删除"


def test_calc_ma60_bias_requires_60_valid_bars():
    node = SectorAnalysisNode(use_mock=True)
    assert node._calc_ma60_bias(pd.DataFrame({"close": [10.0] * 59})) is None
    assert node._calc_ma60_bias(pd.DataFrame({"close": [10.0] * 59 + [float("nan")]})) is None

    df = pd.DataFrame({"close": [10.0] * 60})
    assert node._calc_ma60_bias(df) == pytest.approx(0.0)

    df2 = pd.DataFrame({"close": [10.0] * 59 + [12.0]})
    expected = 12.0 / ((10.0 * 59 + 12.0) / 60.0) - 1.0
    assert node._calc_ma60_bias(df2) == pytest.approx(expected)


def test_analyze_single_sector_emits_ma60_bias():
    sig = Signal(trend="bullish", score=0.5)
    signals = TimeframeSignals(short_term=sig, medium_term=sig, long_term=sig)
    style = StyleSignal(trend="bullish", score=0.5, signals=signals)
    tech = TechGrowthSignal(
        trend="bullish", score=0.6, signals=signals,
        timeframe_got=TimeframeGOTResult(unified_trend="bullish", unified_score=0.6),
        regime_metadata=RegimeMetadata(
            adx_value=25.0, regime="trending", volatility_regime="normal",
        ),
    )
    market = MarketContext(
        tech_growth=tech, mid_small_cap=style, large_cap=style,
        position_limit=0.6, confidence=0.7, key_levels=KeyLevels(),
    )
    klines = []
    for i in range(60):
        close = 12.0 if i == 59 else 10.0
        klines.append({
            "date": f"2026-01-{i + 1:02d}" if i < 31 else f"2026-02-{i - 30:02d}",
            "open": close - 0.02, "high": close + 0.05, "low": close - 0.05,
            "close": close, "volume": 1_000_000 + i, "amount": 1_000_000.0,
            "up_count": 60, "down_count": 40,
        })

    detail = SectorAnalysisNode(use_mock=True)._analyze_single_sector(
        {"code": "BK0001", "name": "测试板块", "klines": klines,
         "up_count": 60, "down_count": 40},
        market,
        DataQuality(),
        ranked_indicators={
            "price_momentum": 0.5, "turnover_expansion": 0.5,
            "relative_strength": 0.5, "breadth_health": 0.5,
        },
    )
    assert detail is not None
    expected = 12.0 / ((10.0 * 59 + 12.0) / 60.0) - 1.0
    assert detail.indicators["ma60_bias"] == pytest.approx(expected)
