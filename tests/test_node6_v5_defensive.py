# -*- coding: utf-8 -*-
"""Node 6 v5-defensive 唯一核心：小池 / 双态 / 持仓旁路 / Fail-Closed / D4 确定性准入。

覆盖 `got_node_6_v2_0.md` §三 的主路径；不依赖 v2/v3 旧核心。
"""

from __future__ import annotations

import inspect
import json
import re
from datetime import date
from types import SimpleNamespace

import pytest

from src.got.node6 import policy as policy_mod
from src.got.node6 import semantic_verify
from src.got.node6 import v5_defensive as v5
from src.got.node6.policy import (
    DEFAULT_STEP5_PROBING_CAP,
    POLICY_VERSION_V5_DEFENSIVE,
    Node6V5Policy,
    load_node6_v5_policy,
)

D0 = date(2026, 12, 4)


# ---------------------------------------------------------------------------
# 合成供数
# ---------------------------------------------------------------------------


def _feature(
    code: str,
    name: str,
    *,
    lane: str = "mainline",
    family: str | None = None,
    strength: float = 50.0,
) -> SimpleNamespace:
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


def _stock(
    code: str,
    name: str,
    board_codes: list[str],
    *,
    veto_red: bool = False,
    veto_score: float = 0.5,
    **extra,
) -> dict:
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


def _supply(
    stocks: list[dict],
    sectors: list[dict],
    *,
    macro: dict | None = None,
    meta: dict | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        as_of=D0.isoformat(),
        stocks={stock["code"]: stock for stock in stocks},
        sectors={sector["code"]: sector for sector in sectors},
        macro=macro or _macro(),
        meta=meta or {},
    )


def _news(
    events: list | None = None,
    *,
    board_evidence: dict | None = None,
    board_events: dict | None = None,
    negative_alerts: list | None = None,
    fermenting_clusters: list | None = None,
    ledger_codes: list[str] | None = None,
) -> SimpleNamespace:
    ledger = {
        code: [{
            "item_id": f"{code}-id",
            "title": f"{code} 台账",
            "direction": "positive",
            "confidence": 0.6,
        }]
        for code in (ledger_codes or [])
    }
    return SimpleNamespace(
        catalyst_calendar=SimpleNamespace(events=list(events or [])),
        board_news_evidence=dict(board_evidence or {}),
        board_events=dict(board_events or {}),
        negative_alerts=list(negative_alerts or []),
        fermenting_clusters=list(fermenting_clusters or []),
        board_ledger_evidence=ledger,
    )


def _calendar_event(
    sector: str,
    *,
    direction: str,
    confidence: float,
    impact: int = 2,
    title: str = "事件",
) -> SimpleNamespace:
    return SimpleNamespace(
        sector=sector,
        affected_sectors=[],
        direction=direction,
        confidence=confidence,
        impact_level=impact,
        event_date=D0,
        title=title,
    )


def _capital(
    states: dict[str, dict] | None = None,
    *,
    alerts: list[dict] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        board_capital_state=dict(states or {}),
        holdings_capital_alerts=list(alerts or []),
        migration_summary=None,
        evidence=SimpleNamespace(sector_flow=None),
    )


def _state(code: str, phase: str, **extra) -> dict:
    data = {
        "board_code": code,
        "board_name": "",
        "capital_phase": phase,
        "layer1_flow": {"amt_share_pct_60d": 0.5, "pv_confirm_tag": "confirm"},
        "layer2_game": {},
        "layer3_netflow": {"flow_ratio": 0.01, "divergence_tag": "neutral"},
        "semantic_card": "",
    }
    data.update(extra)
    return data


# ---------------------------------------------------------------------------
# 工具：合法 resonance 核验
# ---------------------------------------------------------------------------


def _prompt_codes(prompt: str) -> list[str]:
    codes = re.findall(r'"board_code"\s*:\s*"([^"]+)"', prompt)
    if not codes:
        codes = re.findall(r"\bB\d+\b", prompt)
    out: list[str] = []
    for code in codes:
        if code not in out:
            out.append(code)
    return out


def _verify_resonance(prompt: str) -> str:
    """所有卡片返回 resonance，并附上合法台账证据 id。"""
    verdicts = [
        {
            "board_code": code,
            "label": "resonance_confirm",
            "reason": "ok",
            "evidence_id": f"ledger:{code}-id",
            "evidence_ids": [f"ledger:{code}-id"],
        }
        for code in _prompt_codes(prompt)
    ]
    return json.dumps({"verdicts": verdicts}, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 契约：签名 / 单一核心
# ---------------------------------------------------------------------------


def test_signature_has_no_glue_and_exposes_sector_tiers():
    params = inspect.signature(v5.build_v5_defensive).parameters
    assert "glue" not in params
    assert "sector_tiers" in params
    assert "enforce_verify" in params
    assert params["enforce_verify"].default is True


def test_policy_is_v5_only():
    policy = load_node6_v5_policy({"GOT_NODE6_CORE": "v2"})
    assert policy.requested_core == POLICY_VERSION_V5_DEFENSIVE
    assert policy.effective_core == POLICY_VERSION_V5_DEFENSIVE
    assert policy.negative_min_confidence == pytest.approx(0.70)
    assert policy.step5_probing_cap == DEFAULT_STEP5_PROBING_CAP == 12
    snapshot = policy.snapshot()
    json.dumps(snapshot, ensure_ascii=False)
    assert snapshot["policy_version"] == POLICY_VERSION_V5_DEFENSIVE
    assert snapshot["step5_probing_cap"] == 12
    assert not hasattr(policy_mod, "Node6V3Policy")
    assert not hasattr(policy_mod, "resolve_veto_set")
    assert not hasattr(policy_mod, "node6_shadow_enabled")


def test_step5_cap_env_bounds_tier2():
    assert load_node6_v5_policy(
        {"GOT_NODE6_V5_STEP5_CAP": "3"},
    ).step5_probing_cap == 3
    assert load_node6_v5_policy(
        {"GOT_NODE6_V5_STEP5_CAP": "0"},
    ).step5_probing_cap == 0
    assert load_node6_v5_policy(
        {"GOT_NODE6_V5_STEP5_CAP": "-5"},
    ).step5_probing_cap == 0
    assert load_node6_v5_policy(
        {"GOT_NODE6_V5_STEP5_CAP": "not-int"},
    ).step5_probing_cap == DEFAULT_STEP5_PROBING_CAP
    assert load_node6_v5_policy({}).step5_probing_cap == DEFAULT_STEP5_PROBING_CAP


# ---------------------------------------------------------------------------
# Node 3 双态：engine_off vs silent_all
# ---------------------------------------------------------------------------


def test_engine_off_and_silent_all_are_distinguishable_and_keep_pool():
    features = [_feature("B1", "甲"), _feature("B2", "乙")]
    sectors = [_sector("B1", "甲"), _sector("B2", "乙")]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)

    off = v5.build_v5_defensive(
        supply=supply, features=features, as_of=D0, enforce_verify=False,
    )
    assert off.meta["capital_state_mode"] == "engine_off"
    assert off.meta["aperture_size"] == 2
    assert off.meta["counts"]["actionable"] == 0
    assert off.meta["counts"]["caution"] == 2
    assert off.meta["excluded"] == {}
    assert {intel.sector_code for intel in off.intels} == {"B1", "B2"}
    assert all(
        "capital_engine_off" in intel.reasoning for intel in off.intels
    )

    silent = v5.build_v5_defensive(
        supply=supply,
        features=features,
        capital=_capital({
            "B1": _state("B1", "silent"),
            "B2": _state("B2", "silent"),
        }),
        as_of=D0,
        enforce_verify=False,
    )
    assert silent.meta["capital_state_mode"] == "silent_all"
    assert silent.meta["aperture_size"] == 2
    assert silent.meta["counts"]["actionable"] == 0
    assert silent.meta["counts"]["caution"] == 2
    assert silent.meta["excluded"] == {}
    assert all(
        "capital_silent_all" in intel.reasoning for intel in silent.intels
    )


