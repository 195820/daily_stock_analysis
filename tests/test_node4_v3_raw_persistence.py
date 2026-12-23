# -*- coding: utf-8 -*-
"""Node 4 v3.0 Phase 1D：原始新闻持久化 / 72h 窗口 / 簇回写单测。

仅使用临时 SQLite，不触网、不调用 LLM。
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime

import pytest

from src.got.news_attribution import (
    load_raw_news_window,
    update_raw_news_cluster_ids,
)
from src.got.nodes.news_analysis import NewsAnalysisNode


@pytest.fixture()
def isolated_db(tmp_path):
    from src.storage import DatabaseManager

    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'node4_raw_v3.db'}")
    try:
        yield db
    finally:
        DatabaseManager.reset_instance()


def _node() -> NewsAnalysisNode:
    return NewsAnalysisNode(use_mock=True)


def _insert_raw(session, *, title, created_at, published_at="", source="cls",
                raw_key="", cluster_id="", snippet="", level="",
                is_important=0, is_digest=0, fetched_date=date(2026, 12, 22)):
    from src.storage import Node4RawNewsRecord

    row = Node4RawNewsRecord(
        title_normalized=title,
        title_original=title,
        source=source,
        fetched_date=fetched_date,
        first_seen_date=fetched_date,
        last_seen_date=fetched_date,
        created_at=created_at,
        published_at=published_at,
        raw_key=raw_key,
        source_type=None,
        snippet=snippet,
        level=level,
        is_important=is_important,
        is_digest=is_digest,
        cluster_id=cluster_id,
    )
    session.add(row)
    return row


def test_persist_new_row_normalizes_and_attaches_raw_key_to_all_originals(isolated_db):
    from src.storage import Node4RawNewsRecord

    node = _node()
    first = {
        "title": "美联储宣布降息。",
        "source": "cls_telegraph",
        "published_date": "2026-12-22 09:00:00",
        "snippet": "正文内容",
        "level": "A",
        "is_digest": True,
    }
    second = {
        "title": "美联储宣布降息",
        "source": "cls_telegraph",
        "published_date": "2026-12-22 09:00:00",
        "summary": "不应覆盖主行",
    }
    raw_pool = [first, second]

    persisted, updated = node._persist_raw_news(raw_pool, as_of=date(2026, 12, 22))

    assert (persisted, updated) == (1, 0)
    assert first["raw_key"] and second["raw_key"] == first["raw_key"]
    assert len(first["raw_key"]) == 16
    assert isinstance(first["raw_id"], int) and first["raw_id"] > 0
    assert second["raw_id"] == first["raw_id"]
    # 原始 published_date 保留，published_at 为 UTC-naive 归一化值（09:00 上海 → 01:00 UTC）
    assert first["published_date"] == "2026-12-22 09:00:00"
    assert first["published_at"] == "2026-12-22 01:00:00"

    with isolated_db.get_session() as session:
        rows = session.query(Node4RawNewsRecord).all()
        assert len(rows) == 1
        row = rows[0]
        assert row.id == first["raw_id"]
        assert row.raw_key == first["raw_key"]
        assert row.source_type == "cls"
        assert row.snippet == "正文内容"
        assert row.level == "A"
        # level=A 即使未显式给 is_important 也落真
        assert bool(row.is_important) is True
        assert bool(row.is_digest) is True
        assert row.published_at == "2026-12-22 01:00:00"


def test_persist_existing_row_fills_missing_new_fields_and_keeps_cluster_id(isolated_db):
    from src.storage import Node4RawNewsRecord

    node = _node()
    with isolated_db.get_session() as session:
        _insert_raw(
            session,
            title="某产业政策落地",
            source="cls",
            created_at=datetime(2026, 12, 22, 1, 0, 0),
            published_at="2026-12-22 01:00:00",
            raw_key="existing-key-123",
            cluster_id="cls:keep-me",
            snippet="",
            level="",
            fetched_date=date(2026, 12, 22),
        )
        session.commit()

    item = {
        "title": "某产业政策落地",
        "source": "cls",
        "published_date": "2026-12-22 09:00:00",
        "snippet": "补齐正文",
        "level": "B",
        "is_important": True,
        "is_digest": True,
    }
    persisted, updated = node._persist_raw_news([item], as_of=date(2026, 12, 22))

    assert (persisted, updated) == (0, 1)
    assert item["raw_key"] == "existing-key-123"
    assert item["raw_id"] > 0
    with isolated_db.get_session() as session:
        row = session.query(Node4RawNewsRecord).one()
        assert row.cluster_id == "cls:keep-me"
        assert row.snippet == "补齐正文"
        assert row.level == "B"
        assert bool(row.is_important) is True
        assert bool(row.is_digest) is True
        assert row.source_type == "cls"

    # 再次持久化：非空字段不覆盖，返回更新计数
    item2 = {
        "title": "某产业政策落地",
        "source": "cls",
        "snippet": "新正文不应覆盖",
        "summary": "fallback",
    }
    persisted2, updated2 = node._persist_raw_news([item2], as_of=date(2026, 12, 22))
    assert (persisted2, updated2) == (0, 1)
    with isolated_db.get_session() as session:
        row = session.query(Node4RawNewsRecord).one()
        assert row.snippet == "补齐正文"
        assert row.cluster_id == "cls:keep-me"


def test_persist_summary_fallback_and_utc_normalization_variants(isolated_db):
    from src.storage import Node4RawNewsRecord

    node = _node()
    items = [
        {
            "title": "中文快讯",
            "source": "sina",
            "published_date": "2026-12-22 09:00:00",
            "summary": "摘要兜底",
        },
        {
            "title": "带偏移量",
            "source": "eastmoney",
            "published_date": "2026-12-22T09:00:00+08:00",
        },
        {
            "title": "海外科技",
            "source": "global_tech",
            "published_date": "2026-12-22 09:00:00",
        },
    ]
    persisted, updated = node._persist_raw_news(items, as_of=date(2026, 12, 22))
    assert (persisted, updated) == (3, 0)

    with isolated_db.get_session() as session:
        by_source = {row.source: row for row in session.query(Node4RawNewsRecord).all()}
        # 无时区中文源按 Asia/Shanghai → UTC
        assert by_source["sina"].published_at == "2026-12-22 01:00:00"
        # 带偏移量按原偏移转 UTC
        assert by_source["eastmoney"].published_at == "2026-12-22 01:00:00"
        # 海外 UTC-naive 渠道原样按 UTC 解释
        assert by_source["global_tech"].published_at == "2026-12-22 09:00:00"
        assert by_source["sina"].snippet == "摘要兜底"
        assert by_source["sina"].source_type == "sina"
        assert by_source["global_tech"].source_type == "global_tech"


def test_load_raw_news_window_main_late_capture_and_exclusion(isolated_db):
    with isolated_db.get_session() as session:
        main = _insert_raw(
            session,
            title="窗口主条目",
            created_at=datetime(2026, 12, 20, 12, 0, 0),
            published_at="2026-12-20 12:00:00",
            raw_key="key-main",
            cluster_id="cls:main",
            snippet="主条目正文",
            level="A",
            is_important=1,
            is_digest=1,
        )
        late = _insert_raw(
            session,
            title="迟到补采条目",
            # 发布时间早于 start，但 created_at 在窗口内且在 start-24h 之后
            created_at=datetime(2026, 12, 21, 10, 0, 0),
            published_at="2026-12-19 12:00:00",
            raw_key="key-late",
        )
        _insert_raw(
            session,
            title="过旧迟到条目",
            created_at=datetime(2026, 12, 21, 11, 0, 0),
            published_at="2026-12-18 12:00:00",
            raw_key="key-old",
        )
        _insert_raw(
            session,
            title="窗口外旧条目",
            created_at=datetime(2026, 12, 15, 10, 0, 0),
            published_at="2026-12-15 10:00:00",
            raw_key="key-out",
        )
        session.commit()
        main_id = main.id
        late_id = late.id

    rows = load_raw_news_window(
        "2026-12-20 00:00:00",
        "2026-12-22 00:00:00",
    )
    by_title = {row["title"]: row for row in rows}
    assert set(by_title) == {"窗口主条目", "迟到补采条目"}

    main_row = by_title["窗口主条目"]
    assert main_row["raw_id"] == main_id
    assert main_row["id"] == main_id
    assert main_row["raw_key"] == "key-main"
    assert main_row["source_type"] == "cls"
    assert main_row["snippet"] == "主条目正文"
    assert main_row["level"] == "A"
    assert main_row["is_important"] is True
    assert main_row["cluster_id"] == "cls:main"
    assert main_row["is_digest"] is True
    assert main_row["published_at"] == "2026-12-20 12:00:00"
    assert main_row["created_at"] == "2026-12-20 12:00:00"
    assert main_row["published_date"] == "2026-12-22"

    assert by_title["迟到补采条目"]["id"] == late_id
    assert by_title["迟到补采条目"]["raw_key"] == "key-late"

    # 也接受 datetime 边界
    dt_rows = load_raw_news_window(
        datetime(2026, 12, 20, 0, 0, 0),
        datetime(2026, 12, 22, 0, 0, 0),
    )
    assert {row["title"] for row in dt_rows} == {"窗口主条目", "迟到补采条目"}


def test_load_raw_news_window_db_error_returns_empty(isolated_db, monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(isolated_db, "session_scope", _boom)
    assert load_raw_news_window("2026-12-20 00:00:00", "2026-12-22 00:00:00") == []


def test_update_raw_news_cluster_ids_batch(isolated_db):
    from src.storage import Node4RawNewsRecord

    with isolated_db.get_session() as session:
        _insert_raw(
            session, title="条目A", created_at=datetime(2026, 12, 20, 1, 0, 0),
            published_at="2026-12-20 01:00:00", raw_key="key-a",
        )
        _insert_raw(
            session, title="条目B", created_at=datetime(2026, 12, 20, 2, 0, 0),
            published_at="2026-12-20 02:00:00", raw_key="key-b",
        )
        session.commit()

    count = update_raw_news_cluster_ids({"key-a": "cls:1", "key-b": "cls:1"})
    assert count == 2
    with isolated_db.get_session() as session:
        by_key = {
            row.raw_key: row.cluster_id
            for row in session.query(Node4RawNewsRecord).all()
        }
    assert by_key == {"key-a": "cls:1", "key-b": "cls:1"}


def test_fetch_news_appends_wallstreetcn_on_diagnostics_error(monkeypatch):
    from src.got import news_feeds
    from src.got.nodes import news_analysis as news_module

    merged = [{"title": "测试", "source": "cls"}]
    raw_pool = list(merged)
    stats = {"cls": 1, "wallstreetcn": 0}

    monkeypatch.setattr(
        news_module,
        "fetch_all_news_pool",
        lambda skip_sources=(): (list(merged), list(raw_pool), dict(stats)),
    )
    monkeypatch.setattr(
        news_feeds,
        "get_last_feed_diagnostics",
        lambda: {"wallstreetcn": {"status": "error", "error": "timeout"}},
        raising=False,
    )

    node = _node()
    _merged, _raw_pool, quality = asyncio.run(
        node._fetch_news(skip_sources=(), include_intelligence=False)
    )
    assert "wallstreetcn" in quality.fetch_failed_fields
