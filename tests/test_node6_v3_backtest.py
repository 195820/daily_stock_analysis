# -*- coding: utf-8 -*-
"""Phase 3：v3 预注册回测原语（无前视/符号/覆盖率掩码/N 网格）。"""

from __future__ import annotations

import importlib.util
from datetime import date, timedelta
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit_node6_v3_design.py"
spec = importlib.util.spec_from_file_location("audit_node6_v3_design", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def _cache(n_days: int = 65, boards: int = 4) -> dict:
    start = date(2026, 1, 1)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(n_days)]
    payload = {}
    for b in range(boards):
        closes = [100.0 + b + i * 0.5 for i in range(n_days)]
        opens = [c - 0.2 for c in closes]
        payload[f"B{b}"] = {
            "name": f"板块{b}", "dates": dates,
            "open": opens, "close": closes,
            "high": closes, "low": closes, "volume": [1.0] * n_days,
        }
    return payload


def test_forward_uses_next_open_and_horizon_close():
    book = mod.PriceBook(_cache())
    day = book.dates[10]
    expected = book.boards["B0"]["close"][15] / book.boards["B0"]["open"][11] - 1
    assert book.forward("B0", day, 5) == pytest.approx(expected)
    assert book.forward("B0", book.dates[-1], 5) is None


def test_ma60_ignores_future_values():
    payload = _cache()
    book = mod.PriceBook(payload)
    day = book.dates[60]
    base = book.ma60_bias("B0", day)
    payload["B0"]["close"][61:] = [9999.0] * (len(payload["B0"]["close"]) - 61)
    book2 = mod.PriceBook(payload)
    assert book2.ma60_bias("B0", day) == pytest.approx(base)


def test_verdict_categories():
    assert mod._verdict({"n_days": 20, "effective_days": 10, "ci95": [-0.02, -0.01]}) == "protective"
    assert mod._verdict({"n_days": 20, "effective_days": 10, "ci95": [0.01, 0.02]}) == "harmful"
    assert mod._verdict({"n_days": 20, "effective_days": 10, "ci95": [-0.01, 0.02]}) == "null"
    assert mod._verdict({"n_days": 3, "effective_days": 1, "ci95": [-0.01, -0.005]}) == "insufficient_power"


def test_coverage_mask_threshold():
    assert mod._coverage_ok(0.6) is True
    assert mod._coverage_ok(0.59) is False
    assert mod._coverage_ok(0.0) is False


def test_veto_keys_from_archive_row():
    log = "半导体: ★★★利空否决 — x | 白酒: 拥挤度黑名单"
    keys = mod._veto_keys_for_row(
        {"overheat_severity": 0.5, "classification": "exclude",
         "lifecycle": {"data_status": "unknown"}},
        "半导体", log,
    )
    assert "overheat_admission" in keys
    assert "hard_exclude" in keys
    assert "g1_negative_catalyst" in keys
    assert "invalid_data_or_suspended" in keys
    assert "crowded_blacklist" not in keys  # 名字不匹配


def test_stage_n_smoke_uses_shortlist_and_marginal():
    book = mod.PriceBook(_cache(boards=25))
    out = mod.stage_n(book)
    assert out["data"]["boards"] == 25
    h5 = out["horizons"]["h5"]
    assert "top_n" in h5 and "marginal_pick" in h5 and "marginal_grid" in h5
    assert set(h5["top_n"]) == {str(n) for n in mod.N_GRID}
    assert h5["shortlist"]["n_days"] > 0
