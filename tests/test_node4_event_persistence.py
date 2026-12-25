# -*- coding: utf-8 -*-
"""Node 4 事件持久化回归测试（临时 SQLite，不触主库、不触网）。

覆盖：
1. 同批同标题多板块副本共享 event_id 时按逻辑事件折叠，只落一行且不重复计数；
2. 同日重跑走精确 ID 更新，不重复 INSERT；
3. 跨日复发走标题相似度复用历史身份，mention_count 跨日 +1；
4. 7 天窗口外且显式携带既有 event_id 的事件走全表 ID 兜底更新；
5. 同批同标题但不同 source_type 的独立 event_id 不被折叠；
6. 历史加载以 as_of 为上界、生命周期按业务日而非墙钟计算。
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from src.got.nodes.news_analysis import NewsAnalysisNode
from src.got.schemas import NewsEvent
from src.storage import DatabaseManager, Node4EventRecord


@pytest.fixture
def db(tmp_path):
    DatabaseManager.reset_instance()
    database = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'node4_events.db'}")
    try:
        yield database
    finally:
        DatabaseManager.reset_instance()


def _event(
    title: str,
    *,
    source_type: str = "eastmoney",
    sentiment: str = "positive",
    confidence: float | None = 0.9,
    impact_level: str = "high",
    board: str = "880472",
    event_id: str | None = None,
) -> NewsEvent:
    return NewsEvent(
        event_type="policy",
        title=title,
        summary=title,
        impact_level=impact_level,
        sentiment=sentiment,
        source_type=source_type,
        board_codes=[board],
        confidence=confidence,
        event_id=event_id,
    )


def _rows(db) -> list[dict]:
    with db.get_session() as session:
        records = session.query(Node4EventRecord).order_by(Node4EventRecord.event_id).all()
        return [
            {
                "event_id": record.event_id,
                "title": record.title,
                "source": record.source,
                "first_seen": record.first_seen,
                "last_seen": record.last_seen,
                "mention_count": record.mention_count,
                "mention_count_run_based": record.mention_count_run_based,
                "sources": record.get_sources_seen(),
                "trajectory": record.get_sentiment_trajectory(),
                "lifecycle_state": record.lifecycle_state,
                "significance_score": record.significance_score,
            }
            for record in records
        ]


def test_single_batch_multi_board_duplicate_event_id_is_collapsed(db):
    node = NewsAnalysisNode(use_mock=False)
    day = date(2026, 12, 25)
    low = _event(
        "央行证监会共研资本市场稳市机制",
        confidence=0.5,
        impact_level="low",
        board="880472",
    )
    high = _event(
        "央行证监会共研资本市场稳市机制",
        confidence=0.9,
        impact_level="high",
        board="880471",
    )
    events = [low, high]
    node._assign_stable_event_ids(events, day)
    assert events[0].event_id == events[1].event_id

    node._save_events_to_db(events, [], as_of=day)

    rows = _rows(db)
    assert len(rows) == 1
    row = rows[0]
    assert row["event_id"] == events[0].event_id
    assert row["title"] == "央行证监会共研资本市场稳市机制"
    assert row["first_seen"] == day
    assert row["last_seen"] == day
    assert row["mention_count"] == 1
    # 新建行保持既有 run_based 默认值 0（同日第二次/次日再次命中才 +1）
    assert row["mention_count_run_based"] == 0
    assert row["sources"] == ["eastmoney"]
    assert row["trajectory"] == [1.0]
    assert row["significance_score"] == 1.0  # 保留高 confidence / 高 impact 副本


def test_same_day_rerun_updates_existing_event_without_duplicate(db):
    node = NewsAnalysisNode(use_mock=False)
    day = date(2026, 12, 25)
    first = _event("同日重复事件")
    node._assign_stable_event_ids([first], day)
    node._save_events_to_db([first], [], as_of=day)
    first_id = first.event_id

    second = _event("同日重复事件")
    node._assign_stable_event_ids([second], day)
    assert second.event_id == first_id
    node._save_events_to_db([second], [], as_of=day)

    rows = _rows(db)
    assert len(rows) == 1
    assert rows[0]["event_id"] == first_id
    assert rows[0]["mention_count"] == 1
    assert rows[0]["mention_count_run_based"] == 1


def test_cross_day_recurrence_reuses_historical_event_identity(db):
    node = NewsAnalysisNode(use_mock=False)
    day1 = date(2026, 12, 24)
    day2 = date(2026, 12, 25)
    first = _event("住建部会议明确2027年努力稳住房地产市场")
    node._assign_stable_event_ids([first], day1)
    node._save_events_to_db([first], [], as_of=day1)
    first_id = first.event_id

    second = _event("住建部会议明确2027年努力稳住房地产市场")
    node._assign_stable_event_ids([second], day2)
    assert second.event_id != first_id
    node._save_events_to_db([second], [], as_of=day2)

    rows = _rows(db)
    assert len(rows) == 1
    row = rows[0]
    assert row["event_id"] == first_id
    assert second.event_id == first_id
    assert row["first_seen"] == day1
    assert row["last_seen"] == day2
    assert row["mention_count"] == 2
    assert row["mention_count_run_based"] == 1
    assert len(row["trajectory"]) == 2


def test_explicit_event_id_outside_history_window_updates_existing_row(db):
    day = date(2026, 12, 25)
    old_day = day - timedelta(days=10)
    with db.get_session() as session:
        session.add(
            Node4EventRecord(
                event_id="legacy-event-id",
                title="旧标题",
                source="eastmoney",
                first_seen=old_day,
                last_seen=old_day,
                mention_count=3,
                mention_count_run_based=3,
                lifecycle_state="fading",
                category="policy",
                significance_score=1.0,
            )
        )
        session.commit()

    node = NewsAnalysisNode(use_mock=False)
    event = _event("旧标题", event_id="legacy-event-id")
    node._save_events_to_db([event], [], as_of=day)

    rows = _rows(db)
    assert len(rows) == 1
    row = rows[0]
    assert row["event_id"] == "legacy-event-id"
    assert row["first_seen"] == old_day
    assert row["last_seen"] == day
    assert row["mention_count"] == 4
    assert row["mention_count_run_based"] == 4


def test_same_title_different_source_keeps_distinct_event_rows(db):
    node = NewsAnalysisNode(use_mock=False)
    day = date(2026, 12, 25)
    eastmoney = _event("同题不同源", source_type="eastmoney")
    sina = _event("同题不同源", source_type="sina")
    events = [eastmoney, sina]
    node._assign_stable_event_ids(events, day)
    assert eastmoney.event_id != sina.event_id

    node._save_events_to_db(events, [], as_of=day)

    rows = _rows(db)
    assert len(rows) == 2
    assert {row["source"] for row in rows} == {"eastmoney", "sina"}


def test_historical_loader_uses_business_date_as_upper_bound(db):
    day = date(2026, 12, 25)
    node = NewsAnalysisNode(use_mock=False)
    with db.get_session() as session:
        session.add_all(
            [
                Node4EventRecord(
                    event_id="past-event",
                    title="过去事件",
                    source="eastmoney",
                    first_seen=day - timedelta(days=1),
                    last_seen=day - timedelta(days=1),
                    mention_count=1,
                    mention_count_run_based=1,
                    lifecycle_state="emerging",
                    category="policy",
                    significance_score=1.0,
                ),
                Node4EventRecord(
                    event_id="future-event",
                    title="未来事件",
                    source="eastmoney",
                    first_seen=day + timedelta(days=1),
                    last_seen=day + timedelta(days=1),
                    mention_count=1,
                    mention_count_run_based=1,
                    lifecycle_state="emerging",
                    category="policy",
                    significance_score=1.0,
                ),
            ]
        )
        session.commit()
        loaded = node._load_historical_events_from_db(session, days=7, as_of=day)
        loaded_ids = {item.event_id for item in loaded}

    assert "past-event" in loaded_ids
    assert "future-event" not in loaded_ids


def test_lifecycle_state_uses_business_date_not_wall_clock(db):
    node = NewsAnalysisNode(use_mock=False)
    day = date(2020, 1, 8)
    with db.get_session() as session:
        session.add(
            Node4EventRecord(
                event_id="old-event",
                title="旧事件",
                source="sina",
                first_seen=day - timedelta(days=5),
                last_seen=day - timedelta(days=1),
                mention_count=2,
                mention_count_run_based=2,
                lifecycle_state="emerging",
                category="policy",
                significance_score=1.0,
            )
        )
        session.commit()

    trigger = _event("completely unrelated event", source_type="eastmoney")
    node._assign_stable_event_ids([trigger], day)
    node._save_events_to_db([trigger], [], as_of=day)

    rows = {row["event_id"]: row for row in _rows(db)}
    # 按业务日 2020-01-08 应为 fading；若误用墙钟日会被判 archived。
    assert rows["old-event"]["lifecycle_state"] == "fading"
