# -*- coding: utf-8 -*-
"""golden 基线适配器（仅测试用，生产代码不得 import）。

两个纯函数：
- `v2_from_legacy(raw)`：历史 v1 `sector.json` 字典 → node2.v2 `SectorContext`
  （薄包装 `src.got.node2.legacy_v1.sector_context_from_v1`，保证生产/测试同一实现）。
- `legacy_view(ctx)`：v2 `SectorContext` → v1 桶形状字典（**仅供 diff**）。

`EXPECTED_DIFFS` 显式登记 v1 → v2 的字段级差异，禁止静默跳过：
键 = v1 字段名，值 = v2 载体（`None` 表示 v2 无载体、投影时丢弃）。
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

from src.got.node2.legacy_v1 import sector_context_from_v1
from src.got.schemas import SectorContext

# ── v1 → v2 字段级差异（显式登记）────────────────────────────────────────
EXPECTED_DIFFS: dict[str, Optional[str]] = {
    # v1 状态/路由字段：v2 不再有载体（车道提示 + risk 取代）
    "state": None,
    "lane": "lane_hint",
    "tier": "tier_hint",
    "mainline_quality": None,
    "recommended_action": None,
    "entry_role": None,
    "mainline_days": None,
    "wave_days": None,
    "wave_start_date": None,
    "wave_peak_strength": None,
    "near_miss_conditions": None,
    "exit_pressure_days": None,
    # v1 顶层字段搬到 indicators
    "accumulation_score": "indicators.accumulation_score",
}

# 允许逐字段比对的兼容字段（v1 detail 与 v2 特征行同名同义）
COMPATIBLE_FIELDS = (
    "code",
    "name",
    "strength_score",
    "indicators",
    "lifecycle",
    "today_change",
    "coherence_score",
    "strength_trajectory",
    "trend_direction",
    "frame_group",
    "overheat_severity",
    "rrg",
    "momentum_state",
    "rs_mom_decay_2d",
    "break_signals",
    "launch_signal",
)

# v1 桶 → legacy_view 重放用的车道标签
_BUCKET_LANES = {
    "active_mainline": ("mainline", "launch"),
    "exhausted_mainline": ("exhausted",),
    "ambush": ("ambush",),
    "defensive_rotation": ("defensive",),
    "cooling_down": ("cooling",),
}


def v2_from_legacy(raw: dict) -> SectorContext:
    """历史 v1 `sector.json` → v2 `SectorContext`。"""
    return sector_context_from_v1(raw)


def _detail_to_legacy(detail) -> dict:
    """v2 特征行 → v1 detail 形状（保留可兼容字段 + 反推 state/tier）。"""
    lane = detail.lane_hint
    state = {
        "mainline": "active_mainline",
        "launch": "active_mainline",
        "cooling": "high_position_cooling",
        "exhausted": "exhausted_mainline",
        "ambush": "ambush",
        "defensive": "defensive_rotation",
    }.get(lane or "", "neutral")
    payload = detail.model_dump(mode="json")
    payload["state"] = state
    payload["tier"] = detail.tier_hint
    payload.pop("risk", None)
    payload.pop("lane_hint", None)
    payload.pop("tier_hint", None)
    payload.pop("is_defensive", None)
    return payload


def _codes(items: Iterable[Any]) -> list[str]:
    out: list[str] = []
    for item in items or []:
        if isinstance(item, dict):
            code = item.get("code")
        else:
            code = getattr(item, "code", None)
        if code:
            out.append(str(code))
    return sorted(out)


def legacy_view(ctx: SectorContext) -> dict:
    """v2 `SectorContext` → v1 桶形状（仅供 golden diff；不用于生产）。"""
    features = list(ctx.features or [])
    by_code = {f.code: f for f in features}

    def bucket(*lanes: str) -> list[dict]:
        return [_detail_to_legacy(f) for f in features if f.lane_hint in lanes]

    def from_codes(codes: Iterable[str]) -> list[dict]:
        out = []
        for code in codes:
            detail = by_code.get(str(code))
            if detail is not None:
                out.append(_detail_to_legacy(detail))
        return out

    return {
        "active_mainline": bucket(*_BUCKET_LANES["active_mainline"]),
        "exhausted_mainline": bucket(*_BUCKET_LANES["exhausted_mainline"]),
        "ambush": bucket(*_BUCKET_LANES["ambush"]),
        "defensive_rotation": bucket(*_BUCKET_LANES["defensive_rotation"]),
        "cooling_down": bucket(*_BUCKET_LANES["cooling_down"]),
        "near_miss_ambush": from_codes(
            entry.get("code") for entry in (ctx.diagnostics.near_miss or [])
        ),
        "top_by_score": from_codes(
            entry.get("code") for entry in (ctx.diagnostics.top_by_strength or [])
        ),
        "industry_top": [_detail_to_legacy(f) for f in (ctx.industry_top or [])],
        "strength_lookup": dict(ctx.strength_lookup),
        "overheat_lookup": dict(ctx.overheat_lookup),
        "frame_group_lookup": dict(ctx.frame_group_lookup),
        "crowded_families": list(ctx.crowded_families),
        "ths_hot_sectors": dict(ctx.ths_hot_sectors),
        "market_direction": ctx.market_direction,
        "notes": list(ctx.notes),
        "reasoning": ctx.reasoning,
        "confidence_level": ctx.confidence_level,
        "status": ctx.status,
        "holdings_coverage": ctx.holdings_coverage,
        "family_embed_shadow": ctx.family_embed_shadow,
    }


def raw_bucket_codes(raw: dict, bucket: str) -> list[str]:
    """v1 原始桶 → 板块 code 列表（主线组展开 members）。"""
    codes: list[str] = []
    for item in raw.get(bucket) or []:
        if not isinstance(item, dict):
            continue
        members = item.get("members") or []
        if members and not item.get("code"):
            for member in members:
                if isinstance(member, dict) and member.get("code"):
                    codes.append(str(member["code"]))
        elif item.get("code"):
            codes.append(str(item["code"]))
    return sorted(codes)


def raw_details(raw: dict) -> dict[str, dict]:
    """v1 原始桶 → {code: 明细}（主线组展开，先到先得）。"""
    out: dict[str, dict] = {}
    for bucket in (
        "active_mainline", "exhausted_mainline", "ambush", "near_miss_ambush",
        "defensive_rotation", "cooling_down", "top_by_score", "holdings_sectors",
    ):
        for item in raw.get(bucket) or []:
            if not isinstance(item, dict):
                continue
            members = item.get("members") or []
            candidates = members if (members and not item.get("code")) else [item]
            for entry in candidates:
                if isinstance(entry, dict) and entry.get("code"):
                    out.setdefault(str(entry["code"]), entry)
    return out
