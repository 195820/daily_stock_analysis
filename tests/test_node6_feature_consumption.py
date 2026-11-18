# -*- coding: utf-8 -*-
"""Node 6 新契约消费：特征短名单预排、主线分组、候选上限、技术分无相位加减。

锁定 node2.v2 契约的四条：
1. `_pre_rank_features`：池 = `candidate_universe`（7 车道全进，`lane_hint` 不参与池过滤，
   只用于下游角色标注），多因子等权百分位，k=PRE_RANK_K；
2. `_build_groups_from_features`：家族分组 / tier 取最高 / 成员裁剪 / attack_power 裁剪；
3. `_collect_sector_candidates`：`MAX_GLUE_CANDIDATES` 硬上限 + 组锚点/持仓/埋伏池优先，
   exhausted/defensive/neutral → watch（只进 A6 语义聚合）；
4. `_compute_sector_scores`：`composite = strength_score`（相位加减分已删，时间权重只乘一次）。
"""

from __future__ import annotations

import os
from datetime import date
from unittest import mock

import pytest

from src.got.nodes.aggregator import (
    MAX_GLUE_CANDIDATES,
    PRE_RANK_K,
    AggregatorNode,
)
from src.got.schemas import AmbushCandidate, LifecycleInfo, SectorContext, SectorDetail
from src.got.sector_lifecycle import PHASE_EXPANSION

D0 = date(2026, 11, 16)


def _lifecycle(phase: str = PHASE_EXPANSION, age: int = 5, weight: float = 1.0) -> LifecycleInfo:
    return LifecycleInfo(
        phase="acceleration", days_since_launch=age, continuous_phase=phase,
        anchor_date=D0, phase_dwell=age, healthy_days=age, data_status="ok",
        time_weight=weight,
    )


def _detail(code: str, name: str, *, strength: float = 60.0, lane: str = "mainline",
            tier: str = "B", frame_group: str | None = None,
            momentum: float | None = None, breadth: float | None = None,
            rel_strength: float | None = None, ma60: float | None = None,
            weight: float = 1.0) -> SectorDetail:
    indicators = {"pos_close": 1.0, "pos_high20": 1.1, "pos_ma20": 1.0}
    if momentum is not None:
        indicators["price_momentum"] = momentum
    if breadth is not None:
        indicators["breadth_health"] = breadth
    if rel_strength is not None:
        indicators["relative_strength"] = rel_strength
    if ma60 is not None:
        indicators["ma60_bias"] = ma60
    return SectorDetail(
        code=code, name=name, strength_score=strength, indicators=indicators,
        lifecycle=_lifecycle(weight=weight), lane_hint=lane, tier_hint=tier,
        frame_group=frame_group,
    )


def _node() -> AggregatorNode:
    return AggregatorNode(use_mock=True)


# ── 1. 特征短名单 ────────────────────────────────────────────────────────


def test_pre_rank_keeps_all_lanes():
    """v2 契约：短名单池 = candidate_universe，7 条 lane 全进；车道不参与池过滤。"""
    features = [
        _detail("A1", "主线", lane="mainline"),
        _detail("A2", "启动", lane="launch"),
        _detail("A3", "埋伏", lane="ambush"),
        _detail("A4", "降温", lane="cooling"),
        _detail("A5", "衰竭", lane="exhausted"),
        _detail("A6", "防守", lane="defensive"),
        _detail("A7", "中性", lane="neutral"),
    ]
    codes = {d.code for d in _node()._pre_rank_features(features)}
    assert codes == {"A1", "A2", "A3", "A4", "A5", "A6", "A7"}


def test_pre_rank_equal_weight_blend():
    """三因子全高者排第一；缺因子按可用因子等权。"""
    features = [
        _detail("A1", "平庸", strength=60.0, momentum=0.5, breadth=0.5, rel_strength=0.5),
        _detail("A2", "全强", strength=61.0, momentum=0.9, breadth=0.9, rel_strength=0.9),
        _detail("A3", "缺因子", strength=60.0),
    ]
    ranked = _node()._pre_rank_features(features, k=10)
    assert ranked[0].code == "A2"
    assert len(ranked) == 3


def test_pre_rank_k_defaults_to_module_constant():
    features = [_detail(f"B{i:02d}", f"板块{i}", strength=40.0 + i) for i in range(45)]
    ranked = _node()._pre_rank_features(features)
    assert len(ranked) == PRE_RANK_K
    assert ranked[0].strength_score >= ranked[-1].strength_score


