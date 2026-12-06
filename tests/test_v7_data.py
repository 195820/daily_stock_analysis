# -*- coding: utf-8 -*-
"""GOT v7 data.py 合成数据单测（离线，无网络、无 .env）。

覆盖：13:30 物理截断、T+1 标签对齐、截面 zscore/midrank、筹码成本 T-1 口径、
必需列、不可用分组 NaN（非 0）、build_panel 零写入。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from src.got.v7.data import PANEL_COLUMNS, add_neutralized_columns, build_panel
from src.got.v7.features import V7_FEATURES

CODES = ("000001", "000002", "000003")
ANALYSIS_START = "2024-05-01"
PANEL_END = "2024-06-28"
TIMES = ("10:00", "10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00")


def _daily_payload() -> dict:
    days = pd.bdate_range("2024-01-02", PANEL_END)
    symbols = {}
    for offset, code in enumerate(CODES):
        base = 10.0 + offset
        raw = []
        factors = []
        previous = base
        for index, day in enumerate(days):
            close = base * (1.0 + 0.0004 * index + 0.012 * np.sin(index / 7.0 + offset))
            opening = previous * 1.0005
            high = max(opening, close) * 1.002
            low = min(opening, close) * 0.998
            lots = 1000.0 + 10.0 * (index % 10)
            amount = close * lots * 100.0
            stamp = day.strftime("%Y-%m-%d")
            raw.append([stamp, opening, high, low, close, lots, amount])
            factors.append([stamp, 1.0])
            previous = close
        symbols[code] = {
            "name": f"合成{code}",
            "raw": raw,
            "adj_factor": factors,
        }
    return {"meta": {}, "symbols": symbols, "masks": {}}


def _write_daily(path: Path) -> None:
    path.write_text(json.dumps(_daily_payload(), ensure_ascii=False), encoding="utf-8")


def _write_xdxr(path: Path) -> None:
    codes = {
        code: {"xdxr": [], "ipo_date": 20200101, "liutongguben": 100_000_000.0}
        for code in CODES
    }
    path.write_text(json.dumps({"codes": codes}), encoding="utf-8")


def _write_industry(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    rows = [f"0|{code}|T001|||X001" for code in CODES]
    (directory / "tdxhy.cfg").write_bytes("\n".join(rows).encode("gbk"))
    incon = "#TDXNHY\nT001|合成行业\n#TDXRSHY\nX001|合成行业\n"
    (directory / "incon.dat").write_bytes(incon.encode("gbk"))


def _bars_frame() -> pd.DataFrame:
    days = pd.bdate_range("2024-01-02", PANEL_END)
    records = []
    for offset, code in enumerate(CODES):
        base = 10.0 + offset
        previous = base
        for index, day in enumerate(days):
            close = base * (1.0 + 0.0004 * index + 0.012 * np.sin(index / 7.0 + offset))
            opening = previous * 1.0005
            path = np.linspace(opening, close, len(TIMES))
            for bar, price in enumerate(path):
                stamp = pd.Timestamp(day) + pd.Timedelta(
                    hours=int(TIMES[bar][:2]), minutes=int(TIMES[bar][3:])
                )
                volume = 10_000.0 + 100.0 * bar
                records.append(
                    {
                        "code": code,
                        "trade_date": day.strftime("%Y-%m-%d"),
                        "datetime": stamp,
                        "open": price * 0.9995,
                        "high": price * 1.001,
                        "low": price * 0.999,
                        "close": price,
                        "volume": volume,
                        "amount": price * volume,
                        "freq": "30m",
                    }
                )
            previous = close
    return pd.DataFrame.from_records(records)


def _write_store(store: Path) -> None:
    store.mkdir(parents=True, exist_ok=True)
    frame = _bars_frame()
    months = frame["trade_date"].str.slice(0, 7)
    for month, group in frame.groupby(months, sort=True):
        group.drop(columns=[]).to_parquet(store / f"{month}.parquet", index=False)


def _fixtures(tmp_path: Path) -> dict[str, Path]:
    daily = tmp_path / "daily.json"
    xdxr = tmp_path / "xdxr.json"
    store = tmp_path / "store"
    industry = tmp_path / "industry"
    _write_daily(daily)
    _write_xdxr(xdxr)
    _write_store(store)
    _write_industry(industry)
    return {"daily": daily, "xdxr": xdxr, "store": store, "industry": industry}


def _build(paths: dict[str, Path], **overrides):
    parameters = {
        "store_dir": paths["store"],
        "daily_cache": paths["daily"],
        "xdxr_cache": paths["xdxr"],
        "industry_dir": paths["industry"],
        "analysis_start": ANALYSIS_START,
        "panel_end": PANEL_END,
        "horizons": (10, 15),
    }
    parameters.update(overrides)
    return build_panel(**parameters)


def _tree_snapshot(root: Path) -> dict[str, tuple[int, int]]:
    return {
        str(path.relative_to(root)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_build_panel_columns_labels_and_no_writes(tmp_path: Path) -> None:
    paths = _fixtures(tmp_path)
    before = _tree_snapshot(tmp_path)

    panel, meta = _build(paths, limit=3)
    after = _tree_snapshot(tmp_path)

    assert before == after, "build_panel 不得写文件"
    assert meta["route"] == "30m"
    assert meta["n_codes"] == 3
    assert set(CODES) == set(panel["code"].unique())

    required = set(PANEL_COLUMNS)
    for horizon in (10, 15):
        required |= {
            f"r_{horizon}",
            f"r_ex_{horizon}",
            f"L_zscore_excess_{horizon}",
            f"L_rank_{horizon}",
        }
    missing = required - set(panel.columns)
    assert not missing, f"缺少列: {sorted(missing)}"

    # 13:30 截断：每天只有 5 根上午 bar。
    assert (panel["n_bars"].dropna() == 5).all()
    assert panel["entry_source"].dropna().eq("first_bar_le_1400_vwap").all()

    # T+1（此处 T+10）标签对齐：按 code 的 entry_adj 精确平移。
    for code in CODES:
        block = panel[panel["code"] == code].sort_values("trade_date")
        entry = block["entry_adj"].to_numpy(dtype="float64")
        expected = entry[10] / entry[0] - 1.0
        observed = float(block["r_10"].iloc[0])
        assert np.isfinite(observed)
        assert abs(observed - expected) < 1e-12

    # 截面 zscore / midrank。
    label = "L_zscore_excess_10"
    for _, group in panel.dropna(subset=[label, "r_10"]).groupby("trade_date"):
        values = group[label]
        assert abs(float(values.mean())) < 1e-9
        assert abs(float(values.std(ddof=1)) - 1.0) < 1e-6
        ranks = group["L_rank_10"]
        assert float(ranks.min()) >= 0.0 and float(ranks.max()) <= 1.0
        assert abs(float(ranks.max()) - 1.0) < 1e-12

    # 筹码成本穿越必须严格使用 T-1 及更早成本：用合成日线独立重算期望值。
    payload = _daily_payload()
    shares = 100_000_000.0
    for code in CODES:
        rows = payload["symbols"][code]["raw"]
        ordered_dates = [row[0] for row in rows]
        position = {day: index for index, day in enumerate(ordered_dates)}
        costs = []
        previous = None
        for row in rows:
            vwap = row[6] / (row[5] * 100.0)
            turnover = row[5] * 100.0 / shares
            if previous is None:
                previous = vwap
            else:
                tau = min(1.0, max(0.0, turnover))
                previous = (1.0 - tau) * previous + tau * vwap
            costs.append(previous)

        block = panel[panel["code"] == code].sort_values("trade_date")
        checked = 0
        for row in block.itertuples():
            index = position[row.trade_date]
            if index < 2 or not np.isfinite(row.cost_anchor_level_60d):
                continue
            expected_level = row.close_1330 / costs[index - 1] - 1.0
            previous_close = rows[index - 1][4]
            expected_previous_level = previous_close / costs[index - 2] - 1.0
            expected_cross = expected_level - expected_previous_level
            assert abs(row.cost_anchor_level_60d - expected_level) < 1e-9
            assert abs(row.cost_anchor_cross_60d - expected_cross) < 1e-9
            checked += 1
            if checked >= 5:
                break
        assert checked > 0

    # 不可用行业组（<5 只）必须 NaN，不能写成 0。
    assert panel["ind_leader_spread_1330"].isna().all()

    # 诊断辅助列不进 V7_FEATURES。
    assert "cost_anchor_level_60d" not in V7_FEATURES
    assert "cost_anchor_cross_60d" in V7_FEATURES


def test_one_day_label_alignment(tmp_path: Path) -> None:
    paths = _fixtures(tmp_path)
    panel, _ = _build(paths, limit=3, horizons=(1,))
    for code in CODES:
        block = panel[panel["code"] == code].sort_values("trade_date")
        entry = block["entry_adj"].to_numpy(dtype="float64")
        expected = entry[1] / entry[0] - 1.0
        observed = float(block["r_1"].iloc[0])
        assert abs(observed - expected) < 1e-12


def test_post_1330_bar_mutation_does_not_change_features(tmp_path: Path) -> None:
    paths = _fixtures(tmp_path)
    first, _ = _build(paths, limit=3)

    target_date = str(first["trade_date"].max())
    target_code = CODES[0]
    frame = pd.read_parquet(paths["store"] / f"{target_date[:7]}.parquet")
    mask = (
        (frame["code"] == target_code)
        & (frame["trade_date"] == target_date)
        & (frame["datetime"].dt.strftime("%H:%M") == "15:00")
    )
    assert mask.any()
    frame.loc[mask, "close"] = 999.0
    frame.loc[mask, "high"] = 999.0
    frame.loc[mask, "amount"] = frame.loc[mask, "amount"] * 1000.0
    frame.to_parquet(paths["store"] / f"{target_date[:7]}.parquet", index=False)

    second, _ = _build(paths, limit=3)
    assert len(first) == len(second)
    feature_columns = list(V7_FEATURES) + list(PANEL_COLUMNS)
    feature_columns = [name for name in dict.fromkeys(feature_columns) if name in first]
    pd.testing.assert_frame_equal(
        first[feature_columns].reset_index(drop=True),
        second[feature_columns].reset_index(drop=True),
        check_dtype=False,
    )


def test_unavailable_peer_group_is_nan_not_zero(tmp_path: Path) -> None:
    paths = _fixtures(tmp_path)
    panel, _ = _build(paths, limit=1)
    assert panel["peer_traction_1330"].isna().all()
    assert panel["ind_leader_spread_1330"].isna().all()
    assert panel["res_mom_20_5"].isna().all()


def test_add_neutralized_columns_requires_enough_rows(tmp_path: Path) -> None:
    paths = _fixtures(tmp_path)
    panel, _ = _build(paths, limit=3)
    neutral = add_neutralized_columns(panel)
    for name in V7_FEATURES:
        assert f"{name}_orth" in neutral.columns
        assert neutral[f"{name}_orth"].isna().all()
    # 原始特征不被改写。
    pd.testing.assert_series_equal(panel["vol_20d"], neutral["vol_20d"])
