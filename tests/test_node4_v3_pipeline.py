# -*- coding: utf-8 -*-
"""Node 4 v3.0 pipeline orchestration regression tests."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from src.got.node4 import v3_pipeline
from src.got.nodes.news_analysis import NewsAnalysisNode
from src.got.schemas import CatalystCalendar, DataQuality

DAY = date(2026, 12, 22)


class FakeVocab:
    def __init__(self):
        names = {
            "880703": "人形机器人",
            "880706": "创新药",
            "880312": "石油加工",
            "880710": "种业",
            "880361": "种植业",
            "880675": "减速器",
            "880409": "电器连锁",
        }
        self.by_code = {
            code: SimpleNamespace(code=code, name=name, aliases=())
            for code, name in names.items()
        }
        self.entries = list(self.by_code.values())
        self.status = {"status": "ok", "boards": len(self.entries)}
        self.by_name = {entry.name: entry for entry in self.entries}

    def resolve(self, ref):
        text = str(ref or "").strip()
        return self.by_code.get(text) or self.by_name.get(text)


def _raw_item(title, source="cls", published="2026-12-22 05:00:00"):
    return {
        "title": title,
        "snippet": "正文" * 10,
        "source": source,
        "source_type": "cls",
        "url": "",
        "published_at": published,
        "published_date": published,
        "raw_key": f"k:{title}",
        "is_digest": False,
    }


def _cluster(cid, title):
    item = _raw_item(title)
    return {
        "cluster_id": cid,
        "representative": item,
        "members": [item],
        "centroid": None,
        "sources_seen": ["cls"],
        "first_seen_date": DAY.isoformat(),
        "last_seen_date": DAY.isoformat(),
        "mentions_6h": 1,
        "mentions_7d": 1,
        "unique_sources": 1,
        "noise_penalty": 1.0,
        "burst_score": 0.2,
        "burst_ratio": 0.5,
        "rep_score": 1.0,
        "prototype_candidates": [],
        "admission_tier": "P2",
        "registry_matched": False,
    }


def _event(
    cid,
    title,
    *,
    boards=(),
    relevance="direct",
    bucket="earnings_breakthrough",
    magnitude="L4",
    confidence=0.62,
    direction="positive",
    primary="",
    **extra,
):
    event = {
        "event_id": f"ev:{cid}",
        "cluster_id": cid,
        "title": title,
        "summary": f"{title} 摘要",
        "event_type": "industry",
        "event_bucket": bucket,
        "direction": direction,
        "confidence": confidence,
        "magnitude_tier": magnitude,
        "relevance_tier": relevance,
        "board_codes": list(boards),
        "primary_board": primary or (boards[0] if boards else None),
        "novelty_type": "first_seen",
        "economic_driver": "demand",
        "driver_layer": "fundamental",
        "pricing_horizon": "short_term",
        "is_scheduled": False,
        "event_date": None,
        "schedule_basis": None,
        "is_quantified": False,
        "horizon_type": "short_term",
        "is_trend_innovation": False,
        "physical_chain": "上游→下游",
        "core_carrier": True,
        "evidence_ids": [f"k:{title}"],
        "consensus_expectation": "",
        "propagation_path": "技术突破→订单",
        "stock_code": "",
        "stock_name": "",
        "affected_stocks": [],
        "source_type": "cls",
        "source_url": "",
        "published_at": "2026-12-22 05:00:00",
    }
    event.update(extra)
    return event


class _FakeCalendarBuilder:
    def __init__(self, *args, **kwargs):
        self.got_runtime = kwargs.get("got_runtime")
        self.saved = []

    async def build_calendar(self, target_date=None, bar_complete=True, force_full=False):
        return CatalystCalendar(
            status="normal",
            target_date=target_date,
            window_days=14,
            events=[],
            last_full_refresh=target_date,
            refresh_mode="incremental",
            total_trading_days_since_refresh=0,
        )

    def _load_active_events(self, target_date):
        return []

    def _save_events(self, events, target_date, bar_complete=True):
        self.saved = list(events)


def _run_pipeline(monkeypatch, tmp_path):
    raw_items = [
        _raw_item("OpenAI GPT-Ada 灵巧操作发布"),
        _raw_item("创新药首发定价机制落地"),
        _raw_item("明年养老金将适当提高"),
    ]
    clusters = [
        _cluster("cls:c1", "OpenAI GPT-Ada 灵巧操作发布"),
        _cluster("cls:c2", "创新药首发定价机制落地"),
        _cluster("cls:c3", "石油加工供给收缩"),
        _cluster("cls:c4", "种业政策催化"),
        _cluster("cls:c5", "宏观政策定调"),
        _cluster("cls:c6", "明年养老金将适当提高"),
        _cluster("cls:c7", "机器人减速器慢变量"),
        _cluster("cls:c8", "种植业灾害供给"),
    ]
    deepread_events = [
        _event("cls:c1", "OpenAI GPT-Ada 灵巧操作发布", boards=("880703",), confidence=0.62),
        _event("cls:c2", "创新药首发定价机制落地", boards=("880706",), bucket="earnings_breakthrough", magnitude="L4", confidence=0.72),
        _event("cls:c3", "石油加工供给收缩", boards=("880312",), bucket="supply_shock", magnitude="L2", confidence=0.65),
        _event("cls:c4", "种业政策催化", boards=("880710",), bucket="supply_shock", magnitude="L2", confidence=0.70),
        _event("cls:c5", "宏观政策定调", boards=(), bucket="macro_policy", magnitude="L3", confidence=0.80, primary=None),
        _event("cls:c6", "明年养老金将适当提高", boards=(), relevance="macro_only", bucket="macro_policy", magnitude="L1", confidence=0.55),
        _event("cls:c7", "机器人减速器慢变量", boards=("880675",), relevance="indirect_1hop", bucket="earnings_breakthrough", magnitude="L2", confidence=0.70),
        _event("cls:c8", "种植业灾害供给", boards=("880361",), bucket="supply_shock", magnitude="L1", confidence=0.60),
    ]
    node = NewsAnalysisNode(use_mock=False)

    async def _fetch_news(skip_sources=(), include_intelligence=True):
        return list(raw_items), list(raw_items), DataQuality()

    node._fetch_news = _fetch_news
    persisted: list[list[dict]] = []
    node._persist_raw_news = lambda pool, *, as_of=None: (persisted.append(list(pool)) or len(pool), 0)
    node._write_attention_shadow = lambda: None
    saved_major: list[list] = []
    node._save_events_to_db = lambda events, raw, *, as_of=None: saved_major.append(list(events))

    monkeypatch.setattr(v3_pipeline, "TRACE_DIR", tmp_path / "got_daily")
    monkeypatch.setattr(v3_pipeline, "_fetch_global_tech_items", lambda: [])
    monkeypatch.setattr(v3_pipeline, "load_board_vocabulary", lambda as_of=None: FakeVocab())
    monkeypatch.setattr(v3_pipeline, "load_board_prototypes", lambda: {})
    window_calls = []
    monkeypatch.setattr(
        v3_pipeline,
        "load_raw_news_window",
        lambda start, end: (window_calls.append((start, end)) or list(raw_items)),
    )
    monkeypatch.setattr(v3_pipeline, "embed_cluster_items", lambda items, **kw: ({}, {"cache_hits": 0, "misses": 0}))
    monkeypatch.setattr(v3_pipeline, "cluster_items", lambda items, vectors_by_raw_key=None: list(clusters))
    monkeypatch.setattr(v3_pipeline, "merge_with_registry", lambda cs, as_of=None: list(cs))
    monkeypatch.setattr(v3_pipeline, "write_cluster_ids", lambda cs: len(cs))
    monkeypatch.setattr(v3_pipeline, "compute_burst_scores", lambda cs, **kw: {})
    monkeypatch.setattr(v3_pipeline, "prototype_recall_for_clusters", lambda *a, **kw: None)
    monkeypatch.setattr(
        v3_pipeline,
        "rank_deepread_pool",
        lambda cs, **kw: (
            list(cs),
            {
                "deepread_overflow": 0,
                "total_clusters": len(cs),
                "selected_count": len(cs),
                "max_pool": 48,
                "holding_primary_board_coverage": {
                    "positions_total": 1,
                    "primary_board_present": 1,
                    "coverage": 1.0,
                },
                "tier_counts": {"P1": 0, "P2": 8, "P3": 0, "P4": 0},
            },
        ),
    )
    monkeypatch.setattr(v3_pipeline, "backfill_cluster_snippets", lambda *a, **kw: {"attempted": 0, "filled": 0})
    monkeypatch.setattr(
        v3_pipeline,
        "run_deepread_waves",
        lambda clusters, proto_map, llm, *, as_of=None, **kw: (
            list(deepread_events),
            {
                "batches_total": 1,
                "batches_run": 1,
                "waves": 1,
                "batch_timeouts": 0,
                "parse_failures": 0,
                "output_events": len(deepread_events),
            },
        ),
    )
    monkeypatch.setattr(v3_pipeline, "load_supply_snapshot", lambda as_of: ({}, {"source": "missing", "tradability_day_change_coverage": 0.0, "ma60_coverage": 0.0}))
    monkeypatch.setattr(v3_pipeline, "_load_ledger_rows_30d", lambda as_of: [])
    monkeypatch.setattr(v3_pipeline, "_load_active_calendar_events", lambda as_of: [])

    def _novelty(cluster, *, as_of=None, **kw):
        if cluster.get("cluster_id") == "cls:c8":
            return 0.25, "stale", {"age_days": 5}
        return 1.0, "first_seen", {"age_days": 0}

    monkeypatch.setattr(v3_pipeline, "compute_novelty", _novelty)
    monkeypatch.setattr(v3_pipeline, "build_announcement_feed", lambda as_of, vocab, enabled=True: ([], "ok"))
    monkeypatch.setattr(
        v3_pipeline,
        "build_commodity_events",
        lambda as_of, vocab, enabled=True, threshold_pct=3.0, detail_sink=None: ([], "ok"),
    )
    mounted: list[tuple[str, list]] = []
    monkeypatch.setattr(v3_pipeline, "mount_events", lambda events, vocab, day, *, event_kind="bucket_event", **kw: mounted.append((event_kind, list(events))) or {})
    monkeypatch.setattr(v3_pipeline, "load_board_metrics", lambda as_of, vocab: {})
    monkeypatch.setattr(v3_pipeline, "load_stock_identity", lambda as_of: ({}, {}))
    monkeypatch.setattr(v3_pipeline, "_load_watchlist", lambda: [])
    negative_calls = []

    def _classify(events, ctx, vocab, metrics, *, as_of, watchlist=None, stock_name_index=None, stock_boards=None, trace=None):
        negative_calls.append(list(events))
        if isinstance(trace, dict):
            trace["trigger_board_fallback_count"] = 2
        alert = {
            "alert_id": "neg:20261222:0001",
            "alert_scope": "leader_spillover",
            "impact_scope": "company",
            "board_code": "880409",
            "board_codes": ["880409"],
            "board_name": "电器连锁",
            "stock_code": "002024",
            "stock_name": "ST易购",
            "event_type": "credit",
            "confidence": 0.86,
            "spillover_reason": "top3_leader",
            "summary": "ST易购负面告警",
            "evidence_ids": ["ann:1"],
            "source_channel": "structured_announcement",
            "direction": "negative",
            "title": "ST易购被实施退市风险警示",
        }
        return [alert], [], {
            "holding_direct": 0,
            "sector_wide": 0,
            "leader_spillover": 1,
            "suppressed_to_ledger": 0,
        }

    monkeypatch.setattr(v3_pipeline, "classify_negative_alerts", _classify)
    monkeypatch.setattr(v3_pipeline, "fermenting_clusters", lambda *a, **kw: [])
    monkeypatch.setattr(v3_pipeline, "ledger_total_items", lambda *a, **kw: 10)
    radar_calls = []

    def _slow_burn(events, *, as_of):
        radar_calls.extend(list(events))
        return [
            {
                "cluster_id": "cls:c7",
                "title": "机器人减速器慢变量",
                "status": "warming_up",
                "observed_trading_days": 1,
                "slope_14d": None,
            }
        ]

    monkeypatch.setattr(v3_pipeline, "update_slow_burn_radar", _slow_burn)
    monkeypatch.setattr(
        v3_pipeline,
        "build_commodity_snapshot",
        lambda *a, **kw: {
            "status": "ok",
            "commodities": {"RB": {"change_pct_5d": 1.0}},
            "alerts": [],
            "coverage": {"commodities_with_sigma": 1, "total": 1},
        },
    )
    import src.got.catalyst_calendar as cal

    calendar_calls = []

    class _Builder(_FakeCalendarBuilder):
        pass

    def _apply(events, *, target_date, bar_complete=True, existing_events=None, builder=None):
        calendar_calls.extend(list(events))
        return {"status": "ok", "created": 0, "enriched": 0, "skipped_existing": 0, "skipped_macro_only": 0, "skipped_no_future_date": 0, "priced_in_watch": []}

    monkeypatch.setattr(cal, "CatalystCalendarBuilder", _Builder)
    monkeypatch.setattr(cal, "apply_v3_calendar_events", _apply)

    ctx = asyncio.run(v3_pipeline.run_v3(node, bar_complete=True, as_of=DAY, holdings_context=None))
    return ctx, {
        "clusters": clusters,
        "deepread_events": deepread_events,
        "persisted": persisted,
        "window_calls": window_calls,
        "mounted": mounted,
        "negative_calls": negative_calls,
        "radar_calls": radar_calls,
        "calendar_calls": calendar_calls,
        "saved_major": saved_major,
        "tmp_path": tmp_path,
    }


def test_v3_pipeline_outputs_tracks_macro_only_and_raw_confidence(monkeypatch, tmp_path):
    ctx, captures = _run_pipeline(monkeypatch, tmp_path)

    # 显式 72h UTC 窗口（13:30 Asia/Shanghai → UTC-naive）
    assert captures["window_calls"][0] == (
        "2026-12-19 05:30:00",
        "2026-12-22 05:30:00",
    )
    assert captures["persisted"] and len(captures["persisted"][0]) == 3

    # board_events: 直接事件 + supply_shock 保底，confidence 保持原始值，独立 priority 字段
    assert set(ctx.board_events) == {"880703", "880706", "880312", "880710", "880361"}
    gpt = next(row for row in ctx.board_events["880703"] if "GPT-Ada" in row["title"])
    assert gpt["confidence"] == pytest.approx(0.62)  # 无下限抬升
    assert gpt["v3_priority_score"] == pytest.approx(1.0)
    assert [row["confidence"] for row in ctx.board_events["880312"]] == pytest.approx([0.65])
    assert gpt["board_code"] == "880703"
    assert gpt["board_name"] == "人形机器人"
    assert gpt["novelty_type"] and gpt["economic_driver"] and gpt["driver_layer"] and gpt["pricing_horizon"]

    # supply_shock 保底：c8(L1+stale=0.0375) 低于阈值仍进入且不改标签
    c8_row = ctx.board_events["880361"][0]
    assert c8_row["event_bucket"] == "supply_shock"
    assert c8_row["v3_priority_score"] == pytest.approx(0.0375)
    assert ctx.node4_v3_meta["supply_shock"]["supply_shock_selected"] == 3
    assert ctx.node4_v3_meta["supply_shock"]["supply_shock_shortfall"] == 1
    assert ctx.node4_v3_meta["supply_shock"]["supply_shock_added"] == 1

    # macro_only 泛宏观表态仅进 trace/排除口径，不入 board_events / ledger / calendar
    assert ctx.macro_only_cluster_ids == ["cls:c6"]
    assert "明年养老金将适当提高" in ctx.macro_only_normalized_titles
    assert not any(
        "养老金" in str(row.get("title"))
        for rows in ctx.board_events.values() for row in rows
    )
    ledger_events = [
        event for kind, events in captures["mounted"] if kind == "bucket_event"
        for event in events
    ]
    assert all("养老金" not in str(event.get("title")) for event in ledger_events)
    assert all("养老金" not in str(event.get("title")) for event in captures["calendar_calls"])

    # macro_events 仅 L3/L4 实质宏观，major_events 合并 board/macro/alerts
    assert [ev["title"] for ev in ctx.macro_events] == ["宏观政策定调"]
    assert len(ctx.major_events) == 7
    assert any("ST易购" in ev.title for ev in ctx.major_events)

    # fast_catalysts / 慢变量 / 商品锚 / 诊断 / trace
    assert len(ctx.fast_catalysts) == 4
    assert ctx.fast_catalysts[0]["cluster_id"] == "cls:c1"
    assert all(row["v3_priority_score"] >= 0.18 for row in ctx.fast_catalysts)
    assert ctx.slow_burn_radar[0]["cluster_id"] == "cls:c7"
    assert [e["cluster_id"] for e in captures["radar_calls"]] == ["cls:c7"]
    assert ctx.commodity_snapshot["status"] == "ok"
    assert "global_tech" in ctx.feed_diagnostics
    assert ctx.node4_v3_meta["negative"]["trigger_board_fallback_count"] == 2
    assert ctx.node4_v3_meta["holding_primary_board_coverage"]["coverage"] == 1.0
    assert ctx.node4_v2_meta and isinstance(ctx.node4_v2_meta, dict)

    trace_path = tmp_path / "got_daily" / "20261222" / "node4_v3_trace.json"
    assert trace_path.exists()
    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    assert trace["macro_only_cluster_ids"] == ["cls:c6"]
    assert trace["board_events_boards"] == sorted(ctx.board_events)
    assert trace["slow_burn_radar"][0]["cluster_id"] == "cls:c7"


def test_v3_pipeline_handles_empty_window_fail_open(monkeypatch, tmp_path):
    node = NewsAnalysisNode(use_mock=False)

    async def _fetch_news(skip_sources=(), include_intelligence=True):
        return [], [], DataQuality()

    node._fetch_news = _fetch_news
    node._persist_raw_news = lambda pool, *, as_of=None: (0, 0)
    node._write_attention_shadow = lambda: None
    node._save_events_to_db = lambda events, raw, *, as_of=None: None
    monkeypatch.setattr(v3_pipeline, "TRACE_DIR", tmp_path / "got_daily")
    monkeypatch.setattr(v3_pipeline, "_fetch_global_tech_items", lambda: [])
    monkeypatch.setattr(v3_pipeline, "load_raw_news_window", lambda start, end: [])
    monkeypatch.setattr(v3_pipeline, "load_board_vocabulary", lambda as_of=None: FakeVocab())
    monkeypatch.setattr(v3_pipeline, "load_board_prototypes", lambda: {})
    monkeypatch.setattr(v3_pipeline, "embed_cluster_items", lambda items, **kw: ({}, {}))
    monkeypatch.setattr(v3_pipeline, "cluster_items", lambda items, vectors_by_raw_key=None: [])
    monkeypatch.setattr(v3_pipeline, "merge_with_registry", lambda cs, as_of=None: [])
    monkeypatch.setattr(v3_pipeline, "write_cluster_ids", lambda cs: 0)
    monkeypatch.setattr(v3_pipeline, "compute_burst_scores", lambda cs, **kw: {})
    monkeypatch.setattr(v3_pipeline, "prototype_recall_for_clusters", lambda *a, **kw: None)
    monkeypatch.setattr(v3_pipeline, "rank_deepread_pool", lambda cs, **kw: ([], {"total_clusters": 0, "selected_count": 0, "deepread_overflow": 0}))
    monkeypatch.setattr(v3_pipeline, "run_deepread_waves", lambda *a, **kw: ([], {"batches_total": 0, "output_events": 0}))
    monkeypatch.setattr(v3_pipeline, "load_supply_snapshot", lambda as_of: ({}, {}))
    monkeypatch.setattr(v3_pipeline, "_load_ledger_rows_30d", lambda as_of: [])
    monkeypatch.setattr(v3_pipeline, "_load_active_calendar_events", lambda as_of: [])
    monkeypatch.setattr(v3_pipeline, "build_announcement_feed", lambda *a, **kw: ([], "ok"))
    monkeypatch.setattr(v3_pipeline, "build_commodity_events", lambda *a, **kw: ([], "ok"))
    monkeypatch.setattr(v3_pipeline, "mount_events", lambda *a, **kw: {})
    monkeypatch.setattr(v3_pipeline, "load_board_metrics", lambda *a, **kw: {})
    monkeypatch.setattr(v3_pipeline, "load_stock_identity", lambda *a, **kw: ({}, {}))
    monkeypatch.setattr(v3_pipeline, "_load_watchlist", lambda: [])
    monkeypatch.setattr(v3_pipeline, "classify_negative_alerts", lambda *a, **kw: ([], [], {"holding_direct": 0, "sector_wide": 0, "leader_spillover": 0, "suppressed_to_ledger": 0}))
    monkeypatch.setattr(v3_pipeline, "fermenting_clusters", lambda *a, **kw: [])
    monkeypatch.setattr(v3_pipeline, "ledger_total_items", lambda *a, **kw: 0)
    monkeypatch.setattr(v3_pipeline, "update_slow_burn_radar", lambda *a, **kw: [])
    monkeypatch.setattr(v3_pipeline, "build_commodity_snapshot", lambda *a, **kw: {})
    import src.got.catalyst_calendar as cal

    class _Builder(_FakeCalendarBuilder):
        pass

    monkeypatch.setattr(cal, "CatalystCalendarBuilder", _Builder)
    monkeypatch.setattr(cal, "apply_v3_calendar_events", lambda *a, **kw: {"status": "ok", "created": 0, "enriched": 0})

    ctx = asyncio.run(v3_pipeline.run_v3(node, bar_complete=True, as_of=DAY, holdings_context=None))
    assert ctx.status == "failed"
    assert ctx.board_events == {}
    assert ctx.macro_only_cluster_ids == []
    assert ctx.node4_v3_meta["counts"]["clusters"] == 0


def test_load_ledger_rows_30d_returns_session_safe_mappings(monkeypatch, tmp_path):
    from src.got.node4.v3_scoring import prepare_ledger_views
    from src.storage import DatabaseManager, Node4BoardLedgerRecord
    import src.storage as storage

    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'ledger_detached.db'}")
    try:
        with db.get_session() as session:
            session.add(
                Node4BoardLedgerRecord(
                    item_id="news:ledger:1",
                    event_kind="bucket_event",
                    board_code="880703",
                    board_name="人形机器人",
                    title="机器人订单催化",
                    first_seen_date=DAY,
                    last_seen_date=DAY,
                    sources_seen='["cls"]',
                    source="cls",
                )
            )
            session.commit()
        monkeypatch.setattr(storage, "DatabaseManager", lambda *a, **k: db)
        rows = v3_pipeline._load_ledger_rows_30d(DAY)
        assert len(rows) == 1
        assert isinstance(rows[0], dict)
        views = prepare_ledger_views(rows)
        assert views[0]["title"] == "机器人订单催化"
        assert views[0]["item_id"] == "news:ledger:1"
        assert views[0]["first_seen_date"] == DAY
    finally:
        DatabaseManager.reset_instance()


def test_fallback_window_items_includes_late_arrival_by_created_at():
    from datetime import datetime

    start_dt = datetime(2026, 12, 19, 13, 30, 0)
    end_dt = datetime(2026, 12, 22, 13, 30, 0)
    raw_pool = [
        {"title": "窗口内正常发布", "published_at": "2026-12-22 08:00:00", "source": "cls"},
        {
            "title": "迟到补采条目",
            "published_at": "2026-12-19 06:00:00",
            "created_at": "2026-12-20 09:00:00",
            "source": "cls",
        },
        {
            "title": "超24h过旧条目",
            "published_at": "2026-12-17 06:00:00",
            "created_at": "2026-12-20 09:00:00",
            "source": "cls",
        },
    ]
    picked = v3_pipeline._fallback_window_items(raw_pool, start_dt, end_dt)
    titles = [item["title"] for item in picked]
    assert titles == ["窗口内正常发布", "迟到补采条目"]


def test_v3_pipeline_clamps_impact_score_when_all_deepread_batches_fail(monkeypatch, tmp_path):
    node = NewsAnalysisNode(use_mock=False)

    async def _fetch_news(skip_sources=(), include_intelligence=True):
        return (
            [{"title": "测试利好", "source": "cls", "published_at": "2026-12-22 09:00:00"}],
            [{"title": "测试利好", "source": "cls", "published_at": "2026-12-22 09:00:00"}],
            DataQuality(),
        )

    node._fetch_news = _fetch_news
    node._persist_raw_news = lambda pool, *, as_of=None: (1, 1)
    node._write_attention_shadow = lambda: None
    node._save_events_to_db = lambda events, raw, *, as_of=None: None
    monkeypatch.setattr(v3_pipeline, "TRACE_DIR", tmp_path / "got_daily")
    monkeypatch.setattr(v3_pipeline, "_fetch_global_tech_items", lambda: [])
    monkeypatch.setattr(
        v3_pipeline,
        "load_raw_news_window",
        lambda start, end: [
            {"title": "测试利好", "source": "cls", "published_at": "2026-12-22 09:00:00", "raw_key": "rk1"}
        ],
    )
    monkeypatch.setattr(v3_pipeline, "load_board_vocabulary", lambda as_of=None: FakeVocab())
    monkeypatch.setattr(v3_pipeline, "load_board_prototypes", lambda: {})
    monkeypatch.setattr(v3_pipeline, "embed_cluster_items", lambda items, **kw: ({}, {}))
    cluster = {
        "cluster_id": "cls:fail1",
        "representative": {"title": "测试利好", "source": "cls", "published_at": "2026-12-22 09:00:00", "raw_key": "rk1"},
        "members": [{"title": "测试利好", "source": "cls", "published_at": "2026-12-22 09:00:00", "raw_key": "rk1"}],
        "sources_seen": ["cls"],
    }
    monkeypatch.setattr(v3_pipeline, "cluster_items", lambda items, vectors_by_raw_key=None: [cluster])
    monkeypatch.setattr(v3_pipeline, "merge_with_registry", lambda cs, as_of=None: cs)
    monkeypatch.setattr(v3_pipeline, "write_cluster_ids", lambda cs: 1)
    monkeypatch.setattr(v3_pipeline, "compute_burst_scores", lambda cs, **kw: {})
    monkeypatch.setattr(v3_pipeline, "prototype_recall_for_clusters", lambda *a, **kw: None)
    monkeypatch.setattr(
        v3_pipeline,
        "rank_deepread_pool",
        lambda cs, **kw: (cs, {"total_clusters": 1, "selected_count": 1, "deepread_overflow": 0}),
    )
    monkeypatch.setattr(
        v3_pipeline,
        "run_deepread_waves",
        lambda *a, **kw: ([], {"batches_total": 1, "batch_timeouts": 1, "parse_failures": 0, "output_events": 0}),
    )
    monkeypatch.setattr(v3_pipeline, "_impact_score", lambda n, events: 0.65)
    monkeypatch.setattr(v3_pipeline, "load_supply_snapshot", lambda as_of: ({}, {}))
    monkeypatch.setattr(v3_pipeline, "_load_ledger_rows_30d", lambda as_of: [])
    monkeypatch.setattr(v3_pipeline, "_load_active_calendar_events", lambda as_of: [])
    monkeypatch.setattr(v3_pipeline, "build_announcement_feed", lambda *a, **kw: ([], "ok"))
    monkeypatch.setattr(v3_pipeline, "build_commodity_events", lambda *a, **kw: ([], "ok"))
    monkeypatch.setattr(v3_pipeline, "mount_events", lambda *a, **kw: {})
    monkeypatch.setattr(v3_pipeline, "load_board_metrics", lambda *a, **kw: {})
    monkeypatch.setattr(v3_pipeline, "load_stock_identity", lambda *a, **kw: ({}, {}))
    monkeypatch.setattr(v3_pipeline, "_load_watchlist", lambda: [])
    monkeypatch.setattr(
        v3_pipeline,
        "classify_negative_alerts",
        lambda *a, **kw: ([], [], {"holding_direct": 0, "sector_wide": 0, "leader_spillover": 0, "suppressed_to_ledger": 0}),
    )
    monkeypatch.setattr(v3_pipeline, "fermenting_clusters", lambda *a, **kw: [])
    monkeypatch.setattr(v3_pipeline, "ledger_total_items", lambda *a, **kw: 0)
    monkeypatch.setattr(v3_pipeline, "update_slow_burn_radar", lambda *a, **kw: [])
    monkeypatch.setattr(v3_pipeline, "build_commodity_snapshot", lambda *a, **kw: {})
    import src.got.catalyst_calendar as cal

    monkeypatch.setattr(cal, "CatalystCalendarBuilder", _FakeCalendarBuilder)
    monkeypatch.setattr(cal, "apply_v3_calendar_events", lambda *a, **kw: {"status": "ok", "created": 0, "enriched": 0})

    ctx = asyncio.run(v3_pipeline.run_v3(node, bar_complete=True, as_of=DAY, holdings_context=None))
    assert ctx.node4_v2_meta["negative_risk_failed"] is True
    assert ctx.impact_score <= 0.0


def test_embed_prototype_vectors_uses_full_deadline_and_captures_stats(monkeypatch):
    import src.got.news_retrieval as news_retrieval

    captured = {}

    def fake_embed(texts, **kwargs):
        captured["texts"] = list(texts)
        captured.update(kwargs)
        return {"人形机器人": [0.1, 0.2]}, {"cache_hits": 0, "embedded": 1}

    monkeypatch.setattr(news_retrieval, "embed_texts_cached_v3", fake_embed)
    cards = {
        "880703": {
            "code": "880703",
            "name": "人形机器人",
            "prototype_text": "人形机器人",
        },
    }
    stats = {}
    vectors = v3_pipeline._embed_prototype_vectors(
        cards, deadline_seconds=9.5, stats_sink=stats,
    )
    assert captured["deadline_seconds"] == 9.5
    assert captured["max_miss"] == 1
    assert vectors["880703"] == [0.1, 0.2]
    assert stats["vectors"] == 1


def test_embed_selected_cluster_vectors_backfills_only_missing_clusters(monkeypatch):
    import src.got.news_retrieval as news_retrieval

    calls = []

    def fake_embed(texts, **kwargs):
        calls.append(list(texts))
        return {text: [0.5, 0.5] for text in texts}, {"embedded": len(texts)}

    monkeypatch.setattr(news_retrieval, "embed_texts_cached_v3", fake_embed)
    clusters = [
        {
            "cluster_id": "cls:has-vector",
            "representative": {"title": "已有向量"},
            "members": [{"raw_key": "r1", "title": "已有向量"}],
        },
        {
            "cluster_id": "cls:missing-vector",
            "representative": {"title": "国资委农业科技攻关"},
            "members": [],
        },
    ]
    stats = {}
    extra = v3_pipeline._embed_selected_cluster_vectors(
        clusters,
        {"r1": [1.0, 0.0]},
        deadline_seconds=4.0,
        stats_sink=stats,
    )
    assert extra == {"cls:missing-vector": [0.5, 0.5]}
    assert calls == [["国资委农业科技攻关"]]
    assert stats["missing_clusters"] == 1
    assert stats["vectors"] == 1
