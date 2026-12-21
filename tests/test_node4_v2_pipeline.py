# -*- coding: utf-8 -*-
"""Node 4 v2.0 主链路单测（2026-12-08）。

覆盖：事实源采集口径、四桶置信度闸、负面告警转 NewsEvent、impact_score 无
source_count 加成、feed/LLM 失败降级、全空 failed、trace 落盘、三态开关回滚旧链路。
全部 IO / LLM 均 mock，不触网、不连库。
"""

from __future__ import annotations

import asyncio
import json
from datetime import date
from types import SimpleNamespace

import pytest

from src.got.node4 import pipeline
from src.got.node4.buckets import BucketExtractionResult
from src.got.nodes.news_analysis import NewsAnalysisNode
from src.got.schemas import CatalystCalendar, DataQuality

DAY = date(2026, 12, 8)


# --------------------------------------------------------------------------- #
# 替身
# --------------------------------------------------------------------------- #
def _entry(code: str, name: str) -> SimpleNamespace:
    return SimpleNamespace(code=code, name=name, board_type="industry", aliases=())


def _vocab(status: str = "ok") -> SimpleNamespace:
    entries = [_entry("880001", "白酒"), _entry("880002", "半导体")]
    by_code = {entry.code: entry for entry in entries}

    def _resolve(ref):
        text = str(ref or "")
        return by_code.get(text) or next(
            (entry for entry in entries if entry.name == text), None
        )

    return SimpleNamespace(
        entries=entries,
        by_code=by_code,
        status={"status": status},
        resolve=_resolve,
        prompt_lines=lambda: [f"{entry.code} {entry.name}" for entry in entries],
    )


def _fake_node(raw_news=None, raw_pool=None, quality=None) -> NewsAnalysisNode:
    node = NewsAnalysisNode(use_mock=False)
    node._fetch_calls: list[tuple] = []

    async def _fetch_news(skip_sources=(), include_intelligence=True):
        node._fetch_calls.append(tuple(skip_sources))
        return list(raw_news or []), list(raw_pool or []), quality or DataQuality()

    node._fetch_news = _fetch_news
    node._persisted = None
    node._persist_raw_news = lambda pool, *, as_of=None: (
        setattr(node, "_persisted", list(pool or [])),
        (0, 0),
    )[1]
    node._saved_events = None
    node._save_events_to_db = lambda events, raw, *, as_of=None: setattr(
        node, "_saved_events", list(events)
    )
    node._attention_written = False
    node._write_attention_shadow = lambda: setattr(node, "_attention_written", True)
    return node


class _FakeCalendarBuilder:
    calendar = CatalystCalendar(target_date=DAY, events=[])

    def __init__(self, got_runtime=None):
        self.got_runtime = got_runtime

    async def build_calendar(
        self, target_date=None, force_full=False, bar_complete=True
    ):
        return self.calendar


def _bucket(bucket: str, events=None, **stats) -> BucketExtractionResult:
    base = {
        "input_items": len(events or []),
        "output_items": len(events or []),
        "parse_ok": True,
        "truncated": False,
        "invalid_board_refs": 0,
        "dropped_evidence": 0,
        "llm_error": None,
    }
    base.update(stats)
    return BucketExtractionResult(bucket=bucket, events=list(events or []), stats=base)


