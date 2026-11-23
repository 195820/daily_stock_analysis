# -*- coding: utf-8 -*-
"""Phase 2：Node 6 v3 核心（孔径/身份/证据/否决/选择/仓位）。"""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from src.got.node6.aperture import build_aperture
from src.got.node6.engine import build_v3_selection
from src.got.node6.evidence import board_events, build_evidence_package
from src.got.node6.identity import IdentityIndex
from src.got.node6.policy import Node6V3Policy, resolve_veto_set
from src.got.node6.risk import apply_vetoes
from src.got.node6.score import score_evidence
from src.got.node6.select import select_boards, v3_position
from src.got.schemas import LifecycleInfo, SectorDetail

D0 = date(2026, 11, 18)


def _lifecycle(phase: str = "acceleration", status: str = "ok", weight: float = 1.0):
    return LifecycleInfo(
        phase=phase, days_since_launch=5, continuous_phase="expansion",
        anchor_date=D0, phase_dwell=5, healthy_days=5, data_status=status,
        time_weight=weight,
    )


def _detail(code, name, *, strength=60.0, lane="mainline", ma60=0.1,
            frame_group=None, overheat=None, phase="acceleration"):
    return SectorDetail(
        code=code, name=name, strength_score=strength, lane_hint=lane,
        frame_group=frame_group, overheat_severity=overheat,
        indicators={"ma60_bias": ma60, "pos_close": 1.0, "pos_high20": 1.1, "pos_ma20": 1.0},
        lifecycle=_lifecycle(phase),
    )


def _event(title, sector, *, direction="positive", impact=2, confidence=0.9, days=2):
    return SimpleNamespace(
        title=title, sector=sector, affected_sectors=[], direction=direction,
        impact_level=impact, confidence=confidence, event_date=D0 + timedelta(days=days),
    )


def _inputs():
    shortlist = [
        _detail("BK01", "半导体", strength=80.0, ma60=0.2, frame_group="科技"),
        _detail("BK02", "白酒", strength=55.0, ma60=0.1, frame_group="消费"),
        _detail("BK03", "光伏", strength=45.0, ma60=0.0, lane="ambush"),
    ]
    holdings = [_detail("BK09", "持仓板块", strength=30.0, ma60=-0.1, frame_group="其他")]
    sector = SimpleNamespace(ths_hot_sectors={})
    capital = SimpleNamespace(evidence=SimpleNamespace(
        sector_flow={"sector_flow_all_3d": {"半导体": 5.0, "白酒": -1.0}},
    ))
    news = SimpleNamespace(catalyst_calendar=SimpleNamespace(events=[
        _event("半导体设备订单大增", "半导体", impact=3, confidence=0.9, days=1),
        _event("白酒库存高企", "白酒", direction="negative", impact=2, confidence=0.8, days=2),
    ]))
    sentiment = SimpleNamespace(status="normal", hot_topics=["半导体"], sentiment_score=0.2)
    market = SimpleNamespace(position_limit=0.6)
    regime = SimpleNamespace(risk_budget=0.8, transition_count=0)
    return shortlist, holdings, sector, capital, news, sentiment, market, regime


def test_aperture_is_shortlist_plus_holdings_only():
    shortlist, holdings, *_ = _inputs()
    aperture = build_aperture(shortlist, holdings)
    assert [entry.code for entry in aperture.entries] == ["BK01", "BK02", "BK03", "BK09"]
    assert aperture.shortlist_size == 3 and aperture.holdings_size == 1
    assert aperture.entries[0].shortlist_rank == 1
    assert aperture.entries[-1].source == "holdings"


def test_identity_cascade_confidence_and_substring_diagnostic():
    index = IdentityIndex([
        {"code": "BK01", "name": "半导体", "aliases": ["半导体产业"]},
        {"code": "BK02", "name": "白酒", "aliases": ["白酒产业"]},
    ])
    assert index.match("半导体").confidence == 0.95
    assert index.match("半导体产业").method == "alias"
    assert index.match("半导体产业").confidence == 0.85
    assert index.match("白酒行业").confidence == 0.4  # 受控子串仅诊断
    assert not index.match("白酒行业").admitted
    assert index.match("不存在") is None


