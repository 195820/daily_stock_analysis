# -*- coding: utf-8 -*-
"""Node 4 v3.0 Phase 3 anchors：慢变量潜伏池 + 商品期货交叉快照回归。"""

from __future__ import annotations

import json
import statistics
from datetime import date, timedelta

import pytest

from src.got.node4 import v3_anchors
from src.storage import (
    DatabaseManager,
    Node4BoardLedgerRecord,
    Node4SlowBurnStateRecord,
)


class _Entry:
    def __init__(self, code, name, board_type="industry", aliases=()):
        self.code = code
        self.name = name
        self.board_type = board_type
        self.aliases = tuple(aliases)


class _Vocab:
    def __init__(self, entries):
        self.entries = list(entries)

    def resolve(self, ref):
        text = str(ref or "").strip()
        for entry in self.entries:
            if text == entry.code or text == entry.name or text in entry.aliases:
                return entry
        return None


def _weekday_open(day: date) -> bool:
    return day.weekday() < 5


def _weekdays_ending(end: date, count: int) -> list[date]:
    days: list[date] = []
    cursor = end
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= timedelta(days=1)
    return sorted(days)


def _compound_pct(values):
    factor = 1.0
    for pct in values:
        factor *= 1.0 + pct / 100.0
    return ((factor - 1.0) * 100.0)


def _write_history(path, history):
    path.write_text(
        json.dumps(history, ensure_ascii=False, sort_keys=True), encoding="utf-8"
    )


def _steel_vocab():
    return _Vocab(
        [
            _Entry("880001", "钢铁", aliases=("特钢",)),
            _Entry("880002", "有色", aliases=("铜",)),
        ]
    )


# --------------------------------------------------------------------------- #
# 慢变量潜伏池
# --------------------------------------------------------------------------- #
def test_slow_burn_first_seen_and_activation_slope(tmp_path, monkeypatch):
    monkeypatch.setattr(v3_anchors, "_is_trading_day", _weekday_open)
    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'slow_burn.db'}")
    try:
        first_day = date(2026, 1, 5)
        with db.session_scope() as session:
            rows = v3_anchors.update_slow_burn_radar(
                [
                    {
                        "cluster_id": "cls:slow",
                        "title": "煤炭供给收缩的次级传导",
                        "relevance_tier": "indirect_1hop",
                        "board_codes": ["880001"],
                        "sources_seen": ["cls", "sina"],
                        "evidence_ids": ["raw:a"],
                        "mention_count": 2,
                    },
                    {
                        "cluster_id": "cls:direct",
                        "title": "直接催化不进慢变量",
                        "relevance_tier": "direct",
                        "board_codes": ["880001"],
                    },
                ],
                as_of=first_day,
                session=session,
            )
            assert len(rows) == 1
            row = rows[0]
            assert row["cluster_id"] == "cls:slow"
            assert row["status"] == "warming_up"
            assert row["observed_trading_days"] == 1
            assert row["slope_14d"] is None
            assert row["board_codes"] == ["880001"]
            assert row["sources_seen"] == ["cls", "sina"]
            assert row["mention_count"] == 2
            assert row["backfilled"] is False
            record = session.get(Node4SlowBurnStateRecord, "cls:slow")
            assert record is not None
            assert record.first_seen_date == first_day.isoformat()
            assert json.loads(record.evidence_ids) == ["raw:a"]
            assert session.get(Node4SlowBurnStateRecord, "cls:direct") is None

            # 14 个交易日（含首日）后转 active，斜率来自 14 日台账提及数 1..14。
            sessions = _weekdays_ending(date(2026, 1, 22), 14)
            assert sessions[0] == first_day
            for idx, session_day in enumerate(sessions, start=1):
                session.add(
                    Node4BoardLedgerRecord(
                        item_id=f"item-{idx}",
                        event_kind="raw_news",
                        board_code="880001",
                        board_name="钢铁",
                        title="慢变量台账",
                        direction="positive",
                        mention_count=idx,
                        first_seen_date=session_day,
                        last_seen_date=session_day,
                        cluster_id="cls:slow",
                    )
                )
            session.flush()
            rows = v3_anchors.update_slow_burn_radar(
                [
                    {
                        "cluster_id": "cls:slow",
                        "title": "煤炭供给收缩的次级传导",
                        "relevance_tier": "indirect_1hop",
                        "board_codes": ["880001"],
                        "sources_seen": ["wallstreetcn"],
                        "evidence_ids": ["raw:b"],
                        "mention_count": 3,
                    }
                ],
                as_of=sessions[-1],
                session=session,
            )
            row = rows[0]
            assert row["status"] == "active"
            assert row["observed_trading_days"] == 14
            assert row["mention_count"] == 5
            assert row["sources_seen"] == ["cls", "sina", "wallstreetcn"]
            assert row["backfilled"] is False
            assert row["slope_14d"] == pytest.approx(1.0, abs=1e-6)
            record = session.get(Node4SlowBurnStateRecord, "cls:slow")
            assert json.loads(record.evidence_ids) == ["raw:a", "raw:b"]
    finally:
        DatabaseManager.reset_instance()


