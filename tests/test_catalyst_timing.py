# -*- coding: utf-8 -*-
"""催化剂事件时间相位（days_to_event / event_phase）单元测试。"""

import os
import sys
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.got.catalyst_calendar import (
    CatalystCalendarBuilder,
    annotate_event_timing,
)
from src.got.schemas import CatalystEvent


def _event(event_id: str, event_date: date) -> CatalystEvent:
    return CatalystEvent(
        event_id=event_id,
        event_date=event_date,
        event_type="narrative",
        title=f"事件 {event_id}",
        sector="半导体",
        source="llm_narrative",
    )


class TestAnnotateEventTiming(unittest.TestCase):
    """确定性交易日距离 + 相位映射。"""

    def test_phase_boundaries(self):
        target = date(2026, 3, 9)  # 周一
        cases = [
            ("plus5", date(2026, 3, 16), 5, "pre_run"),   # T-5
            ("plus1", date(2026, 3, 10), 1, "pre_run"),   # T-1
            ("t0", date(2026, 3, 9), 0, "landing"),       # T0
            ("minus1", date(2026, 3, 6), -1, "post_surprise"),  # T+1（事件已过 1 交易日）
            ("minus2", date(2026, 3, 5), -2, "past"),     # T+2
            ("far", date(2026, 3, 17), 6, "far"),         # T-6
            ("deep_past", date(2026, 2, 27), -6, "past"),
        ]
        events = [_event(eid, d) for eid, d, _, _ in cases]
        returned = annotate_event_timing(events, target)
        self.assertIs(returned, events)
        for event, (_, _, expected_days, expected_phase) in zip(events, cases):
            self.assertEqual(event.days_to_event, expected_days, event.event_id)
            self.assertEqual(event.event_phase, expected_phase, event.event_id)

    def test_weekend_dates_skipped(self):
        target = date(2026, 3, 6)  # 周五
        events = [
            _event("mon", date(2026, 3, 9)),   # 下周一 → +1
            _event("fri", date(2026, 3, 6)),   # 同日 → 0
            _event("thu", date(2026, 3, 5)),   # 前一交易日 → -1
            _event("wed", date(2026, 3, 4)),   # 前两交易日 → -2
        ]
        annotate_event_timing(events, target)
        by_id = {e.event_id: (e.days_to_event, e.event_phase) for e in events}
        self.assertEqual(by_id["mon"], (1, "pre_run"))
        self.assertEqual(by_id["fri"], (0, "landing"))
        self.assertEqual(by_id["thu"], (-1, "post_surprise"))
        self.assertEqual(by_id["wed"], (-2, "past"))

    def test_target_monday_to_friday_is_minus_one(self):
        target = date(2026, 3, 9)  # 周一
        event = _event("fri", date(2026, 3, 6))
        annotate_event_timing([event], target)
        self.assertEqual(event.days_to_event, -1)
        self.assertEqual(event.event_phase, "post_surprise")

    def test_none_event_date(self):
        event = SimpleNamespace(event_date=None)
        annotate_event_timing([event], date(2026, 3, 9))
        self.assertIsNone(event.days_to_event)
        self.assertIsNone(event.event_phase)

    def test_ignores_real_trade_cal_env(self):
        target = date(2026, 3, 9)
        event_date = date(2026, 3, 10)
        with patch.dict(os.environ, {"GOT_REAL_TRADE_CAL": "0"}):
            off = _event("off", event_date)
            annotate_event_timing([off], target)
        with patch.dict(os.environ, {"GOT_REAL_TRADE_CAL": "1"}):
            on = _event("on", event_date)
            annotate_event_timing([on], target)
        self.assertEqual((off.days_to_event, off.event_phase), (1, "pre_run"))
        self.assertEqual(
            (on.days_to_event, on.event_phase),
            (off.days_to_event, off.event_phase),
        )

    def test_defaults_are_backward_compatible(self):
        event = _event("d", date(2026, 3, 9))
        self.assertIsNone(event.days_to_event)
        self.assertIsNone(event.event_phase)


class TestBuildCalendarTiming(unittest.IsolatedAsyncioTestCase):
    """build_calendar / _load_active_events 均按 target_date 标注。"""

    async def test_build_calendar_annotates_events(self):
        target = date(2026, 3, 9)
        events = [
            _event("past", date(2026, 3, 6)),
            _event("today", date(2026, 3, 9)),
            _event("pre", date(2026, 3, 16)),
        ]
        builder = CatalystCalendarBuilder()
        builder._full_build = AsyncMock(return_value=events)
        builder._dedupe_logical_narrative_events = MagicMock(
            side_effect=lambda evs, _td: evs
        )
        builder._cleanup_stale_events = MagicMock()
        builder._save_events = MagicMock()
        builder._update_refresh_tracker = MagicMock()
        builder._get_last_refresh = MagicMock(return_value=target)
        builder._get_trade_days_since_refresh = MagicMock(return_value=0)

        calendar = await builder.build_calendar(target_date=target, force_full=True)
        self.assertEqual(calendar.status, "normal")
        by_id = {e.event_id: (e.days_to_event, e.event_phase) for e in calendar.events}
        self.assertEqual(by_id["past"], (-1, "post_surprise"))
        self.assertEqual(by_id["today"], (0, "landing"))
        self.assertEqual(by_id["pre"], (5, "pre_run"))
        # 原有顺序保持：按 event_date 升序
        self.assertEqual(
            [e.event_id for e in calendar.events], ["past", "today", "pre"]
        )
        # 持久化调用收到已标注对象；DB schema 不变
        saved = builder._save_events.call_args.args[0]
        self.assertTrue(all(e.event_phase is not None for e in saved))

    def test_load_active_events_annotates_positive_distances(self):
        target = date(2026, 3, 9)

        def _row(event_id: str, event_date: date):
            return SimpleNamespace(
                event_id=event_id,
                event_date=event_date,
                event_type="narrative",
                title="测试",
                sector="半导体",
                impact_level=2,
                direction="positive",
                confidence=0.8,
                consensus_expectation="",
                source="llm_narrative",
                category_tag="drift",
                evidence_tier="reported",
                source_url=None,
                is_global=False,
                source_news=None,
                affected_sectors="[]",
            )

        rows = [
            _row("old", date(2026, 3, 5)),   # 早于上一交易日（03-06）→ 剔除
            _row("today", date(2026, 3, 9)),
            _row("next", date(2026, 3, 10)),
            _row("far", date(2026, 3, 17)),
        ]
        fake_session = MagicMock()
        fake_session.query.return_value.filter.return_value.all.return_value = rows
        fake_db = MagicMock()
        fake_db.get_session.return_value.__enter__.return_value = fake_session

        builder = CatalystCalendarBuilder()
        with patch("src.storage.DatabaseManager", return_value=fake_db), \
             patch("src.got.catalyst_calendar.GOT_MACRO_CALENDAR_ENABLED", True):
            events = builder._load_active_events(target)

        by_id = {e.event_id: (e.days_to_event, e.event_phase) for e in events}
        self.assertNotIn("old", by_id)
        self.assertEqual(by_id["today"], (0, "landing"))
        self.assertEqual(by_id["next"], (1, "pre_run"))
        self.assertEqual(by_id["far"], (6, "far"))


if __name__ == "__main__":
    unittest.main()