def _run(
    monkeypatch,
    tmp_path,
    node,
    *,
    vocab=None,
    ledger_items=None,
    ann=(),
    ann_status="ok",
    com=(),
    com_status="ok",
    buckets=None,
    merged=None,
    alerts=None,
    suppressed=None,
    counts=None,
    clusters=None,
    ledger_total=0,
    watchlist=None,
    extract_capture=None,
    patch_extract=True,
    ann_feed=None,
    com_feed=None,
    raw_mounts=None,
):
    vocab = vocab or _vocab()
    monkeypatch.setattr(pipeline, "TRACE_DIR", tmp_path / "got_daily")
    monkeypatch.setattr(pipeline, "load_board_vocabulary", lambda as_of=None: vocab)
    monkeypatch.setattr(
        pipeline, "load_raw_news", lambda as_of: list(ledger_items or [])
    )

    def _mount_raw(items, v, day, **kwargs):
        if raw_mounts is not None:
            raw_mounts.append(list(items or []))
        return {}

    monkeypatch.setattr(pipeline, "mount_raw_news", _mount_raw)

    mounted: list[tuple[str, list]] = []

    def _mount_events(events, v, day, *, event_kind="bucket_event", db=None):
        mounted.append((event_kind, list(events or [])))
        return {}

    monkeypatch.setattr(pipeline, "mount_events", _mount_events)
    if ann_feed is not None:
        monkeypatch.setattr(pipeline, "build_announcement_feed", ann_feed)
    else:
        monkeypatch.setattr(
            pipeline,
            "build_announcement_feed",
            lambda as_of, v, *, enabled=True: (list(ann), ann_status),
        )
    if com_feed is not None:
        monkeypatch.setattr(pipeline, "build_commodity_events", com_feed)
    else:
        monkeypatch.setattr(
            pipeline,
            "build_commodity_events",
            lambda as_of, v, *, enabled=True, threshold_pct=3.0: (
                list(com), com_status
            ),
        )

    def _extract(
        raw, v, llm_call, *, max_tokens=4096,
        negative_max_tokens=None, negative_quota=None, as_of=None, **kwargs,
    ):
        if extract_capture is not None:
            extract_capture["bucket_input"] = list(raw)
            extract_capture["max_tokens"] = max_tokens
            extract_capture["negative_max_tokens"] = negative_max_tokens
            extract_capture["negative_quota"] = negative_quota
        return list(buckets or [])

    if patch_extract:
        monkeypatch.setattr(pipeline, "extract_buckets", _extract)
    monkeypatch.setattr(
        pipeline, "merge_bucket_events", lambda results: merged or ({}, [], [])
    )
    monkeypatch.setattr(pipeline, "load_board_metrics", lambda as_of, v: {})
    monkeypatch.setattr(
        pipeline, "load_stock_identity", lambda as_of, supply_dir=None: ({}, {})
    )
    monkeypatch.setattr(
        pipeline, "_load_watchlist", lambda: list(watchlist or [])
    )
    node._captured_watchlist = None
    node._captured_negative = None

    def _classify(
        events, ctx, v, metrics, *, as_of, watchlist=None,
        stock_name_index=None, stock_boards=None,
    ):
        node._captured_watchlist = list(watchlist or [])
        node._captured_negative = list(events or [])
        return (
            list(alerts or []),
            list(suppressed or []),
            dict(counts or {}),
        )

    monkeypatch.setattr(pipeline, "classify_negative_alerts", _classify)
    monkeypatch.setattr(
        pipeline,
        "fermenting_clusters",
        lambda as_of, lookback_days=14, min_mentions=3: list(clusters or []),
    )
    monkeypatch.setattr(
        pipeline, "ledger_total_items", lambda as_of=None, days=30: ledger_total
    )
    monkeypatch.setattr(
        "src.got.catalyst_calendar.CatalystCalendarBuilder", _FakeCalendarBuilder
    )
    result = asyncio.run(pipeline.run_v2(node, True, DAY, None))
    return result, mounted


def _event(title: str, *, direction="positive", confidence=0.8, board="880001", **extra):
    event = {
        "title": title,
        "summary": f"{title} 摘要",
        "board_code": board,
        "board_name": "白酒" if board == "880001" else "半导体",
        "event_bucket": "supply_shock",
        "direction": direction,
        "confidence": confidence,
        "evidence_ids": [f"news:{title}"],
        "source_type": "cls",
        "published_at": "2026-12-08 09:00:00",
    }
    event.update(extra)
    return event


def _ann(title: str, stock_code: str = "", **extra):
    event = {
        "title": title,
        "summary": title,
        "stock_code": stock_code,
        "stock_name": "",
        "event_type": "investigation",
        "direction": "negative",
        "confidence": 1.0,
        "evidence_ids": ["ann:1"],
        "source_channel": "structured_announcement",
        "published_at": "2026-12-08",
    }
    event.update(extra)
    return event


