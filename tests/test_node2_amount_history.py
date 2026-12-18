# -*- coding: utf-8 -*-
"""Node 2 13:30 同刻成交额历史构建单测（小型临时 parquet，零网络）。"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

pytest.importorskip("pyarrow")

from src.got.node2.amount_history import (
    aggregate_1330_amounts_from_30m,
    aggregate_snapshot_morning_amounts,
    build_1330_amount_history,
)


def _write_parquet(path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path, index=False)


def test_aggregate_30m_filters_afternoon_and_as_of(tmp_path) -> None:
    store = tmp_path / "store"
    _write_parquet(
        store / "2026-12.parquet",
        [
            {
                "trade_date": "2026-12-10",
                "code": "000001",
                "datetime": "2026-12-10 10:00:00",
                "amount": 100.0,
            },
            {
                "trade_date": "2026-12-10",
                "code": "000002",
                "datetime": "2026-12-10 13:30:00",
                "amount": 200.0,
            },
            {
                "trade_date": "2026-12-10",
                "code": "000001",
                "datetime": "2026-12-10 14:00:00",
                "amount": 999.0,
            },
            {
                "trade_date": "2026-12-11",
                "code": "000001",
                "datetime": "2026-12-11 11:30:00",
                "amount": 300.0,
            },
            {
                "trade_date": "2026-12-11",
                "code": "000001",
                "datetime": "2026-12-11 15:00:00",
                "amount": 888.0,
            },
        ],
    )
    # 超出 lookback 窗口的月份文件不得被读取。
    _write_parquet(
        store / "2025-01.parquet",
        [
            {
                "trade_date": "2025-01-02",
                "code": "000001",
                "datetime": "2025-01-02 10:00:00",
                "amount": 1000.0,
            }
        ],
    )

    amounts = aggregate_1330_amounts_from_30m(store, "2026-12-11")
    assert amounts == {"2026-12-10": 300.0, "2026-12-11": 300.0}

    only_10 = aggregate_1330_amounts_from_30m(store, "2026-12-10")
    assert only_10 == {"2026-12-10": 300.0}


def test_aggregate_snapshot_morning_amounts_fallback_and_as_of(tmp_path) -> None:
    snapshots = tmp_path / "snapshots"
    _write_parquet(
        snapshots / "2026-12-10.parquet",
        [
            {
                "trade_date": "2026-12-10",
                "code": "000001",
                "morning_amount": 100.0,
                "amount": 999.0,
            },
            {
                "trade_date": "2026-12-10",
                "code": "000002",
                "morning_amount": 200.0,
                "amount": 999.0,
            },
        ],
    )
    _write_parquet(
        snapshots / "2026-12-11.parquet",
        [
            {"trade_date": "2026-12-11", "code": "000001", "amount": 250.0},
            {
                "trade_date": "2026-12-11",
                "code": "000002",
                "morning_amount": None,
                "amount": 50.0,
            },
        ],
    )
    _write_parquet(
        snapshots / "2026-12-12.parquet",
        [
            {
                "trade_date": "2026-12-12",
                "code": "000001",
                "morning_amount": 777.0,
                "amount": 777.0,
            }
        ],
    )

    amounts = aggregate_snapshot_morning_amounts(snapshots, "2026-12-11")
    assert amounts == {"2026-12-10": 300.0, "2026-12-11": 300.0}


def test_build_1330_amount_history_snapshot_wins_and_tail(tmp_path) -> None:
    store = tmp_path / "store"
    snapshots = tmp_path / "snapshots"
    _write_parquet(
        store / "2026-12.parquet",
        [
            {
                "trade_date": "2026-12-10",
                "code": "000001",
                "datetime": "2026-12-10 13:30:00",
                "amount": 100.0,
            },
            {
                "trade_date": "2026-12-11",
                "code": "000001",
                "datetime": "2026-12-11 13:30:00",
                "amount": 200.0,
            },
        ],
    )
    _write_parquet(
        snapshots / "2026-12-11.parquet",
        [
            {
                "trade_date": "2026-12-11",
                "code": "000001",
                "morning_amount": 500.0,
                "amount": 500.0,
            }
        ],
    )
    _write_parquet(
        snapshots / "2026-12-12.parquet",
        [
            {
                "trade_date": "2026-12-12",
                "code": "000001",
                "morning_amount": 600.0,
                "amount": 600.0,
            }
        ],
    )

    full_amounts, full_meta = build_1330_amount_history(
        "2026-12-12",
        store_dir=store,
        snapshot_dir=snapshots,
        max_days=60,
    )
    assert full_amounts == {
        "2026-12-10": 100.0,
        "2026-12-11": 500.0,
        "2026-12-12": 600.0,
    }
    assert full_meta["basis"] == "intraday_1330_same_time"
    assert full_meta["dates"] == ["2026-12-10", "2026-12-11", "2026-12-12"]
    assert full_meta["warnings"] == []
    assert full_meta["store_dir"] == str(store)
    assert full_meta["snapshot_dir"] == str(snapshots)
    assert "intraday_30m" in full_meta["sources"]
    assert "intraday_1330_snapshots" in full_meta["sources"]

    tail_amounts, tail_meta = build_1330_amount_history(
        "2026-12-12",
        store_dir=store,
        snapshot_dir=snapshots,
        max_days=2,
    )
    assert tail_amounts == {"2026-12-11": 500.0, "2026-12-12": 600.0}
    assert tail_meta["dates"] == ["2026-12-11", "2026-12-12"]


def test_amount_history_fail_open_on_missing_or_broken_sources(tmp_path) -> None:
    missing = tmp_path / "missing"
    amounts, meta = build_1330_amount_history(
        "2026-12-17",
        store_dir=missing / "store",
        snapshot_dir=missing / "snapshots",
    )
    assert amounts == {}
    assert meta["basis"] == "intraday_1330_same_time"
    assert meta["dates"] == []
    assert meta["warnings"]
    assert aggregate_1330_amounts_from_30m(missing / "store", "2026-12-17") == {}
    assert (
        aggregate_snapshot_morning_amounts(missing / "snapshots", "2026-12-17")
        == {}
    )

    store = tmp_path / "store_broken"
    store.mkdir()
    (store / "2026-12.parquet").write_bytes(b"not a parquet file")
    broken_amounts, broken_meta = build_1330_amount_history(
        "2026-12-17",
        store_dir=store,
        snapshot_dir=missing / "snapshots",
    )
    assert broken_amounts == {}
    assert broken_meta["warnings"]


def test_build_1330_amount_history_bootstrap_only_fallback_and_tail(tmp_path) -> None:
    missing = tmp_path / "missing"
    panel = tmp_path / "v7_panel.parquet"
    start = date(2026, 9, 1)
    rows = []
    for offset in range(70):
        day = (start + timedelta(days=offset)).isoformat()
        rows.append({"trade_date": day, "code": "000001", "morning_amount": 100.0})
        rows.append({"trade_date": day, "code": "000002", "morning_amount": 200.0})
    # Future rows > as_of must be ignored.
    rows.append(
        {
            "trade_date": (start + timedelta(days=70)).isoformat(),
            "code": "000001",
            "morning_amount": 999999.0,
        }
    )
    _write_parquet(panel, rows)
    as_of = (start + timedelta(days=69)).isoformat()

    amounts, meta = build_1330_amount_history(
        as_of,
        store_dir=missing / "store",
        snapshot_dir=missing / "snapshots",
        bootstrap_panel=panel,
        max_days=60,
    )
    assert len(amounts) == 60
    assert min(amounts) == (start + timedelta(days=10)).isoformat()
    assert max(amounts) == as_of
    assert amounts[as_of] == 300.0
    assert meta["sources"]["bootstrap_v7_panel"] == 70
    assert meta["bootstrap_panel"] == str(panel)
    assert any("30m store dir missing" in warning for warning in meta["warnings"])

    # Fallback to `amount` when `morning_amount` is absent.
    amount_only = tmp_path / "amount_only_panel.parquet"
    _write_parquet(
        amount_only,
        [
            {"trade_date": "2026-12-10", "code": "000001", "amount": 123.0},
            {"trade_date": "2026-12-10", "code": "000002", "amount": 456.0},
        ],
    )
    amounts_amount, meta_amount = build_1330_amount_history(
        "2026-12-10",
        store_dir=missing / "store",
        snapshot_dir=missing / "snapshots",
        bootstrap_panel=amount_only,
    )
    assert amounts_amount == {"2026-12-10": 579.0}
    assert meta_amount["sources"]["bootstrap_v7_panel"] == 1


def test_build_1330_amount_history_priority_snapshot_30m_bootstrap(tmp_path) -> None:
    store = tmp_path / "store"
    snapshots = tmp_path / "snapshots"
    panel = tmp_path / "v7_panel.parquet"
    _write_parquet(
        store / "2026-12.parquet",
        [
            {
                "trade_date": "2026-12-10",
                "code": "000001",
                "datetime": "2026-12-10 13:30:00",
                "amount": 20.0,
            },
            {
                "trade_date": "2026-12-11",
                "code": "000001",
                "datetime": "2026-12-11 13:30:00",
                "amount": 25.0,
            },
        ],
    )
    _write_parquet(
        snapshots / "2026-12-10.parquet",
        [
            {
                "trade_date": "2026-12-10",
                "code": "000001",
                "morning_amount": 30.0,
                "amount": 30.0,
            }
        ],
    )
    _write_parquet(
        panel,
        [
            {"trade_date": "2026-12-10", "code": "000001", "morning_amount": 10.0},
            {"trade_date": "2026-12-11", "code": "000001", "morning_amount": 11.0},
            {"trade_date": "2026-12-12", "code": "000001", "morning_amount": 12.0},
        ],
    )

    amounts, meta = build_1330_amount_history(
        "2026-12-12",
        store_dir=store,
        snapshot_dir=snapshots,
        bootstrap_panel=panel,
    )
    assert amounts == {
        "2026-12-10": 30.0,
        "2026-12-11": 25.0,
        "2026-12-12": 12.0,
    }
    assert meta["sources"] == {
        "intraday_30m": 2,
        "intraday_1330_snapshots": 1,
        "bootstrap_v7_panel": 3,
    }


def test_build_1330_amount_history_overlap_coverage_metadata(tmp_path) -> None:
    store = tmp_path / "store"
    snapshots = tmp_path / "snapshots"
    _write_parquet(
        store / "2026-12.parquet",
        [
            {
                "trade_date": "2026-12-10",
                "code": "000001",
                "datetime": "2026-12-10 13:30:00",
                "amount": 12000.0,
            },
            {
                "trade_date": "2026-12-10",
                "code": "000002",
                "datetime": "2026-12-10 11:30:00",
                "amount": 671.0,
            },
        ],
    )
    _write_parquet(
        snapshots / "2026-12-10.parquet",
        [
            {
                "trade_date": "2026-12-10",
                "code": "000001",
                "morning_amount": 12948.0,
                "amount": 12948.0,
            }
        ],
    )

    amounts, meta = build_1330_amount_history(
        "2026-12-10",
        store_dir=store,
        snapshot_dir=snapshots,
    )
    assert amounts == {"2026-12-10": 12948.0}
    assert meta["overlap_dates"] == ["2026-12-10"]
    latest = meta["overlap_latest"]
    assert latest["date"] == "2026-12-10"
    assert latest["amount_30m"] == pytest.approx(12671.0)
    assert latest["amount_snapshot"] == pytest.approx(12948.0)
    assert latest["snapshot_to_30m_ratio"] == pytest.approx(12948.0 / 12671.0)
    coverage_note = meta["coverage_note"]
    assert coverage_note
    assert "coverage" in coverage_note.lower()
    assert "not market volume change" in coverage_note.lower()
