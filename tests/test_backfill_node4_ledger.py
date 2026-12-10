# -*- coding: utf-8 -*-
"""Offline Node 4 ledger backfill tool tests (tmp SQLite, no network/LLM).

Coverage: CLI flags, dry-run zero writes, true-biz-date grouping, HK routine
disclosure filtering, (normalized title, source) dedupe, sidecar origin marker,
same-day rerun idempotence, and absence of calendar/archive side effects.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts" / "backfill_node4_ledger.py"

AS_OF = "2026-12-09"
HK_TITLE = "某港股减持100万股"
HK_URL = "https://finance.sina.com.cn/stock/hkstock/2026-12-08/doc.shtml"


# --------------------------------------------------------------------------- #
# 模块 / 假件
# --------------------------------------------------------------------------- #
@pytest.fixture()
def backfill_module():
    spec = importlib.util.spec_from_file_location(
        "backfill_node4_ledger_under_test", SCRIPT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def ledger_db(tmp_path):
    from src.storage import DatabaseManager

    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'ledger.db'}")
    try:
        yield db
    finally:
        DatabaseManager.reset_instance()


def _fake_vocab() -> SimpleNamespace:
    entry = SimpleNamespace(
        code="880001",
        name="半导体",
        board_type="industry",
        aliases=(),
        family="",
        description="",
    )
    by_code = {entry.code: entry}
    by_name = {entry.name: entry}

    def resolve(ref):
        text = str(ref or "").strip()
        return by_code.get(text) or by_name.get(text)

    return SimpleNamespace(
        entries=[entry],
        by_code=by_code,
        by_name=by_name,
        resolve=resolve,
        status={"status": "ok"},
        stock_to_boards={},
        board_members={},
    )


def _create_source_db(path: Path) -> None:
    """Synthetic node4_raw_news with fallback dates, HK noise and duplicates."""
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            """
            CREATE TABLE node4_raw_news (
                id INTEGER PRIMARY KEY,
                title_original TEXT NOT NULL,
                source TEXT,
                url TEXT,
                published_at TEXT,
                fetched_date TEXT,
                first_seen_date TEXT,
                last_seen_date TEXT
            )
            """
        )
        rows = [
            # 12-08: one kept, one punctuation duplicate, one HK disclosure,
            # one same title/different source, one bad published_at duplicate.
            (1, "半导体龙头获政策支持", "sina", "https://example.com/a",
             "2026-12-08 09:10:00", "2026-12-08", "2026-12-08", "2026-12-08"),
            (2, "半导体龙头获政策支持！", "sina", "https://example.com/b",
             "2026-12-08 09:20:00", "2026-12-08", "2026-12-08", "2026-12-08"),
            (3, HK_TITLE, "sina", HK_URL,
             "2026-12-08T10:00:00", "2026-12-08", "2026-12-08", "2026-12-08"),
            (4, "白酒消费回暖", "cls", "https://example.com/c",
             None, "2026-12-08", "2026-12-07", "2026-12-08"),
            (5, "银行板块资金流入", "eastmoney", "https://example.com/d",
             "", "2026-12-06", None, "2026-12-06"),
            (6, "旧闻不应回填", "sina", "https://example.com/e",
             "2026-11-01T08:00:00", "2026-11-01", "2026-11-01", "2026-11-01"),
            (7, "未来新闻不应回填", "cls", "https://example.com/f",
             "2026-12-10T08:00:00", "2026-12-10", "2026-12-10", "2026-12-10"),
            (8, "半导体龙头获政策支持", "cls", "https://example.com/g",
             "2026-12-08 11:00:00", "2026-12-08", "2026-12-08", "2026-12-08"),
            (9, "半导体龙头获政策支持", "sina", "https://example.com/h",
             "not-a-date", "2026-12-08", "2026-12-08", "2026-12-08"),
        ]
        connection.executemany(
            """
            INSERT INTO node4_raw_news
                (id, title_original, source, url, published_at,
                 fetched_date, first_seen_date, last_seen_date)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        connection.commit()
    finally:
        connection.close()