# --------------------------------------------------------------------------- #
# 主链路 / 三态开关
# --------------------------------------------------------------------------- #
def test_v2_branch_uses_fact_sources_and_returns_v2_fields(monkeypatch, tmp_path):
    raw_news = [{"title": "白酒提价", "source": "cls"}]
    raw_pool = raw_news + [{"title": "热榜条目", "source": "ths_hot"}]
    node = _fake_node(raw_news, raw_pool)
    event = _event("白酒提价", confidence=0.85, evidence_ids=["news:cls_1"])
    bucket = _bucket("supply_shock", [event])

    monkeypatch.setattr(
        "src.got.catalyst_config.GOT_NODE4_V2_ENABLED", True
    )
    monkeypatch.setattr(
        "src.got.intelligence_service.initialize_builtin_sources", lambda: 0
    )
    # 复用 _run 的 patch 集合，但走 run() 分支以验证接线
    monkeypatch.setattr(pipeline, "TRACE_DIR", tmp_path / "got_daily")
    monkeypatch.setattr(pipeline, "load_board_vocabulary", lambda as_of=None: _vocab())
    monkeypatch.setattr(pipeline, "load_raw_news", lambda as_of: list(raw_pool))
    raw_mounts: list[list] = []

    def _mount_raw(items, v, day, **kwargs):
        raw_mounts.append(list(items))
        return {}

    monkeypatch.setattr(pipeline, "mount_raw_news", _mount_raw)
    monkeypatch.setattr(pipeline, "mount_events", lambda *a, **k: {})
    monkeypatch.setattr(
        pipeline, "build_announcement_feed", lambda *a, **k: ([], "ok")
    )
    monkeypatch.setattr(
        pipeline, "build_commodity_events", lambda *a, **k: ([], "ok")
    )
    captured: dict[str, list] = {}

    def _extract(raw, v, llm_call, **kwargs):
        captured["bucket_input"] = list(raw)
        return [bucket]

    monkeypatch.setattr(pipeline, "extract_buckets", _extract)
    monkeypatch.setattr(
        pipeline,
        "merge_bucket_events",
        lambda results: ({"880001": [event]}, [], [event]),
    )
    monkeypatch.setattr(pipeline, "load_board_metrics", lambda *a, **k: {})
    monkeypatch.setattr(pipeline, "load_stock_identity", lambda *a, **k: ({}, {}))
    monkeypatch.setattr(pipeline, "_load_watchlist", lambda: [])
    monkeypatch.setattr(
        pipeline,
        "classify_negative_alerts",
        lambda *a, **k: ([], [], {"holding_direct": 0}),
    )
    monkeypatch.setattr(
        pipeline, "fermenting_clusters", lambda *a, **k: []
    )
    monkeypatch.setattr(pipeline, "ledger_total_items", lambda *a, **k: 7)
    monkeypatch.setattr(
        "src.got.catalyst_calendar.CatalystCalendarBuilder", _FakeCalendarBuilder
    )

    result = asyncio.run(node.run(bar_complete=True, as_of=DAY))

    assert node._fetch_calls == [("newsnow", "nga_forum", "ths_hot")]
    assert node._persisted == raw_pool
    # 批扫归属完成后一次性 mount_raw_news 候选行（热榜已在前置过滤剔除）。
    assert len(raw_mounts) == 1
    assert [row["title"] for row in raw_mounts[0]] == ["白酒提价"]
    assert raw_mounts[0][0]["board_codes"] == ["880001"]
    assert raw_mounts[0][0]["direction"] == "positive"
    assert raw_mounts[0][0]["event_bucket"] == "supply_shock"
    # bucket_input 来自台账全量事实池前置过滤，热榜行（ths_hot）被排除。
    assert [item["title"] for item in captured["bucket_input"]] == ["白酒提价"]
    assert result.status == "normal"
    assert result.node4_v2_meta["version"] == "v2.0"
    assert result.node4_v2_meta["feed_status"] == {
        "announcements": "ok",
        "commodity": "ok",
    }
    assert result.node4_v2_meta["metrics"]["unmapped_rate"] == 0.0
    assert result.commodity_signals == []
    assert len(result.major_events) == 1
    assert result.major_events[0].title == "白酒提价"
    assert result.board_events["880001"][0]["title"] == "白酒提价"
    assert result.board_ledger_evidence == {}
    assert result.data_quality.bucket_counts == {"supply_shock": 1}
    assert result.data_quality.ledger_total_items_30d == 7
    assert result.data_quality.feed_status == {"announcements": "ok", "commodity": "ok"}
    assert node._attention_written is True


def test_bucket_input_excludes_newsnow_platform_rows(monkeypatch, tmp_path):
    node = _fake_node(
        [{"title": "fact", "source": "cls"}], [{"title": "fact", "source": "cls"}]
    )
    captured: dict[str, list] = {}
    ledger = [
        {"title": "微博热榜", "source": "微博"},
        {"title": "情报热榜", "source": "intelligence_newsnow-weibo"},
        {"title": "事实新闻", "source": "cls"},
    ]

    _run(
        monkeypatch,
        tmp_path,
        node,
        ledger_items=ledger,
        extract_capture=captured,
    )

    # NewsNow 平台展示名与 intelligence_newsnow-* 前缀均排除，事实行保留。
    assert [item["title"] for item in captured["bucket_input"]] == ["事实新闻"]


def test_bucket_events_filtered_by_confidence(monkeypatch, tmp_path):
    node = _fake_node([{"title": "raw"}], [{"title": "raw"}])
    high = _event("高置信", confidence=0.8)
    low = _event("低置信", confidence=0.6)
    negative = _event("负面事件", direction="negative", confidence=0.8, board="880002")
    buckets = [
        _bucket("supply_shock", [high, low]),
        _bucket("negative_risk", [negative]),
    ]

    result, _ = _run(
        monkeypatch,
        tmp_path,
        node,
        buckets=buckets,
        merged=(
            {"880001": [high, low], "880002": [negative]},
            [],
            [high, low, negative],
        ),
    )

    assert {event.title for event in result.major_events} == {"高置信", "负面事件"}
    assert list(result.board_events) == ["880001"]
    assert [event["title"] for event in result.board_events["880001"]] == ["高置信"]


