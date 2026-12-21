# -*- coding: utf-8 -*-
"""Offline tests for incremental board OHLCV cache updater."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import sync_server
from scripts import update_board_ohlcv_cache as cache_mod
from scripts.update_board_ohlcv_cache import (
    CacheFileError,
    main,
    update_cache,
)


def _record(
    *,
    name: str = "测试板块",
    dates: list[str],
    open_: list[float | None],
    high: list[float | None],
    low: list[float | None],
    close: list[float | None],
    volume: list[float | None],
    amount: list[float | None],
    up_count: list[float | None],
    down_count: list[float | None],
) -> dict:
    return {
        "name": name,
        "dates": dates,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
        "amount": amount,
        "up_count": up_count,
        "down_count": down_count,
    }


def _write_cache(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _read_cache(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _tmp_path_for(path: Path) -> Path:
    return path.with_name(f"{path.name}.tmp")


def test_incremental_update_keeps_history_and_appends_new_dates(tmp_path: Path):
    cache = tmp_path / "board_ohlcv_cache.json"
    old = {
        "880001": _record(
            name="半导体",
            dates=["2026-11-05", "2026-11-06"],
            open_=[1.0, 2.0],
            high=[1.1, 2.1],
            low=[0.9, 1.9],
            close=[1.0, 2.0],
            volume=[100.0, 200.0],
            amount=[1000.0, 2000.0],
            up_count=[10.0, 20.0],
            down_count=[5.0, 6.0],
        )
    }
    _write_cache(cache, old)
    original = _read_cache(cache)

    new_df = {
        "date": ["2026-11-06", "2026-11-09"],
        "open": [2.5, 3.0],
        "high": [2.6, 3.1],
        "low": [2.4, 2.9],
        "close": [2.5, 3.0],
        "volume": [None, 300.0],
        # 缺少 amount 列：旧值应保留，新日期填 None
        "up_count": [21.0, 30.0],
        "down_count": [7.0, 8.0],
    }

    stats = update_cache(cache, days=30, fetch=lambda code: new_df)

    assert stats == {"total": 1, "updated": 1, "stale": 0, "failed": 0, "written": True}
    updated = _read_cache(cache)["880001"]
    assert updated["name"] == "半导体"
    assert updated["dates"] == ["2026-11-05", "2026-11-06", "2026-11-09"]
    assert updated["open"] == [1.0, 2.5, 3.0]
    assert updated["close"] == [1.0, 2.5, 3.0]
    # 旧字段保留；新日期缺失字段为 None；同日空值回退旧值
    assert updated["volume"] == [100.0, 200.0, 300.0]
    assert updated["amount"] == [1000.0, 2000.0, None]
    assert updated["up_count"] == [10.0, 21.0, 30.0]
    assert original["880001"]["dates"] == ["2026-11-05", "2026-11-06"]
    assert not _tmp_path_for(cache).exists()


def test_single_board_failure_keeps_old_record(tmp_path: Path):
    cache = tmp_path / "board_ohlcv_cache.json"
    old_a = _record(
        name="A",
        dates=["2026-11-06"],
        open_=[1.0],
        high=[1.1],
        low=[0.9],
        close=[1.0],
        volume=[100.0],
        amount=[1000.0],
        up_count=[1.0],
        down_count=[2.0],
    )
    old_b = _record(
        name="B",
        dates=["2026-11-06"],
        open_=[2.0],
        high=[2.1],
        low=[1.9],
        close=[2.0],
        volume=[200.0],
        amount=[2000.0],
        up_count=[3.0],
        down_count=[4.0],
    )
    old_c = _record(
        name="C",
        dates=["2026-11-06"],
        open_=[3.0],
        high=[3.1],
        low=[2.9],
        close=[3.0],
        volume=[300.0],
        amount=[3000.0],
        up_count=[5.0],
        down_count=[6.0],
    )
    _write_cache(cache, {"A": old_a, "B": old_b, "C": old_c})

    def fetch(code: str):
        if code == "A":
            raise RuntimeError("network down")
        if code == "B":
            return None
        return {
            "date": ["2026-11-06", "2026-11-09"],
            "open": [3.5, 4.0],
            "high": [3.6, 4.1],
            "low": [3.4, 3.9],
            "close": [3.5, 4.0],
            "volume": [350.0, 400.0],
            "amount": [3500.0, 4000.0],
            "up_count": [7.0, 8.0],
            "down_count": [9.0, 10.0],
        }

    stats = update_cache(cache, fetch=fetch)

    assert stats == {"total": 3, "updated": 1, "stale": 0, "failed": 2, "written": True}
    result = _read_cache(cache)
    assert set(result) == {"A", "B", "C"}
    assert result["A"] == old_a
    assert result["B"] == old_b
    assert result["C"]["dates"] == ["2026-11-06", "2026-11-09"]
    assert result["C"]["close"] == [3.5, 4.0]


def test_new_data_older_than_cache_never_regresses(tmp_path: Path):
    cache = tmp_path / "board_ohlcv_cache.json"
    old = {
        "880002": _record(
            name="机器人",
            dates=["2026-11-05", "2026-11-09"],
            open_=[10.0, 11.0],
            high=[10.5, 11.5],
            low=[9.5, 10.5],
            close=[10.0, 11.0],
            volume=[100.0, 200.0],
            amount=[1000.0, 2000.0],
            up_count=[1.0, 2.0],
            down_count=[3.0, 4.0],
        )
    }
    _write_cache(cache, old)
    before = cache.read_bytes()

    older_df = {
        "date": ["2026-11-03", "2026-11-05"],
        "open": [9.0, 10.2],
        "high": [9.5, 10.7],
        "low": [8.5, 9.7],
        "close": [9.0, 10.2],
        "volume": [50.0, 60.0],
        "amount": [500.0, 600.0],
        "up_count": [5.0, 6.0],
        "down_count": [7.0, 8.0],
    }

    stats = update_cache(cache, fetch=lambda code: older_df)

    assert stats == {"total": 1, "updated": 0, "stale": 1, "failed": 0, "written": False}
    assert cache.read_bytes() == before
    assert _read_cache(cache) == old


def test_atomic_write_cleans_tmp_and_preserves_old_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cache = tmp_path / "board_ohlcv_cache.json"
    old = {
        "880003": _record(
            name="光伏",
            dates=["2026-11-06"],
            open_=[5.0],
            high=[5.1],
            low=[4.9],
            close=[5.0],
            volume=[500.0],
            amount=[5000.0],
            up_count=[5.0],
            down_count=[6.0],
        )
    }
    _write_cache(cache, old)
    before = cache.read_bytes()
    new_df = {
        "date": ["2026-11-06", "2026-11-09"],
        "open": [5.2, 5.5],
        "high": [5.3, 5.6],
        "low": [5.1, 5.4],
        "close": [5.2, 5.5],
        "volume": [520.0, 550.0],
        "amount": [5200.0, 5500.0],
        "up_count": [7.0, 8.0],
        "down_count": [9.0, 10.0],
    }

    with monkeypatch.context() as context:
        def broken_replace(src, dst):
            raise OSError("replace failed")

        context.setattr(cache_mod.os, "replace", broken_replace)
        with pytest.raises(OSError, match="replace failed"):
            update_cache(cache, fetch=lambda code: new_df)

    assert cache.read_bytes() == before
    assert not _tmp_path_for(cache).exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == [cache.name]

    stats = update_cache(cache, fetch=lambda code: new_df)
    assert stats["written"] is True
    assert not _tmp_path_for(cache).exists()
    assert _read_cache(cache)["880003"]["dates"] == ["2026-11-06", "2026-11-09"]


def test_missing_cache_fails_without_creating_file(tmp_path: Path):
    cache = tmp_path / "missing_cache.json"
    calls: list[str] = []

    def fetch(code: str):
        calls.append(code)
        return None

    with pytest.raises(CacheFileError):
        update_cache(cache, fetch=fetch)

    assert not cache.exists()
    assert calls == []
    assert list(tmp_path.iterdir()) == []

    assert main(["--cache", str(cache)], fetch=fetch) == 1
    assert not cache.exists()
    assert calls == []


@pytest.mark.parametrize(
    "raw",
    [
        "{not-json",
        "[]",
        '"string"',
        '{"880001": "bad-record"}',
        '{"880001": {"dates": "not-a-list"}}',
    ],
)
def test_corrupt_cache_is_not_overwritten(tmp_path: Path, raw: str):
    cache = tmp_path / "board_ohlcv_cache.json"
    cache.write_text(raw, encoding="utf-8")
    before = cache.read_bytes()
    calls: list[str] = []

    def fetch(code: str):
        calls.append(code)
        return None

    with pytest.raises(CacheFileError):
        update_cache(cache, fetch=fetch)

    assert cache.read_bytes() == before
    assert not _tmp_path_for(cache).exists()
    assert calls == []

    assert main(["--cache", str(cache)], fetch=fetch) == 1
    assert cache.read_bytes() == before
    assert calls == []


def test_sync_server_whitelists_update_script():
    assert sync_server.is_runtime("scripts/update_board_ohlcv_cache.py")
