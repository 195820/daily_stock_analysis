# -*- coding: utf-8 -*-
"""Node 4 v3.0 Phase 3：催化剂日历 v3 匹配 / 富化 / 新建单测。"""

from __future__ import annotations

from datetime import date

from src.got.catalyst_calendar import (
    apply_v3_calendar_events,
    enrich_existing_event,
    match_calendar_event,
)
from src.got.schemas import CatalystEvent


def _v3_event(**overrides):
    base = {
        "cluster_id": "cls:abc",
        "title": "英伟达发布新一代AI芯片",
        "summary": "英伟达发布新一代AI芯片并披露量产计划",
        "event_type": "product",
        "event_bucket": "earnings_breakthrough",
        "magnitude_tier": "L4",
        "direction": "positive",
        "confidence": 0.72,
        "relevance_tier": "direct",
        "board_codes": ["880703"],
        "board_names": {"880703": "半导体"},
        "event_primary_board": "880703",
        "is_scheduled": True,
        "event_date": "2026-12-25",
        "is_quantified": True,
        "schedule_basis": "hard_schedule",
        "horizon_type": "short",
        "is_trend_innovation": True,
        "physical_chain": "AI 芯片 -> 先进封装",
        "consensus_expectation": "市场预期新品",
        "propagation_path": "海外算力 -> 国产供应链",
        "evidence_ids": ["ev1", "ev2"],
        "source_type": "announcement",
        "source_url": "https://example.com/news",
        "published_at": "2026-12-22 10:00:00",
    }
    base.update(overrides)
    return base


class _FakeBuilder:
    def __init__(self, existing=None):
        self.existing = list(existing or [])
        self.loaded_target = None
        self.saved_events = None
        self.saved_target = None
        self.saved_bar_complete = None

    def _load_active_events(self, target_date):
        self.loaded_target = target_date
        return list(self.existing)

    def _save_events(self, events, target_date, bar_complete=True):
        self.saved_events = list(events)
        self.saved_target = target_date
        self.saved_bar_complete = bar_complete


class _RaisingSaveBuilder(_FakeBuilder):
    def _save_events(self, events, target_date, bar_complete=True):
        raise RuntimeError("db down")


class _RaisingLoadBuilder(_FakeBuilder):
    def _load_active_events(self, target_date):
        raise RuntimeError("load down")


def _existing(
    event_id: str = "existing1",
    *,
    title: str = "英伟达发布新一代AI芯片",
    source_news: str | None = "英伟达发布新一代AI芯片",
    sector: str = "半导体",
    direction: str = "negative",
    confidence: float = 0.55,
    source_url: str | None = "https://old.example.com/news",
    matched_evidence_ids: list[str] | None = None,
) -> CatalystEvent:
    return CatalystEvent(
        event_id=event_id,
        event_date=date(2026, 12, 25),
        event_type="narrative",
        title=title,
        sector=sector,
        source="llm_narrative",
        category_tag="drift",
        direction=direction,
        confidence=confidence,
        consensus_expectation="旧预期",
        is_global=False,
        source_news=source_news,
        source_url=source_url,
        evidence_tier="reported",
        affected_sectors=["半导体"],
        matched_evidence_ids=list(matched_evidence_ids or []),
    )


