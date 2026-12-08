# -*- coding: utf-8 -*-
"""
Phase 1 单元测试：Node 3 资金面多窗口 + 吸筹闸门三档 + Schema 向后兼容。

覆盖：
1. load_capital_flow_series 归档回读
2. _score_sector_flow 多窗口扩展字段
3. _check_accumulation_gate 四档判定
4. AmbushCandidate accum_strength 向后兼容
5. load_capital_flow_series(require_clean=True) 剔除 THS 残缺日（2026-12-08 P0）

（缺陷③A：原 _score_dde 测试类已随 DDE 维度摘除删除）
"""

import os
import sys
import unittest
from datetime import date
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


class TestLoadCapitalFlowSeries(unittest.TestCase):
    """测试 load_capital_flow_series 归档回读。"""

    def test_returns_sector_and_dde(self):
        """返回 (sector_series, dde_series) 元组。"""
        from src.got.persistence import load_capital_flow_series
        sector_series, dde_series = load_capital_flow_series(days=5)
        self.assertIsInstance(sector_series, dict)
        self.assertIsInstance(dde_series, list)

    def test_sector_series_structure(self):
        """板块序列值为 [(日期, 净流入), ...] 格式。"""
        from src.got.persistence import load_capital_flow_series
        sector_series, _ = load_capital_flow_series(days=5)
        for sector_name, series in sector_series.items():
            self.assertIsInstance(sector_name, str)
            self.assertIsInstance(series, list)
            for date_str, flow in series:
                self.assertIsInstance(date_str, str)
                self.assertEqual(len(date_str), 8)  # YYYYMMDD
                self.assertIsInstance(flow, float)

    def test_days_parameter_limits_results(self):
        """days 参数限制返回的天数。"""
        from src.got.persistence import load_capital_flow_series
        series_3, _ = load_capital_flow_series(days=3)
        series_10, _ = load_capital_flow_series(days=10)
        # 10 天应该覆盖至少和 3 天一样多的数据
        max_len_3 = max((len(s) for s in series_3.values()), default=0)
        max_len_10 = max((len(s) for s in series_10.values()), default=0)
        self.assertGreaterEqual(max_len_10, max_len_3)

    def test_dates_ascending(self):
        """返回的序列按日期升序排列。"""
        from src.got.persistence import load_capital_flow_series
        sector_series, _ = load_capital_flow_series(days=10)
        for series in sector_series.values():
            if len(series) >= 2:
                dates = [d for d, _ in series]
                self.assertEqual(dates, sorted(dates))


class TestScoreSectorFlowMultiday(unittest.TestCase):
    """测试 _score_sector_flow 多窗口扩展字段。"""

    def _make_data(self):
        import pandas as pd
        concept_df = pd.DataFrame({
            "名称": ["AI视频", "半导体", "银行"],
            "今日净额": [42.0, 25.5, -10.0],
        })
        industry_df = pd.DataFrame({
            "名称": ["种植业", "金融"],
            "今日净额": [1.8, -5.0],
        })
        return {"concept": concept_df, "industry": industry_df, "timestamp": "mock"}

    def test_returns_multiday_fields(self):
        """返回 dict 包含 sector_flow_all_3d / 5d / mainline_consistency_days / acceleration。"""
        from src.got.nodes.capital_analysis import CapitalAnalysisNode
        node = CapitalAnalysisNode()
        result = node._score_sector_flow(self._make_data(), sector_context=None)
        self.assertIsNotNone(result)
        score, ev = result
        self.assertIn("sector_flow_all_3d", ev)
        self.assertIn("sector_flow_all_5d", ev)
        self.assertIn("mainline_consistency_days", ev)
        self.assertIn("acceleration", ev)

    def test_sector_flow_all_3d_is_dict(self):
        """sector_flow_all_3d 为板块名→日均(亿)映射。"""
        from src.got.nodes.capital_analysis import CapitalAnalysisNode
        node = CapitalAnalysisNode()
        _, ev = node._score_sector_flow(self._make_data(), sector_context=None)
        self.assertIsInstance(ev["sector_flow_all_3d"], dict)
        for name, val in ev["sector_flow_all_3d"].items():
            self.assertIsInstance(name, str)
            self.assertIsInstance(val, float)

    def test_mainline_consistency_zero_without_context(self):
        """无 sector_context 时 mainline_consistency_days = 空 dict（#2 修复：按板块 dict 口径）。"""
        from src.got.nodes.capital_analysis import CapitalAnalysisNode
        node = CapitalAnalysisNode()
        _, ev = node._score_sector_flow(self._make_data(), sector_context=None)
        self.assertEqual(ev["mainline_consistency_days"], {})


