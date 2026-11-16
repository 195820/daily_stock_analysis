"""v1 `sector.json` → node2.v2 `SectorContext` 投影（只读历史归档，生产不写 v1）。

用途（严格限定）：
- 历史归档回测 / 历史对比（`archive.load_daily_contexts` 与 screener `_load_got_context`）；
- golden diff 测试的 v1→v2→legacy 往返。

**能力边界（不伪造）**：v1 归档只保存候选桶、lookup、capital/news/sentiment 与部分
board OHLCV，不保存全量 analyzed 板块的原始 K 线/成分/宽度/资金流。因此本投影的
`features` 只覆盖 v1 桶内出现过的板块，`candidate_universe` 只覆盖这些板块中带
`lifecycle.data_status == "ok"` 的那些——**不等于**当日真实 Node 2 全量 universe。

v1 独有的字段（`mainline_days`/`wave_*`/`recommended_action`/`entry_role`/
`near_miss_conditions`/`exit_pressure_days`/`state`/`tier`/`mainline_quality`）在 v2
没有对应载体，投影时丢弃并写入 `diagnostics.degradation_notes`。
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, Optional

from src.got.schemas import (
    DataQuality,
    LifecycleInfo,
    NODE2_SCHEMA_VERSION,
    Node2Diagnostics,
    RRGQuadrant,
    SectorContext,
    SectorDetail,
    ThemeFamily,
)

logger = logging.getLogger(__name__)

# v1 state → (risk, lane_hint)
_STATE_LABELS = {
    "active_mainline": ("normal", "mainline"),
    "high_position_cooling": ("cooling", "cooling"),
    "exhausted_mainline": ("exhausted", "exhausted"),
    "ambush": ("normal", "ambush"),
    "defensive_rotation": ("defensive", "defensive"),
    "neutral": ("normal", "neutral"),
}

# v1 桶键（投影会丢失这些聚合视图）
_V1_BUCKET_KEYS = (
    "active_mainline", "exhausted_mainline", "ambush", "near_miss_ambush",
    "defensive_rotation", "cooling_down", "top_by_score", "early_watch",
    "launch_watch", "accumulation_watch",
)


def _as_list(raw: Any) -> list:
    return list(raw) if isinstance(raw, list) else []


def _detail_from_v1(
    raw: dict,
    *,
    lane_override: Optional[str] = None,
    tier_override: Optional[str] = None,
) -> SectorDetail:
    """v1 明细字典 → v2 特征行（丢弃无处承载的 v1 字段）。"""
    state = str(raw.get("state") or "neutral")
    risk, lane = _STATE_LABELS.get(state, ("normal", "neutral"))
    if lane_override:
        lane = lane_override
    lifecycle_raw = raw.get("lifecycle")
    lifecycle: Optional[LifecycleInfo] = None
    if isinstance(lifecycle_raw, dict):
        try:
            lifecycle = LifecycleInfo.model_validate(lifecycle_raw)
        except Exception:  # noqa: BLE001 — 脏归档不阻断读取
            lifecycle = None
    indicators = dict(raw.get("indicators") or {})
    accumulation = raw.get("accumulation_score")
    if accumulation is not None and "accumulation_score" not in indicators:
        indicators["accumulation_score"] = accumulation
    rrg_raw = raw.get("rrg")
    rrg: Optional[RRGQuadrant] = None
    if isinstance(rrg_raw, dict):
        try:
            rrg = RRGQuadrant.model_validate(rrg_raw)
        except Exception:  # noqa: BLE001
            rrg = None
    return SectorDetail(
        code=str(raw.get("code") or ""),
        name=str(raw.get("name") or ""),
        strength_score=float(raw.get("strength_score") or 0.0),
        indicators=indicators,
        lifecycle=lifecycle,
        risk=risk,
        lane_hint=lane,
        tier_hint=tier_override or raw.get("tier"),
        is_defensive=state == "defensive_rotation",
        today_change=raw.get("today_change"),
        coherence_score=raw.get("coherence_score"),
        strength_trajectory=raw.get("strength_trajectory"),
        trend_direction=raw.get("trend_direction"),
        frame_group=raw.get("frame_group"),
        overheat_severity=raw.get("overheat_severity"),
        rrg=rrg,
        momentum_state=raw.get("momentum_state"),
        rs_mom_decay_2d=raw.get("rs_mom_decay_2d"),
        break_signals=raw.get("break_signals"),
        launch_signal=raw.get("launch_signal"),
    )


# v1 桶 → lane_hint（**归档事实优先**：板在哪个桶，就记哪条车道）
_BUCKET_LANES = (
    ("exhausted_mainline", "exhausted"),
    ("ambush", "ambush"),
    ("defensive_rotation", "defensive"),
    ("cooling_down", "cooling"),
)


def _iter_bucket_details(raw: dict) -> Iterable[tuple[dict, Optional[str], Optional[str]]]:
    """遍历 v1 桶，产出 (明细, lane_override, tier_override)。

    `lane_override` 取「该板块实际落进的桶」，而不是 `state` 字段：v1 的
    `top_by_score`/`near_miss_ambush` 是描述桶（明确「不代表达标」），
    state=ambush 但只出现在 top 桶的板块，归档事实是「未进 ambush 输出」
    → lane_hint 记 neutral，不翻成 ambush。
    """
    for group in _as_list(raw.get("active_mainline")):
        if not isinstance(group, dict):
            continue
        group_tier = group.get("tier")
        for member in _as_list(group.get("members")) or ([group] if group.get("name") else []):
            if not isinstance(member, dict):
                continue
            lifecycle = member.get("lifecycle") or {}
            phase = lifecycle.get("continuous_phase") if isinstance(lifecycle, dict) else None
            yield member, ("launch" if phase == "launch" else "mainline"), group_tier
    for key, lane in _BUCKET_LANES:
        for item in _as_list(raw.get(key)):
            if isinstance(item, dict):
                yield item, lane, None
    for key in ("near_miss_ambush", "top_by_score", "holdings_sectors"):
        for item in _as_list(raw.get(key)):
            if isinstance(item, dict):
                yield item, "neutral", None


def sector_context_from_v1(raw: dict) -> SectorContext:
    """v1 `sector.json` 字典 → v2 `SectorContext`（只读投影，Best-effort）。"""
    raw = raw or {}
    features: list[SectorDetail] = []
    seen: set[str] = set()
    for item, lane_override, tier_override in _iter_bucket_details(raw):
        detail = _detail_from_v1(item, lane_override=lane_override, tier_override=tier_override)
        if not detail.code or detail.code in seen:
            continue
        seen.add(detail.code)
        features.append(detail)

    industry_top = [
        _detail_from_v1(item)
        for item in _as_list(raw.get("industry_top"))
        if isinstance(item, dict) and item.get("code")
    ]

    theme_families: list[ThemeFamily] = []
    for item in _as_list(raw.get("theme_families")):
        if not isinstance(item, dict):
            continue
        try:
            theme_families.append(ThemeFamily.model_validate(item))
        except Exception:  # noqa: BLE001
            continue

    # v1 不保存 K 线根数/相位质量，无法复核 v2 的 universe 门槛（>=20 根 + data_status=ok）。
    # 投影取「有强度分的已被 Node 2 评分板块」为候选宇宙——只覆盖 v1 桶内板块，不冒充全量。
    universe = sorted(detail.code for detail in features if detail.strength_score > 0)

    diagnostics = Node2Diagnostics(
        launch_watch=_as_list(raw.get("launch_watch")),
        accumulation_watch=_as_list(raw.get("accumulation_watch")),
        near_miss=_as_list(raw.get("near_miss_ambush")),
        top_by_strength=_as_list(raw.get("top_by_score")),
        phase_data_quality=dict(raw.get("phase_data_quality") or {}),
        degradation_notes=[
            "v1 归档投影：features/candidate_universe 仅覆盖 v1 桶内板块（不含全量 analyzed）",
            "v1 无 K 线根数/相位质量，candidate_universe 取「有强度分的桶内板块」，门槛不可复核",
            "v1 字段已丢弃: " + ", ".join(
                ("state", "tier", "mainline_quality", "recommended_action", "entry_role",
                 "mainline_days", "wave_days", "wave_start_date", "wave_peak_strength",
                 "near_miss_conditions", "exit_pressure_days"),
            ),
            f"v1 桶键不保留: {', '.join(_V1_BUCKET_KEYS)}",
        ],
    )

    quality = DataQuality()
    if isinstance(raw.get("data_quality"), dict):
        try:
            quality = DataQuality.model_validate(raw["data_quality"])
        except Exception:  # noqa: BLE001
            quality = DataQuality()

    return SectorContext(
        schema_version=NODE2_SCHEMA_VERSION,
        features=features,
        candidate_universe=universe,
        diagnostics=diagnostics,
        phase_lookup=dict(raw.get("phase_lookup") or {}),
        industry_top=industry_top,
        theme_families=theme_families,
        market_direction=str(raw.get("market_direction") or "分化"),
        notes=_as_list(raw.get("notes")),
        reasoning=raw.get("reasoning"),
        data_quality=quality,
        confidence_level=str(raw.get("confidence_level") or "high"),
        status=str(raw.get("status") or "normal"),
        strength_lookup=dict(raw.get("strength_lookup") or {}),
        overheat_lookup=dict(raw.get("overheat_lookup") or {}),
        frame_group_lookup=dict(raw.get("frame_group_lookup") or {}),
        crowded_families=_as_list(raw.get("crowded_families")),
        ths_hot_sectors=dict(raw.get("ths_hot_sectors") or {}),
        holdings_sectors=[
            _detail_from_v1(item)
            for item in _as_list(raw.get("holdings_sectors"))
            if isinstance(item, dict) and item.get("code")
        ],
        holdings_coverage=raw.get("holdings_coverage"),
        family_embed_shadow=raw.get("family_embed_shadow"),
    )


def is_v1_payload(raw: dict) -> bool:
    """判定归档字典是否为 v1 结构（缺 `features` 键）。"""
    return isinstance(raw, dict) and "features" not in raw
