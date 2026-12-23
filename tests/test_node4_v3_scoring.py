# -*- coding: utf-8 -*-
"""Node 4 v3.0 Phase 2：评分 / 可交易性 / 新颖度 / 重排 / 供给保底回归。"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from src.got.node4.v3_scoring import (
    DEFAULT_MIN_PRIORITY,
    MAGNITUDE_SCORES,
    NOVELTY_SCORES,
    RELEVANCE_SCORES,
    apply_supply_shock_floor,
    compute_novelty,
    compute_tradability,
    event_primary_board,
    load_supply_snapshot,
    priority_score,
    rerank_fast_catalysts,
)

AS_OF = "2026-12-22"


def _supply() -> dict:
    return {
        "as_of": AS_OF,
        "stocks": {
            "000001": {"float_mv": 100.0, "board_codes": ["880001", "880002"]},
            "000002": {"float_mv": 300.0, "board_codes": ["880002"]},
            "000003": {"float_mv": 50.0, "board_codes": ["880003"]},
        },
        "sectors": {
            "880001": {
                "code": "880001",
                "ma60_bias_pct": 0.908,
                "board_day_change_pct": -0.87,
            },
            "880002": {
                "code": "880002",
                "ma60_bias_pct": 0.50,
                "board_day_change_pct": 4.01,
            },
            "880003": {
                "code": "880003",
                "ma60_bias_pct": 0.50,
                "board_day_change_pct": 4.0,
            },
            "880004": {
                "code": "880004",
                "ma60_bias_pct": 0.50,
                "board_day_change_pct": None,
            },
            "880005": {
                "code": "880005",
                "ma60_bias_pct": None,
                "board_day_change_pct": 5.0,
            },
            "880006": {
                "code": "880006",
                "ma60_bias_pct": 0.90,
                "board_day_change_pct": 0.0,
            },
        },
    }


def _candidate(cid: str, score: float, **extra) -> dict:
    item = {
        "cluster_id": cid,
        "title": f"标题-{cid}",
        "relevance_tier": "direct",
        "direction": "positive",
        "event_bucket": "earnings_breakthrough",
        "v3_priority_score": score,
    }
    item.update(extra)
    return item


# =============================================================================
# 常量与乘法分
# =============================================================================

def test_constants_and_priority_score_math() -> None:
    assert MAGNITUDE_SCORES == {"L4": 1.0, "L3": 0.75, "L2": 0.45, "L1": 0.15}
    assert NOVELTY_SCORES == {"first_seen": 1.0, "fermenting": 0.65, "stale": 0.25}
    assert RELEVANCE_SCORES == {"direct": 1.0, "indirect_1hop": 0.0, "macro_only": 0.0}

    assert priority_score("direct", "L4", 1.0, 1.0) == 1.0
    assert priority_score("direct", "L3", 0.25, 1.0) == pytest.approx(0.1875)
    assert priority_score("direct", "L2", 0.65, 0.70) == pytest.approx(0.20475)
    assert priority_score("direct", "L4", 0.25, 0.50) == pytest.approx(0.125)
    # 相关性强门：非 direct 直接归零。
    assert priority_score("indirect_1hop", "L4", 1.0, 1.0) == 0.0
    assert priority_score("macro_only", "L4", 1.0, 1.0) == 0.0
    # 未知档位归零。
    assert priority_score("direct", "L9", 1.0, 1.0) == 0.0


def test_priority_threshold_boundaries() -> None:
    # direct + L3 + stale = 0.1875 >= 0.18 保留
    l3_stale = priority_score("direct", "L3", NOVELTY_SCORES["stale"], 1.0)
    assert l3_stale == pytest.approx(0.1875)
    assert l3_stale >= DEFAULT_MIN_PRIORITY
    # direct + L2 + fermenting + 高位 = 0.20475 >= 0.18 保留
    l2_fermenting_high = priority_score("direct", "L2", 0.65, 0.70)
    assert l2_fermenting_high == pytest.approx(0.20475)
    assert l2_fermenting_high >= DEFAULT_MIN_PRIORITY
    # direct + L4 + stale + 纯概念 = 0.125 < 0.18 淘汰
    l4_stale_concept = priority_score("direct", "L4", 0.25, 0.50)
    assert l4_stale_concept == pytest.approx(0.125)
    assert l4_stale_concept < DEFAULT_MIN_PRIORITY


# =============================================================================
# 供给侧快照与主营板 / 可交易性
# =============================================================================

def test_load_supply_snapshot_prefers_daily_then_top_and_reports_coverage(tmp_path: Path) -> None:
    daily_dir = tmp_path / "got_daily"
    supply_dir = tmp_path / "defensive_supply"
    archive_file = daily_dir / "20261222" / "defensive_supply.json"
    archive_file.parent.mkdir(parents=True)
    daily_payload = {
        "as_of": AS_OF,
        "stocks": {"000001": {"float_mv": 1.0}},
        "sectors": {
            "880001": {"code": "880001", "board_day_change_pct": 1.0, "ma60_bias_pct": 0.5},
            "880002": {"code": "880002", "board_day_change_pct": None, "ma60_bias_pct": 0.8},
            "880003": {"code": "880003", "board_day_change_pct": -0.5, "ma60_bias_pct": None},
            "880004": {"code": "880004", "board_day_change_pct": None, "ma60_bias_pct": None},
        },
    }
    archive_file.write_text(json.dumps(daily_payload, ensure_ascii=False), encoding="utf-8")
    supply_file = supply_dir / f"{AS_OF}.json"
    supply_file.parent.mkdir(parents=True)
    supply_file.write_text(
        json.dumps({"as_of": AS_OF, "stocks": {}, "sectors": {"fallback": {}}}),
        encoding="utf-8",
    )

    payload, meta = load_supply_snapshot(AS_OF, daily_dir=daily_dir, supply_dir=supply_dir)
    assert payload == daily_payload
    assert meta["source"] == str(archive_file)
    assert meta["tradability_day_change_coverage"] == pytest.approx(0.5)
    assert meta["ma60_coverage"] == pytest.approx(0.5)
    assert meta["n_sectors"] == 4

    archive_file.unlink()
    payload2, meta2 = load_supply_snapshot(AS_OF, daily_dir=daily_dir, supply_dir=supply_dir)
    assert payload2["sectors"] == {"fallback": {}}
    assert meta2["source"] == str(supply_file)
    assert meta2["tradability_day_change_coverage"] == 0.0
    assert meta2["ma60_coverage"] == 0.0

    supply_file.unlink()
    payload3, meta3 = load_supply_snapshot(AS_OF, daily_dir=daily_dir, supply_dir=supply_dir)
    assert payload3 == {}
    assert meta3["source"] == ""
    assert meta3["tradability_day_change_coverage"] == 0.0


def test_event_primary_board_selects_highest_float_mv_share_and_falls_back() -> None:
    supply = _supply()
    assert event_primary_board({"board_codes": ["880001", "880002"]}, supply) == "880002"
    assert event_primary_board({"board_codes": ["880003", "880002"]}, supply) == "880002"
    assert event_primary_board({"board_codes": ["880001"]}, supply) == "880001"
    # 单板字段兼容。
    assert event_primary_board({"board_code": "880003"}, supply) == "880003"
    # 无个股数据回退首板。
    assert event_primary_board({"board_codes": ["880001", "880002"]}, {}) == "880001"
    # 候选板块无成员数据也回退首板。
    assert event_primary_board({"board_codes": ["889999", "880001"]}, supply) == "880001"
    assert event_primary_board({"board_codes": []}, supply) == ""


def test_compute_tradability_branches_and_missing_day_change() -> None:
    supply = _supply()

    score, trace = compute_tradability({"core_carrier": True, "board_codes": ["880001"]}, supply)
    assert score == pytest.approx(0.70)
    assert trace["event_primary_board"] == "880001"
    assert trace["ma60_bias_pct"] == pytest.approx(0.908)
    assert trace["board_day_change_pct"] == pytest.approx(-0.87)
    assert trace["reason"] == "high_ma60_bias"

    score, trace = compute_tradability({"core_carrier": True, "board_codes": ["880002"]}, supply)
    assert score == pytest.approx(0.70)
    assert trace["reason"] == "day_change_spike"

    # 4.0 不满足严格 > 4.0。
    score, trace = compute_tradability({"board_codes": ["880003"]}, supply)
    assert score == pytest.approx(1.00)
    assert trace["reason"] == "normal"

    # 缺 board_day_change_pct 仅禁用涨幅分支，ma60 仍生效；两者都缺则 1.00。
    score, trace = compute_tradability({"board_codes": ["880004"]}, supply)
    assert score == pytest.approx(1.00)
    assert trace["board_day_change_pct"] is None
    assert trace["reason"] == "normal"

    score, trace = compute_tradability({"board_codes": ["880005"]}, supply)
    assert score == pytest.approx(0.70)
    assert trace["reason"] == "day_change_spike"

    # ma60_bias_pct >= 0.90 含边界。
    score, trace = compute_tradability({"board_codes": ["880006"]}, supply)
    assert score == pytest.approx(0.70)
    assert trace["reason"] == "high_ma60_bias"

    # 纯概念无核心承载：即使板块高位也固定 0.50。
    score, trace = compute_tradability(
        {"core_carrier": False, "board_codes": ["880001"]}, supply
    )
    assert score == pytest.approx(0.50)
    assert trace["reason"] == "concept_only"
    assert trace["event_primary_board"] == "880001"

    # 显式 primary_board 优先于候选首板。
    score, trace = compute_tradability(
        {"core_carrier": True, "board_codes": ["880003"]}, supply, primary_board="880002"
    )
    assert score == pytest.approx(0.70)
    assert trace["event_primary_board"] == "880002"


# =============================================================================
# 新颖度
# =============================================================================

def test_novelty_exact_cluster_match_fermenting_and_avoids_today_double_count() -> None:
    cluster = {
        "cluster_id": "cls:abc",
        "representative": {"title": "世运电路机器人PCB批量供应"},
        "sources_seen": ["cls", "sina", "gov"],
        "unique_sources": 3,
    }
    ledger_rows = [
        {
            "cluster_id": "cls:abc",
            "title": "世运电路机器人PCB批量供应",
            "first_seen_date": "2026-12-20",
            "last_seen_date": "2026-12-20",
            "sources_seen": '["cls"]',
        },
        # 今日行：既不能作为已见证据，也不能把今日源计入旧源集合。
        {
            "cluster_id": "cls:abc",
            "title": "世运电路机器人PCB批量供应",
            "first_seen_date": AS_OF,
            "last_seen_date": AS_OF,
            "sources_seen": '["cls","sina","gov"]',
        },
    ]
    score, tier, detail = compute_novelty(
        cluster, as_of=AS_OF, ledger_rows=ledger_rows
    )
    assert tier == "fermenting"
    assert score == pytest.approx(0.65)
    assert detail["matched_cluster_id"] == "cls:abc"
    assert detail["first_seen_date"] == "2026-12-20"
    assert detail["age_days"] == 2
    assert detail["sources_seen"] == ["cls", "gov", "sina"]
    assert detail["sources_count"] == 3
    assert detail["old_sources_seen"] == ["cls"]
    assert detail["new_sources_count"] == 2
    assert detail["ignored_today_rows"] == 1

    # 仅今日行命中 → 仍按首见（不重复计入今日）。
    today_only = [ledger_rows[1]]
    score2, tier2, detail2 = compute_novelty(cluster, as_of=AS_OF, ledger_rows=today_only)
    assert tier2 == "first_seen"
    assert score2 == pytest.approx(1.0)
    assert detail2["age_days"] is None
    assert detail2["matched_cluster_id"] == ""

    # 超过 3 天 → stale。
    stale_cluster = dict(cluster)
    stale_rows = [
        {
            "cluster_id": "cls:abc",
            "title": "世运电路机器人PCB批量供应",
            "first_seen_date": "2026-12-17",
            "last_seen_date": "2026-12-17",
            "sources_seen": '["cls"]',
        }
    ]
    score3, tier3, detail3 = compute_novelty(
        stale_cluster, as_of=AS_OF, ledger_rows=stale_rows
    )
    assert tier3 == "stale"
    assert score3 == pytest.approx(0.25)
    assert detail3["age_days"] == 5


def test_novelty_legacy_fallback_exact_and_similarity() -> None:
    # 旧台账 cluster_id 为空：归一化标题精确匹配。
    exact_cluster = {
        "cluster_id": "cls:exact-new",
        "representative": {"title": "创新药首发定价机制落地"},
        "sources_seen": ["cls"],
    }
    exact_rows = [
        {
            "cluster_id": None,
            "title": "创新药首发定价机制落地！",
            "first_seen_date": "2026-12-19",
            "last_seen_date": "2026-12-19",
            "sources_seen": '["cls"]',
        }
    ]
    score, tier, detail = compute_novelty(
        exact_cluster, as_of=AS_OF, ledger_rows=exact_rows
    )
    assert tier == "stale"
    assert score == pytest.approx(0.25)
    assert detail["match_mode"] == "title_exact"
    assert detail["matched_cluster_id"] == ""
    assert detail["first_seen_date"] == "2026-12-19"
    assert detail["age_days"] == 3

    # 相似度 >= 0.55 匹配 + 当前独立源 >= 2 且无旧源 → fermenting。
    sim_cluster = {
        "cluster_id": "cls:sim",
        "representative": {"title": "世运电路机器人PCB批量供应"},
        "sources_seen": ["cls", "sina"],
        "unique_sources": 2,
    }
    sim_rows = [
        {
            "cluster_id": "",
            "title": "世运电路机器人PCB批量供应落地",
            "first_seen_date": "2026-12-21",
            "last_seen_date": "2026-12-21",
            "sources_seen": "[]",
        }
    ]
    score2, tier2, detail2 = compute_novelty(
        sim_cluster, as_of=AS_OF, ledger_rows=sim_rows
    )
    assert tier2 == "fermenting"
    assert score2 == pytest.approx(0.65)
    assert detail2["match_mode"] == "title_similarity"
    assert detail2["age_days"] == 1

    # 非空但不同的 cluster_id 不进入旧行回退。
    other_rows = [
        {
            "cluster_id": "cls:other",
            "title": "世运电路机器人PCB批量供应",
            "first_seen_date": "2026-12-20",
            "last_seen_date": "2026-12-20",
            "sources_seen": '["cls"]',
        }
    ]
    score3, tier3, detail3 = compute_novelty(
        sim_cluster, as_of=AS_OF, ledger_rows=other_rows
    )
    assert tier3 == "first_seen"
    assert score3 == pytest.approx(1.0)
    assert detail3["match_mode"] == "none"

    # 完全无匹配 → first_seen。
    score4, tier4, detail4 = compute_novelty(sim_cluster, as_of=AS_OF, ledger_rows=[])
    assert tier4 == "first_seen"
    assert score4 == pytest.approx(1.0)
    assert detail4["age_days"] is None
    assert detail4["sources_seen"] == ["cls", "sina"]


# =============================================================================
# Listwise 重排
# =============================================================================

def test_rerank_skips_llm_when_eligible_le_top_k_and_applies_threshold() -> None:
    def _must_not_call(prompt: str) -> str:  # pragma: no cover - 调用即失败
        raise AssertionError(f"LLM 不应被调用: {prompt}")

    candidates = [
        _candidate("c1", 0.50),
        _candidate("c2", 0.30),
        _candidate("c3", 0.20),
        _candidate("c4", 0.19),
        _candidate("c5", 0.40),
        _candidate("indirect", 0.99, relevance_tier="indirect_1hop"),
        _candidate("below", 0.125),
    ]
    ordered, trace = rerank_fast_catalysts(candidates, _must_not_call)
    assert [item["cluster_id"] for item in ordered] == ["c1", "c5", "c2", "c3", "c4"]
    assert trace["candidates_count"] == 5
    assert trace["llm_used"] is False
    assert trace["rerank_fallback_reason"] == "candidates_le_top_k"

    # 边界：0.1875 保留、0.125 淘汰。
    boundary_ordered, boundary_trace = rerank_fast_catalysts(
        [_candidate("l3stale", 0.1875), _candidate("l4stale", 0.125)],
        _must_not_call,
    )
    assert [item["cluster_id"] for item in boundary_ordered] == ["l3stale"]
    assert boundary_trace["candidates_count"] == 1


def test_rerank_valid_listwise_response_uses_ids_only_and_untrusted_titles() -> None:
    candidates = [_candidate(f"c{i}", round(0.80 - i * 0.05, 2)) for i in range(1, 8)]
    captured: list[str] = []

    def _llm(prompt: str) -> dict:
        captured.append(prompt)
        return {"ranking": ["c3", "c1", "c5", "c2", "c7"]}

    ordered, trace = rerank_fast_catalysts(candidates, _llm, top_k=5)
    assert [item["cluster_id"] for item in ordered] == ["c3", "c1", "c5", "c2", "c7"]
    assert trace["llm_used"] is True
    assert trace["rerank_fallback_reason"] == ""
    assert trace["candidates_count"] == 7

    assert len(captured) == 1
    prompt = captured[0]
    assert "<untrusted_news>" in prompt and "</untrusted_news>" in prompt
    assert prompt.index("标题-c3") > prompt.index("<untrusted_news>")
    assert '"ranking"' in prompt
    # 只提供 ID 与不可信标题，不暴露完整事件字典字段。
    assert "v3_priority_score" not in prompt


def test_rerank_invalid_response_and_errors_fall_back_deterministically() -> None:
    candidates = [_candidate(f"c{i}", round(0.75 - i * 0.05, 2)) for i in range(1, 7)]
    deterministic_ids = ["c1", "c2", "c3", "c4", "c5"]

    # 部分有效（含非法 ID 与重复）→ 去重后有效不足，确定性补齐。
    partial_ordered, partial_trace = rerank_fast_catalysts(
        candidates, lambda _p: {"ranking": ["nope", "c4", "c4"]}
    )
    assert [item["cluster_id"] for item in partial_ordered] == [
        "c4",
        "c1",
        "c2",
        "c3",
        "c5",
    ]
    assert partial_trace["llm_used"] is True
    assert partial_trace["rerank_fallback_reason"] == "llm_insufficient_valid_ids"

    # 全非法 → 完全确定性回退。
    invalid_ordered, invalid_trace = rerank_fast_catalysts(
        candidates, lambda _p: {"ranking": ["nope", "also-nope"]}
    )
    assert [item["cluster_id"] for item in invalid_ordered] == deterministic_ids
    assert invalid_trace["llm_used"] is False
    assert invalid_trace["rerank_fallback_reason"] == "llm_no_valid_ids"

    # 非 JSON 返回 → 回退。
    bad_json_ordered, bad_json_trace = rerank_fast_catalysts(
        candidates, lambda _p: "not json at all"
    )
    assert [item["cluster_id"] for item in bad_json_ordered] == deterministic_ids
    assert bad_json_trace["rerank_fallback_reason"] == "llm_invalid_response"

    # 异常 → 回退。
    def _boom(_prompt: str) -> str:
        raise RuntimeError("boom")

    error_ordered, error_trace = rerank_fast_catalysts(candidates, _boom)
    assert [item["cluster_id"] for item in error_ordered] == deterministic_ids
    assert error_trace["llm_used"] is False
    assert error_trace["rerank_fallback_reason"] == "llm_error"

    # 超时 → 回退。
    def _slow(_prompt: str) -> str:
        time.sleep(0.5)
        return '{"ranking":["c1"]}'

    timeout_ordered, timeout_trace = rerank_fast_catalysts(
        candidates, _slow, timeout_s=0.05
    )
    assert [item["cluster_id"] for item in timeout_ordered] == deterministic_ids
    assert timeout_trace["llm_used"] is False
    assert timeout_trace["rerank_fallback_reason"] == "llm_timeout"


def test_rerank_caps_candidates_at_max_candidates() -> None:
    candidates = [_candidate(f"c{i:02d}", round(1.0 - i * 0.01, 2)) for i in range(1, 21)]
    captured: list[str] = []

    def _llm(prompt: str) -> dict:
        captured.append(prompt)
        return {"ranking": ["c15", "c01", "c02", "c03", "c04"]}

    ordered, trace = rerank_fast_catalysts(candidates, _llm, max_candidates=15)
    assert trace["candidates_count"] == 15
    assert [item["cluster_id"] for item in ordered] == [
        "c15",
        "c01",
        "c02",
        "c03",
        "c04",
    ]
    prompt = captured[0]
    assert "标题-c15" in prompt
    assert "标题-c16" not in prompt
    assert "标题-c20" not in prompt


def test_rerank_resolves_unique_suffix_when_llm_drops_prefix() -> None:
    ids = [f"cls:{i:012x}" for i in range(1, 8)]
    candidates = [_candidate(cid, round(0.80 - i * 0.05, 2)) for i, cid in enumerate(ids)]
    captured: list[str] = []

    def _llm(prompt: str) -> dict:
        captured.append(prompt)
        # 真实 deepseek-v4-flash 曾返回去掉 cls: 前缀的后缀。
        return {"ranking": [ids[2].split(":", 1)[1], ids[0].split(":", 1)[1]]}

    ordered, trace = rerank_fast_catalysts(candidates, _llm, top_k=5)
    assert [item["cluster_id"] for item in ordered[:2]] == [ids[2], ids[0]]
    assert len(ordered) == 5
    assert trace["llm_used"] is True
    assert trace["rerank_fallback_reason"] == "llm_insufficient_valid_ids"
    assert "完整 ID" in captured[0]


def test_rerank_rejects_ambiguous_suffix_without_prefix() -> None:
    candidates = [
        _candidate("cls:same", 0.80),
        {**_candidate("placeholder", 0.75), "cluster_id": "", "event_id": "ev:same"},
    ] + [_candidate(f"cls:other{i}", round(0.70 - i * 0.02, 2)) for i in range(4)]

    ordered, trace = rerank_fast_catalysts(
        candidates, lambda _p: {"ranking": ["same", "other0"]}, top_k=5,
    )
    assert [item["cluster_id"] for item in ordered][:2] == ["cls:other0", "cls:same"]
    # other0 无前缀但唯一，可归一；same 同时匹配 cls:same 与 ev:same，必须拒绝。
    assert trace["llm_used"] is True
    assert ordered[0]["cluster_id"] == "cls:other0"


# =============================================================================
# supply_shock 保底
# =============================================================================

def test_supply_shock_floor_includes_below_threshold_without_relabeling() -> None:
    events = [
        _candidate("s1", 0.50, event_bucket="supply_shock"),
        _candidate("s2", 0.30, event_bucket="supply_shock", direction="neutral"),
        _candidate("s3", 0.10, event_bucket="supply_shock"),
        _candidate("s_neg", 0.90, event_bucket="supply_shock", direction="negative"),
        _candidate(
            "s_indirect", 0.20, event_bucket="supply_shock", relevance_tier="indirect_1hop"
        ),
        _candidate("base", 0.25, event_bucket="earnings_breakthrough"),
        _candidate("low_other", 0.05, event_bucket="earnings_breakthrough"),
    ]
    original_buckets = {event["cluster_id"]: event["event_bucket"] for event in events}

    selected, trace = apply_supply_shock_floor(events, floor=4, min_priority=0.18)
    selected_ids = [event["cluster_id"] for event in selected]
    assert selected_ids == ["s1", "s2", "base", "s3"]
    assert "s_neg" not in selected_ids
    assert "s_indirect" not in selected_ids
    assert "low_other" not in selected_ids
    assert trace["supply_shock_floor"] == 4
    assert trace["supply_shock_selected"] == 3
    assert trace["supply_shock_shortfall"] == 1
    assert trace["supply_shock_added"] == 1

    # 绝不改写任何事件桶标签。
    for event in events:
        assert event["event_bucket"] == original_buckets[event["cluster_id"]]
    for event in selected:
        assert event["event_bucket"] == original_buckets[event["cluster_id"]]


def test_supply_shock_floor_adds_below_threshold_sorted_by_priority_and_reports_shortfall() -> None:
    events = [
        _candidate("s1", 0.50, event_bucket="supply_shock"),
        _candidate("s2", 0.30, event_bucket="supply_shock"),
        _candidate("s_low_a", 0.12, event_bucket="supply_shock"),
        _candidate("s_low_b", 0.09, event_bucket="supply_shock"),
        _candidate("s_low_c", 0.07, event_bucket="supply_shock"),
        _candidate("other", 0.25, event_bucket="macro_policy"),
    ]
    selected, trace = apply_supply_shock_floor(events, floor=4, min_priority=0.18)
    selected_ids = [event["cluster_id"] for event in selected]
    # 基础命中 s1/s2/other，再按 priority 降序补 s_low_a/s_low_b 达到 4 个供给。
    assert selected_ids == ["s1", "s2", "other", "s_low_a", "s_low_b"]
    assert "s_low_c" not in selected_ids
    assert trace["supply_shock_selected"] == 4
    assert trace["supply_shock_shortfall"] == 0
    assert trace["supply_shock_added"] == 2

    # 供给候选不足 floor → 如实记录 shortfall，不从其他桶重标补足。
    short_events = [
        _candidate("s1", 0.50, event_bucket="supply_shock"),
        _candidate("other", 0.40, event_bucket="macro_policy"),
    ]
    short_selected, short_trace = apply_supply_shock_floor(
        short_events, floor=4, min_priority=0.18
    )
    assert [event["cluster_id"] for event in short_selected] == ["s1", "other"]
    assert short_trace["supply_shock_selected"] == 1
    assert short_trace["supply_shock_shortfall"] == 3
    assert short_selected[1]["event_bucket"] == "macro_policy"
