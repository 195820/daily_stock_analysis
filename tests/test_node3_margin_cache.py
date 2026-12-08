# -*- coding: utf-8 -*-
"""Node 3 v2.0 SSE 两融 T-1 缓存（margin_cache）单测。

覆盖：
1. 缓存目录 env 覆盖 / 缺失 / 损坏 / NaN 清洗
2. 抓取重试、超时、原子落盘
3. CLI 用 prev_trading_day 刷新 T-1（支持 --days-back）
"""

import json
import time
from datetime import date

import pandas as pd

from src.got import capital_position as cp
from src.got.node3 import margin_cache


def _sse_frame() -> pd.DataFrame:
    return pd.DataFrame({
        "标的证券代码": ["600000", "510300"],
        "标的证券简称": ["浦发银行", "沪深300ETF"],
        "融资余额": [1e9, 5e8],
        "融资买入额": [2e8, 1e8],
        "融资偿还额": [1e8, 0.5e8],
    })


# ─────────────────────────── 目录 / 读取 ───────────────────────────

def test_cache_dir_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("GOT_NODE3_SSE_MARGIN_CACHE_DIR", str(tmp_path))
    assert margin_cache.cache_dir() == tmp_path


def test_cache_dir_default(monkeypatch):
    monkeypatch.delenv("GOT_NODE3_SSE_MARGIN_CACHE_DIR", raising=False)
    assert str(margin_cache.cache_dir()).replace("\\", "/") == "data/node3_cache/sse_margin"


def test_load_missing_returns_none(monkeypatch, tmp_path):
    monkeypatch.setenv("GOT_NODE3_SSE_MARGIN_CACHE_DIR", str(tmp_path))
    assert margin_cache.load_sse_margin("2026-12-07") is None
    assert margin_cache.load_sse_margin("not-a-day") is None


def test_load_corrupt_returns_none(monkeypatch, tmp_path):
    monkeypatch.setenv("GOT_NODE3_SSE_MARGIN_CACHE_DIR", str(tmp_path))
    (tmp_path / "20261207.json").write_text("{not json", encoding="utf-8")
    assert margin_cache.load_sse_margin(date(2026, 12, 7)) is None


def test_load_sanitizes_nan_and_roundtrips(monkeypatch, tmp_path):
    monkeypatch.setenv("GOT_NODE3_SSE_MARGIN_CACHE_DIR", str(tmp_path))
    payload = {
        "as_of": "2026-12-07",
        "fetched_at": "2026-12-08T08:00:00",
        "rows": {
            "600000": {"name": "浦发银行", "balance": "nan", "buy": 2e8, "repay": None},
            "bad": "not-a-row",
        },
    }
    (tmp_path / "20261207.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    rows = margin_cache.load_sse_margin("20261207")
    assert rows == {
        "600000": {"name": "浦发银行", "balance": None, "buy": 2e8, "repay": None},
    }


# ─────────────────────────── 抓取 / 落盘 ───────────────────────────

def test_refresh_writes_atomic_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("GOT_NODE3_SSE_MARGIN_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(margin_cache, "_fetch_sse_frame", lambda ymd: _sse_frame())

    rows = margin_cache.refresh_sse_margin("2026-12-07")

    assert rows["600000"]["balance"] == 1e9
    assert rows["600000"]["name"] == "浦发银行"
    cached = tmp_path / "20261207.json"
    assert cached.exists()
    assert not list(tmp_path.glob("*.tmp"))
    payload = json.loads(cached.read_text(encoding="utf-8"))
    assert payload["as_of"] == "2026-12-07"
    assert payload["rows"] == rows
    assert margin_cache.load_sse_margin(date(2026, 12, 7)) == rows


def test_refresh_retries_then_succeeds(monkeypatch, tmp_path):
    monkeypatch.setenv("GOT_NODE3_SSE_MARGIN_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(margin_cache.time, "sleep", lambda _seconds: None)
    calls = []

    def _flaky(ymd):
        calls.append(ymd)
        if len(calls) < 3:
            raise ConnectionError("timeout")
        return _sse_frame()

    monkeypatch.setattr(margin_cache, "_fetch_sse_frame", _flaky)
    rows = margin_cache.refresh_sse_margin("2026-12-07", retries=2)

    assert len(calls) == 3
    assert rows["600000"]["balance"] == 1e9


def test_refresh_all_attempts_fail_returns_empty(monkeypatch, tmp_path):
    monkeypatch.setenv("GOT_NODE3_SSE_MARGIN_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(margin_cache.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        margin_cache, "_fetch_sse_frame", lambda ymd: (_ for _ in ()).throw(ConnectionError("down"))
    )

    assert margin_cache.refresh_sse_margin("2026-12-07", retries=1) == {}
    assert not (tmp_path / "20261207.json").exists()


def test_refresh_timeout_returns_empty(monkeypatch, tmp_path):
    monkeypatch.setenv("GOT_NODE3_SSE_MARGIN_CACHE_DIR", str(tmp_path))

    def _slow(ymd):
        time.sleep(0.8)
        return _sse_frame()

    monkeypatch.setattr(margin_cache, "_fetch_sse_frame", _slow)
    started = time.monotonic()
    assert margin_cache.refresh_sse_margin("2026-12-07", timeout=0.05, retries=0) == {}
    assert time.monotonic() - started < 0.5
    assert not (tmp_path / "20261207.json").exists()


def test_refresh_empty_frame_does_not_poison_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("GOT_NODE3_SSE_MARGIN_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(margin_cache, "_fetch_sse_frame", lambda ymd: pd.DataFrame())

    assert margin_cache.refresh_sse_margin("2026-12-07") == {}
    assert margin_cache.load_sse_margin("2026-12-07") is None


# ─────────────────────────── CLI ───────────────────────────

def test_main_refreshes_prev_trading_days(monkeypatch):
    mapping = {date(2026, 12, 8): date(2026, 12, 7), date(2026, 12, 7): date(2026, 12, 4)}
    monkeypatch.setattr(cp, "prev_trading_day", lambda day: mapping.get(day))
    seen = []

    def _fake_refresh(day, **_kwargs):
        seen.append(day)
        return {"600000": {"name": "浦发银行", "balance": 1e9, "buy": None, "repay": None}}

    monkeypatch.setattr(margin_cache, "refresh_sse_margin", _fake_refresh)

    assert margin_cache.main(["--date", "2026-12-08", "--days-back", "2"]) == 0
    assert seen == [date(2026, 12, 7), date(2026, 12, 4)]


def test_main_returns_one_without_prev_trading_day(monkeypatch):
    monkeypatch.setattr(cp, "prev_trading_day", lambda day: None)
    assert margin_cache.main(["--date", "2026-12-08"]) == 1
