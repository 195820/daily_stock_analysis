# -*- coding: utf-8 -*-
"""30m 存储增量工具（scripts/update_intraday_30m_store.py）离线回归。

覆盖：因子公式（无事件/分红/事件早于首根）、11-10 锚定链、回填合并去重与
11-09 保留、13:30 截断、OHLC 只乘一次因子而 volume/amount 保持原始、
live 因子 sidecar、CLI 模式列表。全部使用临时目录与假抓取函数，零网络。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "update_intraday_30m_store.py"

BAR_TIMES = [
    "10:00:00",
    "10:30:00",
    "11:00:00",
    "11:30:00",
    "13:30:00",
    "14:00:00",
    "14:30:00",
    "15:00:00",
]
CUTOFF_TIMES = {"10:00", "10:30", "11:00", "11:30", "13:30"}


@pytest.fixture(scope="module")
def store_module():
    spec = importlib.util.spec_from_file_location("update_intraday_30m_store", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _raw_rows(
    days: list[str],
    *,
    close: float = 10.0,
    volume: float = 100.0,
    amount: float = 1000.0,
) -> list[dict]:
    return [
        {
            "datetime": f"{day} {clock}",
            "date": day,
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": volume,
            "amount": amount,
        }
        for day in days
        for clock in BAR_TIMES
    ]


def _dividend(day: str, fenhong: float = 1.0) -> dict:
    year, month, date = (int(part) for part in day.split("-"))
    return {
        "category": 1,
        "year": year,
        "month": month,
        "day": date,
        "fenhong": fenhong,
        "songzhuangu": 0.0,
        "peigu": 0.0,
        "peigujia": 0.0,
    }


def _codes_file(tmp_path: Path, codes: list[str]) -> Path:
    path = tmp_path / "codes.json"
    path.write_text(json.dumps(codes), encoding="utf-8")
    return path


def _write_existing_month(store_dir: Path, rows: list[dict]) -> Path:
    store_dir.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame(rows)
    frame["datetime"] = pd.to_datetime(frame["datetime"])
    path = store_dir / "2026-11.parquet"
    frame.to_parquet(path, index=False)
    return path


def _existing_row(day: str, close: float, clock: str = "15:00:00") -> dict:
    return {
        "code": "000001",
        "trade_date": day,
        "datetime": f"{day} {clock}",
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "volume": 7.0,
        "amount": 77.0,
        "freq": "30m",
    }


# --------------------------------------------------------------------------- #
# 因子公式
# --------------------------------------------------------------------------- #
def test_no_event_factor_is_one(store_module):
    factors, stats = store_module.compute_adj_series(
        ["2026-11-10", "2026-11-11"], [10.0, 10.1], []
    )
    assert factors == [1.0, 1.0]
    assert stats == {"events_total": 0, "events_used": 0, "events_skipped": 0}


def test_category1_dividend_factor(store_module):
    events = store_module.normalize_xdxr_events([_dividend("2026-11-11", fenhong=1.0)])
    factors, stats = store_module.compute_adj_series(
        ["2026-11-10", "2026-11-11"], [10.0, 9.9], events
    )
    # f = (10 - 1/10) / 10 = 0.99；事件日及之后为 1。
    assert factors[0] == pytest.approx(0.99)
    assert factors[1] == pytest.approx(1.0)
    assert stats["events_used"] == 1


def test_event_before_first_bar_is_skipped(store_module):
    events = store_module.normalize_xdxr_events([_dividend("2020-01-02")])
    factors, stats = store_module.compute_adj_series(["2026-11-10"], [10.0], events)
    assert factors == [1.0]
    assert stats["events_total"] == 1
    assert stats["events_used"] == 0
    assert stats["events_skipped"] == 1


def test_anchor_is_11_10_and_later_events_scale_forward(store_module):
    records = _raw_rows(["2026-11-09", "2026-11-10", "2026-11-11"])
    events = [_dividend("2026-11-11", fenhong=1.0)]
    frame, factor_rows, _ = store_module.build_backfill_frame(
        "000001", records, events, start="2026-11-10", end="2026-11-11"
    )
    by_date = {row["trade_date"]: row["adj_factor"] for row in factor_rows}
    assert by_date["2026-11-10"] == pytest.approx(1.0)
    assert by_date["2026-11-11"] == pytest.approx(1.0 / 0.99)
    # 11-10 行不被后续事件改写：仍是原始价（因子 1）。
    tenth = frame[frame["trade_date"] == "2026-11-10"]
    assert tenth["close"].tolist() == pytest.approx([10.0] * 8)


# --------------------------------------------------------------------------- #
# 回填：完整日 / 合并去重 / 11-09 保留 / 因子 sidecar
# --------------------------------------------------------------------------- #
def test_backfill_merge_dedup_and_preserve_1109(store_module, tmp_path, monkeypatch, capsys):
    days = ["2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12"]
    monkeypatch.setattr(
        store_module,
        "_fetch_symbol",
        lambda code, offset: (_raw_rows(days), [_dividend("2026-11-11")]),
    )
    store_dir = tmp_path / "store"
    _write_existing_month(
        store_dir,
        [
            _existing_row("2026-11-09", close=99.0),
            _existing_row("2026-11-10", close=1.0),  # 旧脏行，应被新行覆盖
        ],
    )
    factor_path = tmp_path / "live_factor.parquet"
    pd.DataFrame(
        [{"code": "600000", "trade_date": "2026-11-10", "adj_factor": 0.5}]
    ).to_parquet(factor_path, index=False)

    rc = store_module.main(
        [
            "--mode",
            "backfill",
            "--start",
            "2026-11-10",
            "--end",
            "2026-11-12",
            "--codes-file",
            str(_codes_file(tmp_path, ["000001"])),
            "--store-dir",
            str(store_dir),
            "--factor-path",
            str(factor_path),
            "--workers",
            "1",
        ]
    )
    capsys.readouterr()
    assert rc == 0

    merged = pd.read_parquet(store_dir / "2026-11.parquet")
    ninth = merged[merged["trade_date"] == "2026-11-09"]
    assert ninth["close"].tolist() == [99.0]  # 11-09 行原样保留
    tenth = merged[merged["trade_date"] == "2026-11-10"]
    assert len(tenth) == 8
    assert 1.0 not in tenth["close"].tolist()
    assert len(merged.drop_duplicates(["code", "datetime"])) == len(merged)

    # 因子 sidecar
    factors = pd.read_parquet(factor_path)
    assert list(factors.columns) == ["code", "trade_date", "adj_factor"]
    own = factors[factors["code"] == "000001"]
    by_date = dict(zip(own["trade_date"], own["adj_factor"]))
    assert set(by_date) == {"2026-11-10", "2026-11-11", "2026-11-12"}
    assert by_date["2026-11-10"] == pytest.approx(1.0)
    assert by_date["2026-11-11"] == pytest.approx(1.0 / 0.99)
    # sidecar 合并而非覆盖：其它票的旧因子行保留。
    assert factors.loc[factors["code"] == "600000", "adj_factor"].tolist() == [0.5]


def test_backfill_skips_incomplete_days(store_module):
    records = _raw_rows(["2026-11-10", "2026-11-11"])
    records = [row for row in records if not (row["date"] == "2026-11-11" and row["datetime"].endswith("15:00:00"))]
    frame, factor_rows, stats = store_module.build_backfill_frame(
        "000001", records, [], start="2026-11-10", end="2026-11-11"
    )
    assert stats["days"] == 1
    assert frame["trade_date"].unique().tolist() == ["2026-11-10"]
    assert [row["trade_date"] for row in factor_rows] == ["2026-11-10"]


# --------------------------------------------------------------------------- #
# qfq 只乘一次 / 量额原始
# --------------------------------------------------------------------------- #
def test_qfq_applied_once_and_volume_amount_raw(store_module):
    records = _raw_rows(["2026-11-09", "2026-11-10", "2026-11-11"], close=10.0, volume=123.0, amount=4567.0)
    frame, factor_rows, _ = store_module.build_backfill_frame(
        "000001", records, [_dividend("2026-11-11")], start="2026-11-10", end="2026-11-11"
    )
    by_date = {row["trade_date"]: row["adj_factor"] for row in factor_rows}
    for _, row in frame.iterrows():
        expected = 10.0 * by_date[row["trade_date"]]
        assert row["close"] == pytest.approx(expected)
        assert row["open"] == pytest.approx(expected)
        assert row["volume"] == pytest.approx(123.0)
        assert row["amount"] == pytest.approx(4567.0)


# --------------------------------------------------------------------------- #
# 13:30 快照
# --------------------------------------------------------------------------- #
def test_intraday_1330_cutoff_excludes_afternoon(store_module):
    records = _raw_rows(["2026-11-10", "2026-11-11"])
    frame, factor_row, stats = store_module.build_snapshot_frame(
        "000001",
        records,
        [],
        date="2026-11-11",
        cutoff=store_module.CUTOFF,
    )
    assert stats["status"] == "ok"
    assert factor_row["adj_factor"] == pytest.approx(1.0)
    clocks = set(frame["datetime"].dt.strftime("%H:%M"))
    assert clocks == CUTOFF_TIMES
    assert not clocks & {"14:00", "14:30", "15:00"}
    assert len(frame) == 5


def test_intraday_1330_end_to_end_writes_date_file(store_module, tmp_path, monkeypatch, capsys):
    days = ["2026-11-10", "2026-11-11"]
    monkeypatch.setattr(
        store_module,
        "_fetch_symbol",
        lambda code, offset: (_raw_rows(days), []),
    )
    store_dir = tmp_path / "store"
    intraday_dir = tmp_path / "i1330"
    rc = store_module.main(
        [
            "--mode",
            "intraday-1330",
            "--date",
            "2026-11-11",
            "--codes-file",
            str(_codes_file(tmp_path, ["000001"])),
            "--store-dir",
            str(store_dir),
            "--intraday-dir",
            str(intraday_dir),
            "--factor-path",
            str(tmp_path / "factor.parquet"),
            "--workers",
            "1",
        ]
    )
    capsys.readouterr()
    assert rc == 0
    snapshot = pd.read_parquet(intraday_dir / "2026-11-11.parquet")
    assert set(snapshot["datetime"].dt.strftime("%H:%M")) == CUTOFF_TIMES
    assert snapshot["freq"].unique().tolist() == ["30m"]
    # 主月分区未被 intraday 模式写入。
    assert not (store_dir / "2026-11.parquet").exists()


def test_eod_writes_full_day_into_month_store(store_module, tmp_path, monkeypatch, capsys):
    days = ["2026-11-10", "2026-11-11"]
    monkeypatch.setattr(
        store_module,
        "_fetch_symbol",
        lambda code, offset: (_raw_rows(days), [_dividend("2026-11-11")]),
    )
    store_dir = tmp_path / "store"
    factor_path = tmp_path / "factor.parquet"
    rc = store_module.main(
        [
            "--mode",
            "eod",
            "--date",
            "2026-11-11",
            "--codes-file",
            str(_codes_file(tmp_path, ["000001"])),
            "--store-dir",
            str(store_dir),
            "--factor-path",
            str(factor_path),
            "--workers",
            "1",
        ]
    )
    capsys.readouterr()
    assert rc == 0
    merged = pd.read_parquet(store_dir / "2026-11.parquet")
    assert len(merged) == 8
    assert merged["trade_date"].unique().tolist() == ["2026-11-11"]
    assert merged["close"].tolist() == pytest.approx([10.0 / 0.99] * 8)
    factors = pd.read_parquet(factor_path)
    assert factors["adj_factor"].tolist() == pytest.approx([1.0 / 0.99])


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def test_help_lists_all_modes(store_module, capsys):
    with pytest.raises(SystemExit) as excinfo:
        store_module.main(["--help"])
    assert excinfo.value.code == 0
    output = capsys.readouterr().out
    for mode in ("backfill", "intraday-1330", "eod"):
        assert mode in output