def test_score_missing_is_neutral_with_fixed_denominator():
    result = score_evidence({"capital": 1.0}, mode="R")
    assert result.evidence_score == pytest.approx((1.0 + 0.5 + 0.5) / 3, abs=1e-3)
    assert result.missing_terms == ("catalyst", "sentiment")
    assert result.contributions["capital"] == pytest.approx(1 / 3, abs=1e-3)


def test_evidence_r_and_g_are_mutually_exclusive():
    shortlist, holdings, sector, capital, news, sentiment, market, regime = _inputs()
    r_pkg = build_evidence_package(
        build_aperture(shortlist, holdings), sector, capital, news, sentiment, None,
        mode="R", as_of=D0,
    )
    assert all("a6_strength" not in board.terms for board in r_pkg)
    assert all("capital" in board.terms for board in r_pkg)
    r_score = {b.code: b.evidence_score for b in r_pkg}

    glue = SimpleNamespace(status="ok", strengths=[
        SimpleNamespace(board_code="BK01", strength=0.9),
        SimpleNamespace(board_code="BK02", strength=0.2),
    ])
    g_pkg = build_evidence_package(
        build_aperture(shortlist, holdings), sector, capital, news, sentiment, glue,
        mode="G", as_of=D0,
    )
    g_by = {b.code: b for b in g_pkg}
    assert g_by["BK01"].terms == {"a6_strength": 0.9}
    assert g_by["BK03"].terms == {"a6_strength": 0.5}
    assert g_by["BK01"].evidence_score != r_score["BK01"]


def test_vetoes_only_apply_when_in_policy_set():
    board = build_evidence_package(
        build_aperture([_detail("BK01", "半导体", overheat=0.6)], []),
        SimpleNamespace(ths_hot_sectors={}), None, SimpleNamespace(catalyst_calendar=None),
        None, None, mode="R", as_of=D0,
    )[0]
    no_policy = apply_vetoes(board, [], policy=Node6V3Policy(veto_pack="no_veto"))
    assert not no_policy.vetoed
    policy = Node6V3Policy(veto_set=("overheat_admission",))
    veto = apply_vetoes(board, [], policy=policy)
    assert veto.vetoed and "overheat_admission" in veto.reasons[0]


def test_pending_veto_pack_fails_fast():
    board = build_evidence_package(
        build_aperture([_detail("BK01", "半导体")], []),
        SimpleNamespace(ths_hot_sectors={}), None, SimpleNamespace(catalyst_calendar=None),
        None, None, mode="R", as_of=D0,
    )[0]
    with pytest.raises(ValueError, match="veto_pack"):
        apply_vetoes(board, [], policy=Node6V3Policy())
    risk_only = Node6V3Policy(veto_pack="risk_only")
    assert "crowded_blacklist" not in resolve_veto_set(risk_only)
    assert "crowded_blacklist" in resolve_veto_set(Node6V3Policy(veto_pack="full"))
    assert resolve_veto_set(Node6V3Policy(veto_pack="no_veto")) == ()


def test_selection_family_cap_n_and_holdings_watch():
    shortlist = [
        _detail("A1", "甲一", frame_group="族甲"),
        _detail("A2", "甲二", frame_group="族甲"),
        _detail("A3", "甲三", frame_group="族甲"),
        _detail("B1", "乙一", frame_group="族乙"),
    ]
    package = build_evidence_package(
        build_aperture(shortlist, [_detail("H1", "持仓")]),
        SimpleNamespace(ths_hot_sectors={}), None, SimpleNamespace(catalyst_calendar=None),
        None, None, mode="R", as_of=D0,
    )
    result = select_boards(package, {}, n=10, family_cap=2)
    actionable = [s for s in result.selections.values() if s.classification == "actionable"]
    assert len(actionable) == 3  # 族甲最多 2 + 族乙 1
    assert result.family_cap_trimmed == 1
    assert result.selections["H1"].classification == "watch"
    assert result.selections["H1"].selection_rank is None


