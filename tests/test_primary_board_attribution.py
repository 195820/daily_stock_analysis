# -*- coding: utf-8 -*-
"""Node 7 主驱动板块归因纯函数单测。"""
from __future__ import annotations

import pytest

from src.got.node7.primary_board import (
    DRIFT_MARGIN,
    MAX_METRICS_STALE_DAYS,
    board_returns_from_ohlcv,
    dual_window_attribution,
    parse_secondary_driver_codes,
    resolve_board_code_by_name,
)


def test_manual_override_wins_and_secondary_top_two():
    metrics = {
        "880001": {"return_20d": 0.10, "return_60d": 0.10},
        "880002": {"return_20d": 0.30, "return_60d": 0.30},
        "880003": {"return_20d": 0.20, "return_60d": 0.20},
    }
    result = dual_window_attribution(
        ["880001", "880002", "880003"],
        metrics,
        manual_override=" 880001 ",
        current_primary="880002",
    )

    assert result["primary_board_code"] == result["primary"] == "880001"
    assert result["secondary_driver_codes"] == result["secondary"] == (
        "880002",
        "880003",
    )
    assert result["unknown_primary"] is False
    assert result["method"] == "manual_override"
    assert result["drift_detected"] is False
    assert result["drift_from"] is None and result["drift_to"] is None
    assert result["window_basis"] == "20d+60d"
    assert result["scores"] == {
        "880001": 0.0,
        "880002": 1.0,
        "880003": 0.5,
    }


def test_manual_override_without_metrics_still_wins():
    # 覆写必须 ∈ 个股 PIT 板块范围；范围内无指标也接受
    result = dual_window_attribution(
        ["880001"], {}, manual_override="880001"
    )
    assert result["primary_board_code"] == "880001"
    assert result["secondary_driver_codes"] == ()
    assert result["unknown_primary"] is False
    assert result["method"] == "manual_override"
    assert result["drift_detected"] is False

    # 越界覆写不得生效：无指标时回落 unknown_primary
    out_of_scope = dual_window_attribution(
        ["880001"], {}, manual_override="880999"
    )
    assert out_of_scope["primary_board_code"] is None
    assert out_of_scope["unknown_primary"] is True
    assert out_of_scope["method"] == "unknown_primary"
    assert out_of_scope["drift_detected"] is False

    # 越界覆写但有指标时回落双窗口归因
    metrics = {
        "880001": {"return_20d": 0.1, "return_60d": 0.2},
        "880002": {"return_20d": 0.2, "return_60d": 0.1},
    }
    fallback = dual_window_attribution(
        ["880001", "880002"], metrics, manual_override="880999"
    )
    assert fallback["primary_board_code"] == "880001"
    assert fallback["unknown_primary"] is False
    assert fallback["method"] == "dual_window"


def test_unknown_primary_when_no_eligible_metrics():
    metrics = {
        "880001": {"return_20d": None, "return_60d": float("nan")},
        "880002": {"return_20d": "bad"},
    }
    result = dual_window_attribution(["880001", "880002"], metrics)
    assert result["primary_board_code"] is None
    assert result["secondary_driver_codes"] == ()
    assert result["unknown_primary"] is True
    assert result["method"] == "unknown_primary"
    assert result["drift_detected"] is False
    assert result["scores"] == {}
    assert result["window_basis"] == "20d+60d"


def test_combined_two_window_selection_deterministic_tie_break():
    # 三只板块在两个窗口互有高低，合并后均为 0.5 → board_code 升序定主板块
    metrics = {
        "880001": {"return_20d": 0.10, "return_60d": 0.30},
        "880002": {"return_20d": 0.30, "return_60d": 0.10},
        "880003": {"return_20d": 0.20, "return_60d": 0.20},
    }
    result = dual_window_attribution(["880003", "880001", "880002"], metrics)
    assert result["primary_board_code"] == "880001"
    assert result["secondary_driver_codes"] == ("880002", "880003")
    assert result["scores"] == {
        "880001": 0.5,
        "880002": 0.5,
        "880003": 0.5,
    }
    assert result["method"] == "dual_window"

    # 非并列时按合并分位降序排名
    skewed = {
        "880001": {"return_20d": 0.10, "return_60d": 0.30},
        "880002": {"return_20d": 0.20, "return_60d": 0.10},
        "880003": {"return_20d": 0.05, "return_60d": 0.20},
    }
    skewed_result = dual_window_attribution(
        ["880003", "880001", "880002"], skewed
    )
    assert skewed_result["primary_board_code"] == "880001"
    assert skewed_result["secondary_driver_codes"] == ("880002", "880003")
    assert skewed_result["scores"] == {
        "880001": 0.75,
        "880002": 0.5,
        "880003": 0.25,
    }

    # 仅 20d 可用时仍按 20d 分位选；60d 缺失不拉低排序
    partial = {
        "880001": {"return_20d": 0.01},
        "880002": {"return_20d": 0.05},
    }
    partial_result = dual_window_attribution(["880001", "880002"], partial)
    assert partial_result["primary_board_code"] == "880002"
    assert partial_result["scores"] == {"880001": 0.0, "880002": 1.0}


