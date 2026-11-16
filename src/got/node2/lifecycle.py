"""Node 2 生命周期：连续相位转移包装与风险状态映射（底层 sector_lifecycle）。"""

from __future__ import annotations

from datetime import date
from src.got.sector_lifecycle import LifecycleEvidence, LifecycleState, PHASE_DECLINE, PHASE_EXPANSION, PHASE_LAUNCH, PHASE_MATURE, lifecycle_state_from_prev_trend, lifecycle_weight, transition_lifecycle
from typing import Optional




class LifecycleMixin:
    """Node 2 生命周期：连续相位转移包装与风险状态映射（底层 sector_lifecycle）。"""

    @staticmethod
    def _apply_lifecycle_state_machine(
        state: LifecycleState,
        evidence: LifecycleEvidence,
    ) -> str:
        """交易/风险状态映射（enabled 唯一运行时入口，2026-11-05）。

        相位 → state：
          - launch（P1 回调兜底）+ 未破位 + 未过热衰竭 → active_mainline（2026-11-10 改：
            兜底走主线，不再占 ambush；旧 launch=早期趋势的 launch→ambush 接线已退役）
          - expansion + 未破位 + 未过热衰竭 → active_mainline
          - mature + 未破位：RRG lagging/weakening / 当日有弱观测 / 过热衰竭 → high_position_cooling，
            否则 active_mainline。**单日 RRG 变化只改风险状态，不改相位/anchor。**
          - decline → exhausted_mainline（与 Node 7 mature_exhausted 清仓语义一致）
          - dormant/未开段：仅当 `_check_defensive` 且未破位才 defensive_rotation，否则 neutral

        `trend_broken is None`（缺数据）→ neutral，不把缺数据当成可交易启动。
        defensive 只作风险覆盖：launch/expansion 不被抢成 neutral，decline 永远优先 exhausted。
        """
        phase = state.phase
        broken = evidence.trend_broken
        exhausted = evidence.overheat_level == "exhausted"
        rrg_q = evidence.rrg_quadrant

        if phase == PHASE_DECLINE:
            return "exhausted_mainline"

        if phase == PHASE_LAUNCH:
            if broken is False and not exhausted:
                return "active_mainline"
            return "neutral"

        if phase == PHASE_EXPANSION:
            if broken is False and not exhausted:
                return "active_mainline"
            return "neutral"

        if phase == PHASE_MATURE:
            if broken is not False:
                return "neutral"
            if rrg_q in ("lagging", "weakening") or state.weak_days > 0 or exhausted:
                return "high_position_cooling"
            if evidence.is_defensive:
                return "defensive_rotation"
            return "active_mainline"

        # dormant（含 data_status=unknown 且未开段）
        if evidence.is_defensive and broken is False:
            return "defensive_rotation"
        return "neutral"

    @staticmethod
    def _classify_lifecycle_state(
        previous: Optional[LifecycleState],
        evidence: LifecycleEvidence,
        calendar: list[date],
    ) -> LifecycleState:
        """连续相位转移入口（包装纯函数 `transition_lifecycle`）。"""
        return transition_lifecycle(previous, evidence, calendar)

    @staticmethod
    def _lifecycle_db_fields(
        state: Optional[LifecycleState], adapted_phase: Optional[str],
    ) -> dict:
        """`node2_sector_trends` 生命周期列（新旧列同源一次写全）。

        `lifecycle_phase` 存**适配后**下游 phase；原始连续相位只落
        `lifecycle_continuous_phase`。state=None（legacy）时全部为空，旧列行为不变。
        """
        return {
            "lifecycle_phase": adapted_phase,
            "lifecycle_continuous_phase": state.phase if state else None,
            "lifecycle_anchor_date": state.anchor_date if state else None,
            "lifecycle_phase_age": state.phase_age if state else None,
            "lifecycle_phase_dwell": state.phase_dwell if state else None,
            "lifecycle_healthy_days": state.healthy_days if state else None,
            "lifecycle_weak_days": state.weak_days if state else None,
            "lifecycle_peak_close": state.peak_close if state else None,
            "lifecycle_last_observation_date": state.last_observation_date if state else None,
            "lifecycle_transition_reason": state.transition_reason if state else None,
            "lifecycle_data_status": state.data_status if state else None,
            "lifecycle_time_weight": lifecycle_weight(state) if state else None,
        }

    @staticmethod
    def _lifecycle_state_from_record(rec) -> Optional[LifecycleState]:
        """从 `Node2SectorTrendRecord` 行构造 `LifecycleState`（缺列/缺值 → None）。"""
        if rec is None:
            return None
        return lifecycle_state_from_prev_trend({
            "lifecycle_anchor_date": getattr(rec, "lifecycle_anchor_date", None),
            "lifecycle_phase_age": getattr(rec, "lifecycle_phase_age", None),
            "lifecycle_phase_dwell": getattr(rec, "lifecycle_phase_dwell", None),
            "lifecycle_continuous_phase": getattr(rec, "lifecycle_continuous_phase", None),
            "lifecycle_healthy_days": getattr(rec, "lifecycle_healthy_days", None),
            "lifecycle_weak_days": getattr(rec, "lifecycle_weak_days", None),
            "lifecycle_peak_close": getattr(rec, "lifecycle_peak_close", None),
            "lifecycle_last_observation_date": getattr(rec, "lifecycle_last_observation_date", None),
            "lifecycle_transition_reason": getattr(rec, "lifecycle_transition_reason", None),
            "lifecycle_data_status": getattr(rec, "lifecycle_data_status", None),
        })

