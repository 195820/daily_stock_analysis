# -*- coding: utf-8 -*-
"""Node 4 v2.0 接线测试：资金异动台账回拉 / 编排器持仓透传 / Node 5 热榜迁移 /
Node 6 v5 消费负向告警与板块事件。

全部离线：DB / 网络 / LLM 均以桩替代。
"""

from __future__ import annotations

import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.got.catalyst_config import GOT_NODE4_PULL_LOOKBACK_DAYS
from src.got.node4.pull import (
    _evidence_row,
    detect_capital_anomaly_boards,
    pull_for_boards,
    pull_for_capital_anomalies,
)
from src.got.node6.policy import Node6V5Policy
from src.got.node6.v5_defensive import (
    _build_watch_alerts,
    _negative_reasons,
    _positive_wake,
    _soft_negative_alerts,
)
from src.got.news_retrieval import normalize_title
from src.got.nodes.sentiment_analysis import SentimentAnalysisNode
from src.got.orchestrator import GOTOrchestrator, _run_node4_priced_in_pull

D0 = date(2026, 12, 8)


def _state(code: str, phase: str) -> SimpleNamespace:
    return SimpleNamespace(board_code=code, board_name=f"板块{code}", capital_phase=phase)


def _capital_ctx(**kwargs) -> SimpleNamespace:
    defaults = {"board_capital_state": {}, "holdings_capital_alerts": []}
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def _news_ctx(**kwargs) -> SimpleNamespace:
    defaults = {
        "board_ledger_evidence": {},
        "board_news_evidence": {},
        "node4_v2_meta": {},
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


class _FakeIdentity:
    """最小 IdentityIndex 桩：名称 → code。"""

    def __init__(self, mapping: dict[str, str]):
        self._mapping = mapping

    def match(self, name: str):
        code = self._mapping.get(str(name))
        return SimpleNamespace(code=code) if code else None


# =============================================================================
# pull.py
# =============================================================================


class TestPullAnomalyDetection:
    def test_phases_and_holdings_alerts_ordered_and_capped(self):
        ctx = _capital_ctx(
            board_capital_state={
                "881001": _state("881001", "probing"),
                "881002": _state("881002", "climax"),
                "881003": _state("881003", "silent"),
                "881004": _state("881004", "fading"),
                "881005": _state("881005", "confirming"),
            },
            holdings_capital_alerts=[{"board_code": "881006"}],
        )
        boards = detect_capital_anomaly_boards(ctx)
        assert boards == ["881002", "881005", "881001", "881006"]
        assert detect_capital_anomaly_boards(ctx, max_boards=2) == ["881002", "881005"]

    def test_holdings_alert_keeps_phase_score_when_present(self):
        ctx = _capital_ctx(
            board_capital_state={"881001": _state("881001", "probing")},
            holdings_capital_alerts=[{"board_code": "881001"}],
        )
        # 同一板块不重复，且沿用 probing（1）而非额外加权
        assert detect_capital_anomaly_boards(ctx) == ["881001"]

    def test_no_anomaly_returns_empty(self):
        ctx = _capital_ctx(
            board_capital_state={"881001": _state("881001", "silent")},
        )
        assert detect_capital_anomaly_boards(ctx) == []

    def test_distributing_divergence_is_anomaly(self):
        ctx = _capital_ctx(
            board_capital_state={
                "881001": SimpleNamespace(
                    board_code="881001",
                    capital_phase="silent",
                    layer3_netflow={"divergence_tag": "distributing"},
                ),
                "881002": SimpleNamespace(
                    board_code="881002",
                    capital_phase="climax",
                    layer3_netflow={"divergence_tag": "distributing"},
                ),
                "881003": SimpleNamespace(
                    board_code="881003",
                    capital_phase="silent",
                    layer3_netflow={"divergence_tag": "accumulating"},
                ),
            },
        )
        # climax 保持 3 分排前；派发背离按 1 分参与排序；吸筹背离不算异动。
        assert detect_capital_anomaly_boards(ctx) == ["881002", "881001"]
        assert detect_capital_anomaly_boards(ctx, max_boards=1) == ["881002"]


class TestPullEvidence:
    def test_evidence_rows_mapping_and_isolation(self):
        news = _news_ctx(
            board_ledger_evidence={"999999": [{"title": "旧证据"}]},
            board_news_evidence={"888888": [{"title": "新闻证据"}]},
        )
        ctx = _capital_ctx(board_capital_state={"881002": _state("881002", "climax")})
        ledger_payload = {
            "881002": {
                "items": [
                    {
                        "item_id": "item-1",
                        "title": "标题",
                        "summary": "摘要",
                        "direction": "positive",
                        "confidence": 0.9,
                        "event_kind": "bucket_event",
                        "mention_count": 3,
                    }
                ]
            }
        }
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value=ledger_payload,
        ) as pull:
            summary = pull_for_capital_anomalies(news, ctx, D0)

        assert summary == {
            "boards": 1,
            "evidence_rows": 1,
            "status": "ok",
            "ledger_empty": False,
            "deduped": 0,
            "macro_digest_filtered": 0,
        }
        pull.assert_called_once_with(
            ["881002"], D0, lookback_days=GOT_NODE4_PULL_LOOKBACK_DAYS,
        )
        rows = news.board_ledger_evidence["881002"]
        assert len(rows) == 1
        row = rows[0]
        assert row["cluster_id"] == "item-1"
        assert row["evidence_id"] == "ledger:item-1"
        assert row["source"] == "ledger_pull"
        assert row["title"] == "标题"
        assert row["direction"] == "positive"
        assert row["impact"] == 3  # confidence 0.9 → impact 3（pipeline 同口径）
        assert row["confidence"] == 0.6  # 封顶
        assert row["relevance"] == "ledger_pull"
        assert row["match_method"] == "board_ledger"
        assert row["match_confidence"] == 0.9
        assert row["reviewed"] is False
        assert row["summary"] == "摘要"
        assert row["event_kind"] == "bucket_event"
        assert row["mention_count"] == 3
        # 只写 board_ledger_evidence，绝不污染 board_news_evidence
        assert news.board_news_evidence == {"888888": [{"title": "新闻证据"}]}
        assert news.node4_v2_meta["pull"] == summary

    def test_no_boards_empty_and_no_ledger_call(self):
        news = _news_ctx()
        ctx = _capital_ctx(board_capital_state={"881001": _state("881001", "silent")})
        with patch("src.got.node4.ledger.pull_ledger_for_boards") as pull:
            summary = pull_for_capital_anomalies(news, ctx, D0)
        assert summary == {
            "boards": 0,
            "evidence_rows": 0,
            "status": "empty",
            "ledger_empty": False,
            "deduped": 0,
            "macro_digest_filtered": 0,
        }
        assert news.board_ledger_evidence == {}
        assert news.node4_v2_meta["pull"]["status"] == "empty"
        pull.assert_not_called()

    def test_empty_ledger_status_empty(self):
        news = _news_ctx()
        ctx = _capital_ctx(board_capital_state={"881001": _state("881001", "probing")})
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value={"881001": {"items": []}},
        ):
            summary = pull_for_capital_anomalies(news, ctx, D0)
        assert summary == {
            "boards": 1,
            "evidence_rows": 0,
            "status": "empty",
            "ledger_empty": True,
            "deduped": 0,
            "macro_digest_filtered": 0,
        }
        assert news.board_ledger_evidence == {}

    def test_default_cap_follows_config(self):
        news = _news_ctx()
        ctx = _capital_ctx(
            board_capital_state={
                "881001": _state("881001", "probing"),
                "881002": _state("881002", "confirming"),
            },
        )
        with patch(
            "src.got.node4.pull.GOT_NODE4_PULL_MAX_BOARDS", 1,
        ), patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value={},
        ) as pull:
            summary = pull_for_capital_anomalies(news, ctx, D0)

        assert summary["boards"] == 1
        pull.assert_called_once_with(
            ["881002"], D0, lookback_days=GOT_NODE4_PULL_LOOKBACK_DAYS,
        )

    def test_fail_open_on_ledger_exception(self):
        news = _news_ctx()
        ctx = _capital_ctx(board_capital_state={"881001": _state("881001", "probing")})
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            side_effect=RuntimeError("db down"),
        ):
            summary = pull_for_capital_anomalies(news, ctx, D0)
        assert summary == {
            "boards": 0,
            "evidence_rows": 0,
            "status": "failed",
            "ledger_empty": False,
            "deduped": 0,
            "macro_digest_filtered": 0,
        }
        assert news.node4_v2_meta["pull"]["status"] == "failed"
        assert news.board_news_evidence == {}

    def test_evidence_id_prefix_and_omission(self):
        news = _news_ctx()
        ctx = _capital_ctx(board_capital_state={"881001": _state("881001", "probing")})
        ledger_payload = {
            "881001": {
                "items": [
                    {
                        "item_id": "ledger:item-2",
                        "title": "已带前缀",
                        "confidence": 0.4,
                    },
                    {"title": "无 ID"},
                ]
            }
        }
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value=ledger_payload,
        ):
            summary = pull_for_capital_anomalies(news, ctx, D0)

        assert summary["evidence_rows"] == 2
        rows = news.board_ledger_evidence["881001"]
        assert rows[0]["evidence_id"] == "ledger:item-2"
        assert rows[1]["cluster_id"] is None
        assert "evidence_id" not in rows[1]
        assert rows[1]["source"] == "ledger_pull"


