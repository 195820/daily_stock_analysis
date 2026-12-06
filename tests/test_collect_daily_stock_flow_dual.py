# -*- coding: utf-8 -*-
"""GOT v6 双时点快照测试 for scripts/collect_daily_stock_flow.py（零网络）。"""

from __future__ import annotations

import importlib.util
import json
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "collect_daily_stock_flow.py"


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "collect_daily_stock_flow_dual", SCRIPT
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mod = _load_module()


def make_raw_frame(n: int = 5000, net_flow: str = "5000.00万") -> pd.DataFrame:
    codes = [f"{i:06d}" for i in range(1, n + 1)]
    return pd.DataFrame(
        {
            "序号": list(range(1, n + 1)),
            "股票代码": codes,
            "股票简称": [f"S{i}" for i in range(1, n + 1)],
            "最新价": 10.0,
            "涨跌幅": "1.23%",
            "换手率": "2.50%",
            "流入资金": "1.00亿",
            "流出资金": "5000.00万",
            "净额": [net_flow] * n,
            "成交额": "2.00亿",
        }
    )


def make_meta(trade_date: str, snapshot_time: str = "manual") -> dict:
    return {
        "trade_date": trade_date,
        "snapshot_time": snapshot_time,
        "snapshot_at": "2026-12-02T15:35:05+08:00",
        "fetched_at": "2026-12-02T15:35:06+08:00",
        "source": mod.SOURCE,
        "field_grade": mod.FIELD_GRADE,
        "rows": 3,
        "non_null": 3,
        "hash": "deadbeef",
        "retries": 1,
    }


# ----------------------------------------------------------------------
# 文件名 / meta 选择 helpers
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("snapshot_time", "expected"),
    [
        ("manual", "2026-12-02"),
        ("13:25", "2026-12-02_1325"),
        ("15:35", "2026-12-02_1535"),
    ],
)
def test_snapshot_stem(snapshot_time, expected):
    assert mod.snapshot_stem("2026-12-02", snapshot_time) == expected


def test_snapshot_stem_rejects_unknown_time():
    with pytest.raises(ValueError, match="snapshot_time"):
        mod.snapshot_stem("2026-12-02", "14:00")


def test_snapshot_paths_selects_csv_and_meta(tmp_path):
    csv_path, meta_path = mod.snapshot_paths(tmp_path, "2026-12-02", "15:35")
    assert csv_path == tmp_path / "2026-12-02_1535.csv"
    assert meta_path == tmp_path / "2026-12-02_1535.meta.json"


def test_write_snapshot_dual_timepoint_meta_preserved(tmp_path):
    frame = mod.normalize_frame(make_raw_frame(n=3), "2026-12-02")
    meta = make_meta("2026-12-02", "13:25")

    csv_path, meta_path = mod.write_snapshot(frame, meta, tmp_path)

    assert csv_path.name == "2026-12-02_1325.csv"
    assert meta_path.name == "2026-12-02_1325.meta.json"
    written_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert written_meta == meta
    assert written_meta["snapshot_time"] == "13:25"
    # snapshot_at 是可被解析的 ISO 时间戳
    assert datetime.fromisoformat(written_meta["snapshot_at"]).year == 2026


def test_write_snapshot_legacy_manual_name(tmp_path):
    frame = mod.normalize_frame(make_raw_frame(n=3), "2026-12-02")
    meta = make_meta("2026-12-02", "manual")

    csv_path, meta_path = mod.write_snapshot(frame, meta, tmp_path)

    assert csv_path.name == "2026-12-02.csv"
    assert meta_path.name == "2026-12-02.meta.json"


def test_write_snapshot_refuses_overwrite_unless_force(tmp_path):
    frame = mod.normalize_frame(make_raw_frame(n=3), "2026-12-02")
    meta = make_meta("2026-12-02", "15:35")
    mod.write_snapshot(frame, meta, tmp_path)

    with pytest.raises(FileExistsError, match="refusing to overwrite"):
        mod.write_snapshot(frame, meta, tmp_path)

    updated = dict(meta, hash="cafebabe")
    csv_path, meta_path = mod.write_snapshot(
        frame, updated, tmp_path, force=True
    )
    assert csv_path.name == "2026-12-02_1535.csv"
    assert json.loads(meta_path.read_text(encoding="utf-8"))["hash"] == "cafebabe"


