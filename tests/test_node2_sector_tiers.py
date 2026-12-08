# -*- coding: utf-8 -*-
"""Node 2 定稿 Ind-1+Con-A2 的确定性分级测试。"""

from __future__ import annotations

import json
from types import SimpleNamespace

from src.got.node2.engine import SectorAnalysisNode
from src.got.schemas import SectorDetail
from src.got.node2.sector_tiers import (
    TIER_ACTIVE,
    TIER_DORMANT,
    TIER_VETO,
    _concept_a2_protected,
    build_sector_tier_report,
    classify_con_a2,
    classify_ind1,
    concept_k_map,
    load_board_members_raw,
    load_leaf_industry_codes,
    split_universe,
)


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
            "codes": ["a", "b"],
            "join": {},
        },
        "con_b": {
            "name": "概念 B",
            "type": "concept",
            "codes": ["c", "d"],
            "join": {},
        },
        "meta": {"name": "风格", "type": "style", "codes": ["a"], "join": {}},
    }


def _stocks() -> dict[str, dict]:
    return {
        "a": {
            "code": "a",
            "is_st": False,
            "is_suspended": False,
            "is_healthy_tradeable": True,
            "avg_amt_20d": 1.0e8,
            "close": 10.0,
            "float_mv": 1.0e9,
        },
        "b": {
            "code": "b",
            "is_st": False,
            "is_suspended": False,
            "is_healthy_tradeable": True,
            "avg_amt_20d": 2.0e8,
            "close": 10.0,
            "float_mv": 1.0e9,
        },
        "c": {
            "code": "c",
            "is_st": False,
            "is_suspended": False,
            "is_healthy_tradeable": True,
            "avg_amt_20d": 3.0e8,
            "close": 10.0,
            "float_mv": 1.0e9,
        },
        "d": {
            "code": "d",
            "is_st": False,
            "is_suspended": False,
            "is_healthy_tradeable": True,
            "avg_amt_20d": 4.0e8,
            "close": 10.0,
            "float_mv": 1.0e9,
        },
    }


def _sectors() -> dict[str, dict]:
    return {
        code: {"code": code, "name": code, "tier": TIER_ACTIVE}
        for code in ("leaf_a", "leaf_b", "raw_parent", "con_a", "con_b", "meta")
    }


def test_universe_folds_leaf_industry_and_excludes_raw_meta() -> None:
    universe = split_universe(_members(), {"T0001", "T0002"})
    assert universe["partition"] == {
        "leaf_industry": 2,
        "raw_hierarchy": 1,
        "concept_universe": 2,
        "excluded_meta": 1,
        "total": 6,
    }
    assert set(universe["leaf_industry"]) == {"leaf_a", "leaf_b"}
    assert set(universe["raw_hierarchy"]) == {"raw_parent"}
    assert set(universe["excluded_meta"]) == {"meta"}


def test_ind1_cuts_leaf_industries_independently() -> None:
    universe = split_universe(_members(), {"T0001", "T0002"})
    arms = classify_ind1(
        _sectors(), _members(), _stocks(), universe["leaf_industry"].keys()
    )
    assert arms["counts"] == {"veto_shell": 0, "dormant": 1, "active_core": 1}
    assert arms["tiers"]["leaf_a"] == TIER_DORMANT
    assert arms["tiers"]["leaf_b"] == TIER_ACTIVE


def test_con_a2_zero_restore_keeps_con0_dormant() -> None:
    sectors = _sectors()
    sectors["con_a"]["tier"] = TIER_DORMANT
    arms = classify_con_a2(
        sectors,
        _members(),
        _stocks(),
        ["con_a", "con_b"],
        concept_k_map(_members(), ["con_a", "con_b"]),
    )
    assert arms["tiers"]["con_a"] == TIER_DORMANT
    assert arms["restored_dormant_count"] == 0


def test_con_a2_protection_predicate() -> None:
    # 高纯度保护：ratio .50 / median 2e8 / effH 3.6。
    assert _concept_a2_protected(
        {
            "healthy_ratio_tradable": 0.50,
            "median_morning_amt_20d": 2.0e8,
            "eff_healthy_count": 3.6,
        }
    )
    # 独立宽度保护：effH 5.0 / ratio .30。
    assert _concept_a2_protected(
        {
            "healthy_ratio_tradable": 0.30,
            "median_morning_amt_20d": 0.0,
            "eff_healthy_count": 5.0,
        }
    )
    assert not _concept_a2_protected(
        {
            "healthy_ratio_tradable": 0.29,
            "median_morning_amt_20d": 2.0e8,
            "eff_healthy_count": 3.0,
        }
    )


def test_report_combines_leaf_and_concept_only() -> None:
    report = build_sector_tier_report(
        _sectors(), _stocks(), _members(), {"T0001", "T0002"}
    )
    assert report.scheme == "ind1_cona2"
    assert report.counts == {"veto_shell": 0, "dormant": 2, "active_core": 2}
    assert len(report.active_codes) == 2
    assert len(report.downgraded_codes) == 1
    assert "raw_parent" not in report.tiers
    assert "meta" not in report.tiers


def test_metadata_loaders_preserve_join(tmp_path) -> None:
    members_path = tmp_path / "members.json"
    members_path.write_text(
        json.dumps(
            {
                "boards": {
                    "880001": {
                        "name": "叶级 A",
                        "type": "industry_t",
                        "codes": ["1"],
                        "join": {"key": "T0001"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    loaded = load_board_members_raw(members_path)
    assert loaded["880001"]["join"] == {"key": "T0001"}
    tdxhy = tmp_path / "tdxhy.cfg"
    tdxhy.write_text("1|0|T0001|叶级A\n2|0|T0002|叶级B\n", encoding="utf-8")
    assert load_leaf_industry_codes(tdxhy) == {"T0001", "T0002"}


def test_engine_applies_tier_scheme_and_marks_unclassified(monkeypatch, tmp_path) -> None:
    members_path = tmp_path / "members.json"
    members_path.write_text(
        json.dumps({"boards": _members()}, ensure_ascii=False), encoding="utf-8"
    )
    tdxhy = tmp_path / "tdxhy.cfg"
    tdxhy.write_text("1|0|T0001|叶级A\n2|0|T0002|叶级B\n", encoding="utf-8")
    monkeypatch.setenv("GOT_NODE2_TIER_SCHEME", "ind1_cona2")
    monkeypatch.setenv("GOT_NODE2_BOARD_MEMBERS", str(members_path))
    monkeypatch.setenv("GOT_NODE2_TDXHY", str(tdxhy))

    node = SectorAnalysisNode(use_mock=True)
    details = [
        SectorDetail(code=code, name=code, strength_score=50.0)
        for code in ("leaf_a", "leaf_b", "con_a", "con_b", "raw_parent")
    ]
    report = node._apply_sector_tier_scheme(
        details, SimpleNamespace(sectors=_sectors(), stocks=_stocks())
    )
    assert report is not None
    assert report.counts == {"veto_shell": 0, "dormant": 2, "active_core": 2}
    assert {d.code: d.supply_tier for d in details} == {
        "leaf_a": TIER_DORMANT,
        "leaf_b": TIER_ACTIVE,
        "con_a": TIER_DORMANT,
        "con_b": TIER_ACTIVE,
        "raw_parent": "unclassified",
    }

    monkeypatch.setenv("GOT_NODE2_TIER_SCHEME", "v2")
    assert node._apply_sector_tier_scheme(
        details, SimpleNamespace(sectors=_sectors(), stocks=_stocks())
    ) is None