def test_backfill_slow_burn_rows_deterministic_and_preserved(tmp_path, monkeypatch):
    monkeypatch.setattr(v3_anchors, "_is_trading_day", _weekday_open)
    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'backfill.db'}")
    as_of = date(2026, 1, 5)
    try:
        rows = v3_anchors.backfill_slow_burn_rows(
            [
                {
                    "cluster_id": "cls:b",
                    "title": "活跃簇",
                    "board_codes": ["880001"],
                    "first_seen_date": date(2025, 12, 1).isoformat(),
                    "observed_trading_days": 20,
                    "slope_14d": 0.25,
                    "mention_count": 7,
                    "sources_seen": ["cls"],
                    "evidence_ids": ["e1"],
                },
                {
                    "cluster_id": "cls:a",
                    "title": "冷启动簇",
                    "board_code": "880001",
                    "observed_trading_days": 5,
                    "slope_14d": 0.9,
                    "mention_count": 2,
                },
            ],
            as_of=as_of,
        )
        assert [row["cluster_id"] for row in rows] == ["cls:a", "cls:b"]
        assert rows[0]["status"] == "warming_up"
        assert rows[0]["slope_14d"] is None
        assert rows[0]["backfilled"] is True
        assert rows[1]["status"] == "active"
        assert rows[1]["observed_trading_days"] == 20
        assert rows[1]["slope_14d"] == pytest.approx(0.25)
        assert rows[1]["backfilled"] is True

        with db.session_scope() as session:
            record = session.get(Node4SlowBurnStateRecord, "cls:b")
            assert record is not None
            assert bool(record.backfilled) is True
            assert record.status == "active"
            radar = v3_anchors.update_slow_burn_radar(
                [
                    {
                        "cluster_id": "cls:b",
                        "title": "活跃簇",
                        "relevance_tier": "indirect_1hop",
                        "board_codes": ["880001"],
                    }
                ],
                as_of=date(2026, 1, 6),
                session=session,
            )
            assert radar[0]["backfilled"] is True
            assert radar[0]["status"] == "active"
    finally:
        DatabaseManager.reset_instance()

    # DB 不可用时仍 fail-open 返回确定性结果。
    monkeypatch.setattr(
        v3_anchors.DatabaseManager,
        "get_instance",
        classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("db down"))),
    )
    fallback = v3_anchors.backfill_slow_burn_rows(
        [{"cluster_id": "cls:x", "observed_trading_days": 14}], as_of=as_of
    )
    assert fallback == v3_anchors.backfill_slow_burn_rows(
        [{"cluster_id": "cls:x", "observed_trading_days": 14}], as_of=as_of
    )
    assert fallback[0]["status"] == "active"
    assert fallback[0]["backfilled"] is True


