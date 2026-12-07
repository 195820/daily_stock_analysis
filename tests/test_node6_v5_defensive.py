# -*- coding: utf-8 -*-
"""Node 6 v5-defensive 影子骨架：孔径/硬删除/唤醒/软降权/持仓旁路/去配额。

只覆盖 v5 自身机制；v2/v3 回归由既有 `test_node6_*` 负责。
"""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import pytest

from src.got.node6 import v5_defensive as v5
from src.got.node6.evidence import BoardEvidence
from src.got.node6.policy import (
    POLICY_VERSION_V5_DEFENSIVE,
    Node6V5Policy,
    load_node6_policy,
    load_node6_v5_policy,
    node6_shadow_enabled,
    resolve_requested_core,
)

D0 = date(2026, 12, 4)


def _feature(code: str, name: str, *, lane: str = "mainline", family: str | None = None,
             strength: float = 50.0) -> SimpleNamespace:
    return SimpleNamespace(
        code=code,
        name=name,
        lane_hint=lane,
        frame_group=family,
        strength_score=strength,
        lifecycle=None,
        indicators={},
        overheat_severity=0.0,
        momentum_state=None,
        rs_mom_decay_2d=None,
    )


def _stock(code: str, name: str, board_codes: list[str], *, veto_red: bool = False,
           veto_score: float = 0.5, **extra) -> dict:
    data = {
        "code": code,
        "name": name,
        "board_codes": list(board_codes),
        "boards": [],
        "is_st": False,
        "is_suspended": False,
        "listed_days": 200,
        "avg_amt_20d": 2e8,
        "intraday_chasing": False,
        "ret_1330": 0.01,
        "limit_pct": 0.10,
        "vol_20d": 0.20,
        "abn_turn_5_60": 1.0,
        "neg_vol_surge_ret_15d": 0.0,
        "pct_vol_20d": 0.5,
        "pct_abn_turn": 0.5,
        "pct_neg_surge": 0.5,
        "veto_score": veto_score,
        "veto_red": veto_red,
        "hard_filter_reasons": [],
        "is_healthy_tradeable": not veto_red,
        "float_mv": 1e9,
    }
    data.update(extra)
    return data


def _sector(code: str, name: str, *, tier: str = "active_core", **extra) -> dict:
    data = {
        "code": code,
        "name": name,
        "type": "concept",
        "n_members": 6,
        "valid_close_count": 6,
        "healthy_tradeable_count": 5,
        "tier": tier,
        "invalid_data": False,
        "turnover_share": 0.10,
        "turnover_share_20d": 0.10,
        "turnover_share_history_days": 20,
        "turnover_share_pct60": 0.50,
        "distribution_risk": 0.0,
        "distribution_risk_weighted": 0.0,
        "soft_downgrade": False,
        "crowded_divergence": None,
        "capital_missing": False,
        "zscore_20d": 0.0,
        "streak_days": 2,
        "semantic_card": (
            f"状态:{tier} | 位置:MA60NA | 健康股:5/6 | "
            "派发占比:0%(安全) | 资金:2日连流(Z=+0.0)"
        ),
        "hard_reasons": [],
        "semantic_reasons": [],
    }
    data.update(extra)
    return data


def _macro(*, ice_point: bool = False) -> dict:
    return {
        "readonly_context_only": True,
        "breadth": 0.5,
        "up_count": 2500,
        "down_count": 2500,
        "limit_up_count": 40,
        "limit_down_count": 5,
        "limit_up_down_ratio": 8.0,
        "yesterday_limit_up_premium": 0.01,
        "amount_total": 1.2e12,
        "amount_pct60": 0.6,
        "above_ma20_ratio": 0.55,
        "ice_point": ice_point,
        "allow_zero_actionable": True,
        "notes": [],
    }


def _supply(stocks: list[dict], sectors: list[dict], *, macro: dict | None = None,
            meta: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        as_of=D0.isoformat(),
        stocks={stock["code"]: stock for stock in stocks},
        sectors={sector["code"]: sector for sector in sectors},
        macro=macro or _macro(),
        meta=meta or {},
    )


def _news(events: list | None = None, board_evidence: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        catalyst_calendar=SimpleNamespace(events=list(events or [])),
        board_news_evidence=dict(board_evidence or {}),
    )