# ----------------------------------------------------------------------
# run_once：时点文件名 / 不覆盖
# ----------------------------------------------------------------------
def test_run_once_dual_timepoint_writes_named_files(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "is_trading_day", lambda day: True)

    exit_code = mod.run_once(
        date(2026, 12, 2),
        tmp_path,
        retries=1,
        fetch_fn=make_raw_frame,
        snapshot_time="15:35",
    )

    assert exit_code == 0
    csv_path = tmp_path / "2026-12-02_1535.csv"
    meta_path = tmp_path / "2026-12-02_1535.meta.json"
    assert csv_path.exists()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["snapshot_time"] == "15:35"
    assert datetime.fromisoformat(meta["snapshot_at"])
    assert meta["field_grade"] == "net_amount_only"
    assert not (tmp_path / "2026-12-02.csv").exists()


def test_run_once_refuses_existing_target_without_fetch(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "is_trading_day", lambda day: True)
    existing = tmp_path / "2026-12-02_1325.csv"
    existing.write_text("trade_date,code\n", encoding="utf-8")

    def boom():
        raise AssertionError("fetch must not run when target exists")

    exit_code = mod.run_once(
        date(2026, 12, 2),
        tmp_path,
        retries=1,
        fetch_fn=boom,
        snapshot_time="13:25",
    )

    assert exit_code == 1
    assert existing.read_text(encoding="utf-8") == "trade_date,code\n"


def test_run_once_manual_keeps_legacy_filename(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "is_trading_day", lambda day: True)

    exit_code = mod.run_once(
        date(2026, 12, 2),
        tmp_path,
        retries=1,
        fetch_fn=make_raw_frame,
    )

    assert exit_code == 0
    assert (tmp_path / "2026-12-02.csv").exists()
    assert (tmp_path / "2026-12-02.meta.json").exists()


# ----------------------------------------------------------------------
# tail_flow_rows：内连接 / 差值 / name / 排序
# ----------------------------------------------------------------------
def test_tail_flow_rows_math_and_inner_join():
    rows_1325 = [
        {"trade_date": "2026-12-02", "code": "000002", "name": "B-1325", "net_flow": 50.0, "amount": 500.0},
        {"trade_date": "2026-12-02", "code": "000001", "name": "A-1325", "net_flow": 100.0, "amount": 1000.0},
        # 只存在于 13:25 → 内连接丢弃
        {"trade_date": "2026-12-02", "code": "000004", "name": "D", "net_flow": 1.0, "amount": 10.0},
    ]
    rows_1535 = [
        {"trade_date": "2026-12-02", "code": "000002", "name": "B-1535", "net_flow": 30.0, "amount": 450.0},
        {"trade_date": "2026-12-02", "code": "000001", "name": "A-1535", "net_flow": 250.0, "amount": 1600.0},
        # 只存在于 15:35 → 内连接丢弃
        {"trade_date": "2026-12-02", "code": "000003", "name": "C", "net_flow": 9.0, "amount": 90.0},
    ]

    merged = mod.tail_flow_rows(rows_1325, rows_1535)

    assert [row["code"] for row in merged] == ["000001", "000002"]
    assert list(merged[0]) == mod.TAIL_COLUMNS
    first = merged[0]
    assert first["trade_date"] == "2026-12-02"
    assert first["name"] == "A-1535"  # 保留 1535 侧 name
    assert first["net_flow_1325"] == 100.0
    assert first["net_flow_1535"] == 250.0
    assert first["net_flow_tail"] == 150.0
    assert first["amount_1325"] == 1000.0
    assert first["amount_1535"] == 1600.0
    assert first["amount_tail"] == 600.0

    second = merged[1]
    assert second["net_flow_tail"] == -20.0
    assert second["amount_tail"] == -50.0


def test_tail_flow_rows_missing_codes_dropped_both_sides():
    rows_1325 = [
        {"code": "000001", "name": "A", "net_flow": 1.0, "amount": 10.0},
        {"code": "000002", "name": "B", "net_flow": 2.0, "amount": 20.0},
    ]
    rows_1535 = [
        {"code": "000005", "name": "E", "net_flow": 5.0, "amount": 50.0},
    ]

    assert mod.tail_flow_rows(rows_1325, rows_1535) == []
    assert mod.tail_flow_rows([], rows_1535) == []


