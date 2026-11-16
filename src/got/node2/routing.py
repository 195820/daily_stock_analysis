"""Node 2 标签推导：风险 / 车道提示 / 分组层级。

`derive_labels` 是 v2 唯一的「状态 → 标签」出口：它把相位机的一步映射结果转成
SectorDetail 的三个标签字段，**不产生任何列表/桶/截断**。分组与候选由 Node 6 依
`lane_hint` + `candidate_universe` 自行融合（`aggregator._build_groups_from_features`）。
"""

from __future__ import annotations

from typing import Optional

from src.got.node2.constants import ACCUMULATION_WATCH_FLOOR
from src.got.sector_lifecycle import PHASE_DORMANT, PHASE_LAUNCH, LifecycleState

# 相位机一步映射结果 → 风险标签
_RISK_BY_ROUTE = {
    "high_position_cooling": "cooling",
    "exhausted_mainline": "exhausted",
    "defensive_rotation": "defensive",
}

# 风险标签 → 车道提示（相位机已裁决的板块）
_LANE_BY_ROUTE = {
    "high_position_cooling": "cooling",
    "exhausted_mainline": "exhausted",
    "defensive_rotation": "defensive",
}

# 相位机认为「属主线风险状态」的集合（tier 只对它们有意义）
_MAINLINE_FAMILY_ROUTES = {"active_mainline", "high_position_cooling", "exhausted_mainline"}


def derive_labels(
    *,
    route_state: str,
    lifecycle: Optional[LifecycleState],
    is_defensive: bool,
    accumulation_score: Optional[float],
    tier: Optional[str],
) -> tuple[str, str, Optional[str]]:
    """相位机一步映射结果 → `(risk, lane_hint, tier_hint)`。

    Args:
        route_state: `_apply_lifecycle_state_machine` 的返回值
            （active_mainline / high_position_cooling / exhausted_mainline /
            defensive_rotation / neutral）
        lifecycle: 当日连续相位（enable 下始终存在；None 视为无相位信息）
        is_defensive: `_check_defensive` 判定
        accumulation_score: 6 维吸筹分（None=不适用）
        tier: `_classify_mainline_tier` 输出（S/A/B）

    Returns:
        (risk, lane_hint, tier_hint)

    `lane_hint` 语义（**仅描述**，Node 6 可无视）：
    - `mainline`：expansion/mature 未破位未衰竭
    - `launch`：launch 相位（P1 回调兜底）未破位未衰竭
    - `cooling`：mature 判降温（RRG lagging/weakening、弱观测、过热衰竭）
    - `exhausted`：decline 相位
    - `defensive`：dormant 且防守
    - `ambush`：dormant + 吸筹分 ≥ ACCUMULATION_WATCH_FLOOR（只标注，不截断）
    - `neutral`：其余（破位/无相位/防守未成立）
    """
    risk = _RISK_BY_ROUTE.get(route_state, "normal")
    tier_hint = tier if route_state in _MAINLINE_FAMILY_ROUTES else None

    if route_state == "active_mainline":
        phase = lifecycle.phase if lifecycle is not None else None
        lane = "launch" if phase == PHASE_LAUNCH else "mainline"
        return risk, lane, tier_hint

    lane = _LANE_BY_ROUTE.get(route_state)
    if lane is not None:
        return risk, lane, tier_hint

    # neutral：只有 dormant + 吸筹达标才是埋伏车道提示；防守优先
    if is_defensive:
        return risk, "defensive", tier_hint
    if (
        lifecycle is not None
        and lifecycle.phase == PHASE_DORMANT
        and accumulation_score is not None
        and accumulation_score >= ACCUMULATION_WATCH_FLOOR
    ):
        return risk, "ambush", tier_hint
    return risk, "neutral", tier_hint
