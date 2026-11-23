# -*- coding: utf-8 -*-
"""Node 6 v3 Phase 0：policy 骨架 + 观测字段 + v2 决策投影 golden。

锁定 `GOT_NODE6_V3_PLAN_20261118.md` §3：
1. `GOT_NODE6_CORE` 缺省 v2；v3 请求在 Phase 0 必须降级（不误切换）。
2. `SectorIntel.selection_source/shortlist_rank/ma60_bias/policy_version` 全部落盘。
3. `UnifiedContext.node6_policy_version/board_identity/unmatched_evidence` 归档字段。
4. v2 决策投影（classification/composite/actionable/position）与 Phase 0 前一致。
5. screener `funnel_stats.screener_drop_by_lane` 记录按 lane 丢弃。
"""

from __future__ import annotations

import json
from datetime import date

import pytest

from src.got.node6.policy import (
    BACKTEST_PENDING_FIELDS,
    POLICY_VERSION_V2,
    VETO_CANDIDATES,
    load_node6_policy,
    resolve_policy_version,
)
from src.got.nodes.aggregator import AggregatorNode
from src.got.schemas import (
    LifecycleInfo,
    MarketRegime,
    SectorContext,
    SectorDetail,
    UnifiedContext,
)

D0 = date(2026, 11, 18)


def _lifecycle() -> LifecycleInfo:
    return LifecycleInfo(
        phase="acceleration", days_since_launch=5, continuous_phase="expansion",
        anchor_date=D0, phase_dwell=5, healthy_days=5, data_status="ok",
        time_weight=1.0,
    )


def _detail(
    code: str,
    name: str,
    *,
    strength: float,
    lane: str = "mainline",
    ma60: float | None = None,
    tier: str = "B",
    frame_group: str | None = None,
) -> SectorDetail:
    indicators = {"pos_close": 1.0, "pos_high20": 1.1, "pos_ma20": 1.0}
    if ma60 is not None:
        indicators["ma60_bias"] = ma60
    return SectorDetail(
        code=code, name=name, strength_score=strength, indicators=indicators,
        lifecycle=_lifecycle(), lane_hint=lane, tier_hint=tier, frame_group=frame_group,
    )


def _sector_context() -> SectorContext:
    features = [
        _detail("BK01", "主线甲", strength=80.0, ma60=0.20, tier="A", frame_group="家族甲"),
        _detail("BK02", "主线乙", strength=70.0, ma60=0.10, frame_group="家族甲"),
        _detail("BK03", "埋伏丙", strength=90.0, lane="ambush", ma60=-0.10),
        _detail("BK04", "中性丁", strength=30.0, lane="neutral", ma60=0.05),
        _detail("BK05", "降温戊", strength=45.0, lane="cooling", ma60=0.0),
    ]
    return SectorContext(
        features=features,
        candidate_universe=[f.code for f in features],
        frame_group_lookup={"主线甲": "家族甲", "主线乙": "家族甲"},
    )


def _regime() -> MarketRegime:
    return MarketRegime(
        regime="bull", risk_budget=0.8, dwell_days=5, transition_count=0,
    )


# ── 1. policy 骨架 ────────────────────────────────────────────────────────


def test_policy_defaults_to_v2(monkeypatch):
    monkeypatch.delenv("GOT_NODE6_CORE", raising=False)
    policy = load_node6_policy()
    assert policy.requested_core == POLICY_VERSION_V2
    assert policy.effective_core == POLICY_VERSION_V2
    assert resolve_policy_version() == POLICY_VERSION_V2
    assert policy.shortlist_k == 30
    assert policy.max_candidates_mode == "k_plus_holdings"
    assert policy.strength_in_scoring is False
    assert policy.evidence_missing_value == 0.5
    assert policy.evidence_min_match_confidence == 0.75
    assert policy.family_cap == 2
    assert policy.position_formula == "v3"


def test_policy_v3_request_requires_frozen_veto_pack(monkeypatch):
    monkeypatch.setenv("GOT_NODE6_CORE", "v3")
    # A1：v3 启动必须显式否决集；pending+空集 fail-fast
    with pytest.raises(ValueError, match="veto_pack"):
        load_node6_policy()


def test_policy_invalid_value_falls_back_to_v2(monkeypatch):
    monkeypatch.setenv("GOT_NODE6_CORE", "vNext")
    policy = load_node6_policy()
    assert policy.requested_core == POLICY_VERSION_V2
    assert policy.effective_core == POLICY_VERSION_V2


def test_policy_backtest_fields_are_unfrozen(monkeypatch):
    monkeypatch.delenv("GOT_NODE6_CORE", raising=False)
    policy = load_node6_policy()
    pending = policy.pending_backtest_fields()
    assert set(pending) == set(BACKTEST_PENDING_FIELDS)
    assert pending["veto_set"] == ()
    assert pending["veto_pack"] == "pending"
    assert pending["scoring_mode"] == "R"
    assert pending["select_n"] is None
    assert len(VETO_CANDIDATES) == 7


def test_policy_snapshot_is_json_serializable(monkeypatch):
    monkeypatch.delenv("GOT_NODE6_CORE", raising=False)
    snapshot = load_node6_policy().snapshot()
    json.dumps(snapshot, ensure_ascii=False)
    assert snapshot["veto_set"] == []
    assert snapshot["policy_version"] == "v3"
    assert snapshot["effective_core"] == "v2"


