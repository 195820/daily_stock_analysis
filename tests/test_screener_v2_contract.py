# -*- coding: utf-8 -*-
"""选股池 v2 契约：`_extract_got_universe` 读 features/candidate_universe/actionable_names。

锁定计划 §7.1：
- `sector_type` 取 `lane_hint`，`sector_score` 取 `strength_score`；
- 只有 mainline/ambush 车道进选股池（launch 自 2026-11-16 起仅观察）；
- `actionable_names` 存在时按名单过滤；`candidate_universe` 未覆盖的板块不造候选。
"""

from __future__ import annotations

from unittest.mock import patch

from src.services.stock_screener import StockScreenerPipeline, is_mainline_lane


def _screener() -> StockScreenerPipeline:
    node = StockScreenerPipeline.__new__(StockScreenerPipeline)
    node._identity_index = lambda ctx: {}
    return node


def _ctx(features, *, universe=None, actionable=None, policy_version="v2") -> dict:
    return {
        "sector_context": {
            "schema_version": "node2.v2",
            "features": features,
            "candidate_universe": universe if universe is not None else [
                f["code"] for f in features
            ],
        },
        "actionable_names": actionable,
        "unified_context": {"node6_policy_version": policy_version},
    }


def _feature(code: str, name: str, lane: str, strength: float = 60.0) -> dict:
    return {
        "code": code, "name": name, "lane_hint": lane, "strength_score": strength,
        "indicators": {"accumulation_score": 0.0},
        "lifecycle": {"phase": "acceleration", "continuous_phase": "expansion", "data_status": "ok"},
    }


def test_is_mainline_lane_vocabulary_keeps_launch():
    """词表保留 launch（未来恢复接线不改 DDE/保底口径）；选股池入口单独跳过。"""
    assert is_mainline_lane("mainline") and is_mainline_lane("launch")
    assert not is_mainline_lane("ambush")
    assert not is_mainline_lane("neutral")


def test_universe_reads_v2_features_and_lane_vocabulary():
    screener = _screener()
    ctx = _ctx([
        _feature("BK01", "主线甲", "mainline", 88.0),
        _feature("BK02", "启动乙", "launch", 70.0),
        _feature("BK03", "埋伏丙", "ambush", 55.0),
        _feature("BK04", "降温丁", "cooling", 50.0),
        _feature("BK05", "衰竭戊", "exhausted", 30.0),
    ])
    constituents = {
        "主线甲": [{"code": "600001", "name": "甲股"}],
        "启动乙": [{"code": "600002", "name": "乙股"}],
        "埋伏丙": [{"code": "600003", "name": "丙股"}],
        "降温丁": [{"code": "600004", "name": "丁股"}],
        "衰竭戊": [{"code": "600005", "name": "戊股"}],
    }
    with patch.object(
        StockScreenerPipeline, "_get_sector_constituents_filtered",
        side_effect=lambda name, lane: constituents.get(name, []),
    ):
        universe = screener._extract_got_universe(ctx)

    by_code = {row["code"]: row for row in universe}
    assert set(by_code) == {"600001", "600003"}
    assert "600002" not in by_code  # launch 仅观察，不进选股池
    assert by_code["600001"]["sector_type"] == "mainline"
    assert by_code["600003"]["sector_type"] == "ambush"
    assert by_code["600001"]["sector_score"] == 88.0


def test_actionable_names_filters_sectors():
    screener = _screener()
    ctx = _ctx(
        [
            _feature("BK01", "主线甲", "mainline"),
            _feature("BK02", "埋伏乙", "ambush"),
        ],
        actionable=["埋伏乙"],
    )
    with patch.object(
        StockScreenerPipeline, "_get_sector_constituents_filtered",
        side_effect=lambda name, lane: [{"code": f"C-{name}", "name": name}],
    ):
        universe = screener._extract_got_universe(ctx)
    assert [row["sector"] for row in universe] == ["埋伏乙"]


def test_candidate_universe_gate_skips_uncovered_boards():
    screener = _screener()
    ctx = _ctx(
        [
            _feature("BK01", "主线甲", "mainline"),
            _feature("BK02", "主线乙", "mainline"),
        ],
        universe=["BK01"],  # BK02 不在候选宇宙（数据不足/相位未知）
    )
    with patch.object(
        StockScreenerPipeline, "_get_sector_constituents_filtered",
        side_effect=lambda name, lane: [{"code": f"C-{name}", "name": name}],
    ):
        universe = screener._extract_got_universe(ctx)
    assert [row["sector"] for row in universe] == ["主线甲"]


def test_universe_dedupes_across_sectors():
    screener = _screener()
    ctx = _ctx([
        _feature("BK01", "主线甲", "mainline"),
        _feature("BK02", "埋伏乙", "ambush"),
    ])
    with patch.object(
        StockScreenerPipeline, "_get_sector_constituents_filtered",
        side_effect=lambda name, lane: [{"code": "600001", "name": "同一只"}],
    ):
        universe = screener._extract_got_universe(ctx)
    assert len(universe) == 1


def test_v3_qualification_uses_actionable_not_lane():
    """v3：非 mainline/ambush 的 actionable 板块不得在 screener 被 lane 门二次丢弃。"""
    screener = _screener()
    ctx = _ctx(
        [
            _feature("BK01", "主线甲", "mainline"),
            _feature("BK02", "中性丙", "neutral"),
        ],
        actionable=["中性丙"],
        policy_version="v3",
    )
    with patch.object(
        StockScreenerPipeline, "_get_sector_constituents_filtered",
        side_effect=lambda name, lane: [{"code": f"C-{name}", "name": name}],
    ):
        universe = screener._extract_got_universe(ctx)
    assert [row["sector"] for row in universe] == ["中性丙"]

    ctx_v2 = _ctx(
        [
            _feature("BK01", "主线甲", "mainline"),
            _feature("BK02", "中性丙", "neutral"),
        ],
        actionable=["中性丙"],
        policy_version="v2",
    )
    with patch.object(
        StockScreenerPipeline, "_get_sector_constituents_filtered",
        side_effect=lambda name, lane: [{"code": f"C-{name}", "name": name}],
    ):
        assert screener._extract_got_universe(ctx_v2) == []