# --------------------------------------------------------------------------- #
# 商品期货交叉快照
# --------------------------------------------------------------------------- #
def test_commodity_snapshot_metrics_and_sigma(tmp_path, monkeypatch):
    monkeypatch.setattr(v3_anchors, "_is_trading_day", _weekday_open)
    as_of = date(2026, 12, 22)
    days = _weekdays_ending(as_of, 25)
    values = [0.5, -0.2, 0.8, 0.1, -0.4, 0.3, 0.6, -0.1, 0.2, 0.7,
              -0.3, 0.4, 0.0, 0.9, -0.5, 0.25, 0.35, -0.15, 0.45, 0.55,
              0.05, -0.25, 0.65, 0.15, 0.75]
    history = {
        day.isoformat(): {"RB": value} for day, value in zip(days, values)
    }
    path = tmp_path / "commodity_history.json"
    _write_history(path, history)

    snapshot = v3_anchors.build_commodity_snapshot(
        as_of, _steel_vocab(), history_path=path
    )
    assert snapshot["status"] == "ok"
    assert snapshot["as_of"] == as_of.isoformat()
    assert snapshot["history_dates"] == [day.isoformat() for day in days]
    assert snapshot["source"] == "node4:commodity_history"
    assert snapshot["coverage"] == {"commodities_with_sigma": 1, "total": 1}
    assert len(snapshot["alerts"]) == 1
    assert snapshot["alerts"][0]["root"] == "RB"

    rb = snapshot["commodities"]["RB"]
    assert rb["commodity"] == "螺纹钢"
    assert rb["board_codes"] == ["880001"]
    assert rb["change_pct_1d"] == pytest.approx(values[-1], abs=1e-4)
    assert rb["change_pct_5d"] == pytest.approx(
        _compound_pct(values[-5:]), abs=1e-4
    )
    assert rb["change_pct_20d"] == pytest.approx(
        _compound_pct(values[-20:]), abs=1e-4
    )
    rolling_5d = [
        _compound_pct(values[i - 4 : i + 1]) for i in range(4, len(values))
    ]
    expected_sigma = statistics.stdev(rolling_5d[-20:])
    assert rb["sigma_n"] == pytest.approx(expected_sigma, abs=1e-5)


def test_commodity_sigma_min_periods_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(v3_anchors, "_is_trading_day", _weekday_open)
    as_of = date(2026, 12, 22)
    path = tmp_path / "commodity_history.json"

    # 13 个观测 → 9 个 5D 收益 < min_periods=10。
    days_13 = _weekdays_ending(as_of, 13)
    _write_history(
        path,
        {
            day.isoformat(): {"AU": (0.2 if idx % 2 == 0 else -0.1)}
            for idx, day in enumerate(days_13)
        },
    )
    snap = v3_anchors.build_commodity_snapshot(
        as_of, _steel_vocab(), history_path=path
    )
    assert snap["commodities"]["AU"]["sigma_n"] is None
    assert snap["coverage"] == {"commodities_with_sigma": 0, "total": 1}

    # 14 个观测 → 10 个 5D 收益，达到 min_periods。
    days_14 = _weekdays_ending(as_of, 14)
    _write_history(
        path,
        {
            day.isoformat(): {"AU": (0.2 if idx % 2 == 0 else -0.1)}
            for idx, day in enumerate(days_14)
        },
    )
    snap = v3_anchors.build_commodity_snapshot(
        as_of, _steel_vocab(), history_path=path
    )
    assert snap["commodities"]["AU"]["sigma_n"] is not None
    assert snap["coverage"] == {"commodities_with_sigma": 1, "total": 1}


