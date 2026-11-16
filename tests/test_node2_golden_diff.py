# -*- coding: utf-8 -*-
"""golden diff：历史 v1 `sector.json` → v2 → v1 视图，逐字段/逐桶断言不漂移。

作用边界（计划 §1、§9.4）：v1 归档只保存候选桶 + lookup + 部分 board OHLCV，
不保存全量 analyzed 板块的原始 K 线/成分/宽度/资金流。因此本测试只能证明
「v1→v2 投影对**归档内已有事实**无损」，不能证明 v2 全量 universe 与 v1 等价。

断言内容：
1. 每个归档日的桶成员 code 集合往返一致（active/exhausted/ambush/defensive/cooling/
   near_miss/top_by_score）。
2. `COMPATIBLE_FIELDS` 逐字段相等；`accumulation_score` 落 `indicators`。
3. v1 detail 的每个键必须出现在 `COMPATIBLE_FIELDS` 或 `EXPECTED_DIFFS` 中
   （不允许静默丢弃字段）。
4. lookup 字典往返相等。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.node2_golden_adapter import (
    COMPATIBLE_FIELDS,
    EXPECTED_DIFFS,
    legacy_view,
    raw_bucket_codes,
    raw_details,
    v2_from_legacy,
)

ARCHIVE_ROOT = Path("data/got_daily")
MAX_ARCHIVE_DAYS = 30

# near_miss_ambush 在 v2 换了口径（吸筹近失 vs 启动近失）：v1 归档无法区分，
# 投影时按 code 原样保留为 diagnostics.near_miss，因此桶成员仍可逐日对齐。
_BUCKETS = (
    "active_mainline", "exhausted_mainline", "ambush",
    "defensive_rotation", "cooling_down", "near_miss_ambush", "top_by_score",
)


def _subset_equal(old, new) -> bool:
    """v1 字段值是 v2 模型的**子集**（v2 有新增默认字段，v1 归档未必带）。

    - dict：old 的每个键都必须在 new 中且同样成立（递归）
    - list：长度相等且逐元素成立
    - 其他：直接相等
    """
    if isinstance(old, dict):
        if not isinstance(new, dict):
            return False
        return all(
            key in new and _subset_equal(value, new[key]) for key, value in old.items()
        )
    if isinstance(old, list):
        if not isinstance(new, list) or len(old) != len(new):
            return False
        return all(_subset_equal(a, b) for a, b in zip(old, new))
    return old == new


def _archive_days() -> list[Path]:
    if not ARCHIVE_ROOT.exists():
        return []
    days = sorted(
        (p for p in ARCHIVE_ROOT.iterdir() if p.is_dir() and p.name.isdigit()),
        reverse=True,
    )
    out: list[Path] = []
    for day in days:
        path = day / "sector.json"
        if not path.exists():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — 损坏归档跳过（不伪造）
            continue
        if "features" in raw:
            continue  # v2 归档不参与 v1 golden diff
        out.append(day)
        if len(out) >= MAX_ARCHIVE_DAYS:
            break
    return out


ARCHIVES = _archive_days()


@pytest.mark.skipif(not ARCHIVES, reason="无 v1 归档可供 golden diff")
@pytest.mark.parametrize("day", ARCHIVES, ids=lambda p: p.name)
def test_v1_roundtrip_bucket_membership(day: Path):
    raw = json.loads((day / "sector.json").read_text(encoding="utf-8"))
    view = legacy_view(v2_from_legacy(raw))
    for bucket in _BUCKETS:
        assert sorted(d.get("code") for d in view[bucket]) == raw_bucket_codes(raw, bucket), (
            f"{day.name}/{bucket} 桶成员漂移"
        )


@pytest.mark.skipif(not ARCHIVES, reason="无 v1 归档可供 golden diff")
@pytest.mark.parametrize("day", ARCHIVES, ids=lambda p: p.name)
def test_v1_roundtrip_field_level(day: Path):
    raw = json.loads((day / "sector.json").read_text(encoding="utf-8"))
    ctx = v2_from_legacy(raw)
    view = legacy_view(ctx)
    by_code = {
        str(d.get("code")): d
        for bucket in _BUCKETS
        for d in view[bucket]
        if d.get("code")
    }
    for code, old in raw_details(raw).items():
        new = by_code.get(code)
        assert new is not None, f"{day.name}: 板块 {code} 在投影中丢失"
        # 3) 字段清单完备性：未登记差异一律失败
        for key in old:
            assert key in COMPATIBLE_FIELDS or key in EXPECTED_DIFFS, (
                f"{day.name}/{code}: 字段 {key} 未登记（COMPATIBLE_FIELDS / EXPECTED_DIFFS）"
            )
        # 2) 兼容字段逐字段相等（嵌套模型按 v1 子集比对）
        for key in COMPATIBLE_FIELDS:
            if key not in old:
                continue
            assert _subset_equal(old.get(key), new.get(key)), (
                f"{day.name}/{code}: 字段 {key} 漂移"
            )
        # v1 accumulation_score → indicators
        if old.get("accumulation_score") is not None:
            assert new["indicators"].get("accumulation_score") == pytest.approx(
                old["accumulation_score"], abs=1e-6
            ), f"{day.name}/{code}: accumulation_score 未落到 indicators"


@pytest.mark.skipif(not ARCHIVES, reason="无 v1 归档可供 golden diff")
@pytest.mark.parametrize("day", ARCHIVES, ids=lambda p: p.name)
def test_v1_roundtrip_lookups(day: Path):
    raw = json.loads((day / "sector.json").read_text(encoding="utf-8"))
    view = legacy_view(v2_from_legacy(raw))
    for key in (
        "strength_lookup", "overheat_lookup", "frame_group_lookup",
        "ths_hot_sectors", "crowded_families", "market_direction",
        "confidence_level", "status",
    ):
        assert view[key] == (raw.get(key) or type(view[key])()), f"{day.name}: {key} 漂移"


def test_expected_diffs_declare_every_dropped_field():
    """登记表自检：被丢弃的 v1 字段必须是已知的、有理由的那几个。"""
    dropped = {k for k, v in EXPECTED_DIFFS.items() if v is None}
    assert dropped == {
        "state", "mainline_quality", "recommended_action", "entry_role",
        "mainline_days", "wave_days", "wave_start_date", "wave_peak_strength",
        "near_miss_conditions", "exit_pressure_days",
    }
    assert EXPECTED_DIFFS["lane"] == "lane_hint"
    assert EXPECTED_DIFFS["tier"] == "tier_hint"
    assert EXPECTED_DIFFS["accumulation_score"] == "indicators.accumulation_score"
