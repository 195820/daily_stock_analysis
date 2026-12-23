# -*- coding: utf-8 -*-
"""Node 4 v2.0 异步信息源单测：结构化公告 + 商品期货（2026-12-08）。

覆盖：
- 公告解析：日期窗口 ``[as_of-1, as_of]``、只留负面类型、正向公告丢弃；
- 公告板块映射：行业板块优先、全量 ``board_codes``；
- 公告流状态机：ok / empty / disabled / failed（异常 fail-open）；
- 期货解析：``data.futures_list`` 规整、坏 payload 返回空；
- 周累计涨跌：复合乘法、≤5 日窗口、空历史 None；
- 商品窗口：1d/3d/5d 连续交易日复合、缺口返回 None、周末跳过；
- 商品事件：阈值触发、板块关键词映射、覆盖度门禁 degraded、历史落盘/裁剪、异常 fail-open。
零网络：``fetch_*`` 全部 monkeypatch。
"""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import pytest

from src.got.node4 import announcements, commodity
from src.got.node4.announcements import (
    build_announcement_feed,
    map_announcements_to_boards,
    parse_announcement_payload,
)
from src.got.node4.commodity import (
    build_commodity_events,
    compute_commodity_windows,
    compute_weekly_change,
    compute_window_change,
    parse_futures_payload,
    to_commodity_signals,
)
from src.got.node4.lexicon import COMMODITY_BOARD_KEYWORDS


# --------------------------------------------------------------------------- #
# 测试替身
# --------------------------------------------------------------------------- #
class FakeVocab:
    def __init__(self, entries=(), stock_to_boards=None):
        self.entries = list(entries)
        self.by_code = {entry.code: entry for entry in self.entries}
        self.by_name = {entry.name: entry for entry in self.entries}
        for entry in self.entries:
            for alias in entry.aliases:
                self.by_name.setdefault(alias, entry)
        self.stock_to_boards = dict(stock_to_boards or {})

    def resolve(self, ref):
        text = str(ref or "").strip()
        return self.by_code.get(text) or self.by_name.get(text)


def _entry(code, name, board_type="industry", aliases=()):
    return SimpleNamespace(
        code=code, name=name, board_type=board_type, aliases=tuple(aliases)
    )


def _notice(art_code, title, notice_date, stock_code="600519", stock_name="贵州茅台", columns=("重大事项",)):
    return {
        "art_code": art_code,
        "title": title,
        "notice_date": notice_date,
        "codes": [{"stock_code": stock_code, "short_name": stock_name}],
        "columns": [{"column_name": column} for column in columns],
    }


# --------------------------------------------------------------------------- #
# 公告解析
# --------------------------------------------------------------------------- #
def test_parse_announcement_keeps_negative_and_drops_positive():
    payload = {
        "data": {
            "list": [
                _notice("A1", "股东拟减持不超过2%股份", "2026-12-08 09:00:00"),
                _notice("A2", "2026年业绩预增公告", "2026-12-08 08:00:00"),
                _notice("A3", "关于收到监管问询函的公告", "2026-12-07 18:00:00"),
            ]
        }
    }
    events = parse_announcement_payload(payload, "2026-12-08")
    assert [event["evidence_ids"][0] for event in events] == ["ann:A1", "ann:A3"]
    first = events[0]
    assert first["event_type"] == "major_reduction"
    assert first["direction"] == "negative"
    assert first["confidence"] == 1.0
    assert first["source_channel"] == "structured_announcement"
    assert first["stock_code"] == "600519"
    assert first["stock_name"] == "贵州茅台"
    assert first["published_at"] == "2026-12-08"
    assert first["url"] == "https://data.eastmoney.com/notices/detail/A1.html"