def _event(sector: str, *, direction: str, confidence: float, impact: int = 2,
           title: str = "事件") -> SimpleNamespace:
    return SimpleNamespace(
        sector=sector,
        affected_sectors=[],
        direction=direction,
        confidence=confidence,
        impact_level=impact,
        event_date=D0,
        title=title,
    )


def _patch_evidence(monkeypatch, scores: dict[str, float]) -> None:
    """固定 evidence_score，隔离 v5 选择逻辑与 v3 证据原语。"""

    def fake(aperture, sector, capital, news, sentiment, glue, *, mode="R", as_of=None,
             identity=None, residual_by_code=None, policy=None):
        rows = []
        for entry in aperture.entries:
            family = getattr(entry.detail, "frame_group", None) or ""
            score = float(scores.get(entry.code, scores.get(entry.name, 0.5)))
            rows.append(BoardEvidence(
                code=entry.code,
                name=entry.name,
                detail=entry.detail,
                source=entry.source,
                shortlist_rank=entry.shortlist_rank,
                family=family,
                terms={"capital": score, "catalyst": 0.5, "sentiment": 0.5},
                contributions={},
                missing_terms=[],
                match_meta={},
                evidence_score=score,
                mode="R",
            ))
        return rows

    monkeypatch.setattr(v5, "build_evidence_package", fake)


# ── 孔径：无 K30、无 lane 过滤 ───────────────────────────────────────────


def test_full_aperture_has_no_k30_or_lane_filter(monkeypatch):
    features = [_feature(f"B{idx:03d}", f"板块{idx}", lane="neutral") for idx in range(35)]
    sectors = [_sector(f"B{idx:03d}", f"板块{idx}") for idx in range(35)]
    supply = _supply([_stock("S001", "股一", ["B000"])], sectors)
    _patch_evidence(monkeypatch, {f"B{idx:03d}": 0.60 for idx in range(35)})

    result = v5.build_v5_defensive(
        supply=supply, features=features, as_of=D0,
    )

    assert result.meta["aperture_size"] == 35
    assert result.meta["features_size"] == 35
    assert result.meta["no_k_cutoff"] is True
    assert result.meta["no_lane_filter"] is True
    assert len(result.intels) == 35
    assert result.meta["counts"]["actionable"] == 35


# ── 硬删除：仅 veto_shell + 实质 negative catalyst ──────────────────────


