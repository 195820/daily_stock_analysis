# -*- coding: utf-8 -*-
"""Node 6 闸门消融审计的纯函数契约测试（不读归档、不跑全样本）。

覆盖：主线分桶互斥/优先级、埋伏否决归类、名字→代码解析、判定规则、
quiet8 赢家口径（阈值 + 单日暴涨排除）。
"""

from __future__ import annotations

from datetime import date

import pytest

from scripts.audit_node6_gate_ablation import (
    _build_day_sets,
    _quiet_winner,
    _resolve,
    _verdict,
    _veto_names,
)

NAME_INDEX = {name: f"88000{i}" for i, name in enumerate("ABCDEFGH", start=1)}


def _intel(
    name: str,
    *,
    role: str = "mainline",
    cls: str = "caution",
    sev: float = 0.0,
    comp: float = 60.0,
    reasoning: str = "",
) -> dict:
    return {
        "sector_name": name,
        "sector_code": "",
        "sector_role": role,
        "classification": cls,
        "overheat_severity": sev,
        "composite_score": comp,
        "reasoning": reasoning,
    }


def test_mainline_buckets_are_mutually_exclusive_with_priority():
    unified = {
        "confirmed_sectors": [
            _intel("A", cls="actionable", comp=70),
            # 过热优先于截断：sev>0.3 时即使 comp>=50 也进 overheat
            _intel("B", sev=0.35, comp=80),
            _intel("C", comp=55),
            _intel("D", comp=40),
            _intel("E", cls="exclude", comp=30),
        ]
    }
    sets = _build_day_sets(unified, NAME_INDEX)["sets"]
    assert sets["mainline/kept"] == {"880001": "A"}
    assert sets["mainline/overheat"] == {"880002": "B"}
    assert sets["mainline/truncation"] == {"880003": "C"}
    assert sets["mainline/low_score"] == {"880004": "D"}
    assert sets["mainline/hard_exclude"] == {"880005": "E"}


def test_boundary_values_stay_out_of_overheat():
    # sev==0.3 且 comp<50 → low_score；sev 恰为 0.3 不算过热
    unified = {"confirmed_sectors": [_intel("A", sev=0.3, comp=49.9)]}
    sets = _build_day_sets(unified, NAME_INDEX)["sets"]
    assert sets["mainline/overheat"] == {}
    assert sets["mainline/low_score"] == {"880001": "A"}


def test_ambush_buckets_split_pool_veto_and_unevaluated():
    unified = {
        "confirmed_sectors": [
            _intel("A", role="ambush"),
            _intel("B", role="ambush"),
            _intel("C", role="ambush"),
            _intel("D", role="ambush"),
            _intel("E", role="ambush", cls="actionable", reasoning="x [确定性提升: 催化] y"),
            _intel("F", role="ambush"),
            _intel("G", role="ambush"),
        ],
        "ambush_pool": [{"sector_name": "A"}],
        "ambush_veto_log": [
            "B: 吸筹观察 — 当日净流出 1.0 亿",
            "C: 防买顶否决 — 3 只个股上热榜（注意力已过高）",
            "D: 拥挤度黑名单（多只个股上热榜，来晚了）",
        ],
        "ambush_reservoir": [{"sector_name": "F", "reason": "no_catalyst"}],
    }
    built = _build_day_sets(unified, NAME_INDEX)
    sets = built["sets"]
    assert sets["ambush/pool"] == {"880001": "A"}
    assert sets["ambush/G4 accumulation"] == {"880002": "B"}
    assert sets["ambush/G2 anti-top"] == {"880003": "C"}
    assert sets["ambush/G3 crowded"] == {"880004": "D"}
    # 冻结桶 = 蓄水池 + 未准入其他；post-hoc 分解可分离
    assert sets["ambush/pool_admission"] == {"880006": "F", "880007": "G"}
    assert sets["ambush/reservoir"] == {"880006": "F"}
    assert sets["ambush/unadmitted_other"] == {"880007": "G"}
    assert built["ambush_artifacts_ok"] is True
    # 提升行不属于任何否决桶，但进入 promoted 臂
    assert sets["ambush/promoted"] == {"880005": "E"}


def test_pool_admission_excludes_pool_and_veto_names():
    unified = {
        "confirmed_sectors": [_intel("A", role="ambush"), _intel("B", role="ambush")],
        "ambush_pool": [],
        "ambush_veto_log": ["A: 吸筹观察 — 当日净流出 1.0 亿"],
    }
    built = _build_day_sets(unified, NAME_INDEX)
    sets = built["sets"]
    assert sets["ambush/pool_admission"] == {"880002": "B"}
    # caution 臂含被否决的 A（否决 ≠ 接受），但不含已入正式池的名字
    assert sets["ambush/caution"] == {"880001": "A", "880002": "B"}