def test_board_news_evidence_projects_v2_events_and_alerts(monkeypatch, tmp_path):
    node = _fake_node([{"title": "raw"}], [{"title": "raw"}])
    positive = _event(
        "白酒提价",
        direction="neutral",
        confidence=0.85,
        board="880001",
        event_type="commodity_move",
        source_channel="commodity_rule",
        change_pct=-4.43,
        window_days=4,
    )
    alert = {
        "alert_id": "neg:20261208:abc",
        "alert_scope": "sector_wide",
        "board_code": "880002",
        "board_codes": ["880002"],
        "board_name": "半导体",
        "stock_code": "002371",
        "stock_name": "北方华创",
        "alert_scope": "sector_wide",
        "impact_scope": "company",
        "event_type": "investigation",
        "confidence": 0.9,
        "spillover_reason": "cluster_3plus",
        "summary": "半导体龙头被立案调查",
        "evidence_ids": ["ann:2"],
        "source_channel": "structured_announcement",
        "direction": "negative",
        "title": "某半导体公司被立案调查",
    }

    result, _ = _run(
        monkeypatch,
        tmp_path,
        node,
        buckets=[_bucket("supply_shock", [positive])],
        merged=({"880001": [positive]}, [], [positive]),
        alerts=[alert],
        counts={"sector_wide": 1},
    )

    evidence = result.board_news_evidence
    assert set(evidence) == {"880001", "880002"}
    positive_row = evidence["880001"][0]
    assert positive_row["direction"] == "neutral"
    assert positive_row["impact"] == 3
    assert positive_row["confidence"] == pytest.approx(0.85)
    assert positive_row["match_method"] == "node4_v2"
    assert positive_row["relevance_source"] == "node4_v2"
    assert positive_row["reviewed"] is False
    assert positive_row["cluster_id"].startswith("node4_v2:")
    assert positive_row["event_type"] == "commodity_move"
    assert positive_row["source_channel"] == "commodity_rule"
    assert positive_row["change_pct"] == -4.43
    assert positive_row["window_days"] == 4
    assert positive_row["evidence_ids"] == ["news:白酒提价"]
    for key in ("novelty_type", "economic_driver", "driver_layer", "pricing_horizon"):
        assert positive_row[key] == "unknown", key

    negative_row = evidence["880002"][0]
    assert negative_row["direction"] == "negative"
    assert negative_row["impact"] == 3
    assert negative_row["confidence"] == pytest.approx(0.9)
    assert negative_row["alert_id"] == "neg:20261208:abc"
    assert negative_row["alert_scope"] == "sector_wide"
    assert negative_row["impact_scope"] == "company"
    assert negative_row["event_type"] == "investigation"
    assert negative_row["source_channel"] == "structured_announcement"
    assert negative_row["relevance_source"] == "node4_v2_negative"
    assert negative_row["match_method"] == "node4_v2"
    assert negative_row["reviewed"] is False
    assert negative_row["evidence_ids"] == ["ann:2"]
    for key in ("novelty_type", "economic_driver", "driver_layer", "pricing_horizon"):
        assert negative_row[key] == "unknown", key

    assert result.node4_v2_meta["board_news_evidence_boards"] == 2
    assert result.node4_v2_meta["board_news_evidence_rows"] == 2
    trace = json.loads(
        (tmp_path / "got_daily" / "20261208" / "node4_v2_trace.json").read_text(
            encoding="utf-8"
        )
    )
    assert trace["counts"]["board_news_evidence_boards"] == 2
    assert trace["counts"]["board_news_evidence_rows"] == 2


def test_hk_routine_disclosures_filtered_before_negative_gate(monkeypatch, tmp_path):
    node = _fake_node([{"title": "raw"}], [{"title": "raw"}])
    hk_url = (
        "https://finance.sina.com.cn/stock/hkstock/ggscyd/"
        "2026-12-09/doc-x.shtml"
    )
    hk_payloads = [
        ("中原证券遭易方达基金减持72.9万股 每股作价1.33港元", "880472"),
        ("哔哩哔哩遭Norges Bank减持46.22万股 每股作价约91.14港元", "880472"),
        ("冠君产业信托遭郑维志三日减持78万股 耗资约166.51万港元", "880472"),
    ]
    negatives = [
        _event(title, direction="negative", confidence=0.72, board=code, url=hk_url)
        for title, code in hk_payloads
    ]
    policy = _event(
        "证券行业监管收紧",
        direction="negative",
        confidence=0.8,
        board="880001",
        impact_scope="sector",
    )

    result, _ = _run(
        monkeypatch,
        tmp_path,
        node,
        merged=({}, [], negatives + [policy]),
        counts={"sector_wide": 1},
    )

    assert result.node4_v2_meta["hk_routine_filtered"] == 3
    assert result.data_quality.hk_routine_filtered == 3
    assert [
        event["title"] for event in node._captured_negative
    ] == ["证券行业监管收紧"]


def test_negative_alert_becomes_news_event(monkeypatch, tmp_path):
    node = _fake_node([{"title": "raw"}], [{"title": "raw"}])
    alert = {
        "alert_id": "neg:20261208:abc",
        "alert_scope": "sector_wide",
        "board_code": "880001",
        "board_codes": ["880001"],
        "board_name": "白酒",
        "stock_code": "600519",
        "stock_name": "贵州茅台",
        "event_type": "investigation",
        "confidence": 0.9,
        "spillover_reason": "",
        "summary": "公司被立案调查",
        "evidence_ids": ["ann:1"],
        "source_channel": "structured_announcement",
        "direction": "negative",
        "title": "某公司被立案调查",
    }

    result, _ = _run(
        monkeypatch,
        tmp_path,
        node,
        alerts=[alert],
        counts={"sector_wide": 1},
    )

    assert result.negative_alerts == [alert]
    assert len(result.major_events) == 1
    event = result.major_events[0]
    assert event.title == "某公司被立案调查"
    assert event.sentiment == "negative"
    assert event.evidence_tier == "confirmed"
    assert event.board_codes == ["880001"]
    assert event.affected_stocks == ["600519", "贵州茅台"]


