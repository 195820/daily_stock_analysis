# -*- coding: utf-8 -*-
"""
Phase 4 单元测试：Node 4 催化剂兑现轨迹扩展（PEAD 多窗口分析）。

覆盖：
1. _compute_multi_window_returns — T+1/3/5 收益计算
2. _determine_pead_direction — aligned / counter / neutral 判定
3. _find_event_date_index — 精确匹配 + 回退查找
4. _compute_sector_return — 修正后的 API 调用
5. check_and_record_realization — 集成多窗口 + PEAD 字段写入
6. get_pead_analysis_report — 分组统计报告
7. CatalystRealizationRecord 新字段向后兼容
"""

import os
import sys
import unittest
from datetime import date
from unittest.mock import patch, MagicMock

import pandas as pd

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


def _make_kline_df(rows):
    """构造板块 K 线 DataFrame。

    rows: [(date_str, open, close), ...]
    """
    return pd.DataFrame(rows, columns=["date", "open", "close"])


class TestComputeMultiWindowReturns(unittest.TestCase):
    """测试 _compute_multi_window_returns 多窗口收益计算。"""

    def setUp(self):
        from src.got.catalyst_realization import CatalystRealizationTracker
        self.tracker = CatalystRealizationTracker()

    def test_all_three_windows(self):
        """T+1/3/5 均有数据时全部返回。"""
        kline = _make_kline_df([
            ("2026-08-01", 100, 102),  # event_date (base)
            ("2026-08-04", 102, 105),  # T+1
            ("2026-08-05", 105, 104),  # T+2
            ("2026-08-06", 104, 108),  # T+3
            ("2026-08-07", 108, 107),  # T+4
            ("2026-08-08", 107, 110),  # T+5
        ])

        with patch.object(self.tracker, "_get_board_code", return_value=("880001", "exact")), \
             patch.object(self.tracker, "_fetch_board_kline", return_value=kline):
            result = self.tracker._compute_multi_window_returns("半导体", date(2026, 8, 1))

        self.assertIsNotNone(result["day_1"])
        self.assertIsNotNone(result["day_3"])
        self.assertIsNotNone(result["day_5"])
        # T+1: (105-102)/102*100 ≈ 2.94%
        self.assertAlmostEqual(result["day_1"], (105 - 102) / 102 * 100, places=2)
        # T+3: (108-102)/102*100 ≈ 5.88%
        self.assertAlmostEqual(result["day_3"], (108 - 102) / 102 * 100, places=2)
        # T+5: (110-102)/102*100 ≈ 7.84%
        self.assertAlmostEqual(result["day_5"], (110 - 102) / 102 * 100, places=2)

    def test_partial_windows(self):
        """K 线仅 3 行 → 只有 T+1，T+3/T+5 为 None。"""
        kline = _make_kline_df([
            ("2026-08-01", 100, 100),
            ("2026-08-04", 100, 105),
            ("2026-08-05", 105, 103),
        ])

        with patch.object(self.tracker, "_get_board_code", return_value=("880001", "exact")), \
             patch.object(self.tracker, "_fetch_board_kline", return_value=kline):
            result = self.tracker._compute_multi_window_returns("半导体", date(2026, 8, 1))

        self.assertIsNotNone(result["day_1"])
        self.assertIsNone(result["day_3"])
        self.assertIsNone(result["day_5"])
        self.assertEqual(result["max_window"], 1)

    def test_no_board_code(self):
        """板块代码查不到 → 全 None。"""
        with patch.object(self.tracker, "_get_board_code", return_value=(None, "unresolved")):
            result = self.tracker._compute_multi_window_returns("未知板块", date(2026, 8, 1))

        self.assertIsNone(result["day_1"])
        self.assertIsNone(result["max_window"])

    def test_event_date_not_found(self):
        """K 线中无 event_date → 全 None。"""
        kline = _make_kline_df([
            ("2026-07-01", 100, 102),
            ("2026-07-02", 102, 104),
        ])

        with patch.object(self.tracker, "_get_board_code", return_value=("880001", "exact")), \
             patch.object(self.tracker, "_fetch_board_kline", return_value=kline):
            result = self.tracker._compute_multi_window_returns("半导体", date(2026, 8, 1))

        self.assertIsNone(result["day_1"])

    def test_max_window_calculation(self):
        """max_window 应标记最大绝对收益出现的窗口。"""
        kline = _make_kline_df([
            ("2026-08-01", 100, 100),  # base
            ("2026-08-04", 100, 103),  # T+1: +3%
            ("2026-08-05", 103, 102),
            ("2026-08-06", 102, 97),   # T+3: -3%
            ("2026-08-07", 97, 96),
            ("2026-08-08", 96, 95),    # T+5: -5%
        ])

        with patch.object(self.tracker, "_get_board_code", return_value=("880001", "exact")), \
             patch.object(self.tracker, "_fetch_board_kline", return_value=kline):
            result = self.tracker._compute_multi_window_returns("半导体", date(2026, 8, 1))

        # T+5 绝对收益最大 (-5%)
        self.assertEqual(result["max_window"], 5)
        self.assertAlmostEqual(result["max_pct"], (95 - 100) / 100 * 100, places=2)

    def test_empty_kline(self):
        """K 线为空 → 全 None。"""
        with patch.object(self.tracker, "_get_board_code", return_value=("880001", "exact")), \
             patch.object(self.tracker, "_fetch_board_kline", return_value=pd.DataFrame()):
            result = self.tracker._compute_multi_window_returns("半导体", date(2026, 8, 1))

        self.assertIsNone(result["day_1"])