def _install_fakes(monkeypatch, module, calls):
    from src.got.node4.buckets import BucketExtractionResult

    def fake_extract(rows, vocab, llm_call, *, cap=60, max_tokens=1600, as_of=None):
        calls.append((as_of, [row["title"] for row in rows]))
        events = []
        for row in rows:
            base = {
                "source": row["source"],
                "url": row["url"],
                "published_at": row["published_at"],
                "board_code": "880001",
                "impact_scope": "company",
                "summary": row["title"],
            }
            events.append(
                {
                    **base,
                    "title": f"{row['title']} [{row['id']}]",
                    "direction": "positive",
                    "event_bucket": "macro_policy",
                    "confidence": 0.8,
                }
            )
            events.append(
                {
                    **base,
                    "title": f"利空：{row['title']} [{row['id']}]",
                    "direction": "negative",
                    "event_bucket": "negative_risk",
                    "confidence": 0.9,
                }
            )
        return [
            BucketExtractionResult(
                bucket="macro_policy",
                events=events,
                stats={"as_of": as_of, "input_items": len(rows)},
            )
        ]

    monkeypatch.setattr(module, "extract_buckets", fake_extract)
    monkeypatch.setattr(module, "load_board_vocabulary", lambda as_of=None: _fake_vocab())
    monkeypatch.setattr(module, "load_board_metrics", lambda *a, **k: {})
    monkeypatch.setattr(module, "load_stock_identity", lambda *a, **k: ({}, {}))


def _no_llm(prompt, task_id, max_tokens):
    raise AssertionError("LLM must not be called in backfill tests")


def _ledger_rows(ledger_db):
    from src.storage import Node4BoardLedgerRecord

    with ledger_db.session_scope() as session:
        return [
            (row.item_id, row.board_code, row.event_kind, row.first_seen_date,
             row.last_seen_date, row.mention_count)
            for row in session.query(Node4BoardLedgerRecord).all()
        ]


# --------------------------------------------------------------------------- #
# 测试
# --------------------------------------------------------------------------- #
def test_help_lists_required_flags(backfill_module):
    help_text = backfill_module.build_parser().format_help()
    for flag in ("--source-db", "--days", "--as-of", "--dry-run",
                 "--limit-per-day", "--allow-llm"):
        assert flag in help_text
    args = backfill_module.build_parser().parse_args(
        ["--source-db", "x.db", "--days", "7", "--as-of", AS_OF,
         "--dry-run", "--limit-per-day", "5", "--allow-llm"]
    )
    assert args.source_db == "x.db"
    assert args.days == 7
    assert args.limit_per_day == 5
    assert args.dry_run is True
    assert args.allow_llm is True


def test_dry_run_writes_nothing(backfill_module, ledger_db, tmp_path, monkeypatch):
    source_db = tmp_path / "ecs_raw_news.db"
    _create_source_db(source_db)
    meta_dir = tmp_path / "meta"
    calls = []
    _install_fakes(monkeypatch, backfill_module, calls)

    def _no_adapter():
        raise AssertionError("dry-run must not build the LLM adapter")

    monkeypatch.setattr(backfill_module, "build_default_llm_call", _no_adapter)

    summary = backfill_module.run_backfill(
        source_db=source_db,
        days=30,
        as_of=AS_OF,
        dry_run=True,
        db=ledger_db,
        meta_dir=meta_dir,
        llm_call=_no_llm,
    )

    assert summary["dry_run"] is True
    assert summary["meta_path"] is None
    assert calls == []
    assert not meta_dir.exists()
    assert _ledger_rows(ledger_db) == []
    # Grouping/filtering still reports what would happen.
    detail = {day["biz_date"]: day for day in summary["days_detail"]}
    assert list(detail) == ["2026-12-06", "2026-12-07", "2026-12-08"]
    assert detail["2026-12-08"]["input_rows"] == 5
    assert detail["2026-12-08"]["hk_filtered"] == 1
    assert detail["2026-12-08"]["duplicates_removed"] == 2
    assert detail["2026-12-08"]["kept"] == 2
    assert all(day["status"] == "dry_run" for day in summary["days_detail"])


