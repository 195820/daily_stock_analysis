# -*- coding: utf-8 -*-
"""Node 6 `regime.py` 抽离核心单测。

覆盖：
- `compute_market_regime`：bull / bear / transition 三态 + attack_power 双档熔断
- `apply_regime_state_machine`：冷启动、首次待确认、次日确认（注入 today）
- jump 模型纯函数：阈值态、argmin 切换与 tie、dwell
- `build_news_override`：高置信利空触发/夹取、低置信或正面忽略、空输入 None

全部使用 SimpleNamespace 构造输入，无网络、无 LLM、无真实归档文件。
"""

import os
import sys
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.got.node6 import regime as regime_mod  # noqa: E402
from src.got.schemas import MarketRegime, NewsContext  # noqa: E402


# =============================================================================
# compute_market_regime
# =============================================================================

def _make_inputs(
    *,
    adx: float = 20.0,
    tech_score: float = 0.0,
    attack_power: float | None = 0.5,
    market_direction: str = "分化",
    institutional: float = 0.0,
    news_impact: float = 0.0,
    fear_greed: float = 0.5,
    sentiment_stage: str = "neutral",
    sentiment_momentum: float = 0.0,
    cross_index: float = 0.5,
    single_dimension: bool = False,
    features: list | None = None,
    news_status: str | None = None,
):
    """构造 5 个 context（只设被读取字段，避免依赖完整 Pydantic 校验）。"""
    market = SimpleNamespace(
        tech_growth=SimpleNamespace(
            regime_metadata=SimpleNamespace(adx_value=adx),
            cross_index_consistency=cross_index,
            score=tech_score,
        ),
        market_state=(
            None if attack_power is None
            else SimpleNamespace(attack_power=attack_power)
        ),
    )
    sector = SimpleNamespace(
        market_direction=market_direction,
        features=features or [],
    )
    capital = SimpleNamespace(
        institutional_score=institutional,
        single_dimension=single_dimension,
    )
    news_kwargs = {"impact_score": news_impact}
    if news_status is not None:
        news_kwargs["status"] = news_status
    news = SimpleNamespace(**news_kwargs)
    sentiment = SimpleNamespace(
        fear_greed_index=fear_greed,
        sentiment_stage=sentiment_stage,
        sentiment_momentum=sentiment_momentum,
    )
    return market, sector, capital, news, sentiment