def test_impact_score_has_no_source_count_boost(monkeypatch, tmp_path):
    node = _fake_node([{"title": "raw"}], [{"title": "raw"}])
    positive = _event("利好", confidence=0.8, source_count=5)
    neutral = _event("中性", direction="neutral", confidence=0.8, source_count=1)

    result, _ = _run(
        monkeypatch,
        tmp_path,
        node,
        merged=({}, [], [positive, neutral]),
    )

    # 置信度加权均值 = (1*0.8 + 0*0.8) / 1.6 = 0.5；
    # 旧口径的 source_count≥3 ×1.5 会得到 0.6。
    assert result.impact_score == pytest.approx(0.5)
    assert result.overall_impact == "positive"


def test_feed_failure_degrades(monkeypatch, tmp_path):
    node = _fake_node([{"title": "raw"}], [{"title": "raw"}])

    result, _ = _run(monkeypatch, tmp_path, node, ann_status="failed")

    assert result.status == "degraded"


def test_all_empty_is_failed(monkeypatch, tmp_path):
    node = _fake_node([], [])

    result, _ = _run(monkeypatch, tmp_path, node)

    assert result.status == "failed"
    assert result.impact_score == 0.0
    assert result.overall_impact == "neutral"
    assert result.major_events == []


def test_bucket_llm_failure_degrades_without_raise(monkeypatch, tmp_path):
    node = _fake_node([{"title": "raw"}], [{"title": "raw"}])
    bucket = _bucket("macro_policy", [], input_items=3, llm_error="boom")

    result, _ = _run(monkeypatch, tmp_path, node, buckets=[bucket])

    assert result.status == "degraded"
    assert result.data_quality.llm_truncation_rate == 0.0


def test_negative_bucket_finish_reason_length_degrades_and_caps_impact(
    monkeypatch, tmp_path
):
    raw_news = [{
        "id": "news:1",
        "title": "大股东拟减持不超3%股份",
        "source": "cls",
        "url": "https://example.com/neg",
    }]
    node = _fake_node(raw_news, raw_news)
    step_calls: list[tuple[str, int]] = []

    def fake_step(
        prompt, *, temperature, max_tokens, max_retries=3, task_id="node4.llm"
    ):
        step_calls.append((task_id, max_tokens))
        return SimpleNamespace(
            status="ok",
            finish_reason="length",
            output="",
            error=None,
        )

    node._call_llm_step = fake_step
    positive = _event("白酒提价", confidence=0.85)

    result, _ = _run(
        monkeypatch,
        tmp_path,
        node,
        merged=({"880001": [positive]}, [], [positive]),
        patch_extract=False,
    )

    assert step_calls == [
        (
            "node4.scan.batch.1",
            max(
                pipeline.GOT_NODE4_BUCKET_MAX_TOKENS,
                pipeline.GOT_NODE4_NEGATIVE_MAX_TOKENS,
            ),
        )
    ]
    assert result.status == "degraded"
    # 正面供给事件本会推高 impact_score，但负面桶截断缺失时必须封顶 0
    assert result.impact_score == 0.0
    assert result.overall_impact == "neutral"
    assert result.node4_v2_meta["negative_risk_failed"] is True

    trace = json.loads(
        (tmp_path / "got_daily" / "20261208" / "node4_v2_trace.json").read_text(
            encoding="utf-8"
        )
    )
    assert trace["negative_risk_failed"] is True
    neg_stats = next(
        row for row in trace["bucket_stats"] if row["bucket"] == "negative_risk"
    )
    assert neg_stats["parse_ok"] is False
    assert neg_stats["truncated"] is True
    assert neg_stats["finish_reason"] == "length"
    assert "finish_reason=length" in neg_stats["llm_error"]


def test_trace_file_written(monkeypatch, tmp_path):
    node = _fake_node([{"title": "raw"}], [{"title": "raw"}])
    event = _event("白酒提价", confidence=0.8)
    bucket = _bucket("supply_shock", [event], invalid_board_refs=2)

    _run(
        monkeypatch,
        tmp_path,
        node,
        buckets=[bucket],
        merged=({"880001": [event]}, [], [event]),
    )

    path = tmp_path / "got_daily" / "20261208" / "node4_v2_trace.json"
    assert path.exists()
    trace = json.loads(path.read_text(encoding="utf-8"))
    assert trace["version"] == "v2.0"
    assert trace["as_of"] == "2026-12-08"
    assert trace["bucket_stats"][0]["bucket"] == "supply_shock"
    assert trace["metrics"]["board_hallucination_rate"] == pytest.approx(2 / 3)
    assert "prompt" not in path.read_text(encoding="utf-8")


