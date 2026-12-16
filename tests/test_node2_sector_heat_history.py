# -*- coding: utf-8 -*-
"""Node 2 同花顺板块热度历史单测（纯函数 + 本地临时文件，无网络）。

覆盖：
* 排名降序（1-based）、热度/环比字段与有限数舍入；
* 映射输入 ``{name: heat}``；
* 连续天数仅在「上一交易日」延续，断档/缺板块重置；
* 周末感知 + 可注入交易日历；
* 历史保留最近 30 个日期；
* 原子写盘失败 fail-open、损坏/缺失读取 fail-open；
* ``_fetch_ths_hot_sectors`` 写入快照且仍返回 raw ``{name: rate}``。
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta

import pytest

import src.got.node2.data as node2_data
from src.got.node2.data import (
    build_ths_hot_sector_snapshot,
    load_ths_hot_sector_history,
    save_ths_hot_sector_history,
)


class TestSnapshotPureHelper:
    def test_rank_consecutive_and_ratio_fields(self):
        snapshot, updated = build_ths_hot_sector_snapshot(
            [
                {"name": "甲", "rate": 100.0},
                {"name": "乙", "rate": 300.0},
                {"name": "丙", "heat": 200.0},
                {"name": "坏数据", "rate": float("nan")},
            ],
            date(2026, 12, 16),
        )
        assert set(snapshot) == {"甲", "乙", "丙"}
        assert snapshot["乙"]["rank"] == 1
        assert snapshot["丙"]["rank"] == 2
        assert snapshot["甲"]["rank"] == 3
        assert snapshot["乙"]["heat"] == 300.0
        for name in ("甲", "乙", "丙"):
            row = snapshot[name]
            assert row["consecutive_days"] == 1
            assert row["heat_change_ratio"] is None
            assert row["heat_change_pct"] is None
        assert updated == {"2026-12-16": snapshot}
        json.dumps(updated, allow_nan=False, ensure_ascii=False)

    def test_mapping_input_and_rounding(self):
        snapshot, _ = build_ths_hot_sector_snapshot(
            {"X": "12.34567", "Y": None, "Z": 5},
            "2026-12-16",
        )
        assert set(snapshot) == {"X", "Z"}
        assert snapshot["X"]["heat"] == round(12.34567, 4)
        # 热度降序：X=12.34567 > Z=5
        assert snapshot["X"]["rank"] == 1
        assert snapshot["Z"]["rank"] == 2

    def test_immediate_previous_trading_day_continues_streak(self):
        # 2026-12-14 周一，上一交易日为 2026-12-11 周五
        history = {
            "2026-12-11": {
                "甲": {
                    "heat": 100.0,
                    "rank": 2,
                    "consecutive_days": 2,
                    "heat_change_ratio": 1.0,
                    "heat_change_pct": 0.0,
                },
                "乙": {
                    "heat": 0.0,
                    "rank": 1,
                    "consecutive_days": 1,
                    "heat_change_ratio": None,
                    "heat_change_pct": None,
                },
            }
        }
        snapshot, updated = build_ths_hot_sector_snapshot(
            [
                {"name": "甲", "rate": 150.0},
                {"name": "乙", "rate": 50.0},
                {"name": "丙", "rate": 10.0},
            ],
            date(2026, 12, 14),
            history,
        )
        assert snapshot["甲"]["consecutive_days"] == 3
        assert snapshot["甲"]["heat_change_ratio"] == 1.5
        assert snapshot["甲"]["heat_change_pct"] == 50.0
        # 上一日存在但 prev heat == 0 → 连续天数延续，但环比为 None
        assert snapshot["乙"]["consecutive_days"] == 2
        assert snapshot["乙"]["heat_change_ratio"] is None
        assert snapshot["乙"]["heat_change_pct"] is None
        # 新板块从 1 起
        assert snapshot["丙"]["consecutive_days"] == 1
        assert snapshot["丙"]["heat_change_ratio"] is None
        assert set(updated) == {"2026-12-11", "2026-12-14"}

    def test_gap_resets_streak_and_ratio(self):
        # 上一快照为周四 2026-12-10，周一 2026-12-14 的上一交易日应为周五 12-11 → 断档
        history = {
            "2026-12-10": {
                "甲": {
                    "heat": 100.0,
                    "rank": 1,
                    "consecutive_days": 4,
                    "heat_change_ratio": 1.0,
                    "heat_change_pct": 0.0,
                }
            }
        }
        snapshot, _ = build_ths_hot_sector_snapshot(
            [{"name": "甲", "rate": 150.0}],
            date(2026, 12, 14),
            history,
        )
        assert snapshot["甲"]["consecutive_days"] == 1
        assert snapshot["甲"]["heat_change_ratio"] is None
        assert snapshot["甲"]["heat_change_pct"] is None

    def test_missing_sector_in_prev_snapshot_resets(self):
        history = {
            "2026-12-15": {
                "乙": {
                    "heat": 100.0,
                    "rank": 1,
                    "consecutive_days": 2,
                    "heat_change_ratio": 1.0,
                    "heat_change_pct": 0.0,
                }
            }
        }
        snapshot, _ = build_ths_hot_sector_snapshot(
            [{"name": "甲", "rate": 150.0}],
            date(2026, 12, 16),
            history,
        )
        assert snapshot["甲"]["consecutive_days"] == 1
        assert snapshot["甲"]["heat_change_ratio"] is None

    def test_injected_trading_calendar_handles_weekday_holiday(self):
        # 周二 2026-12-15 休市 → 周三 12-16 的上一交易日回退到周一 12-14
        history = {
            "2026-12-14": {
                "甲": {
                    "heat": 80.0,
                    "rank": 1,
                    "consecutive_days": 3,
                    "heat_change_ratio": 1.0,
                    "heat_change_pct": 0.0,
                }
            }
        }
        snapshot, _ = build_ths_hot_sector_snapshot(
            [{"name": "甲", "rate": 120.0}],
            date(2026, 12, 16),
            history,
            is_trading_day=lambda day: day.weekday() < 5 and day != date(2026, 12, 15),
        )
        assert snapshot["甲"]["consecutive_days"] == 4
        assert snapshot["甲"]["heat_change_ratio"] == 1.5
        assert snapshot["甲"]["heat_change_pct"] == 50.0

    def test_history_trimmed_to_last_30_dates(self):
        base = date(2026, 1, 1)
        history = {}
        for offset in range(35):
            day_key = (base + timedelta(days=offset)).isoformat()
            history[day_key] = {
                "甲": {
                    "heat": float(offset + 1),
                    "rank": 1,
                    "consecutive_days": 1,
                    "heat_change_ratio": None,
                    "heat_change_pct": None,
                }
            }
        snapshot, updated = build_ths_hot_sector_snapshot(
            [{"name": "甲", "rate": 200.0}],
            date(2026, 12, 16),
            history,
        )
        assert len(updated) == 30
        assert list(updated) == sorted(updated)
        assert updated["2026-12-16"] == snapshot
        assert "2026-01-01" not in updated
        expected_old = sorted(history)[-29:]
        assert sorted(updated) == sorted(expected_old + ["2026-12-16"])


class TestHistoryPersistence:
    def test_load_missing_and_corrupt_return_empty(self, tmp_path):
        missing = tmp_path / "missing.json"
        assert load_ths_hot_sector_history(missing) == {}
        corrupt = tmp_path / "corrupt.json"
        corrupt.write_text("{not json", encoding="utf-8")
        assert load_ths_hot_sector_history(corrupt) == {}

    def test_save_and_load_roundtrip(self, tmp_path):
        path = tmp_path / "ths_hot_sector_history.json"
        history = {
            "2026-12-15": {
                "甲": {
                    "heat": 100.0,
                    "rank": 1,
                    "consecutive_days": 1,
                    "heat_change_ratio": None,
                    "heat_change_pct": None,
                }
            }
        }
        assert save_ths_hot_sector_history(history, path) is True
        assert load_ths_hot_sector_history(path) == history
        assert not path.with_name(path.name + ".tmp").exists()

    def test_atomic_save_fail_open_keeps_original(self, tmp_path, monkeypatch):
        path = tmp_path / "ths_hot_sector_history.json"
        original = {"2026-12-15": {"甲": {"heat": 1.0, "rank": 1}}}
        assert save_ths_hot_sector_history(original, path) is True
        before = path.read_text(encoding="utf-8")

        def _boom(src, dst):
            raise OSError("replace failed")

        monkeypatch.setattr(node2_data.os, "replace", _boom)
        ok = save_ths_hot_sector_history({"2026-12-16": {"乙": {"heat": 2.0, "rank": 1}}}, path)
        assert ok is False
        assert path.read_text(encoding="utf-8") == before
        assert not path.with_name(path.name + ".tmp").exists()


class TestFetchThsHotSectorsWritesHistory:
    def _node(self):
        return node2_data.DataMixin()

    def test_writes_snapshot_and_returns_raw_dict(self, tmp_path, monkeypatch):
        import src.services.ths_hot_list as ths_mod

        path = tmp_path / "ths_hot_sector_history.json"
        monkeypatch.setattr(node2_data, "THS_HOT_SECTOR_HISTORY_PATH", path)
        monkeypatch.setattr(
            ths_mod,
            "fetch_hot_sectors",
            lambda top_n=30: [
                {"name": "甲", "rate": 111.5},
                {"name": "乙", "rate": 90.0},
            ],
        )
        raw = asyncio.run(self._node()._fetch_ths_hot_sectors(as_of=date(2026, 12, 16)))
        assert raw == {"甲": 111.5, "乙": 90.0}
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert set(saved) == {"2026-12-16"}
        snapshot = saved["2026-12-16"]
        assert snapshot["甲"]["rank"] == 1
        assert snapshot["甲"]["heat"] == 111.5
        assert snapshot["乙"]["rank"] == 2
        assert snapshot["乙"]["heat"] == 90.0
        assert snapshot["甲"]["consecutive_days"] == 1

    def test_empty_fetch_returns_empty_without_writing(self, tmp_path, monkeypatch):
        import src.services.ths_hot_list as ths_mod

        path = tmp_path / "ths_hot_sector_history.json"
        monkeypatch.setattr(node2_data, "THS_HOT_SECTOR_HISTORY_PATH", path)
        monkeypatch.setattr(ths_mod, "fetch_hot_sectors", lambda top_n=30: [])
        assert asyncio.run(self._node()._fetch_ths_hot_sectors(as_of=date(2026, 12, 16))) == {}
        assert not path.exists()

    def test_fetch_exception_returns_empty(self, tmp_path, monkeypatch):
        import src.services.ths_hot_list as ths_mod

        path = tmp_path / "ths_hot_sector_history.json"
        monkeypatch.setattr(node2_data, "THS_HOT_SECTOR_HISTORY_PATH", path)

        def _boom(top_n=30):
            raise RuntimeError("network down")

        monkeypatch.setattr(ths_mod, "fetch_hot_sectors", _boom)
        assert asyncio.run(self._node()._fetch_ths_hot_sectors(as_of=date(2026, 12, 16))) == {}
        assert not path.exists()

    def test_history_failure_does_not_break_raw_return(self, tmp_path, monkeypatch):
        import src.services.ths_hot_list as ths_mod

        path = tmp_path / "ths_hot_sector_history.json"
        monkeypatch.setattr(node2_data, "THS_HOT_SECTOR_HISTORY_PATH", path)
        monkeypatch.setattr(
            ths_mod,
            "fetch_hot_sectors",
            lambda top_n=30: [{"name": "甲", "rate": 88.0}],
        )

        def _boom(*args, **kwargs):
            raise RuntimeError("history broken")

        monkeypatch.setattr(node2_data, "build_ths_hot_sector_snapshot", _boom)
        raw = asyncio.run(self._node()._fetch_ths_hot_sectors(as_of=date(2026, 12, 16)))
        assert raw == {"甲": 88.0}