def test_tail_flow_rows_handles_missing_values_and_strings():
    rows_1325 = [
        {"code": "000001", "name": "A", "net_flow": None, "amount": "1,000.5"},
        {"code": "000002", "name": "B", "net_flow": "300", "amount": "500"},
    ]
    rows_1535 = [
        {"code": "000001", "name": "A2", "net_flow": "200", "amount": "1500"},
        {"code": "000002", "name": "", "net_flow": float("nan"), "amount": "700"},
    ]

    merged = mod.tail_flow_rows(rows_1325, rows_1535)

    first, second = merged
    assert first["net_flow_tail"] is None
    assert first["net_flow_1535"] == 200.0
    assert first["amount_tail"] == 499.5
    assert second["net_flow_tail"] is None
    assert second["amount_tail"] == 200.0
    # 1535 name 为空时回退 1325 name
    assert second["name"] == "B"


# ----------------------------------------------------------------------
# compute_tail：离线读两份 CSV 写 <date>_tail.csv
# ----------------------------------------------------------------------
def _write_flow_csv(path: Path, rows: list[dict]) -> None:
    pd.DataFrame(rows).to_csv(path, index=False, encoding="utf-8")


def test_compute_tail_reads_inputs_and_writes_tail(tmp_path):
    _write_flow_csv(
        tmp_path / "2026-12-02_1325.csv",
        [
            {"trade_date": "2026-12-02", "code": "000002", "name": "B1", "net_flow": 10, "amount": 100},
            {"trade_date": "2026-12-02", "code": "000001", "name": "A1", "net_flow": 20, "amount": 200},
        ],
    )
    _write_flow_csv(
        tmp_path / "2026-12-02_1535.csv",
        [
            {"trade_date": "2026-12-02", "code": "000001", "name": "A2", "net_flow": 50, "amount": 500},
            {"trade_date": "2026-12-02", "code": "000002", "name": "B2", "net_flow": 5, "amount": 150},
        ],
    )

    path = mod.compute_tail("2026-12-02", tmp_path)

    assert path == tmp_path / "2026-12-02_tail.csv"
    frame = pd.read_csv(path, dtype={"code": str})
    assert list(frame.columns) == mod.TAIL_COLUMNS
    assert frame["code"].tolist() == ["000001", "000002"]
    assert frame["name"].tolist() == ["A2", "B2"]
    assert frame["net_flow_tail"].tolist() == [30.0, -5.0]
    assert frame["amount_tail"].tolist() == [300.0, 50.0]


def test_compute_tail_missing_inputs_fails_clearly(tmp_path):
    _write_flow_csv(
        tmp_path / "2026-12-02_1325.csv",
        [{"code": "000001", "name": "A", "net_flow": 1, "amount": 10}],
    )

    with pytest.raises(FileNotFoundError, match="2026-12-02_1535.csv"):
        mod.compute_tail("2026-12-02", tmp_path)
    assert not (tmp_path / "2026-12-02_tail.csv").exists()


def test_compute_tail_refuses_overwrite_unless_force(tmp_path):
    rows_a = [{"trade_date": "2026-12-02", "code": "000001", "name": "A", "net_flow": 1, "amount": 10}]
    rows_b = [{"trade_date": "2026-12-02", "code": "000001", "name": "A", "net_flow": 2, "amount": 20}]
    _write_flow_csv(tmp_path / "2026-12-02_1325.csv", rows_a)
    _write_flow_csv(tmp_path / "2026-12-02_1535.csv", rows_b)
    mod.compute_tail("2026-12-02", tmp_path)

    with pytest.raises(FileExistsError, match="refusing to overwrite"):
        mod.compute_tail("2026-12-02", tmp_path)

    path = mod.compute_tail("2026-12-02", tmp_path, force=True)
    frame = pd.read_csv(path, dtype={"code": str})
    assert frame["net_flow_tail"].tolist() == [1.0]


def test_main_compute_tail_cli(tmp_path, monkeypatch):
    _write_flow_csv(
        tmp_path / "2026-12-02_1325.csv",
        [{"trade_date": "2026-12-02", "code": "000001", "name": "A", "net_flow": 1, "amount": 10}],
    )
    _write_flow_csv(
        tmp_path / "2026-12-02_1535.csv",
        [{"trade_date": "2026-12-02", "code": "000001", "name": "A", "net_flow": 4, "amount": 40}],
    )

    def no_network(*args, **kwargs):
        raise AssertionError("compute-tail must not touch the network")

    monkeypatch.setattr(mod, "fetch_snapshot", no_network)

    exit_code = mod.main(
        ["--compute-tail", "--date", "2026-12-02", "--out-dir", str(tmp_path)]
    )

    assert exit_code == 0
    assert (tmp_path / "2026-12-02_tail.csv").exists()


def test_main_compute_tail_requires_date(tmp_path):
    exit_code = mod.main(["--compute-tail", "--out-dir", str(tmp_path)])
    assert exit_code == 2