class TestComputeMarketRegime:
    """`compute_market_regime` 三态与熔断语义。"""

    def test_bull_fixture(self):
        inputs = _make_inputs(
            adx=30.0,
            tech_score=0.5,
            market_direction="普涨",
            institutional=0.5,
            news_impact=0.5,
        )
        regime = regime_mod.compute_market_regime(*inputs)
        assert regime.regime == "bull"
        # 0.3 + 0.3 + 0.1 + 0.1 = 0.8
        assert regime.raw_regime_score == pytest.approx(0.8)
        assert regime.risk_budget == pytest.approx(0.743)
        assert "regime_score=0.80" in regime.macro_overlay

    def test_bear_fixture(self):
        inputs = _make_inputs(
            adx=30.0,
            tech_score=-0.5,
            market_direction="普跌",
            institutional=-0.5,
            news_impact=-0.5,
            fear_greed=0.2,
            sentiment_stage="pessimism",
            sentiment_momentum=-1.0,
        )
        regime = regime_mod.compute_market_regime(*inputs)
        assert regime.regime == "bear"
        # raw 累加 -1.05 → clip 到 -1.0
        assert regime.raw_regime_score == pytest.approx(-1.0)
        assert regime.risk_budget == pytest.approx(0.3)
        assert "板块普跌" in regime.macro_overlay

    def test_transition_fixture(self):
        inputs = _make_inputs()
        regime = regime_mod.compute_market_regime(*inputs)
        assert regime.regime == "transition"
        assert regime.raw_regime_score == pytest.approx(0.0)
        assert regime.risk_budget == pytest.approx(0.5)

    def test_attack_power_band2_breaker(self):
        """attack_power=0.17 + bull 输入 → 档 2 压回 transition。"""
        inputs = _make_inputs(
            adx=20.0,
            tech_score=0.4,
            attack_power=0.17,
            market_direction="普涨",
            institutional=0.9,
        )
        with patch.dict(os.environ, {"GOT_WINRATE_STEP1_ENABLED": "1"}):
            regime = regime_mod.compute_market_regime(*inputs)
        assert regime.regime == "transition"
        assert regime.raw_regime_score == pytest.approx(0.25)

    def test_attack_power_breaker_disabled(self):
        """反证：关闭 Step 1 后同输入判 bull。"""
        inputs = _make_inputs(
            adx=20.0,
            tech_score=0.4,
            attack_power=0.17,
            market_direction="普涨",
            institutional=0.9,
        )
        with patch.dict(os.environ, {"GOT_WINRATE_STEP1_ENABLED": "0"}):
            regime = regime_mod.compute_market_regime(*inputs)
        assert regime.regime == "bull"
        assert regime.raw_regime_score == pytest.approx(0.494)

    def test_mainline_count_groups_by_family(self):
        """mainline 族计数：同族去重、非 mainline 车道忽略。"""
        features = [
            SimpleNamespace(lane_hint="mainline", frame_group="AI", name="A"),
            SimpleNamespace(lane_hint="mainline", frame_group="AI", name="B"),
            SimpleNamespace(lane_hint="mainline", frame_group="机器人", name="C"),
            SimpleNamespace(lane_hint="launch", frame_group="半导体", name="D"),
        ]
        inputs = _make_inputs(features=features)
        regime = regime_mod.compute_market_regime(*inputs)
        assert regime.mainline_count == 2

    def test_non_normal_news_status_is_ignored(self):
        """Node4 降级/失败时消息面不计入 regime 分；无 status 字段仍按 normal 处理。"""
        normal = regime_mod.compute_market_regime(*_make_inputs(news_impact=0.5))
        assert normal.raw_regime_score == pytest.approx(0.1)
        for status in ("degraded", "partial", "failed"):
            degraded = regime_mod.compute_market_regime(
                *_make_inputs(news_impact=0.5, news_status=status)
            )
            assert degraded.raw_regime_score == pytest.approx(0.0)
            assert degraded.news_impact_score == 0.0


# =============================================================================
# apply_regime_state_machine
# =============================================================================

def _make_regime(raw: str = "bull") -> MarketRegime:
    return MarketRegime(regime=raw, risk_budget=0.6)


