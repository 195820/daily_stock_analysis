# -*- coding: utf-8 -*-
"""Node 2 板块 13:30 加权涨跌幅（board_day_change_pct）单测。

覆盖：
* 流通市值加权涨跌幅精确口径与覆盖率；
* ret_1330 缺失时返回 None / 部分覆盖率；
* build_defensive_supply meta 的 resolved / coverage 字段；
* 快照 JSON 读写保留板块字段与 meta；
* 既有板块行键无回归。
"""

from __future__ import annotations

import math

import pandas as pd
import pytest

from src.got.node2.defensive_supply import (
    DefensiveSupply,
    build_defensive_supply,
    build_sector_supply_table,
    load_supply_snapshot,
    save_supply_snapshot,
)

AS_OF = "2026-12-22"

MEMBERS = {
    "880001": {"name": "甲板块", "type": "industry_t", "codes": ["000001", "000002", "000003"]},
    "880002": {"name": "乙板块", "type": "concept_t", "codes": ["000004", "000005"]},
}


def _stock(
    *,
    float_mv: float | None,
    ret_1330: float | None,
    amount: float = 100.0e6,
    close: float = 10.0,
) -> dict:
    return {
        "amount": amount,
        "close": close,
        "float_mv": float_mv,
        "ret_1330": ret_1330,
        "is_healthy_tradeable": True,
        "pct_abn_turn": 0.50,
        "pct_neg_surge": 0.50,
    }


def test_weighted_board_day_change_exact() -> None:
    stocks = {
        "000001": _stock(float_mv=100.0e9, ret_1330=0.10),
        "000002": _stock(float_mv=300.0e9, ret_1330=-0.02),
        # 市值为 0 的成分不进入分子/分母。
        "000003": _stock(float_mv=0.0, ret_1330=0.50),
        "000004": _stock(float_mv=200.0e9, ret_1330=0.03),
        "000005": _stock(float_mv=200.0e9, ret_1330=0.01),
    }
    table = build_sector_supply_table(stocks, MEMBERS, as_of=AS_OF)

    first = table["880001"]
    expected_pct = round((100.0e9 * 0.10 + 300.0e9 * -0.02) / 400.0e9 * 100.0, 4)
    assert first["board_day_change_pct"] == expected_pct == 1.0
    assert first["board_day_change_coverage"] == 1.0

    second = table["880002"]
    assert second["board_day_change_pct"] == pytest.approx(2.0)
    assert second["board_day_change_coverage"] == 1.0


def test_missing_ret_1330_partial_and_none() -> None:
    stocks = {
        "000001": _stock(float_mv=100.0e9, ret_1330=0.02),
        "000002": _stock(float_mv=300.0e9, ret_1330=None),
        "000003": _stock(float_mv=100.0e9, ret_1330=math.nan),
        "000004": _stock(float_mv=50.0e9, ret_1330=None),
        "000005": _stock(float_mv=0.0, ret_1330=None),
    }
    table = build_sector_supply_table(stocks, MEMBERS, as_of=AS_OF)

    partial = table["880001"]
    # 全正流通市值 500 为分母：仅 100 的 2% 有效 → 0.4%；有效覆盖 100 / 500 = 0.2
    assert partial["board_day_change_pct"] == pytest.approx(0.4)
    assert partial["board_day_change_coverage"] == 0.2

    missing = table["880002"]
    assert missing["board_day_change_pct"] is None
    assert missing["board_day_change_coverage"] == 0.0


def test_sector_row_preserves_existing_keys() -> None:
    stocks = {
        "000001": _stock(float_mv=100.0e9, ret_1330=0.02),
        "000002": _stock(float_mv=300.0e9, ret_1330=-0.01),
        "000003": _stock(float_mv=100.0e9, ret_1330=0.0),
        "000004": _stock(float_mv=50.0e9, ret_1330=0.01),
        "000005": _stock(float_mv=50.0e9, ret_1330=-0.01),
    }
    table = build_sector_supply_table(stocks, MEMBERS, as_of=AS_OF)
    row = table["880001"]
    for key in (
        "code",
        "name",
        "type",
        "n_members",
        "valid_close_count",
        "healthy_tradeable_count",
        "tier",
        "invalid_data",
        "turnover_share",
        "turnover_share_20d",
        "turnover_share_history_days",
        "turnover_share_pct60",
        "distribution_risk",
        "distribution_risk_weighted",
        "distribution_risk_basis",
        "soft_downgrade",
        "crowded_divergence",
        "capital_missing",
        "zscore_20d",
        "streak_days",
        "semantic_card",
        "hard_reasons",
        "semantic_reasons",
        "ma60_position",
        "ma60_bias",
        "ma60_bias_pct",
        "board_day_change_pct",
        "board_day_change_coverage",
    ):
        assert key in row, f"missing sector key: {key}"
    assert row["code"] == "880001"
    assert row["n_members"] == 3
    assert row["tier"] in {"active_core", "dormant"}


