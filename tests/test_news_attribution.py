# -*- coding: utf-8 -*-
"""Phase 1：Node 4 AI 新闻→短名单板块归属（白名单/证据闭包/批量预算）。"""

from __future__ import annotations

import asyncio
import json
from datetime import date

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
    make_attribution_shards,
    merge_attributions,
    review_board_attributions,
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


def test_a6_prompt_board_news_block_is_switch_gated(monkeypatch):
    from src.got.nodes.aggregator import AggregatorNode
    from src.got.schemas import NewsContext, SectorDetail

    monkeypatch.delenv("GOT_A6_BOARD_NEWS", raising=False)
    news = NewsContext(
        status="normal", overall_impact="neutral", impact_score=0.0,
        board_news_evidence={"BK01": [{"cluster_id": "c1", "title": "半导体设备订单大增"}]},
    )
    candidate = (
        "半导体",
        SectorDetail(code="BK01", name="半导体", strength_score=70.0, lane_hint="mainline"),
        {"role": "mainline"},
    )
    base_prompt = AggregatorNode._build_glue_prompt([candidate], news, None, None)
    assert "半导体设备订单大增" not in base_prompt

    monkeypatch.setenv("GOT_A6_BOARD_NEWS", "1")
    prompt = AggregatorNode._build_glue_prompt([candidate], news, None, None)
    assert "板块新闻证据" in prompt
    assert "半导体设备订单大增" in prompt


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