class TestDeterminePeadDirection(unittest.TestCase):
    """测试 _determine_pead_direction 方向判定。"""

    def setUp(self):
        from src.got.catalyst_realization import CatalystRealizationTracker
        self.tracker = CatalystRealizationTracker()

    def test_aligned_positive(self):
        """positive 事件 + 多数窗口正收益 → aligned。"""
        result = self.tracker._determine_pead_direction(
            "positive", {"day_1": 2.0, "day_3": 3.5, "day_5": 5.0}
        )
        self.assertEqual(result, "aligned")

    def test_counter_positive(self):
        """positive 事件 + 全部窗口负收益 → counter。"""
        result = self.tracker._determine_pead_direction(
            "positive", {"day_1": -1.0, "day_3": -2.0, "day_5": -3.0}
        )
        self.assertEqual(result, "counter")

    def test_neutral_mixed(self):
        """positive 事件 + 1正2负 → neutral（未达多数也未全反）。"""
        result = self.tracker._determine_pead_direction(
            "positive", {"day_1": 2.0, "day_3": -1.0, "day_5": -0.5}
        )
        self.assertEqual(result, "neutral")

    def test_aligned_negative(self):
        """negative 事件 + 多数窗口负收益 → aligned。"""
        result = self.tracker._determine_pead_direction(
            "negative", {"day_1": -2.0, "day_3": -1.5, "day_5": -3.0}
        )
        self.assertEqual(result, "aligned")

    def test_binary_aligned(self):
        """binary 事件 + 大幅波动（|r|>1%）→ aligned。"""
        result = self.tracker._determine_pead_direction(
            "binary", {"day_1": 3.0, "day_3": -2.5, "day_5": 4.0}
        )
        self.assertEqual(result, "aligned")

    def test_binary_counter(self):
        """binary 事件 + 全部小幅波动（|r|<1%）→ counter。"""
        result = self.tracker._determine_pead_direction(
            "binary", {"day_1": 0.5, "day_3": -0.3, "day_5": 0.8}
        )
        self.assertEqual(result, "counter")

    def test_no_data(self):
        """全部 None → neutral。"""
        result = self.tracker._determine_pead_direction(
            "positive", {"day_1": None, "day_3": None, "day_5": None}
        )
        self.assertEqual(result, "neutral")

    def test_partial_data_aligned(self):
        """只有 1 个窗口有数据且方向一致 → aligned。"""
        result = self.tracker._determine_pead_direction(
            "positive", {"day_1": 2.0, "day_3": None, "day_5": None}
        )
        self.assertEqual(result, "aligned")


