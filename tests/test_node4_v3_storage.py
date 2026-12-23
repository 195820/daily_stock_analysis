# -*- coding: utf-8 -*-
"""Node 4 v3.0 Phase 1C 存储契约与 SQLite 迁移回归。

覆盖：
1. 新库 ORM 列 / 新表 / 新索引与既有表列保留；
2. 旧库迁移：raw_news 7 列 + board_ledger 10 列 + catalyst_events 5 列；
3. 旧 raw_news 行按归一化 published_at / source_type / raw_key 回填；
4. 迁移幂等（重复初始化不重复追加列 / 不篡改已回填值）。
"""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from src.got.node4.normalization import compute_raw_key
from src.storage import (
    CatalystEventRecord,
    DatabaseManager,
    Node4BoardLedgerRecord,
    Node4ClusterRegistryRecord,
    Node4RawNewsRecord,
    Node4SlowBurnStateRecord,
)

RAW_NEWS_V3_COLUMNS = {
    "raw_key",
    "source_type",
    "snippet",
    "level",
    "is_important",
    "cluster_id",
    "is_digest",
}
BOARD_LEDGER_V3_COLUMNS = {
    "cluster_id",
    "is_macro_only",
    "sources_seen",
    "relevance_tier",
    "magnitude_tier",
    "is_scheduled",
    "is_quantified",
    "horizon_type",
    "is_trend_innovation",
    "physical_chain",
}
CATALYST_V3_COLUMNS = {
    "is_scheduled",
    "is_quantified",
    "schedule_basis",
    "last_matched_cluster_id",
    "matched_evidence_ids",
}


@pytest.fixture()
def db_path(tmp_path):
    DatabaseManager.reset_instance()
    path = tmp_path / "node4_v3.db"
    yield str(path)
    DatabaseManager.reset_instance()


def _table_names(path: str) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        return {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    finally:
        conn.close()


def _columns(path: str, table: str) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    finally:
        conn.close()


def _index_names(path: str, table: str) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        return {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='index' AND tbl_name=?",
                (table,),
            ).fetchall()
        }
    finally:
        conn.close()