class TestNewNode4EventMapping:
    def test_scheduled_future_board_event_maps_all_fields(self):
        builder = _FakeBuilder()
        summary = apply_v3_calendar_events(
            [_v3_event()],
            target_date=date(2026, 12, 22),
            bar_complete=False,
            existing_events=[],
            builder=builder,
        )

        assert summary["status"] == "ok"
        assert summary["created"] == 1
        assert summary["enriched"] == 0
        assert summary["skipped_existing"] == 0
        assert summary["priced_in_watch"] == []
        assert builder.saved_target == date(2026, 12, 22)
        assert builder.saved_bar_complete is False
        assert len(builder.saved_events) == 1
        event = builder.saved_events[0]

        assert event.event_id == "node4:cls:abc:2026-12-25"
        assert event.event_date == date(2026, 12, 25)
        assert event.source == "node4_event"
        assert event.event_type == "narrative"
        assert event.title == "英伟达发布新一代AI芯片"
        assert event.source_news == "英伟达发布新一代AI芯片"
        assert event.sector == "半导体"
        assert event.affected_sectors == ["半导体"]
        assert event.board_code == "880703"
        assert event.impact_level == 3
        assert event.direction == "positive"
        assert event.confidence == 0.72
        assert event.consensus_expectation == "市场预期新品"
        assert event.category_tag == "drift"
        assert event.evidence_tier == "confirmed"
        assert event.is_global is False
        assert event.source_url == "https://example.com/news"
        assert event.is_scheduled is True
        assert event.is_quantified is True
        assert event.schedule_basis == "hard_schedule"
        assert event.last_matched_cluster_id == "cls:abc"
        assert event.matched_evidence_ids == ["ev1", "ev2"]
        # 运行时标注，不落 ORM
        assert event.event_phase is not None

    def test_representative_title_preferred_for_source_news(self):
        builder = _FakeBuilder()
        apply_v3_calendar_events(
            [_v3_event(titles=["簇代表新闻原标题", "次条标题"])],
            target_date=date(2026, 12, 22),
            existing_events=[],
            builder=builder,
        )
        event = builder.saved_events[0]
        assert event.title == "英伟达发布新一代AI芯片"
        assert event.source_news == "簇代表新闻原标题"

    def test_substantive_macro_policy_maps_to_macro_sector(self):
        builder = _FakeBuilder()
        summary = apply_v3_calendar_events(
            [
                _v3_event(
                    cluster_id="cls:macro",
                    title="国务院部署新一轮产业政策",
                    summary="国务院部署新一轮产业政策，明确支持方向",
                    event_bucket="macro_policy",
                    magnitude_tier="L3",
                    direction="neutral",
                    board_codes=[],
                    board_names={},
                    event_primary_board="",
                    consensus_expectation="",
                    source_type="gov",
                    source_url="",
                    event_date="2026-12-28",
                )
            ],
            target_date=date(2026, 12, 22),
            existing_events=[],
            builder=builder,
        )
        assert summary["created"] == 1
        event = builder.saved_events[0]
        assert event.event_id == "node4:cls:macro:2026-12-28"
        assert event.event_type == "macro"
        assert event.sector == "宏观"
        assert event.affected_sectors == []
        assert event.board_code is None
        assert event.impact_level == 2
        assert event.direction == "binary"
        assert event.category_tag == "binary"
        assert event.evidence_tier == "confirmed"
        assert event.consensus_expectation == "国务院部署新一轮产业政策"
        assert event.source_url is None

    def test_global_tech_maps_to_global_event(self):
        builder = _FakeBuilder()
        apply_v3_calendar_events(
            [
                _v3_event(
                    cluster_id="cls:global",
                    title="OpenAI 发布 GPT-Ada",
                    event_bucket="supply_shock",
                    source_type="global_tech",
                    event_date="2026-12-24",
                )
            ],
            target_date=date(2026, 12, 22),
            existing_events=[],
            builder=builder,
        )
        event = builder.saved_events[0]
        assert event.event_type == "global"
        assert event.is_global is True
        assert event.evidence_tier == "confirmed"

    def test_non_official_source_is_reported_and_policy_title_binary(self):
        builder = _FakeBuilder()
        apply_v3_calendar_events(
            [
                _v3_event(
                    cluster_id="cls:press",
                    title="工信部召开新闻发布会介绍产业政策",
                    event_bucket="supply_shock",
                    source_type="cls",
                    event_date="2026-12-24",
                )
            ],
            target_date=date(2026, 12, 22),
            existing_events=[],
            builder=builder,
        )
        event = builder.saved_events[0]
        assert event.evidence_tier == "reported"
        assert event.category_tag == "binary"

    def test_magnitude_mapping_lower_tiers(self):
        for tier, expected_impact in (("L3", 2), ("L2", 1), ("L1", 1)):
            builder = _FakeBuilder()
            apply_v3_calendar_events(
                [_v3_event(cluster_id=f"cls:{tier}", magnitude_tier=tier)],
                target_date=date(2026, 12, 22),
                existing_events=[],
                builder=builder,
            )
            assert builder.saved_events[0].impact_level == expected_impact