def test_combined_window_average_beats_single_window():
    metrics = {
        "880001": {"return_20d": 0.40, "return_60d": 0.05},
        "880002": {"return_20d": 0.30, "return_60d": 0.30},
        "880003": {"return_20d": 0.10, "return_60d": 0.10},
    }
    result = dual_window_attribution(["880001", "880002", "880003"], metrics)
    # 880001: 20d=1.0, 60d=0.0 → 0.5；880002: 20d=0.5, 60d=1.0 → 0.75
    assert result["primary_board_code"] == "880002"
    assert result["scores"]["880002"] == pytest.approx(0.75)
    assert result["scores"]["880001"] == pytest.approx(0.5)


def test_drift_detection_threshold_and_no_drift_cases():
    metrics = {
        "880001": {"return_20d": 0.10, "return_60d": 0.10},
        "880002": {"return_20d": 0.30, "return_60d": 0.30},
    }
    drifted = dual_window_attribution(
        ["880001", "880002"], metrics, current_primary="880001"
    )
    assert drifted["primary_board_code"] == "880002"
    assert drifted["drift_detected"] is True
    assert drifted["drift_from"] == "880001"
    assert drifted["drift_to"] == "880002"

    # 当前已是主板块 → 不漂移
    same = dual_window_attribution(
        ["880001", "880002"], metrics, current_primary="880002"
    )
    assert same["drift_detected"] is False

    # 同分 tie-break 变更但分位差 0 < DRIFT_MARGIN → 不漂移
    tie_metrics = {
        "880001": {"return_20d": 0.10, "return_60d": 0.30},
        "880002": {"return_20d": 0.30, "return_60d": 0.10},
        "880003": {"return_20d": 0.20, "return_60d": 0.20},
    }
    tied = dual_window_attribution(
        ["880001", "880002", "880003"],
        tie_metrics,
        current_primary="880003",
    )
    assert tied["primary_board_code"] == "880001"
    assert tied["scores"]["880001"] - tied["scores"]["880003"] < DRIFT_MARGIN
    assert tied["drift_detected"] is False
    assert tied["drift_from"] is None and tied["drift_to"] is None


def test_parse_secondary_driver_codes_variants():
    assert parse_secondary_driver_codes(None) == ()
    assert parse_secondary_driver_codes("") == ()
    assert parse_secondary_driver_codes("[]") == ()
    assert parse_secondary_driver_codes('["880002", " 880001 ", "880002", ""]') == (
        "880002",
        "880001",
    )
    assert parse_secondary_driver_codes([" 880003 ", "880003", None]) == ("880003",)
    assert parse_secondary_driver_codes(("880004", " 880005")) == (
        "880004",
        "880005",
    )
    assert parse_secondary_driver_codes("{not json") == ()
    assert parse_secondary_driver_codes("880006, 880007, 880006") == (
        "880006",
        "880007",
    )


def test_resolve_board_code_by_name_aliases_and_normalization():
    name_to_code = {
        "半导体": "880101",
        "煤炭": "880301",
        "pcb": "880401",
    }
    assert resolve_board_code_by_name("半导体概念", name_to_code) == "880101"
    assert resolve_board_code_by_name(" 煤炭 ", name_to_code) == "880301"
    assert resolve_board_code_by_name("PCB概念", name_to_code) == "880401"
    assert resolve_board_code_by_name("未知板块", name_to_code) is None
    assert resolve_board_code_by_name(None, name_to_code) is None
    assert resolve_board_code_by_name("煤炭", {}) is None


def test_board_returns_no_future_unsorted_and_insufficient():
    history = {
        "880001": {
            "name": "unsorted",
            "dates": [
                "2026-01-03",
                "2026-01-01",
                "2026-01-02",
                "2026-01-04",
            ],
            "close": [4.0, 1.0, 2.0, 10.0],
        },
        "880002": {
            "name": "short",
            "dates": ["2026-01-01", "2026-01-02"],
            "close": [2.0, 3.0],
        },
        "880003": {"name": "missing", "dates": [], "close": []},
    }
    result = board_returns_from_ohlcv(
        history, as_of="2026-01-03", windows=(2, 3)
    )

    # 01-04 未来行被排除；排序后截至 01-03 为 [1,2,4] → 2 日收益 4/1-1=3
    assert result["880001"]["return_2d"] == pytest.approx(3.0)
    assert result["880001"]["return_3d"] is None
    # 数据不足
    assert result["880002"]["return_2d"] is None
    assert result["880003"]["return_2d"] is None
    assert result["880003"]["return_3d"] is None

    # 截止日早于全部数据 → 全部 None
    early = board_returns_from_ohlcv(history, as_of="2025-12-31", windows=(2,))
    assert early["880001"]["return_2d"] is None

    # 未给 as_of（None）时使用全部数据：01-04 为末日，前推 2 日为 01-02=2 → 10/2-1=4
    full = board_returns_from_ohlcv(history, as_of=None, windows=(2,))
    assert full["880001"]["return_2d"] == pytest.approx(4.0)


