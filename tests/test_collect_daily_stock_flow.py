# -*- coding: utf-8 -*-
"""Synthetic tests for scripts/collect_daily_stock_flow.py (no network)."""

from __future__ import annotations

import importlib.util
import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "collect_daily_stock_flow.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("collect_daily_stock_flow", SCRIPT)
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


# ----------------------------------------------------------------------
# parse_amount
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1.23亿", 123_000_000.0),
        ("4567.89万", 45_678_900.0),
        ("1234", 1234.0),
        ("1,234.5", 1234.5),
        ("-1.2亿", -120_000_000.0),
        ("2亿元", 200_000_000.0),
        ("-", None),
        ("--", None),
        ("", None),
        (None, None),
        ("abc", None),
    ],
)
def test_parse_amount(raw, expected):
    assert mod.parse_amount(raw) == expected


# ----------------------------------------------------------------------
# normalize_frame
# ----------------------------------------------------------------------
def test_normalize_frame_columns_codes_and_ratio():
    raw = make_raw_frame(n=3)
    raw.loc[0, "股票代码"] = 1  # int → 零填充
    raw.loc[1, "股票代码"] = 600000
    raw.loc[2, "成交额"] = "0"
    raw.loc[2, "净额"] = "100.00万"

    frame = mod.normalize_frame(raw, "2026-12-02")

    assert list(frame.columns) == mod.OUTPUT_COLUMNS
    assert list(frame["code"]) == ["000001", "000003", "600000"]
    assert frame.loc[0, "trade_date"] == "2026-12-02"
    assert frame.loc[0, "pct_chg"] == pytest.approx(1.23)
    assert frame.loc[0, "turnover"] == pytest.approx(2.50)
    assert frame.loc[0, "inflow"] == pytest.approx(1e8)
    assert frame.loc[0, "net_flow"] == pytest.approx(5e7)
    assert frame.loc[0, "net_flow_ratio"] == pytest.approx(0.25)
    assert pd.isna(frame.loc[1, "net_flow_ratio"])  # amount == 0 → null
    assert frame.index.tolist() == [0, 1, 2]


def test_normalize_frame_missing_columns_raises():
    with pytest.raises(ValueError, match="missing columns"):
        mod.normalize_frame(pd.DataFrame({"股票代码": ["000001"]}), "2026-12-02")


# ----------------------------------------------------------------------
# snapshot_hash / quality_gate
# ----------------------------------------------------------------------
def test_snapshot_hash_is_order_independent():
    frame = mod.normalize_frame(make_raw_frame(n=5), "2026-12-02")
    shuffled = frame.iloc[[3, 0, 4, 1, 2]].reset_index(drop=True)
    assert mod.snapshot_hash(frame) == mod.snapshot_hash(shuffled)


def test_quality_gate_passes_clean_frame():
    frame = mod.normalize_frame(make_raw_frame(), "2026-12-02")
    gate = mod.quality_gate(frame)
    assert gate["ok"] is True
    assert gate["rows"] == 5000
    assert gate["non_null"] == 5000
    assert gate["hash"] == mod.snapshot_hash(frame)


def test_quality_gate_rejects_small_frame():
    frame = mod.normalize_frame(make_raw_frame(n=4999), "2026-12-02")
    gate = mod.quality_gate(frame)
    assert gate["ok"] is False
    assert any("rows" in reason for reason in gate["reasons"])


def test_quality_gate_rejects_low_non_null_ratio():
    raw = make_raw_frame()
    raw.loc[:299, "净额"] = "-"  # 300/5000 = 6% null → 94%
    frame = mod.normalize_frame(raw, "2026-12-02")
    gate = mod.quality_gate(frame)
    assert gate["ok"] is False
    assert any("non_null_ratio" in reason for reason in gate["reasons"])


def test_quality_gate_rejects_all_zero_and_repeated_hash():
    zero_frame = mod.normalize_frame(make_raw_frame(net_flow="0"), "2026-12-02")
    zero_gate = mod.quality_gate(zero_frame)
    assert zero_gate["ok"] is False
    assert any("all zero" in reason for reason in zero_gate["reasons"])

    frame = mod.normalize_frame(make_raw_frame(), "2026-12-02")
    repeated = mod.quality_gate(frame, mod.snapshot_hash(frame))
    assert repeated["ok"] is False
    assert any("previous" in reason for reason in repeated["reasons"])


# ----------------------------------------------------------------------
# run_once：脏数据绝不落 CSV
# ----------------------------------------------------------------------
def test_dirty_frame_writes_only_failure_record(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "is_trading_day", lambda day: True)
    bad_frame = make_raw_frame(n=10)  # 行数不足 → QA 拒绝

    exit_code = mod.run_once(
        date(2026, 12, 2),
        tmp_path,
        retries=1,
        fetch_fn=lambda: bad_frame,
    )

    assert exit_code == 1
    assert list(tmp_path.glob("*.csv")) == []
    assert list(tmp_path.glob("*.meta.json")) == []
    failure_path = tmp_path / "_failures" / "2026-12-02.json"
    assert failure_path.exists()
    payload = json.loads(failure_path.read_text(encoding="utf-8"))
    assert set(payload) >= {"error", "rows", "non_null", "hash"}
    assert payload["rows"] == 10
    assert payload["stage"] == "quality_gate"


def test_dry_run_writes_nothing_on_success(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "is_trading_day", lambda day: True)
    exit_code = mod.run_once(
        date(2026, 12, 2),
        tmp_path,
        dry_run=True,
        retries=1,
        fetch_fn=make_raw_frame,
    )
    assert exit_code == 0
    assert list(tmp_path.iterdir()) == []


def test_fetch_retries_then_succeeds(monkeypatch):
    monkeypatch.setattr(mod.time, "sleep", lambda seconds: None)
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ConnectionError("boom")
        return make_raw_frame()

    frame, attempts = mod._fetch_with_retries(flaky, 3)
    assert attempts == 3
    assert len(frame) == 5000


# ----------------------------------------------------------------------
# write_snapshot：原子写、CSV 表头、meta 字段
# ----------------------------------------------------------------------
def test_write_snapshot_shape(tmp_path):
    frame = mod.normalize_frame(make_raw_frame(), "2026-12-02")
    meta = {
        "trade_date": "2026-12-02",
        "fetched_at": "2026-12-02T15:35:00+08:00",
        "source": mod.SOURCE,
        "field_grade": mod.FIELD_GRADE,
        "rows": len(frame),
        "non_null": int(frame["net_flow"].notna().sum()),
        "hash": mod.snapshot_hash(frame),
        "retries": 1,
    }

    csv_path, meta_path = mod.write_snapshot(frame, meta, tmp_path)

    assert csv_path == tmp_path / "2026-12-02.csv"
    assert meta_path == tmp_path / "2026-12-02.meta.json"
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
        ["2026-12-02.csv", "2026-12-02.meta.json"]
    )

    header = csv_path.read_text(encoding="utf-8").splitlines()[0]
    assert header == "trade_date,code,name,close,pct_chg,turnover,inflow,outflow,net_flow,amount,net_flow_ratio"

    written_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert written_meta == meta
    assert written_meta["field_grade"] == "net_amount_only"