def test_veto_tag_mapping_includes_g1_and_ignores_unknown():
    unified = {
        "ambush_veto_log": [
            "甲: ★★★利空否决 — 业绩暴雷",
            "乙: 防买顶否决 — 3 只个股上热榜（注意力已过高）",
            "丙: 拥挤度黑名单（多只个股上热榜，来晚了）",
            "丁: 吸筹观察 — 当日净流出 1.0 亿",
            "戊: 其它原因",
        ]
    }
    assert _veto_names(unified) == {
        "甲": "G1 negative",
        "乙": "G2 anti-top",
        "丙": "G3 crowded",
        "丁": "G4 accumulation",
    }


def test_resolve_reports_unresolved_names():
    rows = [{"name": "A"}, {"name": "不存在"}]
    resolved, unresolved = _resolve(rows, NAME_INDEX)
    assert resolved == {"880001": "A"}
    assert unresolved == ["不存在"]


@pytest.mark.parametrize(
    ("stats", "expected"),
    [
        ({"n_suppressed": 0, "n_paired_days": 0}, "inert"),
        ({"n_suppressed": 4, "n_paired_days": 20, "delta_ci95": [-1.0, -0.5]}, "insufficient_power"),
        ({"n_suppressed": 30, "n_paired_days": 9, "delta_ci95": [-1.0, -0.5]}, "insufficient_power"),
        ({"n_suppressed": 30, "n_paired_days": 20, "delta_ci95": [-1.0, -0.01]}, "protective"),
        ({"n_suppressed": 30, "n_paired_days": 20, "delta_ci95": [0.01, 1.0]}, "value_destroying"),
        ({"n_suppressed": 30, "n_paired_days": 20, "delta_ci95": [-0.5, 0.5]}, "null"),
    ],
)
def test_verdict_table(stats, expected):
    assert _verdict(stats) == expected


def _payload(closes: list[float], *, entry_open: float = 10.0) -> tuple[dict, dict]:
    dates = [f"2026-08-{10 + i:02d}" for i in range(len(closes))]
    entry = {
        "name": "X",
        "dates": dates,
        "open": [entry_open] * len(closes),
        "close": closes,
    }
    payload = {"880001": entry}
    index = {"880001": {d: i for i, d in enumerate(dates)}}
    return payload, index


def test_quiet_winner_requires_8pct_and_no_4pct_burst():
    # T+5 收盘 +10%，无单日 ≥4% 暴涨 → 赢家
    payload, index = _payload([10.0, 10.2, 10.4, 10.6, 10.8, 11.0])
    assert _quiet_winner(payload, index, "880001", date(2026, 8, 10), 5) is True

    # 窗口内单日 +5% → 排除
    payload, index = _payload([10.0, 10.1, 10.6, 10.7, 10.9, 11.0])
    assert _quiet_winner(payload, index, "880001", date(2026, 8, 10), 5) is False

    # 单日 +3.9%（<4%）且总收益 +10% → 仍算安静赢家
    payload, index = _payload([10.0, 10.39, 10.5, 10.7, 10.9, 11.0])
    assert _quiet_winner(payload, index, "880001", date(2026, 8, 10), 5) is True

    # 总收益 <8% → 不是赢家
    payload, index = _payload([10.0, 10.1, 10.2, 10.3, 10.4, 10.5])
    assert _quiet_winner(payload, index, "880001", date(2026, 8, 10), 5) is False


def test_quiet_winner_returns_false_without_forward_rows():
    payload, index = _payload([10.0, 10.1, 10.2])
    assert _quiet_winner(payload, index, "880001", date(2026, 8, 10), 5) is False
    assert _quiet_winner(payload, index, "999999", date(2026, 8, 10), 5) is False


def test_artifact_missing_day_is_flagged():
    # 早期 v2 日整段未落 ambush 产物：三件全空但存在 ambush 行 → 归档缺口
    unified = {
        "confirmed_sectors": [_intel("A", role="ambush", cls="actionable")],
        "ambush_pool": [],
        "ambush_veto_log": [],
        "ambush_reservoir": [],
    }
    built = _build_day_sets(unified, NAME_INDEX)
    assert built["ambush_artifacts_ok"] is False
    assert built["sets"]["ambush/pool"] == {}
    assert built["sets"]["ambush/pool_admission"] == {}


def test_nul_names_are_normalized_for_pool_matching():
    unified = {
        "confirmed_sectors": [_intel("A\x00", role="ambush", cls="actionable")],
        "ambush_pool": [{"sector_name": "A"}],
        "ambush_veto_log": [],
        "ambush_reservoir": [],
    }
    built = _build_day_sets(unified, NAME_INDEX)
    assert built["sets"]["ambush/pool"] == {"880001": "A"}
    assert built["sets"]["ambush/pool_admission"] == {}


def test_schema_era_v1_without_lane_hint_and_v2_with_it():
    v1 = {"confirmed_sectors": [_intel("A")]}
    v2 = {"confirmed_sectors": [{**_intel("A"), "lane_hint": "mainline"}]}
    assert _build_day_sets(v1, NAME_INDEX)["schema_era"] == "v1"
    assert _build_day_sets(v2, NAME_INDEX)["schema_era"] == "v2"
