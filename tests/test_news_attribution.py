# -*- coding: utf-8 -*-
"""Phase 1：Node 4 AI 新闻→短名单板块归属（白名单/证据闭包/批量预算）。"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime

import pytest

from src.got.news_attribution import (
    ATTRIBUTION_REVIEW_TASK,
    ATTRIBUTION_TASK,
    PRICE_FILTER_TASK,
    BoardContext,
    attribute_shard,
    build_attribution_prompt,
    build_board_context,
    build_review_prompt,
    filter_price_evidence,
    load_raw_news,
    make_attribution_shards,
    merge_attributions,
    previous_trading_day,
    review_board_attributions,
    rolling_window_bounds_utc,
    run_attribution,
)
from src.got.news_retrieval import NewsCluster, index_news_clusters

D0 = date(2026, 11, 18)

RAW_NEWS = [
    {"title": "半导体设备订单大增", "source": "cls_telegraph", "published_at": "2026-11-18 09:00"},
    {"title": "白酒消费进入旺季", "source": "sina_feed", "published_at": "2026-11-18 10:00"},
    {"title": "光伏组件价格下跌", "source": "eastmoney_kuaixun", "published_at": "2026-11-18 11:00"},
]


def _boards() -> list[BoardContext]:
    return [
        BoardContext(code="BK01", name="半导体", aliases=("半导体", "半导体概念"), family="科技"),
        BoardContext(code="BK02", name="白酒", aliases=("白酒", "白酒概念"), family="消费"),
        BoardContext(code="BK03", name="光伏", aliases=("光伏", "光伏概念"), family="新能源"),
    ]


def _raw() -> list[dict]:
    return [dict(item) for item in RAW_NEWS]


def test_build_board_context_skips_missing_code():
    boards = build_board_context([
        {"code": "BK01", "name": "半导体", "lane_hint": "mainline"},
        {"code": "", "name": "无代码板块"},
        {"sector_name": "持仓板块"},
    ])
    assert [b.code for b in boards] == ["BK01"]
    assert "半导体概念" in boards[0].aliases
    assert "lane=mainline" in boards[0].description


def test_shards_cover_each_cluster_once():
    clusters = index_news_clusters(_raw())
    shards = make_attribution_shards(clusters, max_clusters=2)
    assert sum(len(shard) for shard in shards) == len(clusters)
    ids = [c.cluster_id for shard in shards for c in shard]
    assert len(ids) == len(set(ids))
    assert all(len(shard) <= 2 for shard in shards)


def _first_cluster_id() -> str:
    return index_news_clusters(_raw())[0].cluster_id


def test_attribute_shard_validates_whitelist_and_evidence_closure():
    clusters = index_news_clusters(_raw())
    good = clusters[0].cluster_id
    bad = "not-a-cluster"

    async def llm(task_id, prompt, max_tokens):
        assert task_id == ATTRIBUTION_TASK
        return json.dumps({"attributions": [
            # 合法：缺省 evidence_index → 代表标题
            {"cluster_id": good, "board_code": "BK01", "relevance": 0.8,
             "direction": "positive", "impact": 3, "confidence": 0.7},
            # 非法 board_code
            {"cluster_id": good, "board_code": "BK99", "relevance": 0.8,
             "direction": "positive", "impact": 2, "confidence": 0.7, "evidence_index": 1},
            # 非法 cluster_id
            {"cluster_id": bad, "board_code": "BK01", "relevance": 0.8,
             "direction": "positive", "impact": 2, "confidence": 0.7, "evidence_index": 1},
            # evidence_index 越界
            {"cluster_id": good, "board_code": "BK02", "relevance": 0.8,
             "direction": "negative", "impact": 2, "confidence": 0.7, "evidence_index": 9},
        ]}, ensure_ascii=False)

    result = asyncio.run(attribute_shard(clusters[:1], _boards(), llm, shard_no=1, shard_total=1))
    assert result["status"] == "ok"
    assert len(result["attributions"]) == 1
    item = result["attributions"][0]
    assert item["board_code"] == "BK01"
    assert item["evidence_title"] == "半导体设备订单大增"
    assert result["invalid"] == 3
    assert result["unread_cluster_ids"] == [] or result["unread_cluster_ids"] == [good]


def test_merge_caps_per_cluster_and_marks_conflict():
    cluster_id = "c1"
    results = [{
        "attributions": [
            {"cluster_id": cluster_id, "board_code": "BK01", "relevance": 0.8,
             "direction": "positive", "impact": 2, "confidence": 0.6, "evidence_title": "t"},
            {"cluster_id": cluster_id, "board_code": "BK01", "relevance": 0.8,
             "direction": "negative", "impact": 2, "confidence": 0.9, "evidence_title": "t"},
            {"cluster_id": cluster_id, "board_code": "BK02", "relevance": 0.7,
             "direction": "neutral", "impact": 1, "confidence": 0.5, "evidence_title": "t"},
        ]
    }]
    by_board, stats = merge_attributions(results, cluster_cap=1)
    assert list(by_board) == ["BK01"]  # 每簇只保留置信度最高的一条
    assert stats["conflicts"] == 1
    assert by_board["BK01"][0]["direction"] == "negative"


def test_review_is_one_call_per_batch_and_keeps_negative():
    boards = [
        BoardContext(code=f"BK{i:02d}", name=f"板块{i}", family="族")
        for i in range(1, 13)
    ]
    by_board = {
        board.code: [
            {"cluster_id": "c1", "direction": "positive", "impact": 2,
             "confidence": 0.6, "relevance": 0.8, "title": "利好"},
            {"cluster_id": "c2", "direction": "negative", "impact": 3,
             "confidence": 0.9, "relevance": 0.9, "title": "利空"},
        ]
        for board in boards
    }
    calls = []

    async def llm(task_id, prompt, max_tokens):
        assert task_id == ATTRIBUTION_REVIEW_TASK
        calls.append(prompt)
        codes = [line.split(" | ")[0].replace("### ", "") for line in prompt.splitlines() if line.startswith("### ")]
        return json.dumps({"decisions": [
            {"board_code": code, "keep": [
                {"cluster_id": "c2", "direction": "negative", "impact": 3,
                 "confidence": 0.9, "reason": "利空更强"},
                {"cluster_id": "c1", "direction": "positive", "impact": 2,
                 "confidence": 0.6, "reason": "次优"},
                {"cluster_id": "c1", "direction": "positive", "impact": 2,
                 "confidence": 0.6, "reason": "重复"},
            ]} for code in codes
        ]}, ensure_ascii=False)

    reviewed, stats = asyncio.run(
        review_board_attributions(by_board, boards, llm, batch_boards=10, keep_top=2)
    )
    assert len(calls) == 2  # 12 板块 → 2 批，每批 1 次
    assert stats["review_calls"] == 2
    assert stats["review_status"] == "ok"
    assert all(len(evidence) <= 2 for evidence in reviewed.values())
    assert all(any(item["direction"] == "negative" for item in evidence)
               for evidence in reviewed.values())


def test_run_attribution_end_to_end_budget():
    clusters = index_news_clusters(_raw())
    first = clusters[0].cluster_id
    boards = _boards()
    calls = []

    async def llm(task_id, prompt, max_tokens):
        calls.append(task_id)
        if task_id == ATTRIBUTION_TASK:
            return json.dumps({"attributions": [
                {"cluster_id": first, "board_code": "BK01", "relevance": 0.8,
                 "direction": "positive", "impact": 3, "confidence": 0.8,
                 "evidence_index": 1},
            ]}, ensure_ascii=False)
        return json.dumps({"decisions": [
            {"board_code": "BK01", "keep": [
                {"cluster_id": first, "direction": "positive", "impact": 3,
                 "confidence": 0.8, "reason": "ok"},
            ]},
        ]}, ensure_ascii=False)

    result = asyncio.run(run_attribution(
        _raw(), boards, D0, llm, max_llm_calls=13, review_batch_boards=10,
    ))
    assert result.attribution_trace["status"] == "ok"
    assert result.board_news_evidence["BK01"][0]["cluster_id"] == first
    assert result.board_attribution_coverage["covered"] == 1
    assert result.board_attribution_coverage["boards"] == 3
    assert result.attribution_trace["llm_calls"] == len(calls)
    assert len(calls) == 2  # 1 粗归属 + 1 细审批次


def test_run_attribution_day_void_on_all_failures():
    async def llm(task_id, prompt, max_tokens):
        raise RuntimeError("api down")

    result = asyncio.run(run_attribution(_raw(), _boards(), D0, llm))
    assert result.day_void is True
    assert result.attribution_trace["status"] == "day_void"
    assert result.board_news_evidence == {}


def test_run_attribution_not_evaluated_without_llm():
    result = asyncio.run(run_attribution(_raw(), _boards(), D0, None))
    assert result.attribution_trace["status"] == "not_evaluated"
    assert result.board_news_evidence == {}


def test_review_prompt_lists_batch_codes():
    prompt = build_review_prompt([
        (_boards()[0], [{"cluster_id": "c1", "direction": "negative", "impact": 3,
                         "confidence": 0.8, "title": "利空"}]),
        (_boards()[1], [{"cluster_id": "c2", "direction": "positive", "impact": 1,
                         "confidence": 0.5, "title": "利好"}]),
    ])
    assert "BK01" in prompt and "BK02" in prompt
    assert "本批板块：BK01, BK02" in prompt


def test_strict_schema_adds_event_type_without_review_reason():
    clusters = index_news_clusters(_raw())
    cluster_id = clusters[0].cluster_id

    async def llm(task_id, prompt, max_tokens):
        assert task_id == ATTRIBUTION_TASK
        return json.dumps({"attributions": [
            {"cluster_id": cluster_id, "board_code": "BK01", "relevance": 0.9,
             "direction": "positive", "impact": 3, "confidence": 0.8,
             "evidence_index": 1, "event_type": "order"},
        ]}, ensure_ascii=False)

    result = asyncio.run(attribute_shard(
        clusters[:1], _boards(), llm, shard_no=1, shard_total=1, strict=True,
    ))
    assert result["attributions"][0]["event_type"] == "order"
    strict_prompt = build_attribution_prompt(
        clusters[:1], _boards(), shard_no=1, shard_total=1, strict=True,
    )
    current_prompt = build_attribution_prompt(
        clusters[:1], _boards(), shard_no=1, shard_total=1,
    )
    assert '"event_type"' in strict_prompt
    assert '"event_type"' not in current_prompt
    review_prompt = build_review_prompt(
        [(_boards()[0], [{"cluster_id": cluster_id, "direction": "positive",
                          "impact": 3, "confidence": 0.8, "title": "t",
                          "event_type": "order"}])],
        strict=True,
    )
    assert '"reason":' not in review_prompt


def test_price_filter_drops_price_and_retries_missing():
    by_board = {
        "BK01": [
            {"cluster_id": "c1", "title": "白酒股集体走低，多股跌停", "confidence": 0.9},
            {"cluster_id": "c2", "title": "铁路固定资产投资增长", "confidence": 0.7},
            {"cluster_id": "c3", "title": "缺失决策的条目", "confidence": 0.5},
        ],
    }

    calls = {"n": 0}

    async def llm(task_id, prompt, max_tokens):
        assert task_id == PRICE_FILTER_TASK
        calls["n"] += 1
        if calls["n"] == 1:
            return json.dumps({"decisions": [
                {"id": "BK01|c1|0", "keep": False, "reason": "纯价格"},
                {"id": "BK01|c2|1", "keep": True, "reason": "capex"},
            ]}, ensure_ascii=False)
        return json.dumps({"decisions": [
            {"id": "BK01|c3|2", "keep": True, "reason": "补回缺失"},
        ]}, ensure_ascii=False)

    filtered, stats = asyncio.run(filter_price_evidence(by_board, llm, batch_size=10, max_calls=1))
    assert [item["cluster_id"] for item in filtered["BK01"]] == ["c2", "c3"]
    assert stats["filter_calls"] == 2  # 初次 + 缺失重试
    assert stats["filter_kept"] == 2
    assert stats["filter_dropped"] == 1
    assert stats["filter_missing"] == 0


def test_price_filter_drops_unresolved_missing():
    by_board = {"BK01": [{"cluster_id": "c1", "title": "无法判断", "confidence": 0.5}]}

    async def llm(task_id, prompt, max_tokens):
        assert task_id == PRICE_FILTER_TASK
        # 返回了合法 decisions 列表，但漏掉 c1：这是“个别缺失”，不是整批不可用。
        return json.dumps({"decisions": [
            {"id": "BK01|other|9", "keep": True, "reason": "无关 id"},
        ]})

    filtered, stats = asyncio.run(filter_price_evidence(by_board, llm, batch_size=10, max_calls=1))
    assert filtered == {}
    assert stats["filter_calls"] == 2  # 初次 + 缺失重试
    assert stats["filter_missing"] == 1
    assert stats["filter_missing_dropped"] == 1
    assert stats["filter_dropped"] == 1
    assert stats["filter_kept"] == 0
    assert stats["filter_fail_open_items"] == 0


def test_price_filter_keeps_whole_batch_on_empty_response():
    by_board = {"BK01": [
        {"cluster_id": "c1", "title": "白酒股集体走低，多股跌停", "confidence": 0.9},
        {"cluster_id": "c2", "title": "铁路固定资产投资增长", "confidence": 0.7},
    ]}

    async def llm(task_id, prompt, max_tokens):
        assert task_id == PRICE_FILTER_TASK
        return ""  # 网络/解析失败：整批不可用

    filtered, stats = asyncio.run(filter_price_evidence(by_board, llm, batch_size=10, max_calls=1))
    assert [item["cluster_id"] for item in filtered["BK01"]] == ["c1", "c2"]
    assert stats["filter_calls"] == 1  # 不把空返回当缺失重试
    assert stats["filter_kept"] == 2
    assert stats["filter_dropped"] == 0
    assert stats["filter_missing"] == 0
    assert stats["filter_fail_open_items"] == 2
    assert stats["filter_unavailable_batches"] == 1
    assert stats["filter_status"] == "partial"


def test_attribution_prompt_numbers_titles_within_cluster():
    cluster = NewsCluster(
        cluster_id="c1",
        representative={"title": "标题A"},
        members=[{"title": "标题B"}],
        similarity=None,
    )
    prompt = build_attribution_prompt([cluster], _boards(), shard_no=1, shard_total=1)
    assert "[c1] 1) 标题A | 2) 标题B" in prompt
    assert "不是分片行号" in prompt


@pytest.fixture()
def isolated_news_db(tmp_path):
    from src.storage import DatabaseManager

    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'news_attr.db'}")
    try:
        yield db
    finally:
        DatabaseManager.reset_instance()


def _insert_raw_news(session, title, created_at, fetched_date, source="cls"):
    from src.storage import Node4RawNewsRecord

    session.add(Node4RawNewsRecord(
        title_normalized=title,
        title_original=title,
        source=source,
        fetched_date=fetched_date,
        first_seen_date=fetched_date,
        last_seen_date=fetched_date,
        created_at=created_at,
    ))


def test_load_raw_news_rolling_window_cross_midnight(isolated_news_db):
    """T-1 15:00–23:59 进入次日；T-1 早盘与 as_of 13:30 后不泄漏。"""
    from src.storage import Node4RawNewsRecord

    as_of = date(2026, 12, 15)  # Tuesday；前一交易日 Monday 2026-12-14
    t_prev = date(2026, 12, 14)
    rows = [
        ("T-1 14:59", datetime(2026, 12, 14, 6, 59), t_prev),      # 14:59 Shanghai → excluded
        ("T-1 15:00", datetime(2026, 12, 14, 7, 0), t_prev),       # 15:00 Shanghai → included
        ("T-1 18:00", datetime(2026, 12, 14, 10, 0), t_prev),      # 18:00 Shanghai → included
        ("T-1 23:59", datetime(2026, 12, 14, 15, 59), t_prev),     # 23:59 Shanghai → included
        ("as_of 09:00", datetime(2026, 12, 15, 1, 0), as_of),      # 09:00 Shanghai → included
        ("as_of 14:00", datetime(2026, 12, 15, 6, 0), as_of),      # 14:00 Shanghai → excluded
    ]
    with isolated_news_db.get_session() as session:
        for title, created_at, fetched_date in rows:
            _insert_raw_news(session, title, created_at, fetched_date)
        _insert_raw_news(session, "legacy as_of null", datetime(2026, 12, 15, 0, 0), as_of)
        _insert_raw_news(session, "legacy prev null", datetime(2026, 12, 14, 0, 0), t_prev)
        session.flush()
        session.query(Node4RawNewsRecord).filter(
            Node4RawNewsRecord.title_original.in_(["legacy as_of null", "legacy prev null"])
        ).update({Node4RawNewsRecord.created_at: None}, synchronize_session=False)
        session.commit()

    result = load_raw_news(as_of)
    titles = {item["title"] for item in result}
    assert titles == {
        "T-1 15:00", "T-1 18:00", "T-1 23:59", "as_of 09:00", "legacy as_of null",
    }
    assert "T-1 14:59" not in titles
    assert "as_of 14:00" not in titles
    assert "legacy prev null" not in titles

    # created_at DESC, id DESC；NULL created_at 的 legacy 行兜底但排后
    assert [item["title"] for item in result[:4]] == [
        "as_of 09:00", "T-1 23:59", "T-1 18:00", "T-1 15:00",
    ]
    assert result[0]["source"] == "cls"
    assert result[0]["fetched_date"] == "2026-12-15"

    limited = load_raw_news(as_of, limit=2)
    assert [item["title"] for item in limited] == ["as_of 09:00", "T-1 23:59"]


def test_rolling_window_bounds_utc_naive_and_weekend_fallback():
    trading_day = lambda d: d.weekday() < 5
    start, end = rolling_window_bounds_utc(date(2026, 12, 15), is_trading_day=trading_day)
    assert start == datetime(2026, 12, 14, 7, 0)       # T-1 15:00 Shanghai = 07:00 UTC
    assert end == datetime(2026, 12, 15, 5, 30)        # as_of 13:30 Shanghai = 05:30 UTC
    assert start.tzinfo is None and end.tzinfo is None

    # Monday 2026-12-14 → previous trading day Friday 2026-12-11
    assert previous_trading_day(date(2026, 12, 14), is_trading_day=trading_day) == date(2026, 12, 11)
    monday_start, monday_end = rolling_window_bounds_utc(
        date(2026, 12, 14), is_trading_day=trading_day,
    )
    assert monday_start == datetime(2026, 12, 11, 7, 0)
    assert monday_end == datetime(2026, 12, 14, 5, 30)

    # 日历异常 fail-open 到 as_of - 1 个自然日
    def _calendar_down(_day):
        raise RuntimeError("calendar unavailable")

    assert previous_trading_day(date(2026, 12, 14), is_trading_day=_calendar_down) == date(2026, 12, 13)


def test_load_raw_news_monday_uses_previous_friday_window(isolated_news_db):
    as_of = date(2026, 12, 14)  # Monday
    friday = date(2026, 12, 11)
    thursday = date(2026, 12, 10)
    with isolated_news_db.get_session() as session:
        _insert_raw_news(session, "Thursday 15:00", datetime(2026, 12, 10, 7, 0), thursday)
        _insert_raw_news(session, "Friday 15:00", datetime(2026, 12, 11, 7, 0), friday)
        _insert_raw_news(session, "Sunday 15:00", datetime(2026, 12, 13, 7, 0), date(2026, 12, 13))
        _insert_raw_news(session, "Monday 09:00", datetime(2026, 12, 14, 1, 0), as_of)
        session.commit()

    result = load_raw_news(as_of, is_trading_day=lambda d: d.weekday() < 5)
    # Friday 15:00 Shanghai → Monday 13:30 Shanghai：周末盘后新闻也在窗口内
    assert [item["title"] for item in result] == [
        "Monday 09:00", "Sunday 15:00", "Friday 15:00",
    ]
    assert "Thursday 15:00" not in {item["title"] for item in result}


def test_attribute_shard_accepts_second_title_index():
    cluster = NewsCluster(
        cluster_id="c1",
        representative={"title": "标题A"},
        members=[{"title": "标题B"}],
        similarity=None,
    )

    async def llm(task_id, prompt, max_tokens):
        return json.dumps({"attributions": [
            {"cluster_id": "c1", "board_code": "BK01", "relevance": 0.8,
             "direction": "positive", "impact": 2, "confidence": 0.7,
             "evidence_index": 2},
        ]})

    result = asyncio.run(attribute_shard([cluster], _boards(), llm, shard_no=1, shard_total=1))
    assert result["invalid"] == 0
    assert len(result["attributions"]) == 1
    assert result["attributions"][0]["evidence_title"] == "标题B"
