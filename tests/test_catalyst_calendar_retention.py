# -*- coding: utf-8 -*-
"""施工包 4.3：催化剂日历 T+1 留存与字段保留单测。

覆盖：
1. `_expiry_for` 至少覆盖 event_date 下一交易日（非 drift / drift 均取更大值）；
2. 落库事件 T+1 次日仍可 `_load_active_events` 读取，T+2 剔除；
3. direction / confidence / impact_level 等字段保存与回读往返一致；
4. UPDATE 分支不丢信号字段；
5. phase T-1 / T0 / T+1 映射（pre_run / landing / post_surprise）。
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.got.catalyst_calendar import (
    CatalystCalendarBuilder,
    _previous_trading_day,
    annotate_event_timing,
)
from src.got.schemas import CatalystEvent


def _event(
    event_id: str,
    event_date: date,
    *,
    category_tag: str = "binary",
    direction: str = "negative",
    confidence: float = 0.65,
    impact_level: int = 3,
) -> CatalystEvent:
    return CatalystEvent(
        event_id=event_id,
        event_date=event_date,
        event_type="global",
        title=f"测试事件 {event_id}",
        sector="半导体",
        source="global_map",
        category_tag=category_tag,
        direction=direction,
        confidence=confidence,
        impact_level=impact_level,
        consensus_expectation="市场预期",
        is_global=True,
        source_news="来源新闻标题",
        source_url="https://example.com/news",
        affected_sectors=["半导体", "AI"],
    )


def _capture_saved_records(events, anchor: date) -> list:
    fake_session = MagicMock()
    fake_session.query.return_value.filter.return_value.first.return_value = None
    added: list = []
    fake_session.add.side_effect = added.append
    fake_db = MagicMock()
    fake_db.get_session.return_value.__enter__.return_value = fake_session
    with patch("src.storage.DatabaseManager", return_value=fake_db), \
         patch("src.got.catalyst_realization.CatalystRealizationTracker"):
        CatalystCalendarBuilder()._save_events(events, anchor)
    return added


def _row_from_record(record) -> SimpleNamespace:
    return SimpleNamespace(
        event_id=record.event_id,
        event_date=record.event_date,
        event_type=record.event_type,
        title=record.title,
        sector=record.sector,
        impact_level=record.impact_level,
        direction=record.direction,
        confidence=record.confidence,
        consensus_expectation=record.consensus_expectation,
        source=record.source,
        category_tag=record.category_tag,
        evidence_tier=record.evidence_tier,
        source_url=record.source_url,
        is_global=record.is_global,
        source_news=record.source_news,
        affected_sectors=record.affected_sectors,
        expires_at=record.expires_at,
    )


def _load_rows(rows: list, target: date):
    # 模拟 DB 过滤条件 expires_at >= target_date
    eligible = [r for r in rows if r.expires_at >= target]
    fake_session = MagicMock()
    fake_session.query.return_value.filter.return_value.all.return_value = eligible
    fake_db = MagicMock()
    fake_db.get_session.return_value.__enter__.return_value = fake_session
    with patch("src.storage.DatabaseManager", return_value=fake_db), \
         patch("src.got.catalyst_calendar.GOT_MACRO_CALENDAR_ENABLED", True):
        return CatalystCalendarBuilder()._load_active_events(target)


class TestPreviousTradingDay:
    def test_skips_weekend(self):
        # 2026-03-09 周一 → 上一交易日 03-06 周五
        assert _previous_trading_day(date(2026, 3, 9)) == date(2026, 3, 6)
        assert _previous_trading_day(date(2026, 3, 6)) == date(2026, 3, 5)


class TestExpiryCoversNextTradingDay:
    def test_non_drift_expiry_uses_max_of_window_and_event_next_day(self):
        anchor = date(2026, 3, 9)
        far = _capture_saved_records(
            [_event("far", date(2026, 3, 27))], anchor
        )[0]
        # anchor + 14 日历日 = 03-23 < event_date 下一交易日 03-30
        assert far.expires_at == date(2026, 3, 30)

        near = _capture_saved_records(
            [_event("near", date(2026, 3, 10))], anchor
        )[0]
        # anchor + 14 日历日 = 03-23 > 下一交易日 03-11
        assert near.expires_at == date(2026, 3, 23)

    def test_drift_expiry_uses_max_of_tail_and_event_next_day(self):
        anchor = date(2026, 3, 9)
        far = _capture_saved_records(
            [_event("far-drift", date(2026, 3, 27), category_tag="drift")], anchor
        )[0]
        # anchor + 3 交易日 = 03-12 < event_date 下一交易日 03-30
        assert far.expires_at == date(2026, 3, 30)

        near = _capture_saved_records(
            [_event("near-drift", date(2026, 3, 10), category_tag="drift")], anchor
        )[0]
        # anchor + 3 交易日 = 03-12 > 下一交易日 03-11
        assert near.expires_at == date(2026, 3, 12)


class TestTPlusOneRetentionAndFieldRoundTrip:
    def test_retained_t_plus_1_then_dropped_t_plus_2(self):
        anchor = date(2026, 3, 9)
        event = _event("e1", date(2026, 3, 9))
        record = _capture_saved_records([event], anchor)[0]
        row = _row_from_record(record)

        # T+1（次日 03-10）：事件日 == 上一交易日 03-09 → 保留
        loaded = _load_rows([row], date(2026, 3, 10))
        assert [e.event_id for e in loaded] == ["e1"]
        got = loaded[0]
        assert got.direction == "negative"
        assert got.confidence == 0.65
        assert got.impact_level == 3
        assert got.event_date == date(2026, 3, 9)
        assert got.title == event.title
        assert got.sector == "半导体"
        assert got.source == "global_map"
        assert got.category_tag == "binary"
        assert got.evidence_tier == record.evidence_tier
        assert got.source_url == "https://example.com/news"
        assert got.is_global is True
        assert got.source_news == "来源新闻标题"
        assert got.consensus_expectation == "市场预期"
        assert got.affected_sectors == ["半导体", "AI"]
        # T+1 加载时相位为 post_surprise（days_to_event=-1）
        assert got.days_to_event == -1
        assert got.event_phase == "post_surprise"

        # T+2（03-11）：地板 = 上一交易日 03-10 > event_date 03-09 → 剔除
        assert _load_rows([row], date(2026, 3, 11)) == []

    def test_update_branch_keeps_signal_fields(self):
        existing = MagicMock()
        existing.expires_at = date(2026, 3, 20)
        fake_session = MagicMock()
        fake_session.query.return_value.filter.return_value.first.return_value = existing
        fake_db = MagicMock()
        fake_db.get_session.return_value.__enter__.return_value = fake_session
        event = _event("upd", date(2026, 3, 9), category_tag="drift")
        with patch("src.storage.DatabaseManager", return_value=fake_db), \
             patch("src.got.catalyst_realization.CatalystRealizationTracker"):
            CatalystCalendarBuilder()._save_events([event], date(2026, 3, 9))

        assert existing.direction == "negative"
        assert existing.confidence == 0.65
        assert existing.impact_level == 3
        assert existing.event_date == date(2026, 3, 9)
        assert existing.title == event.title
        assert existing.sector == "半导体"
        assert existing.source == "global_map"
        assert existing.category_tag == "drift"
        assert existing.evidence_tier == event.evidence_tier
        assert existing.source_url == "https://example.com/news"
        assert existing.is_global is True
        assert existing.source_news == "来源新闻标题"
        assert existing.consensus_expectation == "市场预期"
        assert existing.affected_sectors
        assert existing.expires_at == date(2026, 3, 20)  # UPDATE 不续期


class TestPhaseMapping:
    def test_phase_t_minus_1_t0_t_plus_1(self):
        target = date(2026, 3, 9)  # 周一
        events = [
            _event("t-1", date(2026, 3, 10)),
            _event("t0", date(2026, 3, 9)),
            _event("t+1", date(2026, 3, 6)),
        ]
        annotate_event_timing(events, target)
        by_id = {e.event_id: (e.days_to_event, e.event_phase) for e in events}
        assert by_id == {
            "t-1": (1, "pre_run"),
            "t0": (0, "landing"),
            "t+1": (-1, "post_surprise"),
        }