class TestAccumulationGateTiers(unittest.TestCase):
    """测试 _check_accumulation_gate 四档判定。"""

    def setUp(self):
        from src.got.nodes.aggregator import AggregatorNode
        self.node = AggregatorNode(use_mock=True)

    def _make_capital(self, sector_flow_all, sector_flow_all_3d=None):
        """构造带指定板块资金的 CapitalContext mock。"""
        from src.got.schemas import CapitalContext, CapitalEvidence
        ev = CapitalEvidence(
            sector_flow={
                "score": 0.1,
                "sector_flow_all": sector_flow_all,
                "sector_flow_all_3d": sector_flow_all_3d or {},
                "top_concepts": [],
                "top_industries": [],
                "mainline_bonus": False,
                "timestamp": "mock",
            }
        )
        return CapitalContext(
            status="normal",
            institutional_attitude="neutral",
            institutional_score=0.0,
            evidence=ev,
        )

    def test_weak_today_positive_only(self):
        """当日正流入但无 3d 数据 → weak。"""
        from src.got.nodes.aggregator import AggregatorNode
        capital = self._make_capital({"半导体": 10.0})
        with patch("src.got.persistence.load_capital_flow_series", return_value=({}, [])):
            passed, detail, strength, _evidence = self.node._check_accumulation_gate("半导体", capital)
        self.assertTrue(passed)
        self.assertEqual(strength, "weak")

    def test_medium_3d_positive(self):
        """3d 日均正流入 → medium。"""
        from src.got.nodes.aggregator import AggregatorNode
        capital = self._make_capital(
            {"半导体": 10.0},
            sector_flow_all_3d={"半导体": 5.0},
        )
        # Mock archive to return no consecutive data (so falls to medium)
        mock_series = {"半导体": [("20260825", -3.0), ("20260826", 8.0), ("20260827", 10.0)]}
        with patch("src.got.persistence.load_capital_flow_series", return_value=(mock_series, [])):
            passed, detail, strength, _evidence = self.node._check_accumulation_gate("半导体", capital)
        self.assertTrue(passed)
        self.assertEqual(strength, "medium")

    def test_strong_consecutive_3_days(self):
        """连续 3 日正流入 → strong。"""
        from src.got.nodes.aggregator import AggregatorNode
        capital = self._make_capital(
            {"半导体": 10.0},
            sector_flow_all_3d={"半导体": 5.0},
        )
        mock_series = {"半导体": [("20260825", 3.0), ("20260826", 8.0), ("20260827", 10.0)]}
        with patch("src.got.persistence.load_capital_flow_series", return_value=(mock_series, [])):
            passed, detail, strength, _evidence = self.node._check_accumulation_gate("半导体", capital)
        self.assertTrue(passed)
        self.assertEqual(strength, "strong")
        self.assertIn("3", detail)  # 应含连续天数

    def test_negative_today_fails(self):
        """当日负流入 → 闸门失败。"""
        from src.got.nodes.aggregator import AggregatorNode
        capital = self._make_capital({"半导体": -10.0})
        passed, detail, strength, _evidence = self.node._check_accumulation_gate("半导体", capital)
        self.assertFalse(passed)

    def test_missing_sector_flow_fails(self):
        """资金面数据缺失 → 闸门失败 + missing 三态（区分无信号与坏信号，调用方应转观察而非否决）。"""
        from src.got.nodes.aggregator import AggregatorNode
        from src.got.schemas import CapitalContext, CapitalEvidence
        capital = CapitalContext(
            status="failed",
            institutional_attitude="neutral",
            institutional_score=0.0,
            evidence=CapitalEvidence(),
        )
        passed, detail, strength, _evidence = self.node._check_accumulation_gate("半导体", capital)
        self.assertFalse(passed)
        self.assertEqual(strength, "missing")

    def test_unknown_sector_returns_missing(self):
        """板块不在资金流覆盖且无别名映射 → missing 而非 legacy。"""
        capital = self._make_capital({"半导体": -10.0})
        passed, detail, strength, _evidence = self.node._check_accumulation_gate("量子面料", capital)
        self.assertFalse(passed)
        self.assertEqual(strength, "missing")


