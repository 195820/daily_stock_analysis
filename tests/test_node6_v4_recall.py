# -*- coding: utf-8 -*-
"""Node 6 v4 召回层（`src/got/node6/recall.py`）纯函数单测：零网络、零 LLM。"""

from __future__ import annotations

import json

import pytest

from src.got.node6.recall import (
    Row,
    build_rows,
    catalyst_pct_of,
    compute_recalls,
    fold_to_cap,
    ma60_bias_pct,
    map_flows_to_codes,
    parse_relations,
    t2_capital_nominees,
    t2_zscore_nominees,
)


def _row(
    code: str,
    *,
    family: str = "其他",
    capital_pct: float = 0.0,
    catalyst_pct: float = 0.0,
    sources: list[str] | None = None,
) -> Row:
    return Row(
        code=code,
        name=code,
        sources=list(sources or ["llm"]),
        family=family,
        capital_pct=capital_pct,
        catalyst_pct=catalyst_pct,
    )


def test_fold_to_cap_family_and_cap_trim():
    """135 行 = 3 个非「其他」家族各 25 + 60 行「其他」→ 60 行、每家族 ≤2。"""
    rows: list[Row] = []
    families = ("F1", "F2", "F3")
    index = 0
    # 分数严格递减：家族行全部排在「其他」之前
    for family in families:
        for i in range(25):
            rows.append(
                _row(
                    f"{family}-{i:02d}",
                    family=family,
                    capital_pct=1.0 - index * 0.001,
                    sources=[f"s{j}" for j in range(1 + index % 3)],
                )
            )
            index += 1
    for i in range(60):
        rows.append(
            _row(
                f"OTHER-{i:02d}",
                capital_pct=1.0 - index * 0.001,
                sources=[f"s{j}" for j in range(1 + index % 3)],
            )
        )
        index += 1

    assert len(rows) == 135

    folded, counters = fold_to_cap(rows, cap=60, family_cap=2)

    assert len(folded) == 60
    for family in families:
        assert sum(1 for row in folded if row.family == family) <= 2
    assert counters == {"family_trimmed": 69, "cap_trimmed": 6}
    # 分数严格递减：家族行先占 6 席（每族 2），其余 54 席给「其他」前 54 行。
    expected = [
        "F1-00", "F1-01", "F2-00", "F2-01", "F3-00", "F3-01",
        *[f"OTHER-{i:02d}" for i in range(54)],
    ]
    assert [row.code for row in folded] == expected


def test_parse_relations_drops_board_and_evidence_without_raise():
    universe = {"880491": {"code": "880491", "name": "半导体"}}
    closure = {"ev_ok"}
    raw = json.dumps(
        {
            "relations": [
                {
                    "event_id": "ev_1",
                    "board_code": "880491",
                    "strength": 0.6,
                    "direction": "positive",
                    "confidence": 0.8,
                    "propagation_path": ["公司A", "半导体"],
                    "evidence_ids": ["ev_ok"],
                },
                {
                    "event_id": "ev_2",
                    "board_code": "000000",
                    "strength": 0.7,
                    "direction": "positive",
                    "confidence": 0.7,
                    "propagation_path": ["公司B", "未知板块"],
                    "evidence_ids": ["ev_ok"],
                },
                {
                    "event_id": "ev_3",
                    "board_code": "880491",
                    "strength": 0.5,
                    "direction": "positive",
                    "confidence": 0.9,
                    "propagation_path": ["公司C", "半导体"],
                    "evidence_ids": ["ev_x"],
                },
            ]
        },
        ensure_ascii=False,
    )

    relations, counters = parse_relations(raw, universe, closure)

    assert len(relations) == 1
    assert relations[0]["event_id"] == "ev_1"
    assert relations[0]["board_code"] == "880491"
    assert counters == {
        "board_total": 3,
        "board_dropped": 1,
        "evidence_dropped": 1,
        "n_out": 1,
    }


def test_t2_capital_nominees_maps_and_filters():
    universe = {"880491": {"code": "880491", "name": "半导体"}}
    sector_flow = {
        "sector_flow_all_3d": {"半导体": 5.0, "半导体概念": 9.0, "融资融券": 999.0},
        "sector_flow_all": {},
    }

    nominees, counters = t2_capital_nominees(sector_flow, universe)

    assert nominees == {"880491": 9.0}
    assert counters["n_channel_dropped"] == 1
    assert counters["capital_fallback"] is False
    assert "融资融券" not in nominees