def test_commodity_alert_suppression_and_reverse_lookup(tmp_path, monkeypatch):
    monkeypatch.setattr(v3_anchors, "_is_trading_day", _weekday_open)
    as_of = date(2026, 12, 22)
    days = _weekdays_ending(as_of, 25)
    values = [0.1 if idx % 2 == 0 else -0.1 for idx in range(24)] + [6.0]
    history = {day.isoformat(): {"RB": value} for day, value in zip(days, values)}
    path = tmp_path / "commodity_history.json"
    _write_history(path, history)

    ledger_rows = [
        {
            "item_id": "l1",
            "cluster_id": "cls:l1",
            "board_code": "880001",
            "board_name": "钢铁",
            "title": "钢铁供给收紧",
            "direction": "positive",
            "last_seen_date": (as_of - timedelta(days=5)).isoformat(),
            "mention_count": 3,
        },
        {
            "item_id": "l2",
            "cluster_id": "cls:l2",
            "board_code": "880001",
            "title": "钢铁需求走弱",
            "direction": "negative",
            "last_seen_date": (as_of - timedelta(days=4)).isoformat(),
        },
        {
            "item_id": "l3",
            "cluster_id": "cls:l3",
            "board_code": "880001",
            "title": "钢铁旧闻",
            "direction": "positive",
            "last_seen_date": (as_of - timedelta(days=31)).isoformat(),
        },
        {
            "item_id": "l4",
            "cluster_id": "cls:l4",
            "board_code": "999999",
            "title": "螺纹钢价格上涨",
            "direction": "positive",
            "last_seen_date": (as_of - timedelta(days=2)).isoformat(),
        },
    ]
    slow_rows = [
        {
            "cluster_id": "cls:slow-pos",
            "title": "特钢慢变量",
            "board_codes": json.dumps(["880001"]),
            "direction": "positive",
            "last_seen_date": (as_of - timedelta(days=3)).isoformat(),
            "mention_count": 4,
        },
        {
            "cluster_id": "cls:slow-neg",
            "title": "特钢利空",
            "board_codes": ["880001"],
            "direction": "negative",
            "last_seen_date": (as_of - timedelta(days=2)).isoformat(),
        },
        {
            "cluster_id": "cls:slow-old",
            "title": "特钢旧慢变量",
            "board_codes": ["880001"],
            "direction": "positive",
            "last_seen_date": (as_of - timedelta(days=40)).isoformat(),
        },
    ]

    snapshot = v3_anchors.build_commodity_snapshot(
        as_of,
        _steel_vocab(),
        history_path=path,
        board_ledger_rows=ledger_rows,
        slow_burn_rows=slow_rows,
    )
    assert len(snapshot["alerts"]) == 1
    alert = snapshot["alerts"][0]
    assert alert["type"] == "commodity_driven_alert"
    assert alert["root"] == "RB"
    assert alert["direction"] == "positive"
    assert alert["change_pct_5d"] > 2.0 * alert["sigma_n"]
    assert alert["sigma_n"] > 0
    assert [m["cluster_id"] for m in alert["ledger_matches"]] == [
        "cls:l4",
        "cls:l1",
    ]
    assert [m["cluster_id"] for m in alert["slow_burn_matches"]] == [
        "cls:slow-pos"
    ]

    # 当日对应新闻（商品标签或板块名）抑制 alert。
    suppressed_by_label = v3_anchors.build_commodity_snapshot(
        as_of,
        _steel_vocab(),
        history_path=path,
        board_ledger_rows=ledger_rows,
        slow_burn_rows=slow_rows,
        news_titles=["螺纹钢期货主力大涨"],
    )
    assert suppressed_by_label["alerts"] == []
    assert suppressed_by_label["commodities"]["RB"]["commodity_driven_alert"] is False

    suppressed_by_board = v3_anchors.build_commodity_snapshot(
        as_of,
        _steel_vocab(),
        history_path=path,
        board_ledger_rows=ledger_rows,
        slow_burn_rows=slow_rows,
        news_titles=[{"title": "钢铁板块走强"}],
    )
    assert suppressed_by_board["alerts"] == []

    # 当日同板块台账行同样抑制 alert。
    same_day_rows = [
        *ledger_rows,
        {
            "item_id": "same-day",
            "board_code": "880001",
            "board_name": "钢铁",
            "title": "今日钢铁动态",
            "direction": "positive",
            "last_seen_date": as_of.isoformat(),
        },
    ]
    suppressed_by_ledger = v3_anchors.build_commodity_snapshot(
        as_of,
        _steel_vocab(),
        history_path=path,
        board_ledger_rows=same_day_rows,
        slow_burn_rows=slow_rows,
    )
    assert suppressed_by_ledger["alerts"] == []