class TestAdmissionFilters:
    def test_past_or_missing_event_date_is_skipped(self):
        for event_date in ("2026-12-22", "2026-12-21", None, "not-a-date", ""):
            builder = _FakeBuilder()
            summary = apply_v3_calendar_events(
                [_v3_event(event_date=event_date)],
                target_date=date(2026, 12, 22),
                existing_events=[],
                builder=builder,
            )
            assert summary["created"] == 0
            assert summary["skipped_no_future_date"] == 1
            assert builder.saved_events is None

    def test_macro_only_rejected_from_new_rows(self):
        builder = _FakeBuilder()
        summary = apply_v3_calendar_events(
            [
                _v3_event(
                    relevance_tier="macro_only",
                    title="养老金适当提高",
                    event_bucket="macro_policy",
                    magnitude_tier="L4",
                    board_codes=[],
                    board_names={},
                )
            ],
            target_date=date(2026, 12, 22),
            existing_events=[],
            builder=builder,
        )
        assert summary["created"] == 0
        assert summary["skipped_macro_only"] == 1
        assert builder.saved_events is None

    def test_unscheduled_event_ignored(self):
        builder = _FakeBuilder()
        summary = apply_v3_calendar_events(
            [_v3_event(cluster_id="cls:instant", is_scheduled=False)],
            target_date=date(2026, 12, 22),
            existing_events=[],
            builder=builder,
        )
        assert summary["created"] == 0
        assert summary["skipped_macro_only"] == 0
        assert summary["skipped_no_future_date"] == 0
        assert builder.saved_events is None

    def test_no_board_non_substantive_macro_not_created(self):
        cases = [
            {"event_bucket": "supply_shock", "magnitude_tier": "L4"},
            {"event_bucket": "macro_policy", "magnitude_tier": "L2"},
            {"event_bucket": "macro_policy", "magnitude_tier": "L1"},
        ]
        for overrides in cases:
            builder = _FakeBuilder()
            summary = apply_v3_calendar_events(
                [
                    _v3_event(
                        board_codes=[],
                        board_names={},
                        event_primary_board="",
                        **overrides,
                    )
                ],
                target_date=date(2026, 12, 22),
                existing_events=[],
                builder=builder,
            )
            assert summary["created"] == 0
            assert builder.saved_events is None

    def test_substantive_macro_l4_created(self):
        builder = _FakeBuilder()
        summary = apply_v3_calendar_events(
            [
                _v3_event(
                    cluster_id="cls:macro4",
                    event_bucket="macro_policy",
                    magnitude_tier="L4",
                    board_codes=[],
                    board_names={},
                    event_primary_board="",
                )
            ],
            target_date=date(2026, 12, 22),
            existing_events=[],
            builder=builder,
        )
        assert summary["created"] == 1
        assert builder.saved_events[0].impact_level == 3


class TestExistingMatchAndEnrichment:
    def test_match_existing_no_duplicate_and_enrich_max_confidence(self):
        existing = _existing(confidence=0.55)
        builder = _FakeBuilder()
        summary = apply_v3_calendar_events(
            [_v3_event(confidence=0.9, source_url="https://new.example.com/news", evidence_ids=["evx"])],
            target_date=date(2026, 12, 22),
            existing_events=[existing],
            builder=builder,
        )

        assert summary["created"] == 0
        assert summary["enriched"] == 1
        assert summary["skipped_existing"] == 1
        assert len(builder.saved_events) == 1
        enriched = builder.saved_events[0]
        assert enriched.event_id == existing.event_id
        assert enriched.event_date == existing.event_date
        assert enriched.sector == "半导体"
        assert enriched.direction == "negative"  # 保持既有方向
        assert enriched.confidence == 0.9
        assert enriched.title == existing.title
        assert enriched.source_news == "英伟达发布新一代AI芯片"
        assert enriched.source_url == "https://new.example.com/news"
        assert enriched.last_matched_cluster_id == "cls:abc"
        assert enriched.matched_evidence_ids == ["evx"]
        assert enriched.is_scheduled is True
        assert enriched.is_quantified is True
        assert enriched.schedule_basis == "hard_schedule"
        # 原对象不被就地修改
        assert existing.confidence == 0.55

    def test_enrichment_does_not_lower_existing_confidence(self):
        existing = _existing(confidence=0.95)
        builder = _FakeBuilder()
        apply_v3_calendar_events(
            [_v3_event(confidence=0.4)],
            target_date=date(2026, 12, 22),
            existing_events=[existing],
            builder=builder,
        )
        assert builder.saved_events[0].confidence == 0.95

    def test_enrich_empty_title_and_absent_url_preserve_existing(self):
        existing = _existing(
            source_news="旧来源标题",
            source_url="https://old.example.com/news",
            matched_evidence_ids=["old-ev"],
        )
        enriched = enrich_existing_event(
            existing,
            {
                "cluster_id": "cls:new",
                "title": "",
                "source_url": "",
                "confidence": 0.6,
                "evidence_ids": None,
            },
        )
        assert enriched.source_news == "旧来源标题"
        assert enriched.source_url == "https://old.example.com/news"
        assert enriched.confidence == 0.6
        assert enriched.matched_evidence_ids == ["old-ev"]
        assert enriched.last_matched_cluster_id == "cls:new"
        # is_scheduled 未提供时不覆写
        assert enriched.is_scheduled is False

    def test_loader_builder_used_when_existing_events_not_given(self):
        existing = _existing()
        builder = _FakeBuilder(existing=[existing])
        summary = apply_v3_calendar_events(
            [_v3_event(confidence=0.8)],
            target_date=date(2026, 12, 22),
            builder=builder,
        )
        assert builder.loaded_target == date(2026, 12, 22)
        assert summary["created"] == 0
        assert summary["enriched"] == 1
        assert builder.saved_events[0].event_id == existing.event_id