def test_blocked_symbols_normalized_unique_sorted_from_ann_events(
    monkeypatch, tmp_path
):
    node = _fake_node([{"title": "raw"}], [{"title": "raw"}])
    ann = [
        _ann("某公司被立案调查", "600519"),
        _ann("某公司拟减持", "2"),
        _ann("某公司预亏", "000001"),
        _ann("某公司无代码", ""),
        _ann("某公司再次被立案", "600519"),
        _ann("某公司带后缀", "300750.SZ"),
    ]

    result, _ = _run(monkeypatch, tmp_path, node, ann=ann)

    assert result.blocked_symbols == ["000001", "000002", "300750", "600519"]


def test_blocked_symbols_from_purified_announcement_feed(monkeypatch, tmp_path):
    node = _fake_node([{"title": "raw"}], [{"title": "raw"}])
    vocab = _vocab()
    vocab.stock_to_boards = {
        "600519": [SimpleNamespace(code="880001")],
        "002859": [SimpleNamespace(code="880002")],
        "003008": [SimpleNamespace(code="880002")],
    }
    notices = [
        {
            "art_code": "N1",
            "title": "关于公司收到立案告知书的公告",
            "notice_date": "2026-12-08 09:00:00",
            "codes": [{"stock_code": "600519", "short_name": "贵州茅台"}],
            "columns": [{"column_name": "重大事项"}],
        },
        {
            "art_code": "N2",
            "title": "开普检测:关于公司部分大股东、董事减持计划期限届满未减持公司股份的公告",
            "notice_date": "2026-12-08 09:01:00",
            "codes": [{"stock_code": "003008", "short_name": "开普检测"}],
            "columns": [{"column_name": "股东/实际控制人股份减持"}],
        },
        {
            "art_code": "N3",
            "title": "关于对深圳证券交易所问询函回复的公告",
            "notice_date": "2026-12-08 09:02:00",
            "codes": [{"stock_code": "002859", "short_name": "某公司"}],
            "columns": [{"column_name": "重大事项"}],
        },
        {
            "art_code": "N4",
            "title": "关于股东拟减持股份的公告",
            "notice_date": "2026-12-08 09:03:00",
            "codes": [{"stock_code": "002859", "short_name": "某公司"}],
            "columns": [{"column_name": "股东/实际控制人股份减持"}],
        },
    ]
    from src.got.node4 import announcements

    monkeypatch.setattr(
        announcements,
        "fetch_announcements",
        lambda as_of, limit=200: {"data": {"list": notices}},
    )

    def _ann_feed(as_of, v, *, enabled=True):
        return announcements.build_announcement_feed(as_of, v, enabled=enabled)

    result, mounted = _run(
        monkeypatch, tmp_path, node, vocab=vocab, ann_feed=_ann_feed,
    )

    assert result.blocked_symbols == ["002859", "600519"]
    ann_titles = [
        event["title"]
        for kind, events in mounted
        if kind == "announcement"
        for event in events
    ]
    assert ann_titles == [
        "关于公司收到立案告知书的公告",
        "关于股东拟减持股份的公告",
    ]


def test_watchlist_forwarded_to_negative_gate(monkeypatch, tmp_path):
    node = _fake_node([{"title": "raw"}], [{"title": "raw"}])

    _run(monkeypatch, tmp_path, node, watchlist=["600519", "000001"])

    assert node._captured_watchlist == ["600519", "000001"]


def test_load_watchlist_normalizes_and_fails_open(monkeypatch):
    monkeypatch.setattr(
        "src.config.get_config",
        lambda: SimpleNamespace(stock_list=["600519", " 000001 "]),
    )
    assert pipeline._load_watchlist() == ["600519", "000001"]

    def _boom():
        raise RuntimeError("config unavailable")

    monkeypatch.setattr("src.config.get_config", _boom)
    assert pipeline._load_watchlist() == []


def test_switch_off_keeps_legacy_path(monkeypatch):
    node = NewsAnalysisNode(use_mock=False)

    async def _empty_fetch(skip_sources=(), include_intelligence=True):
        return [], [], DataQuality()

    def _must_not_call(*args, **kwargs):
        raise AssertionError("GOT_NODE4_V2_ENABLED=0 不得进入 v2 链路")

    monkeypatch.setattr(node, "_fetch_news", _empty_fetch)
    monkeypatch.setattr(
        "src.got.catalyst_config.GOT_NODE4_V2_ENABLED", False
    )
    monkeypatch.setattr("src.got.node4.pipeline.run_v2", _must_not_call)
    monkeypatch.setattr(
        "src.got.intelligence_service.initialize_builtin_sources", lambda: 0
    )

    result = asyncio.run(node.run(bar_complete=True, as_of=DAY))

    assert result.status == "failed"
    assert result.reasoning == "新闻采集全部失败，无法分析"