def test_parse_announcement_date_window_filters_old_notices():
    payload = {"list": [
        _notice("B1", "股东拟减持", "2026-12-06 10:00:00"),
        _notice("B2", "股东拟减持", "2026-12-09 10:00:00"),
        _notice("B3", "股东拟减持", "2026-12-07 10:00:00"),
    ]}
    events = parse_announcement_payload(payload, "2026-12-08")
    assert [event["evidence_ids"][0] for event in events] == ["ann:B3"]


def test_parse_announcement_uses_display_time_and_skips_missing_art_code():
    payload = {"data": {"list": [
        {"art_code": "", "title": "股东拟减持", "notice_date": "2026-12-08",
         "codes": [{"stock_code": "000001", "short_name": "平安银行"}], "columns": []},
        {"art_code": "C1", "title": "公司被立案调查", "display_time": "2026-12-08 10:00:00",
         "codes": [{"stock_code": "1", "short_name": "测试"}], "columns": []},
    ]}}
    events = parse_announcement_payload(payload, "2026-12-08")
    assert len(events) == 1
    assert events[0]["stock_code"] == "000001"
    assert events[0]["event_type"] == "investigation"


def test_parse_announcement_bad_payload_is_empty():
    assert parse_announcement_payload(None, "2026-12-08") == []
    assert parse_announcement_payload({"data": {"list": "x"}}, "2026-12-08") == []
    assert parse_announcement_payload([], "2026-12-08") == []

def test_parse_announcement_skips_procedural_inquiry_replies_but_keeps_receipt():
    payload = {"data": {"list": [
        _notice("P1", "关于对深圳证券交易所问询函回复的公告", "2026-12-08 09:00:00", stock_code="002859"),
        _notice("P2", "关于深圳证券交易所问询函的核查意见", "2026-12-08 09:01:00", stock_code="002859"),
        _notice("P3", "关于问询函涉及事项的法律意见书", "2026-12-08 09:02:00", stock_code="002859"),
        _notice("P4", "关于问询函的评估报告", "2026-12-08 09:03:00", stock_code="002859"),
        _notice("P5", "关于问询函中财务事项的说明", "2026-12-08 09:04:00", stock_code="002859"),
        _notice("P6", "关于收到监管问询函的公告", "2026-12-08 09:05:00", stock_code="002859"),
    ]}}
    events = parse_announcement_payload(payload, "2026-12-08")
    assert [event["evidence_ids"][0] for event in events] == ["ann:P6"]


def test_parse_announcement_exempts_expired_reduction_without_selling():
    payload = {"data": {"list": [
        _notice(
            "N1",
            "开普检测:关于公司部分大股东、董事减持计划期限届满未减持公司股份的公告",
            "2026-12-08 09:00:00",
            stock_code="003008",
            stock_name="开普检测",
            columns=("股东/实际控制人股份减持",),
        ),
    ]}}
    events = parse_announcement_payload(payload, "2026-12-08")
    assert events == []


def test_parse_announcement_keeps_expired_reduction_with_followup_plan():
    payload = {"data": {"list": [
        _notice(
            "N2",
            "关于股东减持计划期限届满未减持及后续拟减持的公告",
            "2026-12-08 09:00:00",
        ),
    ]}}
    events = parse_announcement_payload(payload, "2026-12-08")
    assert [event["event_type"] for event in events] == ["major_reduction"]


def test_parse_announcement_exempts_cancelled_reduction_plan():
    payload = {"data": {"list": [
        _notice(
            "N3",
            "关于控股股东取消减持计划的公告",
            "2026-12-08 09:00:00",
        ),
    ]}}
    events = parse_announcement_payload(payload, "2026-12-08")
    assert events == []


def test_parse_announcement_keeps_disclosed_reduction_plan():
    payload = {"data": {"list": [
        _notice(
            "N4",
            "关于大股东减持计划预披露的公告",
            "2026-12-08 09:00:00",
        ),
    ]}}
    events = parse_announcement_payload(payload, "2026-12-08")
    assert [event["event_type"] for event in events] == ["major_reduction"]


