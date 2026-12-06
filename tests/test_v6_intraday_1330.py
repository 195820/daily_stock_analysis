# -*- coding: utf-8 -*-
"""GOT v6 分钟线批量构建器单测（离线，零网络）。

覆盖：
- ``_symbol_rows`` 按日复权、vol/amount 保持原始、起止日期过滤
- ``compact_parts`` 多月合并、``freq`` 列、行数与月度切分
"""
from __future__ import annotations

import pandas as pd
import pytest

from scripts.build_v6_intraday_1330_store import _symbol_rows, compact_parts


def test_symbol_rows_adjusts_ohlc_and_filters_dates():
    raw_rows = [
        # 过滤窗口之前
        ["2024-10-31", 10.0, 11.0, 9.0, 10.5, 100.0, 1050.0],
        # 窗口内，因子 0.5
        ["2024-11-01", 10.0, 11.0, 9.0, 10.5, 200.0, 2100.0],
        # 窗口内，整数日期 + 因子 2.0
        [20241104, 20.0, 21.0, 19.0, 20.5, 300.0, 6150.0],
        # 过滤窗口之后
        ["2024-11-10", 30.0, 31.0, 29.0, 30.5, 400.0, 12200.0],
    ]
    factors = {"2024-11-01": 0.5, 20241104: 2.0}

    frame = _symbol_rows(raw_rows, factors, "2024-11-01", "2024-11-04")

    assert list(frame["trade_date"]) == ["2024-11-01", "2024-11-04"]
    assert len(frame) == 2

    first = frame.iloc[0]
    assert first["open"] == pytest.approx(5.0)
    assert first["high"] == pytest.approx(5.5)
    assert first["low"] == pytest.approx(4.5)
    assert first["close"] == pytest.approx(5.25)
    # 量/额不做复权
    assert first["volume"] == pytest.approx(200.0)
    assert first["amount"] == pytest.approx(2100.0)

    second = frame.iloc[1]
    assert second["open"] == pytest.approx(40.0)
    assert second["high"] == pytest.approx(42.0)
    assert second["low"] == pytest.approx(38.0)
    assert second["close"] == pytest.approx(41.0)
    assert second["volume"] == pytest.approx(300.0)
    assert second["amount"] == pytest.approx(6150.0)


def test_symbol_rows_keeps_intraday_timestamps():
    rows = [
        {
            "datetime": "2024-11-01 09:35:00",
            "open": 10.0,
            "high": 10.1,
            "low": 9.9,
            "close": 10.0,
            "vol": 100.0,
            "amount": 1000.0,
        },
        {
            "datetime": "2024-11-01 09:40:00",
            "open": 10.0,
            "high": 10.2,
            "low": 9.8,
            "close": 10.1,
            "vol": 120.0,
            "amount": 1212.0,
        },
    ]

    frame = _symbol_rows(rows, {}, "2024-11-01", "2024-11-01")

    assert len(frame) == 2
    assert list(frame["trade_date"]) == ["2024-11-01", "2024-11-01"]
    assert [stamp.strftime("%H:%M") for stamp in frame["datetime"]] == [
        "09:35",
        "09:40",
    ]


def _write_part(parts_dir, name, rows):
    columns = [
        "code",
        "trade_date",
        "datetime",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
    ]
    frame = pd.DataFrame(rows, columns=columns)
    frame["datetime"] = pd.to_datetime(frame["datetime"])
    frame.to_parquet(parts_dir / f"{name}.parquet", index=False)


def test_compact_parts_splits_months_and_adds_freq(tmp_path):
    pytest.importorskip("pyarrow")

    parts_dir = tmp_path / "parts"
    out_dir = tmp_path / "out"
    parts_dir.mkdir()

    _write_part(
        parts_dir,
        "000001",
        [
            ("000001", "2024-11-01", "2024-11-01 09:35:00", 10, 11, 9, 10.5, 100, 1050),
            ("000001", "2024-11-04", "2024-11-04 09:35:00", 10, 11, 9, 10.5, 110, 1155),
            ("000001", "2024-12-02", "2024-12-02 09:35:00", 12, 13, 11, 12.5, 120, 1500),
        ],
    )
    _write_part(
        parts_dir,
        "600000",
        [
            ("600000", "2024-11-05", "2024-11-05 10:00:00", 20, 21, 19, 20.5, 200, 4100),
            ("600000", "2024-12-03", "2024-12-03 10:00:00", 22, 23, 21, 22.5, 220, 4950),
        ],
    )

    paths = compact_parts(parts_dir, out_dir, "5m")

    assert [path.name for path in paths] == ["2024-11.parquet", "2024-12.parquet"]
    assert sorted(p.name for p in out_dir.glob("*.parquet")) == [
        "2024-11.parquet",
        "2024-12.parquet",
    ]
    # 原子替换后不留临时文件
    assert not list(out_dir.glob(".*.tmp"))

    november = pd.read_parquet(out_dir / "2024-11.parquet")
    december = pd.read_parquet(out_dir / "2024-12.parquet")

    assert len(november) == 3
    assert len(december) == 2
    assert set(november["code"]) == {"000001", "600000"}
    assert set(november["trade_date"]) == {
        "2024-11-01",
        "2024-11-04",
        "2024-11-05",
    }
    assert set(december["trade_date"]) == {"2024-12-02", "2024-12-03"}
    assert set(november["freq"]) == {"5m"}
    assert set(december["freq"]) == {"5m"}