def test_non_314_supply_rows_are_outside_left_table():
    features = [_feature("B1", "甲")]
    sectors = [_sector("B1", "甲"), _sector("X9", "风格板", tier="active_core")]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)

    result = v5.build_v5_defensive(
        supply=supply,
        features=features,
        sector_tiers={"B1": "active_core"},
        as_of=D0,
        enforce_verify=False,
    )

    assert "X9" not in {intel.sector_code for intel in result.intels}
    assert result.meta["excluded"]["X9"] == "not_in_314_vocab"


# ---------------------------------------------------------------------------
# active_core：相位驱动 + climax 软降级 + 缺失不硬杀
# ---------------------------------------------------------------------------


def test_active_core_phases():
    codes = [f"B{idx}" for idx in range(1, 7)]
    names = ["试探", "确认", "静默", "衰竭", "高潮", "缺失"]
    features = [_feature(code, name) for code, name in zip(codes, names)]
    sectors = [_sector(code, name) for code, name in zip(codes, names)]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    capital = _capital({
        "B1": _state("B1", "probing"),
        "B2": _state("B2", "confirming"),
        "B3": _state("B3", "silent"),
        "B4": _state("B4", "fading"),
        "B5": _state("B5", "climax"),
    })

    result = v5.build_v5_defensive(
        supply=supply, features=features, capital=capital,
        as_of=D0, enforce_verify=False,
    )

    by_code = {intel.sector_code: intel for intel in result.intels}
    assert {"B1", "B2", "B5", "B6"} <= set(by_code)
    assert "B3" not in by_code and "B4" not in by_code
    assert result.meta["excluded"]["B3"] == "capital_silent"
    assert result.meta["excluded"]["B4"] == "capital_fading"
    assert by_code["B5"].classification == "caution"
    assert by_code["B5"].capital_phase == "climax"
    assert "B6" in result.meta["capital_missing"]
    assert by_code["B6"].classification == "caution"
    assert "capital_missing" in by_code["B6"].reasoning
    assert by_code["B1"].classification == "actionable"
    assert by_code["B2"].classification == "actionable"
    assert by_code["B1"].selection_rank == 2
    assert by_code["B2"].selection_rank == 1
    assert by_code["B2"].composite_score > by_code["B1"].composite_score


# ---------------------------------------------------------------------------
# dormant：confirming / 正向催化 / 发酵簇 解冻
# ---------------------------------------------------------------------------


def test_dormant_wake_paths():
    features = [
        _feature("B1", "活跃"),
        _feature("B2", "冷门无醒"),
        _feature("B3", "冷门确认"),
        _feature("B4", "冷门催化"),
        _feature("B5", "冷门发酵"),
    ]
    sectors = [
        _sector("B1", "活跃"),
        _sector("B2", "冷门无醒", tier="dormant"),
        _sector("B3", "冷门确认", tier="dormant"),
        _sector("B4", "冷门催化", tier="dormant"),
        _sector("B5", "冷门发酵", tier="dormant"),
    ]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    news = _news(
        [_calendar_event("冷门催化", direction="positive", confidence=0.80, impact=2)],
        fermenting_clusters=[{
            "board_code": "B5",
            "board_name": "冷门发酵",
            "direction": "positive",
            "mentions": 4,
        }],
    )
    capital = _capital({
        "B1": _state("B1", "probing"),
        "B2": _state("B2", "silent"),
        "B3": _state("B3", "confirming"),
        "B4": _state("B4", "silent"),
        "B5": _state("B5", "silent"),
    })

    result = v5.build_v5_defensive(
        supply=supply, features=features, capital=capital, news=news,
        as_of=D0, enforce_verify=False,
    )

    by_code = {intel.sector_code: intel for intel in result.intels}
    assert "B2" not in by_code
    assert result.meta["excluded"]["B2"] == "dormant_no_wake"
    assert {"B3", "B4", "B5"} <= set(by_code)
    assert set(result.meta["woken_dormant"]) == {"B3", "B4", "B5"}
    assert "dormant_woken:capital_confirming" in by_code["B3"].reasoning
    assert "dormant_woken" in by_code["B4"].reasoning
    assert "fermenting_cluster" in by_code["B5"].reasoning


