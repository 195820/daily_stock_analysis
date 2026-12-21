# -*- coding: utf-8 -*-
"""施工包 2.3：Pull 双 cluster_id 折叠 / 公告否定豁免读端过滤。

覆盖：
- 同标题 ``news:llm_extracted:*`` 与 ``evt:ev:*`` 双 cluster_id 折叠为一行；
- 折叠保留字段更完整的一行，完整性并列时优先 ``evt:ev:*``；
- 不跨方向误合并；
- Pull 读端防御过滤标题已否定豁免的公告负面旧误标行；
- ``announcements.is_negative_announcement_title`` 复用否定豁免语义。
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.got.node4 import announcements
from src.got.node4.pull import pull_for_boards

D0 = date(2026, 12, 8)


def _news_ctx() -> SimpleNamespace:
    return SimpleNamespace(
        board_ledger_evidence={},
        node4_v2_meta={},
    )


def _pull(news, payload, boards=("880387",)):
    with patch(
        "src.got.node4.ledger.pull_ledger_for_boards",
        return_value=payload,
    ):
        return pull_for_boards(news, list(boards), D0)


def test_pull_folds_double_cluster_id_same_title_and_keeps_complete_row():
    news = _news_ctx()
    payload = {
        "880387": {
            "items": [
                {
                    "item_id": "news:llm_extracted:abc",
                    "title": "康佳集团涉嫌信披违法违规被立案",
                    "direction": "negative",
                    "confidence": 0.9,
                },
                {
                    "item_id": "evt:ev:xyz",
                    "title": "康佳集团涉嫌信披违法违规被立案",
                    "direction": "negative",
                    "confidence": 0.9,
                    "summary": "完整摘要",
                    "event_kind": "bucket_event",
                    "mention_count": 2,
                },
            ],
        },
    }

    summary = _pull(news, payload)

    assert summary["evidence_rows"] == 1
    assert summary["deduped"] == 1
    rows = news.board_ledger_evidence["880387"]
    assert len(rows) == 1
    assert rows[0]["cluster_id"] == "evt:ev:xyz"
    assert rows[0]["summary"] == "完整摘要"
    assert rows[0]["mention_count"] == 2


@pytest.mark.parametrize(
    "order",
    [
        ("news:llm_extracted:abc", "evt:ev:xyz"),
        ("evt:ev:xyz", "news:llm_extracted:abc"),
    ],
)
def test_pull_tie_prefers_evt_cluster_over_llm_extracted(order):
    news = _news_ctx()
    payload = {
        "880387": {
            "items": [
                {
                    "item_id": cluster_id,
                    "title": "同一事件",
                    "direction": "positive",
                    "confidence": 0.8,
                }
                for cluster_id in order
            ],
        },
    }

    summary = _pull(news, payload)

    assert summary["evidence_rows"] == 1
    assert summary["deduped"] == 1
    rows = news.board_ledger_evidence["880387"]
    assert [row["cluster_id"] for row in rows] == ["evt:ev:xyz"]


def test_pull_does_not_merge_same_title_across_directions():
    news = _news_ctx()
    payload = {
        "880387": {
            "items": [
                {
                    "item_id": "evt:ev:pos",
                    "title": "同一事件",
                    "direction": "positive",
                },
                {
                    "item_id": "evt:ev:neg",
                    "title": "同一事件",
                    "direction": "negative",
                },
            ],
        },
    }

    summary = _pull(news, payload)

    assert summary["evidence_rows"] == 2
    assert summary["deduped"] == 0
    rows = news.board_ledger_evidence["880387"]
    assert {row["direction"] for row in rows} == {"positive", "negative"}


def test_pull_filters_negated_announcement_rows_but_keeps_followup_plan():
    news = _news_ctx()
    exempted_title = (
        "开普检测:关于公司部分大股东、董事减持计划期限届满未减持公司股份的公告"
    )
    followup_title = "关于股东减持计划期限届满未减持及后续拟减持的公告"
    payload = {
        "880520": {
            "items": [
                {
                    "item_id": "ann:4939",
                    "title": exempted_title,
                    "direction": "negative",
                    "event_kind": "announcement",
                },
                {
                    "item_id": "ann:keep",
                    "title": followup_title,
                    "direction": "negative",
                    "event_kind": "announcement",
                },
            ],
        },
    }

    summary = _pull(news, payload, boards=("880520",))

    assert summary["evidence_rows"] == 1
    rows = news.board_ledger_evidence["880520"]
    assert [row["title"] for row in rows] == [followup_title]


@pytest.mark.parametrize(
    "title, expected",
    [
        (
            "开普检测:关于公司部分大股东、董事减持计划期限届满未减持公司股份的公告",
            False,
        ),
        ("关于股东减持计划期限届满未减持及后续拟减持的公告", True),
        ("关于控股股东取消减持计划的公告", False),
        ("关于股东提前终止减持计划的公告", False),
        ("关于股东拟减持股份的公告", True),
    ],
)
def test_is_negative_announcement_title_reuses_negation_semantics(title, expected):
    assert "is_negative_announcement_title" in announcements.__all__
    assert announcements.is_negative_announcement_title(title) is expected