class TestCheckDirection(unittest.TestCase):
    """测试 _check_direction 三合法值判定（OPEN-D10 验收：direction 已收窄为价格语义）。"""

    def setUp(self):
        from src.got.catalyst_realization import CatalystRealizationTracker
        self.tracker = CatalystRealizationTracker()

    def test_positive(self):
        """positive：正收益命中，零/负收益不命中。"""
        self.assertTrue(self.tracker._check_direction("positive", 1.0))
        self.assertFalse(self.tracker._check_direction("positive", 0.0))
        self.assertFalse(self.tracker._check_direction("positive", -1.0))

    def test_negative(self):
        """negative：负收益命中，正收益不命中。"""
        self.assertTrue(self.tracker._check_direction("negative", -1.0))
        self.assertFalse(self.tracker._check_direction("negative", 1.0))

    def test_binary(self):
        """binary：|r|>2% 视为命中，小波动不命中（边界 2.0 不算）。"""
        self.assertTrue(self.tracker._check_direction("binary", 3.0))
        self.assertTrue(self.tracker._check_direction("binary", -3.0))
        self.assertFalse(self.tracker._check_direction("binary", 1.0))
        self.assertFalse(self.tracker._check_direction("binary", 2.0))

    def test_illegal_type_semantic_returns_false(self):
        """drift/fade 不再是合法 direction（事件类型归 category_tag），应恒 False。"""
        self.assertFalse(self.tracker._check_direction("drift", 5.0))
        self.assertFalse(self.tracker._check_direction("fade", 5.0))


class TestFindEventDateIndex(unittest.TestCase):
    """测试 _find_event_date_index 日期查找。"""

    def test_exact_string_match(self):
        """日期列是字符串，精确匹配。"""
        from src.got.catalyst_realization import CatalystRealizationTracker
        df = _make_kline_df([
            ("2026-08-01", 100, 100),
            ("2026-08-04", 100, 105),
            ("2026-08-05", 105, 103),
        ])
        idx = CatalystRealizationTracker._find_event_date_index(df, date(2026, 8, 4))
        self.assertEqual(idx, 1)

    def test_fallback_nearby(self):
        """精确匹配失败，回退到 ±1 天。"""
        from src.got.catalyst_realization import CatalystRealizationTracker
        # event_date 是周末，K 线只有周五
        df = _make_kline_df([
            ("2026-07-31", 100, 100),  # 周五
            ("2026-08-03", 100, 105),  # 周一
        ])
        # 8/1 是周六，应回退到 7/31 或 8/3
        idx = CatalystRealizationTracker._find_event_date_index(df, date(2026, 8, 1))
        self.assertIsNotNone(idx)

    def test_not_found(self):
        """超出回退范围 → None。"""
        from src.got.catalyst_realization import CatalystRealizationTracker
        df = _make_kline_df([
            ("2026-07-01", 100, 100),
        ])
        idx = CatalystRealizationTracker._find_event_date_index(df, date(2026, 8, 1))
        self.assertIsNone(idx)


class TestCheckAndRecordRealization(unittest.TestCase):
    """测试 check_and_record_realization 集成多窗口 + PEAD。"""

    def _make_mock_record(self):
        """构造 mock CatalystRealizationRecord"""
        record = MagicMock()
        record.event_id = "test_event_001"
        record.sector = "半导体"
        record.event_date = date(2026, 8, 1)
        record.direction = "positive"
        record.is_realized = False
        return record

    def test_writes_multi_window_fields(self):
        """兑现时写入 day_1/3/5_return + max_return_window + pead_direction。"""
        from src.got.catalyst_realization import CatalystRealizationTracker
        tracker = CatalystRealizationTracker()

        mock_record = self._make_mock_record()
        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.all.return_value = [mock_record]
        tracker.db.get_session = MagicMock()
        tracker.db.get_session.return_value.__enter__ = MagicMock(return_value=mock_session)
        tracker.db.get_session.return_value.__exit__ = MagicMock(return_value=False)

        window_returns = {"day_1": 2.0, "day_3": 3.5, "day_5": 5.0, "max_window": 5, "max_pct": 5.0}
        with patch.object(tracker, "_compute_multi_window_returns", return_value=window_returns):
            count = tracker.check_and_record_realization(target_date=date(2026, 8, 10))

        self.assertEqual(count, 1)
        self.assertTrue(mock_record.is_realized)
        self.assertEqual(mock_record.day_1_return, 2.0)
        self.assertEqual(mock_record.day_3_return, 3.5)
        self.assertEqual(mock_record.day_5_return, 5.0)
        self.assertEqual(mock_record.max_return_window, 5)
        self.assertEqual(mock_record.max_return_pct, 5.0)
        self.assertEqual(mock_record.pead_direction, "aligned")

    def test_skips_when_no_window_data(self):
        """多窗口全无数据 → 跳过，不标记兑现。"""
        from src.got.catalyst_realization import CatalystRealizationTracker
        tracker = CatalystRealizationTracker()

        mock_record = self._make_mock_record()
        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.all.return_value = [mock_record]
        tracker.db.get_session = MagicMock()
        tracker.db.get_session.return_value.__enter__ = MagicMock(return_value=mock_session)
        tracker.db.get_session.return_value.__exit__ = MagicMock(return_value=False)

        no_data = {"day_1": None, "day_3": None, "day_5": None, "max_window": None, "max_pct": None}
        with patch.object(tracker, "_compute_multi_window_returns", return_value=no_data):
            count = tracker.check_and_record_realization(target_date=date(2026, 8, 10))

        self.assertEqual(count, 0)
        self.assertFalse(mock_record.is_realized)