class TestPricedInWatch:
    def test_landing_scheduled_event_traced_and_not_created(self):
        builder = _FakeBuilder()
        landing = _v3_event(
            cluster_id="cls:land",
            title="财报发布日",
            event_date="2026-12-22",
        )
        future = _v3_event(
            cluster_id="cls:future",
            title="未来产能落地",
            event_date="2026-12-25",
        )
        summary = apply_v3_calendar_events(
            [landing, future],
            target_date=date(2026, 12, 22),
            existing_events=[],
            builder=builder,
        )
        assert summary["priced_in_watch"] == [
            {
                "cluster_id": "cls:land",
                "event_date": "2026-12-22",
                "event_phase": "landing",
            }
        ]
        assert summary["skipped_no_future_date"] == 1
        assert summary["created"] == 1
        assert builder.saved_events[0].event_id == "node4:cls:future:2026-12-25"


class TestMatchCalendarEvent:
    def test_embedding_cosine_match(self):
        existing = _existing(event_id="e1", title="无关标题", source_news="无关来源")
        matched = match_calendar_event(
            "完全无关文本",
            [existing],
            cluster_embedding=[1.0, 0.0],
            event_embeddings={"e1": [0.95, 0.05]},
        )
        assert matched is existing

    def test_embedding_cosine_below_threshold_no_match(self):
        existing = _existing(event_id="e1", title="央行降准", source_news="央行降准")
        matched = match_calendar_event(
            "央行降准",
            [existing],
            cluster_embedding=[1.0, 0.0],
            event_embeddings={"e1": [0.0, 1.0]},
        )
        assert matched is None

    def test_jaccard_fallback_when_embeddings_unavailable(self):
        existing = _existing(
            event_id="e1",
            title="无关标题",
            source_news="央行宣布降准0.5个百分点",
        )
        matched = match_calendar_event(
            "央行宣布降准0.5个百分点",
            [existing],
            cluster_embedding=None,
            event_embeddings=None,
        )
        assert matched is existing

    def test_jaccard_below_threshold_no_match(self):
        existing = _existing(
            event_id="e1",
            title="完全无关事件",
            source_news="某公司发布季度财报",
        )
        matched = match_calendar_event("央行宣布降准", [existing])
        assert matched is None

    def test_text_fallback_uses_title_and_sector_when_source_news_empty(self):
        existing = _existing(
            event_id="e1",
            title="央行宣布降准",
            source_news=None,
            sector="银行",
        )
        matched = match_calendar_event("央行宣布降准 银行", [existing])
        assert matched is existing

    def test_source_news_takes_precedence_over_title_sector(self):
        existing = _existing(
            event_id="e1",
            title="央行宣布降准",
            source_news="完全不同的另一条事件标题",
            sector="银行",
        )
        matched = match_calendar_event("央行宣布降准 银行", [existing])
        assert matched is None


class TestFailOpen:
    def test_save_error_returns_degraded_summary(self):
        builder = _RaisingSaveBuilder()
        summary = apply_v3_calendar_events(
            [_v3_event()],
            target_date=date(2026, 12, 22),
            existing_events=[],
            builder=builder,
        )
        assert summary["status"] == "degraded"
        assert summary["created"] == 1

    def test_load_error_returns_degraded_summary(self):
        builder = _RaisingLoadBuilder()
        summary = apply_v3_calendar_events(
            [_v3_event()],
            target_date=date(2026, 12, 22),
            builder=builder,
        )
        assert summary["status"] == "degraded"
        assert summary["created"] == 0
