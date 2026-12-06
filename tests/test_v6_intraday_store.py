# -*- coding: utf-8 -*-
"""GOT v6 13:30 截断 Parquet 存储单测。

覆盖：
- 13:30 截断不变量：13:35 之后任意篡改不影响截断输出
- 按日复权（OHLC 缩放，volume/amount 保持原始）
- 月度 Parquet 分区原子写入与回读
- ``load_1330`` 代码/日期过滤 + 截断
- 13:35–13:45 VWAP 窗口
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd
import pytest

from src.got.v6.store import (
    CUTOFF,
    ENTRY_END,
    ENTRY_START,
    adjust_bars,
    load_1330,
    read_month_partition,
    truncate_1330,
    vwap_window,
    write_month_partitions,
)


def _session_rows(trade_date: str = "2026-01-05", code: str = "000001"):
    """构造一个交易日的 5m bar：09:30–11:30 + 13:00–15:00。"""
    day = datetime.strptime(trade_date, "%Y-%m-%d")
    rows = []
    for start in (
        day.replace(hour=9, minute=30),
        day.replace(hour=13, minute=0),
    ):
        end = start.replace(hour=11, minute=30) if start.hour == 9 else start.replace(hour=15, minute=0)
        stamp = start
        while stamp <= end:
            offset = (stamp - day).total_seconds() / 60.0
            rows.append(
                {
                    "code": code,
                    "datetime": stamp,
                    "open": 10.0 + offset / 1000.0,
                    "high": 10.1 + offset / 1000.0,
                    "low": 9.9 + offset / 1000.0,
                    "close": 10.0 + offset / 1000.0,
                    "vol": 100.0 + offset,
                    "amount": (100.0 + offset) * (10.0 + offset / 1000.0),
                }
            )
            stamp += timedelta(minutes=5)
    return rows


def _frame(rows, factors=None):
    frame = adjust_bars(rows, factors or {})
    frame.insert(0, "code", [row["code"] for row in rows])
    return frame


def test_truncate_1330_tamper_invariant():
    frame = _frame(_session_rows())
    baseline = truncate_1330(frame)

    assert not baseline.empty
    times = baseline["datetime"].dt.time
    assert CUTOFF in set(times)
    assert (times > CUTOFF).sum() == 0

    tampered = frame.copy()
    late_mask = pd.to_datetime(tampered["datetime"]).dt.time > CUTOFF
    assert late_mask.any()
    for column in ("open", "high", "low", "close"):
        tampered.loc[late_mask, column] = tampered.loc[late_mask, column] * 1000.0 + 7.0
    tampered.loc[late_mask, "volume"] = 10**9
    tampered.loc[late_mask, "amount"] = 10**12

    after = truncate_1330(tampered)
    pd.testing.assert_frame_equal(baseline, after)
    numeric = ["open", "high", "low", "close", "volume", "amount"]
    delta = (baseline[numeric] - after[numeric]).abs().to_numpy().max()
    assert float(delta) == 0.0


def test_adjust_bars_applies_daily_factor_and_keeps_amount():
    rows = [
        {
            "code": "000001",
            "datetime": "2026-01-05 10:00:00",
            "open": 9.5,
            "high": 10.5,
            "low": 9.0,
            "close": 10.0,
            "vol": 1234.0,
            "amount": 12345.0,
        }
    ]
    frame = adjust_bars(rows, {"2026-01-05": 0.8})

    assert list(frame.columns) == [
        "trade_date",
        "datetime",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
    ]
    row = frame.iloc[0]
    assert row["trade_date"] == "2026-01-05"
    assert row["close"] == pytest.approx(8.0)
    assert row["open"] == pytest.approx(7.6)
    assert row["high"] == pytest.approx(8.4)
    assert row["low"] == pytest.approx(7.2)
    assert row["volume"] == pytest.approx(1234.0)
    assert row["amount"] == pytest.approx(12345.0)


def test_parquet_monthly_roundtrip(tmp_path):
    pytest.importorskip("pyarrow")

    jan = _frame(_session_rows("2026-01-05"))
    feb = _frame(_session_rows("2026-02-02"))
    combined = pd.concat([jan, feb], ignore_index=True)

    paths = write_month_partitions(combined, tmp_path)
    assert len(paths) == 2
    assert sorted(p.name for p in paths) == ["2026-01.parquet", "2026-02.parquet"]
    assert all(p.exists() for p in paths)

    restored = pd.concat(
        [read_month_partition("2026-01", tmp_path), read_month_partition("2026-02", tmp_path)],
        ignore_index=True,
    )
    restored = restored.sort_values(["code", "datetime"]).reset_index(drop=True)
    expected = combined.sort_values(["code", "datetime"]).reset_index(drop=True)
    pd.testing.assert_frame_equal(restored, expected)


def test_load_1330_filters_code_and_date_then_truncates(tmp_path):
    pytest.importorskip("pyarrow")

    other_code = _session_rows("2026-01-05", code="000002")
    other_day = _session_rows("2026-01-06", code="000001")
    combined = pd.concat(
        [_frame(_session_rows()), _frame(other_code), _frame(other_day)],
        ignore_index=True,
    )
    write_month_partitions(combined, tmp_path)

    loaded = load_1330("000001", "2026-01-05", tmp_path)
    assert not loaded.empty
    assert set(loaded["code"].astype(str)) == {"000001"}
    assert set(loaded["trade_date"].astype(str)) == {"2026-01-05"}
    times = pd.to_datetime(loaded["datetime"]).dt.time
    assert max(times) == CUTOFF
    assert (times > CUTOFF).sum() == 0


def test_vwap_window_uses_amount_over_volume():
    frame = pd.DataFrame(
        {
            "datetime": pd.to_datetime(
                ["2026-01-05 13:35:00", "2026-01-05 13:45:00", "2026-01-05 13:50:00"]
            ),
            "volume": [10.0, 30.0, 999.0],
            "amount": [100.0, 300.0, 999999.0],
        }
    )
    assert vwap_window(frame) == pytest.approx(400.0 / 40.0)
    assert vwap_window(frame, start=ENTRY_START, end=ENTRY_END) == pytest.approx(10.0)

    zero_volume = frame.copy()
    zero_volume["volume"] = 0.0
    assert vwap_window(zero_volume) is None

    outside = frame[pd.to_datetime(frame["datetime"]).dt.time > ENTRY_END]
    assert not outside.empty
    assert vwap_window(outside) is None
