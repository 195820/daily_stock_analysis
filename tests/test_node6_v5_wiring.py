# -*- coding: utf-8 -*-
"""Aggregator → v5-defensive 接线契约。

锁住：sector_tiers 透传、回放不核验/不落盘、生产 fail-closed 核验并写
`node6_v5_defensive.json`、调用签名不再出现 glue。
"""

from __future__ import annotations

import asyncio
import json
from datetime import date
from types import SimpleNamespace

import src.got.nodes.aggregator as agg
from src.got.node6.v5_defensive import V5Result
from src.got.schemas import MarketRegime

D0 = date(2026, 12, 4)


def _inputs():
    sector = SimpleNamespace(
        defensive_supply={"stocks": {}},
        features=[SimpleNamespace(code="880001", name="板块甲")],
        sector_tiers={"880001": "active_core"},
        ths_hot_sectors={"板块甲": 12.5},
    )
    capital = SimpleNamespace(status="normal")
    news = SimpleNamespace(status="normal", macro_events=[])
    sentiment = SimpleNamespace(status="normal")
    market = SimpleNamespace(position_limit=0.6)
    regime = MarketRegime(regime="bull", risk_budget=0.6)
    holdings = [SimpleNamespace(symbol="000001", name="持仓股")]
    return sector, capital, news, sentiment, market, regime, holdings


def _install_fake(monkeypatch, captured: dict) -> None:
    def _fake_build(**kwargs):
        captured.update(kwargs)
        return V5Result(
            intels=[],
            watch_alerts=[],
            meta={
                "status": "ok",
                "counts": {"actionable": 0, "caution": 0, "watch": 0, "exclude": 0},
                "verify": {"status": "skipped_no_actionable", "llm_status": "skipped"},
                "capital_state_mode": "confirming",
            },
            position_limit=0.6,
        )

    monkeypatch.setattr(agg, "build_v5_defensive", _fake_build)


def test_build_v5_result_replay_skips_verify_and_artifact(monkeypatch):
    captured: dict = {}
    _install_fake(monkeypatch, captured)
    sector, capital, news, sentiment, market, regime, holdings = _inputs()
    node = agg.AggregatorNode(use_mock=False)
    node._replay_mode = True

    node._build_v5_result(
        sector, capital, news, sentiment, market, regime,
        holdings=holdings, as_of=D0,
    )

    assert captured["sector_tiers"] == {"880001": "active_core"}
    assert captured["ths_hot_sectors"] == {"板块甲": 12.5}
    assert captured["enforce_verify"] is False
    assert captured["verify_fn"] is None
    assert captured["pull_ledger"] is False
    assert "glue" not in captured


def test_build_v5_result_live_enables_verify_and_writes_artifact(monkeypatch, tmp_path):
    captured: dict = {}
    _install_fake(monkeypatch, captured)
    monkeypatch.chdir(tmp_path)
    sector, capital, news, sentiment, market, regime, holdings = _inputs()
    node = agg.AggregatorNode(use_mock=False)
    node._replay_mode = False

    node._build_v5_result(
        sector, capital, news, sentiment, market, regime,
        holdings=holdings, as_of=D0,
    )

    assert captured["sector_tiers"] == {"880001": "active_core"}
    assert captured["enforce_verify"] is True
    assert captured["pull_ledger"] is True
    verify_fn = captured["verify_fn"]
    assert callable(verify_fn) and asyncio.iscoroutinefunction(verify_fn)
    assert "glue" not in captured

    artifact = tmp_path / "data" / "got_daily" / "20261204" / "node6_v5_defensive.json"
    assert artifact.exists()
    payload = json.loads(artifact.read_text(encoding="utf-8"))
    assert payload["position_limit"] == 0.6
    assert payload["meta"]["status"] == "ok"
    assert not (artifact.parent / "shadow_node6_v5_defensive.json").exists()