def test_active_core_wake_promotes_fading_and_silent():
    features = [_feature("B1", "甲"), _feature("B2", "乙")]
    sectors = [_sector("B1", "甲"), _sector("B2", "乙")]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    capital = _capital({
        "B1": _state("B1", "fading"),
        "B2": _state("B2", "silent"),
    })
    news = _news([
        _calendar_event("甲", direction="positive", confidence=0.80, impact=2),
        _calendar_event("乙", direction="positive", confidence=0.75, impact=2),
    ])

    result = v5.build_v5_defensive(
        supply=supply, features=features, capital=capital, news=news,
        as_of=D0, enforce_verify=False,
    )

    by_code = {intel.sector_code: intel for intel in result.intels}
    assert by_code["B1"].classification == "actionable"
    assert by_code["B2"].classification == "actionable"
    assert by_code["B1"].selection_rank == 1
    assert by_code["B2"].selection_rank == 2
    assert "woken:" in by_code["B1"].reasoning
    assert "woken:" in by_code["B2"].reasoning
    assert result.meta["excluded"] == {}
    assert result.meta["woken_dormant"] == []


def test_ice_point_drops_probing_but_keeps_confirming_and_wake():
    features = [_feature("B1", "试探"), _feature("B2", "确认"), _feature("B3", "唤醒")]
    sectors = [_sector("B1", "试探"), _sector("B2", "确认"), _sector("B3", "唤醒")]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors, macro=_macro(ice_point=True))
    capital = _capital({
        "B1": _state("B1", "probing"),
        "B2": _state("B2", "confirming"),
        "B3": _state("B3", "silent"),
    })
    news = _news([
        _calendar_event("唤醒", direction="positive", confidence=0.80, impact=2),
    ])

    result = v5.build_v5_defensive(
        supply=supply, features=features, capital=capital, news=news,
        as_of=D0, enforce_verify=False,
    )

    by_code = {intel.sector_code: intel for intel in result.intels}
    assert result.meta["ice_point"] is True
    assert by_code["B1"].classification == "caution"
    assert "ice_point" in by_code["B1"].reasoning
    assert by_code["B2"].classification == "actionable"
    assert by_code["B3"].classification == "actionable"
    assert result.meta["counts"]["actionable"] == 2
    assert result.meta["step5_probing_trimmed"] == 0


def test_step5_cap_trims_tier2_only():
    features = [_feature("B1", "甲"), _feature("B2", "乙"), _feature("B3", "丙")]
    sectors = [_sector("B1", "甲"), _sector("B2", "乙"), _sector("B3", "丙")]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    capital = _capital({
        "B1": _state("B1", "probing", layer1_flow={
            "up_breadth": 0.30, "amt_share_delta_3d": 0.010,
        }),
        "B2": _state("B2", "probing", layer1_flow={
            "up_breadth": 0.20, "amt_share_delta_3d": 0.020,
        }),
        "B3": _state("B3", "probing", layer1_flow={
            "up_breadth": 0.10, "amt_share_delta_3d": 0.030,
        }),
    })

    result = v5.build_v5_defensive(
        supply=supply, features=features, capital=capital,
        policy=Node6V5Policy(step5_probing_cap=1),
        as_of=D0, enforce_verify=False,
    )

    by_code = {intel.sector_code: intel for intel in result.intels}
    assert by_code["B1"].classification == "actionable"
    assert by_code["B2"].classification == "caution"
    assert by_code["B3"].classification == "caution"
    assert "step5_cap" in by_code["B2"].reasoning
    assert "step5_cap" in by_code["B3"].reasoning
    assert result.meta["step5_rule"] == "deterministic_v1"
    assert result.meta["step5_probing_cap"] == 1
    assert result.meta["step5_probing_trimmed"] == 2


def test_soft_downgrade_keeps_board_as_caution():
    features = [_feature("B1", "甲"), _feature("B2", "乙")]
    sectors = [
        _sector("B1", "甲", soft_downgrade=True),
        _sector("B2", "乙"),
    ]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    capital = _capital({
        "B1": _state("B1", "confirming"),
        "B2": _state("B2", "confirming"),
    })

    result = v5.build_v5_defensive(
        supply=supply, features=features, capital=capital,
        as_of=D0, enforce_verify=False,
    )

    by_code = {intel.sector_code: intel for intel in result.intels}
    assert by_code["B1"].classification == "caution"
    assert by_code["B1"].selection_rank is None
    assert "soft_downgrade" in by_code["B1"].reasoning
    assert by_code["B1"].composite_score == pytest.approx(55.0)
    assert by_code["B1"].confidence == pytest.approx(0.60)
    assert by_code["B2"].classification == "actionable"
    assert result.meta["soft_downgrade"] == ["B1"]


def test_deterministic_scores_and_actionable_rank():
    features = [_feature("B1", "甲"), _feature("B2", "乙"), _feature("B3", "丙")]
    sectors = [_sector("B1", "甲"), _sector("B2", "乙"), _sector("B3", "丙")]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    capital = _capital({
        "B1": _state("B1", "confirming"),
        "B2": _state("B2", "fading"),
        "B3": _state("B3", "probing", layer1_flow={
            "up_breadth": 0.50, "amt_share_delta_3d": 0.010,
        }),
    })
    news = _news([
        _calendar_event("乙", direction="positive", confidence=0.80, impact=2),
    ])

    result = v5.build_v5_defensive(
        supply=supply, features=features, capital=capital, news=news,
        as_of=D0, enforce_verify=False,
    )

    by_code = {intel.sector_code: intel for intel in result.intels}
    assert by_code["B1"].selection_rank == 1
    assert by_code["B1"].composite_score == pytest.approx(85.0)
    assert by_code["B1"].confidence == pytest.approx(0.90)
    assert by_code["B1"].evidence_score == pytest.approx(0.85)
    assert by_code["B2"].selection_rank == 2
    assert by_code["B2"].composite_score == pytest.approx(80.0)
    assert by_code["B2"].confidence == pytest.approx(0.85)
    assert by_code["B3"].selection_rank == 3
    assert by_code["B3"].composite_score == pytest.approx(70.0)
    assert by_code["B3"].confidence == pytest.approx(0.80)
    assert by_code["B3"].score_contributions == {"rule": pytest.approx(0.70)}
    assert result.meta["step5_rule"] == "deterministic_v1"
    assert result.meta["evidence_floor"] == 0.0