def test_dual_window_attribution_legacy_alias_field():
    result = dual_window_attribution(
        ["880101"],
        {"880101": {"return_20d": 0.1, "return_60d": 0.2}},
        existing_sector_name="半导体概念",
        name_to_code={"半导体": "880101"},
    )
    assert result["legacy_board_code"] == "880101"


def _stale_metrics_case_metrics():
    return {
        "880001": {"return_20d": 0.10, "return_60d": 0.10},
        "880002": {"return_20d": 0.30, "return_60d": 0.30},
        "880003": {"return_20d": 0.20, "return_60d": 0.20},
    }


def test_stale_metrics_downgrades_auto_primary_to_unknown_with_preview():
    result = dual_window_attribution(
        ["880001", "880002", "880003"],
        _stale_metrics_case_metrics(),
        current_primary="880001",
        existing_sector_name="半导体概念",
        name_to_code={"半导体": "880001"},
        as_of="2026-11-20",
        metrics_as_of="2026-11-09",
    )

    assert MAX_METRICS_STALE_DAYS == 10
    assert result["staleness_days"] == 11
    assert result["stale_metrics"] is True
    assert result["primary_board_code"] is None
    assert result["primary"] is None
    assert result["secondary_driver_codes"] == ()
    assert result["secondary"] == ()
    assert result["unknown_primary"] is True
    assert result["method"] == "stale_metrics"
    assert result["attribution_basis"] == "stale_cache"
    assert result["drift_detected"] is False
    assert result["drift_from"] is None and result["drift_to"] is None
    # 排名结果仅作为诊断预览，不进入主板块字段
    assert result["preview_primary_board_code"] == "880002"
    assert result["preview_secondary_driver_codes"] == ("880003", "880001")
    assert result["scores"] == {
        "880001": 0.0,
        "880002": 1.0,
        "880003": 0.5,
    }
    assert result["window_basis"] == "20d+60d"
    assert result["legacy_board_code"] == "880001"
    assert result["metrics_as_of"] == "2026-11-09"
    assert result["as_of"] == "2026-11-20"


def test_staleness_boundary_ten_days_not_stale_keeps_dual_window():
    result = dual_window_attribution(
        ["880001", "880002", "880003"],
        _stale_metrics_case_metrics(),
        as_of="2026-11-19",
        metrics_as_of="2026-11-09",
    )

    assert result["staleness_days"] == 10
    assert result["stale_metrics"] is False
    assert result["primary_board_code"] == "880002"
    assert result["secondary_driver_codes"] == ("880003", "880001")
    assert result["unknown_primary"] is False
    assert result["method"] == "dual_window"
    assert result["attribution_basis"] == "dual_window"
    assert result["preview_primary_board_code"] is None
    assert result["preview_secondary_driver_codes"] == ()

    # metrics_as_of 不早于 as_of 时滞后按 0 天、不陈旧
    future_metrics = dual_window_attribution(
        ["880001", "880002", "880003"],
        _stale_metrics_case_metrics(),
        as_of="2026-11-09",
        metrics_as_of="2026-11-19",
    )
    assert future_metrics["staleness_days"] == 0
    assert future_metrics["stale_metrics"] is False
    assert future_metrics["method"] == "dual_window"


def test_manual_override_in_board_codes_wins_even_when_metrics_stale():
    result = dual_window_attribution(
        ["880001", "880002", "880003"],
        _stale_metrics_case_metrics(),
        manual_override="880001",
        as_of="2026-11-20",
        metrics_as_of="2026-11-09",
    )

    assert result["primary_board_code"] == "880001"
    assert result["secondary_driver_codes"] == ("880002", "880003")
    assert result["unknown_primary"] is False
    assert result["method"] == "manual_override"
    assert result["attribution_basis"] == "manual_override"
    assert result["stale_metrics"] is True
    assert result["staleness_days"] == 11
    assert result["drift_detected"] is False
    assert result["preview_primary_board_code"] is None


def test_invalid_override_with_stale_metrics_falls_back_to_stale_metrics():
    result = dual_window_attribution(
        ["880001", "880002", "880003"],
        _stale_metrics_case_metrics(),
        manual_override="880999",
        as_of="2026-11-20",
        metrics_as_of="2026-11-09",
    )

    assert result["primary_board_code"] is None
    assert result["unknown_primary"] is True
    assert result["method"] == "stale_metrics"
    assert result["attribution_basis"] == "stale_cache"
    assert result["stale_metrics"] is True
    assert result["staleness_days"] == 11
    assert result["preview_primary_board_code"] == "880002"
    assert result["preview_secondary_driver_codes"] == ("880003", "880001")


def test_no_dates_provided_keeps_staleness_fields_empty_and_behavior():
    result = dual_window_attribution(
        ["880001", "880002", "880003"],
        _stale_metrics_case_metrics(),
    )

    assert result["primary_board_code"] == "880002"
    assert result["method"] == "dual_window"
    assert result["attribution_basis"] == "dual_window"
    assert result["stale_metrics"] is False
    assert result["staleness_days"] is None
    assert result["metrics_as_of"] is None
    assert result["as_of"] is None
    assert result["preview_primary_board_code"] is None
    assert result["preview_secondary_driver_codes"] == ()
