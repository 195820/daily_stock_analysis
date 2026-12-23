# -*- coding: utf-8 -*-
"""Node 4 v3.0 Phase 1F 商品历史根品种代码迁移与窗口回归。"""

from __future__ import annotations

import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from src.got.node4 import commodity
from src.got.node4.lexicon import COMMODITY_BOARD_KEYWORDS


def _weekday_open(day: date) -> bool:
    return day.weekday() < 5


class _FakeVocab:
    def __init__(self, entries):
        self.entries = list(entries)


@pytest.fixture()
def commodity_vocab():
    commodity_name, keywords = next(iter(COMMODITY_BOARD_KEYWORDS.items()))
    entry = SimpleNamespace(
        code="880777",
        name=f"{keywords[0]}行业",
        board_type="industry",
        aliases=(keywords[0],),
    )
    return commodity_name, _FakeVocab([entry])


def test_build_commodity_events_uses_root_history_keys_and_normalizes_legacy(
    tmp_path, monkeypatch, commodity_vocab
):
    name, vocab = commodity_vocab
    path = tmp_path / "commodity_history.json"
    path.write_text(
        json.dumps({
            "2026-12-04": {"C0": 2.0},
            "2026-12-07": {"C0": 2.0},
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(commodity, "_default_is_trading_day", _weekday_open)
    monkeypatch.setattr(
        commodity,
        "fetch_commodity_quotes",
        lambda *args, **kwargs: [
            {"name": name, "code": "C0", "change_pct": 3.0, "order": 1},
        ],
    )
    events, status = commodity.build_commodity_events(
        "2026-12-08", vocab, threshold_pct=3.0, history_path=path
    )
    assert status == "ok"
    assert events[0]["window_days"] == 3
    assert events[0]["root_code"] == "C"
    assert events[0]["coverage"] == pytest.approx(1.0)
    history = json.loads(path.read_text(encoding="utf-8"))
    assert history == {
        "2026-12-04": {"C": 2.0},
        "2026-12-07": {"C": 2.0},
        "2026-12-08": {"C": 3.0},
    }


def test_build_commodity_events_retains_root_key_for_same_root_contracts(
    tmp_path, monkeypatch, commodity_vocab
):
    name, vocab = commodity_vocab
    path = tmp_path / "commodity_history.json"
    monkeypatch.setattr(commodity, "_default_is_trading_day", _weekday_open)
    monkeypatch.setattr(
        commodity,
        "fetch_commodity_quotes",
        lambda *args, **kwargs: [
            {"name": name, "code": "rb2501", "change_pct": 1.0, "order": 1},
            {"name": name, "code": "RB2505", "change_pct": 3.0, "order": 2},
        ],
    )
    events, status = commodity.build_commodity_events(
        "2026-12-08", vocab, threshold_pct=5.0, history_path=path
    )
    assert events == [] and status == "empty"
    history = json.loads(path.read_text(encoding="utf-8"))
    # 同根多合约取最大绝对变动主合约（RB2505: 3.0），事件仅由主合约代表。
    assert history["2026-12-08"] == {"RB": 3.0}


def test_migrate_commodity_history_file_is_idempotent(tmp_path):
    path = tmp_path / "commodity_history.json"
    path.write_text(
        json.dumps({
            "2026-12-07": {"RB2410": 1.0, "CU2410": 2.0, "rb2505": 3.0},
            "2026-12-08": {"AG": 0.5},
        }),
        encoding="utf-8",
    )
    first = commodity.migrate_commodity_history_file(path)
    assert first == {"changed_dates": 1, "changed_contracts": 3}
    migrated = json.loads(path.read_text(encoding="utf-8"))
    assert migrated == {
        "2026-12-07": {"CU": 2.0, "RB": 2.0},
        "2026-12-08": {"AG": 0.5},
    }
    raw_after_first = path.read_bytes()

    second = commodity.migrate_commodity_history_file(path)
    assert second == {"changed_dates": 0, "changed_contracts": 0}
    assert path.read_bytes() == raw_after_first

    missing = commodity.migrate_commodity_history_file(tmp_path / "missing.json")
    assert missing == {"changed_dates": 0, "changed_contracts": 0}


def test_build_commodity_events_prunes_to_60_dates(
    tmp_path, monkeypatch, commodity_vocab
):
    name, vocab = commodity_vocab
    path = tmp_path / "commodity_history.json"
    end = date(2026, 12, 8)
    old_dates = [(end - timedelta(days=offset)).isoformat() for offset in range(69, -1, -1)]
    path.write_text(
        json.dumps({day: {"C0": 0.0} for day in old_dates}),
        encoding="utf-8",
    )
    as_of = (end + timedelta(days=1)).isoformat()
    monkeypatch.setattr(commodity, "_default_is_trading_day", _weekday_open)
    monkeypatch.setattr(
        commodity,
        "fetch_commodity_quotes",
        lambda *args, **kwargs: [
            {"name": name, "code": "C0", "change_pct": 0.0, "order": 1},
        ],
    )
    commodity.build_commodity_events(
        as_of, vocab, threshold_pct=3.0, history_path=path
    )
    history = json.loads(path.read_text(encoding="utf-8"))
    expected = sorted(old_dates + [as_of])[-60:]
    assert len(history) == 60
    assert list(history) == expected
    assert as_of in history
    assert old_dates[0] not in history
    assert history[as_of] == {"C": 0.0}


def test_compute_commodity_windows_queries_root_keys_and_legacy_codes():
    history = {
        "2026-12-04": {"RB": 2.0},
        "2026-12-07": {"RB": 3.0},
        "2026-12-08": {"RB": 4.0},
    }
    expected_3d = ((1.02 * 1.03 * 1.04) - 1.0) * 100.0
    for code in ("RB", "RB2410", "rb2501"):
        windows = commodity.compute_commodity_windows(
            history, code, "2026-12-08", is_trading_day=_weekday_open
        )
        assert windows["1d"] == pytest.approx(4.0)
        assert windows["3d"] == pytest.approx(expected_3d, abs=1e-4)
        assert windows["continuous_days"] == 3

    legacy_history = {
        "2026-12-04": {"RB2410": 2.0},
        "2026-12-07": {"RB2501": 3.0},
        "2026-12-08": {"rb2601": 4.0},
    }
    windows = commodity.compute_commodity_windows(
        legacy_history, "RB", "2026-12-08", is_trading_day=_weekday_open
    )
    assert windows["1d"] == pytest.approx(4.0)
    assert windows["3d"] == pytest.approx(expected_3d, abs=1e-4)


def test_normalize_commodity_history_collision_is_deterministic():
    a = commodity.normalize_commodity_history({
        "2026-12-08": {"RB2505": 3.0, "RB2501": 1.0, "rb2601": 5.0},
    })
    b = commodity.normalize_commodity_history({
        "2026-12-08": {"rb2601": 5.0, "RB2501": 1.0, "RB2505": 3.0},
    })
    assert a == b == {"2026-12-08": {"RB": 3.0}}
    assert commodity.normalize_commodity_history(a) == a