class TestPullMacroDigestFilter:
    def test_evidence_row_marks_macro_digest_title_and_tag(self):
        assert _evidence_row({"title": "午评：半导体异动"})["macro_digest"] is True
        assert _evidence_row(
            {"title": "普通标题", "content_tag": "macro_digest"}
        )["macro_digest"] is True
        assert _evidence_row({"title": "半导体订单爆发"})["macro_digest"] is False

    def test_pull_filters_macro_digest_rows_and_counts_them(self):
        news = _news_ctx()
        ctx = _capital_ctx(
            board_capital_state={"881001": _state("881001", "probing")}
        )
        ledger_payload = {
            "881001": {
                "items": [
                    {
                        "item_id": "noise-title",
                        "title": "投资避雷针：半导体资金动向",
                        "confidence": 0.9,
                    },
                    {
                        "item_id": "noise-tag",
                        "title": "普通标题",
                        "content_tag": "macro_digest",
                        "confidence": 0.9,
                    },
                    {
                        "item_id": "normal",
                        "title": "半导体订单爆发",
                        "confidence": 0.7,
                    },
                ]
            }
        }
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value=ledger_payload,
        ):
            summary = pull_for_capital_anomalies(news, ctx, D0)

        assert summary == {
            "boards": 1,
            "evidence_rows": 1,
            "status": "ok",
            "ledger_empty": False,
            "deduped": 0,
            "macro_digest_filtered": 2,
        }
        rows = news.board_ledger_evidence["881001"]
        assert [row["evidence_id"] for row in rows] == ["ledger:normal"]
        assert rows[0]["macro_digest"] is False
        assert news.node4_v2_meta["pull"] == summary