def test_backfill_groups_filters_and_is_idempotent(
    backfill_module, ledger_db, tmp_path, monkeypatch
):
    source_db = tmp_path / "ecs_raw_news.db"
    _create_source_db(source_db)
    meta_dir = tmp_path / "meta"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    calls = []
    _install_fakes(monkeypatch, backfill_module, calls)

    kwargs = dict(
        source_db=source_db,
        days=30,
        as_of=AS_OF,
        db=ledger_db,
        meta_dir=meta_dir,
        llm_call=_no_llm,
        allow_llm=True,
    )
    summary = backfill_module.run_backfill(**kwargs)

    # Day grouping preserves true biz_date and order.
    detail = {day["biz_date"]: day for day in summary["days_detail"]}
    assert list(detail) == ["2026-12-06", "2026-12-07", "2026-12-08"]
    assert [str(call[0]) for call in calls] == [
        "2026-12-06", "2026-12-07", "2026-12-08",
    ]

    # HK routine disclosure and duplicates never reach extraction.
    titles_by_day = {str(as_of): titles for as_of, titles in calls}
    assert HK_TITLE not in titles_by_day["2026-12-08"]
    assert titles_by_day["2026-12-08"].count("半导体龙头获政策支持") == 2  # sina + cls
    assert len(titles_by_day["2026-12-08"]) == 2
    assert summary["counters"]["excluded_out_of_window"] == 2
    assert summary["totals"]["hk_filtered"] == 1
    assert summary["totals"]["duplicates_removed"] == 2

    assert detail["2026-12-08"]["extracted"] == 4  # 2 rows x (positive+negative)
    assert detail["2026-12-08"]["suppressed"] == 2
    assert detail["2026-12-07"]["suppressed"] == 1
    assert detail["2026-12-06"]["suppressed"] == 1
    assert summary["totals"]["extracted"] == 8
    assert summary["totals"]["suppressed"] == 4

    # Ledger writes use the historical day, not the as-of anchor.
    rows = _ledger_rows(ledger_db)
    assert len(rows) == 12  # 8 bucket events + 4 suppressed raw-news rows
    assert {row[3] for row in rows} == {
        date(2026, 12, 6), date(2026, 12, 7), date(2026, 12, 8),
    }
    assert {row[4] for row in rows} == {date(2026, 12, 6), date(2026, 12, 7), date(2026, 12, 8)}

    # Sidecar carries origin + per-day counts.
    meta_path = Path(summary["meta_path"])
    assert meta_path.name == "backfill_meta_2026-12-09.json"
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    assert payload["origin"] == "ecs_raw_backfill"
    assert [day["biz_date"] for day in payload["days"]] == [
        "2026-12-06", "2026-12-07", "2026-12-08",
    ]
    assert payload["days"][-1]["hk_filtered"] == 1
    assert payload["days"][-1]["duplicates_removed"] == 2
    assert payload["days"][-1]["suppressed"] == 2
    assert payload["notes"]

    # No calendar / archive / trace side effects in the working directory.
    assert not (cwd / "data").exists()
    assert not (cwd / "got_daily").exists()
    assert not hasattr(backfill_module, "run_v2")
    assert not hasattr(backfill_module, "archive_daily_run")

    # Same-day rerun is an idempotent UPSERT: no new rows, no mention bump.
    rerun = backfill_module.run_backfill(**kwargs)
    assert rerun["totals"]["extracted"] == 8
    rows_after = _ledger_rows(ledger_db)
    assert len(rows_after) == 12
    assert {row[5] for row in rows_after} == {1}


def test_limit_per_day_caps_selected_rows(
    backfill_module, ledger_db, tmp_path, monkeypatch
):
    source_db = tmp_path / "ecs_raw_news.db"
    _create_source_db(source_db)
    calls = []
    _install_fakes(monkeypatch, backfill_module, calls)

    summary = backfill_module.run_backfill(
        source_db=source_db,
        days=30,
        as_of=AS_OF,
        dry_run=True,
        limit_per_day=1,
        db=ledger_db,
        meta_dir=tmp_path / "meta",
        llm_call=_no_llm,
    )

    detail = {day["biz_date"]: day for day in summary["days_detail"]}
    assert detail["2026-12-08"]["kept"] == 2
    assert detail["2026-12-08"]["selected"] == 1
    assert all(day["selected"] == 1 for day in summary["days_detail"])


