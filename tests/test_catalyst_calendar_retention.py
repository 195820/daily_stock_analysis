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
    is_scheduled: bool = False,
    is_quantified: bool = False,
    schedule_basis: str = "",
    last_matched_cluster_id: str | None = None,
    matched_evidence_ids: list[str] | None = None,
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
        is_scheduled=is_scheduled,
        is_quantified=is_quantified,
        schedule_basis=schedule_basis,
        last_matched_cluster_id=last_matched_cluster_id,
        matched_evidence_ids=list(matched_evidence_ids or []),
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
        is_scheduled=record.is_scheduled,
        is_quantified=record.is_quantified,
        schedule_basis=record.schedule_basis,
        last_matched_cluster_id=record.last_matched_cluster_id,
        matched_evidence_ids=record.matched_evidence_ids,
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


class TestV3ContractColumns:
    _NEW_FIELDS = (
        "is_scheduled",
        "is_quantified",
        "schedule_basis",
        "last_matched_cluster_id",
        "matched_evidence_ids",
    )

    def test_insert_branch_persists_five_columns_and_round_trips(self):
        anchor = date(2026, 3, 9)
        event = _event(
            "v3-1",
            date(2026, 3, 10),
            is_scheduled=True,
            is_quantified=True,
            schedule_basis="hard_schedule",
            last_matched_cluster_id="cls:abc",
            matched_evidence_ids=["ev1", "ev2"],
        )
        record = _capture_saved_records([event], anchor)[0]
        assert record.is_scheduled is True
        assert record.is_quantified is True
        assert record.schedule_basis == "hard_schedule"
        assert record.last_matched_cluster_id == "cls:abc"
        assert record.matched_evidence_ids == '["ev1", "ev2"]'
        # INSERT 设定到期日（既有行为不变）
        assert record.expires_at == date(2026, 3, 23)

        row = _row_from_record(record)
        loaded = _load_rows([row], date(2026, 3, 10))
        assert len(loaded) == 1
        got = loaded[0]
        assert got.is_scheduled is True
        assert got.is_quantified is True
        assert got.schedule_basis == "hard_schedule"
        assert got.last_matched_cluster_id == "cls:abc"
        assert got.matched_evidence_ids == ["ev1", "ev2"]
        # event_phase / days_to_event 仅运行时标注，不落 ORM
        assert got.days_to_event == 0
        assert got.event_phase == "landing"

    def test_update_branch_writes_five_columns_and_preserves_expires_at(self):
        existing = MagicMock()
        existing.expires_at = date(2026, 3, 20)
        fake_session = MagicMock()
        fake_session.query.return_value.filter.return_value.first.return_value = existing
        fake_db = MagicMock()
        fake_db.get_session.return_value.__enter__.return_value = fake_session
        event = _event(
            "v3-upd",
            date(2026, 3, 9),
            is_scheduled=True,
            is_quantified=False,
            schedule_basis="llm_narrative",
            last_matched_cluster_id="cls:upd",
            matched_evidence_ids=["ev9"],
        )
        with patch("src.storage.DatabaseManager", return_value=fake_db), \
             patch("src.got.catalyst_realization.CatalystRealizationTracker"):
            CatalystCalendarBuilder()._save_events([event], date(2026, 3, 9))

        assert existing.is_scheduled is True
        assert existing.is_quantified is False
        assert existing.schedule_basis == "llm_narrative"
        assert existing.last_matched_cluster_id == "cls:upd"
        assert existing.matched_evidence_ids == '["ev9"]'
        assert existing.expires_at == date(2026, 3, 20)  # UPDATE 不续期

    def test_load_legacy_row_missing_new_columns_uses_defaults(self):
        anchor = date(2026, 3, 9)
        record = _capture_saved_records([_event("legacy", date(2026, 3, 9))], anchor)[0]
        full_row = _row_from_record(record)
        legacy_fields = {
            key: value
            for key, value in vars(full_row).items()
            if key not in self._NEW_FIELDS
        }
        loaded = _load_rows([SimpleNamespace(**legacy_fields)], date(2026, 3, 10))
        assert len(loaded) == 1
        got = loaded[0]
        assert got.is_scheduled is False
        assert got.is_quantified is False
        assert got.schedule_basis == ""
        assert got.last_matched_cluster_id is None
        assert got.matched_evidence_ids == []

    def test_runtime_timing_columns_not_in_orm(self):
        from src.storage import CatalystEventRecord

        columns = set(CatalystEventRecord.__table__.columns.keys())
        assert "event_phase" not in columns
        assert "days_to_event" not in columns
        for field in self._NEW_FIELDS:
            assert field in columns


class TestCleanupNode4EventWhitelist:
    def _cleanup(self, events, target: date):
        builder = CatalystCalendarBuilder()
        fake_session = MagicMock()
        fake_session.query.return_value.filter.return_value.delete.return_value = 0
        fake_db = MagicMock()
        fake_db.get_session.return_value.__enter__.return_value = fake_session
        with patch("src.storage.DatabaseManager", return_value=fake_db), \
             patch("src.got.catalyst_calendar.GOT_MACRO_CALENDAR_ENABLED", True):
            builder._cleanup_stale_events(events, target)
        return fake_session

    def _expressions(self, session) -> list[str]:
        return [
            str(call.args[0].compile(compile_kwargs={"literal_binds": True}))
            for call in session.query.return_value.filter.call_args_list
        ]

    def test_stale_delete_excludes_node4_event_but_keeps_other_sources(self):
        kept = CatalystEvent(
            event_id="n1",
            event_date=date(2026, 10, 23),
            event_type="narrative",
            title="测试",
            sector="券商",
            source="llm_narrative",
        )
        session = self._cleanup([kept], date(2026, 10, 21))
        expressions = self._expressions(session)
        assert len(expressions) == 2  # 过期清理 + 残留清理
        expired_expr, stale_expr = expressions
        # 过期删除不按 source 过滤：node4_event 仅按 expires_at 淘汰
        assert "expires_at" in expired_expr
        assert "source" not in expired_expr
        assert "node4_event" not in stale_expr
        assert "global_map" in stale_expr
        assert "global_manual" in stale_expr

    def test_node4_event_only_day_does_not_crash_or_target_node4(self):
        node4 = CatalystEvent(
            event_id="node4:cls:abc:2026-10-25",
            event_date=date(2026, 10, 25),
            event_type="narrative",
            title="OpenAI GPT-Ada 发布",
            sector="半导体",
            source="node4_event",
            is_scheduled=True,
        )
        session = self._cleanup([node4], date(2026, 10, 21))
        expressions = self._expressions(session)
        assert len(expressions) == 2
        assert all("node4_event" not in expr for expr in expressions[1:])

    def test_empty_events_cleanup_is_safe(self):
        session = self._cleanup([], date(2026, 10, 21))
        expressions = self._expressions(session)
        assert len(expressions) == 1  # 仅过期清理，跳过残留清理
        assert "expires_at" in expressions[0]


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