class TestAmbushCandidateBackwardCompat(unittest.TestCase):
    """测试 AmbushCandidate accum_strength 向后兼容。"""

    def test_default_is_legacy(self):
        """默认值为 legacy。"""
        from src.got.schemas import AmbushCandidate
        c = AmbushCandidate(sector_name="测试", catalyst_score=0.5, category_tag="drift")
        self.assertEqual(c.accum_strength, "legacy")

    def test_explicit_value(self):
        """显式传入生效。"""
        from src.got.schemas import AmbushCandidate
        c = AmbushCandidate(
            sector_name="测试", catalyst_score=0.5, category_tag="drift",
            accum_strength="strong",
        )
        self.assertEqual(c.accum_strength, "strong")

    def test_old_json_compat(self):
        """旧 JSON 无 accum_strength → 默认 legacy。"""
        import json
        from src.got.schemas import AmbushCandidate
        old_json = json.loads(
            '{"sector_name": "测试", "catalyst_score": 0.5, "category_tag": "drift"}'
        )
        c = AmbushCandidate.model_validate(old_json)
        self.assertEqual(c.accum_strength, "legacy")


class TestSectorFlowWaterLevel(unittest.TestCase):
    """测试 v2.2 水位/状态字段（zscore_20d / streak_days / flow_history_days / meta）。

    水位字段只增不改分：3d/5d/主线连流仍按末 5 日口径，因此这里同时回归
    ``sector_flow_all_5d`` 末 5 日窗口，防止 21 日回读泄漏到旧字段。
    """

    @staticmethod
    def _make_data():
        import pandas as pd
        concept_df = pd.DataFrame({
            "名称": ["AI视频", "银行"],
            "今日净额": [42.0, -10.0],
        })
        return {"concept": concept_df, "timestamp": "mock"}

    @staticmethod
    def _make_series(values, start_day=1):
        """构造 [(YYYYMMDD, net), ...] 升序序列。"""
        return [
            (f"202601{start_day + i:02d}", float(v)) for i, v in enumerate(values)
        ]

    def test_zscore_streak_and_meta(self):
        """20 日历史：zscore_20d / 连流 / 历史天数 / meta 全量落位。"""
        from src.got.nodes.capital_analysis import CapitalAnalysisNode

        # 末 5 日 = [5, -5, 5, 5, 5] → 3d=5.0, 5d=3.0；连流（含当日 42>0）= 4
        hist = [5.0] * 16 + [-5.0, 5.0, 5.0, 5.0]
        series = {"AI视频": self._make_series(hist)}
        node = CapitalAnalysisNode()

        with patch.dict(os.environ, {"DISABLE_NODE3_MULTIDAY": "false"}), patch(
            "src.got.persistence.load_capital_flow_series",
            return_value=(series, []),
        ):
            _, ev = node._score_sector_flow(self._make_data(), sector_context=None)

        metrics = ev["sector_flow_metrics"]["AI视频"]
        current = 42.0
        observations = hist + [current]
        mean = sum(observations) / len(observations)
        variance = sum((v - mean) ** 2 for v in observations) / (
            len(observations) - 1
        )
        expected_z = round((current - mean) / (variance ** 0.5), 4)

        self.assertAlmostEqual(metrics["zscore_20d"], expected_z, places=4)
        self.assertEqual(metrics["zscore_20d_n"], 21)
        self.assertEqual(metrics["streak_days"], 4)
        self.assertEqual(metrics["flow_history_days"], 20)
        # 旧字段仍按末 5 日口径（不被 21 日回读改写）
        self.assertEqual(ev["sector_flow_all_5d"]["AI视频"], 3.0)

        meta = ev["flow_metrics_meta"]
        self.assertEqual(meta["archived_days"], 20)
        self.assertEqual(meta["boards_with_history"], 1)
        self.assertEqual(meta["zscore_ready"], 1)
        self.assertEqual(meta["source"], "capital_flow_series")

        # 无归档的另一板块：字段齐备、zscore=None、连流从当日起算
        bank = ev["sector_flow_metrics"]["银行"]
        self.assertIsNone(bank["zscore_20d"])
        self.assertEqual(bank["zscore_20d_n"], 1)
        self.assertEqual(bank["streak_days"], 0)
        self.assertEqual(bank["flow_history_days"], 0)

    def test_zscore_requires_five_observations(self):
        """3 日历史 + 当日 = 4 个观测 < 5 → zscore_20d=None。"""
        from src.got.nodes.capital_analysis import CapitalAnalysisNode

        series = {"AI视频": self._make_series([1.0, 2.0, 3.0])}
        node = CapitalAnalysisNode()
        with patch.dict(os.environ, {"DISABLE_NODE3_MULTIDAY": "false"}), patch(
            "src.got.persistence.load_capital_flow_series",
            return_value=(series, []),
        ):
            _, ev = node._score_sector_flow(self._make_data(), sector_context=None)

        metrics = ev["sector_flow_metrics"]["AI视频"]
        self.assertIsNone(metrics["zscore_20d"])
        self.assertEqual(metrics["zscore_20d_n"], 4)
        self.assertEqual(metrics["flow_history_days"], 3)
        self.assertEqual(ev["flow_metrics_meta"]["zscore_ready"], 0)

    def test_missing_archive_fail_open(self):
        """归档回读异常 → 不抛错，字段仍在，meta 归零，连流按当日计算。"""
        from src.got.nodes.capital_analysis import CapitalAnalysisNode

        node = CapitalAnalysisNode()
        with patch.dict(os.environ, {"DISABLE_NODE3_MULTIDAY": "false"}), patch(
            "src.got.persistence.load_capital_flow_series",
            side_effect=RuntimeError("archive boom"),
        ):
            _, ev = node._score_sector_flow(self._make_data(), sector_context=None)

        for board, expected_streak in (("AI视频", 1), ("银行", 0)):
            metrics = ev["sector_flow_metrics"][board]
            self.assertIn("zscore_20d", metrics)
            self.assertIn("zscore_20d_n", metrics)
            self.assertIn("streak_days", metrics)
            self.assertIn("flow_history_days", metrics)
            self.assertIsNone(metrics["zscore_20d"])
            self.assertEqual(metrics["zscore_20d_n"], 1)
            self.assertEqual(metrics["streak_days"], expected_streak)
            self.assertEqual(metrics["flow_history_days"], 0)

        self.assertEqual(ev["flow_metrics_meta"], {
            "archived_days": 0,
            "boards_with_history": 0,
            "zscore_ready": 0,
            "source": "capital_flow_series",
        })

    def test_disabled_multiday_skips_archive(self):
        """DISABLE_NODE3_MULTIDAY=true → 不读归档，水位字段退化为当日读数。"""
        from src.got.nodes.capital_analysis import CapitalAnalysisNode

        node = CapitalAnalysisNode()
        with patch.dict(os.environ, {"DISABLE_NODE3_MULTIDAY": "true"}), patch(
            "src.got.persistence.load_capital_flow_series"
        ) as loader:
            _, ev = node._score_sector_flow(self._make_data(), sector_context=None)

        loader.assert_not_called()
        self.assertEqual(ev["flow_metrics_meta"]["archived_days"], 0)
        metrics = ev["sector_flow_metrics"]["AI视频"]
        self.assertIsNone(metrics["zscore_20d"])
        self.assertEqual(metrics["streak_days"], 1)
        self.assertEqual(metrics["flow_history_days"], 0)