def test_refuses_llm_without_authorization_then_allows_env(
    backfill_module, ledger_db, tmp_path, monkeypatch
):
    monkeypatch.delenv("GOT_AUDIT_ALLOW_LLM", raising=False)
    source_db = tmp_path / "ecs_raw_news.db"
    _create_source_db(source_db)
    meta_dir = tmp_path / "meta"
    calls = []
    _install_fakes(monkeypatch, backfill_module, calls)
    kwargs = dict(
        source_db=source_db,
        days=30,
        as_of=AS_OF,
        db=ledger_db,
        meta_dir=meta_dir,
        llm_call=_no_llm,
    )

    with pytest.raises(PermissionError, match="GOT_AUDIT_ALLOW_LLM"):
        backfill_module.run_backfill(**kwargs)

    # Refusal happens before extraction, ledger writes or sidecar creation.
    assert calls == []
    assert _ledger_rows(ledger_db) == []
    assert not meta_dir.exists()

    # GOT_AUDIT_ALLOW_LLM=1 is the explicit offline-audit authorization.
    monkeypatch.setenv("GOT_AUDIT_ALLOW_LLM", "1")
    summary = backfill_module.run_backfill(**kwargs)
    assert summary["totals"]["extracted"] == 8
    assert len(_ledger_rows(ledger_db)) == 12


def test_hk_fallback_matches_pipeline_rule(backfill_module):
    rule = backfill_module._fallback_is_hk_routine_disclosure
    assert rule(HK_TITLE, HK_URL) is True
    assert rule("每股作价 2.1 港元", "https://x/stock/hkstock/y") is True
    assert rule("港股公司回购", HK_URL) is False
    assert rule(HK_TITLE, "https://example.com/a") is False


def test_extracted_hk_event_is_filtered_before_mount(
    backfill_module, ledger_db, tmp_path, monkeypatch
):
    """LLM 复述的港股例行披露不得以 bucket_event 落账（抽后过滤）。"""
    from src.got.node4.buckets import BucketExtractionResult

    source_db = tmp_path / "ecs_raw_news.db"
    _create_source_db(source_db)
    calls = []
    _install_fakes(monkeypatch, backfill_module, calls)

    def fake_extract(rows, vocab, llm_call, *, cap=60, max_tokens=1600, as_of=None):
        events = []
        for idx, row in enumerate(rows):
            events.append({
                "title": HK_TITLE,
                "summary": HK_TITLE,
                "url": HK_URL,
                "source": row["source"],
                "board_code": "880001",
                "direction": "negative",
                "event_bucket": "negative_risk",
                "confidence": 0.9,
                "impact_scope": "company",
            })
            events.append({
                "title": f"正常事件{idx}",
                "summary": f"正常事件{idx}",
                "url": "https://example.com/ok",
                "source": row["source"],
                "board_code": "880001",
                "direction": "positive",
                "event_bucket": "macro_policy",
                "confidence": 0.8,
                "impact_scope": "company",
            })
        return [BucketExtractionResult(bucket="macro_policy", events=events, stats={})]

    monkeypatch.setattr(backfill_module, "extract_buckets", fake_extract)

    summary = backfill_module.run_backfill(
        source_db=source_db,
        days=1,
        as_of="2026-12-08",
        db=ledger_db,
        meta_dir=tmp_path / "meta",
        llm_call=_no_llm,
        allow_llm=True,
    )

    assert summary["totals"]["hk_filtered_post"] >= 1
    rows = _ledger_rows(ledger_db)
    assert rows
    assert all(row[2] == "bucket_event" for row in rows)
    from src.storage import Node4BoardLedgerRecord

    with ledger_db.session_scope() as session:
        titles = [row.title for row in session.query(Node4BoardLedgerRecord).all()]
    assert HK_TITLE not in titles
    payload = json.loads(Path(summary["meta_path"]).read_text(encoding="utf-8"))
    assert payload["totals"]["hk_filtered_post"] >= 1
    assert payload["days"][-1]["hk_filtered_post"] >= 1