def test_commodity_reverse_lookup_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(v3_anchors, "_is_trading_day", _weekday_open)
    as_of = date(2026, 12, 22)
    days = _weekdays_ending(as_of, 25)
    values = [0.1 if idx % 2 == 0 else -0.1 for idx in range(24)] + [6.0]
    path = tmp_path / "commodity_history.json"
    _write_history(
        path,
        {day.isoformat(): {"RB": value} for day, value in zip(days, values)},
    )
    ledger_rows = [
        {
            "item_id": f"l{i}",
            "cluster_id": f"cls:l{i}",
            "board_code": "880001",
            "title": "钢铁",
            "direction": "positive",
            "last_seen_date": (as_of - timedelta(days=1)).isoformat(),
        }
        for i in range(12)
    ]
    snapshot = v3_anchors.build_commodity_snapshot(
        as_of, _steel_vocab(), history_path=path, board_ledger_rows=ledger_rows
    )
    assert len(snapshot["alerts"][0]["ledger_matches"]) == 10


def test_commodity_snapshot_normalizes_legacy_contract_codes(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(v3_anchors, "_is_trading_day", _weekday_open)
    as_of = date(2026, 12, 22)
    days = _weekdays_ending(as_of, 20)
    legacy_codes = ["RB2410", "RB2501", "rb2601"]
    history = {}
    for idx, day in enumerate(days):
        code = legacy_codes[idx % len(legacy_codes)]
        history[day.isoformat()] = {code: 0.5 if idx % 2 == 0 else -0.2}
    path = tmp_path / "legacy_commodity_history.json"
    _write_history(path, history)

    snapshot = v3_anchors.build_commodity_snapshot(
        as_of, _steel_vocab(), history_path=path
    )
    assert snapshot["status"] == "ok"
    assert set(snapshot["commodities"]) == {"RB"}
    rb = snapshot["commodities"]["RB"]
    twenty = [0.5 if idx % 2 == 0 else -0.2 for idx in range(20)]
    assert rb["change_pct_5d"] == pytest.approx(
        _compound_pct(twenty[-5:]), abs=1e-4
    )
    assert rb["change_pct_20d"] == pytest.approx(
        _compound_pct(twenty), abs=1e-4
    )


def test_commodity_snapshot_missing_empty_and_corrupt_fail_open(tmp_path):
    missing = v3_anchors.build_commodity_snapshot(
        "2026-12-22", history_path=tmp_path / "missing.json"
    )
    assert missing["status"] == "degraded"
    assert missing["commodities"] == {}
    assert missing["alerts"] == []
    assert missing["history_dates"] == []
    assert missing["coverage"] == {"commodities_with_sigma": 0, "total": 0}

    corrupt_path = tmp_path / "corrupt.json"
    corrupt_path.write_text("{not-json", encoding="utf-8")
    corrupt = v3_anchors.build_commodity_snapshot(
        "2026-12-22", history_path=corrupt_path
    )
    assert corrupt["status"] == "degraded"
    assert corrupt["commodities"] == {}

    empty_path = tmp_path / "empty.json"
    empty_path.write_text("{}", encoding="utf-8")
    empty = v3_anchors.build_commodity_snapshot(
        "2026-12-22", history_path=empty_path
    )
    assert empty["status"] == "degraded"

    non_mapping_path = tmp_path / "list.json"
    non_mapping_path.write_text("[1, 2, 3]", encoding="utf-8")
    non_mapping = v3_anchors.build_commodity_snapshot(
        "2026-12-22", history_path=non_mapping_path
    )
    assert non_mapping["status"] == "degraded"