class TestPullMacroOnlyExclusion:
    def test_capital_anomalies_filters_macro_only_cluster_and_title(self):
        news = _news_ctx()
        ctx = _capital_ctx(
            board_capital_state={"881001": _state("881001", "probing")}
        )
        old_title = "央行释放流动性"
        ledger_payload = {
            "881001": {
                "items": [
                    {
                        "item_id": "macro-flag",
                        "title": "宏观标记行",
                        "is_macro_only": True,
                    },
                    {
                        "item_id": "cls-1",
                        "cluster_id": "cls:abc",
                        "title": "新簇行",
                    },
                    {
                        "item_id": "evt:ev:old",
                        "title": old_title,
                    },
                    {
                        "item_id": "keep",
                        "title": "半导体订单爆发",
                    },
                ]
            }
        }
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value=ledger_payload,
        ):
            summary = pull_for_capital_anomalies(
                news,
                ctx,
                D0,
                exclude_cluster_ids=["cls:abc"],
                exclude_normalized_titles=[normalize_title(old_title)],
            )

        assert summary == {
            "boards": 1,
            "evidence_rows": 1,
            "status": "ok",
            "ledger_empty": False,
            "deduped": 0,
            "macro_digest_filtered": 0,
        }
        rows = news.board_ledger_evidence["881001"]
        assert [row["cluster_id"] for row in rows] == ["keep"]

    def test_pull_for_boards_accepts_exclusion_keywords(self):
        news = _news_ctx()
        ledger_payload = {
            "881001": {
                "items": [
                    {
                        "item_id": "news:llm_extracted:old",
                        "title": "旧新闻回声",
                    },
                    {"item_id": "keep", "title": "保留事件"},
                ]
            }
        }
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value=ledger_payload,
        ):
            summary = pull_for_boards(
                news,
                ["881001"],
                D0,
                exclude_normalized_titles=[normalize_title("旧新闻回声")],
            )

        assert summary["evidence_rows"] == 1
        rows = news.board_ledger_evidence["881001"]
        assert [row["cluster_id"] for row in rows] == ["keep"]


class TestPullEvidenceV3Fields:
    def test_cluster_id_impact_sources_seen_and_age(self):
        row = _evidence_row(
            {
                "item_id": "item-1",
                "cluster_id": "cls:1",
                "title": "事件",
                "confidence": 0.85,
                "sources_seen": '["eastmoney", "cls"]',
                "first_seen": "2026-12-03",
            },
            as_of=D0,
        )
        assert row["cluster_id"] == "cls:1"
        assert row["evidence_id"] == "ledger:item-1"
        assert row["impact"] == 3
        assert row["confidence"] == 0.6
        assert row["sources_seen"] == ["eastmoney", "cls"]
        assert row["trading_days_since_first_seen"] == 3
        assert _evidence_row({"confidence": 0.8})["impact"] == 3
        assert _evidence_row({"confidence": 0.7})["impact"] == 2
        assert _evidence_row({"confidence": 0.69})["impact"] == 1
        assert _evidence_row(
            {"sources_seen": ["a", " "], "confidence": 0.5}
        )["sources_seen"] == ["a"]


