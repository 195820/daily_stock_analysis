# -*- coding: utf-8 -*-
"""v2.1 debias audit invariants (deterministic synthetic data)."""

from __future__ import annotations

import math

import pandas as pd
import pytest

from scripts.census_node2_sector_tiers import (
    _concept_a2_protected,
    board_metrics,
    classify_con_day,
    classify_pair,
    concept_k_map,
    pair_metrics,
    split_universe,
)
from src.got.node2.defensive_supply import build_stock_hygiene


def _members() -> dict[str, dict]:
    return {
        "leaf_a": {
            "name": "叶级 A",
            "type": "industry_t",
            "codes": ["a", "b"],
            "join": {"key": "T0001"},
        },
        "leaf_b": {
            "name": "叶级 B",
            "type": "industry_t",
            "codes": ["c", "d"],
            "join": {"key": "T0002"},
        },
        "raw_parent": {
            "name": "父级",
            "type": "industry_t",
            "codes": ["a", "b", "c"],
            "join": {"key": "T00"},
        },
        "con_a": {
            "name": "概念 A",
            "type": "concept",
            "codes": ["a", "b", "c"],
            "join": {},
        },
        "con_b": {
            "name": "概念 B",
            "type": "concept",
            "codes": ["b", "c", "d"],
            "join": {},
        },
        "meta": {
            "name": "风格",
            "type": "style",
            "codes": ["a"],
            "join": {},
        },
    }


def _stocks() -> dict[str, dict]:
    rows = [
        ("a", True, False, 1.0e8, 10.0, 1.0e9),
        ("b", True, False, 2.0e8, 10.0, 1.0e9),
        ("c", True, False, 3.0e8, 10.0, 1.0e9),
        ("d", False, False, 4.0e8, 10.0, 1.0e9),  # healthy, but low rank
        ("e", False, True, 5.0e8, 10.0, 1.0e9),   # suspended
    ]
    return {
        code: {
            "code": code,
            "is_st": is_st,
            "is_suspended": suspended,
            "is_healthy_tradeable": healthy,
            "avg_amt_20d": amount,
            "close": close,
            "float_mv": float_mv,
        }
        for code, healthy, suspended, amount, close, float_mv in rows
        for is_st in [False]
    }


def test_universe_partition_and_unmapped() -> None:
    universe = split_universe(
        _members(),
        leaf_codes={"T0001", "T0002", "T00", "T0703", "T0805"},
    )
    assert set(universe["leaf_industry"]) == {"leaf_a", "leaf_b"}
    assert set(universe["raw_hierarchy"]) == {"raw_parent"}
    assert set(universe["concept_universe"]) == {"con_a", "con_b"}
    assert set(universe["excluded_meta"]) == {"meta"}
    assert universe["unmapped_codes"] == ["T0703", "T0805"]
    assert universe["partition"] == {
        "leaf_industry": 2,
        "raw_hierarchy": 1,
        "concept_universe": 2,
        "excluded_meta": 1,
        "total": 6,
    }


def test_concept_dilution_conservation() -> None:
    members = _members()
    stocks = _stocks()
    k_map = concept_k_map(members, ["con_a", "con_b"])
    total = 0.0
    for code in ("con_a", "con_b"):
        total += board_metrics(code, members, stocks, k_map=k_map)["eff_morning_amt_20d"]
    expected = sum(
        stocks[code]["avg_amt_20d"]
        for code in {"a", "b", "c", "d"}
    )
    assert total == pytest.approx(expected, rel=0, abs=1e-6)


def test_ratio_denominator_and_alias() -> None:
    members = _members()
    stocks = _stocks()
    row = board_metrics("leaf_a", members, stocks)
    # leaf_a = a(healthy), b(healthy) -> 2/2
    assert row["healthy_ratio_tradable"] == pytest.approx(1.0)
    assert row["healthy_ratio_all"] == pytest.approx(1.0)
    assert row["healthy_ratio"] == row["healthy_ratio_tradable"]

    # Use a board with ST/suspended to make the two denominators differ.
    members["leaf_a"]["codes"] = ["a", "d", "e"]
    row = board_metrics("leaf_a", members, stocks)
    assert row["tradable_constituent_count"] == 2  # a + d; e suspended
    assert row["healthy_ratio_tradable"] == pytest.approx(0.5)
    assert row["healthy_ratio_all"] == pytest.approx(1 / 3)
    assert row["healthy_ratio"] == row["healthy_ratio_tradable"]


def test_overlap_relation_classes() -> None:
    stocks = _stocks()
    parent = pair_metrics(["a", "b"], ["a", "b", "c"], stocks)
    synonym = pair_metrics(["a", "b", "c"], ["a", "b", "c"], stocks)
    cross = pair_metrics(["a", "b"], ["b", "c"], stocks)
    disjoint = pair_metrics(["a"], ["d"], stocks)
    assert classify_pair(parent) == "parent"
    assert classify_pair(synonym) == "synonym"
    assert classify_pair(cross) == "cross"
    assert classify_pair(disjoint) == "disjoint"