class TestGetPeadAnalysisReport(unittest.TestCase):
    """测试 get_pead_analysis_report 分组统计。"""

    def test_empty_returns_zero_report(self):
        """无已兑现事件 → 全零报告。"""
        from src.got.catalyst_realization import CatalystRealizationTracker
        tracker = CatalystRealizationTracker()

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.all.return_value = []
        tracker.db.get_session = MagicMock()
        tracker.db.get_session.return_value.__enter__ = MagicMock(return_value=mock_session)
        tracker.db.get_session.return_value.__exit__ = MagicMock(return_value=False)

        report = tracker.get_pead_analysis_report()
        self.assertEqual(report["total_realized"], 0)
        self.assertEqual(report["overall"]["avg_day_1"], 0)

    def test_grouped_stats(self):
        """多事件按 event_type 分组统计。"""
        from src.got.catalyst_realization import CatalystRealizationTracker
        tracker = CatalystRealizationTracker()

        records = []
        for i, (etype, d1, d3, d5, pead) in enumerate([
            ("earnings", 2.0, 3.0, 5.0, "aligned"),
            ("earnings", 1.0, 2.0, 4.0, "aligned"),
            ("narrative", -1.0, -2.0, -3.0, "counter"),
        ]):
            r = MagicMock()
            r.event_type = etype
            r.category_tag = "drift"
            r.day_1_return = d1
            r.day_3_return = d3
            r.day_5_return = d5
            r.max_return_window = 5
            r.max_return_pct = d5
            r.pead_direction = pead
            records.append(r)

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.all.return_value = records
        tracker.db.get_session = MagicMock()
        tracker.db.get_session.return_value.__enter__ = MagicMock(return_value=mock_session)
        tracker.db.get_session.return_value.__exit__ = MagicMock(return_value=False)

        report = tracker.get_pead_analysis_report()
        self.assertEqual(report["total_realized"], 3)

        # earnings 分组：2 个事件，avg_day_1 = 1.5
        earnings = report["by_event_type"]["earnings"]
        self.assertEqual(earnings["count"], 2)
        self.assertAlmostEqual(earnings["avg_day_1"], 1.5)
        self.assertAlmostEqual(earnings["aligned_rate"], 1.0)

        # narrative 分组：1 个事件，aligned_rate = 0
        narrative = report["by_event_type"]["narrative"]
        self.assertEqual(narrative["count"], 1)
        self.assertAlmostEqual(narrative["aligned_rate"], 0.0)

        # category_tag 分组
        self.assertIn("drift", report["by_category_tag"])