# ---------------------------------------------------------------------------
# 持仓旁路：穿透 veto_shell，watch 告警照常产出
# ---------------------------------------------------------------------------


def test_holdings_veto_shell_watch_alert():
    sectors = [_sector("B9", "壳板块", tier="veto_shell")]
    stocks = [_stock("S1", "持仓甲", ["B9"], veto_red=True, veto_score=0.91)]
    supply = _supply(stocks, sectors)
    holdings = [{
        "symbol": "S1",
        "name": "持仓甲",
        "sector_name": "壳板块",
        "board_codes": ["B9"],
    }]

    result = v5.build_v5_defensive(
        supply=supply, features=[], holdings=holdings,
        as_of=D0, enforce_verify=False,
    )

    assert result.meta["excluded"]["B9"] == "veto_shell"
    intel = next(item for item in result.intels if item.sector_code == "B9")
    assert intel.classification == "watch"
    assert intel.sector_role == "holding"
    alert = result.watch_alerts[0]
    assert alert["code"] == "S1"
    assert alert["level"] == "alert"
    assert alert["stock_veto_alert"] is True
    assert "stock_veto_red" in alert["reasons"]
    assert "sector_veto_shell" in alert["reasons"]


def test_holdings_reduce_on_capital_fading_and_alert_on_news():
    sectors = [_sector("B1", "甲")]
    supply = _supply([_stock("S1", "持仓甲", ["B1"])], sectors)
    capital = _capital(
        {"B1": _state("B1", "fading")},
        alerts=[{
            "symbol": "S1",
            "board_code": "B1",
            "board_name": "甲",
            "trigger": "leverage",
            "severity": "high",
            "detail": "两融异常",
        }],
    )
    news = _news(negative_alerts=[{
        "alert_scope": "holding_direct",
        "stock_code": "S1",
        "event_type": "reduce",
        "alert_id": "n1",
        "confidence": 0.9,
    }])

    result = v5.build_v5_defensive(
        supply=supply, features=[_feature("B1", "甲")],
        holdings=[{"symbol": "S1", "name": "持仓甲", "board_codes": ["B1"]}],
        capital=capital, news=news,
        as_of=D0, enforce_verify=False,
    )

    alert = result.watch_alerts[0]
    assert alert["level"] == "alert"
    assert alert["capital_alert"] is True
    assert alert["news_alert"] is True
    assert any(reason.startswith("capital_phase_fading") for reason in alert["reasons"])
    assert any(reason.startswith("capital_alert:leverage") for reason in alert["reasons"])
    assert any(reason.startswith("holding_negative:reduce") for reason in alert["reasons"])


# ---------------------------------------------------------------------------
# Fail-Closed：异常 / 省略判定
# ---------------------------------------------------------------------------


def _basic_actionable_supply():
    features = [_feature("B1", "甲"), _feature("B2", "乙")]
    sectors = [_sector("B1", "甲"), _sector("B2", "乙")]
    stocks = [_stock("S1", "持仓甲", ["B1"], veto_red=True)]
    supply = _supply(stocks, sectors)
    news = _news(ledger_codes=["B1", "B2"])
    holdings = [{"symbol": "S1", "name": "持仓甲", "board_codes": ["B1"]}]
    capital = _capital({
        "B1": _state("B1", "confirming"),
        "B2": _state("B2", "confirming"),
    })
    return supply, features, news, holdings, capital


def test_verify_exception_is_fail_closed_but_watch_alerts_remain(monkeypatch):
    supply, features, news, holdings, capital = _basic_actionable_supply()

    def _boom(prompt: str) -> str:
        raise RuntimeError("llm timeout")

    result = v5.build_v5_defensive(
        supply=supply, features=features, holdings=holdings, news=news,
        capital=capital, as_of=D0, verify_fn=_boom, enforce_verify=True,
    )

    assert result.meta["verify"]["status"] == "failed"
    assert result.meta["verify"]["llm_status"] == "failed"
    assert result.meta["counts"]["actionable"] == 0
    assert all(
        intel.classification != "actionable"
        for intel in result.intels
        if intel.sector_code in {"B1", "B2"}
    )
    assert result.watch_alerts and result.watch_alerts[0]["level"] == "alert"


def test_verify_missing_fn_is_fail_closed(monkeypatch):
    supply, features, news, holdings, capital = _basic_actionable_supply()

    result = v5.build_v5_defensive(
        supply=supply, features=features, holdings=holdings, news=news,
        capital=capital, as_of=D0, verify_fn=None, enforce_verify=True,
    )

    assert result.meta["verify"]["status"] == "failed"
    assert result.meta["counts"]["actionable"] == 0


def test_omitted_verdict_is_not_actionable(monkeypatch):
    supply, features, news, holdings, capital = _basic_actionable_supply()

    def _partial(prompt: str) -> str:
        return json.dumps({
            "verdicts": [{
                "board_code": "B1",
                "label": "resonance_confirm",
                "reason": "ok",
                "evidence_ids": ["ledger:B1-id"],
            }],
        }, ensure_ascii=False)

    result = v5.build_v5_defensive(
        supply=supply, features=features, holdings=holdings, news=news,
        capital=capital, as_of=D0, verify_fn=_partial, enforce_verify=True,
    )

    by_code = {intel.sector_code: intel for intel in result.intels}
    assert by_code["B1"].classification == "actionable"
    assert by_code["B2"].classification == "caution"
    assert by_code["B2"].verify_label is None
    assert result.meta["counts"]["actionable"] == 1


def test_pool_ledger_pull_feeds_evidence_closure(monkeypatch):
    supply, features, news, holdings, capital = _basic_actionable_supply()
    news.board_ledger_evidence = {}
    calls: dict = {}

    def _fake_pull(news_ctx, boards, as_of, max_boards=None):
        calls["boards"] = list(boards)
        news_ctx.board_ledger_evidence = {
            "B1": [{
                "item_id": "B1-id",
                "title": "B1 潜伏台账",
                "direction": "positive",
                "confidence": 0.6,
            }],
        }
        return {"boards": len(boards), "evidence_rows": 1, "status": "ok", "ledger_empty": False}

    monkeypatch.setattr("src.got.node4.pull.pull_for_boards", _fake_pull)

    result = v5.build_v5_defensive(
        supply=supply, features=features, holdings=holdings, news=news,
        capital=capital, as_of=D0, verify_fn=_verify_resonance, enforce_verify=True,
        pull_ledger=True,
    )

    assert calls["boards"] == ["B1", "B2"]
    assert result.meta["ledger_pull"]["status"] == "ok"
    by_code = {intel.sector_code: intel for intel in result.intels}
    assert by_code["B1"].classification == "actionable"
    assert "台账" in by_code["B1"].reasoning