def test_pipeline_writes_commodity_feed_detail_to_meta_and_trace(
    monkeypatch, tmp_path
):
    node = _fake_node([{"title": "raw"}], [{"title": "raw"}])
    detail_payload = {
        "raw_rows": 2,
        "valid_rows": 0,
        "null_count": 2,
        "exact_coverage": 0.0,
        "root_coverage": 1.0,
        "reason": "payload_null",
        "history_gap_days": 4,
    }

    def fake_commodity(
        as_of, v, *, enabled=True, threshold_pct=3.0, detail_sink=None
    ):
        if detail_sink is not None:
            detail_sink.update(detail_payload)
        return [], "degraded"

    result, _ = _run(monkeypatch, tmp_path, node, com_feed=fake_commodity)

    assert result.node4_v2_meta["feed_status"] == {
        "announcements": "ok",
        "commodity": "degraded",
    }
    assert result.node4_v2_meta["feed_detail"]["commodity"] == detail_payload
    trace = json.loads(
        (tmp_path / "got_daily" / "20261208" / "node4_v2_trace.json").read_text(
            encoding="utf-8"
        )
    )
    assert trace["inputs"]["feeds_detail"]["commodity"] == detail_payload
    assert trace["inputs"]["feeds"]["commodity"] == 0


def test_pipeline_commodity_feed_old_signature_fallback(monkeypatch, tmp_path):
    node = _fake_node([{"title": "raw"}], [{"title": "raw"}])

    def old_commodity_feed(as_of, v, *, enabled=True, threshold_pct=3.0):
        return [], "ok"

    result, _ = _run(
        monkeypatch, tmp_path, node, com_feed=old_commodity_feed
    )

    assert result.status == "normal"
    detail = result.node4_v2_meta["feed_detail"]["commodity"]
    assert detail["raw_rows"] == 0 and detail["reason"] is None


def test_bucket_llm_ok_empty_output_marks_truncated_and_degrades(
    monkeypatch, tmp_path
):
    raw_news = [{
        "id": "news:1",
        "title": "大股东拟减持不超3%股份",
        "source": "cls",
        "url": "https://example.com/neg",
    }]
    node = _fake_node(raw_news, raw_news)
    step_calls: list[str] = []

    def fake_step(
        prompt, *, temperature, max_tokens, max_retries=3, task_id="node4.llm"
    ):
        step_calls.append(task_id)
        return SimpleNamespace(
            status="ok",
            finish_reason=None,
            output="",
            error=None,
        )

    node._call_llm_step = fake_step
    result, _ = _run(monkeypatch, tmp_path, node, patch_extract=False)

    assert step_calls == ["node4.scan.batch.1"]
    assert result.status == "degraded"
    trace = json.loads(
        (tmp_path / "got_daily" / "20261208" / "node4_v2_trace.json").read_text(
            encoding="utf-8"
        )
    )
    neg_stats = next(
        row for row in trace["bucket_stats"] if row["bucket"] == "negative_risk"
    )
    assert neg_stats["parse_ok"] is False
    assert neg_stats["truncated"] is True
    assert neg_stats["finish_reason"] == "empty_output"
    assert "empty_output" in neg_stats["llm_error"]


def test_bucket_llm_fallback_empty_string_marks_truncated_and_degrades(
    monkeypatch, tmp_path
):
    raw_news = [{
        "id": "news:1",
        "title": "大股东拟减持不超3%股份",
        "source": "cls",
    }]
    node = _fake_node(raw_news, raw_news)
    node._call_llm_step = None
    node._call_llm = lambda *args, **kwargs: "   "
    result, _ = _run(monkeypatch, tmp_path, node, patch_extract=False)

    assert result.status == "degraded"
    trace = json.loads(
        (tmp_path / "got_daily" / "20261208" / "node4_v2_trace.json").read_text(
            encoding="utf-8"
        )
    )
    neg_stats = next(
        row for row in trace["bucket_stats"] if row["bucket"] == "negative_risk"
    )
    assert neg_stats["truncated"] is True
    assert neg_stats["finish_reason"] == "empty_output"
    assert "empty_output" in neg_stats["llm_error"]