def test_v3_position_decoupled_from_actionable_count():
    market = SimpleNamespace(position_limit=0.6)
    regime = SimpleNamespace(risk_budget=0.8, transition_count=0)
    assert v3_position(market, regime) == pytest.approx(0.6)
    # 仓位只读 Node 1 position_limit，不接收 actionable 计数（签名即证明解耦）
    market_low = SimpleNamespace(position_limit=0.2)
    assert v3_position(market_low, regime) == pytest.approx(0.2)
    high = SimpleNamespace(position_limit=1.2)
    assert v3_position(high, regime) == pytest.approx(0.8)


def test_v3_position_missing_and_transition_fallback():
    regime = SimpleNamespace(risk_budget=0.7, transition_count=0)
    # A4：显式 0 是风控零仓，必须保持 0；只有缺失（None/无字段）才回退
    assert v3_position(SimpleNamespace(position_limit=0.0), regime) == 0.0
    assert v3_position(SimpleNamespace(position_limit=None), regime) == pytest.approx(0.5)
    assert v3_position(SimpleNamespace(), regime) == pytest.approx(0.5)
    assert v3_position(SimpleNamespace(position_limit=-0.2), regime) == 0.0
    regime_t = SimpleNamespace(risk_budget=0.8, transition_count=5)
    assert v3_position(SimpleNamespace(position_limit=0.6), regime_t) == pytest.approx(0.48)


def test_engine_end_to_end_v3_metadata_and_holdings():
    shortlist, holdings, sector, capital, news, sentiment, market, regime = _inputs()
    result = build_v3_selection(
        shortlist=shortlist, holdings_sectors=holdings, sector=sector, capital=capital,
        news=news, sentiment=sentiment, glue=None, market=market, regime=regime,
        as_of=D0, policy=Node6V3Policy(veto_pack="no_veto"),
    )
    assert result.position_limit == pytest.approx(0.6)
    assert result.meta["mode"] == "R"
    assert result.meta["aperture_size"] == 4
    assert result.meta["provisional_n"] is True
    by_code = {intel.sector_code: intel for intel in result.intels}
    assert by_code["BK01"].policy_version == "v3"
    assert by_code["BK01"].evidence_score is not None
    assert by_code["BK01"].composite_score == pytest.approx(by_code["BK01"].evidence_score * 100, abs=0.1)
    assert by_code["BK09"].classification == "watch"
    assert by_code["BK09"].sector_role == "holding"


def test_board_events_reject_substring_only_match():
    identity = IdentityIndex([{"code": "BK01", "name": "半导体"}])
    event = _event("半导体设备招标", "半导体设备", impact=3)
    news = SimpleNamespace(catalyst_calendar=SimpleNamespace(events=[event]))
    assert board_events(news, "BK01", "半导体", identity) == []
    event.sector = "半导体"
    assert board_events(news, "BK01", "半导体", identity) == [event]


def test_ai_evidence_takes_priority_over_calendar():
    shortlist = [_detail("BK01", "半导体")]
    news = SimpleNamespace(
        catalyst_calendar=SimpleNamespace(events=[
            _event("半导体利空", "半导体", direction="negative", impact=3),
        ]),
        board_news_evidence={"BK01": [{
            "direction": "positive", "impact": 3, "confidence": 0.9, "relevance": 1.0,
        }]},
    )
    package = build_evidence_package(
        build_aperture(shortlist, []), SimpleNamespace(ths_hot_sectors={}), None, news,
        None, None, mode="R", as_of=D0, policy=Node6V3Policy(veto_pack="no_veto"),
    )
    board = package[0]
    assert board.match_meta["catalyst"]["method"] == "ai_attribution"
    assert board.terms["catalyst"] > 0.5


