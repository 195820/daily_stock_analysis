# -*- coding: utf-8 -*-
"""Tests for the fresh 13:30 snapshot / 75-day window pipeline."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "collect_intraday_1330_snapshot.py"
spec = importlib.util.spec_from_file_location("collect_intraday_1330", SCRIPT)
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def _stub_factors(
    monkeypatch, mapping: dict[str, float] | None = None
):
    """Replace the file-loaded 30m factor module with an in-memory stub."""

    def compute(as_of, codes, *, factor_path=None):
        values = {
            code: (0.05 if mapping is None else mapping.get(str(code)))
            for code in codes
        }
        meta = {
            "basis": "observed_30m_1330",
            "coverage": 1.0,
            "n_codes": len(list(codes)),
        }
        return values, meta

    class _Stub:
        compute_vol_surge_ret_15d = staticmethod(compute)

    monkeypatch.setattr(module, "_load_intraday_factors", lambda: _Stub)
    return _Stub


@pytest.fixture
def stub_factors(monkeypatch):
    return _stub_factors(monkeypatch)


def _ef_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "股票代码": ["000001", "600000", "510300", "301311", "000002", "000003"],
            "股票名称": ["平安银行", "浦发银行", "沪深300ETF", "昆船智能", "*ST示例", "停牌股"],
            "最新价": [10.0, 20.0, 5.0, 20.2, 3.0, 8.0],
            "昨日收盘": [9.5, 20.5, 5.0, 16.83, 3.2, 8.0],
            "成交量": [1000, 2000, 3000, 221956, 100, 0],
            "成交额": [1e7, 2e7, 3e7, 4.349e8, 1e5, 0.0],
            "换手率": [1.0, 2.0, 3.0, 9.25, 0.5, 1.0],
            "流通市值": [1e10, 2e10, 3e10, 4.848e9, 1e9, 2e9],
            "今开": [9.8, 20.0, 5.0, 18.46, 3.1, 8.0],
            "最高": [10.2, 20.3, 5.1, 20.2, 3.3, 8.0],
            "最低": [9.4, 19.8, 4.9, 18.46, 2.9, 8.0],
            "市场类型": ["深A", "沪A", "沪A", "深A", "深A", "深A"],
        }
    )


def test_normalize_spot_frame_units_and_a_share_filter():
    out = module.normalize_spot_frame(
        _ef_frame(),
        trade_date="2026-12-08",
        captured_at="2026-12-08T13:30:05",
        source="efinance",
    )
    assert list(out["code"]) == ["000001", "000002", "000003", "301311", "600000"]
    assert "510300" not in set(out["code"])
    row = out.loc[out["code"] == "000001"].iloc[0]
    assert row["morning_volume"] == 100_000.0
    assert abs(row["turnover_1330"] - 0.01) < 1e-12
    assert abs(row["float_shares"] - 1e9) < 1e-3
    assert row["limit_pct"] == 0.10
    st = out.loc[out["code"] == "000002"].iloc[0]
    assert bool(st["is_st"]) is True
    assert st["limit_pct"] == 0.05
    halted = out.loc[out["code"] == "000003"].iloc[0]
    assert bool(halted["is_suspended"]) is True
    assert bool(halted["eligible"]) is False


def test_force_https_eastmoney_url_rewrites_scheme_and_push2_edge():
    assert (
        module._force_https_eastmoney_url(
            "http://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=200"
        )
        == "https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=200"
    )
    assert (
        module._force_https_eastmoney_url(
            "https://82.push2.eastmoney.com/api/qt/clist/get?pn=1"
        )
        == "https://push2.eastmoney.com/api/qt/clist/get?pn=1"
    )
    # Non-Eastmoney URLs are untouched.
    assert (
        module._force_https_eastmoney_url("http://example.com/api")
        == "http://example.com/api"
    )


def test_sina_frame_units_and_normalization():
    raw = module._sina_rows_frame(
        [
            {
                "symbol": "bj920000",
                "code": "920000",
                "name": "安徽凤凰",
                "trade": "9.690",
                "settlement": "9.750",
                "volume": 342246,
                "amount": 3318673,
                "turnoverratio": 0.59424,
                "nmc": 55808.513325,
                "open": "9.690",
                "high": "9.790",
                "low": "9.600",
            }
        ]
    )
    out = module.normalize_spot_frame(
        raw,
        trade_date="2026-12-16",
        captured_at="2026-12-16T14:00:00",
        source=module.SINA_SOURCE,
    )
    assert list(out["code"]) == ["920000"]
    row = out.iloc[0]
    assert row["source"] == module.SINA_SOURCE
    assert row["morning_volume"] == pytest.approx(342246.0)
    assert row["morning_amount"] == pytest.approx(3318673.0)
    assert row["turnover_1330"] == pytest.approx(0.0059424)
    assert row["float_shares"] == pytest.approx(55808.513325 * 10000.0 / 9.69)
    assert row["turnover_full"] == pytest.approx(
        342246.0 / (55808.513325 * 10000.0 / 9.69), rel=1e-5
    )
    assert row["ret_1330"] == pytest.approx(9.69 / 9.75 - 1.0)


def test_fetch_sina_spot_paginates_count_and_reports_source(monkeypatch):
    requested: list[tuple[str, int | None]] = []
    expect_list_values: list[bool] = []

    def fake_get_json(url, params=None, **kwargs):
        if url == module.SINA_SPOT_COUNT_URL:
            requested.append(("count", None))
            return "250"
        assert url == module.SINA_SPOT_URL
        assert params["num"] == module.SINA_PAGE_SIZE
        assert params["node"] == "hs_a"
        expect_list_values.append(bool(kwargs.get("expect_list")))
        page = int(params["page"])
        requested.append(("page", page))
        count = 100 if page < 3 else 50
        start = (page - 1) * 100
        return [
            {
                "symbol": f"sh{600000 + i:06d}",
                "code": f"{600000 + i:06d}",
                "name": f"股票{i}",
                "trade": "10.0",
                "settlement": "9.5",
                "volume": 100000,
                "amount": 1000000,
                "turnoverratio": 1.0,
                "nmc": 100000.0,
                "open": "9.8",
                "high": "10.2",
                "low": "9.7",
            }
            for i in range(start, start + count)
        ]

    monkeypatch.setattr(module, "_sina_get_json", fake_get_json)
    monkeypatch.setattr(module, "SINA_PAGE_DELAY", 0)
    monkeypatch.setattr(module, "SINA_MIN_ROWS", 0)
    raw, source = module._fetch_sina_spot()

    assert source == module.SINA_SOURCE
    assert requested == [("count", None), ("page", 1), ("page", 2), ("page", 3)]
    assert expect_list_values == [True, True, True]
    assert len(raw) == 250
    assert raw.iloc[0]["成交量"] == pytest.approx(1000.0)


def test_fetch_sina_spot_rejects_incomplete_pagination(monkeypatch):
    def fake_get_json(url, params=None, **kwargs):
        if url == module.SINA_SPOT_COUNT_URL:
            return "250"
        page = int(params["page"])
        count = 100 if page == 1 else 5
        return [{"code": f"{600000 + i:06d}"} for i in range(count)]

    monkeypatch.setattr(module, "_sina_get_json", fake_get_json)
    monkeypatch.setattr(module, "SINA_PAGE_DELAY", 0)
    monkeypatch.setattr(module, "SINA_MIN_ROWS", 0)
    with pytest.raises(RuntimeError, match="sina spot incomplete"):
        module._fetch_sina_spot()


def test_fetch_sina_spot_rejects_duplicate_pages(monkeypatch):
    def fake_get_json(url, params=None, **kwargs):
        if url == module.SINA_SPOT_COUNT_URL:
            return "250"
        return [
            {"code": f"{600000 + i:06d}"} for i in range(min(100, 250))
        ]

    monkeypatch.setattr(module, "_sina_get_json", fake_get_json)
    monkeypatch.setattr(module, "SINA_PAGE_DELAY", 0)
    monkeypatch.setattr(module, "SINA_MIN_ROWS", 0)
    with pytest.raises(RuntimeError, match="sina spot incomplete"):
        module._fetch_sina_spot()


def test_fetch_sina_spot_empty_page_raises_instead_of_skipping(monkeypatch):
    def fake_get_json(url, params=None, **kwargs):
        if url == module.SINA_SPOT_COUNT_URL:
            return "300"
        page = int(params["page"])
        if page == 2:
            return []
        return [{}, {}]

    monkeypatch.setattr(module, "_sina_get_json", fake_get_json)
    monkeypatch.setattr(module, "SINA_PAGE_DELAY", 0)
    monkeypatch.setattr(module, "SINA_MIN_ROWS", 0)
    with pytest.raises(RuntimeError, match="sina spot page 2 is empty"):
        module._fetch_sina_spot()


def test_normalize_masks_suspended_price_ret_and_float_shares():
    raw = _ef_frame().copy()
    mask = raw["股票代码"] == "000003"
    raw.loc[mask, "最新价"] = 0.0
    raw.loc[mask, "昨日收盘"] = 8.0
    raw.loc[mask, "成交量"] = 0.0
    raw.loc[mask, "成交额"] = 0.0
    out = module.normalize_spot_frame(
        raw,
        trade_date="2026-12-16",
        captured_at="2026-12-16T13:30:00",
        source="sina.market_center_hs_a",
    )
    row = out.loc[out["code"] == "000003"].iloc[0]
    assert bool(row["is_suspended"]) is True
    assert pd.isna(row["close_1330"])
    assert pd.isna(row["ret_1330"])
    assert pd.isna(row["float_shares"])
    assert row["morning_volume"] == 0.0


def _tencent_payload(
    *,
    code: str = "689009",
    name: str = "九号公司-WD",
    close: float = 34.82,
    prev_close: float = 35.94,
    open_: float = 35.72,
    high: float = 36.04,
    low: float = 34.62,
    amount_wan: float = 54484.0,
    turnover_pct: float = 2.77,
    nmc_yi: float = 195.74,
) -> str:
    fields = [""] * 50
    fields[1] = name
    fields[2] = code
    fields[3] = str(close)
    fields[4] = str(prev_close)
    fields[5] = str(open_)
    fields[33] = str(high)
    fields[34] = str(low)
    fields[37] = str(amount_wan)
    fields[38] = str(turnover_pct)
    fields[44] = str(nmc_yi)
    return "~".join(fields)


def test_tencent_quote_row_derives_star_cdr_units():
    row = module._tencent_quote_row("689009", _tencent_payload())
    assert row is not None
    assert row["代码"] == "689009"
    assert row["流通市值"] == pytest.approx(195.74e8)
    assert row["成交额"] == pytest.approx(54484.0 * 10000.0)
    expected_float = 195.74e8 / 34.82
    assert row["成交量"] == pytest.approx(2.77 / 100.0 * expected_float / 100.0)

    out = module.normalize_spot_frame(
        pd.DataFrame([row]),
        trade_date="2026-12-16",
        captured_at="2026-12-16T13:30:00",
        source=module.TENCENT_SOURCE,
    )
    normalized = out.iloc[0]
    assert normalized["source"] == module.TENCENT_SOURCE
    assert normalized["morning_volume"] == pytest.approx(
        2.77 / 100.0 * expected_float
    )
    assert normalized["turnover_full"] == pytest.approx(0.0277)
    assert normalized["float_shares"] == pytest.approx(expected_float)
    assert normalized["ret_1330"] == pytest.approx(34.82 / 35.94 - 1.0)


def test_fetch_tencent_spot_parses_batch_and_ignores_unknown(monkeypatch):
    seen_urls: list[str] = []

    def fake_get_text(url):
        seen_urls.append(url)
        return f'v_sh689009="{_tencent_payload()}";'

    monkeypatch.setattr(module, "_tencent_get_text", fake_get_text)
    raw = module._fetch_tencent_spot(["689009", "920000"])
    assert len(seen_urls) == 1
    assert "sh689009" in seen_urls[0]
    assert "bj920000" in seen_urls[0]
    assert list(raw["代码"]) == ["689009"]


def test_supplement_missing_constituents_adds_active_tencent_row(monkeypatch):
    base = module.normalize_spot_frame(
        _ef_frame(),
        trade_date="2026-12-16",
        captured_at="2026-12-16T13:30:00",
        source=module.SINA_SOURCE,
    )
    requested: list[list[str]] = []

    def fake_fetch(codes):
        requested.append(list(codes))
        return pd.DataFrame(
            [module._tencent_quote_row("689009", _tencent_payload())]
        )

    monkeypatch.setattr(module, "_fetch_tencent_spot", fake_fetch)
    merged, added = module._supplement_missing_constituents(
        base,
        {"000001", "600000", "689009"},
        trade_date="2026-12-16",
        captured_at="2026-12-16T13:30:00",
    )
    assert requested == [["689009"]]
    assert added == ["689009"]
    row = merged.loc[merged["code"] == "689009"].iloc[0]
    assert row["source"] == module.TENCENT_SOURCE
    assert bool(row["eligible"]) is True
    assert module._tencent_symbol("689009") == "sh689009"
    assert module._tencent_symbol("920000") == "bj920000"
    assert module._tencent_symbol("300750") == "sz300750"


def test_constituent_codes_reads_pit_boards(tmp_path: Path):
    path = tmp_path / "tdx_board_constituents.json"
    path.write_text(
        json.dumps(
            {
                "boards": {
                    "880390": {"name": "汽车类", "codes": ["689009", "000001"]},
                    "880001": {"name": "测试", "codes": ["510300"]},
                }
            }
        ),
        encoding="utf-8",
    )
    assert module._constituent_codes(path) == {"000001", "689009"}
    assert module._constituent_codes(tmp_path / "missing.json") == set()


def test_fetch_spot_auto_prefers_sina(monkeypatch):
    monkeypatch.setattr(
        module,
        "_fetch_sina_spot",
        lambda: (pd.DataFrame({"代码": ["000001"]}), module.SINA_SOURCE),
    )
    monkeypatch.setattr(
        module,
        "_fetch_efinance",
        lambda: (_ for _ in ()).throw(AssertionError("eastmoney should be skipped")),
    )
    frame, source = module.fetch_spot("auto", attempts=1)
    assert source == module.SINA_SOURCE
    assert len(frame) == 1


def test_fetch_spot_auto_falls_back_to_eastmoney(monkeypatch):
    monkeypatch.setattr(
        module,
        "_fetch_sina_spot",
        lambda: (_ for _ in ()).throw(RuntimeError("sina blocked")),
    )
    monkeypatch.setattr(
        module,
        "_fetch_efinance",
        lambda: (_ef_frame(), "efinance.stock.get_realtime_quotes"),
    )
    frame, source = module.fetch_spot("auto", attempts=1)
    assert source == "efinance.stock.get_realtime_quotes"
    assert not frame.empty


def test_allow_late_capture_bypasses_clock_guard(monkeypatch):
    monkeypatch.setattr(module, "_clock_check", lambda *a, **k: False)
    monkeypatch.setattr(
        module, "fetch_spot", lambda *a, **k: (_ef_frame(), "efinance")
    )
    _stub_factors(monkeypatch)
    assert (
        module.main(
            [
                "--date",
                "2026-12-15",
                "--allow-late-capture",
                "--dry-run",
            ]
        )
        == 0
    )
    with pytest.raises(SystemExit, match="outside 13:30 capture window"):
        module.main(["--date", "2026-12-15", "--dry-run"])


def test_normalize_akshare_without_market_type_keeps_rows():
    frame = pd.DataFrame(
        {
            "代码": ["000001"],
            "名称": ["平安银行"],
            "最新价": [10.0],
            "昨收": [9.5],
            "成交量": [100],
            "成交额": [10000.0],
            "换手率": [1.0],
            "流通市值": [1e10],
            "今开": [9.8],
            "最高": [10.1],
            "最低": [9.4],
        }
    )
    out = module.normalize_spot_frame(
        frame,
        trade_date="2026-12-08",
        captured_at="2026-12-08T13:30:05",
        source="akshare",
    )
    assert list(out["code"]) == ["000001"]
    assert out.iloc[0]["source"] == "akshare"


def _fresh_frame(day: str, close: float) -> pd.DataFrame:
    raw = _ef_frame().iloc[[0]].copy()
    raw.loc[:, "最新价"] = close
    return module.normalize_spot_frame(
        raw,
        trade_date=day,
        captured_at=f"{day}T13:30:05",
        source="efinance",
    )


def test_build_window_fresh_wins_and_backfills_listed_days(
    tmp_path: Path, stub_factors
):
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    for day, close in (("2026-12-08", 10.0), ("2026-12-09", 10.2)):
        module.write_snapshot(
            _fresh_frame(day, close),
            out_dir=fresh_dir,
            as_of=day,
            source="efinance",
            captured_at=f"{day}T13:30:05",
            force=True,
        )

    bootstrap = pd.DataFrame(
        {
            "code": ["000001", "000001", "000001", "000001"],
            "trade_date": ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-08"],
            "name": ["平安银行"] * 4,
            "is_st": [False] * 4,
            "limit_pct": [0.10] * 4,
            "prev_close": [9.0, 9.2, 9.4, 9.8],
            "close_1330": [9.1, 9.3, 9.5, 99.0],
            "day_open": [9.0, 9.2, 9.4, 9.8],
            "high_1330": [9.2, 9.4, 9.6, 99.0],
            "low_1330": [8.9, 9.1, 9.3, 9.8],
            "morning_volume": [1e5] * 4,
            "morning_amount": [1e7] * 4,
            "turnover_1330": [0.01] * 4,
            "turnover_full": [0.01] * 4,
            "float_shares": [1e9] * 4,
            "eligible": [True] * 4,
            "is_suspended": [False] * 4,
            "ret_1330": [0.01] * 4,
            "amount": [1e7] * 4,
            "turnover": [0.01] * 4,
            "list_trading_days": [500.0] * 4,
            "industry": ["银行"] * 4,
        }
    )
    bootstrap_path = tmp_path / "bootstrap.parquet"
    bootstrap.to_parquet(bootstrap_path, index=False)

    window, meta = module.build_window(
        out_dir=fresh_dir,
        as_of="2026-12-09",
        history_days=5,
        bootstrap_panel=bootstrap_path,
    )
    assert meta["window_dates"] == [
        "2026-12-01",
        "2026-12-02",
        "2026-12-03",
        "2026-12-08",
        "2026-12-09",
    ]
    assert "2026-12-08" in meta["fresh_dates"]
    assert "2026-12-08" not in meta["bootstrap_dates"]
    assert set(meta["bootstrap_dates"]) == {"2026-12-01", "2026-12-02", "2026-12-03"}
    fresh = window.loc[window["trade_date"] == "2026-12-08"].iloc[0]
    assert fresh["close_1330"] == 10.0
    assert fresh["listed_days"] == 500.0
    assert fresh["source"] == "efinance"
    assert "2026-12-10" not in set(window["trade_date"])


def test_defensive_supply_loads_without_got_package_import():
    supply = module._load_defensive_supply()
    assert hasattr(supply, "build_supply_for_date")
    assert hasattr(supply, "load_board_members")


def test_got_env_sets_only_supply_date(monkeypatch):
    retired = (
        "GOT_NODE6_CORE",
        "GOT_NODE6_SHADOW",
        "GOT_NODE6_SEMANTIC_VERIFY_SHADOW",
    )
    for key in retired:
        monkeypatch.delenv(key, raising=False)
    env = module._got_env("2026-12-08")
    assert env["GOT_DEFENSIVE_SUPPLY_DATE"] == "2026-12-08"
    for key in retired:
        assert key not in env


def test_run_got_refuses_bootstrap_only_window(tmp_path: Path):
    bootstrap = pd.DataFrame(
        {
            "code": ["000001"] * 5,
            "trade_date": [
                "2026-12-01",
                "2026-12-02",
                "2026-12-03",
                "2026-12-04",
                "2026-12-05",
            ],
            "close_1330": [10.0] * 5,
            "morning_amount": [1e7] * 5,
            "turnover_1330": [0.01] * 5,
            "list_trading_days": [500.0] * 5,
        }
    )
    bootstrap_path = tmp_path / "bootstrap.parquet"
    bootstrap.to_parquet(bootstrap_path, index=False)
    with pytest.raises(SystemExit, match="no fresh 13:30 snapshot"):
        module.main(
            [
                "--skip-fetch",
                "--run-got",
                "--date",
                "2026-12-09",
                "--out-dir",
                str(tmp_path / "fresh"),
                "--bootstrap-panel",
                str(bootstrap_path),
                "--history-days",
                "5",
            ]
        )


def test_build_window_excludes_future_dates(tmp_path: Path, stub_factors):
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    module.write_snapshot(
        _fresh_frame("2026-12-08", 10.0),
        out_dir=fresh_dir,
        as_of="2026-12-08",
        source="efinance",
        captured_at="2026-12-08T13:30:05",
        force=True,
    )
    # A later file is visible in the directory but must be filtered by as_of.
    module.write_snapshot(
        _fresh_frame("2026-12-09", 11.0),
        out_dir=fresh_dir,
        as_of="2026-12-09",
        source="efinance",
        captured_at="2026-12-09T13:30:05",
        force=True,
    )
    window, meta = module.build_window(
        out_dir=fresh_dir,
        as_of="2026-12-08",
        history_days=5,
        bootstrap_panel=None,
        allow_cold_start=True,
    )
    assert meta["window_dates"] == ["2026-12-08"]
    assert set(window["trade_date"]) == {"2026-12-08"}
    # Default daily_proxy: insufficient history stays NaN, never fabricated 0.
    assert meta["vol_surge"]["basis"] == "missing"
    assert meta["vol_surge"]["resolved"] == 0
    assert pd.isna(window[module.VOL_SURGE_COLUMN]).all()


def test_attach_vol_surge_writes_values_and_leaves_missing_nan(monkeypatch):
    _stub_factors(monkeypatch, {"000001": 0.031})
    frame = module.normalize_spot_frame(
        _ef_frame(),
        trade_date="2026-12-09",
        captured_at="2026-12-09T13:30:05",
        source="efinance",
    )
    out, meta = module.attach_vol_surge(frame, as_of="2026-12-09", factor_path=None)

    values = out.set_index("code")[module.VOL_SURGE_COLUMN]
    assert values.loc["000001"] == pytest.approx(0.031)
    missing = values.loc["600000"]
    assert pd.isna(missing)
    assert missing != 0.0
    assert meta["basis"] == "observed_30m_1330"
    assert meta["resolved"] == 1
    assert out.columns.tolist()[-1] == module.VOL_SURGE_COLUMN


def test_compute_vol_surge_without_factor_module_is_not_fatal(monkeypatch):
    def boom():
        raise ImportError("no 30m factor module")

    monkeypatch.setattr(module, "_load_intraday_factors", boom)
    values, meta = module.compute_vol_surge(["000001", "600000"], as_of="2026-12-09")

    assert values == {"000001": None, "600000": None}
    assert meta["basis"] == "missing"
    assert meta["coverage"] == 0.0
    assert meta["resolved"] == 0
    assert "ImportError" in meta["error"]


def test_build_window_backfills_as_of_vol_surge_only(tmp_path: Path, monkeypatch):
    _stub_factors(monkeypatch, {"000001": 0.07})
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    # Snapshot written before the 30m factor existed: no vol_surge column.
    module.write_snapshot(
        _fresh_frame("2026-12-09", 10.2),
        out_dir=fresh_dir,
        as_of="2026-12-09",
        source="efinance",
        captured_at="2026-12-09T13:30:05",
        force=True,
    )

    days = ["2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"]
    bootstrap = pd.DataFrame(
        {
            "code": ["000001"] * 4,
            "trade_date": days,
            "close_1330": [9.1, 9.3, 9.5, 9.7],
            "morning_amount": [1e7] * 4,
            "turnover_1330": [0.01] * 4,
            **{"vol_surge_ret_15d": [0.9, 0.9, 0.9, 0.9]},
            "list_trading_days": [500.0] * 4,
        }
    )
    bootstrap_path = tmp_path / "bootstrap.parquet"
    bootstrap.to_parquet(bootstrap_path, index=False)

    window, meta = module.build_window(
        out_dir=fresh_dir,
        as_of="2026-12-09",
        history_days=5,
        bootstrap_panel=bootstrap_path,
        vol_surge_mode="30m",
    )

    assert meta["vol_surge"]["basis"] == "observed_30m_1330"
    fresh_row = window.loc[window["trade_date"] == "2026-12-09"].iloc[0]
    assert fresh_row[module.VOL_SURGE_COLUMN] == pytest.approx(0.07)
    bootstrap_rows = window.loc[window["trade_date"] != "2026-12-09"]
    assert set(bootstrap_rows[module.VOL_SURGE_COLUMN]) == {0.9}


def test_build_window_daily_proxy_uses_snapshot_history(tmp_path: Path):
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    module.write_snapshot(
        _fresh_frame("2026-12-09", 9.0),
        out_dir=fresh_dir,
        as_of="2026-12-09",
        source="efinance",
        captured_at="2026-12-09T13:30:05",
        force=True,
    )
    dates = [
        day.strftime("%Y-%m-%d")
        for day in pd.bdate_range(end="2026-12-08", periods=14)
    ]
    bootstrap = pd.DataFrame(
        {
            "code": ["000001"] * len(dates),
            "trade_date": dates,
            "prev_close": [10.0] * len(dates),
            "close_1330": [10.0] * len(dates),
            "morning_amount": [1e6] * len(dates),
            "amount": [1e6] * len(dates),
            "turnover_1330": [0.01] * len(dates),
            "list_trading_days": [500.0] * len(dates),
            "vol_surge_ret_15d": [0.9] * len(dates),
        }
    )
    bootstrap_path = tmp_path / "bootstrap.parquet"
    bootstrap.to_parquet(bootstrap_path, index=False)

    window, meta = module.build_window(
        out_dir=fresh_dir,
        as_of="2026-12-09",
        history_days=15,
        bootstrap_panel=bootstrap_path,
    )

    assert meta["vol_surge_mode"] == "daily_proxy"
    assert meta["vol_surge"]["basis"] == "daily_proxy_1330"
    assert meta["vol_surge"]["resolved"] == 1
    fresh_row = window.loc[window["trade_date"] == "2026-12-09"].iloc[0]
    # Top-3 amount days: as_of down day (-5.26%) + 2 flat bootstrap days.
    expected = (9.0 / 9.5 - 1.0) / 3.0
    assert fresh_row[module.VOL_SURGE_COLUMN] == pytest.approx(expected, rel=1e-6)
    bootstrap_rows = window.loc[window["trade_date"] != "2026-12-09"]
    assert set(bootstrap_rows[module.VOL_SURGE_COLUMN]) == {0.9}


def test_build_parser_defaults_vol_surge_mode_to_daily_proxy():
    args = module.build_parser().parse_args([])
    assert args.vol_surge_mode == "daily_proxy"
    explicit = module.build_parser().parse_args(["--vol-surge-mode", "30m"])
    assert explicit.vol_surge_mode == "30m"
    assert module.build_parser().parse_args(["--source", "sina"]).source == "sina"


def test_build_supply_passes_no_flow_metrics(monkeypatch, tmp_path: Path):
    seen: dict = {}

    class _Supply:
        meta: dict = {}
        stocks = [1]
        sectors = [2]

    class _StubSupply:
        @staticmethod
        def build_supply_for_date(panel, members, as_of, *, history_days, **kwargs):
            seen.update(kwargs)
            seen["history_days"] = history_days
            return _Supply()

        @staticmethod
        def load_board_members(path):
            return {"880001": ["000001"]}

        @staticmethod
        def save_supply_snapshot(supply, supply_dir):
            return Path(supply_dir) / f"{supply.meta.get('as_of', 'x')}.json"

    monkeypatch.setattr(module, "_load_defensive_supply", lambda: _StubSupply)
    result = module.build_supply(
        window=pd.DataFrame(
            {"trade_date": ["2026-12-09"], "code": ["000001"], "source": ["efinance"]}
        ),
        as_of="2026-12-09",
        constituents=tmp_path / "constituents.json",
        supply_dir=tmp_path / "supply",
        history_days=60,
    )

    assert seen.get("flow_metrics") is None
    assert seen.get("board_position") is None
    assert result["supply_path"] == tmp_path / "supply" / "x.json"
    assert not hasattr(module, "_flow_metrics")


def test_build_supply_wires_board_position_ma60(monkeypatch, tmp_path: Path):
    seen: dict = {}

    class _Supply:
        meta: dict = {}
        stocks = [1]
        sectors = [2]

    class _StubSupply:
        @staticmethod
        def compute_board_position_ma60(panel, members, *, as_of, lookback_days=60):
            seen["board_as_of"] = as_of
            return {"880001": {"ma60_bias": 0.1, "ma60_bias_pct": 0.75}}

        @staticmethod
        def build_supply_for_date(panel, members, as_of, *, history_days, **kwargs):
            seen["board_position"] = kwargs.get("board_position")
            seen["vol_surge_meta"] = kwargs.get("vol_surge_meta")
            return _Supply()

        @staticmethod
        def load_board_members(path):
            return {"880001": {"name": "甲板块", "codes": ["000001"], "type": "industry_t"}}

        @staticmethod
        def save_supply_snapshot(supply, supply_dir):
            return Path(supply_dir) / "x.json"

    monkeypatch.setattr(module, "_load_defensive_supply", lambda: _StubSupply)
    result = module.build_supply(
        window=pd.DataFrame(
            {"trade_date": ["2026-12-09"], "code": ["000001"], "source": ["efinance"]}
        ),
        as_of="2026-12-09",
        constituents=tmp_path / "constituents.json",
        supply_dir=tmp_path / "supply",
        history_days=60,
        vol_surge_meta={"method": "m", "lookback_days": 15, "min_days": 10},
    )

    assert seen["board_as_of"] == "2026-12-09"
    assert seen["vol_surge_meta"] == {
        "method": "m",
        "lookback_days": 15,
        "min_days": 10,
    }
    assert seen["board_position"] == {
        "880001": {"ma60_bias": 0.1, "ma60_bias_pct": 0.75}
    }
    assert result["board_position"] == 1


def test_intraday_30m_factors_loads_by_file_path():
    factors = module._load_intraday_factors()
    assert hasattr(factors, "compute_vol_surge_ret_15d")
