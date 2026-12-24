# -*- coding: utf-8 -*-
"""Node 1 相对波动率 + 有向状态缩放 + attack_power 归一化，以及 Node 7 仓位缓冲带单元测试。"""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.got.node7.risk import (
    POSITION_BUFFER_ENV_KEY,
    POSITION_BUFFER_WIDTH,
    apply_position_buffer,
    build_risk_plan,
)
from scripts.calibrate_node1_position_sizing import load_daily_records
from src.got.nodes.market_analysis import MarketAnalysisNode
from src.got.schemas import TimeframeGOTResult


def _make_price_series(daily_vol: float, n: int = 120, seed: int = 42) -> pd.Series:
    rng = np.random.default_rng(seed)
    rets = rng.normal(0.0, daily_vol, size=n)
    prices = 2000.0 * np.exp(np.cumsum(rets))
    return pd.Series(prices)


def _make_stable_vol_series(daily_vol: float = 0.02, n: int = 120) -> pd.Series:
    """交替正负收益构造稳态波动序列：20 日实现波动与长期滚动中位一致。"""
    rets = np.tile([daily_vol, -daily_vol], n // 2)
    prices = 2000.0 * np.exp(np.cumsum(rets))
    return pd.Series(prices)


def _tf(score: float, conf: float, ctype: str = "mixed_signals") -> TimeframeGOTResult:
    trend = "bullish" if score > 0.3 else ("bearish" if score < -0.3 else "neutral")
    return TimeframeGOTResult(
        unified_trend=trend,
        unified_score=score,
        contradiction_type=ctype,
        timeframe_confidence=conf,
    )


# ---------------------------------------------------------------------------
# Node 1: 相对波动率与有向状态缩放
# ---------------------------------------------------------------------------


def test_long_run_volatility_is_causal_and_falls_back_on_short_series():
    node = MarketAnalysisNode(use_mock=True)
    # 序列过短回退 0.30
    assert node._estimate_long_run_volatility(pd.Series([100.0, 101.0, 102.0])) == pytest.approx(0.30)

    # 正常 120 日序列：修改最后一日价格不应影响因果长期基准波动率
    s1 = _make_price_series(0.02, n=120, seed=7)
    s2 = s1.copy()
    s2.iloc[-1] = s2.iloc[-2] * 1.15  # 极端跳空仅发生在最新一日
    v1 = node._estimate_long_run_volatility(s1)
    v2 = node._estimate_long_run_volatility(s2)
    assert v1 == pytest.approx(v2, rel=1e-9)
    assert 0.15 < v1 < 0.50


def test_relative_vol_scaling_does_not_pin_at_half_for_normal_chinext_vol():
    node = MarketAnalysisNode(use_mock=True)
    # 常态波动（realized == long_run == 0.32）应锚定 1.0x，而不是旧版的 0.5x
    assert node._calculate_volatility_adjusted_position(0.32, target_vol=0.32) == pytest.approx(1.0)
    # 极端高波（realized=0.60 vs long_run=0.30）温和压仓但不低于 0.65 地板
    high_vol_scale = node._calculate_volatility_adjusted_position(0.60, target_vol=0.30)
    assert 0.65 <= high_vol_scale < 0.80
    # 低波环境（realized=0.15 vs long_run=0.30）封顶 1.20
    low_vol_scale = node._calculate_volatility_adjusted_position(0.15, target_vol=0.30)
    assert low_vol_scale == pytest.approx(1.20)


def test_regime_scaling_fixes_broad_decline_inversion():
    node = MarketAnalysisNode(use_mock=True)
    # 全面多头（bullish aligned）
    bull = node._calculate_regime_scaling(
        _tf(0.60, 1.0, "broad_advance"), cross_index_consistency=1.0, tech_score=0.50
    )
    # 震荡中性（divergent）
    neutral = node._calculate_regime_scaling(
        _tf(-0.05, 0.6, "mixed_signals"), cross_index_consistency=0.0, tech_score=0.00
    )
    # 全面下跌（broad_decline，高一致空头）
    bear = node._calculate_regime_scaling(
        _tf(-0.67, 1.0, "broad_decline"), cross_index_consistency=1.0, tech_score=-0.45
    )

    assert bull > neutral > bear
    assert bull >= 0.80
    assert 0.50 <= neutral <= 0.65
    assert 0.25 <= bear <= 0.40


def test_position_limit_v2_monotonic_and_attack_power_not_falsely_crushed():
    node = MarketAnalysisNode(use_mock=True)
    prices = _make_stable_vol_series(0.02, n=120)

    bull_res = node._calculate_position_limit_v2(
        _tf(0.60, 1.0, "broad_advance"),
        mid_trend="bullish",
        large_trend="bullish",
        price_history=prices,
        cross_index_consistency=1.0,
        tech_score=0.50,
    )
    neut_res = node._calculate_position_limit_v2(
        _tf(0.00, 0.7, "mixed_signals"),
        mid_trend="neutral",
        large_trend="neutral",
        price_history=prices,
        cross_index_consistency=0.2,
        tech_score=0.02,
    )
    bear_res = node._calculate_position_limit_v2(
        _tf(-0.67, 1.0, "broad_decline"),
        mid_trend="bearish",
        large_trend="bearish",
        price_history=prices,
        cross_index_consistency=1.0,
        tech_score=-0.45,
    )

    assert bull_res["position_limit"] > neut_res["position_limit"] > bear_res["position_limit"]
    assert 0.75 <= bull_res["position_limit"] <= 1.00
    assert 0.20 <= bear_res["position_limit"] <= 0.45

    # 中性市 attack_power 应远高于 0.30 熔断线
    ms_neut = node._build_market_state(
        tech_growth={"trend": "neutral", "score": 0.02, "consistency": "divergent"},
        timeframe_got=_tf(0.00, 0.7),
        today_change={"sh": 0.1, "sz": 0.2, "cy": 0.15},
        position_limit=neut_res["position_limit"],
        position_details=neut_res,
    )
    assert ms_neut.attack_power > 0.40


# ---------------------------------------------------------------------------
# Node 7: 无交易缓冲带（Carver / Gârleanu-Pedersen）
# ---------------------------------------------------------------------------


def test_apply_position_buffer_band_edge_and_zero_passthrough():
    assert POSITION_BUFFER_WIDTH == pytest.approx(0.08)
    # 带内不动
    assert apply_position_buffer(0.55, 0.50, 0.08) == pytest.approx(0.50)
    assert apply_position_buffer(0.43, 0.50, 0.08) == pytest.approx(0.50)
    # 上穿调至上沿
    assert apply_position_buffer(0.65, 0.50, 0.08) == pytest.approx(0.57)
    # 下穿调至下沿
    assert apply_position_buffer(0.35, 0.50, 0.08) == pytest.approx(0.43)
    # 0.0 硬停机直接穿透
    assert apply_position_buffer(0.0, 0.50, 0.08) == 0.0
    # 关闭缓冲或首日无前值直接返回目标
    assert apply_position_buffer(0.55, 0.50, 0.0) == pytest.approx(0.55)
    assert apply_position_buffer(0.55, None, 0.08) == pytest.approx(0.55)


def test_build_risk_plan_buffers_cross_day_and_is_idempotent_same_day(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "node7_buf.db"))
    state_file = tmp_path / "risk_state.json"
    portfolio = {"total_equity": 100000.0, "total_market_value": 20000.0, "total_cash": 80000.0}

    # Day 1: 无历史，直接采用 0.50
    p1 = build_risk_plan(
        SimpleNamespace(market_regime={"regime": "transition"}, final_position_limit=0.50),
        portfolio,
        as_of=date(2026, 12, 22),
        state_path=state_file,
    )
    assert p1.assessment.position_limit == pytest.approx(0.50)

    # Day 2: 目标微跌至 0.45（偏离 0.05 <= 0.08），缓冲带内保持 0.50
    p2 = build_risk_plan(
        SimpleNamespace(market_regime={"regime": "transition"}, final_position_limit=0.45),
        portfolio,
        as_of=date(2026, 12, 23),
        state_path=state_file,
    )
    assert p2.assessment.position_limit == pytest.approx(0.50)

    # Day 2 同日重跑：目标跌至 0.30（相对昨日 0.50 偏离 0.20 > 0.08），调至 0.38
    p2_rerun = build_risk_plan(
        SimpleNamespace(market_regime={"regime": "bear"}, final_position_limit=0.30),
        portfolio,
        as_of=date(2026, 12, 23),
        state_path=state_file,
    )
    assert p2_rerun.assessment.position_limit == pytest.approx(0.38)

    # 环境变量设为 0 可关闭缓冲
    monkeypatch.setenv(POSITION_BUFFER_ENV_KEY, "0")
    p3 = build_risk_plan(
        SimpleNamespace(market_regime={"regime": "bear"}, final_position_limit=0.35),
        portfolio,
        as_of=date(2026, 12, 24),
        state_path=state_file,
    )
    assert p3.assessment.position_limit == pytest.approx(0.35)