class TestPullForBoards:
    def test_merges_and_caps_at_config_limit(self):
        news = _news_ctx(
            board_ledger_evidence={"999999": [{"title": "旧证据"}]},
            board_news_evidence={"888888": [{"title": "新闻证据"}]},
        )
        ledger_payload = {
            "881001": {"items": [{"item_id": "a", "confidence": 0.5}]},
            "881002": {"items": [{"item_id": "b", "confidence": 0.5}]},
        }
        with patch(
            "src.got.node4.pull.GOT_NODE4_PULL_MAX_BOARDS", 2,
        ), patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value=ledger_payload,
        ) as pull:
            summary = pull_for_boards(
                news, ["881001", "881001", "881002", "881003"], D0,
            )

        assert summary == {
            "boards": 2,
            "evidence_rows": 2,
            "status": "ok",
            "ledger_empty": False,
            "deduped": 0,
            "macro_digest_filtered": 0,
        }
        pull.assert_called_once_with(
            ["881001", "881002"], D0, lookback_days=GOT_NODE4_PULL_LOOKBACK_DAYS,
        )
        assert news.board_ledger_evidence["999999"] == [{"title": "旧证据"}]
        assert [
            row["evidence_id"] for row in news.board_ledger_evidence["881001"]
        ] == ["ledger:a"]
        assert [
            row["evidence_id"] for row in news.board_ledger_evidence["881002"]
        ] == ["ledger:b"]
        assert news.board_news_evidence == {"888888": [{"title": "新闻证据"}]}
        assert news.node4_v2_meta["pull_pool"] == summary

    def test_dedupes_exact_duplicates_across_merge(self):
        news = _news_ctx(
            board_ledger_evidence={
                "881001": [
                    {"board_code": "881001", "cluster_id": "a", "title": "同一事件"},
                ]
            },
        )
        ledger_payload = {
            "881001": {
                "items": [
                    {"item_id": "a", "title": "同一事件"},
                    {"item_id": "a", "title": "同一事件"},
                    {"item_id": "b", "title": "另一事件"},
                ]
            }
        }
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value=ledger_payload,
        ):
            summary = pull_for_boards(news, ["881001"], D0)

        assert summary["evidence_rows"] == 1
        assert summary["deduped"] == 2
        assert [
            row["cluster_id"] for row in news.board_ledger_evidence["881001"]
        ] == ["a", "b"]

    def test_zero_rows_is_empty_and_preserves_other_boards(self):
        news = _news_ctx(
            board_ledger_evidence={"999999": [{"title": "旧证据"}]},
        )
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value={"881001": {"items": []}},
        ) as pull:
            summary = pull_for_boards(news, ["881001"], D0)

        assert summary == {
            "boards": 1,
            "evidence_rows": 0,
            "status": "empty",
            "ledger_empty": True,
            "deduped": 0,
            "macro_digest_filtered": 0,
        }
        assert news.board_ledger_evidence == {"999999": [{"title": "旧证据"}]}
        assert news.node4_v2_meta["pull_pool"]["status"] == "empty"
        pull.assert_called_once_with(
            ["881001"], D0, lookback_days=GOT_NODE4_PULL_LOOKBACK_DAYS,
        )


