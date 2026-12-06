# -*- coding: utf-8 -*-
"""``src.got.v6.xdxr`` 的离线单测（纯 stdlib，无网络/无外部文件）。"""

from __future__ import annotations

import math

import pytest

from src.got.v6.xdxr import (
    ShareEvent,
    build_pit_float_shares,
    days_since_list,
    list_date_from_finance,
    parse_share_events,
    tdx_market_of,
    turnover_rate,
)


def _row(category=5, year=2020, month=1, day=1, float_wan=1000, total_wan=2000):
    return {
        "category": category,
        "year": year,
        "month": month,
        "day": day,
        "panhouliutong": float_wan,
        "houzongguben": total_wan,
    }


def test_unit_conversion_wan_shares_to_shares():
    events = parse_share_events([_row(float_wan=1000, total_wan=2000)])

    assert len(events) == 1
    assert events[0].raw_float_shares == 10_000_000.0
    assert events[0].raw_total_shares == 20_000_000.0
    assert events[0].date == "2020-01-01"


def test_category_share_rows_and_ignored_rows():
    rows = [
        _row(category=1, year=2020, month=1, day=1, float_wan=500),
        _row(category=15, year=2020, month=1, day=2, float_wan=5),
        _row(category=2, year=2020, month=2, day=1, float_wan=2000),
        _row(category=3, year=2020, month=3, day=1, float_wan=2500),
        _row(category=5, year=2020, month=4, day=1, float_wan=3000),
        _row(category=9, year=2020, month=5, day=1, float_wan=3500),
    ]

    events = parse_share_events(rows)

    # 1（除权除息）与 15（哨兵）忽略；2/3/5/9 都携带除权后流通股本
    assert [e.date for e in events] == [
        "2020-02-01",
        "2020-03-01",
        "2020-04-01",
        "2020-05-01",
    ]
    assert [e.raw_float_shares for e in events] == [
        20_000_000.0,
        25_000_000.0,
        30_000_000.0,
        35_000_000.0,
    ]


def test_later_cat9_event_overrides_earlier_cat5():
    # 000520 口径：cat5 之后紧跟 cat9（2014-07-30），cat9 携带真实流通股本
    rows = [
        _row(category=5, year=2014, month=6, day=30,
             float_wan=500_000, total_wan=600_000),
        _row(category=9, year=2014, month=7, day=30,
             float_wan=100371.6953125, total_wan=0),
    ]

    events = parse_share_events(rows)

    assert [e.date for e in events] == ["2014-06-30", "2014-07-30"]
    assert events[-1].raw_float_shares == pytest.approx(1_003_716_953.125)

    pit = build_pit_float_shares(events, ["2014-06-30", "2014-07-30"])
    assert pit["2014-06-30"] == 5_000_000_000.0
    assert pit["2014-07-30"] == pytest.approx(1_003_716_953.125)


def test_events_sorted_and_same_date_keeps_last():
    rows = [
        _row(year=2020, month=6, day=1, float_wan=3000),
        _row(year=2019, month=1, day=1, float_wan=1000),
        _row(year=2020, month=6, day=1, float_wan=4000),
    ]

    events = parse_share_events(rows)

    assert [e.date for e in events] == ["2019-01-01", "2020-06-01"]
    assert events[-1].raw_float_shares == 40_000_000.0


def test_invalid_dates_and_non_mapping_rows_skipped():
    rows = [
        {"category": 5, "year": 2020, "month": 13, "day": 1,
         "panhouliutong": 1000, "houzongguben": 1000},
        "not-a-row",
        _row(year=2021, month=2, day=3, float_wan=500),
    ]

    events = parse_share_events(rows)

    assert [e.date for e in events] == ["2021-02-03"]


def test_build_pit_includes_boundary_and_forward_fills():
    events = parse_share_events([
        _row(year=2020, month=1, day=10, float_wan=1000),
        _row(year=2020, month=2, day=10, float_wan=2000),
    ])

    pit = build_pit_float_shares(
        events, ["2020-01-01", "2020-01-10", "2020-01-20", "2020-02-10"]
    )

    assert pit["2020-01-01"] is None  # 首个事件之前
    assert pit["2020-01-10"] == 10_000_000.0  # 边界日包含
    assert pit["2020-01-20"] == 10_000_000.0  # 向前填充
    assert pit["2020-02-10"] == 20_000_000.0


def test_build_pit_unsorted_events_still_forward_fill():
    events = [
        ShareEvent("2020-03-01", 30_000_000.0, 0.0),
        ShareEvent("2020-01-01", 10_000_000.0, 0.0),
    ]

    pit = build_pit_float_shares(events, ["2020-02-01", "2020-04-01"])

    assert pit["2020-02-01"] == 10_000_000.0
    assert pit["2020-04-01"] == 30_000_000.0


def test_zero_and_none_float_shares_are_dropped():
    rows = [
        _row(year=2020, month=1, day=1, float_wan=0),
        _row(year=2020, month=2, day=1, float_wan=None),
        _row(year=2020, month=3, day=1, float_wan=-5),
        _row(year=2020, month=4, day=1, float_wan=float("nan")),
        _row(year=2020, month=5, day=1, float_wan=float("inf")),
    ]

    assert parse_share_events(rows) == []


def test_turnover_none_for_missing_or_nonpositive_shares():
    assert turnover_rate(1_000_000.0, None) is None
    assert turnover_rate(1_000_000.0, 0.0) is None
    assert turnover_rate(1_000_000.0, -1.0) is None
    assert turnover_rate(1_000_000.0, float("nan")) is None


def test_turnover_ratio_not_clamped():
    assert turnover_rate(1_000_000.0, 10_000_000.0) == pytest.approx(0.1)
    # 不截断：极端值原样返回
    assert turnover_rate(50_000_000.0, 10_000_000.0) == pytest.approx(5.0)


def test_list_date_from_finance_ipo_date():
    assert list_date_from_finance({"ipo_date": 19991110}) == "1999-11-10"
    assert list_date_from_finance({"ipo_date": 20100101}) == "2010-01-01"


def test_list_date_from_finance_invalid():
    assert list_date_from_finance({"ipo_date": 0}) is None
    assert list_date_from_finance({"ipo_date": None}) is None
    assert list_date_from_finance({}) is None
    assert list_date_from_finance({"ipo_date": 19991340}) is None
    assert list_date_from_finance({"ipo_date": "bad"}) is None


def test_days_since_list_calendar_days():
    assert days_since_list("1999-11-10", "1999-11-20") == 10
    assert days_since_list("2020-02-28", "2020-03-01") == 2  # 闰年自然日
    assert days_since_list(None, "2020-01-01") is None
    assert days_since_list("2020-01-01", None) is None
    assert days_since_list("bad", "2020-01-01") is None


def test_tdx_market_mapping():
    assert tdx_market_of("600000") == 1
    assert tdx_market_of("688981") == 1
    assert tdx_market_of("900901") == 1
    assert tdx_market_of("601318.SH") == 1
    assert tdx_market_of("000001") == 0
    assert tdx_market_of("300750") == 0
    assert tdx_market_of("430047") == 0
    assert tdx_market_of("002594.SZ") == 0
    assert tdx_market_of("") == 0