def test_calibration_reads_explicit_cross_field_and_falls_back_for_legacy(tmp_path):
    base = {
        "position_limit": 0.5,
        "realized_volatility": 0.3,
        "vol_adjusted_position": 1.0,
        "tech_growth": {
            "timeframe_got": {"timeframe_confidence": 0.8, "unified_score": 0.2}
        },
        "today_change": {"sh": 0.0, "sz": 0.0, "cy": 0.0},
    }
    for name, extra in (
        ("20261223", {"regime_scale": 0.65}),
        ("20261224", {"regime_scale": 0.50, "cross_index_consistency": 0.9}),
    ):
        day_dir = tmp_path / name
        day_dir.mkdir(parents=True)
        (day_dir / "market.json").write_text(
            json.dumps({**base, **extra}), encoding="utf-8"
        )

    records = load_daily_records(tmp_path)

    assert [r.date for r in records] == ["20261223", "20261224"]
    assert records[0].cross_cons == pytest.approx(0.5)  # 旧归档反推
    assert records[1].cross_cons == pytest.approx(0.9)  # 显式字段优先


def test_build_risk_plan_accepts_legacy_state_without_buffer_fields(tmp_path):
    state_file = tmp_path / "risk_state.json"
    state_file.write_text(
        json.dumps({"as_of": "2026-12-22", "streak": 0}), encoding="utf-8"
    )
    portfolio = {"total_equity": 100000.0, "total_market_value": 20000.0, "total_cash": 80000.0}

    # 升级首日：旧状态无缓冲锚点，直接采用目标并升级落盘字段
    p1 = build_risk_plan(
        SimpleNamespace(market_regime={"regime": "transition"}, final_position_limit=0.60),
        portfolio,
        as_of=date(2026, 12, 23),
        state_path=state_file,
    )
    assert p1.assessment.position_limit == pytest.approx(0.60)
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved == {
        "as_of": "2026-12-23",
        "streak": 0,
        "buffered_position_limit": 0.6,
    }

    # 次日起恢复缓冲：0.60 -> 0.45 偏离 0.15 > 0.08，调至 0.53
    p2 = build_risk_plan(
        SimpleNamespace(market_regime={"regime": "bear"}, final_position_limit=0.45),
        portfolio,
        as_of=date(2026, 12, 24),
        state_path=state_file,
    )
    assert p2.assessment.position_limit == pytest.approx(0.53)
