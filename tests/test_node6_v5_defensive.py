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
    break_signals: dict | None = None,
    indicators: dict | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        code=code,
        name=name,
        lane_hint=lane,
        frame_group=family,
        strength_score=strength,
        lifecycle=None,
        indicators=dict(indicators or {}),
        break_signals=dict(break_signals or {}),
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
    ledger_evidence: dict | None = None,
    commodity_signals: list | None = None,
) -> SimpleNamespace:
    ledger = (
        dict(ledger_evidence)
        if ledger_evidence is not None
        else {
            code: [{
                "item_id": f"{code}-id",
                "title": f"{code} 台账",
                "direction": "positive",
                "confidence": 0.6,
            }]
            for code in (ledger_codes or [])
        }
    )
    return SimpleNamespace(
        catalyst_calendar=SimpleNamespace(events=list(events or [])),
        board_news_evidence=dict(board_evidence or {}),
        board_events=dict(board_events or {}),
        negative_alerts=list(negative_alerts or []),
        fermenting_clusters=list(fermenting_clusters or []),
        board_ledger_evidence=ledger,
        commodity_signals=list(commodity_signals or []),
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


def test_verify_batches_large_actionable_pool(monkeypatch):
    codes = [f"B{i:02d}" for i in range(1, 32)]
    features = [_feature(code, f"甲{code}") for code in codes]
    sectors = [_sector(code, f"甲{code}") for code in codes]
    supply = _supply([_stock("S1", "持仓甲", [codes[0]], veto_red=True)], sectors)
    news = _news(ledger_codes=codes)
    holdings = [{"symbol": "S1", "name": "持仓甲", "board_codes": [codes[0]]}]
    capital = _capital({code: _state(code, "confirming") for code in codes})
    calls: list[int] = []

    def _verify(prompt: str) -> str:
        calls.append(len([code for code in _prompt_codes(prompt) if code != "..."]))
        return _verify_resonance(prompt)

    result = v5.build_v5_defensive(
        supply=supply, features=features, holdings=holdings, news=news,
        capital=capital, as_of=D0, verify_fn=_verify, enforce_verify=True,
        policy=Node6V5Policy(actionable_cap=0),
    )

    actionable = {
        intel.sector_code for intel in result.intels
        if intel.classification == "actionable"
    }
    assert calls == [v5.VERIFY_BATCH_SIZE, 1]
    assert all(size <= v5.VERIFY_BATCH_SIZE for size in calls)
    assert result.meta["verify"]["status"] == "ok"
    assert result.meta["verify"]["llm_status"] == "ok"
    assert result.meta["verify"]["batches"] == 2
    assert set(codes) <= actionable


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
    assert "B1" in {intel.sector_code for intel in at_threshold.intels}
    assert "B1" not in at_threshold.meta["excluded"]
    assert at_threshold.meta["soft_downgrade"] == ["B1"]
    intel = next(item for item in at_threshold.intels if item.sector_code == "B1")
    assert intel.classification == "caution"
    assert "company_spillover_caution:regulatory:a2" in intel.reasoning


def test_company_leader_spillover_is_soft_caution_not_hard_excluded():
    features = [_feature("B1", "甲")]
    sectors = [_sector("B1", "甲")]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    capital = _capital({"B1": _state("B1", "confirming")})

    result = v5.build_v5_defensive(
        supply=supply,
        features=features,
        capital=capital,
        news=_news(negative_alerts=[{
            "alert_scope": "leader_spillover",
            "impact_scope": "company",
            "board_code": "B1",
            "board_codes": ["B1"],
            "board_name": "甲",
            "event_type": "regulatory",
            "alert_id": "softcap",
            "confidence": 0.90,
        }]),
        as_of=D0,
        enforce_verify=False,
    )

    assert "B1" not in result.meta["excluded"]
    assert result.meta["soft_downgrade"] == ["B1"]
    intel = next(item for item in result.intels if item.sector_code == "B1")
    assert intel.classification == "caution"
    assert intel.reasoning.count("company_spillover_caution:regulatory:softcap") == 1


def test_sector_wide_sector_alert_is_hard_excluded():
    features = [_feature("B1", "甲")]
    sectors = [_sector("B1", "甲")]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    capital = _capital({"B1": _state("B1", "confirming")})

    result = v5.build_v5_defensive(
        supply=supply,
        features=features,
        capital=capital,
        news=_news(negative_alerts=[{
            "alert_scope": "sector_wide",
            "impact_scope": "sector",
            "board_code": "B1",
            "board_codes": ["B1"],
            "board_name": "甲",
            "event_type": "regulatory",
            "alert_id": "hard",
            "confidence": 0.90,
        }]),
        as_of=D0,
        enforce_verify=False,
    )

    assert "B1" not in {item.sector_code for item in result.intels}
    assert result.meta["excluded"]["B1"].startswith("negative_catalyst")


def test_negative_alert_legacy_missing_impact_scope_inference():
    features = [_feature("B1", "甲")]
    sectors = [_sector("B1", "甲")]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    capital = _capital({"B1": _state("B1", "confirming")})

    hard = v5.build_v5_defensive(
        supply=supply,
        features=features,
        capital=capital,
        news=_news(negative_alerts=[{
            "alert_scope": "sector_wide",
            "board_code": "B1",
            "board_codes": ["B1"],
            "board_name": "甲",
            "event_type": "regulatory",
            "alert_id": "legacy_sector",
            "confidence": 0.90,
        }]),
        as_of=D0,
        enforce_verify=False,
    )
    assert hard.meta["excluded"]["B1"].startswith("negative_catalyst")

    soft = v5.build_v5_defensive(
        supply=supply,
        features=features,
        capital=capital,
        news=_news(negative_alerts=[{
            "alert_scope": "leader_spillover",
            "board_code": "B1",
            "board_codes": ["B1"],
            "board_name": "甲",
            "event_type": "regulatory",
            "alert_id": "legacy_leader",
            "confidence": 0.90,
        }]),
        as_of=D0,
        enforce_verify=False,
    )
    assert "B1" not in soft.meta["excluded"]
    assert soft.meta["soft_downgrade"] == ["B1"]
    intel = next(item for item in soft.intels if item.sector_code == "B1")
    assert intel.classification == "caution"
    assert "company_spillover_caution:regulatory:legacy_leader" in intel.reasoning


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
    alert = result.watch_alerts[0]
    assert alert["sector_name"] is None
    assert [fact["board_code"] for fact in alert["board_facts"]] == ["B1"]
    assert alert["board_facts"][0]["reasons"] == []
    assert result.position_limit == pytest.approx(0.5)


def test_watch_alert_board_facts_structured_and_no_first_board_sector_name():
    sectors = [
        _sector("B1", "甲", distribution_risk=0.45),
        _sector("B2", "乙", tier="veto_shell"),
    ]
    supply = _supply([_stock("S1", "持仓甲", ["B1", "B2"])], sectors)
    capital = _capital(
        {
            "B1": _state(
                "B1", "fading",
                layer3_netflow={"divergence_tag": "distributing", "zscore_20d": -1.0},
            ),
            "B2": _state("B2", "silent"),
        },
        alerts=[{
            "symbol": "S1",
            "board_code": "B1",
            "board_name": "甲",
            "trigger": "leverage",
            "severity": "low",
        }],
    )
    result = v5.build_v5_defensive(
        supply=supply,
        features=[_feature("B1", "甲"), _feature("B2", "乙")],
        holdings=[{
            "symbol": "S1",
            "name": "持仓甲",
            "board_codes": ["B1", "B2"],
        }],
        capital=capital,
        as_of=D0,
        enforce_verify=False,
    )

    alert = result.watch_alerts[0]
    assert alert["sector_name"] is None
    assert alert["level"] == "alert"
    assert alert["sector_dist_alert"] is True
    assert alert["capital_alert"] is True
    assert alert["news_alert"] is False

    expected_keys = {
        "board_code", "board_name", "capital_phase", "fading",
        "crowded_divergence", "distribution_risk", "sector_negative",
        "sector_veto_shell", "capital_distributing", "capital_alert",
        "capital_alert_high", "reasons",
    }
    facts = {fact["board_code"]: fact for fact in alert["board_facts"]}
    assert set(facts) == {"B1", "B2"}
    for fact in facts.values():
        assert set(fact) == expected_keys
        for key in (
            "fading", "crowded_divergence", "sector_negative",
            "sector_veto_shell", "capital_distributing", "capital_alert",
            "capital_alert_high",
        ):
            assert isinstance(fact[key], bool)

    b1 = facts["B1"]
    assert b1["board_name"] == "甲"
    assert b1["capital_phase"] == "fading"
    assert b1["fading"] is True
    assert b1["crowded_divergence"] is False
    assert b1["distribution_risk"] == pytest.approx(0.45)
    assert b1["sector_negative"] is False
    assert b1["sector_veto_shell"] is False
    assert b1["capital_distributing"] is True
    assert b1["capital_alert"] is True
    assert b1["capital_alert_high"] is False
    assert "capital_alert:leverage:low" in b1["reasons"]
    assert "capital_phase_fading" in b1["reasons"]
    assert "capital_distributing" in b1["reasons"]
    assert "distribution_risk" in b1["reasons"]

    b2 = facts["B2"]
    assert b2["board_name"] == "乙"
    assert b2["sector_veto_shell"] is True
    assert b2["fading"] is False
    assert b2["capital_alert"] is False
    assert b2["capital_alert_high"] is False
    assert "sector_veto_shell" in b2["reasons"]
    assert "sector_veto_shell" in alert["reasons"]


def test_watch_alert_board_facts_missing_board_and_no_board_reduce():
    sectors = [_sector("B1", "甲", distribution_risk=0.45)]
    supply = _supply([_stock("S1", "持仓甲", ["B1", "B_MISSING"])], sectors)
    capital = _capital({
        "B1": _state(
            "B1", "fading",
            layer3_netflow={"divergence_tag": "distributing", "zscore_20d": -1.0},
        ),
    })
    result = v5.build_v5_defensive(
        supply=supply,
        features=[_feature("B1", "甲")],
        holdings=[{
            "symbol": "S1",
            "name": "持仓甲",
            "board_codes": ["B1", "B_MISSING"],
        }],
        capital=capital,
        as_of=D0,
        enforce_verify=False,
    )

    alert = result.watch_alerts[0]
    assert alert["level"] == "hold"
    assert alert["sector_name"] is None
    assert alert["sector_dist_alert"] is True
    assert alert["capital_alert"] is False
    facts = {fact["board_code"]: fact for fact in alert["board_facts"]}
    assert set(facts) == {"B1", "B_MISSING"}

    b1 = facts["B1"]
    assert b1["fading"] is True
    assert b1["capital_distributing"] is True
    assert b1["distribution_risk"] == pytest.approx(0.45)
    assert "capital_phase_fading" in b1["reasons"]
    assert "capital_distributing" in b1["reasons"]
    assert "distribution_risk" in b1["reasons"]

    missing = facts["B_MISSING"]
    assert missing["board_name"] == ""
    assert missing["capital_phase"] == ""
    assert missing["distribution_risk"] is None
    assert missing["reasons"] == []
    for key in (
        "fading", "crowded_divergence", "sector_negative",
        "sector_veto_shell", "capital_distributing", "capital_alert",
        "capital_alert_high",
    ):
        assert missing[key] is False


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


def test_negative_board_news_legacy_missing_impact_scope_inference():
    legacy_sector = _run_with_board_evidence(
        _negative_board_row(alert_scope="sector_wide"),
    )
    assert legacy_sector.meta["excluded"]["B1"].startswith("negative_catalyst")

    legacy_leader = _run_with_board_evidence(
        _negative_board_row(alert_scope="leader_spillover"),
    )
    assert "B1" in {intel.sector_code for intel in legacy_leader.intels}
    assert "negative_catalyst" not in str(
        legacy_leader.meta["excluded"].get("B1", "")
    )

    invalid_impact = _run_with_board_evidence(
        _negative_board_row(alert_scope="sector_wide", impact_scope="regional"),
    )
    assert "B1" in {intel.sector_code for intel in invalid_impact.intels}
    assert "negative_catalyst" not in str(
        invalid_impact.meta["excluded"].get("B1", "")
    )


def test_unscoped_ai_row_does_not_hard_exclude():
    unscoped = _run_with_board_evidence(_negative_board_row())
    assert "B1" in {intel.sector_code for intel in unscoped.intels}
    assert "negative_catalyst" not in str(
        unscoped.meta["excluded"].get("B1", "")
    )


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


def _fermenting_cluster(**extra):
    cluster = {
        "board_code": "B5",
        "board_name": "港口",
        "direction": "positive",
        "mentions": 5,
    }
    cluster.update(extra)
    return cluster


@pytest.mark.parametrize(
    "cluster",
    [
        _fermenting_cluster(direction="neutral", positive_ratio=0.8),
        _fermenting_cluster(direction="negative", positive_ratio=0.8),
        _fermenting_cluster(direction="", positive_ratio=0.8),
        _fermenting_cluster(positive_ratio=0.5),
        _fermenting_cluster(direction_counts={"positive": 1, "negative": 2}),
        _fermenting_cluster(direction_counts={"positive": 1, "negative": 1}),
    ],
)
def test_fermenting_wake_rejects_non_positive_or_weak_clusters(cluster):
    news = _news(fermenting_clusters=[cluster])
    assert v5._fermenting_wake(news, "B5", None) is None


@pytest.mark.parametrize(
    "cluster",
    [
        _fermenting_cluster(positive_ratio=0.6),
        _fermenting_cluster(direction_counts={"positive": 2, "negative": 1}),
        _fermenting_cluster(),
    ],
)
def test_fermenting_wake_accepts_clear_positive_clusters(cluster):
    news = _news(fermenting_clusters=[cluster])
    assert v5._fermenting_wake(news, "B5", None) == "fermenting_cluster:5提及"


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


def test_event_timeline_dedupes_across_cal_push_ai_and_ledger():
    title = "政策落地"
    event = _calendar_event(
        "B1", direction="positive", confidence=0.85, title=title,
    )
    event.event_id = "evt:ev:dup1"
    news = _news(
        [event],
        board_evidence={
            "B1": [{
                "event_id": "evt:dup1",
                "title": "政策 落地！",
                "direction": "negative",
                "confidence": 0.85,
            }],
        },
        board_events={
            "B1": [{
                "event_id": "dup1",
                "title": title,
                "direction": "positive",
                "confidence": 0.85,
            }],
        },
    )
    news.board_ledger_evidence = {
        "B1": [
            {
                "cluster_id": "news:llm_extracted:abc",
                "title": title,
                "direction": "positive",
                "confidence": 0.6,
            },
            {
                "cluster_id": "evt:ev:abc",
                "title": title,
                "direction": "positive",
                "confidence": 0.6,
            },
        ],
    }
    identity = v5.IdentityIndex([{"code": "B1", "name": "B1"}])

    timeline = v5._event_timeline(news, "B1", identity)

    assert timeline == ["cal:positive:政策落地"]


def test_event_timeline_dedupes_ledger_double_cluster_ids():
    news = _news()
    news.board_ledger_evidence = {
        "B1": [
            {
                "cluster_id": "news:llm_extracted:abc",
                "title": "同一事件",
                "direction": "positive",
                "confidence": 0.6,
            },
            {
                "cluster_id": "evt:ev:xyz",
                "title": "同一事件",
                "direction": "positive",
                "confidence": 0.6,
            },
        ],
    }

    assert v5._event_timeline(news, "B1", None) == [
        "ledger:positive:同一事件",
    ]


def test_event_timeline_keeps_eight_line_cap():
    news = _news()
    news.board_ledger_evidence = {
        "B1": [
            {
                "cluster_id": f"evt:ev:{idx}",
                "title": f"事件{idx}",
                "direction": "positive",
                "confidence": 0.6,
            }
            for idx in range(10)
        ],
    }

    timeline = v5._event_timeline(news, "B1", None)

    assert len(timeline) == 8
    assert timeline[0] == "ledger:positive:事件0"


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
            "alert_scope": "sector_wide",
            "impact_scope": "sector",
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


# ---------------------------------------------------------------------------
# Batch 2：跨日 board_memory / wake_episode / lead_lag / MA60 结构化字段
# ---------------------------------------------------------------------------


def _prev_memory(
    code: str,
    *,
    active: bool,
    start_date: str | None,
    no_followup_days: int,
) -> dict:
    return {
        "as_of": "2026-12-03",
        "boards": {
            code: {
                "classification": "caution",
                "group": "wake",
                "capital_phase": "silent",
                "lead_lag_tag": None,
                "wake_episode": {
                    "active": active,
                    "start_date": start_date,
                    "no_followup_days": no_followup_days,
                },
            },
        },
    }


def _one_board_result(
    *,
    state: dict,
    news=None,
    feature=None,
    sector=None,
    previous_memory=None,
    tier: str = "active_core",
    as_of: date = D0,
):
    supply = _supply([], [sector or _sector("B1", "甲", tier=tier)])
    return v5.build_v5_defensive(
        supply=supply,
        features=[feature or _feature("B1", "甲")],
        capital=_capital({"B1": state}),
        news=news or _news(),
        sector_tiers={"B1": tier},
        as_of=as_of,
        enforce_verify=False,
        previous_memory=previous_memory,
    )


def test_board_memory_artifact_roundtrip_and_load_previous(tmp_path):
    supply = _supply([], [_sector("B1", "甲")])
    result = v5.build_v5_defensive(
        supply=supply,
        features=[_feature("B1", "甲")],
        capital=_capital({"B1": _state("B1", "confirming")}),
        news=_news(),
        sector_tiers={"B1": "active_core"},
        as_of=D0,
        enforce_verify=False,
    )

    memory = result.board_memory
    assert memory["as_of"] == D0.isoformat()
    entry = memory["boards"]["B1"]
    assert entry["classification"] == "actionable"
    assert entry["group"] == "confirming"
    assert entry["capital_phase"] == "confirming"
    assert "lead_lag_tag" in entry
    assert set(entry["wake_episode"]) == {
        "active", "start_date", "no_followup_days",
    }
    assert entry["wake_episode"]["active"] is True
    assert entry["wake_episode"]["start_date"] == D0.isoformat()
    assert entry["wake_episode"]["no_followup_days"] == 0

    path = v5.write_defensive_artifact(D0, result, base_dir=tmp_path)
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded["board_memory"]["boards"]["B1"] == entry

    # 更早日期：查询 D0 时只能读到 12-03（同日/未来日期不参与）
    v5.write_defensive_artifact(
        date(2026, 12, 3),
        {
            "as_of": "2026-12-03",
            "board_memory": {
                "as_of": "2026-12-03",
                "boards": {"OLD": {"classification": "caution"}},
            },
        },
        base_dir=tmp_path,
    )
    previous_d0 = v5.load_previous_board_memory(D0, base_dir=tmp_path)
    assert previous_d0["as_of"] == "2026-12-03"
    assert "OLD" in previous_d0["boards"]

    # 查询 12-05 时选最新 prior 12-04（优先最新且有 board_memory）
    previous_next = v5.load_previous_board_memory(
        date(2026, 12, 5), archive_root=tmp_path,
    )
    assert previous_next["as_of"] == D0.isoformat()
    assert previous_next["boards"]["B1"]["classification"] == "actionable"

    # fail-open：坏 JSON / 非 dict board_memory 跳过，回退到上一个有效归档
    broken_dir = tmp_path / "20261206"
    broken_dir.mkdir()
    (broken_dir / v5.DEFENSIVE_ARTIFACT_NAME).write_text(
        "{broken", encoding="utf-8",
    )
    bad_shape_dir = tmp_path / "20261207"
    bad_shape_dir.mkdir()
    (bad_shape_dir / v5.DEFENSIVE_ARTIFACT_NAME).write_text(
        json.dumps({"board_memory": []}), encoding="utf-8",
    )
    fallback = v5.load_previous_board_memory(date(2026, 12, 8), base_dir=tmp_path)
    assert fallback["as_of"] == D0.isoformat()
    assert v5.load_previous_board_memory(
        date(2026, 12, 8), base_dir=tmp_path / "missing",
    ) is None


def test_previous_memory_accepts_full_payload_and_continues_episode():
    feature = _feature("B1", "甲")
    feature.lifecycle = SimpleNamespace(
        phase_age=4, days_since_launch=4, phase_dwell=5,
    )
    previous = {
        "as_of": "2026-12-03",
        "board_memory": _prev_memory(
            "B1", active=True, start_date="2026-12-01", no_followup_days=2,
        ),
    }
    result = _one_board_result(
        state=_state("B1", "confirming"),
        feature=feature,
        previous_memory=previous,
    )
    intel = next(i for i in result.intels if i.sector_code == "B1")
    assert intel.classification == "actionable"
    episode = result.board_memory["boards"]["B1"]["wake_episode"]
    assert episode == {
        "active": True,
        "start_date": "2026-12-01",
        "no_followup_days": 0,
    }


def test_wake_episode_starts_on_news_when_capital_silent():
    news = _news([
        _calendar_event("甲", direction="positive", confidence=0.85, impact=2),
    ])
    result = _one_board_result(
        state=_state("B1", "silent"),
        news=news,
    )
    intels = {i.sector_code: i for i in result.intels}
    assert intels["B1"].classification == "actionable"
    episode = result.board_memory["boards"]["B1"]["wake_episode"]
    assert episode == {
        "active": True,
        "start_date": D0.isoformat(),
        "no_followup_days": 1,
    }


def test_wake_episode_expires_after_three_no_followup_days_and_suppresses():
    news = _news([
        _calendar_event("甲", direction="positive", confidence=0.85, impact=2),
    ])
    result = _one_board_result(
        state=_state("B1", "silent"),
        news=news,
        previous_memory=_prev_memory(
            "B1", active=True, start_date="2026-12-01", no_followup_days=2,
        ),
    )
    assert "B1" not in {i.sector_code for i in result.intels}
    assert result.meta["excluded"]["B1"] == "wake_episode_expired"
    entry = result.board_memory["boards"]["B1"]
    assert entry["classification"] == "excluded"
    assert entry["wake_episode"] == {
        "active": False,
        "start_date": None,
        "no_followup_days": 3,
    }

    dormant = _one_board_result(
        state=_state("B1", "silent"),
        news=news,
        sector=_sector("B1", "甲", tier="dormant"),
        previous_memory=_prev_memory(
            "B1", active=True, start_date="2026-12-01", no_followup_days=2,
        ),
        tier="dormant",
    )
    assert dormant.meta["excluded"]["B1"] == "dormant_no_wake"
    assert dormant.board_memory["boards"]["B1"]["wake_episode"]["active"] is False

    # 资金确认属于 follow-up，不抑制且计数重置
    confirmed = _one_board_result(
        state=_state("B1", "confirming"),
        news=news,
        previous_memory=_prev_memory(
            "B1", active=True, start_date="2026-12-01", no_followup_days=2,
        ),
    )
    assert "B1" in {i.sector_code for i in confirmed.intels}
    assert confirmed.board_memory["boards"]["B1"]["wake_episode"] == {
        "active": True,
        "start_date": "2026-12-01",
        "no_followup_days": 0,
    }


def test_wake_episode_fresh_high_impact_board_event_resets_and_dedupes_next_day():
    news = _news(board_events={
        "B1": [{
            "event_id": "evt:2026-12-18:robot",
            "title": "机器人标准发布",
            "direction": "positive",
            "confidence": 0.86,
        }],
    })
    result = _one_board_result(
        state=_state("B1", "silent"),
        news=news,
        previous_memory=_prev_memory(
            "B1", active=True, start_date="2026-12-01", no_followup_days=2,
        ),
    )
    assert "B1" in {i.sector_code for i in result.intels}
    assert result.meta["excluded"].get("B1") != "wake_episode_expired"
    entry = result.board_memory["boards"]["B1"]
    assert entry["wake_episode"] == {
        "active": True,
        "start_date": D0.isoformat(),
        "no_followup_days": 1,
    }
    seen = entry["seen_event_hashes"]
    assert len(seen) == 1

    # 次日同内容事件（仅 event_id/日期变化）仍在 prev seen → 不重复重置
    next_news = _news(board_events={
        "B1": [{
            "event_id": "evt:2026-12-19:robot",
            "title": "机器人 标准发布！",
            "direction": "positive",
            "confidence": 0.86,
        }],
    })
    next_result = _one_board_result(
        state=_state("B1", "silent"),
        news=next_news,
        previous_memory=result.board_memory,
        as_of=date(2026, 12, 5),
    )
    next_entry = next_result.board_memory["boards"]["B1"]
    assert next_entry["seen_event_hashes"] == seen
    assert next_entry["wake_episode"] == {
        "active": True,
        "start_date": D0.isoformat(),
        "no_followup_days": 2,
    }


def test_wake_episode_low_confidence_board_event_does_not_reset_and_expires():
    news = _news(board_events={
        "B1": [{
            "title": "机器人标准发布",
            "direction": "positive",
            "confidence": 0.78,
        }],
    })
    result = _one_board_result(
        state=_state("B1", "silent"),
        news=news,
        previous_memory=_prev_memory(
            "B1", active=True, start_date="2026-12-01", no_followup_days=2,
        ),
    )
    assert "B1" not in {i.sector_code for i in result.intels}
    assert result.meta["excluded"]["B1"] == "wake_episode_expired"
    entry = result.board_memory["boards"]["B1"]
    assert entry["wake_episode"] == {
        "active": False,
        "start_date": None,
        "no_followup_days": 3,
    }
    assert len(entry["seen_event_hashes"]) == 1


def test_wake_episode_high_confidence_low_impact_board_event_does_not_reset():
    news = _news(board_events={
        "B1": [{
            "title": "小利好落地",
            "direction": "positive",
            "confidence": 0.88,
            "impact": 2,
        }],
    })
    result = _one_board_result(
        state=_state("B1", "silent"),
        news=news,
        previous_memory=_prev_memory(
            "B1", active=True, start_date="2026-12-01", no_followup_days=2,
        ),
    )
    assert "B1" not in {i.sector_code for i in result.intels}
    assert result.meta["excluded"]["B1"] == "wake_episode_expired"
    assert result.board_memory["boards"]["B1"]["wake_episode"] == {
        "active": False,
        "start_date": None,
        "no_followup_days": 3,
    }


def test_lead_lag_tags_priced_in_news_first_capital_first_unclear():
    priced_news = _news(board_evidence={
        "B1": [{
            "title": "利好落地",
            "direction": "positive",
            "priced_in": True,
            "trading_days_since_first_seen": 0,
            "sector_excess_return_pct": 2.0,
        }],
    })
    priced = _one_board_result(
        state=_state("B1", "confirming", phase_dwell_days=2),
        news=priced_news,
    )
    priced_intel = next(i for i in priced.intels if i.sector_code == "B1")
    assert priced_intel.lead_lag["tag"] == "price_ahead_priced_in"
    assert priced_intel.lead_lag["priced_in"] is True
    assert priced_intel.lead_lag["news_age_days"] == 0
    assert priced_intel.lead_lag["sector_excess_return_pct"] == pytest.approx(2.0)
    assert "时序:price_ahead_priced_in" in priced_intel.reasoning

    excess_news = _news(board_evidence={
        "B1": [{
            "title": "涨价兑现",
            "direction": "neutral",
            "priced_in": False,
            "trading_days_since_first_seen": 3,
            "sector_excess_return_pct": 8.5,
        }],
    })
    excess = _one_board_result(
        state=_state("B1", "probing"),
        news=excess_news,
    )
    excess_intel = next(i for i in excess.intels if i.sector_code == "B1")
    assert excess_intel.lead_lag["tag"] == "price_ahead_priced_in"
    assert excess_intel.lead_lag["news_age_days"] == 3

    news_first = _one_board_result(
        state=_state("B1", "probing"),
        news=_news(board_evidence={
            "B1": [{
                "title": "早期催化",
                "direction": "neutral",
                "priced_in": False,
                "trading_days_since_first_seen": 1,
                "days_to_event": 2,
                "event_phase": "pre_run",
            }],
        }),
    )
    news_intel = next(i for i in news_first.intels if i.sector_code == "B1")
    assert news_intel.lead_lag["tag"] == "news_first_early"
    assert news_intel.lead_lag["days_to_event"] == 2
    assert news_intel.lead_lag["event_phase"] == "pre_run"
    assert "时序:news_first_early" in news_intel.reasoning

    feature = _feature("B1", "甲")
    feature.lifecycle = SimpleNamespace(
        phase_age=4, days_since_launch=4, phase_dwell=5,
    )
    capital_first = _one_board_result(
        state=_state(
            "B1",
            "confirming",
            phase_dwell_days=2,
            phase_transition="startup",
            game_realization={"status": "pending"},
        ),
        news=_news(board_evidence={
            "B1": [{
                "title": "旧闻",
                "direction": "neutral",
                "priced_in": False,
                "trading_days_since_first_seen": 4,
            }],
        }),
        feature=feature,
    )
    capital_intel = next(i for i in capital_first.intels if i.sector_code == "B1")
    ll = capital_intel.lead_lag
    assert ll["tag"] == "capital_first_confirm"
    assert ll["capital_phase"] == "confirming"
    assert ll["phase_dwell_days"] == 2
    assert ll["phase_transition"] == "startup"
    assert ll["game_realization_status"] == "pending"
    assert ll["node2_phase_age"] == 4
    assert ll["node2_phase_dwell"] == 5
    assert "时序:capital_first_confirm" in capital_intel.reasoning

    transition_only = _one_board_result(
        state=_state("B1", "confirming", phase_transition="reacceleration"),
        news=_news(),
    )
    transition_intel = next(
        i for i in transition_only.intels if i.sector_code == "B1"
    )
    assert transition_intel.lead_lag["tag"] == "capital_first_confirm"

    for landing_phase in ("fading", "climax"):
        # fading/climax 板块不会进入 active_core 小池，直接验证 _lead_lag 的
        # landing 分支（价格领先/资金确认证据缺失时应为 unclear）。
        landing_news = _news(board_evidence={
            "B1": [{
                "title": "事件落地",
                "direction": "neutral",
                "event_phase": "landing",
                "days_to_event": 0,
            }],
        })
        landing_lead_lag = v5._lead_lag(
            _sector("B1", "甲"),
            _state("B1", landing_phase),
            landing_news,
            "B1",
        )
        assert landing_lead_lag["event_phase"] == "landing"
        assert landing_lead_lag["days_to_event"] == 0
        assert landing_lead_lag["tag"] == "unclear"

    unclear = _one_board_result(
        state=_state("B1", "confirming"),
        news=_news(),
    )
    unclear_intel = next(i for i in unclear.intels if i.sector_code == "B1")
    assert unclear_intel.lead_lag["tag"] == "unclear"
    assert unclear_intel.lead_lag["phase_dwell_days"] is None
    assert "时序:unclear" in unclear_intel.reasoning


def test_lead_lag_exposed_in_verify_prompt_cards_and_evidence(monkeypatch):
    supply, features, news, holdings, capital = _basic_actionable_supply()
    capital.board_capital_state["B1"]["phase_dwell_days"] = 2
    capital.board_capital_state["B2"]["phase_transition"] = "startup"
    captured: dict = {}

    def _verify(prompt: str) -> str:
        captured["prompt"] = prompt
        return _verify_resonance(prompt)

    result = v5.build_v5_defensive(
        supply=supply,
        features=features,
        holdings=holdings,
        news=news,
        capital=capital,
        as_of=D0,
        verify_fn=_verify,
        enforce_verify=True,
    )

    prompt = captured["prompt"]
    assert '"lead_lag": "capital_first_confirm"' in prompt
    assert "时序: capital_first_confirm" in prompt
    assert "price_ahead_priced_in=价格领先/已计价" in prompt
    by_code = {intel.sector_code: intel for intel in result.intels}
    assert by_code["B1"].lead_lag["tag"] == "capital_first_confirm"
    assert by_code["B2"].lead_lag["tag"] == "capital_first_confirm"


def test_semantic_card_uses_structured_ma60_fields_and_evidence_title():
    policy = load_node6_v5_policy()
    sector = _sector(
        "B1", "甲", semantic_card="", ma60_position="中位(P52)",
        ma60_bias_pct=0.52,
    )
    card = v5._semantic_card(sector, "B1", "甲", "active_core", policy)
    assert "位置:MA60中位(P52)" in card
    assert "MA60NA" not in card

    pct_only = _sector(
        "B1", "甲", semantic_card="", ma60_position=None, ma60_bias_pct=0.82,
    )
    card_pct = v5._semantic_card(pct_only, "B1", "甲", "active_core", policy)
    assert "位置:MA60高位(P82)" in card_pct
    assert "MA60NA" not in card_pct

    index = v5._board_evidence_index(
        _news(), "B1", None, _state("B1", "confirming"), D0,
        ma60_position="中位(P52)",
    )
    assert "位置:MA60中位(P52)" in index["cap:B1"]["title"]


# ---------------------------------------------------------------------------
# 施工包 1.2：唤醒去重 / 利空前缀 / Node 7 sector_negative
# ---------------------------------------------------------------------------


def test_positive_wake_dedupes_calendar_ai_and_board_events():
    event = _calendar_event("甲", direction="positive", confidence=0.85, impact=2,
                            title="政策落地")
    event.event_id = "evt:ev:dup1"
    news = _news(
        [event],
        board_evidence={
            "B1": [{
                "event_id": "evt:dup1",
                "title": "政策 落地！",
                "direction": "positive",
                "confidence": 0.85,
                "impact": 2,
            }],
        },
        board_events={
            "B1": [{
                "event_id": "dup1",
                "title": "政策落地",
                "direction": "positive",
                "confidence": 0.85,
            }],
        },
    )
    identity = v5.IdentityIndex([{"code": "B1", "name": "甲"}])

    woke, details = v5._positive_wake(
        news, "B1", identity, load_node6_v5_policy(),
    )

    assert woke is True
    assert details == ["政策落地"]


def test_woken_reasoning_has_no_duplicate_details():
    features = [_feature("B1", "甲")]
    sectors = [_sector("B1", "甲")]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    duplicate = "政策落地"
    news = _news(
        [_calendar_event("甲", direction="positive", confidence=0.85,
                         impact=2, title=duplicate)],
        board_evidence={
            "B1": [{
                "event_id": "evt:ev:dup1",
                "title": duplicate,
                "direction": "positive",
                "confidence": 0.85,
                "impact": 2,
            }],
        },
        board_events={
            "B1": [{
                "event_id": "evt:dup1",
                "title": duplicate,
                "direction": "positive",
                "confidence": 0.85,
            }],
        },
    )

    result = v5.build_v5_defensive(
        supply=supply,
        features=features,
        capital=_capital({"B1": _state("B1", "fading")}),
        news=news,
        as_of=D0,
        enforce_verify=False,
    )

    intel = next(item for item in result.intels if item.sector_code == "B1")
    assert "woken:政策落地" in intel.reasoning
    assert "woken:政策落地; 政策落地" not in intel.reasoning


def test_negative_catalyst_outer_prefix_is_single_and_negative_alert_reaches_node7():
    supply = _supply([_stock("S1", "持仓甲", ["B1"])], [_sector("B1", "甲")])
    features = [_feature("B1", "甲")]
    capital = _capital({"B1": _state("B1", "confirming")})

    mixed = v5.build_v5_defensive(
        supply=supply,
        features=features,
        capital=capital,
        news=_news(
            [{
                "sector": "甲",
                "affected_sectors": [],
                "direction": "negative",
                "confidence": 0.90,
                "impact_level": 2,
                "title": "利空事件",
            }],
            board_evidence={
                "B1": [{
                    "direction": "negative",
                    "confidence": 0.90,
                    "title": "利空事件",
                    "alert_scope": "sector_wide",
                    "impact_scope": "sector",
                }],
            },
        ),
        as_of=D0,
        enforce_verify=False,
    )
    mixed_reason = mixed.meta["excluded"]["B1"]
    assert mixed_reason.startswith("negative_catalyst:")
    assert mixed_reason.count("negative_catalyst:") == 1
    assert "negative_catalyst:negative_catalyst:" not in mixed_reason

    pure = v5.build_v5_defensive(
        supply=supply,
        features=features,
        capital=capital,
        news=_news(negative_alerts=[{
            "alert_scope": "sector_wide",
            "impact_scope": "sector",
            "board_code": "B1",
            "board_codes": ["B1"],
            "board_name": "甲",
            "event_type": "regulatory",
            "alert_id": "pure",
            "confidence": 0.90,
        }]),
        as_of=D0,
        enforce_verify=False,
    )
    pure_reason = pure.meta["excluded"]["B1"]
    assert pure_reason == "negative_catalyst:negative_alert:regulatory:pure"

    from src.got.node7.adapter import Phase2InputAdapter

    unified = SimpleNamespace(
        node6_v5_meta=pure.meta,
        confirmed_sectors=[],
        holdings_intel=[],
    )
    sector_context = SimpleNamespace(
        defensive_supply={"sectors": {}, "stocks": {}},
        features=[],
    )
    holdings = {
        "accounts": [{
            "positions": [{
                "symbol": "600001",
                "quantity": 100,
                "board_codes": ["B1"],
            }],
        }],
    }
    theses = {"600001": {"primary_board_code": "B1"}}

    inputs = Phase2InputAdapter.from_contexts(
        unified,
        sector_context,
        D0,
        holdings=holdings,
        theses=theses,
    )

    card = inputs.holding_board_cards["600001"]["B1"]
    assert card["sector_negative"] is True
    assert card["excluded_reason"] == pure_reason


# ---------------------------------------------------------------------------
# 施工包 1.3：layer3 zscore 覆盖与报告头部真值
# ---------------------------------------------------------------------------


def test_layer3_zscore_coverage_and_report_header():
    sectors = [_sector("B1", "甲"), _sector("B2", "乙"), _sector("B3", "丙")]
    supply = _supply([], sectors)
    capital = _capital({
        "B1": _state("B1", "confirming", layer3_netflow={"zscore_20d": -1.2}),
        "B2": _state("B2", "silent", layer3_netflow={"zscore_20d": 0.4}),
        "B3": _state("B3", "silent", layer3_netflow={"flow_ratio": 0.1}),
    })

    result = v5.build_v5_defensive(
        supply=supply,
        features=[],
        capital=capital,
        news=_news(),
        as_of=D0,
        enforce_verify=False,
    )

    assert result.meta["layer3_zscore_available"] == 2
    assert result.meta["layer3_zscore_total"] == 3
    assert result.meta["layer3_zscore_coverage"] == round(2 / 3, 4)
    assert result.meta["flow_metrics_missing"] is False

    from src.got.nodes.aggregator import AggregatorNode

    text = AggregatorNode._build_reasoning(
        SimpleNamespace(regime="cautious", risk_budget=0.5),
        result,
    )
    assert "layer3_zscore=2/3" in text
    assert "flow_metrics_missing" not in text

    missing = v5.build_v5_defensive(
        supply=None,
        features=[],
        capital=None,
        news=_news(),
        as_of=D0,
        enforce_verify=False,
    )
    assert missing.meta["layer3_zscore_available"] == 0
    assert missing.meta["layer3_zscore_total"] == 0
    empty_text = AggregatorNode._build_reasoning(
        SimpleNamespace(regime="cautious", risk_budget=0.5),
        missing,
    )
    assert "layer3_zscore=0/0" in empty_text
    assert "flow_metrics_missing" not in empty_text


# ---------------------------------------------------------------------------
# 施工包 4.4：跨模态承接（已计价 / 商品防二次共振 / 日历 T-k / Step5 枚举）
# ---------------------------------------------------------------------------


def _commodity_signal(**extra):
    signal = {
        "board_code": "B1",
        "board_codes": ["B1"],
        "board_name": "甲",
        "direction": "positive",
        "confidence": 0.80,
        "impact_level": 2,
        "change_pct": 6.0,
        "window_days": 1,
        "window_changes": {"1d": 6.0},
        "root_code": "MA",
    }
    signal.update(extra)
    return signal


def test_lead_lag_consumes_precomputed_priced_in_without_market_io(monkeypatch):
    class _MarketIoForbidden:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("Node 6 纯函数不得触发行情 IO")

    monkeypatch.setattr("data_provider.base.DataFetcherManager", _MarketIoForbidden)
    monkeypatch.setattr(
        "src.got.catalyst_realization.CatalystRealizationTracker",
        _MarketIoForbidden,
    )
    news = _news()
    news.board_ledger_evidence = {
        "B1": [{
            "item_id": "b1-priced",
            "title": "已计价台账",
            "direction": "positive",
            "confidence": 0.6,
            "priced_in": True,
            "sector_excess_return_pct": 9.5,
            "trading_days_since_first_seen": 4,
        }],
    }

    result = _one_board_result(state=_state("B1", "probing"), news=news)
    intel = next(item for item in result.intels if item.sector_code == "B1")

    assert intel.lead_lag["tag"] == v5.LEAD_LAG_TAG_PRICED_IN
    assert intel.lead_lag["priced_in"] is True
    assert intel.lead_lag["sector_excess_return_pct"] == pytest.approx(9.5)
    assert intel.lead_lag["news_age_days"] == 4


def test_lead_lag_derives_priced_in_from_precomputed_fields_when_flag_missing():
    news = _news()
    news.board_ledger_evidence = {
        "B1": [{
            "item_id": "b1-derived",
            "title": "无显式标记",
            "direction": "neutral",
            "confidence": 0.6,
            "sector_excess_return_pct": 8.5,
            "trading_days_since_first_seen": 3,
        }],
    }
    result = _one_board_result(state=_state("B1", "probing"), news=news)
    intel = next(item for item in result.intels if item.sector_code == "B1")

    assert intel.lead_lag["tag"] == v5.LEAD_LAG_TAG_PRICED_IN
    assert intel.lead_lag["priced_in"] is True


def test_commodity_positive_wake_only_when_board_lags():
    features = [_feature("B1", "甲", break_signals={"price_chg_5d": 2.0})]
    supply = _supply([_stock("S1", "持仓甲", ["B1"])], [_sector("B1", "甲")])
    news = _news(commodity_signals=[_commodity_signal()])

    result = v5.build_v5_defensive(
        supply=supply,
        features=features,
        capital=_capital({"B1": _state("B1", "probing")}),
        news=news,
        as_of=D0,
        enforce_verify=False,
    )
    intel = next(item for item in result.intels if item.sector_code == "B1")
    assert "woken:" in intel.reasoning
    assert "commodity:MA" in intel.reasoning


@pytest.mark.parametrize(
    "phase, price_chg_5d",
    [
        ("probing", 8.5),
        ("climax", 2.0),
    ],
)
def test_commodity_sync_big_move_or_climax_is_priced_in_not_woken(
    phase, price_chg_5d,
):
    features = [
        _feature("B1", "甲", break_signals={"price_chg_5d": price_chg_5d}),
    ]
    supply = _supply([_stock("S1", "持仓甲", ["B1"])], [_sector("B1", "甲")])
    news = _news(commodity_signals=[_commodity_signal()])

    result = v5.build_v5_defensive(
        supply=supply,
        features=features,
        capital=_capital({"B1": _state("B1", phase)}),
        news=news,
        as_of=D0,
        enforce_verify=False,
    )
    intel = next(
        (item for item in result.intels if item.sector_code == "B1"),
        None,
    )
    if intel is not None:
        assert "woken:" not in intel.reasoning
        assert "commodity:" not in intel.reasoning
    else:
        assert result.meta["excluded"].get("B1", "").startswith("capital_")


def test_commodity_signal_matches_board_name_and_marks_priced_in():
    news = _news(
        commodity_signals=[_commodity_signal(board_code=None, board_codes=[])],
    )
    identity = v5.IdentityIndex([{"code": "B1", "name": "甲"}])
    matched = v5._commodity_signals_for(
        news,
        "B1",
        identity,
        state=_state("B1", "probing"),
        feature=_feature("B1", "甲", break_signals={"price_chg_5d": 1.5}),
    )
    assert len(matched) == 1
    assert matched[0]["priced_in"] is False

    climax = v5._commodity_signals_for(
        news,
        "B1",
        identity,
        state=_state("B1", "climax"),
        feature=_feature("B1", "甲", break_signals={"price_chg_5d": 1.5}),
    )
    assert climax[0]["priced_in"] is True


def test_commodity_negative_only_extreme_hard_excludes():
    features = [_feature("B1", "甲")]
    sectors = [_sector("B1", "甲")]

    hard = v5.build_v5_defensive(
        supply=_supply([_stock("S1", "持仓甲", ["B1"])], sectors),
        features=features,
        capital=_capital({"B1": _state("B1", "confirming")}),
        news=_news(commodity_signals=[
            _commodity_signal(direction="negative", change_pct=-9.0),
        ]),
        as_of=D0,
        enforce_verify=False,
    )
    hard_reason = hard.meta["excluded"].get("B1", "")
    assert hard_reason.startswith("negative_catalyst:")
    assert "MA" in hard_reason

    soft = v5.build_v5_defensive(
        supply=_supply([_stock("S1", "持仓甲", ["B1"])], sectors),
        features=features,
        capital=_capital({"B1": _state("B1", "confirming")}),
        news=_news(commodity_signals=[
            _commodity_signal(direction="negative", change_pct=-4.5),
        ]),
        as_of=D0,
        enforce_verify=False,
    )
    assert "B1" not in soft.meta["excluded"]
    assert any(item.sector_code == "B1" for item in soft.intels)


def test_calendar_rows_t_minus_k_phase_and_timeline():
    cases = [
        ("T-2事件", date(2026, 12, 8), 2, "pre_run", "T-2"),
        ("T-1事件", date(2026, 12, 7), 1, "pre_run", "T-1"),
        ("T0事件", D0, 0, "landing", "T0"),
        ("T+1事件", date(2026, 12, 3), -1, "post_surprise", "T+1"),
    ]
    events = []
    for title, event_date, *_ in cases:
        event = _calendar_event(
            "B1", direction="positive", confidence=0.80, title=title,
        )
        event.event_date = event_date
        events.append(event)
    news = _news(events)

    rows = v5._calendar_rows_for(news, "B1", None, as_of=D0)
    by_title = {row["title"]: row for row in rows}
    for title, _event_date, days, phase, _tk in cases:
        assert by_title[title]["days_to_event"] == days
        assert by_title[title]["event_phase"] == phase

    timeline = v5._event_timeline(news, "B1", None, as_of=D0)
    for title, _event_date, _days, _phase, tk in cases:
        assert any(
            line.startswith(f"cal:positive:{tk}:") and title in line
            for line in timeline
        )
    assert len(timeline) <= 8


def test_phase_from_days_matches_t_minus_k_state_machine():
    assert v5._phase_from_days(5) == "pre_run"
    assert v5._phase_from_days(1) == "pre_run"
    assert v5._phase_from_days(0) == "landing"
    assert v5._phase_from_days(-1) == "post_surprise"
    assert v5._phase_from_days(6) == "far"
    assert v5._phase_from_days(-2) == "past"


def test_lead_lag_consumes_calendar_t_minus_k_with_as_of():
    event = _calendar_event("B1", direction="positive", confidence=0.80)
    event.event_date = date(2026, 12, 8)
    news = _news([event])
    lead_lag = v5._lead_lag(
        _sector("B1", "甲"),
        _state("B1", "probing"),
        news,
        "B1",
        None,
        D0,
    )
    assert lead_lag["days_to_event"] == 2
    assert lead_lag["event_phase"] == "pre_run"


def test_verify_cards_and_evidence_index_carry_mechanism_enums():
    news = _news(
        board_evidence={
            "B1": [{
                "event_id": "ev:m1",
                "title": "B1 机制事件",
                "direction": "positive",
                "confidence": 0.80,
                "novelty_type": "policy",
                "economic_driver": "demand",
                "driver_layer": "macro",
                "pricing_horizon": "short",
            }],
        },
        board_events={
            "B2": [{
                "event_id": "ev:m2",
                "title": "B2 机制事件",
                "direction": "positive",
                "confidence": 0.80,
                "novelty_type": "event",
                "economic_driver": "supply",
                "driver_layer": "industry",
                "pricing_horizon": "medium",
            }],
        },
    )
    states = {"B1": _state("B1", "confirming"), "B2": _state("B2", "probing")}
    intels = [
        SimpleNamespace(
            classification="actionable",
            sector_code="B1",
            sector_name="甲",
            tech_supply_card="tech",
            capital_game_card="cap",
            crowding_tag=None,
            evidence_score=0.8,
            lead_lag={"tag": "news_first_early"},
        ),
        SimpleNamespace(
            classification="actionable",
            sector_code="B2",
            sector_name="乙",
            tech_supply_card="tech",
            capital_game_card="cap",
            crowding_tag=None,
            evidence_score=0.7,
            lead_lag=None,
        ),
        SimpleNamespace(
            classification="actionable",
            sector_code="B3",
            sector_name="丙",
            tech_supply_card="tech",
            capital_game_card="cap",
            crowding_tag=None,
            evidence_score=0.6,
            lead_lag=None,
        ),
    ]
    cards = v5._verify_cards(intels, {}, states, news=news, identity=None)
    by_code = {card["board_code"]: card for card in cards}
    assert by_code["B1"]["novelty_type"] == "policy"
    assert by_code["B1"]["economic_driver"] == "demand"
    assert by_code["B1"]["driver_layer"] == "macro"
    assert by_code["B1"]["pricing_horizon"] == "short"
    assert by_code["B2"]["novelty_type"] == "event"
    assert by_code["B2"]["economic_driver"] == "supply"
    assert by_code["B2"]["driver_layer"] == "industry"
    assert by_code["B2"]["pricing_horizon"] == "medium"
    for field_name in (
        "novelty_type", "economic_driver", "driver_layer", "pricing_horizon",
    ):
        assert by_code["B3"][field_name] == "unknown"

    index = v5._board_evidence_index(news, "B1", None, states["B1"], D0)
    assert any(
        entry.get("novelty_type") == "policy"
        and entry.get("economic_driver") == "demand"
        and entry.get("driver_layer") == "macro"
        and entry.get("pricing_horizon") == "short"
        for entry in index.values()
    )


def test_evidence_package_carries_mechanism_enums_and_commodity_catalyst():
    from src.got.node6 import evidence as evidence_mod

    def _package(price_5d: float, *, mechanism_row: bool):
        entry = SimpleNamespace(
            code="B1",
            name="甲",
            detail=SimpleNamespace(
                frame_group="X",
                break_signals={"price_chg_5d": price_5d},
                indicators={},
            ),
            source="shortlist",
            shortlist_rank=1,
        )
        board_evidence = {}
        if mechanism_row:
            board_evidence["B1"] = [{
                "event_id": "ev:enum",
                "title": "机制事件",
                "direction": "neutral",
                "confidence": 0.60,
                "novelty_type": "policy",
                "economic_driver": "demand",
                "driver_layer": "macro",
                "pricing_horizon": "short",
            }]
        return evidence_mod.build_evidence_package(
            SimpleNamespace(entries=[entry]),
            None,
            _capital({"B1": _state("B1", "probing")}),
            _news(
                board_evidence=board_evidence,
                commodity_signals=[_commodity_signal()],
            ),
            None,
            None,
            as_of=D0,
        )[0]

    board = _package(2.0, mechanism_row=True)
    assert board.novelty_type == "policy"
    assert board.economic_driver == "demand"
    assert board.driver_layer == "macro"
    assert board.pricing_horizon == "short"
    assert board.terms["catalyst"] > 0.5
    assert board.match_meta["catalyst"]["commodity_signals"] == 1
    assert board.match_meta["catalyst"]["commodity_priced_in"] == 0

    lagging = _package(2.0, mechanism_row=False)
    assert lagging.novelty_type == "unknown"
    assert lagging.terms["catalyst"] > 0.5

    synced = _package(8.5, mechanism_row=False)
    assert synced.terms["catalyst"] == pytest.approx(0.5)
    assert synced.match_meta["catalyst"]["commodity_signals"] == 1
    assert synced.match_meta["catalyst"]["commodity_priced_in"] == 1


def test_lead_lag_precomputed_priced_in_is_evaluated_per_row():
    """预计算 priced_in 兜底推导必须按单行判定，防止多行间 age/excess 错配。"""
    sector = _sector("B1", "甲")
    state = _state("B1", "probing")

    # 场景 1：老催化 (age=5, excess=10.0) + 今日新消息 (age=0, excess=None) → 仍判 priced_in
    news_old_priced = _news(
        ledger_evidence={
            "B1": [
                {
                    "title": "老催化已涨",
                    "direction": "positive",
                    "trading_days_since_first_seen": 5,
                    "sector_excess_return_pct": 10.0,
                },
                {
                    "title": "今日新进展",
                    "direction": "positive",
                    "trading_days_since_first_seen": 0,
                    "sector_excess_return_pct": None,
                },
            ],
        },
    )
    res_old = v5._lead_lag(sector, state, news_old_priced, "B1", None, D0)
    assert res_old["priced_in"] is True
    assert res_old["tag"] == v5.LEAD_LAG_TAG_PRICED_IN

    # 场景 2：老催化未涨 (age=5, excess=1.0) + 新消息刚涨 (age=1, excess=9.5) → 不得跨行错配
    news_mismatched = _news(
        ledger_evidence={
            "B1": [
                {
                    "title": "老催化未兑现",
                    "direction": "positive",
                    "trading_days_since_first_seen": 5,
                    "sector_excess_return_pct": 1.0,
                },
                {
                    "title": "今日新催化",
                    "direction": "positive",
                    "trading_days_since_first_seen": 1,
                    "sector_excess_return_pct": 9.5,
                },
            ],
        },
    )
    res_mismatch = v5._lead_lag(sector, state, news_mismatched, "B1", None, D0)
    assert res_mismatch["priced_in"] is not True
    assert res_mismatch["tag"] != v5.LEAD_LAG_TAG_PRICED_IN


def test_catalyst_freshness_tier_and_actionable_top8_cap():
    """Node 6 催化新鲜度分层（Tier-A > Tier-B > Tier-C）+ Top 8 截断与预截断留痕。"""
    assert v5._catalyst_freshness_tier(["push:positive:重磅政策"]) == 0
    assert v5._catalyst_freshness_tier(["ferment:positive:发酵"]) == 0
    assert v5._catalyst_freshness_tier(["cal:positive:大会"]) == 0
    assert v5._catalyst_freshness_tier(["ledger:positive:台账"]) == 1
    assert v5._catalyst_freshness_tier(["push:neutral:中性"]) == 1
    assert v5._catalyst_freshness_tier([]) == 2

    # 构造 10 个 confirming 板块：2 个 Tier-A（高代码）、3 个 Tier-B、5 个 Tier-C（低代码）
    codes = [f"8809{i:02d}" for i in range(10)]
    features = [_feature(code, f"板块{i}") for i, code in enumerate(codes)]
    sectors = [_sector(code, f"板块{i}") for i, code in enumerate(codes)]
    supply = _supply([], sectors)
    states = {code: _state(code, "confirming") for code in codes}
    board_evidence = {
        # Tier-A: 代码靠后的 880908 / 880909
        "880908": [{"title": "新政策催化A", "direction": "positive", "confidence": 0.9}],
        "880909": [{"title": "新政策催化B", "direction": "positive", "confidence": 0.85}],
    }
    ledger_evidence = {
        # Tier-B: 880905 / 880906 / 880907
        "880905": [{"title": "台账催化1", "direction": "positive", "confidence": 0.8}],
        "880906": [{"title": "台账催化2", "direction": "positive", "confidence": 0.8}],
        "880907": [{"title": "台账催化3", "direction": "positive", "confidence": 0.8}],
    }

    res = v5.build_v5_defensive(
        supply=supply,
        features=features,
        capital=_capital(states),
        news=_news(board_events=board_evidence, ledger_evidence=ledger_evidence),
        as_of=D0,
        enforce_verify=False,
    )

    actionable = [i for i in res.intels if i.classification == "actionable"]
    trimmed = [
        i for i in res.intels
        if i.classification == "watch" and "actionable_cap_trimmed" in (i.reasoning or "")
    ]
    assert len(actionable) == 8
    assert len(trimmed) == 2
    assert [i.selection_rank for i in actionable] == list(range(1, 9))
    assert all(i.selection_rank is None for i in trimmed)

    # Tier-A（880908, 880909）必须排在前 2，Tier-B（880905..880907）紧随其后
    top_codes = [i.sector_code for i in actionable]
    assert set(top_codes[:2]) == {"880908", "880909"}
    assert set(top_codes[2:5]) == {"880905", "880906", "880907"}
    # 截断后剩余 2 个应来自 Tier-C
    assert {i.sector_code for i in trimmed}.issubset({"880900", "880901", "880902", "880903", "880904"})

    assert res.meta["actionable_cap"] == 8
    assert res.meta["actionable_cap_trimmed"] == 2
    assert len(res.meta["actionable_pre_cap_codes"]) == 10
    assert res.meta["actionable_pre_cap_codes"][:8] == top_codes
    assert res.meta["counts"]["actionable"] == 8
    assert res.meta["counts"]["watch"] >= 2
