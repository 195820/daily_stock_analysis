# -*- coding: utf-8 -*-
"""Node 6 融合特征层：A6 / Node 3 新资金面 / 缺失语义。"""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

from src.got.node6.aperture import build_aperture
from src.got.node6.fusion_features import (
    ALL_FEATURES,
    FEATURE_GROUPS,
    build_feature_rows,
)
from src.got.schemas import (
    GlueFamily,
    GlueRelation,
    GlueStrength,
    LifecycleInfo,
    SectorDetail,
    SemanticGlueResult,
)

D0 = date(2026, 11, 18)


def _detail(code: str, name: str, **overrides) -> SectorDetail:
    values = {
        "code": code,
        "name": name,
        "strength_score": 60.0,
        "lane_hint": "mainline",
        "frame_group": "科技",
        "today_change": 1.0,
        "overheat_severity": 0.1,
        "indicators": {
            "ma60_bias": 0.10,
            "relative_strength": 0.80,
            "lifecycle_r5": 0.02,
            "lifecycle_r10": 0.03,
            "breadth_health": 0.70,
            "lifecycle_high20_dist": -0.05,
            "turnover_expansion": 0.60,
        },
        "lifecycle": LifecycleInfo(
            phase="acceleration", continuous_phase="expansion", data_status="ok"
        ),
    }
    values.update(overrides)
    return SectorDetail(**values)


def _glue() -> SemanticGlueResult:
    return SemanticGlueResult(
        relations=[
            GlueRelation(
                event_id="e1", board_code="BK01", strength=0.8, direction="positive",
                propagation_path=["订单", "设备", "半导体"], confidence=0.9,
            ),
            GlueRelation(
                event_id="e2", board_code="BK02", strength=0.4, direction="negative",
                propagation_path=["库存"], confidence=0.6,
            ),
        ],
        strengths=[
            GlueStrength(board_code="BK01", strength=0.7, confidence=0.8),
            GlueStrength(board_code="BK02", strength=0.5, confidence=0.6),
        ],
        families=[
            GlueFamily(board_code="BK01", family="科技"),
            GlueFamily(board_code="BK02", family="科技"),
            GlueFamily(board_code="BK03", family="无归属"),
        ],
        status="ok",
    )


def _capital() -> SimpleNamespace:
    sector_flow = {
        "sector_flow_all": {"半导体": 5.0, "白酒": -2.0, "银行Ⅱ": 3.0},
        "sector_flow_all_3d": {"半导体": 4.0, "白酒": -1.0, "银行Ⅱ": 2.0},
        "sector_flow_all_5d": {"半导体": 3.0, "银行Ⅱ": 1.0},
        "mainline_consistency_days": {"半导体": 3},
        "sector_flow_metrics": {
            "半导体": {
                "net": 5.0, "gross": 20.0, "flow_ratio": 0.25,
                "participation": 0.6, "divergence": 0.12,
            },
            "银行Ⅱ": {
                "net": 3.0, "gross": 10.0, "flow_ratio": 0.30,
                "participation": 0.7, "divergence": -0.05,
            },
        },
        "market_flow": {"breadth": 0.6, "net_to_gross": 0.1},
    }
    position = {
        "boards": {
            "exclusive": {
                "银行Ⅱ": {
                    "leverage_net": 3.0, "institution_net": 0.5,
                    "hot_money_net": -0.2, "block_trade_amount": 1.5,
                },
            },
            "overlapping": {
                "半导体": {
                    "leverage_net": 1.0, "institution_net": 0.1,
                    "hot_money_net": 0.0, "block_trade_amount": 0.0,
                },
            },
        },
    }
    return SimpleNamespace(evidence=SimpleNamespace(sector_flow=sector_flow, position=position))


def _news() -> SimpleNamespace:
    events = [
        SimpleNamespace(
            sector="半导体", affected_sectors=[], direction="positive",
            impact_level=3, confidence=0.9, event_date=D0 + timedelta(days=2),
        ),
        SimpleNamespace(
            sector="白酒", affected_sectors=[], direction="negative",
            impact_level=2, confidence=0.8, event_date=D0 + timedelta(days=3),
        ),
    ]
    return SimpleNamespace(
        status="normal",
        catalyst_calendar=SimpleNamespace(events=events),
        board_news_evidence={
            "BK01": [{"confidence": 0.8, "relevance": 0.9, "direction": "positive"}],
            "BK02": [{"confidence": 0.5, "relevance": 0.5, "direction": "negative"}],
        },
    )