def test_pre_rank_deterministic_tie_break():
    features = [_detail("C2", "同分B", strength=50.0), _detail("C1", "同分A", strength=50.0)]
    assert [d.code for d in _node()._pre_rank_features(features)] == ["C1", "C2"]


def test_pre_rank_ma60_is_primary_key(monkeypatch):
    """转正主键：按 ma60_bias 原始值降序，强度不再决定短名单顺序。"""
    monkeypatch.setenv("GOT_NODE2_MA60_RANKING", "1")
    features = [
        _detail("M1", "慢趋势强", strength=5.0, momentum=0.1,
                breadth=0.1, rel_strength=0.1, ma60=0.20),
        _detail("M2", "强度高但乖离低", strength=99.0, momentum=0.9,
                breadth=0.9, rel_strength=0.9, ma60=-0.10),
        _detail("M3", "中间", strength=50.0, momentum=0.5,
                breadth=0.5, rel_strength=0.5, ma60=0.05),
    ]
    ranked = _node()._pre_rank_features(features, k=2)
    assert [d.code for d in ranked] == ["M1", "M3"]


def test_pre_rank_ma60_missing_falls_back_to_legacy(monkeypatch):
    """不足 60 根的板块无 ma60_bias；有效主键之后用旧融合补足。"""
    monkeypatch.setenv("GOT_NODE2_MA60_RANKING", "1")
    features = [
        _detail("M1", "主键一", strength=10.0, ma60=0.20),
        _detail("M2", "主键二", strength=20.0, ma60=0.10),
        _detail("M3", "短史高强度", strength=99.0),
    ]
    ranked = _node()._pre_rank_features(features, k=3)
    assert [d.code for d in ranked] == ["M1", "M2", "M3"]


def test_pre_rank_ma60_switch_off_restores_legacy(monkeypatch):
    monkeypatch.setenv("GOT_NODE2_MA60_RANKING", "0")
    features = [
        _detail("M1", "慢趋势强", strength=5.0, ma60=0.20),
        _detail("M2", "强度高", strength=99.0, ma60=-0.10),
    ]
    ranked = _node()._pre_rank_features(features, k=1)
    assert [d.code for d in ranked] == ["M2"]


# ── 2. 主线分组 ──────────────────────────────────────────────────────────


def test_groups_by_family_with_tier_and_member_pruning():
    features = [
        _detail("G1", "家族龙头", strength=90.0, tier="S", frame_group="AI产业链"),
        _detail("G2", "家族二号", strength=85.0, tier="A", frame_group="AI产业链"),
        _detail("G3", "家族三号", strength=80.0, tier="B", frame_group="AI产业链"),
        _detail("G4", "家族四号", strength=70.0, tier="B", frame_group="AI产业链"),
        _detail("G5", "消费龙头", strength=60.0, tier="B", frame_group="消费"),
    ]
    groups = _node()._build_groups_from_features(features, attack_power=1.0)
    ai = next(g for g in groups if g.group_name == "家族龙头")
    assert ai.tier == "S"
    assert ai.mainline_quality == "strong"
    assert len(ai.members) == 3  # _MAINLINE_FAMILY_MAX_MEMBERS
    assert [m.code for m in ai.members] == ["G1", "G2", "G3"]
    assert ai.group_score == pytest.approx(90.0)


def test_attack_power_trims_groups():
    features = [
        _detail("P1", "甲", strength=80.0, frame_group="甲族"),
        _detail("P2", "乙", strength=70.0, frame_group="乙族"),
        _detail("P3", "丙", strength=60.0, frame_group="丙族"),
    ]
    groups = _node()._build_groups_from_features(features, attack_power=0.1)
    assert len(groups) == 1
    assert groups[0].group_name == "甲"


def test_group_rank_uses_time_weight_when_enabled():
    features = [
        _detail("W1", "高龄", strength=90.0, weight=0.8, frame_group="高龄族"),
        _detail("W2", "新鲜", strength=80.0, weight=1.0, frame_group="新鲜族"),
    ]
    with mock.patch.dict(os.environ, {"GOT_NODE2_TIME_WEIGHT_RANKING": "1"}):
        groups = _node()._build_groups_from_features(features, attack_power=1.0)
    assert groups[0].group_name == "新鲜"  # 80×1.0 > 90×0.8
    assert groups[0].group_score == pytest.approx(80.0)


# ── 3. 候选硬上限 ────────────────────────────────────────────────────────


