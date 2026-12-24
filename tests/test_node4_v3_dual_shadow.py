# -*- coding: utf-8 -*-
"""Node 4 v3 影子期双跑（v2 主决策 / v3 只读观测）回归。

覆盖：
- v2/v3 逐板、行级、major 与 woken 零丢失 diff；
- 产物原子写与 review 汇总脚本；
- 开关治理（GOT_NODE4_V3_DUAL_SHADOW 登记 trace）与 sync 运行时白名单。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from src.got.node4 import dual_shadow
from src.got.shadow_registry import SHADOW_REGISTRY
from scripts import sync_server
from scripts import review_node4_v3_dual_shadow as review_script


def _v2_news() -> dict:
    return {
        "status": "normal",
        "board_events": {
            "880001": [{"title": "板块A催化", "event_type": "industry", "confidence": 0.8}],
            "880002": [{"title": "板块B催化", "event_type": "policy", "confidence": 0.9}],
        },
        "major_events": [
            {"title": "板块A催化", "event_type": "industry", "board_codes": ["880001"]},
            {"title": "板块B催化", "event_type": "policy", "board_codes": ["880002"]},
        ],
        "negative_alerts": [],
    }


def _v2_unified() -> dict:
    return {
        "node6_v5_meta": {"woken_dormant": ["880002", "880003"]},
        "confirmed_sectors": [
            {"sector_code": "880002", "classification": "actionable"},
            {"sector_code": "880003", "classification": "actionable"},
        ],
    }


def _v3_context(*, include_880003: bool = True) -> dict:
    board_events = {
        "880002": [{"title": "板块B催化", "event_type": "policy", "confidence": 0.9, "v3_priority_score": 0.72}],
    }
    if include_880003:
        board_events["880003"] = [
            {"title": "板块C催化", "event_type": "supply", "confidence": 0.75, "v3_priority_score": 0.63}
        ]
    return {
        "status": "normal",
        "impact_score": 1.2,
        "board_events": board_events,
        "major_events": [
            {"title": "板块B催化", "event_type": "policy", "board_codes": ["880002"]},
        ],
        "negative_alerts": [],
        "fast_catalysts": [
            {
                "cluster_id": "cls:abc",
                "title": "板块B催化",
                "summary": "摘要",
                "board_code": "880002",
                "v3_priority_score": 0.72,
                "confidence": 0.9,
            }
        ],
        "node4_v3_meta": {
            "status": "normal",
            "counts": {
                "scored_direct_events": 3,
                "indirect_1hop": 1,
                "macro_only": 1,
                "board_events_rows": len(board_events),
                "board_events_boards": len(board_events),
            },
            "deepread": {"batches_total": 1, "batch_timeouts": 0, "parse_failures": 0},
            "rerank": {"llm_used": True, "candidates_count": 3},
            "timings_ms": {"embed_ms": 10.0, "deepread_ms": 20.0},
            "macro_only_cluster_ids": ["cls:macro"],
        },
    }


def test_dual_shadow_report_detects_woken_missing_and_keeps_decision_impact_none():
    report = dual_shadow.build_dual_shadow_report(
        business_date=date(2026, 12, 24),
        v2_news=_v2_news(),
        v2_unified=_v2_unified(),
        v3_context=_v3_context(include_880003=False),
        v3_trace={"node4_v3_meta": {"status": "normal"}},
        v3_runtime={"status": "ok"},
    )

    assert report["schema"] == dual_shadow.SCHEMA
    assert report["decision_impact"] == "none"
    assert report["board_diff"]["overlap"] == ["880002"]
    assert report["board_diff"]["v2_only"] == ["880001"]
    assert report["board_diff"]["v3_only"] == []
    assert report["woken_boards"]["v2_actionable_dormant_woken"] == ["880002", "880003"]
    assert report["woken_boards"]["v3_present"] == ["880002"]
    assert report["woken_boards"]["v3_missing"] == ["880003"]
    assert report["woken_boards"]["zero_loss"] is False
    assert report["review"]["auto_status"] == "review_needed"
    assert "woken_missing" in report["review"]["flags"]
    assert report["shadow"]["fast_catalysts"][0]["v3_priority_score"] == 0.72
    assert report["shadow"]["rerank"]["llm_used"] is True


def test_dual_shadow_report_ok_when_all_woken_present():
    report = dual_shadow.build_dual_shadow_report(
        business_date="2026-12-24",
        v2_news=_v2_news(),
        v2_unified=_v2_unified(),
        v3_context=_v3_context(include_880003=True),
        v3_trace={"board_events_boards": ["880002", "880003"]},
        v3_runtime={"status": "ok"},
    )

    assert report["board_diff"]["v3_only"] == ["880003"]
    assert report["woken_boards"]["zero_loss"] is True
    assert report["woken_boards"]["status"] == "ok"
    assert report["woken_boards"]["v3_missing"] == []
    assert report["review"]["auto_status"] == "ok"
    assert report["review"]["flags"] == []
    assert report["row_diff"]["shared_count"] == 1
    assert report["major_events_diff"]["shared_count"] == 1
    assert report["major_events_diff"]["removed_count"] == 1


def test_dual_shadow_report_woken_zero_loss_is_none_when_no_woken_actionable():
    unified = {
        "node6_v5_meta": {"woken_dormant": ["880002"]},
        "confirmed_sectors": [
            {"code": "880002", "classification": "watch"},
        ],
    }
    report = dual_shadow.build_dual_shadow_report(
        business_date="2026-12-24",
        v2_news=_v2_news(),
        v2_unified=unified,
        v3_context=_v3_context(include_880003=False),
        v3_trace={"node4_v3_meta": {"status": "normal"}},
        v3_runtime={"status": "ok"},
    )
    assert report["woken_boards"]["v2_actionable_dormant_woken"] == []
    assert report["woken_boards"]["zero_loss"] is None
    assert report["woken_boards"]["status"] == "not_applicable"
    assert report["review"]["checks"]["woken_zero_loss"] is None


def test_derive_woken_actionable_ignores_non_actionable_and_supports_mapping():
    unified = {
        "node6_v5_meta": {"woken_dormant": ["880002", "880003", "880004"]},
        "confirmed_sectors": {
            "880002": {"classification": "actionable"},
            "880003": {"classification": "watch"},
        },
    }
    assert dual_shadow.derive_woken_actionable(unified) == ["880002"]


def test_write_artifact_is_valid_json_and_failure_report_marks_failed(tmp_path):
    report = dual_shadow.build_dual_shadow_report(
        business_date="2026-12-24",
        v2_news=_v2_news(),
        v2_unified=_v2_unified(),
        v3_context=_v3_context(include_880003=True),
    )
    path = dual_shadow.write_dual_shadow_artifact(tmp_path, report)
    assert path.name == dual_shadow.ARTIFACT_FILENAME
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded["schema"] == dual_shadow.SCHEMA
    assert loaded["as_of"] == "2026-12-24"

    failure = dual_shadow.build_failure_report(
        business_date="2026-12-24",
        error="boom",
        archive_dir=tmp_path,
        output_dir=tmp_path,
    )
    assert failure["review"]["auto_status"] == "failed"
    assert failure["review"]["decision_impact"] == "none"


def test_review_script_discovers_reports_and_renders_summary(tmp_path: Path):
    day_dir = tmp_path / "got_daily" / "20261224"
    report = dual_shadow.build_dual_shadow_report(
        business_date="2026-12-24",
        v2_news=_v2_news(),
        v2_unified=_v2_unified(),
        v3_context=_v3_context(include_880003=True),
    )
    dual_shadow.write_dual_shadow_artifact(day_dir, report)

    found = review_script.discover_reports(tmp_path / "got_daily", days=15)
    assert [item[0] for item in found] == ["20261224"]
    row = review_script.summarize_report(found[0][0], found[0][1], found[0][2])
    assert row["auto_status"] == "ok"
    assert row["v3_boards"] == 2
    assert row["woken_missing"] == []
    summary = review_script.build_summary([row])
    assert summary["days"] == 1
    assert summary["decision_impact_all_none"] is True
    markdown = review_script.render_markdown([row])
    assert "| 20261224 | ok |" in markdown


def test_dual_shadow_switch_is_registered_trace_and_sync_whitelisted():
    rec = SHADOW_REGISTRY["GOT_NODE4_V3_DUAL_SHADOW"]
    assert rec.kind == "trace"
    assert rec.status == "trace"
    assert rec.default == "false"
    assert rec.artifact == dual_shadow.ARTIFACT_FILENAME
    assert sync_server.is_runtime("scripts/run_node4_v3_dual_shadow.py")


def test_run_dual_shadow_skips_when_env_switch_off(monkeypatch, tmp_path):
    from scripts import run_node4_v3_dual_shadow as runner
    from src.got import catalyst_config

    monkeypatch.setattr(catalyst_config, "GOT_NODE4_V3_DUAL_SHADOW", False)
    result = runner.run_dual_shadow(
        business_date=date(2026, 12, 24),
        archive_dir=tmp_path,
        output_dir=tmp_path,
    )
    assert result == {"skipped": True, "reason": "GOT_NODE4_V3_DUAL_SHADOW=false"}


def test_local_runner_invokes_dual_shadow_script(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from scripts import run_local_daily_got as runner

    script = tmp_path / "scripts" / "run_node4_v3_dual_shadow.py"
    script.parent.mkdir(parents=True)
    script.write_text("print('ok')\n", encoding="utf-8")
    called = {}

    def fake_run(cmd, cwd, capture_output, text):
        called["cmd"] = list(cmd)
        called["cwd"] = cwd
        return SimpleNamespace(returncode=0, stdout='{"auto_status":"ok"}\n', stderr="")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    assert runner._run_v3_dual_shadow("2026-12-24", tmp_path) is True
    assert called["cmd"][1].endswith("run_node4_v3_dual_shadow.py")
    assert called["cmd"][2:] == ["--date", "2026-12-24"]
    assert called["cwd"] == str(tmp_path)


def test_shadow_state_db_roundtrip_persists_registry_and_slow_burn(tmp_path):
    from scripts import run_node4_v3_dual_shadow as runner

    work_db = tmp_path / "work.db"
    state_db = tmp_path / "node4_v3_shadow.db"
    target_db = tmp_path / "target.db"

    con = sqlite3.connect(str(work_db))
    con.execute(
        "CREATE TABLE node4_cluster_registry "
        "(cluster_id TEXT PRIMARY KEY, last_seen_date TEXT, member_ids TEXT)"
    )
    con.execute(
        "CREATE TABLE node4_slow_burn_state "
        "(cluster_id TEXT PRIMARY KEY, observed_trading_days INTEGER)"
    )
    con.execute(
        "INSERT INTO node4_cluster_registry VALUES ('cls:a', '2026-12-24', '[\"rk1\"]')"
    )
    con.execute(
        "INSERT INTO node4_slow_burn_state VALUES ('cls:a', 3)"
    )
    con.commit()
    con.close()

    saved = runner._save_shadow_state(work_db, state_db)
    assert saved == {"node4_cluster_registry": 1, "node4_slow_burn_state": 1}
    assert state_db.is_file()

    # 模拟生产快照的新临时库：目标表初始为空（或含主库旧行），应被影子状态替换。
    con = sqlite3.connect(str(target_db))
    con.execute(
        "CREATE TABLE node4_cluster_registry "
        "(cluster_id TEXT PRIMARY KEY, last_seen_date TEXT, member_ids TEXT)"
    )
    con.execute(
        "CREATE TABLE node4_slow_burn_state "
        "(cluster_id TEXT PRIMARY KEY, observed_trading_days INTEGER)"
    )
    con.execute(
        "INSERT INTO node4_cluster_registry VALUES ('cls:prod', '2026-12-24', '[]')"
    )
    con.commit()
    con.close()

    restored = runner._restore_shadow_state(state_db, target_db)
    assert restored == {"node4_cluster_registry": 1, "node4_slow_burn_state": 1}

    con = sqlite3.connect(str(target_db))
    assert con.execute(
        "SELECT cluster_id, member_ids FROM node4_cluster_registry"
    ).fetchall() == [("cls:a", "[\"rk1\"]")]
    assert con.execute(
        "SELECT cluster_id, observed_trading_days FROM node4_slow_burn_state"
    ).fetchall() == [("cls:a", 3)]
    con.close()
