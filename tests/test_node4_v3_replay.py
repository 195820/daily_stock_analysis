# -*- coding: utf-8 -*-
"""Node 4 v3.0 离线回放脚本验收测试（12-22 实盘池 + GPT-Ada fixture）。"""

from __future__ import annotations

import json

import pytest

import scripts.replay_node4_v3 as replay


METRIC_KEYS = {
    "v2_only_boards",
    "v3_only_boards",
    "overlap_boards",
    "woken_boards_diff",
    "macro_events_diff",
    "major_events_diff",
    "latency_p95_worst_case",
    "memory_peak",
}


def test_validate_raw_pool_requires_size_and_nonempty():
    with pytest.raises(ValueError):
        replay._validate_raw_pool([])
    rows = [
        {"title": "标题", "source": "cls", "published_at": "2026-12-22 01:00:00"}
        for _ in range(500)
    ]
    info = replay._validate_raw_pool(rows)
    assert info["rows"] == 500
    for index in range(6):
        rows[index]["title"] = ""
    with pytest.raises(ValueError):
        replay._validate_raw_pool(rows)


def test_prototype_recall_fixture_hits_both_boards():
    fixture = replay._load_jsonl(replay.DEFAULT_FIXTURE)
    assert fixture, "gpt_ada_fixture.jsonl 必须存在"
    from src.got.node4.prototypes import load_board_prototypes

    prototypes = load_board_prototypes()
    text = f"{fixture[0]['title']} {fixture[0]['snippet']}"
    recall = replay._prototype_recall(text, prototypes, top_k=8)
    codes = [card["code"] for card in recall]
    assert "880703" in codes
    assert "880675" in codes


def test_replay_full_baseline_with_fixture(tmp_path):
    report_path = tmp_path / "replay_report.json"
    metrics, details = replay.run_replay(
        with_fixture=True,
        iterations=1,
        cold_cache_items=100,
        output_path=report_path,
    )
    assert set(metrics) == METRIC_KEYS
    assert report_path.exists()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["metrics"] == json.loads(json.dumps(metrics, default=str))
    assert report["details"]["version"] == "v3.0"

    inner = details["details"]
    # 原始池完整性与 72h 窗口
    integrity = report["details"]["integrity"]
    assert integrity["rows"] >= 500
    assert all(rate >= 0.99 for rate in integrity["nonempty_rates"].values())
    assert inner["raw_window"][1] == "2026-12-22 05:34:00"
    assert inner["loaded_items"] >= 500

    # 12-22 当日 3 个行动级 dormant_woken 板块零丢失
    woken = metrics["woken_boards_diff"]
    assert set(woken["targets_required"]) == {"880710", "880361", "880312"}
    assert woken["zero_loss"] is True
    assert set(woken["v3_board_events_present"]) >= {"880710", "880361", "880312"}

    # 养老金 macro_only 双口径排除（当前行 + 历史台账行）
    macro = inner["macro_only"]
    assert macro["excluded"] is True
    assert macro["pension_in_outputs"] == []
    assert macro["pension_in_pull"] == []
    assert macro["cluster_ids"]

    # GPT-Ada fixture：海外科技补源 Top8 召回命中双板 + 事件主营板/优先级
    fixture = inner["fixture"]
    assert fixture["prototype_hits_both"] is True
    assert set(fixture["recall_hits"]) == {"880703", "880675"}
    assert fixture["in_board_events"] == {"880703": True, "880675": True}
    assert fixture["priority_score"] == pytest.approx(0.70, abs=1e-6)
    assert fixture["event_primary_board"] == "880703"

    # macro/major diff 为行级结构，且保底/延迟/内存指标存在
    assert metrics["macro_events_diff"]["v2_count"] >= 1
    assert "removed" in metrics["major_events_diff"]
    latency = metrics["latency_p95_worst_case"]
    assert latency["within_limit"] is True
    assert latency["worst_case_ms"] <= 90_000.0
    assert metrics["memory_peak"]["within_limit"] is True
    assert metrics["memory_peak"]["peak_mb"] <= 1200.0
