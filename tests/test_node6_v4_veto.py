# -*- coding: utf-8 -*-
"""Node 6 v4 否决层单测（`apply_vetoes`，B 段门禁 2 的纯函数口径）。

覆盖四键（stale / invalid_data / extreme_overheat / negative_catalyst）与
`active` 门控；`extreme_overheat` 读当日 `ma60_bias` 截面分位 `overheat_pct`。
"""

from __future__ import annotations

import pytest

from src.got.node6.recall import VETO_KEYS, Row, apply_vetoes

DATE = "2026-11-18"
UNIVERSE = {"X": {"code": "X", "name": "X"}}


def _row(code: str) -> Row:
    return Row(
        code=code,
        name=code,
        sources=["llm"],
        family="其他",
        capital_pct=0.5,
        catalyst_pct=0.0,
    )


def _cache(code: str, *, date: str = DATE, close: float = 10.0) -> dict:
    return {code: {"dates": [date], "close": [close]}}


def test_stale_only() -> None:
    rows = [_row("X")]
    kept, veto_by_key, veto_keys = apply_vetoes(
        rows,
        UNIVERSE,
        _cache("X"),
        DATE,
        [],
        active=set(VETO_KEYS),
        features_by_code={"X": {"lifecycle": {"days_since_launch": 25}}},
    )

    assert kept == []
    assert veto_by_key == {"stale": 1}
    assert veto_keys == {"X": ["stale"]}


def test_extreme_overheat() -> None:
    rows = [_row("X")]
    kept, veto_by_key, veto_keys = apply_vetoes(
        rows,
        UNIVERSE,
        _cache("X"),
        DATE,
        [],
        active=set(VETO_KEYS),
        overheat_pct={"X": 0.95},
        overheat_pct_limit=0.90,
        features_by_code={"X": {"lifecycle": {"days_since_launch": 5}}},
    )

    assert kept == []
    assert veto_by_key == {"extreme_overheat": 1}
    assert veto_keys == {"X": ["extreme_overheat"]}

    kept_cool, veto_cool, keys_cool = apply_vetoes(
        rows,
        UNIVERSE,
        _cache("X"),
        DATE,
        [],
        active=set(VETO_KEYS),
        overheat_pct={"X": 0.5},
        overheat_pct_limit=0.90,
        features_by_code={"X": {"lifecycle": {"days_since_launch": 5}}},
    )

    assert kept_cool == rows
    assert veto_cool == {}
    assert keys_cool == {}


def test_negative_catalyst() -> None:
    rows = [_row("X")]
    kept, veto_by_key, veto_keys = apply_vetoes(
        rows,
        UNIVERSE,
        _cache("X"),
        DATE,
        [{"board_code": "X", "direction": "negative", "confidence": 0.6}],
        active=set(VETO_KEYS),
        features_by_code={"X": {"lifecycle": {"days_since_launch": 5}}},
    )

    assert kept == []
    assert veto_by_key == {"negative_catalyst": 1}
    assert veto_keys == {"X": ["negative_catalyst"]}


def test_invalid_data() -> None:
    rows = [_row("X")]
    kept, veto_by_key, veto_keys = apply_vetoes(
        rows,
        UNIVERSE,
        {"X": {"dates": ["2026-11-17"], "close": [10.0]}},
        DATE,
        [],
        active={"invalid_data"},
        features_by_code={"X": {"lifecycle": {"days_since_launch": 5}}},
    )

    assert kept == []
    assert veto_by_key == {"invalid_data": 1}
    assert veto_keys == {"X": ["invalid_data"]}


def test_active_gate() -> None:
    rows = [_row("X")]
    features_by_code = {"X": {"lifecycle": {"days_since_launch": 25}}}

    kept, veto_by_key, _keys = apply_vetoes(
        rows,
        UNIVERSE,
        _cache("X"),
        DATE,
        [],
        active={"stale"},
        overheat_pct={"X": 0.99},
        features_by_code=features_by_code,
    )

    assert kept == []
    assert veto_by_key == {"stale": 1}

    kept_none, veto_none, keys_none = apply_vetoes(
        rows,
        UNIVERSE,
        _cache("X"),
        DATE,
        [],
        active=set(),
        overheat_pct={"X": 0.99},
        features_by_code=features_by_code,
    )

    assert kept_none == rows
    assert veto_none == {}
    assert keys_none == {}