def test_parse_announcement_dedupes_same_stock_type_day_cluster():
    payload = {"data": {"list": [
        _notice("Q1", "股东拟减持不超过2%股份", "2026-12-08 09:00:00", stock_code="600519"),
        _notice("Q2", "控股股东减持计划", "2026-12-08 09:10:00", stock_code="600519"),
        _notice("Q3", "公司被立案调查", "2026-12-08 09:20:00", stock_code="600519"),
        _notice("Q4", "股东拟减持", "2026-12-07 09:00:00", stock_code="600519"),
        _notice("Q5", "股东拟减持", "2026-12-08 09:30:00", stock_code="000001"),
    ]}}
    events = parse_announcement_payload(payload, "2026-12-08")
    assert [event["evidence_ids"][0] for event in events] == [
        "ann:Q1",
        "ann:Q3",
        "ann:Q4",
        "ann:Q5",
    ]


# --------------------------------------------------------------------------- #
# 公告板块映射 / 状态机
# --------------------------------------------------------------------------- #
def test_map_announcements_prefers_industry_board():
    vocab = FakeVocab(
        entries=[
            _entry("880002", "消费概念", board_type="concept"),
            _entry("880001", "白酒"),
        ],
        stock_to_boards={"600519": ["880001", "880002"]},
    )
    events = [{
        "title": "股东拟减持", "stock_code": "600519", "stock_name": "贵州茅台",
        "event_type": "major_reduction", "direction": "negative",
        "confidence": 1.0, "evidence_ids": ["ann:A1"],
        "source_channel": "structured_announcement", "published_at": "2026-12-08",
        "url": "https://example.com/A1",
    }]
    mapped = map_announcements_to_boards(events, vocab)
    assert len(mapped) == 1
    assert mapped[0]["board_code"] == "880001"
    assert mapped[0]["board_name"] == "白酒"
    assert mapped[0]["board_codes"] == ["880001", "880002"]
    assert events[0].get("board_code") is None  # 不原地改调用方对象


def test_map_announcements_drops_unmapped_stock():
    vocab = FakeVocab(entries=[_entry("880001", "白酒")], stock_to_boards={})
    assert map_announcements_to_boards([{"stock_code": "600519"}], vocab) == []


def test_build_announcement_feed_disabled():
    events, status = build_announcement_feed(
        "2026-12-08", FakeVocab(), enabled=False
    )
    assert events == [] and status == "disabled"