def test_catalyst_pct_midpoint_rank_and_zero_default():
    universe = {code: {"code": code, "name": code} for code in ("A", "B", "C", "D")}
    relations = [
        {
            "event_id": "ev_a",
            "board_code": "A",
            "strength": 0.6,
            "direction": "positive",
            "confidence": 0.6,
            "propagation_path": ["x", "A"],
            "evidence_ids": ["ev_ok"],
        },
        {
            "event_id": "ev_b",
            "board_code": "B",
            "strength": 0.9,
            "direction": "positive",
            "confidence": 0.9,
            "propagation_path": ["y", "B"],
            "evidence_ids": ["ev_ok"],
        },
        {
            "event_id": "ev_c",
            "board_code": "C",
            "strength": 0.2,
            "direction": "positive",
            "confidence": 0.5,
            "propagation_path": ["z", "C"],
            "evidence_ids": ["ev_ok"],
        },
    ]

    pcts = catalyst_pct_of(universe, relations)

    # 中点口径 (k+0.5)/n：C < A < B
    assert pcts["A"] == pytest.approx(0.5)
    assert pcts["B"] == pytest.approx(2.5 / 3)
    assert pcts["C"] == pytest.approx(0.5 / 3)
    assert pcts["D"] == 0.0

    rows = build_rows(
        universe,
        {code: ["llm"] for code in universe},
        {},
        relations,
        [],
    )
    by_code = {row.code: row for row in rows}
    assert by_code["A"].r_score > by_code["D"].r_score
    assert by_code["B"].r_score > by_code["D"].r_score
    assert by_code["C"].r_score > by_code["D"].r_score


def test_compute_recalls_basic():
    labels = {f"L{i:03d}" for i in range(30)}
    hits = {f"L{i:03d}" for i in range(18)}
    folded = sorted(hits) + [f"X{i:03d}" for i in range(42)]
    raw = [Row(code=code, name=code) for code in folded]

    assert len(folded) == 60
    assert compute_recalls(folded, raw, labels) == {
        "recall_cap60": 0.6,
        "recall_raw": 0.6,
    }
    assert compute_recalls(folded, folded, set()) == {
        "recall_cap60": None,
        "recall_raw": None,
    }


class _FakeResolver:
    """仅解析给定映射的假 resolver（`IdentityIndex` 级联第 3 步）。"""

    def __init__(self, mapping: dict[str, str]) -> None:
        self.mapping = dict(mapping)

    def resolve_with_kind(self, name: str) -> tuple[str, str]:
        return self.mapping.get(name, ""), "concept"


def test_map_flows_to_codes_resolver_boosts_match():
    universe = {"880491": {"code": "880491", "name": "半导体"}}
    # 「东财半导体」无法由精确/别名解析，只能由 resolver 解到 canonical 名「半导体」
    flows = {"半导体概念": 1.0, "东财半导体": 9.0}

    by_code, counters = map_flows_to_codes(
        flows, universe, resolver=_FakeResolver({"东财半导体": "半导体"})
    )

    assert by_code == {"880491": 9.0}
    assert counters["n_resolver_matched"] == 1
    assert counters["n_flow_keys"] == 2


def _history(days: int, payload: dict[str, float]) -> list[dict[str, float]]:
    return [dict(payload) for _ in range(days)]


def test_t2_zscore_nominees_small_board_beats_large():
    universe = {
        "A": {"code": "A", "name": "板块A"},
        "B": {"code": "B", "name": "板块B"},
    }
    history: list[dict[str, float]] = []
    for i in range(20):
        small = 0.1 if i % 2 == 0 else -0.1
        large = 55.0 if i % 2 == 0 else 45.0
        history.append({"板块A": small, "板块B": large})
    today = {"板块A": 3.0, "板块B": 55.0}

    nominees, counters = t2_zscore_nominees(today, history, universe)

    assert list(nominees)[0] == "A"
    assert nominees["A"] > nominees["B"]
    assert counters["t2_mode"] == "zscore"
    assert counters["n_history_days"] == 20
    assert counters["n_zscore_ok"] == 2
    assert counters["n_flow_matched"] == 2


def test_t2_zscore_nominees_fallback_abs():
    universe = {
        "A": {"code": "A", "name": "板块A"},
        "B": {"code": "B", "name": "板块B"},
    }
    history = _history(10, {"板块A": 0.0, "板块B": 50.0})
    today = {"板块A": 3.0, "板块B": 55.0}

    nominees, counters = t2_zscore_nominees(today, history, universe, top_k=40)

    assert counters["t2_mode"] == "abs"
    assert counters["n_history_days"] == 10
    assert nominees == {"B": 55.0, "A": 3.0}


def test_t2_zscore_zero_var_excluded():
    universe = {"A": {"code": "A", "name": "板块A"}}
    history = _history(20, {"板块A": 5.0})

    nominees, counters = t2_zscore_nominees({"板块A": 6.0}, history, universe)

    assert nominees == {}
    assert counters["n_zero_var"] == 1
    assert counters["t2_mode"] == "zscore"


def test_ma60_bias_pct():
    from datetime import date, timedelta

    end = date(2026, 10, 30)
    dates = [(end - timedelta(days=59 - i)).isoformat() for i in range(60)]

    cache = {
        "UP": {"dates": dates, "close": [10.0 + i * 0.2 for i in range(60)]},
        "FLAT": {"dates": dates, "close": [10.0] * 60},
        "SHORT": {"dates": dates[-59:], "close": [10.0] * 59},
    }

    pct = ma60_bias_pct(cache, dates[-1])

    assert pct["UP"] > 0.5
    assert pct["FLAT"] < 0.5
    assert "SHORT" not in pct
