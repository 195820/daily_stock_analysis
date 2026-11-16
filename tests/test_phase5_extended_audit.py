# -*- coding: utf-8 -*-
"""Phase 5 扩史审计：每板日期索引对齐（短史板块不得错位）。"""
from __future__ import annotations

from datetime import date, timedelta

from scripts.phase5_extended_audit import _features_at, _board_indices


def _entry(name: str, start: date, days: int, *, step: float) -> dict:
    dates = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    closes = [10.0 + step * i for i in range(days)]
    return {
        "name": name,
        "dates": dates,
        "open": list(closes),
        "high": [c * 1.01 for c in closes],
        "low": [c * 0.99 for c in closes],
        "close": list(closes),
        "volume": [1000.0] * days,
        "amount": [10000.0] * days,
        "up_count": [6] * days,
        "down_count": [4] * days,
    }


def test_features_use_per_board_date_index():
    # 长板 40 天；短板 27 天且晚 10 天上市。全局索引 i=35 对短板越界，
    # 旧口径会直接丢掉短板；按每板日期索引应取到 j=26 并保留。
    payload = {
        "LONG": _entry("长板", date(2026, 1, 1), 40, step=0.10),
        "SHORT": _entry("短板", date(2026, 1, 10), 27, step=-0.05),
    }
    indices = _board_indices(payload)
    iso = "2026-02-05"
    features, raw_by_code, stats = _features_at(payload, indices, iso, gate=False)

    assert {f.code for f in features} == {"LONG", "SHORT"}
    assert set(raw_by_code) == {"LONG", "SHORT"}
    assert stats["universe"] == 2
    # 短板当日 rs 应按自身 j=26 的 20 日变化算，而不是长板序列
    short = next(f for f in features if f.code == "SHORT")
    assert short.indicators["relative_strength"] is not None
    long = next(f for f in features if f.code == "LONG")
    assert short.indicators != long.indicators


def test_features_skip_board_before_min_bars():
    payload = {
        "LONG": _entry("长板", date(2026, 1, 1), 40, step=0.10),
        "SHORT": _entry("短板", date(2026, 1, 10), 27, step=-0.05),
    }
    indices = _board_indices(payload)
    # 2026-01-25：短板仅 16 根，未达 21 根 → 只保留长板
    features, raw_by_code, _ = _features_at(payload, indices, "2026-01-25", gate=False)
    assert {f.code for f in features} == {"LONG"}
    assert set(raw_by_code) == {"LONG"}