def test_con_b_is_strict_subset_of_con_0() -> None:
    members = _members()
    stocks = _stocks()
    sectors = {
        "con_a": {"tier": "active_core"},
        "con_b": {"tier": "dormant"},
    }
    k_map = concept_k_map(members, ["con_a", "con_b"])
    arms = classify_con_day(sectors, members, stocks, ["con_a", "con_b"], k_map)
    base = arms["Con-0"]["tiers"]
    arm_b = arms["Con-B"]["tiers"]
    assert {code for code, tier in arm_b.items() if tier == "active_core"} <= {
        code for code, tier in base.items() if tier == "active_core"
    }
    assert arms["Con-B"]["restored_dormant_count"] == 0


def test_con_a2_protection_truth_table() -> None:
    assert _concept_a2_protected(
        {
            "healthy_ratio_tradable": 0.76,
            "median_morning_amt_20d": 2.76e8,
            "eff_healthy_count": 3.64,
        }
    )
    assert _concept_a2_protected(
        {
            "healthy_ratio_tradable": 0.35,
            "median_morning_amt_20d": 0.50e8,
            "eff_healthy_count": 5.50,
        }
    )
    assert not _concept_a2_protected(
        {
            "healthy_ratio_tradable": 0.29,
            "median_morning_amt_20d": 2.00e8,
            "eff_healthy_count": 4.90,
        }
    )
    # A narrow concept with good ratio/liquidity but weak independent width
    # must not be protected by branch A alone (e.g. 电子纸-like).
    assert not _concept_a2_protected(
        {
            "healthy_ratio_tradable": 0.76,
            "median_morning_amt_20d": 2.76e8,
            "eff_healthy_count": 1.14,
        }
    )


def test_con_a2_keeps_protected_bottom_quantile_concept() -> None:
    members = {
        "con_a": {
            "name": "概念 A",
            "type": "concept",
            "codes": ["a", "b", "c", "d"],
            "join": {},
        },
        "con_b": {
            "name": "概念 B",
            "type": "concept",
            "codes": ["x"],
            "join": {},
        },
    }
    stocks = {
        code: {
            "code": code,
            "is_st": False,
            "is_suspended": False,
            "is_healthy_tradeable": True,
            "avg_amt_20d": amount,
            "close": 10.0,
            "float_mv": 1.0e9,
        }
        for code, amount in (
            ("a", 1.0e8),
            ("b", 1.0e8),
            ("c", 1.0e8),
            ("d", 1.0e8),
            ("x", 1.0e9),
        )
    }
    sectors = {
        "con_a": {"tier": "active_core"},
        "con_b": {"tier": "active_core"},
    }
    k_map = concept_k_map(members, ["con_a", "con_b"])
    arms = classify_con_day(sectors, members, stocks, ["con_a", "con_b"], k_map)
    assert arms["Con-A"]["tiers"]["con_a"] == "dormant"
    assert arms["Con-A2"]["tiers"]["con_a"] == "active_core"
    assert arms["Con-A2"]["restored_dormant_count"] == 0


def test_con_a2_zero_restore() -> None:
    members = _members()
    stocks = _stocks()
    sectors = {
        "con_a": {"tier": "active_core"},
        "con_b": {"tier": "dormant"},
    }
    k_map = concept_k_map(members, ["con_a", "con_b"])
    arms = classify_con_day(sectors, members, stocks, ["con_a", "con_b"], k_map)
    assert arms["Con-A2"]["tiers"]["con_b"] == "dormant"
    assert arms["Con-A2"]["restored_dormant_count"] == 0


def test_1330_no_future_leak() -> None:
    dates = ["2026-09-01", "2026-09-02"]
    rows = []
    for day in dates:
        for code, amount in (("a", 1.0e8), ("b", 2.0e8)):
            rows.append(
                {
                    "trade_date": day,
                    "code": code,
                    "name": code,
                    "close": 10.0,
                    "amount": amount,
                    "turnover": 1.0,
                    "vol_surge_ret_15d": -0.01,
                    "abn_turn_5_60": 1.0,
                    "vol_20d": 0.02,
                    "float_shares": 1.0e9,
                    "listed_days": 500.0,
                    "is_st": False,
                    "is_suspended": False,
                    "eligible": True,
                    "ret_1330": 0.0,
                }
            )
    base = pd.DataFrame(rows)
    future = base.copy()
    future = pd.concat(
        [
            future,
            pd.DataFrame(
                [
                    {
                        "trade_date": "2026-09-03",
                        "code": "a",
                        "name": "a",
                        "close": 9999.0,
                        "amount": 1.0e18,
                        "turnover": 999.0,
                        "vol_surge_ret_15d": -9.0,
                        "abn_turn_5_60": 999.0,
                        "vol_20d": 9.0,
                        "float_shares": 1.0e18,
                        "listed_days": 1.0,
                        "is_st": True,
                        "is_suspended": True,
                        "eligible": False,
                        "ret_1330": 0.99,
                    }
                ]
            ),
        ],
        ignore_index=True,
    )
    left = build_stock_hygiene(base, as_of="2026-09-02").to_dict("records")
    right = build_stock_hygiene(future, as_of="2026-09-02").to_dict("records")
    assert left == right
    assert all(math.isfinite(float(row["avg_amt_20d"])) for row in left)