class TestPullPricedIn:
    """台账证据行：首见交易日年龄 + 板块区间超额收益 + priced_in 标记。"""

    @staticmethod
    def _provider(by_board=None, calls=None):
        by_board = by_board or {}

        def _provider(board_code, start_date, end_date):
            if calls is not None:
                calls.append((board_code, start_date, end_date))
            data = by_board.get(board_code)
            if data is None:
                return None
            if isinstance(data, Exception):
                raise data
            return {
                "sector_return_pct": data.get("sector", 12.0),
                "benchmark_return_pct": data.get("benchmark", 3.0),
                "excess_return_pct": data.get("excess"),
                "start_date": (
                    start_date.isoformat()
                    if hasattr(start_date, "isoformat") else str(start_date)
                ),
                "end_date": (
                    end_date.isoformat()
                    if hasattr(end_date, "isoformat") else str(end_date)
                ),
            }

        return _provider

    def test_trading_age_and_priced_in_threshold(self):
        news = _news_ctx()
        ledger_payload = {
            "881001": {"items": [
                {"item_id": "d0", "title": "T0", "first_seen": "2026-12-08"},
            ]},
            "881002": {"items": [
                {"item_id": "d1", "title": "T1", "first_seen": "2026-12-07"},
            ]},
            "881003": {"items": [
                {"item_id": "d3-low", "title": "T3low", "first_seen": "2026-12-03"},
            ]},
            "881004": {"items": [
                {"item_id": "d3-high", "title": "T3high", "first_seen": "2026-12-03"},
            ]},
        }
        provider = self._provider({
            "881001": {"excess": 9.0},
            "881002": {"excess": 9.0},
            "881003": {"excess": 5.0},
            "881004": {"excess": 9.0},
        })
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value=ledger_payload,
        ):
            summary = pull_for_boards(
                news,
                ["881001", "881002", "881003", "881004"],
                D0,
                return_provider=provider,
            )

        assert summary == {
            "boards": 4,
            "evidence_rows": 4,
            "status": "ok",
            "ledger_empty": False,
            "deduped": 0,
            "macro_digest_filtered": 0,
        }
        expected = {
            "881001": (0, "2026-12-08", 9.0, False),
            "881002": (1, "2026-12-07", 9.0, False),
            "881003": (3, "2026-12-03", 5.0, False),
            "881004": (3, "2026-12-03", 9.0, True),
        }
        for code, (days, first_seen, excess, priced_in) in expected.items():
            row = news.board_ledger_evidence[code][0]
            assert row["first_seen_date"] == first_seen
            assert row["trading_days_since_first_seen"] == days
            assert row["sector_return_pct"] == 12.0
            assert row["benchmark_return_pct"] == 3.0
            assert row["sector_excess_return_pct"] == excess
            assert row["priced_in"] is priced_in

    def test_weekend_first_seen_excludes_weekend(self):
        news = _news_ctx()
        # 2026-12-05 为周六；到 2026-12-08 周二只有周一、周二两个交易日。
        ledger_payload = {
            "881001": {"items": [
                {"item_id": "wk", "title": "周末首见", "first_seen": "2026-12-05"},
            ]},
        }
        provider = self._provider({"881001": {"excess": 0.0}})
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value=ledger_payload,
        ):
            pull_for_boards(news, ["881001"], D0, return_provider=provider)

        row = news.board_ledger_evidence["881001"][0]
        assert row["trading_days_since_first_seen"] == 2
        assert row["priced_in"] is False

    def test_pull_for_capital_anomalies_passes_provider_and_as_of(self):
        news = _news_ctx()
        ctx = _capital_ctx(
            board_capital_state={"881002": _state("881002", "climax")},
        )
        ledger_payload = {
            "881002": {"items": [
                {
                    "item_id": "cap",
                    "title": "资金异动",
                    "first_seen_date": "2026-12-03",
                },
            ]},
        }
        calls = []
        provider = self._provider({"881002": {"excess": 9.0}}, calls=calls)
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value=ledger_payload,
        ):
            summary = pull_for_capital_anomalies(
                news, ctx, D0, return_provider=provider,
            )

        assert summary["evidence_rows"] == 1
        assert calls == [("881002", date(2026, 12, 3), D0)]
        row = news.board_ledger_evidence["881002"][0]
        assert row["first_seen_date"] == "2026-12-03"
        assert row["trading_days_since_first_seen"] == 3
        assert row["priced_in"] is True

    def test_missing_first_seen_unchanged_and_no_provider_call(self):
        news = _news_ctx()
        provider = Mock()
        ledger_payload = {
            "881001": {"items": [{"item_id": "a", "title": "旧台账"}]},
        }
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value=ledger_payload,
        ), patch(
            "src.got.catalyst_realization.CatalystRealizationTracker",
            side_effect=AssertionError("无 first_seen 不应初始化追踪器"),
        ):
            summary = pull_for_boards(
                news, ["881001"], D0, return_provider=provider,
            )

        provider.assert_not_called()
        assert summary["evidence_rows"] == 1
        row = news.board_ledger_evidence["881001"][0]
        assert row["cluster_id"] == "a"
        assert row["evidence_id"] == "ledger:a"
        assert "first_seen_date" not in row
        assert "trading_days_since_first_seen" not in row
        assert "sector_return_pct" not in row
        assert "priced_in" not in row

    def test_provider_exception_fail_open_fields_none(self):
        news = _news_ctx()
        provider = self._provider({"881001": RuntimeError("provider down")})
        ledger_payload = {
            "881001": {"items": [
                {"item_id": "err", "title": "异常", "first_seen": "2026-12-03"},
            ]},
        }
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value=ledger_payload,
        ):
            summary = pull_for_boards(
                news, ["881001"], D0, return_provider=provider,
            )

        assert summary["status"] == "ok"
        assert summary["evidence_rows"] == 1
        row = news.board_ledger_evidence["881001"][0]
        assert row["first_seen_date"] == "2026-12-03"
        assert row["trading_days_since_first_seen"] == 3
        assert row["sector_return_pct"] is None
        assert row["benchmark_return_pct"] is None
        assert row["sector_excess_return_pct"] is None
        assert row["priced_in"] is None

    def test_missing_excess_yields_priced_in_none(self):
        news = _news_ctx()
        provider = self._provider(
            {"881001": {"excess": None, "benchmark": None}},
        )
        ledger_payload = {
            "881001": {"items": [
                {"item_id": "no-bench", "title": "无基准", "first_seen": "2026-12-03"},
            ]},
        }
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value=ledger_payload,
        ):
            pull_for_boards(news, ["881001"], D0, return_provider=provider)

        row = news.board_ledger_evidence["881001"][0]
        assert row["sector_return_pct"] == 12.0
        assert row["benchmark_return_pct"] is None
        assert row["sector_excess_return_pct"] is None
        assert row["priced_in"] is None

    def test_provider_cached_per_board_and_first_seen(self):
        news = _news_ctx()
        calls = []
        provider = self._provider({"881001": {"excess": 9.0}}, calls=calls)
        ledger_payload = {
            "881001": {"items": [
                {"item_id": "a", "title": "同一事件A", "first_seen": "2026-12-03"},
                {"item_id": "b", "title": "同一事件B", "first_seen": "2026-12-03"},
            ]},
        }
        with patch(
            "src.got.node4.ledger.pull_ledger_for_boards",
            return_value=ledger_payload,
        ):
            summary = pull_for_boards(
                news, ["881001"], D0, return_provider=provider,
            )

        assert summary["evidence_rows"] == 2
        assert len(calls) == 1
        rows = news.board_ledger_evidence["881001"]
        assert all(row["priced_in"] is True for row in rows)


