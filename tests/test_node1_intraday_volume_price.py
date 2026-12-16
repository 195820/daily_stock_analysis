"""Node 1 盘中 T-0 未收盘日线量价口径测试（无网络）。"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime

import pandas as pd
import pytest

from src.got import indicators
from src.got.nodes import market_analysis as ma


def _make_distortion_df(n_rows: int = 7, end: date = date(2026, 12, 15)) -> pd.DataFrame:
    """构造 T-0 半日低量导致量价分被压低的 7 行数据。

    lookback=5 时：
    - 默认（含 T-0 低量）：量比 ~1.03 → 涨势缩量 +0.3
    - exclude 丢弃 T-0：前一日放量 200，量比 1.67 → 放量上涨 +1.0
    - scale(0.75)：T-0 量 130/0.75=173.3，量比 1.29 → 放量上涨 +1.0
    """
    dates = pd.date_range(end=pd.Timestamp(end), periods=7, freq="B")
    closes = [10.0 + i * 0.1 for i in range(7)]
    volumes = [100, 100, 100, 100, 100, 200, 130]
    return pd.DataFrame(
        {
            "date": dates,
            "open": [c - 0.05 for c in closes],
            "high": [c + 0.1 for c in closes],
            "low": [c - 0.1 for c in closes],
            "close": closes,
            "volume": volumes,
        }
    )


def _make_long_df(n_rows: int = 80, end: date = date(2026, 12, 15)) -> pd.DataFrame:
    dates = pd.date_range(end=pd.Timestamp(end), periods=n_rows, freq="B")
    closes = [10.0 + i * 0.01 for i in range(n_rows)]
    volumes = [100.0] * n_rows
    # 尾部 7 行复刻 _make_distortion_df 的量能结构
    volumes[-7:] = [100.0, 100.0, 100.0, 100.0, 100.0, 200.0, 130.0]
    return pd.DataFrame(
        {
            "date": dates,
            "open": [c - 0.01 for c in closes],
            "high": [c + 0.02 for c in closes],
            "low": [c - 0.02 for c in closes],
            "close": closes,
            "volume": volumes,
        }
    )


def test_volume_price_default_unchanged_and_no_mutation():
    df = _make_distortion_df()
    snapshot = df.copy(deep=True)

    default_score = indicators.calculate_volume_price_score(df, lookback=5)
    explicit_default = indicators.calculate_volume_price_score(
        df, lookback=5, exclude_last_bar=False, last_bar_volume_scale=None
    )

    assert default_score == pytest.approx(0.3)
    assert explicit_default == default_score
    pd.testing.assert_frame_equal(df, snapshot)


def test_volume_price_exclude_and_scale_fix_partial_bar():
    df = _make_distortion_df()
    snapshot = df.copy(deep=True)

    # 无保护：T-0 半日成交量拖累量比 → 缩量上涨 +0.3
    assert indicators.calculate_volume_price_score(df, lookback=5) == pytest.approx(0.3)
    # exclude：丢弃未收盘 T-0 K 线 → 前一日放量上涨 +1.0
    assert indicators.calculate_volume_price_score(
        df, lookback=5, exclude_last_bar=True
    ) == pytest.approx(1.0)
    # scale：按会话进度放大 T-0 量能 → 放量上涨 +1.0
    assert indicators.calculate_volume_price_score(
        df, lookback=5, last_bar_volume_scale=0.75
    ) == pytest.approx(1.0)
    pd.testing.assert_frame_equal(df, snapshot)


def test_volume_price_exclude_requires_enough_rows_after_drop():
    df = _make_distortion_df().iloc[:6]  # 恰好 lookback+1
    assert indicators.calculate_volume_price_score(df, lookback=5) != 0.0
    assert indicators.calculate_volume_price_score(
        df, lookback=5, exclude_last_bar=True
    ) == 0.0


def test_volume_price_scale_clipped():
    df = _make_distortion_df()
    default_score = indicators.calculate_volume_price_score(df, lookback=5)

    assert indicators.calculate_volume_price_score(
        df, lookback=5, last_bar_volume_scale=0.01
    ) == indicators.calculate_volume_price_score(
        df, lookback=5, last_bar_volume_scale=0.05
    )
    # >1.0 裁剪到 1.0，等价默认口径
    assert indicators.calculate_volume_price_score(
        df, lookback=5, last_bar_volume_scale=2.0
    ) == default_score
    # <=0 视为未启用
    assert indicators.calculate_volume_price_score(
        df, lookback=5, last_bar_volume_scale=0.0
    ) == default_score


def test_calculate_all_indicators_forwards_volume_price_settings():
    df = _make_long_df()
    default_result = indicators.calculate_all_indicators(df)
    exclude_result = indicators.calculate_all_indicators(df, exclude_last_bar=True)
    scale_result = indicators.calculate_all_indicators(df, last_bar_volume_scale=0.75)

    assert default_result["volume_price"] == pytest.approx(0.3)
    assert exclude_result["volume_price"] == pytest.approx(1.0)
    assert scale_result["volume_price"] == pytest.approx(1.0)


def test_policy_env_default_parsing_and_unknown_fallback(monkeypatch, caplog):
    monkeypatch.delenv(ma.INTRADAY_BAR_POLICY_ENV, raising=False)
    assert ma.get_node1_intraday_bar_policy() == "exclude"

    monkeypatch.setenv(ma.INTRADAY_BAR_POLICY_ENV, "   ")
    assert ma.get_node1_intraday_bar_policy() == "exclude"

    monkeypatch.setenv(ma.INTRADAY_BAR_POLICY_ENV, " SCALE ")
    assert ma.get_node1_intraday_bar_policy() == "scale"

    monkeypatch.setenv(ma.INTRADAY_BAR_POLICY_ENV, "keep")
    assert ma.get_node1_intraday_bar_policy() == "keep"

    monkeypatch.setenv(ma.INTRADAY_BAR_POLICY_ENV, "bogus")
    with caplog.at_level(logging.WARNING):
        assert ma.get_node1_intraday_bar_policy() == "exclude"
    assert "bogus" in caplog.text


def test_trading_session_progress_calibration():
    assert ma._trading_session_progress(datetime(2026, 12, 15, 9, 29)) == pytest.approx(0.0)
    assert ma._trading_session_progress(datetime(2026, 12, 15, 9, 30)) == pytest.approx(0.0)
    assert ma._trading_session_progress(datetime(2026, 12, 15, 11, 30)) == pytest.approx(2.0 / 3.0)
    assert ma._trading_session_progress(datetime(2026, 12, 15, 12, 30)) == pytest.approx(2.0 / 3.0)
    assert ma._trading_session_progress(datetime(2026, 12, 15, 13, 30)) == pytest.approx(0.75)
    assert ma._trading_session_progress(datetime(2026, 12, 15, 15, 0)) == pytest.approx(1.0)
    assert ma._trading_session_progress(None) == pytest.approx(0.75)


def test_t0_complete_resolution_rules():
    now_before_close = datetime(2026, 12, 15, 13, 30, tzinfo=ma._SHANGHAI_TZ)
    now_after_close = datetime(2026, 12, 15, 15, 0, tzinfo=ma._SHANGHAI_TZ)

    # 今天 + 15:00 前 → 未收盘
    assert ma._resolve_t0_bar_complete(date(2026, 12, 15), None, now_before_close) is False
    # 今天 + 15:00 后 → 已收盘
    assert ma._resolve_t0_bar_complete(date(2026, 12, 15), None, now_after_close) is True
    # 过去日期 → 已收盘
    assert ma._resolve_t0_bar_complete(date(2026, 12, 14), None, now_before_close) is True
    # 显式参数优先
    assert ma._resolve_t0_bar_complete(date(2026, 12, 15), True, now_before_close) is True
    assert ma._resolve_t0_bar_complete(date(2026, 12, 14), False, now_after_close) is False


def test_resolve_intraday_settings_only_applies_to_matching_incomplete_t0():
    df = _make_distortion_df(end=date(2026, 12, 15))
    now = datetime(2026, 12, 15, 13, 30, tzinfo=ma._SHANGHAI_TZ)

    # 匹配 T-0 且未收盘
    assert ma._resolve_intraday_volume_price_settings(
        df,
        business_as_of=date(2026, 12, 15),
        t0_bar_complete=False,
        policy="exclude",
        now=now,
    ) == (True, None)
    exclude, scale = ma._resolve_intraday_volume_price_settings(
        df,
        business_as_of=date(2026, 12, 15),
        t0_bar_complete=False,
        policy="scale",
        now=now,
    )
    assert exclude is False
    assert scale == pytest.approx(0.75)
    assert ma._resolve_intraday_volume_price_settings(
        df,
        business_as_of=date(2026, 12, 15),
        t0_bar_complete=False,
        policy="keep",
        now=now,
    ) == (False, None)

    # 已收盘 / 日期不匹配 → 全部 no-op
    for bar_complete in (True,):
        assert ma._resolve_intraday_volume_price_settings(
            df,
            business_as_of=date(2026, 12, 15),
            t0_bar_complete=bar_complete,
            policy="exclude",
            now=now,
        ) == (False, None)
    assert ma._resolve_intraday_volume_price_settings(
        df,
        business_as_of=date(2026, 12, 16),
        t0_bar_complete=False,
        policy="exclude",
        now=now,
    ) == (False, None)


def test_get_index_kline_normalizes_columns():
    class _Fetcher:
        def get_daily_data(self, code, days=250):
            return pd.DataFrame(
                {
                    "日期": ["2026-12-14", "2026-12-15"],
                    "开盘": [10.0, 10.1],
                    "收盘": [10.1, 10.2],
                    "最高": [10.2, 10.3],
                    "最低": [9.9, 10.0],
                    "成交量": [100, 130],
                }
            ), "fake"

    node = ma.MarketAnalysisNode(use_mock=False)
    df = node._get_index_kline(_Fetcher(), "399006.SZ", days=250)
    assert df is not None
    assert {"date", "open", "close", "volume"}.issubset(df.columns)
    assert ma._get_last_bar_date(df) == date(2026, 12, 15)


def test_node_run_passes_partial_bar_policy_to_indicators(monkeypatch):
    df = _make_long_df(end=date(2026, 12, 15))

    class _FakeFetcher:
        def get_daily_data(self, code, days=250):
            return df.copy(), "fake"

    node = ma.MarketAnalysisNode(use_mock=False)
    node._fetcher = _FakeFetcher()
    monkeypatch.setattr(node, "_fetch_realtime_index", lambda: {})
    monkeypatch.setattr(node, "_fetch_market_breadth", lambda fetcher: (None, "missing"))
    monkeypatch.setattr(
        ma,
        "_now_shanghai",
        lambda: datetime(2026, 12, 15, 13, 30, tzinfo=ma._SHANGHAI_TZ),
    )

    captured = []
    real_calc = ma.calculate_all_indicators

    def spy_calc(frame, *, exclude_last_bar=False, last_bar_volume_scale=None):
        captured.append((exclude_last_bar, last_bar_volume_scale))
        return real_calc(
            frame,
            exclude_last_bar=exclude_last_bar,
            last_bar_volume_scale=last_bar_volume_scale,
        )

    monkeypatch.setattr(ma, "calculate_all_indicators", spy_calc)

    timeframe_calls = []
    original_tf = node._calculate_timeframe_signals

    def spy_tf(frame, *, exclude_last_bar=False, last_bar_volume_scale=None):
        timeframe_calls.append((exclude_last_bar, last_bar_volume_scale))
        return original_tf(
            frame,
            exclude_last_bar=exclude_last_bar,
            last_bar_volume_scale=last_bar_volume_scale,
        )

    monkeypatch.setattr(node, "_calculate_timeframe_signals", spy_tf)

    # 默认策略 exclude：未收盘 T-0 被丢弃
    monkeypatch.delenv(ma.INTRADAY_BAR_POLICY_ENV, raising=False)
    asyncio.run(node.run(as_of=date(2026, 12, 15), bar_complete=False))
    assert captured
    assert all(item == (True, None) for item in captured)
    assert timeframe_calls
    assert all(item == (True, None) for item in timeframe_calls)

    # scale：传递 13:30 会话进度 0.75
    captured.clear()
    timeframe_calls.clear()
    monkeypatch.setenv(ma.INTRADAY_BAR_POLICY_ENV, "scale")
    asyncio.run(node.run(as_of=date(2026, 12, 15), bar_complete=False))
    assert captured
    for exclude_last_bar, scale in captured:
        assert exclude_last_bar is False
        assert scale == pytest.approx(0.75)
    assert timeframe_calls
    for exclude_last_bar, scale in timeframe_calls:
        assert exclude_last_bar is False
        assert scale == pytest.approx(0.75)

    # keep：显式保持旧行为
    captured.clear()
    timeframe_calls.clear()
    monkeypatch.setenv(ma.INTRADAY_BAR_POLICY_ENV, "keep")
    asyncio.run(node.run(as_of=date(2026, 12, 15), bar_complete=False))
    assert all(item == (False, None) for item in captured)
    assert all(item == (False, None) for item in timeframe_calls)

    # T-0 已收盘：即使 policy=exclude 也 no-op
    captured.clear()
    timeframe_calls.clear()
    monkeypatch.setenv(ma.INTRADAY_BAR_POLICY_ENV, "exclude")
    asyncio.run(node.run(as_of=date(2026, 12, 15), bar_complete=True))
    assert all(item == (False, None) for item in captured)
    assert all(item == (False, None) for item in timeframe_calls)