class TestApplyRegimeStateMachine:
    """状态机冷启动/待确认/确认切换；持久化读取全部 monkeypatch。"""

    @pytest.fixture(autouse=True)
    def _reset_oscillation_env(self, monkeypatch):
        """隔离宿主环境：缺省走 §7.1 新行为（非 legacy）。"""
        monkeypatch.delenv("DISABLE_REGIME_OSCILLATION_FIX", raising=False)

    def test_cold_start(self):
        with patch.object(regime_mod, "load_previous_regime_state", return_value=None), \
             patch.object(regime_mod, "load_regime_state_history", return_value=[]):
            result = regime_mod.apply_regime_state_machine(
                _make_regime("bear"), today=date(2026, 12, 9),
            )
        assert result.regime == "bear"
        assert result.dwell_days == 1
        assert result.previous_regime is None
        assert result.transition_count == 0
        assert result.transition_pending is None
        assert result.pinned_days == 0
        assert result.transition_events is None

    def test_first_appearance_pending(self):
        """raw != previous 且 ≠ pending → 保持昨日，挂起新 raw，钉住 +1。"""
        prev_state = {
            "regime": "bull",
            "dwell_days": 5,
            "previous_regime": "transition",
            "transition_count": 1,
            "transition_pending": None,
            "pinned_days": 0,
            "transition_events": [],
        }
        history = [("20261208", "bull")]
        with patch.object(regime_mod, "load_previous_regime_state", return_value=prev_state), \
             patch.object(regime_mod, "load_regime_state_history", return_value=history):
            result = regime_mod.apply_regime_state_machine(
                _make_regime("bear"), today=date(2026, 12, 9),
            )
        assert result.regime == "bull"
        assert result.dwell_days == 6
        assert result.previous_regime == "bull"
        assert result.transition_pending == "bear"
        assert result.pinned_days == 1
        # 未确认切换：不追加今日事件（迁移种子为空 → 空列表）
        assert result.transition_events == []
        assert result.transition_count == 0

    def test_confirmed_switch_records_injected_date(self):
        """raw == pending → 确认切换，事件日使用注入的 today 而非系统日期。"""
        prev_state = {
            "regime": "bull",
            "dwell_days": 5,
            "previous_regime": "transition",
            "transition_count": 0,
            "transition_pending": "bear",
            "pinned_days": 0,
            "transition_events": [],
        }
        history = [("20261208", "bull")]
        with patch.object(regime_mod, "load_previous_regime_state", return_value=prev_state), \
             patch.object(regime_mod, "load_regime_state_history", return_value=history):
            result = regime_mod.apply_regime_state_machine(
                _make_regime("bear"), today=date(2026, 12, 9),
            )
        assert result.regime == "bear"
        assert result.dwell_days == 1
        assert result.transition_pending is None
        assert result.pinned_days == 0
        assert result.transition_events == ["20261209"]
        assert result.transition_count == 1
        assert result.regime_switch_exempt is False

    def test_pinned_exemption_forces_switch(self):
        """钉满 3 日 → 直接确认当日 raw（豁免两日确认），事件幂等记今日。"""
        prev_state = {
            "regime": "bull",
            "dwell_days": 5,
            "previous_regime": "transition",
            "transition_count": 1,
            "transition_pending": "transition",
            "pinned_days": 3,
            "transition_events": ["20261201"],
        }
        history = [("20261208", "bull")]
        with patch.object(regime_mod, "load_previous_regime_state", return_value=prev_state), \
             patch.object(regime_mod, "load_regime_state_history", return_value=history):
            result = regime_mod.apply_regime_state_machine(
                _make_regime("bear"), today=date(2026, 12, 9),
            )
        assert result.regime == "bear"
        assert result.dwell_days == 1
        assert result.pinned_days == 0
        assert result.transition_pending is None
        assert result.regime_switch_exempt is True
        # 窗口外旧事件被裁掉，仅保留今日确认事件
        assert result.transition_events == ["20261209"]
        assert result.transition_count == 1

    def test_legacy_mode_does_not_record_events(self):
        """DISABLE_REGIME_OSCILLATION_FIX=true → 旧行为：事件 None、输出 diff 计数。"""
        prev_state = {
            "regime": "bull",
            "dwell_days": 5,
            "previous_regime": "transition",
            "transition_count": 0,
            "transition_pending": "bear",
            "pinned_days": 0,
            "transition_events": [],
        }
        history = [("20261208", "bull")]
        with patch.dict(os.environ, {"DISABLE_REGIME_OSCILLATION_FIX": "true"}), \
             patch.object(regime_mod, "load_previous_regime_state", return_value=prev_state), \
             patch.object(regime_mod, "load_regime_state_history", return_value=history):
            result = regime_mod.apply_regime_state_machine(
                _make_regime("bear"), today=date(2026, 12, 9),
            )
        assert result.regime == "bear"
        assert result.transition_events is None
        assert result.transition_count == 0


# =============================================================================
# jump 模型纯函数
# =============================================================================

