# -*- coding: utf-8 -*-
"""Node 6 语义核验：max_tokens 截断与真实空响应的区分 + reasoning.md 失败标签。"""
from __future__ import annotations

import asyncio
from datetime import date
from types import SimpleNamespace

import pytest

import src.got.archive as archive
import src.got.nodes.aggregator as agg
from src.got.node6 import v5_defensive as v5
from src.got.node6.v5_defensive import V5Result

D0 = date(2026, 12, 4)


def _runtime_with_step(step):
    class _Runtime:
        def __init__(self):
            self.calls = []

        async def call_text(self, **kwargs):
            self.calls.append(kwargs)
            return step

    return _Runtime()


def _step(
    *,
    status: str = "failed",
    finish_reason=None,
    error: str = "",
    output: str = "",
):
    return SimpleNamespace(
        status=status,
        finish_reason=finish_reason,
        error=error,
        output=output,
    )


def _truncated_step():
    return _step(
        finish_reason="length",
        error="finish_reason=length (truncated; no retry)",
    )


def _empty_step():
    return _step(finish_reason="stop", error="empty response")


def test_call_llm_async_propagates_truncation_only_when_requested(monkeypatch):
    node = agg.AggregatorNode(use_mock=False)
    runtime = _runtime_with_step(_truncated_step())
    monkeypatch.setattr(node, "_ensure_runtime", lambda: runtime)

    with pytest.raises(RuntimeError, match="finish_reason=length"):
        asyncio.run(node._call_llm_async(
            "p", temperature=0.0, max_tokens=4096, call_type="node6.v5_semantic_verify",
            raise_on_truncation=True,
        ))

    # 旧调用方（默认关闭）仍返回空串，不抛异常。
    assert asyncio.run(node._call_llm_async(
        "p", temperature=0.0, max_tokens=512, call_type="got_cp13_l2_generate",
    )) == ""


def test_call_llm_async_empty_response_stays_empty(monkeypatch):
    node = agg.AggregatorNode(use_mock=False)
    runtime = _runtime_with_step(_empty_step())
    monkeypatch.setattr(node, "_ensure_runtime", lambda: runtime)

    assert asyncio.run(node._call_llm_async(
        "p", temperature=0.0, max_tokens=4096, call_type="node6.v5_semantic_verify",
        raise_on_truncation=True,
    )) == ""


def test_build_v5_result_verify_uses_4096_and_raise_on_truncation(monkeypatch):
    captured: dict = {}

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
    monkeypatch.setattr(agg, "write_defensive_artifact", lambda *a, **k: None)
    monkeypatch.setattr(agg, "load_previous_board_memory", lambda as_of: None)

    node = agg.AggregatorNode(use_mock=False)
    node._replay_mode = False
    called: dict = {}

    async def _fake_call(prompt, **kwargs):
        called.update(kwargs)
        return ""

    node._call_llm_async = _fake_call
    node._build_v5_result(
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(position_limit=0.6),
        SimpleNamespace(regime="bull", risk_budget=0.6),
        holdings=[],
        as_of=D0,
    )

    asyncio.run(captured["verify_fn"]("prompt"))
    assert called["max_tokens"] == 4096
    assert called["raise_on_truncation"] is True


# ---------------------------------------------------------------------------
# 合成供数：让 Node 6 走到语义核验
# ---------------------------------------------------------------------------

def _feature(code: str, name: str) -> SimpleNamespace:
    return SimpleNamespace(
        code=code,
        name=name,
        lane_hint="mainline",
        frame_group=None,
        strength_score=50.0,
        lifecycle=None,
        indicators={},
        overheat_severity=0.0,
        momentum_state=None,
        rs_mom_decay_2d=None,
    )


def _stock(code: str, name: str, board_codes: list[str], *, veto_red: bool = False) -> dict:
    return {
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
        "veto_score": 0.5,
        "veto_red": veto_red,
        "hard_filter_reasons": [],
        "is_healthy_tradeable": not veto_red,
        "float_mv": 1e9,
    }


def _sector(code: str, name: str) -> dict:
    return {
        "code": code,
        "name": name,
        "type": "concept",
        "n_members": 6,
        "valid_close_count": 6,
        "healthy_tradeable_count": 5,
        "tier": "active_core",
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
            f"状态:active_core | 位置:MA60NA | 健康股:5/6 | "
            "派发占比:0%(安全) | 资金:2日连流(Z=+0.0)"
        ),
        "hard_reasons": [],
        "semantic_reasons": [],
    }


def _supply(stocks: list[dict], sectors: list[dict]) -> SimpleNamespace:
    return SimpleNamespace(
        as_of=D0.isoformat(),
        stocks={s["code"]: s for s in stocks},
        sectors={s["code"]: s for s in sectors},
        macro={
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
            "ice_point": False,
            "allow_zero_actionable": True,
            "notes": [],
        },
        meta={},
    )


def _news() -> SimpleNamespace:
    return SimpleNamespace(
        catalyst_calendar=SimpleNamespace(events=[]),
        board_news_evidence={},
        board_events={},
        negative_alerts=[],
        fermenting_clusters=[],
        board_ledger_evidence={
            "B1": [{"item_id": "B1-id", "title": "B1 台账", "direction": "positive", "confidence": 0.6}],
            "B2": [{"item_id": "B2-id", "title": "B2 台账", "direction": "positive", "confidence": 0.6}],
        },
    )