def _sentiment() -> SimpleNamespace:
    return SimpleNamespace(
        status="normal",
        sentiment_score=0.2,
        sentiment_dispersion=0.1,
        sentiment_momentum=-0.03,
        fear_greed_index=0.55,
        hot_topics=["半导体"],
    )


def _aperture():
    return build_aperture([
        _detail("BK01", "半导体"),
        _detail("BK02", "白酒"),
        _detail("BK03", "银行"),
    ], [])


def test_a6_and_node3_new_fields_extracted():
    batch = build_feature_rows(
        aperture=_aperture(),
        capital=_capital(),
        news=_news(),
        sentiment=_sentiment(),
        glue=_glue(),
        market=SimpleNamespace(
            market_breadth={"up_count": 60, "down_count": 40, "flat_count": 0},
            position_limit=0.5,
            realized_volatility=0.3,
        ),
        regime=SimpleNamespace(regime="bull", risk_budget=0.7),
        as_of=D0,
    )
    assert set(batch.rows) == {"BK01", "BK02", "BK03"}
    semi = batch.rows["BK01"]
    bank = batch.rows["BK03"]

    # Node 3 新流向：flow_ratio / divergence / 3d / 5d
    assert semi["c_flow_ratio"] == 0.25
    assert semi["c_flow_divergence"] == 0.12
    assert semi["c_flow_3d"] == 4.0
    assert semi["c_flow_5d"] == 3.0
    assert semi["c_mainline_consistency"] == 3.0
    # Node 3 位置轴：银行Ⅱ -> 银行（exclusive）；半导体走 overlapping
    assert bank["c_position_leverage_net"] == 3.0
    assert bank["c_position_institution_net"] == 0.5
    assert semi["c_position_leverage_net"] == 1.0
    assert semi["c_position_overlap"] == 1.0

    # A6：只用 relations/families/confidence；strength 只在诊断字段
    assert semi["a6_rel_count"] == 1.0
    assert semi["a6_rel_max_strength"] == 0.8
    assert semi["a6_rel_dir_consistency"] == 1.0
    assert semi["a6_rel_depth_max"] == 3.0
    assert semi["a6_family_crowd"] == 2.0
    assert semi["a6_family_present"] == 1.0
    assert semi["a6_confidence_mean"] == 0.8
    assert semi["a6_coverage"] == 0.6667
    assert semi["a6_strength_diag"] == 0.7
    assert "a6_strength" not in FEATURE_GROUPS["A"]
    assert "a6_strength_diag" not in ALL_FEATURES

    # 消息/情绪/市场控制
    assert semi["n_catalyst_count"] == 1.0
    assert semi["n_catalyst_direction"] > 0
    assert semi["n_negative_flag"] == 0.0
    assert semi["n_ai_attribution_count"] == 1.0
    assert semi["s_hot_topic_match"] == 1.0
    assert semi["market_breadth_ratio"] == 0.6
    assert semi["market_regime"] == "bull"
    assert semi["risk_budget"] == 0.7


def test_old_archive_without_metrics_degrades_and_computes_divergence():
    capital = SimpleNamespace(evidence=SimpleNamespace(
        sector_flow={
            "sector_flow_all": {"半导体": 5.0, "白酒": -2.0, "银行": 3.0},
            "sector_flow_all_3d": {"半导体": 4.0},
            "mainline_consistency_days": {"半导体": 2},
        },
        position=None,
    ))
    batch = build_feature_rows(
        aperture=_aperture(),
        capital=capital,
        news=_news(),
        sentiment=_sentiment(),
        glue=None,
        as_of=D0,
    )
    semi = batch.rows["BK01"]
    assert semi["c_flow_ratio"] is None
    assert semi["c_flow_net"] == 5.0
    assert semi["c_flow_3d"] == 4.0
    assert semi["c_flow_divergence"] is not None
    assert semi["c_position_leverage_net"] is None
    assert semi["missing_a6"] == 1.0
    assert semi["a6_rel_count"] is None
    assert semi["a6_degraded"] == 1.0


def test_a6_strength_not_a_model_feature():
    for features in FEATURE_GROUPS.values():
        assert "a6_strength" not in features
    assert "a6_strength_diag" not in ALL_FEATURES