class TestComputeIntervalReturn(unittest.TestCase):
    """测试纯函数 compute_interval_return 区间收益计算。"""

    def test_percent_return_and_date_filtering(self):
        """按 [start, end] 过滤，首行 open → 末行 close 计算百分比收益。"""
        from src.got.catalyst_realization import compute_interval_return

        df = _make_kline_df([
            ("2026-07-31", 50, 51),    # 区间前，应排除
            ("2026-08-03", 100, 102),  # start
            ("2026-08-04", 102, 104),
            ("2026-08-05", 104, 110),  # end
            ("2026-08-06", 110, 200),  # 区间后，应排除
        ])
        ret = compute_interval_return(df, date(2026, 8, 3), date(2026, 8, 5))
        self.assertAlmostEqual(ret, (110 - 100) / 100 * 100, places=6)

    def test_no_row_mutation(self):
        from src.got.catalyst_realization import compute_interval_return

        df = _make_kline_df([
            ("2026-08-03", 100, 102),
            ("2026-08-04", 102, 105),
        ])
        original = df.copy(deep=True)
        ret = compute_interval_return(df, date(2026, 8, 3), date(2026, 8, 4))
        self.assertIsNotNone(ret)
        self.assertTrue(df.equals(original))
        self.assertEqual(list(df.columns), ["date", "open", "close"])

    def test_fail_open_none(self):
        from src.got.catalyst_realization import compute_interval_return

        start, end = date(2026, 8, 3), date(2026, 8, 5)
        self.assertIsNone(compute_interval_return(None, start, end))
        self.assertIsNone(compute_interval_return(pd.DataFrame(), start, end))
        # 区间内不足两行
        one_row = _make_kline_df([("2026-08-03", 100, 102)])
        self.assertIsNone(compute_interval_return(one_row, start, end))
        # 无重叠日期
        outside = _make_kline_df([
            ("2026-07-01", 100, 102),
            ("2026-07-02", 102, 104),
        ])
        self.assertIsNone(compute_interval_return(outside, start, end))
        # 起始 open 非正
        zero_open = _make_kline_df([
            ("2026-08-03", 0, 102),
            ("2026-08-04", 102, 104),
        ])
        self.assertIsNone(compute_interval_return(zero_open, start, end))
        # 非法日期 / 缺列
        self.assertIsNone(compute_interval_return(
            _make_kline_df([("2026-08-03", 100, 102), ("2026-08-04", 102, 104)]),
            "not-a-date", end,
        ))
        bad_cols = pd.DataFrame([{"date": "2026-08-03"}])
        self.assertIsNone(compute_interval_return(bad_cols, start, end))