def test_pool_ledger_pull_orders_step5_before_caution(monkeypatch):
    supply, features, news, holdings, capital = _basic_actionable_supply()
    supply.sectors["B3"] = _sector("B3", "丙")
    features.append(_feature("B3", "丙"))
    calls: dict = {}

    def _fake_pull(news_ctx, boards, as_of, max_boards=None):
        calls["boards"] = list(boards)
        news_ctx.board_ledger_evidence = {}
        return {"boards": len(boards), "evidence_rows": 0, "status": "empty", "ledger_empty": True}

    monkeypatch.setattr("src.got.node4.pull.pull_for_boards", _fake_pull)

    result = v5.build_v5_defensive(
        supply=supply, features=features, holdings=holdings, news=news,
        capital=capital, as_of=D0, verify_fn=_verify_resonance, enforce_verify=True,
        pull_ledger=True,
    )

    assert calls["boards"] == ["B1", "B2", "B3"]
    by_code = {intel.sector_code: intel for intel in result.intels}
    assert by_code["B3"].classification == "caution"


def test_resonance_is_actionable_and_cards_are_filled(monkeypatch):
    supply, features, news, holdings, capital = _basic_actionable_supply()

    result = v5.build_v5_defensive(
        supply=supply, features=features, holdings=holdings, news=news,
        capital=capital, as_of=D0, verify_fn=_verify_resonance, enforce_verify=True,
    )

    actionable = [intel for intel in result.intels if intel.classification == "actionable"]
    assert {intel.sector_code for intel in actionable} == {"B1", "B2"}
    for intel in result.intels:
        assert intel.tech_supply_card
        assert intel.capital_game_card
        assert intel.crowding_tag is not None
    assert result.meta["verify"]["status"] == "ok"
    assert result.meta["verify"]["llm_status"] == "ok"
    assert "B1" in result.meta["event_timeline"]


# ---------------------------------------------------------------------------
# 家族上限 / leader_spillover 0.70 消费侧过滤
# ---------------------------------------------------------------------------


def test_family_cap_two():
    codes = ["B1", "B2", "B3", "B4"]
    features = [_feature(code, f"甲{code}", family="家族甲") for code in codes]
    sectors = [_sector(code, f"甲{code}") for code in codes]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    capital = _capital({
        "B1": _state("B1", "probing", layer1_flow={
            "up_breadth": 0.40, "amt_share_delta_3d": 0.010,
        }),
        "B2": _state("B2", "probing", layer1_flow={
            "up_breadth": 0.30, "amt_share_delta_3d": 0.020,
        }),
        "B3": _state("B3", "probing", layer1_flow={
            "up_breadth": 0.20, "amt_share_delta_3d": 0.030,
        }),
        "B4": _state("B4", "probing", layer1_flow={
            "up_breadth": 0.10, "amt_share_delta_3d": 0.040,
        }),
    })

    result = v5.build_v5_defensive(
        supply=supply, features=features, capital=capital,
        as_of=D0, enforce_verify=False,
    )

    actionable = [intel.sector_code for intel in result.intels
                  if intel.classification == "actionable"]
    assert actionable == ["B1", "B2"]
    assert result.meta["family_cap"] == 2
    assert result.meta["family_cap_trimmed"] == 2
    by_code = {intel.sector_code: intel for intel in result.intels}
    assert "family_cap" in by_code["B3"].reasoning
    assert "family_cap" in by_code["B4"].reasoning
    assert result.meta["step5_probing_trimmed"] == 0


def test_family_cap_does_not_trim_tier1():
    codes = ["B1", "B2", "B3"]
    features = [_feature(code, f"甲{code}", family="家族甲") for code in codes]
    sectors = [_sector(code, f"甲{code}") for code in codes]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    capital = _capital({
        "B1": _state("B1", "confirming"),
        "B2": _state("B2", "confirming"),
        "B3": _state("B3", "confirming"),
    })

    result = v5.build_v5_defensive(
        supply=supply, features=features, capital=capital,
        as_of=D0, enforce_verify=False,
    )

    actionable = [intel.sector_code for intel in result.intels
                  if intel.classification == "actionable"]
    assert actionable == ["B1", "B2", "B3"]
    assert result.meta["family_cap_trimmed"] == 0


def test_leader_spillover_threshold():
    features = [_feature("B1", "甲")]
    sectors = [_sector("B1", "甲")]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    capital = _capital({"B1": _state("B1", "probing")})

    below = v5.build_v5_defensive(
        supply=supply,
        features=features,
        capital=capital,
        news=_news(negative_alerts=[{
            "alert_scope": "leader_spillover",
            "board_code": "B1",
            "board_codes": ["B1"],
            "board_name": "甲",
            "event_type": "regulatory",
            "alert_id": "a1",
            "confidence": 0.69,
        }]),
        as_of=D0,
        enforce_verify=False,
    )
    assert "B1" in {intel.sector_code for intel in below.intels}

    at_threshold = v5.build_v5_defensive(
        supply=supply,
        features=features,
        capital=capital,
        news=_news(negative_alerts=[{
            "alert_scope": "leader_spillover",
            "board_code": "B1",
            "board_codes": ["B1"],
            "board_name": "甲",
            "event_type": "regulatory",
            "alert_id": "a2",
            "confidence": 0.70,
        }]),
        as_of=D0,
        enforce_verify=False,
    )
    assert "B1" not in {intel.sector_code for intel in at_threshold.intels}
    assert at_threshold.meta["excluded"]["B1"].startswith("negative_catalyst")


# ---------------------------------------------------------------------------
# 归档：无 shadow 命名
# ---------------------------------------------------------------------------


