# -*- coding: utf-8 -*-
"""Node 2 factor × horizon 探针的契约测试（不跑全样本）。"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from scripts.audit_node2_factor_horizon import (
    FEATURE_KEYS,
    HORIZONS,
    _capacity_summary,
    _family_raw_at,
    block_len_for,
    capacity_ok,
    gate_family,
    theta_for,
)


def test_theta_scaling_is_frozen():
    expected = {
        5: 0.08,
        10: 0.1131,
        15: 0.1386,
        20: 0.16,
        40: 0.2263,
    }
    assert {h: theta_for(h) for h in HORIZONS} == expected


def test_gate_family_is_52_by_5_in_frozen_order():
    family = gate_family()
    assert len(FEATURE_KEYS) == 52
    assert len(family) == 52 * len(HORIZONS) == 260
    assert family[0] == (5, FEATURE_KEYS[0])
    assert family[-1] == (40, FEATURE_KEYS[-1])
    assert family[52] == (10, FEATURE_KEYS[0])


def test_block_len_is_horizon():
    assert {h: block_len_for(h) for h in HORIZONS} == {
        5: 5, 10: 10, 15: 15, 20: 20, 40: 40,
    }


def test_capacity_mask_excludes_zero_and_overflow():
    assert not capacity_ok(0, 30)
    assert capacity_ok(1, 30)
    assert capacity_ok(30, 30)
    assert not capacity_ok(31, 30)


def test_capacity_summary_handles_all_zero_population():
    summary = _capacity_summary(
        [("2026-01-01", 0), ("2026-01-02", 0)],
        train_days={"2026-01-01"},
        oos_days={"2026-01-02"},
        k=30,
    )
    assert summary["capacity_days"] == 0
    assert summary["zero_days"] == 2
    assert summary["mean_upper_bound"] is None


def _entry(n: int, offset: float = 0.0) -> dict:
    idx = np.arange(n, dtype=float)
    close = 100.0 + 0.05 * idx + offset + 4.0 * np.sin(idx / 9.0)
    up = np.clip(20.0 + 6.0 * np.sin(idx / 6.0), 1, 50)
    down = np.clip(20.0 - 6.0 * np.sin(idx / 6.0), 1, 50)
    return {
        "name": "测试板块",
        "dates": [
            (date(2026, 1, 1) + timedelta(days=i)).isoformat()
            for i in range(n)
        ],
        "close": close.tolist(),
        "up_count": up.tolist(),
        "down_count": down.tolist(),
    }


def test_family_raw_does_not_use_future_rows():
    n = 40
    payload = {f"S{i}": _entry(n, offset=i * 0.2) for i in range(5)}
    indices = {
        code: {d: i for i, d in enumerate(entry["dates"])}
        for code, entry in payload.items()
    }
    iso = payload["S0"]["dates"][25]
    family = {code: "测试族" for code in payload}
    before = _family_raw_at(payload, indices, iso, sorted(payload), family)
    mutated = {
        code: {
            **entry,
            "close": [
                v * 3.0 if i > 25 else v
                for i, v in enumerate(entry["close"])
            ],
            "up_count": [
                v + 10 if i > 25 else v
                for i, v in enumerate(entry["up_count"])
            ],
            "down_count": [
                v + 10 if i > 25 else v
                for i, v in enumerate(entry["down_count"])
            ],
        }
        for code, entry in payload.items()
    }
    after = _family_raw_at(mutated, indices, iso, sorted(mutated), family)
    for key in before:
        assert before[key] == pytest.approx(after[key])