def _panel() -> pd.DataFrame:
    dates = ["2026-12-21", AS_OF]
    profiles = {
        "000001": {"shares": 100.0, "ret": 0.02, "close": 10.0},
        "000002": {"shares": 300.0, "ret": None, "close": 10.0},
        "000003": {"shares": 200.0, "ret": None, "close": 10.0},
    }
    rows: list[dict] = []
    for day in dates:
        for code, profile in profiles.items():
            rows.append(
                {
                    "trade_date": day,
                    "code": code,
                    "name": code,
                    "close": profile["close"],
                    "amount": 200.0e6,
                    "turnover": 1.0,
                    "vol_surge_ret_15d": 0.01,
                    "abn_turn_5_60": 1.0,
                    "vol_20d": 0.02,
                    "float_shares": profile["shares"],
                    "listed_days": 500.0,
                    "is_st": False,
                    "is_suspended": False,
                    "eligible": True,
                    "ret_1330": profile["ret"] if day == AS_OF else 0.0,
                }
            )
    return pd.DataFrame(rows)


def test_build_defensive_supply_meta_and_snapshot_roundtrip(tmp_path) -> None:
    members = {
        "880001": {"name": "甲板块", "type": "industry_t", "codes": ["000001", "000002"]},
        "880002": {"name": "乙板块", "type": "concept_t", "codes": ["000003"]},
    }
    supply = build_defensive_supply(
        _panel(), members, as_of=AS_OF, history_days=60, xdxr_path=tmp_path / "missing.json"
    )

    meta = supply.meta
    assert meta["board_day_change_resolved"] == 1
    assert meta["board_day_change_coverage"] == 0.5
    # 既有 meta 键保留。
    for key in (
        "as_of",
        "module",
        "version",
        "status",
        "history_days",
        "n_stocks",
        "n_sectors",
        "n_boards",
        "tier_counts",
        "flow_metrics_missing",
        "board_flow_history_source",
        "board_position_source",
        "ma60_position_resolved",
        "ma60_position_coverage",
        "panel_gap_detected",
        "vol_surge_basis",
        "vol_surge_resolved",
    ):
        assert key in meta, f"missing meta key: {key}"

    first = supply.sectors["880001"]
    # 000001 市值 1000 * 0.02，000002 市值 3000 缺 ret -> 全正市值 4000 加权 0.5%，覆盖 0.25
    assert first["board_day_change_pct"] == pytest.approx(0.5)
    assert first["board_day_change_coverage"] == 0.25
    assert supply.sectors["880002"]["board_day_change_pct"] is None
    assert supply.sectors["880002"]["board_day_change_coverage"] == 0.0

    directory = tmp_path / "defensive_supply"
    path = save_supply_snapshot(supply, directory)
    loaded = load_supply_snapshot(AS_OF, base_dir=directory)
    assert loaded is not None
    assert str(path).endswith(f"{AS_OF}.json")
    assert loaded.meta["board_day_change_resolved"] == 1
    assert loaded.meta["board_day_change_coverage"] == 0.5
    assert loaded.sectors["880001"]["board_day_change_pct"] == pytest.approx(0.5)
    assert loaded.sectors["880001"]["board_day_change_coverage"] == 0.25
    assert loaded.sectors["880002"]["board_day_change_pct"] is None
    assert loaded.sectors["880002"]["board_day_change_coverage"] == 0.0
    assert loaded.sectors["880001"]["code"] == "880001"
    assert loaded.to_dict()["meta"]["board_day_change_resolved"] == 1


def test_empty_sector_table_meta_defaults() -> None:
    supply = build_defensive_supply(
        _panel().iloc[0:0], {}, as_of=AS_OF, history_days=60
    )
    assert supply.meta["board_day_change_resolved"] == 0
    assert supply.meta["board_day_change_coverage"] == 0.0