def _make_old_schema(path: str) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE node4_raw_news (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title_normalized VARCHAR(200) NOT NULL,
                title_original TEXT NOT NULL,
                source VARCHAR(50) NOT NULL,
                fetched_date DATE NOT NULL,
                first_seen_date DATE NOT NULL,
                last_seen_date DATE NOT NULL,
                appearance_count INTEGER,
                appearance_count_run_based INTEGER DEFAULT 0,
                lifecycle_state VARCHAR(20),
                url VARCHAR(500),
                published_at VARCHAR(32),
                url_canonical VARCHAR(500),
                platform VARCHAR(32),
                platforms VARCHAR(200),
                rank INTEGER,
                heat FLOAT,
                snapshot_count INTEGER DEFAULT 0,
                created_at DATETIME,
                updated_at DATETIME
            );

            CREATE TABLE node4_board_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id VARCHAR(64) NOT NULL,
                event_kind VARCHAR(32) NOT NULL,
                board_code VARCHAR(16),
                board_name VARCHAR(64),
                title TEXT NOT NULL,
                summary TEXT,
                source VARCHAR(50),
                url VARCHAR(500),
                published_at VARCHAR(32),
                stock_code VARCHAR(16),
                signal_bucket VARCHAR(32),
                content_tag VARCHAR(32),
                direction VARCHAR(16),
                trigger_terms TEXT,
                confidence FLOAT,
                mention_count INTEGER,
                first_seen_date DATE NOT NULL,
                last_seen_date DATE NOT NULL,
                created_at DATETIME,
                updated_at DATETIME
            );

            CREATE TABLE catalyst_events (
                event_id VARCHAR(64) PRIMARY KEY,
                event_date DATE NOT NULL,
                event_type VARCHAR(20) NOT NULL,
                title TEXT NOT NULL,
                sector VARCHAR(50) NOT NULL,
                impact_level INTEGER,
                direction VARCHAR(10),
                confidence FLOAT,
                consensus_expectation TEXT,
                source VARCHAR(30) NOT NULL,
                category_tag VARCHAR(10),
                is_global BOOLEAN,
                source_news VARCHAR(200),
                affected_sectors TEXT,
                evidence_tier VARCHAR(12),
                source_url VARCHAR(500),
                created_at DATETIME,
                updated_at DATETIME,
                expires_at DATE
            );

            CREATE TABLE node4_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lifecycle_state VARCHAR(20),
                last_seen DATE,
                category VARCHAR(32),
                first_seen DATE,
                mention_count_run_based INTEGER DEFAULT 0
            );
            """
        )
        conn.execute(
            "INSERT INTO node4_raw_news "
            "(title_normalized, title_original, source, fetched_date, "
            "first_seen_date, last_seen_date, published_at) VALUES "
            "('央行明年养老金将适当提高', '央行：明年养老金将适当提高', 'cls', "
            "'2026-12-22', '2026-12-22', '2026-12-22', '2026-12-21 10:00:00')"
        )
        conn.execute(
            "INSERT INTO node4_raw_news "
            "(title_normalized, title_original, source, fetched_date, "
            "first_seen_date, last_seen_date, published_at) VALUES "
            "('openaigptada', 'OpenAI GPT-Ada', 'openai_blog', "
            "'2026-12-22', '2026-12-22', '2026-12-22', "
            "'2026-12-21T18:30:00.123456')"
        )
        conn.execute(
            "INSERT INTO node4_raw_news "
            "(title_normalized, title_original, source, fetched_date, "
            "first_seen_date, last_seen_date, published_at) VALUES "
            "('无时间快讯', '无时间快讯', 'sina', '2026-12-22', "
            "'2026-12-22', '2026-12-22', '')"
        )
        conn.execute(
            "INSERT INTO node4_raw_news "
            "(title_normalized, title_original, source, fetched_date, "
            "first_seen_date, last_seen_date, published_at) VALUES "
            "('带偏移快讯', '带偏移快讯', 'eastmoney', '2026-12-22', "
            "'2026-12-22', '2026-12-22', '2026-12-21T18:30:00+08:00')"
        )
        conn.execute(
            "INSERT INTO node4_board_ledger "
            "(item_id, event_kind, board_code, title, content_tag, "
            "first_seen_date, last_seen_date) VALUES "
            "('item-old', 'raw_news', '880703', '旧台账', 'macro', "
            "'2026-12-21', '2026-12-22')"
        )
        conn.execute(
            "INSERT INTO catalyst_events "
            "(event_id, event_date, event_type, title, sector, source) VALUES "
            "('old-ev', '2026-12-25', 'narrative', '旧事件', '半导体', 'manual')"
        )
        conn.commit()
    finally:
        conn.close()


def test_fresh_schema_creates_v3_columns_tables_and_indexes(db_path):
    DatabaseManager(db_url=f"sqlite:///{db_path}")

    tables = _table_names(db_path)
    assert {"node4_cluster_registry", "node4_slow_burn_state"} <= tables
    assert "node4_events" in tables

    raw_cols = _columns(db_path, "node4_raw_news")
    assert RAW_NEWS_V3_COLUMNS <= raw_cols
    assert {"title_original", "published_at", "url", "lifecycle_state"} <= raw_cols
    assert {
        "idx_raw_news_cluster_pub",
        "idx_raw_news_raw_key",
        "ix_raw_news_source_date",
    } <= _index_names(db_path, "node4_raw_news")

    ledger_cols = _columns(db_path, "node4_board_ledger")
    assert BOARD_LEDGER_V3_COLUMNS <= ledger_cols
    assert {"item_id", "board_code", "signal_bucket", "content_tag"} <= ledger_cols

    catalyst_cols = _columns(db_path, "catalyst_events")
    assert CATALYST_V3_COLUMNS <= catalyst_cols
    assert {"event_id", "affected_sectors", "evidence_tier", "source_url"} <= catalyst_cols

    assert "idx_cluster_reg_last_seen" in _index_names(db_path, "node4_cluster_registry")
    assert "idx_slow_burn_status_last" in _index_names(db_path, "node4_slow_burn_state")

    # 新 ORM 可读写且默认值生效。
    db = DatabaseManager.get_instance()
    with db.get_session() as session:
        session.add(
            Node4RawNewsRecord(
                title_normalized="openaigptada",
                title_original="OpenAI GPT-Ada",
                source="openai_blog",
                fetched_date=date(2026, 12, 22),
                first_seen_date=date(2026, 12, 22),
                last_seen_date=date(2026, 12, 22),
                raw_key="k1",
                source_type="global_tech",
                snippet="正文样本",
                level="A",
                is_important=True,
                cluster_id="cls:abc",
            )
        )
        session.add(
            Node4BoardLedgerRecord(
                item_id="item-1",
                event_kind="raw_news",
                board_code="880703",
                title="测试",
                first_seen_date=date(2026, 12, 22),
                last_seen_date=date(2026, 12, 22),
                cluster_id="cls:abc",
                sources_seen='["cls", "sina"]',
            )
        )
        session.add(
            Node4ClusterRegistryRecord(
                cluster_id="cls:abc",
                first_seen_date="2026-12-20",
                last_seen_date="2026-12-22",
                first_member_title="OpenAI GPT-Ada",
                centroid_embedding="[0.1, 0.2]",
                member_ids='["k1"]',
                sources_seen='["openai_blog"]',
                mention_count_30d=1,
            )
        )
        session.add(
            Node4SlowBurnStateRecord(
                cluster_id="cls:abc",
                title="OpenAI GPT-Ada",
                board_code="880703",
                board_codes='["880703"]',
                first_seen_date="2026-12-20",
                last_seen_date="2026-12-22",
                mention_count=1,
                sources_seen='["openai_blog"]',
                evidence_ids='["ev1"]',
            )
        )
        session.add(
            CatalystEventRecord(
                event_id="node4:cls:abc:2026-12-25",
                event_date=date(2026, 12, 25),
                event_type="narrative",
                title="测试日历",
                sector="半导体",
                source="node4_event",
                is_scheduled=True,
                is_quantified=True,
                schedule_basis="hard_schedule",
                last_matched_cluster_id="cls:abc",
                matched_evidence_ids='["ev1"]',
            )
        )
        session.commit()

    with db.get_session() as session:
        raw = session.query(Node4RawNewsRecord).filter_by(raw_key="k1").one()
        assert raw.source_type == "global_tech"
        assert raw.is_important is True
        assert raw.is_digest is False
        assert raw.cluster_id == "cls:abc"
        ledger = session.query(Node4BoardLedgerRecord).filter_by(item_id="item-1").one()
        assert ledger.is_macro_only is False
        assert ledger.sources_seen == '["cls", "sina"]'
        reg = session.get(Node4ClusterRegistryRecord, "cls:abc")
        assert reg.mention_count_30d == 1
        slow = session.get(Node4SlowBurnStateRecord, "cls:abc")
        assert slow.status == "warming_up"
        assert slow.observed_trading_days == 0
        catalyst = session.get(CatalystEventRecord, "node4:cls:abc:2026-12-25")
        assert catalyst.is_scheduled is True
        assert catalyst.schedule_basis == "hard_schedule"
        assert catalyst.last_matched_cluster_id == "cls:abc"


def test_old_schema_migration_backfills_and_is_idempotent(db_path):
    _make_old_schema(db_path)

    DatabaseManager(db_url=f"sqlite:///{db_path}")

    raw_cols = _columns(db_path, "node4_raw_news")
    assert RAW_NEWS_V3_COLUMNS <= raw_cols
    assert {
        "idx_raw_news_cluster_pub",
        "idx_raw_news_raw_key",
    } <= _index_names(db_path, "node4_raw_news")
    assert BOARD_LEDGER_V3_COLUMNS <= _columns(db_path, "node4_board_ledger")
    assert CATALYST_V3_COLUMNS <= _columns(db_path, "catalyst_events")
    assert _columns(db_path, "node4_events") == {
        "id",
        "lifecycle_state",
        "last_seen",
        "category",
        "first_seen",
        "mention_count_run_based",
    }

    conn = sqlite3.connect(db_path)
    try:
        raw_rows = conn.execute(
            "SELECT id, source, published_at, source_type, raw_key "
            "FROM node4_raw_news ORDER BY id"
        ).fetchall()
        ledger_row = conn.execute(
            "SELECT item_id, content_tag, is_macro_only, sources_seen, "
            "is_scheduled, is_quantified FROM node4_board_ledger"
        ).fetchone()
        catalyst_row = conn.execute(
            "SELECT event_id, is_scheduled, is_quantified, schedule_basis, "
            "last_matched_cluster_id, matched_evidence_ids FROM catalyst_events"
        ).fetchone()
    finally:
        conn.close()

    expected = [
        (1, "cls", "2026-12-21 02:00:00", "cls", "央行：明年养老金将适当提高"),
        (2, "openai_blog", "2026-12-21 18:30:00", "global_tech", "OpenAI GPT-Ada"),
        (3, "sina", "", "sina", "无时间快讯"),
        (4, "eastmoney", "2026-12-21 10:30:00", "eastmoney", "带偏移快讯"),
    ]
    assert len(raw_rows) == len(expected)
    for row, (row_id, source, pub, source_type, title) in zip(raw_rows, expected):
        assert row[0] == row_id
        assert row[1] == source
        assert row[2] == pub
        assert row[3] == source_type
        assert row[4] == compute_raw_key(source, pub, title)
        assert row[4]

    assert ledger_row == ("item-old", "macro", 0, None, 0, 0)
    assert catalyst_row == ("old-ev", 0, 0, None, None, None)

    # 重复初始化/迁移幂等：列集合、索引与回填结果不变。
    DatabaseManager.reset_instance()
    DatabaseManager(db_url=f"sqlite:///{db_path}")

    assert RAW_NEWS_V3_COLUMNS <= _columns(db_path, "node4_raw_news")
    assert BOARD_LEDGER_V3_COLUMNS <= _columns(db_path, "node4_board_ledger")
    assert CATALYST_V3_COLUMNS <= _columns(db_path, "catalyst_events")
    assert {
        "idx_raw_news_cluster_pub",
        "idx_raw_news_raw_key",
    } <= _index_names(db_path, "node4_raw_news")

    conn = sqlite3.connect(db_path)
    try:
        raw_rows_after = conn.execute(
            "SELECT id, source, published_at, source_type, raw_key "
            "FROM node4_raw_news ORDER BY id"
        ).fetchall()
        ledger_row_after = conn.execute(
            "SELECT item_id, content_tag, is_macro_only, sources_seen, "
            "is_scheduled, is_quantified FROM node4_board_ledger"
        ).fetchone()
        catalyst_row_after = conn.execute(
            "SELECT event_id, is_scheduled, is_quantified, schedule_basis, "
            "last_matched_cluster_id, matched_evidence_ids FROM catalyst_events"
        ).fetchone()
    finally:
        conn.close()

    assert raw_rows_after == raw_rows
    assert ledger_row_after == ledger_row
    assert catalyst_row_after == catalyst_row