# =============================================================================
# orchestrator._run_data_path
# =============================================================================


class _CapturingNode:
    def __init__(self, return_value):
        self.return_value = return_value
        self.kwargs = None

    async def run(self, **kwargs):
        self.kwargs = kwargs
        return self.return_value


class TestOrchestratorPricedInPullPassThrough:
    def test_macro_only_exclusions_passed_to_pull(self):
        news = _news_ctx(
            macro_only_cluster_ids=["cls:macro"],
            macro_only_normalized_titles=["宏观标题"],
        )
        capital = _capital_ctx()
        captured = {}

        def _fake_pull(*args, **kwargs):
            captured["kwargs"] = kwargs
            return {"boards": 0, "evidence_rows": 0, "status": "empty"}

        with patch(
            "src.got.catalyst_realization.CatalystRealizationTracker",
            side_effect=RuntimeError("no tracker"),
        ), patch(
            "src.got.node4.pull.pull_for_capital_anomalies",
            side_effect=_fake_pull,
        ):
            summary = _run_node4_priced_in_pull(news, capital, D0, 5)

        assert summary["status"] == "empty"
        assert captured["kwargs"]["exclude_cluster_ids"] == ["cls:macro"]
        assert captured["kwargs"]["exclude_normalized_titles"] == ["宏观标题"]


class TestOrchestratorDataPath:
    def test_holdings_context_passed_to_news_node(self):
        orch = GOTOrchestrator(use_mock=True)
        news_ctx = SimpleNamespace(overall_impact="neutral")
        sentiment_ctx = SimpleNamespace(overall_sentiment="neutral")
        news_node = _CapturingNode(news_ctx)
        sentiment_node = _CapturingNode(sentiment_ctx)
        orch.news_node = news_node
        orch.sentiment_node = sentiment_node

        holdings_ctx = SimpleNamespace(status="ok", positions=[], sector_wishes=[])
        result = asyncio.run(
            orch._run_data_path(bar_complete=False, as_of=D0, holdings_ctx=holdings_ctx)
        )

        assert result == (news_ctx, sentiment_ctx)
        assert news_node.kwargs == {
            "bar_complete": False,
            "as_of": D0,
            "holdings_context": holdings_ctx,
        }
        assert sentiment_node.kwargs == {"as_of": D0}


# =============================================================================
# Node 5 热榜迁移
# =============================================================================


class TestSentimentHotTopicsMigration:
    def _node(self) -> SentimentAnalysisNode:
        return SentimentAnalysisNode(use_mock=True)

    def test_merges_dedupes_and_preserves_order(self):
        ths = [{"title": "话题A"}, {"title": "话题B"}, {"title": "话题A"}]
        newsnow = [{"title": "话题B"}, {"title": "话题C"}]
        with patch(
            "src.services.ths_hot_list.fetch_hot_topics", return_value=ths,
        ), patch(
            "src.got.news_feeds.fetch_newsnow_hot", return_value=newsnow,
        ):
            topics = asyncio.run(self._node()._fetch_migrated_hot_topics())
        assert topics == ["话题A", "话题B", "话题C"]

    def test_caps_at_twenty(self):
        ths = [{"title": f"T{i}"} for i in range(15)]
        newsnow = [{"title": f"N{i}"} for i in range(15)]
        with patch(
            "src.services.ths_hot_list.fetch_hot_topics", return_value=ths,
        ), patch(
            "src.got.news_feeds.fetch_newsnow_hot", return_value=newsnow,
        ):
            topics = asyncio.run(self._node()._fetch_migrated_hot_topics())
        assert len(topics) == 20
        assert topics[:2] == ["T0", "T1"]
        assert topics[-1] == "N4"

    def test_disabled_returns_empty_without_fetching(self):
        ths = Mock(return_value=[{"title": "话题A"}])
        newsnow = Mock(return_value=[{"title": "话题B"}])
        with patch(
            "src.got.catalyst_config.GOT_NODE4_V2_ENABLED", False,
        ), patch(
            "src.services.ths_hot_list.fetch_hot_topics", ths,
        ), patch(
            "src.got.news_feeds.fetch_newsnow_hot", newsnow,
        ):
            topics = asyncio.run(self._node()._fetch_migrated_hot_topics())
        assert topics == []
        ths.assert_not_called()
        newsnow.assert_not_called()

    def test_fail_open_when_one_source_raises(self):
        with patch(
            "src.services.ths_hot_list.fetch_hot_topics",
            side_effect=RuntimeError("ths down"),
        ), patch(
            "src.got.news_feeds.fetch_newsnow_hot",
            return_value=[{"title": "话题B"}],
        ):
            topics = asyncio.run(self._node()._fetch_migrated_hot_topics())
        assert topics == ["话题B"]


# =============================================================================
# Node 6 v5：negative_alerts / board_events 增量消费
# =============================================================================