def test_supply_only_active_board_enters_full_aperture(monkeypatch):
    """Node 2 特征未覆盖的 active_core 板块也必须进 v5 孔径（全量供数）。"""
    features = [_feature("B1", "板块一")]
    sectors = [_sector("B1", "板块一"), _sector("B2", "供数二", tier="active_core")]
    supply = _supply([_stock("S001", "股一", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.60, "B2": 0.60})

    result = v5.build_v5_defensive(supply=supply, features=features, as_of=D0)

    assert result.meta["aperture_size"] == 2
    assert result.meta["supply_only_size"] == 1
    assert {intel.sector_code for intel in result.intels} == {"B1", "B2"}


def test_veto_shell_is_hard_deleted(monkeypatch):
    features = [_feature("B1", "活跃"), _feature("B2", "空壳"), _feature("B3", "活跃二")]
    sectors = [
        _sector("B1", "活跃"),
        _sector("B2", "空壳", tier="veto_shell"),
        _sector("B3", "活跃二"),
    ]
    supply = _supply([_stock("S001", "股一", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.60, "B2": 0.90, "B3": 0.60})

    result = v5.build_v5_defensive(supply=supply, features=features, as_of=D0)

    codes = {intel.sector_code for intel in result.intels}
    assert "B2" not in codes
    assert result.meta["excluded"]["B2"] == "veto_shell"
    assert result.meta["counts"]["exclude"] == 1


def test_negative_catalyst_calendar_is_hard_deleted(monkeypatch):
    features = [_feature("B1", "正常"), _feature("B2", "利空")]
    sectors = [_sector("B1", "正常"), _sector("B2", "利空")]
    supply = _supply([_stock("S001", "股一", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.60, "B2": 0.90})
    news = _news([_event("利空", direction="negative", confidence=0.80, title="监管处罚")])

    result = v5.build_v5_defensive(
        supply=supply, features=features, news=news, as_of=D0,
    )

    assert "B2" not in {intel.sector_code for intel in result.intels}
    assert result.meta["excluded"]["B2"].startswith("negative_catalyst")


def test_negative_board_news_evidence_is_hard_deleted(monkeypatch):
    features = [_feature("B1", "正常"), _feature("B2", "利空")]
    sectors = [_sector("B1", "正常"), _sector("B2", "利空")]
    supply = _supply([_stock("S001", "股一", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.60, "B2": 0.90})
    news = _news(board_evidence={
        "B2": [{"direction": "negative", "confidence": 0.90, "title": "订单下修"}],
    })

    result = v5.build_v5_defensive(
        supply=supply, features=features, news=news, as_of=D0,
    )

    assert "B2" not in {intel.sector_code for intel in result.intels}


def test_composite_ma60_overheat_are_not_hard_deleted(monkeypatch):
    """红线：低 composite / ma60 高位 / overheat 只允许软处理，不得硬删。"""
    features = [
        _feature("B1", "低位", strength=20.0),
        _feature("B2", "高位", strength=95.0),
    ]
    features[1].indicators = {"ma60_bias": 0.45}
    features[1].overheat_severity = 0.9
    sectors = [_sector("B1", "低位"), _sector("B2", "高位")]
    supply = _supply([_stock("S001", "股一", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.10, "B2": 0.10})

    result = v5.build_v5_defensive(supply=supply, features=features, as_of=D0)

    codes = {intel.sector_code for intel in result.intels}
    assert codes == {"B1", "B2"}
    assert result.meta["excluded"] == {}
    assert result.meta["counts"]["actionable"] == 0


# ── 休眠：默认屏蔽，仅高置信实质正向催化唤醒 ───────────────────────────


def test_dormant_excluded_without_wake(monkeypatch):
    features = [_feature("B1", "活跃"), _feature("B2", "冷门")]
    sectors = [_sector("B1", "活跃"), _sector("B2", "冷门", tier="dormant")]
    supply = _supply([_stock("S001", "股一", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.60, "B2": 0.90})

    result = v5.build_v5_defensive(supply=supply, features=features, as_of=D0)

    assert "B2" not in {intel.sector_code for intel in result.intels}
    assert result.meta["excluded"]["B2"] == "dormant_no_wake"


def test_dormant_woken_by_high_confidence_positive_event(monkeypatch):
    features = [_feature("B1", "活跃"), _feature("B2", "冷门")]
    sectors = [_sector("B1", "活跃"), _sector("B2", "冷门", tier="dormant")]
    supply = _supply([_stock("S001", "股一", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.60, "B2": 0.80})
    news = _news([_event("冷门", direction="positive", confidence=0.80, impact=2)])

    result = v5.build_v5_defensive(
        supply=supply, features=features, news=news, as_of=D0,
    )

    intel = next(item for item in result.intels if item.sector_code == "B2")
    assert intel.classification == "actionable"
    assert "dormant_woken" in intel.reasoning
    assert result.meta["woken_dormant"] == ["B2"]


def test_dormant_not_woken_by_low_impact_or_low_confidence(monkeypatch):
    features = [_feature("B1", "活跃"), _feature("B2", "冷门"), _feature("B3", "冷门二")]
    sectors = [
        _sector("B1", "活跃"),
        _sector("B2", "冷门", tier="dormant"),
        _sector("B3", "冷门二", tier="dormant"),
    ]
    supply = _supply([_stock("S001", "股一", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.60, "B2": 0.80, "B3": 0.80})
    news = _news([
        _event("冷门", direction="positive", confidence=0.90, impact=1),
        _event("冷门二", direction="positive", confidence=0.60, impact=3),
    ])

    result = v5.build_v5_defensive(
        supply=supply, features=features, news=news, as_of=D0,
    )

    codes = {intel.sector_code for intel in result.intels}
    assert "B2" not in codes and "B3" not in codes


# ── 软降权：caution，不硬删 ──────────────────────────────────────────────


def test_soft_downgrade_is_caution_not_excluded(monkeypatch):
    features = [_feature("B1", "正常"), _feature("B2", "派发")]
    sectors = [
        _sector("B1", "正常"),
        _sector("B2", "派发", soft_downgrade=True),
    ]
    supply = _supply([_stock("S001", "股一", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.60, "B2": 0.95})

    result = v5.build_v5_defensive(supply=supply, features=features, as_of=D0)

    intel = next(item for item in result.intels if item.sector_code == "B2")
    assert intel.classification == "caution"
    assert "soft_downgrade" in intel.reasoning
    assert "B2" in result.meta["soft_downgrade"]


# ── 去配额：family_cap=2，无 top_n / coverage floor ─────────────────────


def test_family_cap_two_applies_to_actionable(monkeypatch):
    features = [
        _feature("B1", "甲一", family="家族甲"),
        _feature("B2", "甲二", family="家族甲"),
        _feature("B3", "甲三", family="家族甲"),
        _feature("B4", "甲四", family="家族甲"),
    ]
    sectors = [_sector(f"B{idx}", f"甲{idx}") for idx in range(1, 5)]
    supply = _supply([_stock("S001", "股一", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.90, "B2": 0.80, "B3": 0.70, "B4": 0.60})

    result = v5.build_v5_defensive(supply=supply, features=features, as_of=D0)

    actionable = [intel.sector_code for intel in result.intels
                  if intel.classification == "actionable"]
    assert actionable == ["B1", "B2"]
    assert result.meta["family_cap"] == 2
    assert result.meta["family_cap_trimmed"] == 2
    assert result.meta["counts"]["actionable"] == 2


def test_zero_actionable_allowed(monkeypatch):
    features = [_feature("B1", "弱一"), _feature("B2", "弱二")]
    sectors = [_sector("B1", "弱一"), _sector("B2", "弱二")]
    supply = _supply([_stock("S001", "股一", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.20, "B2": 0.10})

    result = v5.build_v5_defensive(supply=supply, features=features, as_of=D0)

    assert result.meta["counts"]["actionable"] == 0
    assert all(intel.classification == "caution" for intel in result.intels)


# ── 冰点：抬门槛，允许 0 actionable ─────────────────────────────────────


def test_ice_point_raises_evidence_floor(monkeypatch):
    features = [_feature("B1", "六毛"), _feature("B2", "八毛")]
    sectors = [_sector("B1", "六毛"), _sector("B2", "八毛")]
    supply = _supply([_stock("S001", "股一", ["B1"])], sectors, macro=_macro(ice_point=True))
    _patch_evidence(monkeypatch, {"B1": 0.60, "B2": 0.80})

    result = v5.build_v5_defensive(supply=supply, features=features, as_of=D0)

    assert result.meta["ice_point"] is True
    assert result.meta["evidence_floor"] == pytest.approx(0.70)
    actionable = [intel.sector_code for intel in result.intels
                  if intel.classification == "actionable"]
    assert actionable == ["B2"]


# ── 持仓旁路：穿透 dormant，字段契约固定 ────────────────────────────────


def test_holdings_alert_bypass_dormant(monkeypatch):
    features = [_feature("B1", "活跃"), _feature("B2", "冷门")]
    sectors = [_sector("B1", "活跃"), _sector("B2", "冷门", tier="dormant")]
    stocks = [
        _stock("S001", "持仓甲", ["B2"], veto_red=True, veto_score=0.91),
        _stock("S002", "持仓乙", ["B1"]),
    ]
    supply = _supply(stocks, sectors)
    _patch_evidence(monkeypatch, {"B1": 0.60, "B2": 0.60})
    holdings = [
        {"code": "S001", "name": "持仓甲"},
        {"code": "S002", "name": "持仓乙"},
    ]

    result = v5.build_v5_defensive(
        supply=supply, features=features, holdings=holdings, as_of=D0,
    )

    by_code = {alert["code"]: alert for alert in result.watch_alerts}
    assert set(by_code) == {"S001", "S002"}
    assert set(by_code["S001"]) == {
        "code", "name", "level", "stock_veto_alert",
        "sector_dist_alert", "reasons", "sector_name",
    }
    assert by_code["S001"]["level"] == "alert"
    assert by_code["S001"]["stock_veto_alert"] is True
    assert by_code["S001"]["sector_name"] == "冷门"
    assert by_code["S002"]["level"] == "hold"
    # 持仓板块 B2 休眠被硬屏蔽，但持仓告警仍存在。
    assert "B2" not in {intel.sector_code for intel in result.intels}


def test_holdings_alert_reduce_on_distribution_risk(monkeypatch):
    features = [_feature("B1", "活跃")]
    sectors = [_sector("B1", "活跃", distribution_risk_weighted=0.50)]
    stocks = [_stock("S001", "持仓甲", ["B1"])]
    supply = _supply(stocks, sectors)
    _patch_evidence(monkeypatch, {"B1": 0.60})

    result = v5.build_v5_defensive(
        supply=supply, features=features,
        holdings=[{"code": "S001", "name": "持仓甲"}], as_of=D0,
    )

    alert = result.watch_alerts[0]
    assert alert["level"] == "reduce"
    assert alert["sector_dist_alert"] is True


# ── 缺失供数：安全降级 ──────────────────────────────────────────────────


def test_missing_supply_is_safe():
    result = v5.build_v5_defensive(
        supply=None,
        features=[_feature("B1", "任意")],
        holdings=[{"code": "S001", "name": "持仓甲"}],
        as_of=D0,
    )

    assert result.meta["status"] == "missing_supply"
    assert result.intels == []
    assert result.watch_alerts == []
    assert result.position_limit == pytest.approx(0.5)
    assert result.meta["holdings_unchecked"] == 1


# ── policy 开关：v5 请求 + 影子默认降级 v2；v3 行为不变 ─────────────────


def test_policy_v5_requests_shadow_v2_by_default():
    policy = load_node6_policy({"GOT_NODE6_CORE": "v5_defensive"})
    assert policy.requested_core == POLICY_VERSION_V5_DEFENSIVE
    assert policy.effective_core == "v2"
    assert node6_shadow_enabled({}) is True
    assert resolve_requested_core({"GOT_NODE6_CORE": "v5_defensive"}) == POLICY_VERSION_V5_DEFENSIVE


def test_policy_v5_can_disable_shadow():
    policy = load_node6_policy({
        "GOT_NODE6_CORE": "v5_defensive",
        "GOT_NODE6_SHADOW": "0",
    })
    assert policy.effective_core == POLICY_VERSION_V5_DEFENSIVE
    assert node6_shadow_enabled({"GOT_NODE6_SHADOW": "0"}) is False


def test_policy_v3_pending_veto_pack_unchanged():
    with pytest.raises(ValueError, match="veto_pack"):
        load_node6_policy({"GOT_NODE6_CORE": "v3"})


def test_v5_policy_snapshot_json_safe():
    policy = load_node6_v5_policy({"GOT_NODE6_CORE": "v5_defensive"})
    snapshot = policy.snapshot()
    json.dumps(snapshot, ensure_ascii=False)
    assert snapshot["policy_version"] == POLICY_VERSION_V5_DEFENSIVE
    assert snapshot["family_cap"] == 2
    assert snapshot["evidence_coverage_floor"] == 0.0
    assert Node6V5Policy().wake_min_impact == 2


# ── 归档：JSON-safe + 原子写 + 中文摘要 ─────────────────────────────────


def test_shadow_artifact_is_json_safe_and_atomic(tmp_path):
    payload = {
        "as_of": D0.isoformat(),
        "meta": {"nan": float("nan"), "inf": float("inf"), "counts": {"actionable": 0}},
        "watch_alerts": [],
        "actionable": [],
        "intels": [],
    }
    path = v5.write_shadow_artifact(D0, payload, base_dir=tmp_path)

    assert path == tmp_path / "20261204" / v5.SHADOW_ARTIFACT_NAME
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded["meta"]["nan"] is None
    assert loaded["meta"]["inf"] is None
    assert list((tmp_path / "20261204").glob("*.tmp")) == []
    lines = v5.render_shadow_summary(loaded)
    assert lines and "v5-defensive" in lines[0]


# ── 真实证据原语接线 smoke（不 patch）──────────────────────────────────


def test_real_evidence_package_smoke(monkeypatch):
    features = [_feature("B1", "板块一"), _feature("B2", "板块二")]
    sectors = [_sector("B1", "板块一"), _sector("B2", "板块二")]
    supply = _supply([_stock("S001", "股一", ["B1"])], sectors)
    capital = SimpleNamespace(evidence=SimpleNamespace(
        sector_flow={"sector_flow_all_3d": {"板块一": 2.0, "板块二": 1.0}},
    ))
    news = _news()

    result = v5.build_v5_defensive(
        supply=supply, features=features, capital=capital, news=news, as_of=D0,
    )

    assert len(result.intels) == 2
    assert result.intels[0].sector_code == "B1"
    assert result.intels[0].classification == "actionable"