def test_candidates_capped_and_mandatory_kept():
    features = [
        _detail(f"M{i:03d}", f"主线{i}", strength=95.0 - i * 0.1, frame_group="甲族")
        for i in range(5)
    ] + [
        _detail(f"X{i:03d}", f"埋伏{i}", strength=50.0 - i * 0.1, lane="ambush")
        for i in range(60)
    ]
    sector = SectorContext(
        features=features,
        candidate_universe=sorted(d.code for d in features),
        holdings_sectors=[_detail("H001", "持仓板块", strength=40.0, lane="neutral")],
    )
    pool = [AmbushCandidate(sector_name="池外板块", sector_code="Z001",
                            catalyst_score=0.5, category_tag="drift")]
    candidates, member_to_group = _node()._collect_sector_candidates(
        sector, ambush_pool=pool, attack_power=1.0,
    )
    names = [c[0] for c in candidates]
    # 上限：mandatory 超出时保留全部 mandatory（组锚点/成员/持仓/埋伏池）并告警
    assert len(candidates) <= max(MAX_GLUE_CANDIDATES, len(features[:5]) + 1 + 1)
    assert "持仓板块" in names
    assert "池外板块" in names
    roles = {c[0]: c[2]["role"] for c in candidates}
    assert roles["持仓板块"] == "holding"
    assert roles["池外板块"] == "ambush"
    assert member_to_group  # 家族成员映射存在


def test_candidate_roles_follow_lane():
    features = [
        _detail("R1", "主线", lane="mainline", frame_group="甲族"),
        _detail("R2", "启动", lane="launch", frame_group="甲族"),
        _detail("R3", "埋伏", lane="ambush"),
        _detail("R4", "降温", lane="cooling"),
        _detail("R5", "衰竭", lane="exhausted"),
        _detail("R6", "防守", lane="defensive"),
        _detail("R7", "中性", lane="neutral"),
    ]
    sector = SectorContext(features=features, candidate_universe=[f.code for f in features])
    candidates, _ = _node()._collect_sector_candidates(sector, attack_power=1.0)
    roles = {c[0]: c[2]["role"] for c in candidates}
    assert roles["主线"] == "mainline"
    assert roles["埋伏"] == "ambush"
    assert roles["降温"] == "cooling"
    # 角色过滤下沉到本层：四条非交易车道只进 A6 语义聚合，不参与 actionable 竞争
    # （launch 自 2026-11-16 起降级观察：P1 未过 BH-FDR + 代理链前向无正超额）
    assert roles["启动"] == "watch"
    assert roles["衰竭"] == "watch"
    assert roles["防守"] == "watch"
    assert roles["中性"] == "watch"
    launch_entry = next(c[2] for c in candidates if c[0] == "启动")
    assert launch_entry["entry_role"] is None


# ── 4. 技术分与单次计权 ──────────────────────────────────────────────────


def test_compute_sector_scores_has_no_phase_bonus():
    detail = _detail("S1", "加速", strength=70.0)
    score, capital_check, news_check, other = _node()._compute_sector_scores("加速", detail)
    assert score == pytest.approx(70.0)
    assert capital_check == "neutral" and news_check == "neutral"
    assert other["tech_score"] == pytest.approx(70.0)


def test_missing_detail_defaults_to_neutral_score():
    score, *_ = _node()._compute_sector_scores("无数据", None)
    assert score == pytest.approx(50.0)


def test_lifecycle_time_weight_applied_once():
    detail = _detail("S2", "成熟", strength=80.0, weight=0.5)
    rows = [("成熟", 90.0, "neutral", "neutral", detail, "mainline", {}, {})]
    with mock.patch.dict(os.environ, {"GOT_NODE2_TIME_WEIGHT_RANKING": "1"}):
        patched = AggregatorNode._apply_lifecycle_time_weight(rows)
    assert patched[0][1] == pytest.approx(45.0)
    assert patched[0][-1]["_lifecycle_time_weight"] == 0.5


# ── 5. 时间权重排序开关（回滚路径）──────────────────────────────────────


def test_time_weight_ranking_default_off_keeps_strength():
    """缺省（GOT_NODE2_TIME_WEIGHT_RANKING 未设）=0：排序/复合分只取 strength，审计字段保留。"""
    detail = _detail("S3", "成熟", strength=80.0, weight=0.5)
    rows = [("成熟", 90.0, "neutral", "neutral", detail, "mainline", {}, {})]
    env = {k: v for k, v in os.environ.items() if k != "GOT_NODE2_TIME_WEIGHT_RANKING"}
    with mock.patch.dict(os.environ, env, clear=True):
        patched = AggregatorNode._apply_lifecycle_time_weight(rows)
        assert patched[0][1] == pytest.approx(90.0)
        assert patched[0][-1]["_lifecycle_time_weight"] == 0.5
        assert AggregatorNode._rank_score_of(detail) == pytest.approx(80.0)