def _state(code: str) -> dict:
    return {
        "board_code": code,
        "board_name": "",
        "capital_phase": "confirming",
        "layer1_flow": {"amt_share_pct_60d": 0.5, "pv_confirm_tag": "confirm"},
        "layer2_game": {},
        "layer3_netflow": {"flow_ratio": 0.01, "divergence_tag": "neutral"},
        "semantic_card": "",
    }


def _verify_result_for(verify_fn):
    features = [_feature("B1", "甲"), _feature("B2", "乙")]
    sectors = [_sector("B1", "甲"), _sector("B2", "乙")]
    supply = _supply([_stock("S1", "持仓甲", ["B1"], veto_red=True)], sectors)
    capital = SimpleNamespace(
        board_capital_state={"B1": _state("B1"), "B2": _state("B2")},
        holdings_capital_alerts=[],
        migration_summary=None,
        evidence=SimpleNamespace(sector_flow=None),
    )
    return v5.build_v5_defensive(
        supply=supply,
        features=features,
        holdings=[{"symbol": "S1", "name": "持仓甲", "board_codes": ["B1"]}],
        news=_news(),
        capital=capital,
        as_of=D0,
        verify_fn=verify_fn,
        enforce_verify=True,
    )


def test_verify_truncation_reason_differs_from_empty_response(monkeypatch):
    node = agg.AggregatorNode(use_mock=False)

    async def _verify_truncated(prompt: str) -> str:
        return await node._call_llm_async(
            prompt, temperature=0.0, max_tokens=4096, max_retries=1,
            call_type="node6.v5_semantic_verify", timeout=90.0,
            raise_on_truncation=True,
        )

    monkeypatch.setattr(
        node, "_ensure_runtime", lambda: _runtime_with_step(_truncated_step()),
    )
    truncated = _verify_result_for(_verify_truncated)
    assert truncated.meta["verify"]["status"] == "failed"
    assert "finish_reason=length" in truncated.meta["verify"]["reason"]

    async def _verify_empty(prompt: str) -> str:
        return await node._call_llm_async(
            prompt, temperature=0.0, max_tokens=4096, max_retries=1,
            call_type="node6.v5_semantic_verify", timeout=90.0,
            raise_on_truncation=True,
        )

    monkeypatch.setattr(
        node, "_ensure_runtime", lambda: _runtime_with_step(_empty_step()),
    )
    empty = _verify_result_for(_verify_empty)
    assert empty.meta["verify"]["status"] == "failed"
    assert empty.meta["verify"]["reason"] == "empty_response"


# ---------------------------------------------------------------------------
# reasoning.md 失败标签
# ---------------------------------------------------------------------------

def _row_intel(name: str, classification: str, verify_label=None):
    return SimpleNamespace(
        sector_name=name,
        classification=classification,
        composite_score=80.0,
        capital_check="aligned",
        news_check="catalyzed",
        sentiment_check="high",
        confidence=0.8,
        verify_label=verify_label,
        sector_role="mainline",
        mainline_tier="T1",
    )


def _reasoning_contexts(verify_meta: dict, intels: list) -> dict:
    unified = SimpleNamespace(
        market_regime=None,
        confirmed_sectors=intels,
        node6_v5_meta=verify_meta,
        final_position_limit=0.5,
    )
    empty = SimpleNamespace(reasoning="")
    return {
        "unified": unified,
        "sector": empty,
        "news": empty,
        "sentiment": empty,
        "market": empty,
        "capital": empty,
    }


def test_reasoning_md_marks_failed_verify_rows(tmp_path):
    out = tmp_path / "reasoning.md"
    archive._write_reasoning_md(
        out,
        _reasoning_contexts(
            {"verify": {"status": "failed", "reason": "finish_reason=length"}},
            [
                _row_intel("甲", "actionable"),
                _row_intel("乙", "caution"),
                _row_intel("丙", "caution", verify_label="weak_confirm"),
            ],
        ),
        D0,
    )
    text = out.read_text(encoding="utf-8")
    actionable_rows = [line for line in text.splitlines() if line.startswith("| ✅确认")]
    caution_rows = [line for line in text.splitlines() if line.startswith("| ⚠️谨慎")]
    assert len(actionable_rows) == 1
    assert actionable_rows[0].rstrip().endswith("| LLM核验失败(Fail-Closed) |")
    assert len(caution_rows) == 2
    assert caution_rows[0].rstrip().endswith("| LLM核验失败(Fail-Closed) |")
    assert caution_rows[1].rstrip().endswith("| weak_confirm |")


def test_reasoning_md_keeps_dash_when_verify_not_failed(tmp_path):
    out = tmp_path / "reasoning.md"
    archive._write_reasoning_md(
        out,
        _reasoning_contexts(
            {"verify": {"status": "ok"}},
            [_row_intel("甲", "actionable")],
        ),
        D0,
    )
    text = out.read_text(encoding="utf-8")
    rows = [line for line in text.splitlines() if line.startswith("| ✅确认")]
    assert len(rows) == 1
    assert rows[0].rstrip().endswith("| — |")