def test_artifact_name_and_summary_have_no_shadow(tmp_path):
    payload = {
        "as_of": D0.isoformat(),
        "meta": {
            "nan": float("nan"),
            "inf": float("inf"),
            "capital_state_mode": "active",
            "counts": {"actionable": 0},
            "verify": {"status": "failed", "llm_status": "failed"},
        },
        "watch_alerts": [],
        "actionable": [],
        "intels": [],
    }
    path = v5.write_defensive_artifact(D0, payload, base_dir=tmp_path)

    assert path == tmp_path / "20261204" / v5.DEFENSIVE_ARTIFACT_NAME
    assert "shadow" not in v5.DEFENSIVE_ARTIFACT_NAME
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded["meta"]["nan"] is None
    assert loaded["meta"]["inf"] is None
    lines = v5.render_defensive_summary(loaded)
    assert lines and "v5-defensive" in lines[0]
    assert not any("shadow" in line.lower() for line in lines)
    assert not hasattr(v5, "SHADOW_ARTIFACT_NAME")
    assert not hasattr(v5, "build_shadow_payload")
    assert not hasattr(v5, "write_shadow_artifact")
    assert not hasattr(v5, "render_shadow_summary")


def test_missing_supply_still_emits_watch_alerts():
    result = v5.build_v5_defensive(
        supply=None,
        features=[_feature("B1", "任意")],
        holdings=[{"symbol": "S1", "name": "持仓甲", "board_codes": ["B1"]}],
        as_of=D0,
    )

    assert result.meta["status"] == "missing_supply"
    assert result.intels == []
    assert result.watch_alerts and result.watch_alerts[0]["reasons"] == ["supply_missing"]
    assert result.position_limit == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# D5：语义卡单一事实源（314 tier / 已唤醒 / 派发 NA）
# ---------------------------------------------------------------------------


def _card_sector(**extra) -> dict:
    tier = extra.pop("tier", "active_core")
    return _sector(
        "B1",
        "甲",
        tier=tier,
        semantic_card=(
            "状态:dormant | 位置:MA60+2% | 健康股:5/6 | "
            "派发占比:0%(安全) | 资金:2日连流(Z=+0.0)"
        ),
        **extra,
    )


def test_semantic_card_overwrites_status_with_314_tier():
    policy = load_node6_v5_policy()
    sector = _card_sector(distribution_risk=0.42)

    card = v5._semantic_card(sector, "B1", "甲", "active_core", policy)

    assert card.startswith("状态:active_core")
    assert "状态:dormant" not in card
    assert "派发占比:42%(警戒)" in card
    assert "派发占比:0%(安全)" not in card
    # 其余供数段保留；资金段已归口 Node 3 资金卡
    assert "位置:MA60+2%" in card
    assert "健康股:5/6" in card
    assert "资金:2日连流(Z=+0.0)" not in card


def test_semantic_card_marks_woken_dormant():
    policy = load_node6_v5_policy()
    sector = _card_sector(tier="dormant")

    card = v5._semantic_card(sector, "B1", "甲", "dormant", policy, woken=True)

    assert "状态:dormant(已唤醒)" in card
    assert "状态:dormant |" not in card


def test_semantic_card_missing_distribution_risk_renders_na():
    policy = load_node6_v5_policy()
    sector = _card_sector(
        distribution_risk=None,
        distribution_risk_weighted=None,
    )

    card = v5._semantic_card(sector, "B1", "甲", "active_core", policy)

    assert "派发占比:NA(缺失)" in card
    assert "0%(安全)" not in card

    # 上游遗留 0.0 + basis=missing：不得伪装成安全
    stale = _card_sector(
        distribution_risk=0.0,
        distribution_risk_weighted=0.0,
        distribution_risk_basis="missing",
    )
    stale_card = v5._semantic_card(stale, "B1", "甲", "active_core", policy)
    assert "派发占比:NA(缺失)" in stale_card
    assert "0%(安全)" not in stale_card


def test_sector_soft_ignores_partial_or_missing_basis():
    policy = load_node6_v5_policy()

    assert v5._sector_soft(
        _sector("B1", "甲", distribution_risk=0.90,
                distribution_risk_basis="observed"),
        None,
        policy,
    )
    assert not v5._sector_soft(
        _sector("B1", "甲", distribution_risk=0.90,
                distribution_risk_basis="partial"),
        None,
        policy,
    )
    assert not v5._sector_soft(
        _sector("B1", "甲", distribution_risk=0.90,
                distribution_risk_basis="missing"),
        None,
        policy,
    )
    assert not v5._sector_soft(
        _sector("B1", "甲", distribution_risk=None,
                distribution_risk_weighted=None,
                distribution_risk_basis="observed"),
        None,
        policy,
    )


def test_crowded_divergence_requires_share_and_zscore():
    policy = load_node6_v5_policy()

    # 双输入缺一 -> None（缺失不是 False-as-signal）
    assert v5._crowded_divergence(
        _sector("B1", "甲", turnover_share_pct60=None),
        _state("B1", "silent", layer3_netflow={"zscore_20d": -1.0}),
        policy,
    ) is None
    assert v5._crowded_divergence(
        _sector("B1", "甲", turnover_share_pct60=0.95),
        _state("B1", "silent"),
        policy,
    ) is None
    assert v5._crowded_divergence(
        _sector("B1", "甲", turnover_share_pct60=0.95), None, policy
    ) is None

    # 份额高位 + 净流出 -> True；份额未到线或净流入 -> False
    assert v5._crowded_divergence(
        _sector("B1", "甲", turnover_share_pct60=0.95),
        _state("B1", "silent", layer3_netflow={"zscore_20d": -1.5}),
        policy,
    ) is True
    assert v5._crowded_divergence(
        _sector("B1", "甲", turnover_share_pct60=0.50),
        _state("B1", "silent", layer3_netflow={"zscore_20d": -1.5}),
        policy,
    ) is False
    assert v5._crowded_divergence(
        _sector("B1", "甲", turnover_share_pct60=0.95),
        _state("B1", "silent", layer3_netflow={"zscore_20d": 0.5}),
        policy,
    ) is False