def test_sentiment_requires_normalized_exact_not_substring():
    shortlist = [_detail("BK01", "半导体")]
    aperture = build_aperture(shortlist, [])
    noisy = SimpleNamespace(status="normal", hot_topics=["半导体设备"], sentiment_score=0.5)
    exact = SimpleNamespace(status="normal", hot_topics=["半导体"], sentiment_score=0.5)
    noisy_board = build_evidence_package(
        aperture, SimpleNamespace(ths_hot_sectors={}), None,
        SimpleNamespace(catalyst_calendar=None), noisy, None, mode="R", as_of=D0,
        policy=Node6V3Policy(veto_pack="no_veto", evidence_coverage_floor=0.0),
    )[0]
    exact_board = build_evidence_package(
        aperture, SimpleNamespace(ths_hot_sectors={}), None,
        SimpleNamespace(catalyst_calendar=None), exact, None, mode="R", as_of=D0,
        policy=Node6V3Policy(veto_pack="no_veto", evidence_coverage_floor=0.0),
    )[0]
    assert noisy_board.match_meta["sentiment"]["matched"] is False
    assert exact_board.match_meta["sentiment"]["matched"] is True


def test_coverage_floor_disables_term_without_bias():
    shortlist = [_detail("BK01", "半导体"), _detail("BK02", "白酒")]
    capital = SimpleNamespace(evidence=SimpleNamespace(
        sector_flow={"sector_flow_all_3d": {"半导体": 5.0}},
    ))
    package = build_evidence_package(
        build_aperture(shortlist, []), SimpleNamespace(ths_hot_sectors={}), capital,
        SimpleNamespace(catalyst_calendar=None), None, None, mode="R", as_of=D0,
        policy=Node6V3Policy(veto_pack="no_veto", evidence_coverage_floor=0.9),
    )
    for board in package:
        assert board.terms["capital"] == 0.5
        assert board.match_meta["capital"]["method"] == "disabled_insufficient_coverage"
        assert "capital" in board.missing_terms


def test_role_for_lane_covers_all_lanes():
    from src.got.node6.output import role_for_lane

    assert role_for_lane("mainline", "shortlist") == "mainline"
    assert role_for_lane("ambush", "shortlist") == "ambush"
    assert role_for_lane("cooling", "shortlist") == "cooling"
    for lane in ("launch", "exhausted", "defensive", "neutral", None):
        assert role_for_lane(lane, "shortlist") == "watch"
    assert role_for_lane("mainline", "holdings") == "holding"


def test_score_single_source_matches_score_evidence():
    shortlist, _, sector, capital, news, sentiment, _, _ = _inputs()
    package = build_evidence_package(
        build_aperture(shortlist, []), sector, capital, news, sentiment, None,
        mode="R", as_of=D0, policy=Node6V3Policy(veto_pack="no_veto", evidence_coverage_floor=0.0),
    )
    for board in package:
        expected = score_evidence(board.terms, mode="R")
        assert board.evidence_score == expected.evidence_score
        assert board.contributions == expected.contributions


def test_engine_keeps_explicit_zero_position():
    shortlist, holdings, sector, capital, news, sentiment, _, regime = _inputs()
    result = build_v3_selection(
        shortlist=shortlist, holdings_sectors=holdings, sector=sector, capital=capital,
        news=news, sentiment=sentiment, glue=None,
        market=SimpleNamespace(position_limit=0.0), regime=regime,
        as_of=D0, policy=Node6V3Policy(veto_pack="no_veto"),
    )
    assert result.position_limit == 0.0
    assert result.meta["veto_pack"] == "no_veto"
    assert result.meta["ambush_pool_mode"] == "exit_only"
    assert "policy_snapshot" in result.meta


def test_invalid_data_veto_ignores_unknown_lifecycle():
    unknown = _detail("BK01", "半导体")
    unknown.lifecycle = _lifecycle(status="unknown")
    suspended = _detail("BK02", "白酒")
    suspended.lifecycle = _lifecycle(status="suspended")
    policy = Node6V3Policy(veto_pack="risk_only")
    pkg = build_evidence_package(
        build_aperture([unknown, suspended], []),
        SimpleNamespace(ths_hot_sectors={}), None, SimpleNamespace(catalyst_calendar=None),
        None, None, mode="R", as_of=D0, policy=policy,
    )
    by_code = {board.code: board for board in pkg}
    assert not apply_vetoes(by_code["BK01"], [], policy=policy).vetoed
    assert apply_vetoes(by_code["BK02"], [], policy=policy).vetoed