class TestJumpHelpers:
    def test_raw_threshold_state(self):
        assert regime_mod.raw_threshold_state(0.31) == "bull"
        assert regime_mod.raw_threshold_state(0.3) == "transition"
        assert regime_mod.raw_threshold_state(0.0) == "transition"
        assert regime_mod.raw_threshold_state(-0.3) == "transition"
        assert regime_mod.raw_threshold_state(-0.31) == "bear"

    def test_jump_argmin_switches_when_gain_exceeds_lambda(self):
        # raw=-0.36：bear 距离 0.06 + λ0.25 = 0.31 < transition 保持代价 0.36
        state, cost_stay = regime_mod.jump_argmin(-0.36, "transition", 0.25)
        assert state == "bear"
        assert cost_stay == pytest.approx(0.36)

    def test_jump_argmin_tie_keeps_previous(self):
        # raw=0.025：切换 transition 总代价 0.275 == 保持 bull 代价 0.275 → 保持
        state, cost_stay = regime_mod.jump_argmin(0.025, "bull", 0.25)
        assert state == "bull"
        assert cost_stay == pytest.approx(0.275)

    def test_jump_dwell_counts_matching_tail(self):
        history = [
            {"date": "20261204", "raw": 0.4, "regime": "bull"},
            {"date": "20261205", "raw": 0.1, "regime": "bull"},
            {"date": "20261208", "raw": 0.2, "regime": "transition"},
        ]
        # 尾部 0.2、0.1 的阈值态均为 transition，0.4 为 bull → 1 + 2 = 3
        assert regime_mod.jump_dwell(history, "transition") == 3

    def test_jump_dwell_stops_at_missing_raw(self):
        history = [
            {"date": "20261204", "raw": 0.1, "regime": "transition"},
            {"date": "20261205", "raw": None, "regime": "transition"},
        ]
        assert regime_mod.jump_dwell(history, "transition") == 1


# =============================================================================
# build_news_override
# =============================================================================

def _make_news(events: list) -> NewsContext:
    return NewsContext(
        overall_impact="negative",
        impact_score=-0.4,
        macro_events=events,
    )


class TestBuildNewsOverride:
    def test_high_confidence_negative_event_triggers(self):
        news = _make_news([{
            "title": "监管收紧",
            "direction": "negative",
            "confidence": 0.82,
            "impact_level": 2,
        }])
        result = regime_mod.build_news_override(news, 0.6)
        assert result is not None
        assert result.override is True
        assert result.original_position_limit == pytest.approx(0.6)
        assert result.overridden_position_limit == pytest.approx(0.4)
        assert result.validated_events == ["监管收紧"]
        assert result.reason == "macro_events:1 条高置信利空"

    def test_string_high_severity_triggers(self):
        news = _make_news([{
            "title": "关税落地",
            "direction": "negative",
            "confidence": 0.75,
            "impact_level": "high",
        }])
        result = regime_mod.build_news_override(news, 0.5)
        assert result is not None
        assert result.overridden_position_limit == pytest.approx(0.3)

    def test_impact_numeric_severity_triggers(self):
        news = _make_news([{
            "title": "制裁",
            "direction": "negative",
            "confidence": "0.9",
            "impact": 3,
        }])
        result = regime_mod.build_news_override(news, 0.5)
        assert result is not None
        assert result.overridden_position_limit == pytest.approx(0.3)

    def test_clamps_to_zero_floor(self):
        news = _make_news([{
            "title": "突发利空",
            "direction": "negative",
            "confidence": 0.8,
            "impact_level": 3,
        }])
        result = regime_mod.build_news_override(news, 0.1)
        assert result is not None
        assert result.overridden_position_limit == pytest.approx(0.0)

    def test_ignores_low_confidence_positive_and_low_severity(self):
        news = _make_news([
            {"title": "低置信", "direction": "negative", "confidence": 0.5, "impact_level": 3},
            {"title": "正面", "direction": "positive", "confidence": 0.9, "impact_level": 3},
            {"title": "低影响", "direction": "negative", "confidence": 0.9, "impact_level": 1},
        ])
        assert regime_mod.build_news_override(news, 0.6) is None

    def test_empty_and_malformed_events_return_none(self):
        assert regime_mod.build_news_override(_make_news([]), 0.6) is None
        malformed = SimpleNamespace(macro_events=[
            "not-a-dict",
            {"direction": "negative", "confidence": "bad", "impact_level": 3},
            {"direction": "negative", "confidence": 0.9},
        ])
        assert regime_mod.build_news_override(malformed, 0.6) is None

    def test_does_not_mutate_input_events(self):
        events = [{
            "title": "监管收紧",
            "direction": "negative",
            "confidence": 0.82,
            "impact_level": 2,
        }]
        snapshot = [dict(events[0])]
        regime_mod.build_news_override(_make_news(events), 0.6)
        assert events == snapshot