class TestComputeSectorIntervalReturn(unittest.TestCase):
    """测试 compute_sector_interval_return 基准超额与缓存。"""

    def setUp(self):
        from src.got.catalyst_realization import CatalystRealizationTracker
        self.tracker = CatalystRealizationTracker()

    def _sector_df(self):
        return _make_kline_df([
            ("2026-07-31", 50, 51),
            ("2026-08-03", 100, 102),
            ("2026-08-04", 102, 104),
            ("2026-08-05", 104, 110),
            ("2026-08-06", 110, 120),
        ])

    def test_benchmark_excess_and_caching(self):
        fetcher = MagicMock()
        fetcher.get_daily_data.return_value = _make_kline_df([
            ("2026-08-03", 100, 101),
            ("2026-08-04", 101, 101),
            ("2026-08-05", 101, 102),
        ])
        with patch.object(
            self.tracker, "_get_board_code", return_value=("880001", "exact"),
        ), patch.object(
            self.tracker, "_fetch_board_kline", return_value=self._sector_df(),
        ):
            first = self.tracker.compute_sector_interval_return(
                "半导体", date(2026, 8, 3), date(2026, 8, 5),
                fetcher=fetcher,
            )
            second = self.tracker.compute_sector_interval_return(
                "半导体", "2026-08-03", "2026-08-05", fetcher=fetcher,
            )

        self.assertIsNotNone(first)
        self.assertAlmostEqual(first["sector_return_pct"], 10.0, places=6)
        self.assertAlmostEqual(first["benchmark_return_pct"], 2.0, places=6)
        self.assertAlmostEqual(first["excess_return_pct"], 8.0, places=6)
        self.assertEqual(first["start_date"], "2026-08-03")
        self.assertEqual(first["end_date"], "2026-08-05")
        self.assertEqual(second, first)
        # 缓存命中：不重复拉取板块/基准 K 线（基准统一按最大窗口 60 天拉取）
        fetcher.get_daily_data.assert_called_once_with("000300.SH", days=60)

    def test_benchmark_tuple_return_unpacked(self):
        """DataFetcherManager.get_daily_data 返回 (DataFrame, source) 元组时正确解包。"""
        fetcher = MagicMock()
        fetcher.get_daily_data.return_value = (
            _make_kline_df([
                ("2026-08-03", 100, 101),
                ("2026-08-04", 101, 101),
                ("2026-08-05", 101, 102),
            ]),
            "eastmoney",
        )
        with patch.object(
            self.tracker, "_get_board_code", return_value=("880001", "exact"),
        ), patch.object(
            self.tracker, "_fetch_board_kline", return_value=self._sector_df(),
        ):
            result = self.tracker.compute_sector_interval_return(
                "半导体", date(2026, 8, 3), date(2026, 8, 5),
                fetcher=fetcher,
            )

        self.assertIsNotNone(result)
        self.assertAlmostEqual(result["sector_return_pct"], 10.0, places=6)
        self.assertAlmostEqual(result["benchmark_return_pct"], 2.0, places=6)
        self.assertAlmostEqual(result["excess_return_pct"], 8.0, places=6)

    def test_benchmark_empty_df_warns_and_fail_open(self):
        """空 DataFrame 基准结果记录 warning，仍返回板块收益且基准/超额为 None。"""
        fetcher = MagicMock()
        fetcher.get_daily_data.return_value = pd.DataFrame(
            columns=["date", "open", "close"]
        )
        with patch.object(
            self.tracker, "_get_board_code", return_value=("880001", "exact"),
        ), patch.object(
            self.tracker, "_fetch_board_kline", return_value=self._sector_df(),
        ), self.assertLogs(
            "src.got.catalyst_realization", level="WARNING"
        ) as logs:
            result = self.tracker.compute_sector_interval_return(
                "半导体", date(2026, 8, 3), date(2026, 8, 5),
                fetcher=fetcher,
            )

        self.assertIsNotNone(result)
        self.assertAlmostEqual(result["sector_return_pct"], 10.0, places=6)
        self.assertIsNone(result["benchmark_return_pct"])
        self.assertIsNone(result["excess_return_pct"])
        self.assertTrue(
            any("基准 000300.SH" in line for line in logs.output)
        )

    def test_benchmark_non_dataframe_warns_and_fail_open(self):
        """非 DataFrame 基准结果（如 None）记录 warning 且 fail-open。"""
        fetcher = MagicMock()
        fetcher.get_daily_data.return_value = None
        with patch.object(
            self.tracker, "_get_board_code", return_value=("880001", "exact"),
        ), patch.object(
            self.tracker, "_fetch_board_kline", return_value=self._sector_df(),
        ), self.assertLogs(
            "src.got.catalyst_realization", level="WARNING"
        ):
            result = self.tracker.compute_sector_interval_return(
                "半导体", date(2026, 8, 3), date(2026, 8, 5),
                fetcher=fetcher,
            )

        self.assertIsNotNone(result)
        self.assertAlmostEqual(result["sector_return_pct"], 10.0, places=6)
        self.assertIsNone(result["benchmark_return_pct"])
        self.assertIsNone(result["excess_return_pct"])

    def test_benchmark_unavailable_still_returns_sector(self):
        fetcher = MagicMock()
        fetcher.get_daily_data.side_effect = RuntimeError("benchmark down")
        with patch.object(
            self.tracker, "_get_board_code", return_value=("880001", "exact"),
        ), patch.object(
            self.tracker, "_fetch_board_kline", return_value=self._sector_df(),
        ), self.assertLogs(
            "src.got.catalyst_realization", level="WARNING"
        ):
            result = self.tracker.compute_sector_interval_return(
                "半导体", date(2026, 8, 3), date(2026, 8, 5),
                fetcher=fetcher,
            )

        self.assertIsNotNone(result)
        self.assertAlmostEqual(result["sector_return_pct"], 10.0, places=6)
        self.assertIsNone(result["benchmark_return_pct"])
        self.assertIsNone(result["excess_return_pct"])

    def test_benchmark_requested_once_across_sectors_and_ranges(self):
        """多个板块/多个日期范围共享实例级基准缓存，只请求基准 1 次。"""
        fetcher = MagicMock()
        fetcher.get_daily_data.return_value = (
            _make_kline_df([
                ("2026-08-03", 100, 101),
                ("2026-08-04", 101, 101),
                ("2026-08-05", 101, 102),
                ("2026-08-06", 102, 104),
            ]),
            "eastmoney",
        )
        with patch.object(
            self.tracker, "_get_board_code", return_value=("880001", "exact"),
        ), patch.object(
            self.tracker, "_fetch_board_kline", return_value=self._sector_df(),
        ):
            r1 = self.tracker.compute_sector_interval_return(
                "半导体", date(2026, 8, 3), date(2026, 8, 5),
                fetcher=fetcher,
            )
            r2 = self.tracker.compute_sector_interval_return(
                "半导体", date(2026, 8, 3), date(2026, 8, 6),
                fetcher=fetcher,
            )
            r3 = self.tracker.compute_sector_interval_return(
                "消费电子", date(2026, 8, 3), date(2026, 8, 5),
                fetcher=fetcher,
            )

        self.assertIsNotNone(r1)
        self.assertIsNotNone(r2)
        self.assertIsNotNone(r3)
        self.assertAlmostEqual(r2["benchmark_return_pct"], 4.0, places=6)
        self.assertEqual(fetcher.get_daily_data.call_count, 1)
        fetcher.get_daily_data.assert_called_once_with("000300.SH", days=60)

    def test_accepts_board_code_directly(self):
        fetcher = MagicMock()
        fetcher.get_daily_data.return_value = _make_kline_df([
            ("2026-08-03", 100, 100),
            ("2026-08-05", 100, 100),
        ])
        with patch.object(
            self.tracker, "_fetch_board_kline", return_value=self._sector_df(),
        ) as fetch_kline:
            result = self.tracker.compute_sector_interval_return(
                "880001", date(2026, 8, 3), date(2026, 8, 5),
                fetcher=fetcher,
            )
        self.assertIsNotNone(result)
        fetch_kline.assert_called_once_with("880001", 14)

    def test_fail_open_on_sector_fetch_error(self):
        fetcher = MagicMock()
        with patch.object(
            self.tracker, "_get_board_code", return_value=("880001", "exact"),
        ), patch.object(
            self.tracker, "_fetch_board_kline", side_effect=RuntimeError("kline down"),
        ):
            result = self.tracker.compute_sector_interval_return(
                "半导体", date(2026, 8, 3), date(2026, 8, 5),
                fetcher=fetcher,
            )
        self.assertIsNone(result)

    def test_compute_sector_return_refactored_contract_unchanged(self):
        with patch.object(
            self.tracker, "_get_board_code", return_value=("880001", "exact"),
        ), patch.object(
            self.tracker, "_fetch_board_kline", return_value=self._sector_df(),
        ):
            ret = self.tracker._compute_sector_return(
                "半导体", date(2026, 8, 3), date(2026, 8, 5),
            )
        self.assertAlmostEqual(ret, 10.0, places=6)


