# -*- coding: utf-8 -*-
"""Node 2 30m 日内因子单测（离线，无网络、无 .env）。

覆盖：
- 2026-11-09 v7 面板对拍：``neg_vol_surge_ret_15d`` 与 ``-v7_panel.vol_surge_ret_15d``
  5207 非空、最大绝对差 ≤1e-6；
- 当日 14:00/14:30/15:00 bar 篡改不影响 13:30 结果；
- 缺失代码返回 ``None`` 而非 0；
- 当日缺失 → ``observed_30m_t1``；当日存在 → ``observed_30m_1330``；
- 存储 qfq close 不再乘 ``adj_factor``（VWAP 仍按 ``amount/volume*adj_factor``）。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.got.node2.intraday_30m_factors import (
    BASIS_MISSING,
    BASIS_OBSERVED_1330,
    BASIS_OBSERVED_T1,
    PARITY_FACTOR_PATH,
    compute_vol_surge_ret_15d,
    load_intraday_window,
)

ROOT = Path(__file__).resolve().parents[1]
PANEL_PATH = ROOT / "data" / "_replay" / "v7_panel.parquet"
PARITY_DATE = "2026-11-09"
AS_OF = "2026-12-10"

TIMES = ("10:00", "10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00")
MORNING = TIMES[:5]


def _bar_rows(code: str, trade_date: str, day_index: int, times=TIMES) -> list[dict]:
    """合成单个交易日的 30m bar：价格缓涨 + 稀疏放量事件。"""
    day = datetime.strptime(trade_date, "%Y-%m-%d")
    rows = []
    previous = 10.0 * (1.0 + 0.0015 * day_index)
    for bar_index, clock in enumerate(times):
        hour, minute = (int(part) for part in clock.split(":"))
        close = previous * (1.0 + 0.004 * np.sin(day_index * 0.7 + bar_index * 0.9))
        spike = (day_index % 7 == 0) and bar_index == 1
        volume = 1.0e6 + 1.0e4 * bar_index
        amount = volume * close
        if spike:
            volume = 5.0e7
            amount = volume * close
        rows.append(
            {
                "code": code,
                "trade_date": trade_date,
                "datetime": day.replace(hour=hour, minute=minute),
                "open": close * 0.999,
                "high": close * 1.001,
                "low": close * 0.998,
                "close": close,
                "volume": volume,
                "amount": amount,
                "freq": "30m",
            }
        )
        previous = close
    return rows


def _session_frame(code: str, trade_date: str, day_index: int) -> pd.DataFrame:
    return pd.DataFrame(_bar_rows(code, trade_date, day_index))


def _prior_dates(count: int = 14) -> list[str]:
    stamps = pd.bdate_range(end="2026-12-09", periods=count)
    return [stamp.strftime("%Y-%m-%d") for stamp in stamps]


def _write_months(root: Path, frames: list[pd.DataFrame]) -> None:
    combined = pd.concat(frames, ignore_index=True)
    combined["trade_date"] = combined["trade_date"].astype(str)
    months = combined["trade_date"].str.slice(0, 7)
    for month, part in combined.groupby(months, sort=True):
        part.to_parquet(root / f"{month}.parquet", index=False)


def _write_frame(path: Path, frame: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path, index=False)


def _write_factor(path: Path, codes, dates, factor: float = 1.0) -> Path:
    rows = [
        {"code": code, "trade_date": trade_date, "adj_factor": factor}
        for code in codes
        for trade_date in dates
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path, index=False)
    return path


def _prior_store(tmp_path: Path, codes, dates) -> Path:
    store = tmp_path / "store"
    store.mkdir(parents=True, exist_ok=True)
    frames = [
        _session_frame(code, trade_date, index)
        for code in codes
        for index, trade_date in enumerate(dates)
    ]
    _write_months(store, frames)
    return store


def _tday_frame(code: str, times) -> pd.DataFrame:
    frame = _session_frame(code, AS_OF, 30)
    frame = frame[frame["datetime"].dt.strftime("%H:%M").isin(times)]
    return frame.reset_index(drop=True)


def test_parity_2026_11_09_against_v7_panel():
    pytest.importorskip("pyarrow")
    if not PANEL_PATH.exists() or not PARITY_FACTOR_PATH.exists():
        pytest.skip("缺少 v7_panel.parquet / v7_5_adj_factor.parquet")

    panel = pd.read_parquet(PANEL_PATH)
    day = panel[panel["trade_date"] == PARITY_DATE]
    expected = day.set_index("code")["vol_surge_ret_15d"]
    assert int(expected.notna().sum()) == 5207

    values, meta = compute_vol_surge_ret_15d(
        PARITY_DATE,
        day["code"].tolist(),
        factor_path=PARITY_FACTOR_PATH,
    )
    assert meta["basis"] == BASIS_OBSERVED_1330
    assert meta["value_date"] == PARITY_DATE

    got = pd.Series(values).reindex(expected.index)
    mask = expected.notna()
    assert int(got[mask].notna().sum()) == 5207

    diff = np.abs(
        -got[mask].to_numpy(dtype="float64")
        - (-expected[mask].to_numpy(dtype="float64"))
    )
    assert float(diff.max()) <= 1e-6


def test_afternoon_tamper_does_not_change_1330_value(tmp_path):
    pytest.importorskip("pyarrow")
    codes = ["000001", "000002", "000003"]
    dates = _prior_dates()
    store = _prior_store(tmp_path, codes, dates)
    factor = _write_factor(tmp_path / "factor.parquet", codes, dates + [AS_OF])
    snapshots = tmp_path / "intraday"
    snapshots.mkdir()

    clean = pd.concat([_tday_frame(code, MORNING + TIMES[5:]) for code in codes])
    _write_frame(snapshots / f"{AS_OF}.parquet", clean)
    base, base_meta = compute_vol_surge_ret_15d(
        AS_OF,
        codes,
        factor_path=factor,
        store_dir=store,
        intraday_dir=snapshots,
    )
    assert base_meta["basis"] == BASIS_OBSERVED_1330
    assert all(value is not None for value in base.values())

    tampered = clean.copy()
    afternoon = tampered["datetime"].dt.strftime("%H:%M").isin(TIMES[5:])
    tampered.loc[afternoon, "close"] = 1.0e6
    tampered.loc[afternoon, "volume"] = 1.0e9
    tampered.loc[afternoon, "amount"] = 1.0e12
    _write_frame(snapshots / f"{AS_OF}.parquet", tampered)
    other, other_meta = compute_vol_surge_ret_15d(
        AS_OF,
        codes,
        factor_path=factor,
        store_dir=store,
        intraday_dir=snapshots,
    )
    assert other_meta["basis"] == BASIS_OBSERVED_1330
    for code in codes:
        assert other[code] == base[code]


def test_missing_codes_are_none_not_zero(tmp_path):
    pytest.importorskip("pyarrow")
    codes = [f"0000{index:02d}" for index in range(1, 20)]
    dates = _prior_dates()
    store = _prior_store(tmp_path, codes, dates)
    factor = _write_factor(tmp_path / "factor.parquet", codes, dates + [AS_OF])
    snapshots = tmp_path / "intraday"
    snapshots.mkdir()
    _write_frame(
        snapshots / f"{AS_OF}.parquet",
        pd.concat([_tday_frame(code, MORNING) for code in codes]),
    )

    requested = codes + ["999999"]
    values, meta = compute_vol_surge_ret_15d(
        AS_OF,
        requested,
        factor_path=factor,
        store_dir=store,
        intraday_dir=snapshots,
    )
    assert meta["basis"] == BASIS_OBSERVED_1330
    assert values["999999"] is None
    assert all(values[code] is not None for code in codes)
    assert all(value != 0.0 for value in values.values() if value is not None)
    assert meta["n_codes"] == len(requested)
    assert meta["n_values"] == len(codes)


def test_t1_fallback_and_observed_basis(tmp_path):
    pytest.importorskip("pyarrow")
    codes = ["000001", "000002"]
    dates = _prior_dates()
    store = _prior_store(tmp_path, codes, dates)
    factor = _write_factor(tmp_path / "factor.parquet", codes, dates + [AS_OF])
    snapshots = tmp_path / "intraday"
    snapshots.mkdir()

    t1_values, t1_meta = compute_vol_surge_ret_15d(
        AS_OF,
        codes,
        factor_path=factor,
        store_dir=store,
        intraday_dir=snapshots,
    )
    assert t1_meta["basis"] == BASIS_OBSERVED_T1
    assert t1_meta["value_date"] == dates[-1]
    assert all(value is not None for value in t1_values.values())

    _write_frame(
        snapshots / f"{AS_OF}.parquet",
        pd.concat([_tday_frame(code, MORNING) for code in codes]),
    )
    observed, observed_meta = compute_vol_surge_ret_15d(
        AS_OF,
        codes,
        factor_path=factor,
        store_dir=store,
        intraday_dir=snapshots,
    )
    assert observed_meta["basis"] == BASIS_OBSERVED_1330
    assert observed_meta["value_date"] == AS_OF
    assert all(value is not None for value in observed.values())


def test_no_bars_yields_missing_basis(tmp_path):
    pytest.importorskip("pyarrow")
    values, meta = compute_vol_surge_ret_15d(
        AS_OF,
        ["000001"],
        factor_path=_write_factor(tmp_path / "factor.parquet", ["000001"], [AS_OF]),
        store_dir=tmp_path / "store",
        intraday_dir=tmp_path / "intraday",
    )
    assert meta["basis"] == BASIS_MISSING
    assert values == {"000001": None}


def test_stored_qfq_close_is_not_multiplied_again():
    module = load_intraday_window()
    frame = pd.DataFrame(
        {
            "code": ["000001", "000001"],
            "trade_date": ["2026-12-10", "2026-12-10"],
            "datetime": pd.to_datetime(
                ["2026-12-10 10:00:00", "2026-12-10 10:30:00"]
            ),
            "close": [10.0, 11.0],
            "volume": [100.0, 100.0],
            "amount": [1000.0, 1100.0],
        }
    )
    factors = pd.DataFrame(
        {"code": ["000001"], "trade_date": ["2026-12-10"], "adj_factor": [0.5]}
    )
    part = module.bar_part(frame, {"000001": 0}, factors)

    np.testing.assert_allclose(part["close"].to_numpy(dtype="float64"), [10.0, 11.0])
    np.testing.assert_allclose(
        part["vwap"].to_numpy(dtype="float64"), [1000.0 / 100.0 * 0.5, 1100.0 / 100.0 * 0.5]
    )
