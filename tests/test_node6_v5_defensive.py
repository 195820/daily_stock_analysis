# -*- coding: utf-8 -*-
"""Node 6 v5-defensive 唯一核心：小池 / 双态 / 持仓旁路 / Fail-Closed / 去配额。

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
from src.got.node6 import v5_defensive as v5
from src.got.node6.evidence import BoardEvidence
from src.got.node6.policy import (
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
# 工具：固定证据分 / 合法 resonance 核验
# ---------------------------------------------------------------------------


def _patch_evidence(monkeypatch, scores: dict[str, float]) -> None:
    """固定 evidence_score，隔离选择逻辑与证据原语。"""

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
    snapshot = policy.snapshot()
    json.dumps(snapshot, ensure_ascii=False)
    assert snapshot["policy_version"] == POLICY_VERSION_V5_DEFENSIVE
    assert not hasattr(policy_mod, "Node6V3Policy")
    assert not hasattr(policy_mod, "resolve_veto_set")
    assert not hasattr(policy_mod, "node6_shadow_enabled")


# ---------------------------------------------------------------------------
# Node 3 双态：engine_off vs silent_all
# ---------------------------------------------------------------------------


def test_engine_off_and_silent_all_are_distinguishable_and_keep_pool(monkeypatch):
    features = [_feature("B1", "甲"), _feature("B2", "乙")]
    sectors = [_sector("B1", "甲"), _sector("B2", "乙")]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.60, "B2": 0.60})

    off = v5.build_v5_defensive(
        supply=supply, features=features, as_of=D0, enforce_verify=False,
    )
    assert off.meta["capital_state_mode"] == "engine_off"
    assert off.meta["aperture_size"] == 2
    assert off.meta["counts"]["actionable"] == 2
    assert off.meta["excluded"] == {}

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
    assert silent.meta["counts"]["actionable"] == 2
    assert silent.meta["excluded"] == {}


def test_non_314_supply_rows_are_outside_left_table(monkeypatch):
    features = [_feature("B1", "甲")]
    sectors = [_sector("B1", "甲"), _sector("X9", "风格板", tier="active_core")]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.60, "X9": 0.90})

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


def test_active_core_phases(monkeypatch):
    codes = [f"B{idx}" for idx in range(1, 7)]
    names = ["试探", "确认", "静默", "衰竭", "高潮", "缺失"]
    features = [_feature(code, name) for code, name in zip(codes, names)]
    sectors = [_sector(code, name) for code, name in zip(codes, names)]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {code: 0.60 for code in codes})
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
    assert by_code["B1"].classification == "actionable"
    assert by_code["B2"].classification == "actionable"


# ---------------------------------------------------------------------------
# dormant：confirming / 正向催化 / 发酵簇 解冻
# ---------------------------------------------------------------------------


def test_dormant_wake_paths(monkeypatch):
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
    _patch_evidence(monkeypatch, {code: 0.60 for code in ("B1", "B2", "B3", "B4", "B5")})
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


# ---------------------------------------------------------------------------
# 持仓旁路：穿透 veto_shell，watch 告警照常产出
# ---------------------------------------------------------------------------


def test_holdings_veto_shell_watch_alert(monkeypatch):
    sectors = [_sector("B9", "壳板块", tier="veto_shell")]
    stocks = [_stock("S1", "持仓甲", ["B9"], veto_red=True, veto_score=0.91)]
    supply = _supply(stocks, sectors)
    _patch_evidence(monkeypatch, {"B9": 0.90})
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


def test_holdings_reduce_on_capital_fading_and_alert_on_news(monkeypatch):
    sectors = [_sector("B1", "甲")]
    supply = _supply([_stock("S1", "持仓甲", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.60})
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


def _basic_actionable_supply(monkeypatch):
    features = [_feature("B1", "甲"), _feature("B2", "乙")]
    sectors = [_sector("B1", "甲"), _sector("B2", "乙")]
    stocks = [_stock("S1", "持仓甲", ["B1"], veto_red=True)]
    supply = _supply(stocks, sectors)
    _patch_evidence(monkeypatch, {"B1": 0.80, "B2": 0.80})
    news = _news(ledger_codes=["B1", "B2"])
    holdings = [{"symbol": "S1", "name": "持仓甲", "board_codes": ["B1"]}]
    return supply, features, news, holdings


def test_verify_exception_is_fail_closed_but_watch_alerts_remain(monkeypatch):
    supply, features, news, holdings = _basic_actionable_supply(monkeypatch)

    def _boom(prompt: str) -> str:
        raise RuntimeError("llm timeout")

    result = v5.build_v5_defensive(
        supply=supply, features=features, holdings=holdings, news=news,
        as_of=D0, verify_fn=_boom, enforce_verify=True,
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
    supply, features, news, holdings = _basic_actionable_supply(monkeypatch)

    result = v5.build_v5_defensive(
        supply=supply, features=features, holdings=holdings, news=news,
        as_of=D0, verify_fn=None, enforce_verify=True,
    )

    assert result.meta["verify"]["status"] == "failed"
    assert result.meta["counts"]["actionable"] == 0


def test_omitted_verdict_is_not_actionable(monkeypatch):
    supply, features, news, holdings = _basic_actionable_supply(monkeypatch)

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
        as_of=D0, verify_fn=_partial, enforce_verify=True,
    )

    by_code = {intel.sector_code: intel for intel in result.intels}
    assert by_code["B1"].classification == "actionable"
    assert by_code["B2"].classification == "caution"
    assert by_code["B2"].verify_label is None
    assert result.meta["counts"]["actionable"] == 1


def test_pool_ledger_pull_feeds_evidence_closure(monkeypatch):
    supply, features, news, holdings = _basic_actionable_supply(monkeypatch)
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
        as_of=D0, verify_fn=_verify_resonance, enforce_verify=True,
        pull_ledger=True,
    )

    assert calls["boards"] == ["B1", "B2"]
    assert result.meta["ledger_pull"]["status"] == "ok"
    by_code = {intel.sector_code: intel for intel in result.intels}
    assert by_code["B1"].classification == "actionable"
    assert "台账" in by_code["B1"].reasoning


def test_resonance_is_actionable_and_cards_are_filled(monkeypatch):
    supply, features, news, holdings = _basic_actionable_supply(monkeypatch)

    result = v5.build_v5_defensive(
        supply=supply, features=features, holdings=holdings, news=news,
        as_of=D0, verify_fn=_verify_resonance, enforce_verify=True,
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


def test_family_cap_two(monkeypatch):
    codes = ["B1", "B2", "B3", "B4"]
    features = [_feature(code, f"甲{code}", family="家族甲") for code in codes]
    sectors = [_sector(code, f"甲{code}") for code in codes]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.90, "B2": 0.80, "B3": 0.70, "B4": 0.60})

    result = v5.build_v5_defensive(
        supply=supply, features=features, as_of=D0, enforce_verify=False,
    )

    actionable = [intel.sector_code for intel in result.intels
                  if intel.classification == "actionable"]
    assert actionable == ["B1", "B2"]
    assert result.meta["family_cap"] == 2
    assert result.meta["family_cap_trimmed"] == 2


def test_leader_spillover_threshold(monkeypatch):
    features = [_feature("B1", "甲")]
    sectors = [_sector("B1", "甲")]
    supply = _supply([_stock("S1", "持仓", ["B1"])], sectors)
    _patch_evidence(monkeypatch, {"B1": 0.60})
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
