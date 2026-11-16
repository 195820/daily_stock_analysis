"""Node 2 诊断（node2.v2）：观察清单与降级留痕。

诊断产物**只观察**：不构成候选资格、不参与 Node 6 短名单、不改评分。
"""

from __future__ import annotations

import logging
from typing import Sequence

from src.got.node2.constants import (
    ACCUMULATION_NEAR_MISS_FLOOR,
    ACCUMULATION_WATCH_FLOOR,
)
from src.got.schemas import DataQuality, Node2Diagnostics, SectorDetail

logger = logging.getLogger(__name__)

# 观察清单容量（诊断口径，与候选/选股通道无关）
ACCUMULATION_WATCH_LIMIT = 16
NEAR_MISS_LIMIT = 10
TOP_BY_STRENGTH_LIMIT = 5


class DiagnosticsMixin:
    """Node 2 诊断：降级摘要 + 观察清单构造。"""

    def _build_degradation_summary(self, quality: DataQuality) -> str:
        """生成人可读的降级摘要，注入 reasoning.md 和 LLM prompt。"""
        parts = []
        if quality.board_fetch_stats:
            stats = quality.board_fetch_stats
            failed = stats.get("failed", 0)
            total = stats.get("total", 0)
            if failed > 0:
                parts.append(f"⚠️ {failed}/{total} 个板块 K 线获取失败")

        if quality.effective_dimensions:
            inactive = [
                dim for dim, ok in quality.effective_dimensions.items() if not ok
            ]
            if inactive:
                parts.append(f"⚠️ 失效维度: {', '.join(inactive)}")

        if quality.fetch_failed_fields:
            sample = quality.fetch_failed_fields[:5]
            parts.append(f"⚠️ 失败板块: {', '.join(sample)}")

        if not parts:
            return "✅ 数据质量正常，所有维度有效"
        return "；".join(parts)

    @staticmethod
    def _accumulation_of(detail: SectorDetail) -> float:
        """吸筹分读取（`indicators["accumulation_score"]`，缺失按 0）。"""
        try:
            return float((detail.indicators or {}).get("accumulation_score") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    def _build_accumulation_watch(
        self,
        analyzed: list[SectorDetail],
        limit: int = ACCUMULATION_WATCH_LIMIT,
    ) -> list[dict]:
        """低位吸筹观察：按 6 维吸筹分降序 Top N（**只观察，不路由**）。"""
        rows: list[dict] = []
        for detail in analyzed:
            score = self._accumulation_of(detail)
            if score <= 0:
                continue
            rows.append({
                "code": detail.code,
                "name": detail.name,
                "lane_hint": detail.lane_hint,
                "strength": round(float(detail.strength_score), 2),
                "accumulation_score": score,
            })
        rows.sort(key=lambda r: r["accumulation_score"], reverse=True)
        return rows[:limit]

    def _build_near_miss(self, analyzed: list[SectorDetail]) -> list[dict]:
        """吸筹近失（`ACCUMULATION_NEAR_MISS_FLOOR <= score < ACCUMULATION_WATCH_FLOOR`）。

        仅诊断：v1 把「吸筹近失」当作「启动近失」路由给 Node 6 蓄水池，v2 不再这样做。
        """
        rows: list[dict] = []
        for detail in analyzed:
            score = self._accumulation_of(detail)
            if not (ACCUMULATION_NEAR_MISS_FLOOR <= score < ACCUMULATION_WATCH_FLOOR):
                continue
            rows.append({
                "code": detail.code,
                "name": detail.name,
                "lane_hint": detail.lane_hint,
                "strength": round(float(detail.strength_score), 2),
                "accumulation_score": score,
                "distance_to_floor": round(ACCUMULATION_WATCH_FLOOR - score, 4),
            })
        rows.sort(key=lambda r: r["accumulation_score"], reverse=True)
        return rows[:NEAR_MISS_LIMIT]

    @staticmethod
    def _build_top_by_strength(
        analyzed: list[SectorDetail],
        limit: int = TOP_BY_STRENGTH_LIMIT,
    ) -> list[dict]:
        """按 strength_score 降序 Top N（参考用，不代表达标）。"""
        rows = [
            {
                "code": detail.code,
                "name": detail.name,
                "lane_hint": detail.lane_hint,
                "risk": detail.risk,
                "strength": round(float(detail.strength_score), 2),
            }
            for detail in analyzed
        ]
        rows.sort(key=lambda r: r["strength"], reverse=True)
        return rows[:limit]

    def _build_diagnostics(
        self,
        analyzed: list[SectorDetail],
        phase_data_quality: dict,
        quality: DataQuality,
        extra_notes: Sequence[str] = (),
    ) -> Node2Diagnostics:
        """组装 Node 2 诊断块（观察清单 + 通道质量 + 降级留痕）。"""
        notes: list[str] = list(extra_notes)
        summary = quality.degradation_summary or self._build_degradation_summary(quality)
        if summary and "正常" not in summary:
            notes.append(summary)
        for field in quality.missing_fields:
            notes.append(f"缺数字段: {field}")
        for field in quality.fetch_failed_fields:
            notes.append(f"取数失败: {field}")

        pq = dict(phase_data_quality or {})
        pq["launch_started"] = sum(
            1 for detail in analyzed
            if detail.lifecycle is not None and detail.lifecycle.continuous_phase == "launch"
        )
        return Node2Diagnostics(
            launch_watch=self._build_launch_watch(analyzed),
            accumulation_watch=self._build_accumulation_watch(analyzed),
            near_miss=self._build_near_miss(analyzed),
            top_by_strength=self._build_top_by_strength(analyzed),
            phase_data_quality=pq,
            degradation_notes=notes,
        )
