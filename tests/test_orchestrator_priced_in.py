# -*- coding: utf-8 -*-
"""施工包 4.4：Orchestrator Phase 1 供数前置层注入已计价 provider。

覆盖：
- Step 2.15 在 Node 6 前首次构建共享 ``CatalystRealizationTracker``，并把
  ``compute_sector_interval_return`` 作为 ``return_provider`` 注入
  ``pull_for_capital_anomalies``；
- 注入 provider 后台账证据行预计算 ``sector_excess_return_pct`` /
  ``priced_in``（``trading_days >= 3 and excess >= 8.0``）；
- 追踪器初始化失败 fail-open：不阻断、仅 warning，价格字段保持 None。
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from src.got.orchestrator import _run_node4_priced_in_pull

D0 = date(2026, 12, 8)


def _news_ctx() -> SimpleNamespace:
    return SimpleNamespace(
        board_ledger_evidence={},
        node4_v2_meta={},
    )


def _capital_ctx(board_code: str = "880387", phase: str = "probing"):
    return SimpleNamespace(
        board_capital_state={
            board_code: SimpleNamespace(
                board_code=board_code,
                capital_phase=phase,
            ),
        },
        holdings_capital_alerts=[],
    )


class _FakeTracker:
    def __init__(self):
        self.calls = []

    def compute_sector_interval_return(self, board_code, start_date, end_date):
        self.calls.append((board_code, start_date, end_date))
        return {
            "sector_return_pct": 12.5,
            "benchmark_return_pct": 2.5,
            "excess_return_pct": 10.0,
            "start_date": str(start_date),
            "end_date": str(end_date),
        }


def test_step_2_15_injects_shared_tracker_provider_into_pull():
    news = _news_ctx()
    capital = _capital_ctx()
    tracker = _FakeTracker()
    captured = {}

    def _fake_pull(news_ctx, capital_ctx, as_of, **kwargs):
        captured["args"] = (news_ctx, capital_ctx, as_of)
        captured["kwargs"] = kwargs
        summary = {"boards": 1, "evidence_rows": 1, "status": "ok"}
        news_ctx.node4_v2_meta["pull"] = summary
        return summary

    with patch(
        "src.got.catalyst_realization.CatalystRealizationTracker",
        return_value=tracker,
    ) as tracker_cls, patch(
        "src.got.node4.pull.pull_for_capital_anomalies",
        side_effect=_fake_pull,
    ):
        summary = _run_node4_priced_in_pull(
            news, capital, D0, max_boards=40,
        )

    tracker_cls.assert_called_once_with()
    assert summary == {"boards": 1, "evidence_rows": 1, "status": "ok"}
    assert captured["args"] == (news, capital, D0)
    assert captured["kwargs"]["max_boards"] == 40
    provider = captured["kwargs"]["return_provider"]
    assert getattr(provider, "__self__", None) is tracker
    assert getattr(provider, "__name__", "") == "compute_sector_interval_return"


def test_injected_provider_precomputes_priced_in_before_node6():
    news = _news_ctx()
    capital = _capital_ctx()
    tracker = _FakeTracker()
    payload = {
        "880387": {
            "items": [
                {
                    "item_id": "evt:ev:priced",
                    "title": "板块利好发酵",
                    "direction": "positive",
                    "first_seen": "2026-12-03",
                },
            ],
        },
    }

    with patch(
        "src.got.catalyst_realization.CatalystRealizationTracker",
        return_value=tracker,
    ), patch(
        "src.got.node4.ledger.pull_ledger_for_boards",
        return_value=payload,
    ):
        summary = _run_node4_priced_in_pull(
            news, capital, D0, max_boards=40,
        )

    assert tracker.calls == [("880387", date(2026, 12, 3), D0)]
    assert summary["evidence_rows"] == 1
    assert news.node4_v2_meta["pull"] == summary
    row = news.board_ledger_evidence["880387"][0]
    assert row["first_seen_date"] == "2026-12-03"
    assert row["trading_days_since_first_seen"] == 3
    assert row["sector_return_pct"] == 12.5
    assert row["benchmark_return_pct"] == 2.5
    assert row["sector_excess_return_pct"] == 10.0
    assert row["priced_in"] is True


def test_tracker_init_failure_fail_open_keeps_pull_rows_without_pricing():
    news = _news_ctx()
    capital = _capital_ctx()
    payload = {
        "880387": {
            "items": [
                {
                    "item_id": "evt:ev:aged",
                    "title": "无行情预约",
                    "first_seen": "2026-12-03",
                },
            ],
        },
    }

    with patch(
        "src.got.catalyst_realization.CatalystRealizationTracker",
        side_effect=RuntimeError("db down"),
    ), patch(
        "src.got.node4.ledger.pull_ledger_for_boards",
        return_value=payload,
    ):
        summary = _run_node4_priced_in_pull(
            news, capital, D0, max_boards=40,
        )

    assert summary["evidence_rows"] == 1
    row = news.board_ledger_evidence["880387"][0]
    assert row["first_seen_date"] == "2026-12-03"
    assert row["trading_days_since_first_seen"] == 3
    assert row["sector_excess_return_pct"] is None
    assert row["priced_in"] is None