class TestSectorFlowMetricsArchiveRoundtrip(unittest.TestCase):
    """Stage 1 验收：sector_flow_metrics 不得在 CapitalEvidence 序列化时丢失。"""

    def test_metrics_survive_capital_context_dump(self):
        from src.got.schemas import CapitalContext, CapitalEvidence

        ev = {
            "sector_flow_all": {"AI视频": 42.0},
            "sector_flow_metrics": {
                "AI视频": {
                    "net": 42.0, "gross": 100.0, "flow_ratio": 0.42,
                    "zscore_20d": 1.25, "streak_days": 3, "flow_history_days": 20,
                },
            },
            "market_flow": {"boards": 1, "breadth": 1.0},
            "channels_excluded": ["融资融券"],
        }
        ctx = CapitalContext(
            status="normal", institutional_attitude="neutral", institutional_score=0.1,
            evidence=CapitalEvidence(sector_flow=ev),
        )
        dumped = ctx.model_dump(mode="python")["evidence"]["sector_flow"]
        self.assertIn("sector_flow_metrics", dumped)
        self.assertIn("market_flow", dumped)
        self.assertIn("channels_excluded", dumped)
        self.assertEqual(dumped["sector_flow_metrics"]["AI视频"]["zscore_20d"], 1.25)


class TestLoadCapitalFlowSeriesRequireClean(unittest.TestCase):
    """2026-12-08 P0：残缺日（THS 降级/分页截断）不得进入 zscore 基准序列。"""

    # 倒序（persistence 以 reverse=True 取最近归档）
    DIRS = ["20261204", "20261203", "20261202", "20261201", "20261130"]
    PAYLOADS = {
        "20261204": {
            "status": "degraded_concept_only",
            "data_quality_metrics": {},
            "evidence": {"sector_flow": {"sector_flow_all": {"AI视频": 9.0}}},
        },
        "20261203": {
            "status": "degraded_industry_only",
            "data_quality_metrics": {"ths_concept_rows": 120},
            "evidence": {"sector_flow": {"sector_flow_all": {"AI视频": 5.0}}},
        },
        "20261202": {
            "status": "normal",
            "data_quality_metrics": {"zscore_blocked": True},
            "evidence": {"sector_flow": {"sector_flow_all": {"AI视频": 6.0}}},
        },
        "20261201": {
            "status": "normal",
            "data_quality_metrics": {"zscore_blocked": False},
            "evidence": {"sector_flow": {"sector_flow_all": {"AI视频": 7.0}}},
        },
        "20261130": {
            "status": "normal",
            "evidence": {"sector_flow": {"sector_flow_all": {"AI视频": 8.0}}},
        },
    }

    def _run(self, require_clean: bool):
        from types import SimpleNamespace

        from src.got import persistence

        dirs = [SimpleNamespace(name=name) for name in self.DIRS]
        with patch.object(
            persistence, "_list_archive_dirs", return_value=dirs,
        ), patch.object(
            persistence, "_load_capital_json",
            side_effect=lambda path: self.PAYLOADS.get(path.name),
        ):
            return persistence.load_capital_flow_series(
                days=5, require_clean=require_clean,
            )

    def test_require_clean_skips_degraded_and_blocked_days(self):
        sector_series, _ = self._run(require_clean=True)
        self.assertEqual(
            sector_series["AI视频"],
            [("20261130", 8.0), ("20261201", 7.0)],
        )

    def test_default_keeps_all_days(self):
        sector_series, _ = self._run(require_clean=False)
        self.assertEqual(
            sector_series["AI视频"],
            [
                ("20261130", 8.0),
                ("20261201", 7.0),
                ("20261202", 6.0),
                ("20261203", 5.0),
                ("20261204", 9.0),
            ],
        )


if __name__ == "__main__":
    unittest.main()