def test_prefilter_single_mount_attribution_and_unmapped_rate(monkeypatch, tmp_path):
    node = _fake_node([], [])
    ledger_items = [
        {"id": "news:m", "title": "Moderna宣布mRNA癌症疫苗II期临床达到主要终点", "source": "cls"},
        {"id": "news:f", "title": "美联储宣布降息25个基点", "source": "sina"},
        {"id": "news:ss", "title": "盘前大涨：三大指数齐升", "source": "cls"},
        {"id": "news:oil", "title": "国际油价涨超3%", "source": "cls"},
        {"id": "news:hot", "title": "热榜噪声", "source": "ths_hot"},
    ]
    event = _event(
        "Moderna宣布mRNA癌症疫苗II期临床达到主要终点",
        confidence=0.85,
        board="880001",
        event_bucket="supply_shock",
        evidence_ids=["news:m"],
        novelty_type="first_seen",
        economic_driver="technology",
        driver_layer="fundamental",
        pricing_horizon="long_term",
    )
    bucket = _bucket(
        "supply_shock",
        [event],
        batches=1,
        parse_failures=0,
        truncated_batches=0,
    )
    captured: dict = {}
    raw_mounts: list[list] = []

    result, _ = _run(
        monkeypatch,
        tmp_path,
        node,
        ledger_items=ledger_items,
        buckets=[bucket],
        merged=({"880001": [event]}, [], [event]),
        extract_capture=captured,
        raw_mounts=raw_mounts,
    )

    assert [item["title"] for item in captured["bucket_input"]] == [
        "Moderna宣布mRNA癌症疫苗II期临床达到主要终点",
        "美联储宣布降息25个基点",
    ]
    assert captured["max_tokens"] == pipeline.GOT_NODE4_BUCKET_MAX_TOKENS
    assert captured["negative_max_tokens"] == pipeline.GOT_NODE4_NEGATIVE_MAX_TOKENS
    assert captured["negative_quota"] == pipeline.GOT_NODE4_NEGATIVE_QUOTA

    # 一次性 mount_raw_news；归属回填到候选 item 副本。
    assert len(raw_mounts) == 1
    rows = {row["title"]: row for row in raw_mounts[0]}
    self_row = rows["Moderna宣布mRNA癌症疫苗II期临床达到主要终点"]
    assert self_row["board_codes"] == ["880001"]
    assert self_row["direction"] == "positive"
    assert self_row["event_bucket"] == "supply_shock"
    fed_row = rows["美联储宣布降息25个基点"]
    assert "board_codes" not in fed_row
    assert len(rows) == 2

    assert result.node4_v2_meta["metrics"]["unmapped_rate"] == 0.5
    assert result.node4_v2_meta["unmapped_count"] == 1
    assert result.node4_v2_meta["metrics"]["scan_batches"] == 1
    trace = json.loads(
        (tmp_path / "got_daily" / "20261208" / "node4_v2_trace.json").read_text(
            encoding="utf-8"
        )
    )
    assert trace["metrics"]["unmapped_rate"] == 0.5
    assert trace["counts"]["unmapped_rate"] == 0.5
    assert trace["bucket_stats"][0]["batches"] == 1


def test_mechanism_enums_flow_to_news_event_and_evidence(monkeypatch, tmp_path):
    title = "Moderna宣布mRNA癌症疫苗II期临床达到主要终点"
    node = _fake_node([{"id": "news:m", "title": title, "source": "cls"}], [])
    event = _event(
        title,
        confidence=0.85,
        board="880001",
        event_bucket="earnings_breakthrough",
        evidence_ids=["news:m"],
        novelty_type="first_seen",
        economic_driver="technology",
        driver_layer="fundamental",
        pricing_horizon="long_term",
    )

    result, _ = _run(
        monkeypatch,
        tmp_path,
        node,
        ledger_items=[{"id": "news:m", "title": title, "source": "cls"}],
        buckets=[_bucket("earnings_breakthrough", [event])],
        merged=({"880001": [event]}, [], [event]),
    )

    news_event = result.major_events[0]
    assert news_event.novelty_type == "first_seen"
    assert news_event.economic_driver == "technology"
    assert news_event.driver_layer == "fundamental"
    assert news_event.pricing_horizon == "long_term"
    row = result.board_news_evidence["880001"][0]
    assert row["novelty_type"] == "first_seen"
    assert row["economic_driver"] == "technology"
    assert row["driver_layer"] == "fundamental"
    assert row["pricing_horizon"] == "long_term"


def test_commodity_signals_are_separate_from_board_events(monkeypatch, tmp_path):
    node = _fake_node([{"title": "raw", "source": "cls"}], [])
    com = [
        {
            "title": "原油涨价",
            "summary": "原油涨价",
            "board_code": "880001",
            "board_name": "白酒",
            "direction": "positive",
            "confidence": 0.8,
            "event_bucket": "supply_shock",
            "source_channel": "commodity_rule",
        },
        {
            "title": "原油大跌",
            "summary": "原油大跌",
            "board_code": "880002",
            "board_name": "半导体",
            "direction": "negative",
            "confidence": 0.8,
            "event_bucket": "negative_risk",
            "source_channel": "commodity_rule",
        },
    ]

    result, _ = _run(monkeypatch, tmp_path, node, com=com)

    assert result.commodity_signals == com
    assert "880001" not in result.board_events
    assert result.node4_v2_meta["commodity_signals"] == 2
    negative_symbols = {
        event["title"] for event in node._captured_negative
        if event.get("source_channel") == "commodity_rule"
    }
    assert negative_symbols == {"原油大跌"}
    trace = json.loads(
        (tmp_path / "got_daily" / "20261208" / "node4_v2_trace.json").read_text(
            encoding="utf-8"
        )
    )
    assert trace["inputs"]["commodity_signals"] == 2
    assert trace["counts"]["commodity_signals"] == 2