def test_sector_soft_ignores_legacy_crowded_flag():
    """供给侧遗留 crowded_divergence 字段不得再驱动 Node 6 软降权。"""
    policy = load_node6_v5_policy()
    sector = _sector(
        "B1",
        "甲",
        distribution_risk=0.0,
        distribution_risk_basis="observed",
        soft_downgrade=False,
        crowded_divergence=True,
        turnover_share_pct60=0.50,
    )

    assert not v5._sector_soft(sector, None, policy)
    assert not v5._sector_soft(
        sector, _state("B1", "silent", layer3_netflow={"zscore_20d": 1.0}), policy
    )


def test_semantic_card_renders_crowded_segment():
    policy = load_node6_v5_policy()
    sector = _card_sector(turnover_share_pct60=0.95)

    yes_card = v5._semantic_card(
        sector,
        "B1",
        "甲",
        "active_core",
        policy,
        state=_state("B1", "silent", layer3_netflow={"zscore_20d": -1.5}),
    )
    assert "拥挤背离:是" in yes_card

    no_card = v5._semantic_card(
        sector,
        "B1",
        "甲",
        "active_core",
        policy,
        state=_state("B1", "silent", layer3_netflow={"zscore_20d": 0.5}),
    )
    assert "拥挤背离:否" in no_card

    na_card = v5._semantic_card(sector, "B1", "甲", "active_core", policy)
    assert "拥挤背离:NA" in na_card


# ---------------------------------------------------------------------------
# D1：board_news_evidence 作用域纵深防御
# ---------------------------------------------------------------------------


def _negative_board_row(**extra) -> dict:
    row = {
        "direction": "negative",
        "confidence": 0.80,
        "title": "港股单票减持",
    }
    row.update(extra)
    return row


def _run_with_board_evidence(row: dict):
    supply = _supply([_stock("S1", "持仓甲", ["B1"])], [_sector("B1", "甲")])
    return v5.build_v5_defensive(
        supply=supply,
        features=[_feature("B1", "甲")],
        capital=_capital({"B1": _state("B1", "confirming")}),
        news=_news(board_evidence={"B1": [row]}),
        as_of=D0,
        enforce_verify=False,
    )


def test_negative_board_news_row_requires_sector_scope():
    company = _run_with_board_evidence(
        _negative_board_row(alert_scope="holding_direct", impact_scope="company"),
    )
    assert "B1" in {intel.sector_code for intel in company.intels}
    assert "negative_catalyst" not in str(company.meta["excluded"].get("B1", ""))

    sector = _run_with_board_evidence(
        _negative_board_row(alert_scope="sector_wide", impact_scope="sector"),
    )
    assert "B1" not in {intel.sector_code for intel in sector.intels}
    assert sector.meta["excluded"]["B1"].startswith("negative_catalyst")

    mismatch = _run_with_board_evidence(
        _negative_board_row(alert_scope="sector_wide", impact_scope="company"),
    )
    assert "B1" in {intel.sector_code for intel in mismatch.intels}


# ---------------------------------------------------------------------------
# D6：富索引 / 跨前缀去重 / cap ID / prompt 透传
# ---------------------------------------------------------------------------


def test_board_evidence_index_dedupes_event_prefixes_and_issues_cap_id():
    news = _news()
    news.board_news_evidence = {
        "B1": [{
            "event_id": "ev:abc",
            "title": "新闻标题",
            "summary": "新闻摘要",
            "direction": "positive",
            "confidence": 0.80,
        }],
    }
    news.board_events = {
        "B1": [{
            "event_id": "ev:abc",
            "title": "推送标题",
            "published_at": "2026-12-09 14:41:56",
            "source_channel": "llm_extracted",
            "source_type": "中证报",
            "direction": "positive",
            "confidence": 0.80,
        }],
    }
    news.board_ledger_evidence = {
        "B1": [{
            "cluster_id": "evt:ev:abc",
            "title": "台账标题",
            "source": "ledger_pull",
            "direction": "positive",
            "confidence": 0.60,
        }],
    }
    state = _state("B1", "probing")
    state["layer1_flow"] = {"up_breadth": 0.55, "amt_share_delta_3d": 0.012}

    index = v5._board_evidence_index(news, "B1", None, state, D0)

    assert list(index) == ["news:abc", "cap:B1"]
    entry = index["news:abc"]
    assert entry["board_code"] == "B1"
    assert entry["kind"] == "news"
    assert entry["title"] == "新闻标题"
    # 来源/日期由同事件 push 行补齐，禁止（未知来源）
    assert entry["source"] == "中证报"
    assert entry["date"] == "2026-12-09"
    cap = index["cap:B1"]
    assert cap["kind"] == "capital"
    assert cap["phase"] == "probing"
    assert cap["source"] == "capital"
    assert cap["date"] == D0.isoformat()
    assert "宽度:55%" in cap["title"]
    assert "3日份额:+1.20%" in cap["title"]


def test_board_evidence_index_uses_history_basis_in_cap_title():
    news = _news()
    state = _state("B1", "probing")
    state["layer1_flow"] = {
        "up_breadth": 0.55,
        "amt_share_delta_3d": 0.012,
        "history_basis": "single_point",
        "history_latest_date": "2026-11-09",
    }

    index = v5._board_evidence_index(news, "B1", None, state, D0)

    cap = index["cap:B1"]
    assert "较 2026-11-09份额:+1.20%" in cap["title"]
    assert "3日份额" not in cap["title"]


def test_board_evidence_index_includes_fermenting_cluster_titles():
    news = _news(fermenting_clusters=[{
        "board_code": "B5",
        "board_name": "港口",
        "direction": "neutral",
        "mentions": 5,
        "ferment_days": 3,
        "last_seen": "2026-12-10",
        "titles": [
            "小摩：招商局港口维持“增持”评级 目标价24港元",
            "渤海海峡东部水域船舶定线制发布",
        ],
    }])

    index = v5._board_evidence_index(news, "B5", None, None, D0)

    assert "news:fermenting:B5" in index
    entry = index["news:fermenting:B5"]
    assert "小摩" in entry["title"]
    assert entry["source"] == "fermenting_cluster"
    assert entry["date"] == "2026-12-10"
    timeline = v5._event_timeline(news, "B5", None)
    assert timeline and timeline[0].startswith("ferment:")
    assert "小摩" in timeline[0]
    prompt_text = semantic_verify._evidence_index_text(index)
    assert "news:fermenting:B5" in prompt_text
    assert "小摩" in prompt_text