def test_aggregator_records_policy_version(monkeypatch):
    monkeypatch.delenv("GOT_NODE6_CORE", raising=False)
    assert AggregatorNode(use_mock=True)._node6_policy_version == POLICY_VERSION_V2
    monkeypatch.setenv("GOT_NODE6_CORE", "v3")
    # A1：未冻结 veto_pack 时 v3 不得静默启动
    with pytest.raises(ValueError, match="veto_pack"):
        AggregatorNode(use_mock=True)


# ── 2. 观测字段（v2 决策投影 golden）─────────────────────────────────────


def _build_phase0_intels(monkeypatch):
    monkeypatch.setenv("GOT_NODE2_MA60_RANKING", "1")
    node = AggregatorNode(use_mock=True)
    sector = _sector_context()
    intels = node._build_sector_intel(sector, None, None, None)
    return node, sector, intels


def test_sector_intel_observation_fields(monkeypatch):
    _, _, intels = _build_phase0_intels(monkeypatch)
    by_name = {i.sector_name: i for i in intels}

    # 短名单按 ma60_bias 降序：主线甲 0.20 > 主线乙 0.10 > 中性丁 0.05 > 降温戊 0.0 > 埋伏丙 -0.10
    assert by_name["主线甲"].shortlist_rank == 1
    assert by_name["主线乙"].shortlist_rank == 2
    assert by_name["中性丁"].shortlist_rank == 3
    assert by_name["降温戊"].shortlist_rank == 4
    assert by_name["埋伏丙"].shortlist_rank == 5

    assert by_name["主线甲"].selection_source == "group"
    assert by_name["主线乙"].selection_source == "group"
    assert by_name["埋伏丙"].selection_source == "shortlist"
    assert by_name["中性丁"].selection_source == "shortlist"
    assert by_name["降温戊"].selection_source == "shortlist"

    assert by_name["主线甲"].ma60_bias == pytest.approx(0.20)
    assert by_name["埋伏丙"].ma60_bias == pytest.approx(-0.10)
    assert all(i.policy_version == POLICY_VERSION_V2 for i in intels)


def test_v2_decision_projection_frozen(monkeypatch):
    """v2 决策投影 golden：观测字段只增不改选择/评分/仓位。"""
    node, _, intels = _build_phase0_intels(monkeypatch)
    projection = {
        i.sector_name: (i.classification, round(i.composite_score, 1))
        for i in intels
    }
    assert projection == {
        "埋伏丙": ("caution", 90.0),   # ambush 未入正式池 → caution
        "主线甲": ("actionable", 80.0),
        "主线乙": ("actionable", 70.0),  # 组成员继承组分类
        "降温戊": ("caution", 45.0),    # <50 截断
        "中性丁": ("exclude", 30.0),    # composite<40 硬拒绝
    }
    actionable = [i for i in intels if i.classification == "actionable"]
    assert {i.sector_name for i in actionable} == {"主线甲", "主线乙"}

    # v2 公式：0.4 + 0.08*2 + 0.1*0.7 = 0.63（bull + established，risk_budget=0.8 不截）
    assert node._compute_position_from_regime(_regime(), intels) == pytest.approx(0.63)


def test_board_identity_archive(monkeypatch):
    _, sector, intels = _build_phase0_intels(monkeypatch)
    node = AggregatorNode(use_mock=True)
    identity = node._build_board_identity(sector, intels)
    by_code = {row["code"]: row for row in identity}
    assert set(by_code) == {"BK01", "BK02", "BK03", "BK04", "BK05"}
    assert by_code["BK01"]["name"] == "主线甲"
    assert by_code["BK01"]["family"] == "家族甲"
    assert by_code["BK01"]["match_sources"] == ["node2"]
    assert "主线甲" in by_code["BK01"]["aliases"]


def test_unified_context_observation_defaults():
    unified = UnifiedContext(
        status="normal", unified_signal="neutral",
        overall_confidence=0.5, final_position_limit=0.5,
    )
    assert unified.node6_policy_version == "v2"
    assert unified.board_identity == []
    assert unified.unmatched_evidence == []


# ── 3. screener 按 lane 丢弃计数 ─────────────────────────────────────────


def test_screener_drop_by_lane_counter():
    from unittest.mock import patch

    from src.services.stock_screener import StockScreenerPipeline

    screener = StockScreenerPipeline.__new__(StockScreenerPipeline)
    screener._identity_index = lambda ctx: {}
    ctx = {
        "sector_context": {
            "schema_version": "node2.v2",
            "features": [
                {"code": "BK01", "name": "主线甲", "lane_hint": "mainline", "strength_score": 80},
                {"code": "BK02", "name": "启动乙", "lane_hint": "launch", "strength_score": 70},
                {"code": "BK03", "name": "中性丙", "lane_hint": "neutral", "strength_score": 50},
                {"code": "BK04", "name": "主线丁", "lane_hint": "mainline", "strength_score": 60},
                {"code": "BK05", "name": "埋伏戊", "lane_hint": "ambush", "strength_score": 55},
            ],
            "candidate_universe": ["BK01", "BK02", "BK03", "BK04"],  # BK05 不在宇宙
        },
        "actionable_names": ["主线甲", "埋伏戊"],
    }
    with patch.object(
        StockScreenerPipeline, "_get_sector_constituents_filtered",
        side_effect=lambda name, lane: [{"code": f"C-{name}", "name": name}],
    ):
        universe = screener._extract_got_universe(ctx)

    assert [row["sector"] for row in universe] == ["主线甲"]
    stats = screener._compute_funnel_stats([], [])
    assert stats["screener_drop_by_lane"] == {
        "lane_filtered": {"launch": 1, "neutral": 1},
        "not_actionable": 1,
        "outside_universe": 1,
    }
