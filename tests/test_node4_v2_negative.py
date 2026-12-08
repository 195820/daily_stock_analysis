# -*- coding: utf-8 -*-
"""Node 4 v2.0 负面预警分流单测（2026-12-08）。

覆盖四类 ``alert_scope`` 闸门：
- ``holding_direct``：持仓/自选无条件推送；
- ``sector_wide``：板块级负面 + 置信度闸；
- ``leader_spillover``：Top3 市值/成交额、单股权重、同板块 ≥3 股成簇；
- ``suppressed_to_ledger``：其余只落台账。
另覆盖去重（保留最高置信度）、计数完整性、板块权重快照聚合与三级日期回退。
零网络：板块权重全部走 ``tmp_path`` 合成快照。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from src.got.node4.negative import (
    SCOPE_KEYS,
    classify_negative_alerts,
    load_board_metrics,
)


# --------------------------------------------------------------------------- #
# 测试替身
# --------------------------------------------------------------------------- #
class FakeVocab:
    """最小 BoardVocabulary 替身：code / 规范名 / 别名解析。"""

    def __init__(self, entries):
        self.entries = list(entries)
        self.by_code = {entry.code: entry for entry in self.entries}
        self.by_name = {}
        for entry in self.entries:
            self.by_name[entry.name] = entry
            for alias in entry.aliases:
                self.by_name[alias] = entry

    def resolve(self, ref):
        text = str(ref or "").strip()
        if not text:
            return None
        return self.by_code.get(text) or self.by_name.get(text)


def _entry(code, name, board_type="industry", aliases=()):
    return SimpleNamespace(
        code=code, name=name, board_type=board_type, aliases=tuple(aliases)
    )


def _metrics(stocks, top_float=(), top_amount=(), total_mv=None, total_amount=0.0):
    total = total_mv
    if total is None:
        total = sum((row.get("float_mv") or 0.0) for row in stocks.values())
    return {
        "stocks": stocks,
        "total_float_mv": total,
        "total_amount": total_amount,
        "top3_by_float_mv": list(top_float),
        "top3_by_amount": list(top_amount),
        "max_weight": 0.0,
    }


def _event(**overrides):
    payload = {
        "title": "某公司负面事件",
        "summary": "摘要",
        "event_type": "company",
        "direction": "negative",
        "confidence": 0.9,
        "board_code": "880001",
        "stock_code": "",
        "evidence_ids": ["news:1"],
        "source_channel": "news",
    }
    payload.update(overrides)
    return payload


@pytest.fixture()
def vocab():
    return FakeVocab([
        _entry("880001", "银行"),
        _entry("880002", "白酒", aliases=("酿酒",)),
        _entry("880003", "消费概念", board_type="concept"),
    ])


@pytest.fixture()
def holdings():
    return SimpleNamespace(symbols=["600519"])


# --------------------------------------------------------------------------- #
# 四类 scope 闸门
# --------------------------------------------------------------------------- #
def test_holding_direct_is_unconditional(vocab, holdings):
    alerts, suppressed, counts = classify_negative_alerts(
        [_event(title="某公司被立案调查", stock_code="600519", confidence=0.01)],
        holdings,
        vocab,
        {},
        as_of="2026-12-08",
    )
    assert counts == {
        "holding_direct": 1,
        "sector_wide": 0,
        "leader_spillover": 0,
        "suppressed_to_ledger": 0,
    }
    assert suppressed == []
    alert = alerts[0]
    assert alert["alert_scope"] == "holding_direct"
    assert alert["direction"] == "negative"
    assert alert["alert_id"].startswith("neg:20261208:")
    assert alert["stock_code"] == "600519"


def test_watchlist_counts_as_holding(vocab, holdings):
    alerts, _, counts = classify_negative_alerts(
        [_event(stock_code="000001", confidence=0.01)],
        holdings,
        vocab,
        {},
        as_of="2026-12-08",
        watchlist=["000001"],
    )
    assert counts["holding_direct"] == 1
    assert alerts[0]["alert_scope"] == "holding_direct"


def test_sector_wide_policy_without_stock(vocab):
    alerts, _, counts = classify_negative_alerts(
        [_event(event_type="tariff", stock_code="", confidence=0.8)],
        None,
        vocab,
        {},
        as_of="2026-12-08",
    )
    assert counts["sector_wide"] == 1
    assert alerts[0]["alert_scope"] == "sector_wide"
    assert alerts[0]["board_code"] == "880001"
    assert alerts[0]["spillover_reason"] == ""


def test_sector_wide_requires_confidence(vocab):
    _, suppressed, counts = classify_negative_alerts(
        [_event(event_type="tariff", stock_code="", confidence=0.5)],
        None,
        vocab,
        {},
        as_of="2026-12-08",
    )
    assert counts["sector_wide"] == 0
    assert counts["suppressed_to_ledger"] == 1
    assert suppressed[0]["alert_scope"] == "suppressed_to_ledger"


def test_sector_wide_confidence_gate_env_override(vocab, monkeypatch):
    monkeypatch.setenv("GOT_NODE4_NEGATIVE_MIN_CONFIDENCE", "0.95")
    _, _, counts = classify_negative_alerts(
        [_event(event_type="tariff", stock_code="", confidence=0.8)],
        None,
        vocab,
        {},
        as_of="2026-12-08",
    )
    assert counts["sector_wide"] == 0
    assert counts["suppressed_to_ledger"] == 1


def test_leader_spillover_top3_float(vocab):
    metrics = {"880001": _metrics(
        {"600001": {"float_mv": 100.0, "avg_amt_20d": 10.0},
         "600002": {"float_mv": 50.0, "avg_amt_20d": 20.0}},
        top_float=["600001", "600002"],
        top_amount=["600002", "600001"],
    )}
    alerts, _, counts = classify_negative_alerts(
        [_event(stock_code="600002", event_type="company")],
        None,
        vocab,
        metrics,
        as_of="2026-12-08",
    )
    assert counts["leader_spillover"] == 1
    assert alerts[0]["alert_scope"] == "leader_spillover"
    assert alerts[0]["spillover_reason"] == "top3_leader"


def test_leader_spillover_top3_amount(vocab):
    metrics = {"880001": _metrics(
        {"600001": {"float_mv": 100.0, "avg_amt_20d": 10.0},
         "600002": {"float_mv": 50.0, "avg_amt_20d": 20.0}},
        top_float=["600001"],
        top_amount=["600002"],
    )}
    alerts, _, _ = classify_negative_alerts(
        [_event(stock_code="600002")],
        None,
        vocab,
        metrics,
        as_of="2026-12-08",
    )
    assert alerts[0]["spillover_reason"] == "top3_leader"


def test_leader_spillover_weight(vocab):
    metrics = {"880001": _metrics(
        {"600009": {"float_mv": 15.0, "avg_amt_20d": 1.0},
         "600010": {"float_mv": 85.0, "avg_amt_20d": 99.0}},
        top_float=["600010"],
        top_amount=["600010"],
        total_mv=100.0,
    )}
    alerts, _, _ = classify_negative_alerts(
        [_event(stock_code="600009")],
        None,
        vocab,
        metrics,
        as_of="2026-12-08",
    )
    assert alerts[0]["alert_scope"] == "leader_spillover"
    assert alerts[0]["spillover_reason"] == "top3_leader"


def test_leader_spillover_cluster_three_stocks(vocab):
    events = [
        _event(title=f"板块个股{i}负面", stock_code=f"60010{i}") for i in range(3)
    ]
    metrics = {"880001": _metrics(
        {f"60010{i}": {"float_mv": 1.0, "avg_amt_20d": 1.0} for i in range(3)},
        top_float=[],
        top_amount=[],
        total_mv=1000.0,
    )}
    alerts, _, counts = classify_negative_alerts(
        events, None, vocab, metrics, as_of="2026-12-08"
    )
    assert counts["leader_spillover"] == 3
    assert {alert["spillover_reason"] for alert in alerts} == {"cluster_3plus"}


def test_cluster_below_threshold_suppressed(vocab):
    events = [_event(stock_code="600100"), _event(stock_code="600101")]
    metrics = {"880001": _metrics(
        {f"60010{i}": {"float_mv": 1.0, "avg_amt_20d": 1.0} for i in range(2)},
        top_float=[],
        top_amount=[],
        total_mv=1000.0,
    )}
    _, suppressed, counts = classify_negative_alerts(
        events, None, vocab, metrics, as_of="2026-12-08"
    )
    assert counts["leader_spillover"] == 0
    assert counts["suppressed_to_ledger"] == 2
    assert all(row["event_kind"] == "raw_news" for row in suppressed)


def test_missing_metrics_suppresses_non_held(vocab):
    _, suppressed, counts = classify_negative_alerts(
        [_event(stock_code="600001", confidence=0.99)],
        None,
        vocab,
        {},
        as_of="2026-12-08",
    )
    assert counts["suppressed_to_ledger"] == 1
    assert suppressed[0]["board_code"] == "880001"
    assert suppressed[0]["source_channel"] == "news"


def test_announcement_suppressed_marks_event_kind(vocab):
    _, suppressed, _ = classify_negative_alerts(
        [_event(stock_code="600001", source_channel="structured_announcement")],
        None,
        vocab,
        {},
        as_of="2026-12-08",
    )
    assert suppressed[0]["event_kind"] == "announcement"


# --------------------------------------------------------------------------- #
# 归一 / 去重 / 计数
# --------------------------------------------------------------------------- #
def test_dedupe_keeps_highest_confidence(vocab, holdings):
    events = [
        _event(title="某公司被立案调查", stock_code="600519", confidence=0.7),
        _event(title="某公司被立案调查！", stock_code="600519", confidence=0.95),
    ]
    alerts, _, counts = classify_negative_alerts(
        events, holdings, vocab, {}, as_of="2026-12-08"
    )
    assert len(alerts) == 1
    assert counts["holding_direct"] == 1
    assert alerts[0]["confidence"] == 0.95


def test_positive_direction_is_ignored(vocab):
    alerts, suppressed, counts = classify_negative_alerts(
        [_event(direction="positive", stock_code="600519")],
        SimpleNamespace(symbols=["600519"]),
        vocab,
        {},
        as_of="2026-12-08",
    )
    assert alerts == [] and suppressed == []
    assert sum(counts.values()) == 0


def test_unknown_board_is_dropped(vocab):
    _, suppressed, counts = classify_negative_alerts(
        [_event(board_code="999999", stock_code="600001")],
        None,
        vocab,
        {},
        as_of="2026-12-08",
    )
    assert counts["suppressed_to_ledger"] == 1
    assert suppressed[0]["board_code"] == ""


def test_board_codes_all_resolved(vocab):
    alerts, _, _ = classify_negative_alerts(
        [_event(board_code="880002", board_codes=["880002", "880003"])],
        None,
        vocab,
        {},
        as_of="2026-12-08",
    )
    assert alerts[0]["board_code"] == "880002"
    assert alerts[0]["board_codes"] == ["880002", "880003"]
    assert alerts[0]["board_name"] == "白酒"


def test_counts_cover_all_four_scopes(vocab, holdings):
    events = [
        _event(title="持仓股负面", stock_code="600519"),
        _event(title="板块关税", event_type="tariff", stock_code="", board_code="880002"),
        _event(title="板块龙头负面", stock_code="600001"),
        _event(title="边缘个股负面", stock_code="600002", board_code="880003"),
    ]
    metrics = {
        "880001": _metrics(
            {"600001": {"float_mv": 10.0, "avg_amt_20d": 1.0}},
            top_float=["600001"],
            top_amount=["600001"],
            total_mv=10.0,
        ),
    }
    _, _, counts = classify_negative_alerts(
        events, holdings, vocab, metrics, as_of="2026-12-08"
    )
    assert set(counts) == set(SCOPE_KEYS)
    assert counts == {
        "holding_direct": 1,
        "sector_wide": 1,
        "leader_spillover": 1,
        "suppressed_to_ledger": 1,
    }


# --------------------------------------------------------------------------- #
# 板块权重快照
# --------------------------------------------------------------------------- #
def _write_snapshot(path, as_of, stocks):
    payload = {
        "as_of": as_of,
        "stocks": stocks,
        "sectors": {},
        "macro": {},
        "meta": {},
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_load_board_metrics_aggregates(tmp_path, vocab):
    _write_snapshot(
        tmp_path / "2026-12-08.json",
        "2026-12-08",
        {
            "600001": {"code": "600001", "board_codes": ["880001", "880002"],
                       "float_mv": 100.0, "avg_amt_20d": 10.0},
            "600002": {"code": "600002", "board_codes": ["880001"],
                       "float_mv": 50.0, "avg_amt_20d": 30.0},
            "600003": {"code": "600003", "board_codes": ["880001"],
                       "float_mv": 25.0, "avg_amt_20d": 20.0},
            "600004": {"code": "600004", "board_codes": ["999999"],
                       "float_mv": 999.0, "avg_amt_20d": 999.0},
        },
    )
    metrics = load_board_metrics("2026-12-08", vocab, supply_dir=tmp_path)
    assert set(metrics) == {"880001", "880002"}
    bank = metrics["880001"]
    assert bank["stocks"]["600001"] == {"float_mv": 100.0, "avg_amt_20d": 10.0}
    assert bank["total_float_mv"] == 175.0
    assert bank["total_amount"] == 60.0
    assert bank["top3_by_float_mv"] == ["600001", "600002", "600003"]
    assert bank["top3_by_amount"] == ["600002", "600003", "600001"]
    assert bank["max_weight"] == pytest.approx(100.0 / 175.0, rel=1e-6)


def test_load_board_metrics_latest_le_as_of(tmp_path, vocab):
    _write_snapshot(
        tmp_path / "2026-12-05.json",
        "2026-12-05",
        {"600001": {"code": "600001", "board_codes": ["880001"],
                    "float_mv": 10.0, "avg_amt_20d": 1.0}},
    )
    _write_snapshot(
        tmp_path / "2026-12-09.json",
        "2026-12-09",
        {"600002": {"code": "600002", "board_codes": ["880002"],
                    "float_mv": 20.0, "avg_amt_20d": 2.0}},
    )
    metrics = load_board_metrics("2026-12-08", vocab, supply_dir=tmp_path)
    assert set(metrics) == {"880001"}


def test_load_board_metrics_env_date_wins_over_latest(tmp_path, vocab, monkeypatch):
    _write_snapshot(
        tmp_path / "2026-12-05.json",
        "2026-12-05",
        {"600001": {"code": "600001", "board_codes": ["880001"],
                    "float_mv": 10.0, "avg_amt_20d": 1.0}},
    )
    _write_snapshot(
        tmp_path / "2026-12-09.json",
        "2026-12-09",
        {"600002": {"code": "600002", "board_codes": ["880002"],
                    "float_mv": 20.0, "avg_amt_20d": 2.0}},
    )
    monkeypatch.setenv("GOT_DEFENSIVE_SUPPLY_DATE", "2026-12-09")
    metrics = load_board_metrics("2026-12-08", vocab, supply_dir=tmp_path)
    assert set(metrics) == {"880002"}


def test_load_board_metrics_missing_returns_empty(tmp_path, vocab):
    assert load_board_metrics("2026-12-08", vocab, supply_dir=tmp_path) == {}