class TestCatalystRealizationRecordBackwardCompat(unittest.TestCase):
    """测试 CatalystRealizationRecord 新字段向后兼容。"""

    def test_new_columns_exist(self):
        """新字段在 ORM 模型上存在。"""
        from src.storage import CatalystRealizationRecord
        self.assertTrue(hasattr(CatalystRealizationRecord, "day_1_return"))
        self.assertTrue(hasattr(CatalystRealizationRecord, "day_3_return"))
        self.assertTrue(hasattr(CatalystRealizationRecord, "day_5_return"))
        self.assertTrue(hasattr(CatalystRealizationRecord, "max_return_window"))
        self.assertTrue(hasattr(CatalystRealizationRecord, "max_return_pct"))
        self.assertTrue(hasattr(CatalystRealizationRecord, "pead_direction"))

    def test_new_columns_nullable(self):
        """新字段均 nullable（默认 None），旧记录不受影响。"""
        from src.storage import CatalystRealizationRecord
        for col_name in ("day_1_return", "day_3_return", "day_5_return",
                         "max_return_window", "max_return_pct", "pead_direction"):
            col = CatalystRealizationRecord.__table__.columns[col_name]
            self.assertTrue(col.nullable, f"{col_name} should be nullable")


if __name__ == "__main__":
    unittest.main()