def test_build_announcement_feed_failed_on_exception(monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(announcements, "fetch_announcements", _boom)
    events, status = build_announcement_feed("2026-12-08", FakeVocab())
    assert events == [] and status == "failed"


def test_build_announcement_feed_empty_when_no_negative(monkeypatch):
    monkeypatch.setattr(
        announcements,
        "fetch_announcements",
        lambda *args, **kwargs: [_notice("D1", "业绩预增", "2026-12-08")],
    )
    events, status = build_announcement_feed("2026-12-08", FakeVocab())
    assert events == [] and status == "empty"


def test_build_announcement_feed_ok(monkeypatch):
    vocab = FakeVocab(
        entries=[_entry("880001", "白酒")],
        stock_to_boards={"600519": ["880001"]},
    )
    monkeypatch.setattr(
        announcements,
        "fetch_announcements",
        lambda *args, **kwargs: [_notice("E1", "股东拟减持", "2026-12-08")],
    )
    events, status = build_announcement_feed("2026-12-08", vocab)
    assert status == "ok"
    assert events[0]["board_code"] == "880001"


# --------------------------------------------------------------------------- #
# 期货解析 / 周累计
# --------------------------------------------------------------------------- #
def test_parse_futures_payload_normalizes():
    payload = {"status_code": 0, "data": {"futures_list": [
        {"name": "原油", "code": "SC0", "rise_and_fall": "2.5", "order": "1"},
        {"name": "", "code": "X0", "rise_and_fall": 1.0},
        {"name": "坏数据", "code": "Y0", "rise_and_fall": "--"},
    ]}}
    quotes = parse_futures_payload(payload)
    assert quotes == [{"name": "原油", "code": "SC0", "change_pct": 2.5, "order": 1}]


def test_parse_futures_payload_bad_payload_is_empty():
    assert parse_futures_payload(None) == []
    assert parse_futures_payload({}) == []
    assert parse_futures_payload({"data": {"futures_list": "x"}}) == []
    assert parse_futures_payload({"data": []}) == []


def test_compute_weekly_change_compounds():
    history = {
        "2026-12-01": {"SC0": 10.0},
        "2026-12-02": {"SC0": -10.0},
    }
    assert compute_weekly_change(history, "SC0") == pytest.approx(-1.0, abs=1e-6)


def test_compute_weekly_change_uses_latest_five_dates():
    history = {
        f"2026-12-0{day}": {"SC0": 10.0} for day in range(1, 8)
    }
    # 7 个 10% 只取最近 5 个：1.1**5 - 1
    assert compute_weekly_change(history, "SC0") == pytest.approx(
        (1.1 ** 5 - 1) * 100, abs=1e-4
    )


def test_compute_weekly_change_missing_code_is_none():
    assert compute_weekly_change({}, "SC0") is None
    assert compute_weekly_change({"2026-12-08": {"RB0": 1.0}}, "SC0") is None


def _weekday_open(day):
    return day.weekday() < 5


def test_compute_window_change_exact_1d_3d_5d():
    history = {
        "2026-12-01": {"SC0": 1.0},   # 周二
        "2026-12-02": {"SC0": 2.0},   # 周三
        "2026-12-03": {"SC0": -1.0},  # 周四
        "2026-12-04": {"SC0": 4.0},   # 周五
        "2026-12-07": {"SC0": 3.0},   # 周一
        "2026-12-08": {"SC0": 5.0},   # 周二
    }
    assert compute_window_change(history, "SC0", 1, "2026-12-08", is_trading_day=_weekday_open) == pytest.approx(5.0)
    expected_3d = ((1.04 * 1.03 * 1.05) - 1) * 100
    assert compute_window_change(history, "SC0", 3, "2026-12-08", is_trading_day=_weekday_open) == pytest.approx(expected_3d, abs=1e-4)
    expected_5d = ((1.02 * 0.99 * 1.04 * 1.03 * 1.05) - 1) * 100
    assert compute_window_change(history, "SC0", 5, "2026-12-08", is_trading_day=_weekday_open) == pytest.approx(expected_5d, abs=1e-4)
    windows = compute_commodity_windows(history, "SC0", "2026-12-08", is_trading_day=_weekday_open)
    assert windows["1d"] == pytest.approx(5.0)
    assert windows["3d"] == pytest.approx(expected_3d, abs=1e-4)
    assert windows["5d"] == pytest.approx(expected_5d, abs=1e-4)
    assert windows["continuous_days"] == 5


def test_compute_commodity_windows_sparse_gap_returns_none():
    history = {
        "2026-12-01": {"SC0": 1.0},
        "2026-12-02": {"SC0": 2.0},
        "2026-12-04": {"SC0": 3.0},
        "2026-12-08": {"SC0": 4.0},
    }
    # 12-07 缺失，3d/5d 不允许跨缺口复合
    windows = compute_commodity_windows(history, "SC0", "2026-12-08", is_trading_day=_weekday_open)
    assert windows["1d"] == pytest.approx(4.0)
    assert windows["3d"] is None
    assert windows["5d"] is None
    assert windows["continuous_days"] == 1
    assert compute_window_change(history, "SC0", 3, "2026-12-08", is_trading_day=_weekday_open) is None


def test_compute_commodity_windows_skips_weekend():
    history = {
        "2026-12-04": {"SC0": 2.0},  # 周五
        "2026-12-07": {"SC0": 3.0},  # 周一
    }
    # 2 个交易日跨周末：12-05/12-06 非交易日不计入
    assert compute_window_change(history, "SC0", 2, "2026-12-07", is_trading_day=_weekday_open) == pytest.approx(
        ((1.02 * 1.03) - 1) * 100, abs=1e-4
    )
    # 周末锚点非交易日 -> None
    assert compute_window_change(history, "SC0", 1, "2026-12-05", is_trading_day=_weekday_open) is None
    windows = compute_commodity_windows(history, "SC0", "2026-12-07", is_trading_day=_weekday_open)
    assert windows["1d"] == pytest.approx(3.0)
    assert windows["3d"] is None
    assert windows["continuous_days"] == 2


# --------------------------------------------------------------------------- #
# 商品事件
# --------------------------------------------------------------------------- #
@pytest.fixture()
def commodity_vocab():
    commodity_name, keywords = next(iter(COMMODITY_BOARD_KEYWORDS.items()))
    entry = _entry("880777", f"{keywords[0]}行业", board_type="industry", aliases=(keywords[0],))
    return commodity_name, FakeVocab(entries=[entry])


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_build_commodity_events_threshold_and_mapping(tmp_path, monkeypatch, commodity_vocab):
    name, vocab = commodity_vocab
    monkeypatch.setattr(
        commodity,
        "fetch_commodity_quotes",
        lambda *args, **kwargs: [
            {"name": name, "code": "C0", "change_pct": 5.0, "order": 1},
            {"name": name, "code": "C1", "change_pct": 1.0, "order": 2},
        ],
    )
    path = tmp_path / "commodity_history.json"
    events, status = build_commodity_events(
        "2026-12-08", vocab, threshold_pct=3.0, history_path=path
    )
    assert status == "ok"
    assert len(events) == 1
    event = events[0]
    assert event["board_code"] == "880777"
    assert event["board_codes"] == ["880777"]
    assert event["root_code"] == "C"
    assert event["impact_level"] == 2
    assert event["event_bucket"] == "supply_shock"
    assert event["direction"] == "positive"
    assert event["confidence"] == 0.7
    assert event["window_days"] == 1
    assert event["change_pct"] == pytest.approx(5.0)
    assert event["evidence_ids"] == ["commodity:C0:2026-12-08"]
    assert event["propagation_path"].endswith("行业")
    assert event["source_channel"] == "commodity_rule"
    signals = to_commodity_signals(events)
    assert len(signals) == 1
    assert set(signals[0]) == {
        "root_code", "board_codes", "impact_level", "direction", "confidence",
        "window_days", "change_pct", "window_changes", "continuous_days",
        "coverage", "as_of", "board_code", "board_name", "event_type",
    }
    assert signals[0]["root_code"] == "C"
    assert signals[0]["board_codes"] == ["880777"]
    assert signals[0]["impact_level"] == 2
    assert signals[0]["as_of"] == "2026-12-08"
    assert signals[0]["window_changes"] == event["window_changes"]
    assert to_commodity_signals([]) == []
    # 历史按根品种落盘（同根多合约取最大绝对变动主合约；事件仅由主合约代表，不重复产事件）
    history = json.loads(path.read_text(encoding="utf-8"))
    assert history["2026-12-08"] == {"C": 5.0}


def test_build_commodity_events_compounds_history(tmp_path, monkeypatch, commodity_vocab):
    name, vocab = commodity_vocab
    path = tmp_path / "commodity_history.json"
    # 2026-12-04 周五、2026-12-07 周一、2026-12-08 周二：连续交易日
    path.write_text(json.dumps({
        "2026-12-04": {"C0": 2.0},
        "2026-12-07": {"C0": 2.0},
    }), encoding="utf-8")
    monkeypatch.setattr(
        commodity,
        "fetch_commodity_quotes",
        lambda *args, **kwargs: [
            {"name": name, "code": "C0", "change_pct": 3.0, "order": 1},
        ],
    )
    events, status = build_commodity_events(
        "2026-12-08", vocab, threshold_pct=3.0, history_path=path
    )
    assert status == "ok"
    expected = ((1.02 * 1.02 * 1.03) - 1) * 100
    assert events[0]["window_days"] == 3
    assert events[0]["change_pct"] == pytest.approx(expected, abs=1e-3)
    assert events[0]["continuous_days"] == 3
    assert events[0]["window_changes"]["1d"] == pytest.approx(3.0)
    assert events[0]["window_changes"]["3d"] == pytest.approx(expected, abs=1e-3)
    assert events[0]["window_changes"]["5d"] is None
    assert events[0]["coverage"] == pytest.approx(1.0)


def test_build_commodity_events_below_threshold_writes_history(tmp_path, monkeypatch, commodity_vocab):
    name, vocab = commodity_vocab
    path = tmp_path / "commodity_history.json"
    monkeypatch.setattr(
        commodity,
        "fetch_commodity_quotes",
        lambda *args, **kwargs: [
            {"name": name, "code": "C0", "change_pct": 1.0, "order": 1},
        ],
    )
    events, status = build_commodity_events(
        "2026-12-08", vocab, threshold_pct=3.0, history_path=path
    )
    assert events == [] and status == "empty"
    assert json.loads(path.read_text(encoding="utf-8"))["2026-12-08"] == {"C": 1.0}


def test_build_commodity_events_prunes_history(tmp_path, monkeypatch, commodity_vocab):
    name, vocab = commodity_vocab
    path = tmp_path / "commodity_history.json"
    from datetime import date as _date, timedelta as _timedelta
    base = _date(2026, 12, 8)
    path.write_text(json.dumps({
        (base - _timedelta(days=i)).isoformat(): {"C": 0.0} for i in range(1, 62)
    }), encoding="utf-8")
    monkeypatch.setattr(
        commodity,
        "fetch_commodity_quotes",
        lambda *args, **kwargs: [
            {"name": name, "code": "C0", "change_pct": 0.0, "order": 1},
        ],
    )
    build_commodity_events("2026-12-08", vocab, threshold_pct=3.0, history_path=path)
    history = json.loads(path.read_text(encoding="utf-8"))
    assert len(history) == 60
    assert "2026-12-08" in history


def test_build_commodity_events_fail_open(tmp_path, monkeypatch, commodity_vocab):
    _name, vocab = commodity_vocab

    def _boom(*args, **kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(commodity, "fetch_commodity_quotes", _boom)
    events, status = build_commodity_events(
        "2026-12-08", vocab, history_path=tmp_path / "h.json"
    )
    assert events == [] and status == "failed"


def test_build_commodity_events_disabled(tmp_path, commodity_vocab):
    _name, vocab = commodity_vocab
    events, status = build_commodity_events(
        "2026-12-08", vocab, enabled=False, history_path=tmp_path / "h.json"
    )
    assert events == [] and status == "disabled"
    assert not (tmp_path / "h.json").exists()


def test_build_commodity_events_degraded_on_low_coverage_keeps_history(
    tmp_path, monkeypatch, commodity_vocab
):
    name, vocab = commodity_vocab
    path = tmp_path / "commodity_history.json"
    original = {
        "2026-12-07": {"A0": 1.0, "B0": 1.0, "C0": 1.0, "D0": 1.0, "E0": 1.0},
    }
    path.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(
        commodity,
        "fetch_commodity_quotes",
        lambda *args, **kwargs: [
            {"name": name, "code": "A0", "change_pct": 5.0, "order": 1},
            {"name": name, "code": "B0", "change_pct": 5.0, "order": 2},
            {"name": name, "code": "C0", "change_pct": 5.0, "order": 3},
        ],
    )
    events, status = build_commodity_events(
        "2026-12-08", vocab, threshold_pct=3.0, history_path=path
    )
    assert events == [] and status == "degraded"
    assert json.loads(path.read_text(encoding="utf-8")) == original


def test_build_commodity_events_coverage_boundary_passes(
    tmp_path, monkeypatch, commodity_vocab
):
    name, vocab = commodity_vocab
    path = tmp_path / "commodity_history.json"
    path.write_text(json.dumps({
        "2026-12-07": {"A0": 1.0, "B0": 1.0, "C0": 1.0, "D0": 1.0, "E0": 1.0},
    }), encoding="utf-8")
    monkeypatch.setattr(
        commodity,
        "fetch_commodity_quotes",
        lambda *args, **kwargs: [
            {"name": name, "code": "A0", "change_pct": 1.0, "order": 1},
            {"name": name, "code": "B0", "change_pct": 1.0, "order": 2},
            {"name": name, "code": "C0", "change_pct": 1.0, "order": 3},
            {"name": name, "code": "D0", "change_pct": 1.0, "order": 4},
        ],
    )
    events, status = build_commodity_events(
        "2026-12-08", vocab, threshold_pct=3.0, history_path=path
    )
    # 4/5 == 0.8，非 below-threshold 门禁拒绝
    assert events == [] and status == "empty"
    history = json.loads(path.read_text(encoding="utf-8"))
    assert history["2026-12-08"] == {
        "A": 1.0, "B": 1.0, "C": 1.0, "D": 1.0,
    }


def test_build_commodity_events_sparse_history_no_cross_gap_event(
    tmp_path, monkeypatch, commodity_vocab
):
    name, vocab = commodity_vocab
    path = tmp_path / "commodity_history.json"
    path.write_text(json.dumps({
        "2026-12-01": {"C0": 10.0},
        "2026-12-02": {"C0": 10.0},
        "2026-12-04": {"C0": 10.0},
    }), encoding="utf-8")
    monkeypatch.setattr(
        commodity,
        "fetch_commodity_quotes",
        lambda *args, **kwargs: [
            {"name": name, "code": "C0", "change_pct": 0.5, "order": 1},
        ],
    )
    events, status = build_commodity_events(
        "2026-12-08", vocab, threshold_pct=3.0, history_path=path
    )
    # 缺 12-07，仅 1d 有效且 0.5% 未达阈值；不得用跨缺口累计触发
    assert status == "empty"
    assert events == []


def test_parse_futures_payload_exposes_null_and_empty_diagnostics():
    diag: dict = {}
    payload = {
        "data": {
            "futures_list": [
                {"name": "原油", "code": "SC0", "rise_and_fall": None},
                {"name": "螺纹钢", "code": "RB0", "rise_and_fall": "--"},
            ]
        }
    }
    assert parse_futures_payload(payload, detail_sink=diag) == []
    assert diag["raw_rows"] == 2
    assert diag["valid_rows"] == 0
    assert diag["null_count"] == 2
    assert diag["reason"] == "payload_null"

    empty_diag: dict = {}
    assert parse_futures_payload(
        {"data": {"futures_list": []}}, detail_sink=empty_diag
    ) == []
    assert empty_diag["raw_rows"] == 0
    assert empty_diag["reason"] == "payload_empty"


def test_build_commodity_events_all_null_retries_then_recovers_ok(
    tmp_path, monkeypatch, commodity_vocab, caplog
):
    name, vocab = commodity_vocab
    path = tmp_path / "commodity_history.json"
    null_payload = {
        "status_code": 0,
        "data": {
            "futures_list": [
                {"name": name, "code": "C0", "rise_and_fall": None, "order": 1},
                {"name": name, "code": "C1", "rise_and_fall": "--", "order": 2},
            ]
        },
    }
    ok_payload = {
        "status_code": 0,
        "data": {
            "futures_list": [
                {"name": name, "code": "C0", "rise_and_fall": 5.0, "order": 1},
            ]
        },
    }
    responses = iter([null_payload, ok_payload])
    calls: list[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return _FakeResponse(next(responses))

    monkeypatch.setattr(commodity.requests, "get", fake_get)
    detail: dict = {}
    events, status = build_commodity_events(
        "2026-12-08",
        vocab,
        threshold_pct=3.0,
        history_path=path,
        detail_sink=detail,
    )
    assert len(calls) == 2
    assert "全为空" in caplog.text
    assert status == "ok" and len(events) == 1
    assert detail["raw_rows"] == 1
    assert detail["valid_rows"] == 1
    assert detail["null_count"] == 0
    assert detail["reason"] is None


def test_build_commodity_events_all_null_twice_degrades_payload_null(
    tmp_path, monkeypatch, commodity_vocab, caplog
):
    name, vocab = commodity_vocab
    path = tmp_path / "commodity_history.json"
    null_payload = {
        "status_code": 0,
        "data": {
            "futures_list": [
                {"name": name, "code": "C0", "rise_and_fall": None, "order": 1},
                {"name": name, "code": "C1", "rise_and_fall": None, "order": 2},
            ]
        },
    }
    calls: list[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return _FakeResponse(null_payload)

    monkeypatch.setattr(commodity.requests, "get", fake_get)
    detail: dict = {}
    events, status = build_commodity_events(
        "2026-12-08",
        vocab,
        threshold_pct=3.0,
        history_path=path,
        detail_sink=detail,
    )
    assert len(calls) == 2
    assert events == [] and status == "degraded"
    assert detail["raw_rows"] == 2
    assert detail["valid_rows"] == 0
    assert detail["null_count"] == 2
    assert detail["reason"] == "payload_null"
    assert "全为空" in caplog.text
    assert not path.exists()


def test_build_commodity_events_network_error_failed_detail_reason(
    tmp_path, monkeypatch, commodity_vocab
):
    _name, vocab = commodity_vocab
    path = tmp_path / "commodity_history.json"

    def _boom(*args, **kwargs):
        raise ConnectionError("network down")

    monkeypatch.setattr(commodity.requests, "get", _boom)
    detail: dict = {}
    events, status = build_commodity_events(
        "2026-12-08",
        vocab,
        threshold_pct=3.0,
        history_path=path,
        detail_sink=detail,
    )
    assert events == [] and status == "failed"
    assert detail["reason"] == "request_error"
    assert detail["raw_rows"] == 0 and detail["valid_rows"] == 0
    assert not path.exists()


def test_build_commodity_events_rollover_root_coverage_passes_and_gap(
    tmp_path, monkeypatch, commodity_vocab
):
    name, vocab = commodity_vocab
    path = tmp_path / "commodity_history.json"
    path.write_text(json.dumps({
        "2026-12-11": {"RB2410": 1.0, "CU2410": 1.0},
    }), encoding="utf-8")
    monkeypatch.setattr(
        commodity,
        "fetch_commodity_quotes",
        lambda *args, **kwargs: [
            {"name": name, "code": "rb2501", "change_pct": 0.5, "order": 1},
            {"name": name, "code": "cu2501", "change_pct": 0.5, "order": 2},
        ],
    )
    monkeypatch.setattr(
        commodity, "_history_gap_checker", lambda: _weekday_open
    )
    detail: dict = {}
    events, status = build_commodity_events(
        "2026-12-18",
        vocab,
        threshold_pct=3.0,
        history_path=path,
        detail_sink=detail,
    )
    assert events == [] and status == "empty"
    assert detail["exact_coverage"] == pytest.approx(0.0)
    assert detail["root_coverage"] == pytest.approx(1.0)
    # 12-11 周五 → 12-18 周五，中间缺失 12-14~12-17 共 4 个交易日
    assert detail["history_gap_days"] == 4
    history = json.loads(path.read_text(encoding="utf-8"))
    assert history["2026-12-18"] == {"RB": 0.5, "CU": 0.5}


def test_build_commodity_events_history_gap_falls_back_to_natural_days(
    monkeypatch,
):
    monkeypatch.setattr(commodity, "_history_gap_checker", lambda: None)
    assert commodity._history_gap_days(
        date(2026, 12, 11), date(2026, 12, 18)
    ) == 6