def _v5_news(**kwargs) -> SimpleNamespace:
    defaults = {
        "catalyst_calendar": None,
        "board_news_evidence": {},
        "negative_alerts": [],
        "board_events": {},
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


class TestV5NegativeAlerts:
    def test_sector_wide_and_leader_spillover_consumed(self):
        news = _v5_news(
            negative_alerts=[
                {
                    "alert_scope": "sector_wide",
                    "impact_scope": "sector",
                    "board_code": "881001",
                    "board_codes": ["881001"],
                    "board_name": "板块甲",
                    "event_type": "supply_shock",
                    "alert_id": "a1",
                    "confidence": 0.8,
                },
                {
                    "alert_scope": "leader_spillover",
                    "impact_scope": "company",
                    "board_code": "",
                    "board_codes": ["881002"],
                    "board_name": "板块乙",
                    "event_type": "regulatory",
                    "alert_id": "a2",
                    "confidence": 0.75,
                },
            ]
        )
        policy = Node6V5Policy()
        reasons_1 = _negative_reasons(news, "881001", None, policy)
        reasons_2 = _negative_reasons(news, "881002", None, policy)
        assert reasons_1 == ["negative_alert:supply_shock:a1"]
        assert reasons_2 == []
        assert _soft_negative_alerts(news, "881002", None, policy) == [
            "company_spillover_caution:regulatory:a2"
        ]
        assert _soft_negative_alerts(news, "881001", None, policy) == []
        # 无匹配板块不产生理由
        assert _negative_reasons(news, "881099", None, policy) == []
        assert _soft_negative_alerts(news, "881099", None, policy) == []

    def test_company_leader_spillover_is_soft_not_hard(self):
        news = _v5_news(
            negative_alerts=[{
                "alert_scope": "leader_spillover",
                "board_code": "881002",
                "board_codes": ["881002"],
                "board_name": "板块乙",
                "event_type": "regulatory",
                "alert_id": "soft1",
                "confidence": 0.90,
            }]
        )
        policy = Node6V5Policy()
        assert _negative_reasons(news, "881002", None, policy) == []
        assert _soft_negative_alerts(news, "881002", None, policy) == [
            "company_spillover_caution:regulatory:soft1"
        ]

    def test_sector_wide_sector_hard_excluded_but_company_not(self):
        hard = {
            "alert_scope": "sector_wide",
            "impact_scope": "sector",
            "board_code": "881001",
            "board_codes": ["881001"],
            "board_name": "板块甲",
            "event_type": "supply_shock",
            "alert_id": "hard1",
            "confidence": 0.90,
        }
        company = dict(hard, impact_scope="company", alert_id="soft2")
        news = _v5_news(negative_alerts=[hard, company])
        policy = Node6V5Policy()
        assert _negative_reasons(news, "881001", None, policy) == [
            "negative_alert:supply_shock:hard1"
        ]
        assert _soft_negative_alerts(news, "881001", None, policy) == []

    def test_holding_direct_only_matches_own_stock_and_leader_does_not_penetrate(self):
        policy = Node6V5Policy()
        sectors = {
            "881001": SimpleNamespace(
                code="881001",
                name="板块甲",
                tier="active_core",
                distribution_risk=0.0,
                soft_downgrade=False,
                turnover_share_pct60=None,
            )
        }
        holding = SimpleNamespace(
            symbol="002009",
            name="东信和平",
            sector_name="",
            board_codes=["881001"],
        )

        def _watch(news):
            return _build_watch_alerts(
                [holding],
                SimpleNamespace(stocks={}),
                sectors,
                None,
                news,
                SimpleNamespace(holdings_capital_alerts=[], board_capital_state={}),
                policy,
            )[0]

        other_stock = _watch(_v5_news(negative_alerts=[{
            "alert_scope": "holding_direct",
            "impact_scope": "company",
            "board_code": "881001",
            "board_codes": ["881001"],
            "board_name": "板块甲",
            "stock_code": "003008",
            "event_type": "major_reduction",
            "alert_id": "h1",
            "confidence": 0.95,
        }]))
        assert other_stock["news_alert"] is False
        assert not any(r.startswith("holding_negative:") for r in other_stock["reasons"])

        own_stock = _watch(_v5_news(negative_alerts=[{
            "alert_scope": "holding_direct",
            "impact_scope": "company",
            "board_code": "881001",
            "board_codes": ["881001"],
            "board_name": "板块甲",
            "stock_code": "002009",
            "event_type": "major_reduction",
            "alert_id": "h2",
            "confidence": 0.95,
        }]))
        assert own_stock["news_alert"] is True
        assert any(r.startswith("holding_negative:") for r in own_stock["reasons"])

        spillover = _watch(_v5_news(negative_alerts=[{
            "alert_scope": "leader_spillover",
            "impact_scope": "company",
            "board_code": "881001",
            "board_codes": ["881001"],
            "board_name": "板块甲",
            "stock_code": "003008",
            "event_type": "major_reduction",
            "alert_id": "s1",
            "confidence": 0.95,
        }]))
        assert spillover["news_alert"] is False
        assert "sector_negative_catalyst" not in spillover["reasons"]
        assert not any("company_spillover" in r for r in spillover["reasons"])

    def test_simulated_003008_cluster_alert_does_not_spread_to_7_boards_or_002009(self):
        boards = [f"88100{i}" for i in range(1, 8)]
        alert = {
            "alert_scope": "leader_spillover",
            "impact_scope": "company",
            "board_code": boards[0],
            "board_codes": [boards[0]],
            "board_name": "板块1",
            "stock_code": "003008",
            "event_type": "major_reduction",
            "alert_id": "c1",
            "confidence": 0.95,
        }
        news = _v5_news(negative_alerts=[alert])
        policy = Node6V5Policy()
        for code in boards:
            assert _negative_reasons(news, code, None, policy) == []
        assert _soft_negative_alerts(news, boards[0], None, policy) == [
            "company_spillover_caution:major_reduction:c1"
        ]
        for code in boards[1:]:
            assert _soft_negative_alerts(news, code, None, policy) == []

        sectors = {
            code: SimpleNamespace(
                code=code,
                name=f"板块{i}",
                tier="active_core",
                distribution_risk=0.0,
                soft_downgrade=False,
                turnover_share_pct60=None,
            )
            for i, code in enumerate(boards, start=1)
        }
        watch = _build_watch_alerts(
            [SimpleNamespace(
                symbol="002009",
                name="东信和平",
                sector_name="",
                board_codes=boards[1:],
            )],
            SimpleNamespace(stocks={}),
            sectors,
            None,
            news,
            SimpleNamespace(holdings_capital_alerts=[], board_capital_state={}),
            policy,
        )[0]
        assert watch["news_alert"] is False
        assert "sector_negative_catalyst" not in watch["reasons"]
        assert not any(
            r.startswith("holding_negative") or "company_spillover" in r
            for r in watch["reasons"]
        )

    def test_holding_direct_and_suppressed_ignored(self):
        news = _v5_news(
            negative_alerts=[
                {
                    "alert_scope": "holding_direct",
                    "board_code": "881001",
                    "board_codes": ["881001"],
                    "board_name": "板块甲",
                    "event_type": "reduce",
                    "alert_id": "a1",
                    "confidence": 0.95,
                },
                {
                    "alert_scope": "suppressed_to_ledger",
                    "board_code": "881001",
                    "board_codes": ["881001"],
                    "board_name": "板块甲",
                    "event_type": "reduce",
                    "alert_id": "a2",
                    "confidence": 0.95,
                },
            ]
        )
        assert _negative_reasons(news, "881001", None, Node6V5Policy()) == []

    def test_below_threshold_ignored_and_deduped(self):
        alert = {
            "alert_scope": "sector_wide",
            "board_code": "881001",
            "board_codes": ["881001"],
            "board_name": "板块甲",
            "event_type": "policy",
            "alert_id": "dup",
            "confidence": 0.8,
        }
        low = dict(alert, alert_id="low", confidence=0.4)
        news = _v5_news(negative_alerts=[alert, alert, low])
        reasons = _negative_reasons(news, "881001", None, Node6V5Policy())
        assert reasons == ["negative_alert:policy:dup"]

    def test_identity_name_match(self):
        news = _v5_news(
            negative_alerts=[
                {
                    "alert_scope": "sector_wide",
                    "board_code": "",
                    "board_codes": [],
                    "board_name": "半导体",
                    "event_type": "policy",
                    "alert_id": "a9",
                    "confidence": 0.8,
                }
            ]
        )
        identity = _FakeIdentity({"半导体": "881001"})
        assert _negative_reasons(news, "881001", identity, Node6V5Policy()) == [
            "negative_alert:policy:a9"
        ]


class TestV5PositiveWake:
    def test_board_events_confidence_and_impact_gate(self):
        news = _v5_news(
            board_events={
                "881001": [
                    {"direction": "positive", "confidence": 0.85, "title": "强事件"},
                    {"direction": "positive", "confidence": 0.72, "title": "中事件"},
                    {"direction": "positive", "confidence": 0.60, "title": "弱事件"},
                    {"direction": "negative", "confidence": 0.90, "title": "负事件"},
                ]
            }
        )
        woke, details = _positive_wake(news, "881001", None, Node6V5Policy())
        assert woke is True
        assert details == ["强事件", "中事件"]

        high_bar = _positive_wake(
            news, "881001", None, Node6V5Policy(wake_min_impact=3),
        )
        assert high_bar == (True, ["强事件"])

    def test_board_events_identity_key_match(self):
        news = _v5_news(
            board_events={
                "半导体": [
                    {"direction": "positive", "confidence": 0.80, "title": "命名事件"},
                ]
            }
        )
        identity = _FakeIdentity({"半导体": "881001"})
        woke, details = _positive_wake(news, "881001", identity, Node6V5Policy())
        assert woke is True
        assert details == ["命名事件"]

    def test_no_positive_events_no_wake(self):
        news = _v5_news(
            board_events={
                "881001": [
                    {"direction": "neutral", "confidence": 0.9, "title": "中性"},
                ]
            }
        )
        assert _positive_wake(news, "881001", None, Node6V5Policy()) == (False, [])