def test_board_evidence_index_includes_calendar_event_title():
    news = _news([
        _calendar_event(
            "B1", direction="positive", confidence=0.80, title="B1 政策落地",
        ),
    ])
    identity = v5.IdentityIndex([{"code": "B1", "name": "B1"}])

    index = v5._board_evidence_index(news, "B1", identity, None, D0)

    matches = [
        entry for evidence_id, entry in index.items()
        if evidence_id.startswith("news:") and entry.get("title") == "B1 政策落地"
    ]
    assert matches
    timeline = v5._event_timeline(news, "B1", identity)
    assert timeline and timeline[0].startswith("cal:positive:")


def test_calendar_evidence_ids_are_board_specific():
    event = _calendar_event(
        "B1", direction="positive", confidence=0.80, title="扇出事件",
    )
    event.affected_sectors = ["B1", "B2"]
    news = _news([event])
    identity = v5.IdentityIndex([
        {"code": "B1", "name": "B1"},
        {"code": "B2", "name": "B2"},
    ])

    combined: dict = {}
    for code in ("B1", "B2"):
        index = v5._board_evidence_index(news, code, identity, None, D0)
        for evidence_id, meta in index.items():
            combined.setdefault(evidence_id, meta)

    news_ids = [key for key in combined if key.startswith("news:")]
    assert len(news_ids) == 2
    assert all(combined[key]["title"] == "扇出事件" for key in news_ids)
    assert any(key.endswith(":B1") for key in news_ids)
    assert any(key.endswith(":B2") for key in news_ids)


def test_commodity_negative_is_soft_unless_extreme():
    def _row(change: float) -> dict:
        return {
            "title": f"甲醇2701 4日累计{change:+.2f}%",
            "direction": "negative",
            "confidence": 0.70,
            "evidence_ids": ["commodity:MA2701:2026-12-10"],
            "source_channel": "commodity_rule",
            "event_type": "commodity_move",
            "change_pct": change,
            "window_days": 4,
        }

    policy = Node6V5Policy()
    soft_news = _news(board_evidence={"B1": [_row(-4.43)]})
    assert v5._negative_reasons(soft_news, "B1", None, policy) == []

    hard_news = _news(board_evidence={"B1": [_row(-9.00)]})
    reasons = v5._negative_reasons(hard_news, "B1", None, policy)
    assert reasons and reasons[0].startswith("negative_catalyst:")


def test_verify_prompt_carries_rich_titles_sources_and_cap_ids(monkeypatch):
    supply, features, news, holdings, _ = _basic_actionable_supply()
    news.board_events = {
        "B1": [{
            "event_id": "ev:p1",
            "title": "B1 招标落地",
            "source_type": "中证报",
            "published_at": "2026-12-09 10:00:00",
            "direction": "positive",
            "confidence": 0.80,
        }],
        "B2": [{
            "event_id": "ev:p2",
            "title": "B2 政策落地",
            "source_type": "财联社",
            "published_at": "2026-12-09 11:00:00",
            "direction": "positive",
            "confidence": 0.75,
        }],
    }
    captured: dict = {}

    def _verify(prompt: str) -> str:
        captured["prompt"] = prompt
        return _verify_resonance(prompt)

    result = v5.build_v5_defensive(
        supply=supply,
        features=features,
        holdings=holdings,
        news=news,
        capital=_capital({
            "B1": _state("B1", "confirming"),
            "B2": _state("B2", "probing"),
        }),
        as_of=D0,
        verify_fn=_verify,
        enforce_verify=True,
    )

    prompt = captured["prompt"]
    assert "cap:B1" in prompt
    assert "cap:B2" in prompt
    assert "B1 招标落地" in prompt
    assert "B2 政策落地" in prompt
    assert "来源: 中证报" in prompt
    assert "来源: 财联社" in prompt
    assert "板块: B1" in prompt
    assert "相位: confirming" in prompt

    allowed = result.meta["verify"]["allowed_evidence_ids"]
    assert isinstance(allowed, list)
    assert all(isinstance(item, str) for item in allowed)
    assert "cap:B1" in allowed and "cap:B2" in allowed
    assert "ledger:B1-id" in allowed
    assert result.meta["verify"]["status"] == "ok"


def test_ths_hot_sectors_and_supply_status_wired():
    supply = _supply(
        [], [_sector("B1", "甲")], meta={"status": "ok"},
    )
    result = v5.build_v5_defensive(
        supply=supply,
        features=[_feature("B1", "甲")],
        capital=_capital({"B1": _state("B1", "confirming")}),
        news=_news(),
        sector_tiers={"B1": "active_core"},
        ths_hot_sectors={"甲": 321.5},
        as_of=D0,
        enforce_verify=False,
    )
    assert result.meta["supply_status"] == "ok"
    intel = next(i for i in result.intels if i.sector_code == "B1")
    assert "热榜热度: THS热榜#1" in intel.reasoning
    assert "THS缺失" not in intel.reasoning


def test_news_check_only_marks_event_wake_as_catalyzed():
    supply = _supply([], [_sector("B1", "甲", tier="dormant")])
    capital_wake = v5.build_v5_defensive(
        supply=supply,
        features=[],
        capital=_capital({"B1": _state("B1", "confirming")}),
        news=_news(),
        sector_tiers={"B1": "dormant"},
        as_of=D0,
        enforce_verify=False,
    )
    capital_intel = next(i for i in capital_wake.intels if i.sector_code == "B1")
    assert "dormant_woken:capital_confirming" in capital_intel.reasoning
    assert capital_intel.news_check == "neutral"

    event_wake = v5.build_v5_defensive(
        supply=supply,
        features=[],
        capital=_capital({"B1": _state("B1", "silent")}),
        news=_news(events=[_calendar_event("甲", direction="positive", confidence=0.9)]),
        sector_tiers={"B1": "dormant"},
        as_of=D0,
        enforce_verify=False,
    )
    event_intel = next(i for i in event_wake.intels if i.sector_code == "B1")
    assert "dormant_woken:" in event_intel.reasoning
    assert event_intel.news_check == "catalyzed"
