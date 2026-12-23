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
    is_hk_routine_disclosure,
    load_board_metrics,
    load_stock_identity,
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


def test_sector_wide_explicit_scope_passes(vocab):
    alerts, _, counts = classify_negative_alerts(
        [
            _event(
                event_type="tariff",
                stock_code="",
                confidence=0.8,
                impact_scope="sector",
            )
        ],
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
        [
            _event(
                event_type="tariff",
                stock_code="",
                confidence=0.5,
                impact_scope="sector",
            )
        ],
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
        [
            _event(
                event_type="tariff",
                stock_code="",
                confidence=0.8,
                impact_scope="sector",
            )
        ],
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


def test_leader_spillover_uses_weight_argmax_trigger_board():
    boards = ["880001", "880002", "880003", "880004", "880409"]
    vocab = FakeVocab([_entry(code, f"板块{code}") for code in boards])
    metrics = {}
    for code in boards:
        if code == "880409":
            metrics[code] = _metrics(
                {
                    "002024": {"float_mv": 52.5, "avg_amt_20d": 1.0},
                    "600999": {"float_mv": 47.5, "avg_amt_20d": 1.0},
                },
                total_mv=100.0,
            )
        else:
            metrics[code] = _metrics(
                {
                    "002024": {"float_mv": 10.0, "avg_amt_20d": 1.0},
                    "600998": {"float_mv": 990.0, "avg_amt_20d": 1.0},
                },
                total_mv=1000.0,
            )
    trace = {}
    alerts, _, counts = classify_negative_alerts(
        [
            _event(
                title="ST易购被立案调查",
                stock_code="002024",
                board_code=boards[0],
                board_codes=boards,
            )
        ],
        None,
        vocab,
        metrics,
        as_of="2026-12-08",
        trace=trace,
    )
    assert counts["leader_spillover"] == 1
    alert = alerts[0]
    assert alert["alert_scope"] == "leader_spillover"
    assert alert["spillover_reason"] == "top3_leader"
    assert alert["board_code"] == "880409"
    assert alert["board_codes"] == ["880409"]
    assert trace == {"trigger_board_fallback_count": 0}


def test_leader_spillover_top3_requires_trigger_board_membership(vocab):
    metrics = {"880001": _metrics(
        {"600001": {"float_mv": 100.0, "avg_amt_20d": 10.0}},
        top_float=["600002", "600001"],
        top_amount=["600002", "600001"],
    )}
    alerts, suppressed, counts = classify_negative_alerts(
        [_event(stock_code="600002", event_type="company")],
        None,
        vocab,
        metrics,
        as_of="2026-12-08",
    )
    assert counts["leader_spillover"] == 0
    assert counts["suppressed_to_ledger"] == 1
    assert alerts == []
    assert len(suppressed) == 1


def test_trigger_board_falls_back_when_metrics_missing(vocab):
    trace = {}
    _, suppressed, counts = classify_negative_alerts(
        [
            _event(
                stock_code="600001",
                board_code="880002",
                board_codes=["880001", "880002"],
            )
        ],
        None,
        vocab,
        {},
        as_of="2026-12-08",
        trace=trace,
    )
    assert counts["suppressed_to_ledger"] == 1
    assert suppressed[0]["board_code"] == "880002"
    assert trace == {"trigger_board_fallback_count": 1}


def test_trigger_board_falls_back_when_stock_suspended():
    vocab = FakeVocab([_entry("880001", "银行"), _entry("880409", "商贸")])
    metrics = {
        "880001": _metrics(
            {"600001": {"float_mv": 10.0, "avg_amt_20d": 1.0}},
            top_float=["600001"],
            top_amount=["600001"],
            total_mv=100.0,
        ),
        "880409": _metrics(
            {
                "600001": {
                    "float_mv": 90.0,
                    "avg_amt_20d": 1.0,
                    "is_suspended": True,
                }
            },
            total_mv=100.0,
        ),
    }
    trace = {}
    alerts, _, counts = classify_negative_alerts(
        [
            _event(
                stock_code="600001",
                board_code="880001",
                board_codes=["880001", "880409"],
            )
        ],
        None,
        vocab,
        metrics,
        as_of="2026-12-08",
        trace=trace,
    )
    assert counts["leader_spillover"] == 1
    assert alerts[0]["board_code"] == "880001"
    assert alerts[0]["board_codes"] == ["880001"]
    assert trace == {"trigger_board_fallback_count": 1}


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


def test_cluster_3plus_alert_keeps_only_trigger_board():
    boards = [f"88000{i}" for i in range(1, 8)]
    vocab = FakeVocab([_entry(code, f"板块{i}") for i, code in enumerate(boards, 1)])
    events = [
        _event(
            title="开普检测:大股东减持",
            stock_code="003008",
            board_code="880001",
            board_codes=list(boards),
        ),
        _event(
            title="002009 减持公告",
            stock_code="002009",
            board_code="880001",
            board_codes=list(boards),
        ),
        _event(title="同板块个股负面", stock_code="600001"),
    ]
    alerts, _, _ = classify_negative_alerts(
        events, None, vocab, {}, as_of="2026-12-08"
    )

    by_stock = {alert["stock_code"]: alert for alert in alerts}
    for stock_code in ("003008", "002009"):
        alert = by_stock[stock_code]
        assert alert["alert_scope"] == "leader_spillover"
        assert alert["spillover_reason"] == "cluster_3plus"
        assert alert["board_code"] == "880001"
        assert alert["board_codes"] == ["880001"]
        assert alert["title"]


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
        [
            _event(
                board_code="880002",
                board_codes=["880002", "880003"],
                impact_scope="sector",
            )
        ],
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
        _event(
            title="板块关税",
            event_type="tariff",
            stock_code="",
            board_code="880002",
            impact_scope="sector",
        ),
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
# D1：impact_scope 闸门 / 个股身份兜底 / 港股例行披露
# --------------------------------------------------------------------------- #
def test_missing_impact_scope_defaults_company(vocab):
    """缺 impact_scope 的板块级 event_type 不得单独升格 sector_wide。"""
    alerts, suppressed, counts = classify_negative_alerts(
        [_event(event_type="tariff", stock_code="", confidence=0.9)],
        None,
        vocab,
        {},
        as_of="2026-12-08",
    )
    assert alerts == []
    assert counts["sector_wide"] == 0
    assert counts["suppressed_to_ledger"] == 1
    assert suppressed[0]["impact_scope"] == "company"
    assert suppressed[0]["alert_scope"] == "suppressed_to_ledger"


def test_invalid_impact_scope_falls_back_to_company(vocab):
    _, suppressed, counts = classify_negative_alerts(
        [_event(impact_scope="industry", stock_code="", confidence=0.9)],
        None,
        vocab,
        {},
        as_of="2026-12-08",
    )
    assert counts["sector_wide"] == 0
    assert suppressed[0]["impact_scope"] == "company"


def test_explicit_sector_alert_carries_impact_scope(vocab):
    alerts, _, _ = classify_negative_alerts(
        [_event(stock_code="", confidence=0.9, impact_scope="sector")],
        None,
        vocab,
        {},
        as_of="2026-12-08",
    )
    assert alerts[0]["alert_scope"] == "sector_wide"
    assert alerts[0]["impact_scope"] == "sector"


def test_zhongyuan_hk_event_resolves_to_company_not_sector_wide(vocab):
    """12-09 中原证券：空 stock_code + 港股 URL 不得升格板块利空。"""
    event = _event(
        title="中原证券遭易方达基金减持72.9万股 每股作价1.33港元",
        event_type="major_reduction",
        stock_code="",
        stock_name="中原证券",
        board_code="880472",
        confidence=0.72,
    )
    alerts, suppressed, counts = classify_negative_alerts(
        [event],
        None,
        vocab,
        {},
        as_of="2026-12-09",
        stock_name_index={"中原证券": "601375"},
        stock_boards={"601375": ["880472"]},
    )
    assert counts == {
        "holding_direct": 0,
        "sector_wide": 0,
        "leader_spillover": 0,
        "suppressed_to_ledger": 1,
    }
    assert alerts == []
    assert suppressed[0]["board_code"] == "880472"
    assert suppressed[0]["stock_code"] == "601375"
    assert suppressed[0]["impact_scope"] == "company"


def test_name_resolution_reaches_holding_direct(vocab, holdings):
    alerts, _, counts = classify_negative_alerts(
        [_event(title="贵州茅台被立案调查", stock_code="", stock_name="贵州茅台")],
        holdings,
        vocab,
        {},
        as_of="2026-12-08",
        stock_name_index={"贵州茅台": "600519"},
    )
    assert counts["holding_direct"] == 1
    assert alerts[0]["stock_code"] == "600519"


def test_missing_board_takes_first_board_from_identity(vocab):
    alerts, _, _ = classify_negative_alerts(
        [_event(stock_code="600519", board_code="")],
        SimpleNamespace(symbols=["600519"]),
        vocab,
        {},
        as_of="2026-12-08",
        stock_boards={"600519": ["880001", "880002"]},
    )
    assert alerts[0]["board_code"] == "880001"
    assert alerts[0]["board_name"] == "银行"


_P_HK = "https://finance.sina.com.cn/stock/hkstock/ggscyd/2026-12-09/doc-x.shtml"


@pytest.mark.parametrize(
    "title",
    [
        "中原证券遭易方达基金减持72.9万股 每股作价1.33港元",
        "哔哩哔哩遭Norges Bank减持46.22万股 每股作价约91.14港元",
        "冠君产业信托遭郑维志三日减持78万股 耗资约166.51万港元",
    ],
)
def test_hk_routine_disclosure_rejects_three_samples(title):
    assert is_hk_routine_disclosure(title, _P_HK) is True


def test_hk_filter_keeps_non_routine_and_non_hk():
    non_routine = "花旗：上调康龙化成及药明生物目标价"
    assert is_hk_routine_disclosure(non_routine, _P_HK) is False
    routine_title = "中原证券遭易方达基金减持72.9万股 每股作价1.33港元"
    assert is_hk_routine_disclosure(routine_title, "https://example.com/a.shtml") is False


def test_load_stock_identity_from_snapshot(tmp_path):
    _write_snapshot(
        tmp_path / "2026-12-09.json",
        "2026-12-09",
        {
            "601375": {
                "code": "601375",
                "name": "中原证券",
                "board_codes": ["880472"],
                "float_mv": 100.0,
                "avg_amt_20d": 10.0,
            },
            "600519": {
                "code": "600519",
                "name": "贵州茅台",
                "board_codes": ["880002", "880003"],
                "float_mv": 900.0,
                "avg_amt_20d": 50.0,
            },
        },
    )
    name_to_code, code_to_boards = load_stock_identity(
        "2026-12-09", supply_dir=tmp_path
    )
    assert name_to_code == {"中原证券": "601375", "贵州茅台": "600519"}
    assert code_to_boards["600519"] == ["880002", "880003"]


def test_load_stock_identity_missing_is_empty(tmp_path):
    assert load_stock_identity("2026-12-09", supply_dir=tmp_path) == ({}, {})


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


def test_load_board_metrics_carries_is_suspended(tmp_path, vocab):
    _write_snapshot(
        tmp_path / "2026-12-08.json",
        "2026-12-08",
        {
            "600001": {
                "code": "600001",
                "board_codes": ["880001"],
                "float_mv": 100.0,
                "avg_amt_20d": 10.0,
                "is_suspended": True,
            },
            "600002": {
                "code": "600002",
                "board_codes": ["880001"],
                "float_mv": 50.0,
                "avg_amt_20d": 30.0,
            },
        },
    )
    metrics = load_board_metrics("2026-12-08", vocab, supply_dir=tmp_path)
    assert metrics["880001"]["stocks"]["600001"]["is_suspended"] is True
    assert "is_suspended" not in metrics["880001"]["stocks"]["600002"]
