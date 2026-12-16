# -*- coding: utf-8 -*-
"""Node 5 硬情绪序列 + 板块热度序列单测（无网络/无 LLM）。

覆盖：
* ``build_hard_sentiment_record``：涨停池开板代理占比、最高连板、昨日涨停溢价、
  涨跌停计数、空池/缺失/非有限数安全、最多 30 日历史裁剪；
* 硬情绪历史读写（原子写盘失败 fail-open、损坏读取 fail-open）；
* 板块热度历史最新日读取及 fail-open；
* supply 快照 macro 提取（对象 `.macro` / dict / 异常）；
* ``_fetch_limit_up_pool`` 成功参数与异常 fail-open；
* ``SentimentContext`` 新字段默认空字典且隔离；
* ``SentimentAnalysisNode.run`` 旁路接线（mock 数据源）及全部旁路失败不阻断评分。
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

import src.got.nodes.sentiment_analysis as sa
from src.got.nodes.sentiment_analysis import (
    SentimentAnalysisNode,
    _load_supply_macro,
    build_hard_sentiment_record,
    load_hard_sentiment_history,
    load_sector_heat_series,
    save_hard_sentiment_history,
)
from src.got.schemas import DataQuality, SentimentContext


class TestBuildHardSentimentRecord:
    def test_pool_breadth_and_macro_fields(self):
        pool = [
            {"code": "000001", "break_count": 0, "consecutive_boards": 1},
            {"code": "000002", "break_count": 1, "consecutive_boards": 3},
            {"code": "000003", "break_count": 2, "consecutive_boards": 5},
            {"code": "000004", "break_count": 0, "consecutive_boards": 2},
        ]
        record, history = build_hard_sentiment_record(
            date(2026, 12, 16),
            {"limit_up": 52, "limit_down": 3},
            pool,
            {"yesterday_limit_up_premium": 0.0123456},
        )
        assert record["as_of"] == "2026-12-16"
        assert record["yesterday_limit_up_premium"] == pytest.approx(0.012346)
        assert record["broken_board_rate"] == 0.5
        assert record["broken_board_basis"] == "reopened_ratio"
        assert record["max_consecutive_boards"] == 5
        assert record["limit_up_pool_count"] == 4
        assert record["limit_up_count"] == 52
        assert record["limit_down_count"] == 3
        assert any(
            "proxy" in note or "非全市场" in note
            for note in record["notes"]
        )
        assert history["2026-12-16"] == record
        json.dumps(record, allow_nan=False, ensure_ascii=False)

    def test_missing_pool_and_none_safety(self):
        record, history = build_hard_sentiment_record(
            date(2026, 12, 16), None, None, None,
        )
        assert record["as_of"] == "2026-12-16"
        assert record["yesterday_limit_up_premium"] is None
        assert record["broken_board_rate"] is None
        assert record["broken_board_basis"] == "reopened_ratio"
        assert record["max_consecutive_boards"] == 0
        assert record["limit_up_pool_count"] == 0
        assert record["limit_up_count"] == 0
        assert record["limit_down_count"] == 0
        assert history["2026-12-16"] == record
        json.dumps(record, allow_nan=False, ensure_ascii=False)

    def test_nonfinite_values_are_tolerated(self):
        pool = [
            {"break_count": float("nan"), "consecutive_boards": "bad"},
            {"break_count": "2", "consecutive_boards": "4"},
        ]
        record, _ = build_hard_sentiment_record(
            "2026-12-16",
            {"limit_up": "7", "limit_down": 1},
            pool,
            {"yesterday_limit_up_premium": float("inf")},
        )
        assert record["yesterday_limit_up_premium"] is None
        assert record["broken_board_rate"] == 0.5
        assert record["max_consecutive_boards"] == 4
        assert record["limit_up_pool_count"] == 2
        assert record["limit_up_count"] == 7
        assert record["limit_down_count"] == 1
        json.dumps(record, allow_nan=False, ensure_ascii=False)

    def test_history_trimmed_to_30_dates_and_same_day_overwritten(self):
        base = date(2026, 1, 1)
        previous = {}
        for offset in range(35):
            day_key = (base + timedelta(days=offset)).isoformat()
            previous[day_key] = {"as_of": day_key, "limit_up_count": offset}
        previous["2026-12-16"] = {"as_of": "2026-12-16", "limit_up_count": 999}

        record, updated = build_hard_sentiment_record(
            date(2026, 12, 16),
            {"limit_up": 5, "limit_down": 1},
            [],
            {},
            previous_history=previous,
        )
        assert updated["2026-12-16"] == record
        assert record["limit_up_count"] == 5
        assert len(updated) == 30
        assert list(updated) == sorted(updated)
        assert "2026-01-01" not in updated
        expected_old = sorted(k for k in previous if k != "2026-12-16")[-29:]
        assert sorted(updated) == sorted(expected_old + ["2026-12-16"])


class TestHardSentimentPersistence:
    def test_load_missing_and_corrupt_return_empty(self, tmp_path):
        missing = tmp_path / "missing.json"
        assert load_hard_sentiment_history(missing) == {}
        corrupt = tmp_path / "corrupt.json"
        corrupt.write_text("{bad json", encoding="utf-8")
        assert load_hard_sentiment_history(corrupt) == {}

    def test_save_and_load_roundtrip_via_default_path_constant(self, tmp_path, monkeypatch):
        path = tmp_path / "hard_sentiment_series.json"
        monkeypatch.setattr(sa, "HARD_SENTIMENT_HISTORY_PATH", path)
        record, history = build_hard_sentiment_record(
            date(2026, 12, 16),
            {"limit_up": 10, "limit_down": 2},
            [{"break_count": 0, "consecutive_boards": 2}],
            {"yesterday_limit_up_premium": 0.01},
        )
        assert save_hard_sentiment_history(history) is True
        assert load_hard_sentiment_history() == history
        assert not path.with_name(path.name + ".tmp").exists()

    def test_atomic_save_fail_open_keeps_original(self, tmp_path, monkeypatch):
        path = tmp_path / "hard_sentiment_series.json"
        original = {"2026-12-15": {"as_of": "2026-12-15", "limit_up_count": 1}}
        assert save_hard_sentiment_history(original, path) is True
        before = path.read_text(encoding="utf-8")

        def _boom(src, dst):
            raise OSError("replace failed")

        monkeypatch.setattr(sa.os, "replace", _boom)
        ok = save_hard_sentiment_history(
            {"2026-12-16": {"as_of": "2026-12-16", "limit_up_count": 2}},
            path,
        )
        assert ok is False
        assert path.read_text(encoding="utf-8") == before
        assert not path.with_name(path.name + ".tmp").exists()


class TestSectorHeatSeriesLoader:
    def test_loads_latest_date_snapshot(self, tmp_path, monkeypatch):
        path = tmp_path / "ths_hot_sector_history.json"
        latest = {
            "甲": {
                "heat": 120.0,
                "rank": 1,
                "consecutive_days": 2,
                "heat_change_ratio": 1.2,
                "heat_change_pct": 20.0,
            }
        }
        # 故意乱序写入，确认按日期取最新
        path.write_text(
            json.dumps(
                {
                    "2026-12-16": latest,
                    "2026-12-15": {"甲": {"heat": 100.0, "rank": 1}},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(sa, "SECTOR_HEAT_HISTORY_PATH", path)
        assert load_sector_heat_series() == {"as_of": "2026-12-16", "sectors": latest}

    def test_missing_and_corrupt_return_empty(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sa, "SECTOR_HEAT_HISTORY_PATH", tmp_path / "missing.json")
        assert load_sector_heat_series() == {}
        corrupt = tmp_path / "corrupt.json"
        corrupt.write_text("not-json", encoding="utf-8")
        monkeypatch.setattr(sa, "SECTOR_HEAT_HISTORY_PATH", corrupt)
        assert load_sector_heat_series() == {}


class TestSupplyMacroLoader:
    def test_object_macro_dict_and_fail_open(self, monkeypatch):
        import src.got.node2.defensive_supply as ds

        monkeypatch.setattr(
            ds,
            "load_supply_snapshot",
            lambda day: SimpleNamespace(macro={"yesterday_limit_up_premium": 0.02}),
        )
        assert _load_supply_macro(date(2026, 12, 16)) == {
            "yesterday_limit_up_premium": 0.02
        }

        monkeypatch.setattr(
            ds,
            "load_supply_snapshot",
            lambda day: {"macro": {"yesterday_limit_up_premium": 0.01}},
        )
        assert _load_supply_macro(date(2026, 12, 16)) == {
            "yesterday_limit_up_premium": 0.01
        }

        monkeypatch.setattr(ds, "load_supply_snapshot", lambda day: None)
        assert _load_supply_macro(date(2026, 12, 16)) == {}

        def _boom(day):
            raise RuntimeError("no snapshot")

        monkeypatch.setattr(ds, "load_supply_snapshot", _boom)
        assert _load_supply_macro(date(2026, 12, 16)) == {}


class TestFetchLimitUpPool:
    def test_success_passes_date_and_n(self):
        class FakeFetcher:
            def __init__(self):
                self.called = None

            def get_limit_up_pool(self, date=None, n=20):
                self.called = (date, n)
                return [{"code": "000001", "break_count": 0, "consecutive_boards": 2}]

        node = SentimentAnalysisNode()
        fake = FakeFetcher()
        node._fetcher_manager = fake
        rows = asyncio.run(node._fetch_limit_up_pool(date(2026, 12, 16)))
        assert rows == [{"code": "000001", "break_count": 0, "consecutive_boards": 2}]
        assert fake.called == ("20261216", 500)

    def test_failure_and_empty_fail_open(self):
        class RaisingFetcher:
            def get_limit_up_pool(self, date=None, n=20):
                raise RuntimeError("pool down")

        node = SentimentAnalysisNode()
        node._fetcher_manager = RaisingFetcher()
        assert asyncio.run(node._fetch_limit_up_pool(date(2026, 12, 16))) == []

        class EmptyFetcher:
            def get_limit_up_pool(self, date=None, n=20):
                return None

        node._fetcher_manager = EmptyFetcher()
        assert asyncio.run(node._fetch_limit_up_pool(date(2026, 12, 16))) == []


class TestSchemaDefaults:
    def test_new_fields_default_empty_and_isolated(self):
        ctx = SentimentContext(
            overall_sentiment="neutral",
            sentiment_score=0.0,
            sentiment_stage="neutral",
        )
        assert ctx.sector_heat_series == {}
        assert ctx.hard_sentiment_series == {}
        ctx.sector_heat_series["x"] = 1
        ctx2 = SentimentContext(
            overall_sentiment="neutral",
            sentiment_score=0.0,
            sentiment_stage="neutral",
        )
        assert ctx2.sector_heat_series == {}

    def test_old_json_backward_compatible(self):
        ctx = SentimentContext.model_validate(
            {"overall_sentiment": "neutral", "sentiment_score": 0.1,
             "sentiment_stage": "neutral"}
        )
        assert ctx.sector_heat_series == {}
        assert ctx.hard_sentiment_series == {}


def _patch_scoring_for_run(node, monkeypatch):
    async def fake_all_data():
        return (
            {},
            {"limit_up": 20, "limit_down": 2, "up_count": 10, "down_count": 5, "flat_count": 1},
            {},
            {},
            {},
            {},
            DataQuality(),
        )

    async def fake_reasoning(*args, **kwargs):
        return "mock reasoning"

    async def fake_topics():
        return []

    monkeypatch.setattr(node, "_fetch_all_data", fake_all_data)
    monkeypatch.setattr(node, "_generate_reasoning", fake_reasoning)
    monkeypatch.setattr(node, "_fetch_migrated_hot_topics", fake_topics)
    monkeypatch.setattr(node, "_compute_sentiment_momentum", lambda score: 0.0)
    monkeypatch.setattr(node, "_apply_stage_state_machine", lambda stage: None)
    monkeypatch.setattr(node, "_compute_ar1_persistence", lambda: None)


class TestRunWiring:
    def test_run_populates_series_and_persists_history(self, tmp_path, monkeypatch):
        heat_path = tmp_path / "ths_hot_sector_history.json"
        hard_path = tmp_path / "hard_sentiment_series.json"
        monkeypatch.setattr(sa, "SECTOR_HEAT_HISTORY_PATH", heat_path)
        monkeypatch.setattr(sa, "HARD_SENTIMENT_HISTORY_PATH", hard_path)

        heat_snapshot = {
            "甲": {
                "heat": 100.0,
                "rank": 1,
                "consecutive_days": 2,
                "heat_change_ratio": 1.0,
                "heat_change_pct": 0.0,
            }
        }
        heat_path.write_text(
            json.dumps({"2026-12-15": heat_snapshot}, ensure_ascii=False),
            encoding="utf-8",
        )
        hard_path.write_text(
            json.dumps(
                {"2026-12-15": {"as_of": "2026-12-15", "limit_up_count": 1}},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        node = SentimentAnalysisNode(use_mock=False)
        _patch_scoring_for_run(node, monkeypatch)
        pool = [
            {"code": "000001", "break_count": 0, "consecutive_boards": 2},
            {"code": "000002", "break_count": 1, "consecutive_boards": 4},
        ]

        async def fake_limit_pool(day):
            return pool

        monkeypatch.setattr(node, "_fetch_limit_up_pool", fake_limit_pool)
        monkeypatch.setattr(
            sa,
            "_load_supply_macro",
            lambda day: {"yesterday_limit_up_premium": 0.015},
        )

        result = asyncio.run(node.run(as_of=date(2026, 12, 16)))
        assert isinstance(result, SentimentContext)
        # 既有评分/阶段链路不变：fixture breadth 涨停 20 > 跌停 2 → 正分乐观阶段
        assert result.sentiment_stage == "optimism"
        assert result.sector_heat_series == {
            "as_of": "2026-12-15",
            "sectors": heat_snapshot,
        }
        series = result.hard_sentiment_series
        assert series["as_of"] == "2026-12-16"
        latest = series["latest"]
        assert latest["limit_up_count"] == 20
        assert latest["limit_down_count"] == 2
        assert latest["broken_board_rate"] == 0.5
        assert latest["max_consecutive_boards"] == 4
        assert latest["yesterday_limit_up_premium"] == pytest.approx(0.015)
        assert [row["as_of"] for row in series["history"]][-1] == "2026-12-16"
        assert len(series["history"]) == 2
        assert series["history"] == sorted(series["history"], key=lambda r: r["as_of"])

        saved = json.loads(hard_path.read_text(encoding="utf-8"))
        assert "2026-12-16" in saved
        assert saved["2026-12-16"]["limit_up_count"] == 20

    def test_run_fail_open_when_all_new_sources_fail(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sa, "SECTOR_HEAT_HISTORY_PATH", tmp_path / "missing.json")
        monkeypatch.setattr(sa, "HARD_SENTIMENT_HISTORY_PATH", tmp_path / "missing2.json")

        node = SentimentAnalysisNode(use_mock=False)
        _patch_scoring_for_run(node, monkeypatch)

        def _boom(*args, **kwargs):
            raise RuntimeError("heat broken")

        async def fake_limit_pool_boom(day):
            raise RuntimeError("pool broken")

        monkeypatch.setattr(sa, "load_sector_heat_series", _boom)
        monkeypatch.setattr(node, "_fetch_limit_up_pool", fake_limit_pool_boom)
        monkeypatch.setattr(sa, "_load_supply_macro", _boom)
        monkeypatch.setattr(sa, "load_hard_sentiment_history", _boom)

        result = asyncio.run(node.run(as_of=date(2026, 12, 16)))
        assert isinstance(result, SentimentContext)
        # 旁路全失败不改变既有评分/阶段结果（同一 breadth fixture → optimism）
        assert result.sentiment_stage == "optimism"
        assert result.sector_heat_series == {}
        assert result.hard_sentiment_series == {}

    def test_run_survives_history_save_failure_keeps_latest(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sa, "SECTOR_HEAT_HISTORY_PATH", tmp_path / "missing.json")
        monkeypatch.setattr(sa, "HARD_SENTIMENT_HISTORY_PATH", tmp_path / "hard.json")

        node = SentimentAnalysisNode(use_mock=False)
        _patch_scoring_for_run(node, monkeypatch)

        async def fake_limit_pool(day):
            return [{"break_count": 0, "consecutive_boards": 3}]

        monkeypatch.setattr(node, "_fetch_limit_up_pool", fake_limit_pool)
        monkeypatch.setattr(sa, "_load_supply_macro", lambda day: {})
        monkeypatch.setattr(sa, "save_hard_sentiment_history", lambda history: False)

        result = asyncio.run(node.run(as_of=date(2026, 12, 16)))
        series = result.hard_sentiment_series
        assert series["as_of"] == "2026-12-16"
        assert series["latest"]["max_consecutive_boards"] == 3
        assert series["history"][-1]["as_of"] == "2026-12-16"
