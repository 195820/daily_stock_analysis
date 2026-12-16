"""Node 2 输出层（node2.v2）：特征行 / 高召回候选 / 观察清单。

v2 只做三件事：
1. `candidate_universe`：高召回候选 code 清单——**不施加** strength / lane / 吸筹阈值。
2. `launch_watch`：所有 `continuous_phase=launch` 的板块逐条留痕（只观察）。
3. 把 `analyzed` 原样交给输出（`features`），不再组装主线组/埋伏桶/降温桶。

主线组、候选短名单、A6 prompt 词表等**全部**由 Node 6 在同一 release 内自行融合
（`aggregator._build_groups_from_features` / `_pre_rank_features`）。
"""

from __future__ import annotations

import logging
from typing import Optional

from src.got.node2.constants import get_mainline_entry_max_dist
from src.got.node2.constants import _entry_distance
from src.got.schemas import SectorDetail
from src.got.sector_lifecycle import (
    PHASE_LAUNCH,
    REASON_BOOTSTRAP_UNKNOWN,
    REASON_MISSING_BAR,
)

logger = logging.getLogger(__name__)

# 候选宇宙最低 K 线根数（与 `_analyze_single_sector` 的评分下限一致）
NODE2_UNIVERSE_MIN_BARS = 20

# 盘中未收盘（bar_complete=False）可放行的 unknown 原因：仅缺当日 bar / 冷启动 bootstrap，
# 不含真正数据异常（如 hard_break 等）。
_INTRADAY_UNKNOWN_ALLOWED_REASONS = frozenset({
    REASON_MISSING_BAR,
    REASON_BOOTSTRAP_UNKNOWN,
})


class OutputMixin:
    """Node 2 输出层：特征/候选/观察清单（v2 无硬桶）。"""

    @staticmethod
    def _build_candidate_universe(
        analyzed: list[SectorDetail],
        bars_by_code: dict[str, int],
        *,
        bar_complete: bool = True,
    ) -> list[str]:
        """高召回候选板块 code 清单（零阈值，仅数据有效性门槛）。

        入选条件（精确）：
        - `bars_by_code[code] >= NODE2_UNIVERSE_MIN_BARS`（>=20 根有效收盘）
        - `lifecycle is not None` 且：
          - `lifecycle.data_status == "ok"`；或
          - `bar_complete is False` 且 `lifecycle.data_status == "unknown"` 且
            `lifecycle.transition_reason` 为 `missing_bar` / `bootstrap_unknown`
            （盘中未收盘的 pre-close 放宽：缺当日 bar 不算数据异常；真正的
            data anomaly 仍被排除）

        **不施加** `strength_score` / `lane_hint` / `accumulation_score` 阈值——排序与截断
        是 Node 6 的职责（`PRE_RANK_K`）。数据缺失/失败的板块不进 universe，只落
        `diagnostics.degradation_notes`。
        """
        codes: list[str] = []
        for detail in analyzed:
            if bars_by_code.get(detail.code, 0) < NODE2_UNIVERSE_MIN_BARS:
                continue
            lifecycle = detail.lifecycle
            if lifecycle is None:
                continue
            if lifecycle.data_status != "ok":
                if not (
                    not bar_complete
                    and lifecycle.data_status == "unknown"
                    and lifecycle.transition_reason in _INTRADAY_UNKNOWN_ALLOWED_REASONS
                ):
                    continue
            codes.append(detail.code)
        return sorted(codes)

    @staticmethod
    def _build_launch_watch(analyzed: list[SectorDetail]) -> list[dict]:
        """launch 相位观察（只观察）：所有 `continuous_phase=launch` 逐条留痕。

        `in_output` 表示 lane_hint 已把它落到主线道（mainline/launch）；未进主线的按
        `mainline_entry_dist` / `not_mainline` 区分（v2 无 Node 2 容量上限——容量由
        Node 6 的 `PRE_RANK_K` 与主线分组决定）。
        """
        max_dist = get_mainline_entry_max_dist()
        rows: list[dict] = []
        for detail in analyzed:
            lifecycle = detail.lifecycle
            if lifecycle is None or lifecycle.continuous_phase != PHASE_LAUNCH:
                continue
            in_output = detail.lane_hint in ("mainline", "launch")
            if in_output:
                dropped_reason: Optional[str] = None
            else:
                dist = _entry_distance(detail)
                dropped_reason = (
                    "mainline_entry_dist"
                    if dist is not None and max_dist is not None and dist > max_dist
                    else "not_mainline"
                )
            rows.append({
                "code": detail.code,
                "name": detail.name,
                "phase": lifecycle.phase,
                "continuous_phase": lifecycle.continuous_phase,
                "phase_age": lifecycle.days_since_launch,
                "phase_dwell": lifecycle.phase_dwell,
                "strength": round(float(detail.strength_score), 2),
                "lane_hint": detail.lane_hint,
                "risk": detail.risk,
                "launch_score": lifecycle.launch_score,
                "r5": detail.indicators.get("lifecycle_r5"),
                "r10": detail.indicators.get("lifecycle_r10"),
                "r5_pct": detail.indicators.get("lifecycle_r5_pct"),
                "high20_dist": detail.indicators.get("lifecycle_high20_dist"),
                "overheat_level": (detail.break_signals or {}).get("overheat_level"),
                "break_signals": detail.break_signals,
                "in_output": in_output,
                "dropped_reason": dropped_reason,
            })
        rows.sort(
            key=lambda r: (r["launch_score"] if r["launch_score"] is not None else -1.0),
            reverse=True,
        )
        return rows
