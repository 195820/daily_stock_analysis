#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Daily 13:30 full-market snapshot + rolling PIT supply pipeline.

Purpose
-------
Stage 3 must run on fresh 13:30 data, not on the stale `v7_panel.parquet`
(which ends at 2026-11-09). This script:

1. fetches the full A-share spot table at/just after 13:30;
2. normalizes it to the panel columns consumed by Node 2;
3. records `vol_surge_ret_15d`: default `daily_proxy` leaves the column for the
   window builder to fill from the daily + 13:30 snapshot proxy (scheme B,
   15 trading days, no full-market 30m store dependency); `--vol-surge-mode
   30m` explicitly measures it on the 30m store (file-loaded Node 2 factor
   module, live qfq factor sidecar). Either way the column starts NaN and
   missing data never fails the run or fabricates 0;
4. optionally builds a 75-trading-day window (fresh + bootstrap warm-up),
   writes `data/defensive_supply/<date>.json`;
5. optionally runs `main.py --got` on the v5-defensive default core.

The bootstrap panel is only a warm-up source for the first 60 days of rolling
features. Fresh rows always win on duplicate dates; metadata records exactly
which dates were bootstrap and which were fresh. No Con-A2 rule is written to
`src/got/`; the snapshot and supply JSON are plain data.

Usage
-----
    # 13:30 schedule (network)
    python scripts/collect_intraday_1330_snapshot.py --build-supply

    # after the collector already wrote today's parquet
    python scripts/collect_intraday_1330_snapshot.py --skip-fetch --build-supply

    # full GOT run after close
    python scripts/collect_intraday_1330_snapshot.py --skip-fetch --build-supply --run-got

    # explicit 30m store basis (offline/parity)
    python scripts/collect_intraday_1330_snapshot.py --vol-surge-mode 30m --build-supply

    # smoke check without writing
    python scripts/collect_intraday_1330_snapshot.py --dry-run

    # explicit source selection (auto: sina -> efinance -> akshare)
    python scripts/collect_intraday_1330_snapshot.py --source sina --build-supply

    # explicit late capture / backfill after 13:35 (marks meta late_capture=true)
    python scripts/collect_intraday_1330_snapshot.py --date YYYY-MM-DD --allow-late-capture --build-supply --run-got --verify-flow

Discipline: no `.env` reads, no LLM in this script, no production DB writes.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time as _time
from contextlib import contextmanager
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import urlsplit, urlunsplit

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_OUT = ROOT / "data" / "intraday_1330"
DEFAULT_SUPPLY = ROOT / "data" / "defensive_supply"
DEFAULT_BOOTSTRAP = ROOT / "data" / "_replay" / "v7_panel.parquet"
DEFAULT_30M_STORE = ROOT / "data" / "_intraday_30m"
DEFAULT_LIVE_FACTOR = ROOT / "data" / "_replay" / "v7_5_adj_factor_live.parquet"
DEFAULT_CONSTITUENTS_ROOT = ROOT / "data" / "pit" / "tdx"
DEFAULT_STATIC_CONSTITUENTS = ROOT / "data" / "_replay" / "tdx_board_constituents.json"
DEFAULT_HISTORY_DAYS = 75
CUTOFF = time(13, 30)
MAX_DELAY_MINUTES = 5
SINA_SPOT_URL = (
    "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "Market_Center.getHQNodeData"
)
SINA_SPOT_COUNT_URL = (
    "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "Market_Center.getHQNodeStockCount?node=hs_a"
)
SINA_PAGE_SIZE = 100
SINA_PAGE_DELAY = 0.2
SINA_TIMEOUT = 15
SINA_SOURCE = "sina.market_center_hs_a"
SINA_MIN_ROWS = 5000
SINA_MIN_COVERAGE = 0.98
TENCENT_SPOT_URL = "https://qt.gtimg.cn/q="
TENCENT_TIMEOUT = 15
TENCENT_BATCH_SIZE = 60
TENCENT_SOURCE = "tencent.qt_gtimg_supplement"
A_SHARE_PREFIXES = (
    "600", "601", "603", "605", "688", "689",
    "000", "001", "002", "003", "300", "301",
    "8", "4", "92",
)

# Canonical columns used by Node 2's defensive_supply.prepare_panel.
OUTPUT_COLUMNS = [
    "trade_date",
    "code",
    "name",
    "is_st",
    "limit_pct",
    "prev_close",
    "close_1330",
    "day_open",
    "high_1330",
    "low_1330",
    "morning_volume",
    "morning_amount",
    "turnover_1330",
    "turnover_full",
    "float_shares",
    "eligible",
    "is_suspended",
    "ret_1330",
    "amount",
    "turnover",
    "source",
    "captured_at",
]

# vol_surge_ret_15d: daily proxy by default, or measured on the 30m store
# when `--vol-surge-mode 30m` is explicitly requested.
VOL_SURGE_COLUMN = "vol_surge_ret_15d"
VOL_SURGE_MODES = ("daily_proxy", "30m")

BOOTSTRAP_COLUMNS = [
    "code",
    "trade_date",
    "name",
    "is_st",
    "limit_pct",
    "prev_close",
    "close_1330",
    "day_open",
    "high_1330",
    "low_1330",
    "morning_volume",
    "morning_amount",
    "turnover_1330",
    "turnover_full",
    "vol_surge_ret_15d",
    "float_shares",
    "eligible",
    "is_suspended",
    "ret_1330",
    "amount",
    "turnover",
    "list_trading_days",
    "industry",
]

_EF_COLUMNS = {
    "code": "股票代码",
    "name": "股票名称",
    "close": "最新价",
    "prev_close": "昨日收盘",
    "volume_lots": "成交量",
    "amount": "成交额",
    "turnover_pct": "换手率",
    "circ_mv": "流通市值",
    "day_open": "今开",
    "high": "最高",
    "low": "最低",
    "market_type": "市场类型",
    "latest_trade_date": "最新交易日",
}
_AK_COLUMNS = {
    "code": "代码",
    "name": "名称",
    "close": "最新价",
    "prev_close": "昨收",
    "volume_lots": "成交量",
    "amount": "成交额",
    "turnover_pct": "换手率",
    "circ_mv": "流通市值",
    "day_open": "今开",
    "high": "最高",
    "low": "最低",
}


# ---------------------------------------------------------------------------
# pure normalization
# ---------------------------------------------------------------------------


def _pick(frame: pd.DataFrame, names: Sequence[str]) -> pd.Series:
    for name in names:
        if name in frame.columns:
            return frame[name]
    return pd.Series([None] * len(frame), index=frame.index, dtype="object")


def _number(series: pd.Series) -> pd.Series:
    text = (
        series.astype(str)
        .str.strip()
        .str.replace(",", "", regex=False)
        .str.replace("，", "", regex=False)
        .str.replace("%", "", regex=False)
        .str.replace(" ", "", regex=False)
    )
    text = text.mask(text.isin({"", "-", "--", "—", "None", "nan", "NaN", "null"}))
    return pd.to_numeric(text, errors="coerce")


def _code(value: Any) -> str:
    text = str(value).strip()
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    core = text.split(".")[0]
    return core.zfill(6) if core.isdigit() and len(core) <= 6 else core


def _a_share(code: str) -> bool:
    return len(code) == 6 and code.isdigit() and code.startswith(A_SHARE_PREFIXES)


def _limit_pct(code: str, is_st: bool) -> float:
    if is_st:
        return 0.05
    if code.startswith(("688", "689", "300", "301")):
        return 0.20
    if code.startswith(("8", "4", "92")):
        return 0.30
    return 0.10


def normalize_spot_frame(
    frame: pd.DataFrame,
    *,
    trade_date: str,
    captured_at: str,
    source: str,
    volume_multiplier: float = 100.0,
) -> pd.DataFrame:
    """Normalize efinance/akshare spot columns into Node 2 panel columns.

    `成交量` from both public spot APIs is in lots (手); the canonical
    `morning_volume` is shares, hence the default 100x multiplier. `换手率` is
    in percent and becomes a 0-1 ratio. All non-A-share rows (ETFs, indices,
    B shares) are dropped.
    """
    if frame is None or frame.empty:
        return pd.DataFrame(columns=OUTPUT_COLUMNS)

    code = _pick(frame, [_EF_COLUMNS["code"], _AK_COLUMNS["code"], "code"]).map(_code)
    close = _number(_pick(frame, [_EF_COLUMNS["close"], _AK_COLUMNS["close"], "close"]))
    prev_close = _number(
        _pick(frame, [_EF_COLUMNS["prev_close"], _AK_COLUMNS["prev_close"], "prev_close"])
    )
    volume = _number(
        _pick(frame, [_EF_COLUMNS["volume_lots"], _AK_COLUMNS["volume_lots"], "volume"])
    ) * float(volume_multiplier)
    amount = _number(_pick(frame, [_EF_COLUMNS["amount"], _AK_COLUMNS["amount"], "amount"]))
    turnover_pct = _number(
        _pick(frame, [_EF_COLUMNS["turnover_pct"], _AK_COLUMNS["turnover_pct"], "turnover"])
    )
    circ_mv = _number(_pick(frame, [_EF_COLUMNS["circ_mv"], _AK_COLUMNS["circ_mv"], "circ_mv"]))
    name = _pick(frame, [_EF_COLUMNS["name"], _AK_COLUMNS["name"], "name"]).astype(str).str.strip()
    day_open = _number(_pick(frame, [_EF_COLUMNS["day_open"], _AK_COLUMNS["day_open"], "open"]))
    high = _number(_pick(frame, [_EF_COLUMNS["high"], _AK_COLUMNS["high"], "high"]))
    low = _number(_pick(frame, [_EF_COLUMNS["low"], _AK_COLUMNS["low"], "low"]))
    market_type = _pick(frame, [_EF_COLUMNS["market_type"], "market_type"]).astype(str).str.upper()

    is_st = name.str.contains("ST", case=False, na=False)
    is_suspended = (
        close.isna()
        | volume.isna()
        | amount.isna()
        | (close <= 0.0)
        | (volume <= 0.0)
        | (amount <= 0.0)
    )
    eligible = (~is_suspended) & (close > 0.0)
    # Match Eastmoney's suspended-row contract: no trade price, no returns and
    # no float-share-derived volatility input. Otherwise Sina's trade=0 becomes
    # a fake -100% return in downstream rolling vol_20d.
    close = close.mask(is_suspended)
    float_shares = circ_mv / close.where(close > 0.0)
    turnover = (turnover_pct / 100.0).where(turnover_pct.notna())
    turnover_full = (volume / float_shares.where(float_shares > 0.0)).where(
        float_shares > 0.0, turnover
    )
    ret_1330 = (
        close.where(close > 0.0) / prev_close.where(prev_close > 0.0) - 1.0
    ).where((close > 0.0) & (prev_close > 0.0) & (~is_suspended))

    result = pd.DataFrame(
        {
            "trade_date": str(trade_date),
            "code": code,
            "name": name,
            "is_st": is_st,
            "limit_pct": [_limit_pct(c, bool(s)) for c, s in zip(code, is_st)],
            "prev_close": prev_close,
            "close_1330": close,
            "day_open": day_open,
            "high_1330": high,
            "low_1330": low,
            "morning_volume": volume,
            "morning_amount": amount,
            "turnover_1330": turnover,
            "turnover_full": turnover_full,
            "float_shares": float_shares,
            "eligible": eligible,
            "is_suspended": is_suspended,
            "ret_1330": ret_1330,
            "amount": amount,
            "turnover": turnover,
            "source": str(source),
            "captured_at": str(captured_at),
        }
    )
    # Keep only A shares. Some spot endpoints also include B shares / ETFs.
    keep = result["code"].map(_a_share)
    if _EF_COLUMNS["market_type"] in frame.columns:
        market = market_type.str.strip()
        keep &= market.isin({"", "NAN", "沪A", "深A", "京A", "北A", "A股"})
    result = result.loc[keep].copy()
    result = result.drop_duplicates("code", keep="last").sort_values(
        "code", kind="mergesort"
    )
    return result.reset_index(drop=True)[OUTPUT_COLUMNS]


# ---------------------------------------------------------------------------
# fetch / write
# ---------------------------------------------------------------------------


def _force_https_eastmoney_url(url: str) -> str:
    """Force Eastmoney URLs onto HTTPS and canonicalize push2 edge hosts.

    ECS outbound HTTP/80 to push2.eastmoney.com intermittently resets while
    HTTPS works. efinance hardcodes http://push2.eastmoney.com/api/qt/clist/get,
    so normalize requests issued inside both third-party fetchers.
    """
    raw = str(url)
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if host != "eastmoney.com" and not host.endswith(".eastmoney.com"):
        return raw
    if host == "push2.eastmoney.com" or host.endswith(".push2.eastmoney.com"):
        netloc = "push2.eastmoney.com"
    else:
        netloc = host
    if parts.port and parts.port not in (80, 443):
        netloc = f"{netloc}:{parts.port}"
    return urlunsplit(("https", netloc, parts.path, parts.query, parts.fragment))


@contextmanager
def _efinance_https_session():
    from efinance.common import getter as ef_getter

    original = ef_getter.session

    class _HttpsProxy:
        def __init__(self, session):
            self._session = session

        def get(self, url, *args, **kwargs):
            return self._session.get(
                _force_https_eastmoney_url(url), *args, **kwargs
            )

        def __getattr__(self, name):
            return getattr(self._session, name)

    ef_getter.session = _HttpsProxy(original)
    try:
        yield
    finally:
        ef_getter.session = original


@contextmanager
def _akshare_https_requests():
    from akshare.utils import func as ak_func

    original = ak_func.request_with_retry

    def _request_with_retry(url, *args, **kwargs):
        return original(_force_https_eastmoney_url(url), *args, **kwargs)

    ak_func.request_with_retry = _request_with_retry
    try:
        yield
    finally:
        ak_func.request_with_retry = original


def _fetch_efinance() -> tuple[pd.DataFrame, str]:
    import efinance as ef

    with _efinance_https_session():
        frame = ef.stock.get_realtime_quotes()
    return frame, "efinance.stock.get_realtime_quotes"


def _fetch_akshare() -> tuple[pd.DataFrame, str]:
    import akshare as ak

    with _akshare_https_requests():
        frame = ak.stock_zh_a_spot_em()
    return frame, "akshare.stock_zh_a_spot_em"


def _sina_rows_frame(rows: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
    """Map Sina Market_Center rows into the collector's raw spot columns.

    Sina reports `volume` in shares and `nmc` (float market cap) in 10k CNY,
    while ``normalize_spot_frame`` expects lots and CNY respectively.
    """
    if not rows:
        return pd.DataFrame()
    raw = pd.DataFrame(rows)

    def _col(name: str) -> pd.Series:
        if name in raw.columns:
            return raw[name]
        return pd.Series([None] * len(raw), index=raw.index, dtype="object")

    def _num(name: str) -> pd.Series:
        return pd.to_numeric(_col(name), errors="coerce")

    if "code" in raw.columns:
        code = _col("code")
    elif "symbol" in raw.columns:
        code = _col("symbol").astype(str).str[2:]
    else:
        code = pd.Series([None] * len(raw), index=raw.index, dtype="object")

    return pd.DataFrame(
        {
            "代码": code,
            "名称": _col("name"),
            "最新价": _col("trade"),
            "昨收": _col("settlement"),
            # Sina volume is shares; normalize_spot_frame multiplies lots by 100.
            "成交量": _num("volume") / 100.0,
            "成交额": _col("amount"),
            "换手率": _col("turnoverratio"),
            # Sina nmc is 流通市值 (万元); normalize expects 元.
            "流通市值": _num("nmc") * 10000.0,
            "今开": _col("open"),
            "最高": _col("high"),
            "最低": _col("low"),
        }
    )


def _sina_get_json(
    url: str,
    params: Optional[Mapping[str, Any]] = None,
    *,
    expect_list: bool = False,
) -> Any:
    """GET a Sina JSON payload with fresh connections and bounded retries."""
    import requests

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/126.0.0.0 Safari/537.36"
        ),
        "Referer": "https://finance.sina.com.cn/",
    }
    last_exc: Optional[Exception] = None
    for attempt in range(1, 4):
        try:
            with requests.Session() as session:
                session.headers.update(headers)
                response = session.get(
                    url, params=dict(params or {}), timeout=SINA_TIMEOUT
                )
                response.raise_for_status()
                payload = response.json()
                if expect_list and (
                    not isinstance(payload, list) or not payload
                ):
                    raise ValueError(
                        "expected non-empty list, got "
                        f"{type(payload).__name__}"
                    )
                return payload
        except Exception as exc:  # noqa: BLE001 - retry transport/parse errors
            last_exc = exc
        if attempt < 3:
            _time.sleep(0.5 * attempt)
    raise RuntimeError(
        f"sina request failed: {url}: {type(last_exc).__name__}: {last_exc}"
    ) from last_exc


def _fetch_sina_spot() -> tuple[pd.DataFrame, str]:
    """Fetch full-market A-share spot table from Sina Market_Center.

    Eastmoney push2 is blocked/reset from the ECS egress IP (both HTTPS edge
    hosts), while Sina and Tencent remain reachable. Sina serves at most 100
    rows per page; page sequentially with a small gap to avoid triggering the
    public endpoint's temporary IP throttle.
    """
    count_payload = _sina_get_json(SINA_SPOT_COUNT_URL)
    match = re.search(r"\d+", str(count_payload))
    if not match:
        raise RuntimeError(f"sina spot count unavailable: {count_payload!r}")
    total = int(match.group(0))
    if total <= 0:
        raise RuntimeError(f"sina spot count invalid: {total}")

    pages = math.ceil(total / SINA_PAGE_SIZE)
    rows: list[Mapping[str, Any]] = []
    for page in range(1, pages + 1):
        payload = _sina_get_json(
            SINA_SPOT_URL,
            {
                "page": page,
                "num": SINA_PAGE_SIZE,
                "sort": "symbol",
                "asc": 1,
                "node": "hs_a",
                "symbol": "",
                "_s_r_a": "page",
            },
            expect_list=True,
        )
        if not isinstance(payload, list):
            raise RuntimeError(
                f"sina spot page {page} is not a list: {type(payload).__name__}"
            )
        if not payload:
            raise RuntimeError(f"sina spot page {page} is empty")
        rows.extend(payload)
        if page < pages:
            _time.sleep(SINA_PAGE_DELAY)

    min_rows = max(SINA_MIN_ROWS, math.ceil(total * SINA_MIN_COVERAGE))
    unique_codes: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        raw_code = row.get("code")
        if raw_code is None:
            raw_code = str(row.get("symbol", ""))[2:]
        code = _code(raw_code)
        if code:
            unique_codes.add(code)
    if len(rows) < min_rows or len(unique_codes) < min_rows:
        raise RuntimeError(
            f"sina spot incomplete: rows={len(rows)} unique={len(unique_codes)} "
            f"total={total} min_required={min_rows}"
        )
    frame = _sina_rows_frame(rows)
    if frame.empty:
        raise RuntimeError("sina spot returned no rows")
    return frame, SINA_SOURCE


def _tencent_symbol(code: str) -> Optional[str]:
    code = _code(code)
    if not _a_share(code):
        return None
    if code.startswith(("4", "8", "92")):
        return f"bj{code}"
    if code.startswith("6"):
        return f"sh{code}"
    if code.startswith(("0", "3")):
        return f"sz{code}"
    return None


def _tencent_get_text(url: str) -> str:
    import requests

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/126.0.0.0 Safari/537.36"
        ),
        "Referer": "https://web.sqt.gtimg.cn/",
    }
    last_exc: Optional[Exception] = None
    for attempt in range(1, 4):
        try:
            with requests.Session() as session:
                session.headers.update(headers)
                response = session.get(url, timeout=TENCENT_TIMEOUT)
                response.raise_for_status()
                return response.content.decode("gbk", errors="ignore")
        except Exception as exc:  # noqa: BLE001 - retry transport errors
            last_exc = exc
        if attempt < 3:
            _time.sleep(0.5 * attempt)
    raise RuntimeError(
        f"tencent request failed: {url}: {type(last_exc).__name__}: {last_exc}"
    ) from last_exc


def _tencent_quote_row(code: str, payload: str) -> Optional[dict[str, Any]]:
    """Parse one Tencent quote into collector raw columns.

    Tencent reports volume in lots for main/SZ/BJ boards but in shares for
    STAR (688/689); do not infer units from the code prefix. Derive volume
    from turnover * float_shares instead so all markets share one formula.
    """
    fields = payload.split("~")
    if len(fields) < 45:
        return None

    def _f(idx: int) -> float:
        try:
            return float(str(fields[idx]).strip())
        except (TypeError, ValueError):
            return float("nan")

    close = _f(3)
    prev_close = _f(4)
    day_open = _f(5)
    high = _f(33)
    low = _f(34)
    amount_wan = _f(37)
    turnover_pct = _f(38)
    nmc_yi = _f(44)
    if not all(
        math.isfinite(value)
        for value in (close, prev_close, amount_wan, turnover_pct, nmc_yi)
    ):
        return None
    if (
        close <= 0.0
        or prev_close <= 0.0
        or amount_wan <= 0.0
        or turnover_pct <= 0.0
        or nmc_yi <= 0.0
    ):
        return None
    circ_mv = nmc_yi * 1e8
    float_shares = circ_mv / close
    if not math.isfinite(float_shares) or float_shares <= 0.0:
        return None
    volume_lots = (turnover_pct / 100.0 * float_shares) / 100.0
    return {
        "代码": _code(code),
        "名称": str(fields[1]).strip() or _code(code),
        "最新价": close,
        "昨收": prev_close,
        "成交量": volume_lots,
        "成交额": amount_wan * 10000.0,
        "换手率": turnover_pct,
        "流通市值": circ_mv,
        "今开": day_open if math.isfinite(day_open) else close,
        "最高": high if math.isfinite(high) else close,
        "最低": low if math.isfinite(low) else close,
    }


def _fetch_tencent_spot(codes: Sequence[str]) -> pd.DataFrame:
    pairs: list[tuple[str, str]] = []
    for raw_code in codes:
        code = _code(raw_code)
        symbol = _tencent_symbol(code)
        if symbol:
            pairs.append((symbol, code))
    if not pairs:
        return pd.DataFrame()
    rows: list[dict[str, Any]] = []
    for start in range(0, len(pairs), TENCENT_BATCH_SIZE):
        chunk = pairs[start : start + TENCENT_BATCH_SIZE]
        text = _tencent_get_text(
            TENCENT_SPOT_URL + ",".join(symbol for symbol, _ in chunk)
        )
        mapping = dict(chunk)
        for line in text.split(";"):
            line = line.strip()
            if not line:
                continue
            match = re.match(r'v_([a-z]{2}\d{6})="([^"]*)"', line)
            if not match:
                continue
            symbol, payload = match.group(1), match.group(2)
            code = mapping.get(symbol)
            if not code:
                continue
            row = _tencent_quote_row(code, payload)
            if row:
                rows.append(row)
        if start + TENCENT_BATCH_SIZE < len(pairs):
            _time.sleep(0.2)
    return pd.DataFrame(rows)


def _constituent_codes(path: Path) -> set[str]:
    """Read all A-share codes from a PIT/static board-constituents JSON."""
    source = Path(path)
    if not source.exists():
        return set()
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    boards = payload.get("boards", payload) if isinstance(payload, Mapping) else {}
    if not isinstance(boards, Mapping):
        return set()
    codes: set[str] = set()
    for info in boards.values():
        if not isinstance(info, Mapping):
            continue
        for raw_code in info.get("codes") or info.get("constituents") or []:
            code = _code(raw_code)
            if _a_share(code):
                codes.add(code)
    return codes


def _supplement_missing_constituents(
    frame: pd.DataFrame,
    required_codes: set[str],
    *,
    trade_date: str,
    captured_at: str,
) -> tuple[pd.DataFrame, list[str]]:
    """Fill active PIT constituents missing from the primary spot source.

    Sina ``node=hs_a`` excludes CDRs such as 689009; Tencent quote coverage
    keeps those active board members in the snapshot while skipping
    suspended/no-trade quotes.
    """
    if frame is None or frame.empty or not required_codes:
        return frame, []
    present = set(frame["code"].astype(str))
    missing = sorted(set(required_codes) - present)
    if not missing:
        return frame, []
    extra_raw = _fetch_tencent_spot(missing)
    if extra_raw is None or extra_raw.empty:
        return frame, []
    extra = normalize_spot_frame(
        extra_raw,
        trade_date=trade_date,
        captured_at=captured_at,
        source=TENCENT_SOURCE,
    )
    if extra.empty:
        return frame, []
    merged = pd.concat([frame, extra], ignore_index=True)
    merged = (
        merged.drop_duplicates("code", keep="last")
        .sort_values("code", kind="mergesort")
        .reset_index(drop=True)
    )
    return merged, sorted(extra["code"].astype(str).unique().tolist())


def fetch_spot(source: str = "auto", *, attempts: int = 2) -> tuple[pd.DataFrame, str]:
    """Fetch full-market A-share spot table. No `.env` keys are read.

    Auto order prefers Sina because Eastmoney push2 is reset from the ECS
    egress IP; efinance/akshare remain fallbacks for environments where
    Eastmoney is reachable. Each source gets a small bounded retry.
    """
    errors: list[str] = []
    choices = ("sina", "efinance", "akshare") if source == "auto" else (source,)
    for name in choices:
        for attempt in range(1, max(1, int(attempts)) + 1):
            try:
                if name == "sina":
                    frame, source_name = _fetch_sina_spot()
                elif name == "efinance":
                    frame, source_name = _fetch_efinance()
                elif name == "akshare":
                    frame, source_name = _fetch_akshare()
                else:
                    raise ValueError(f"unknown source {name!r}")
                if frame is not None and not frame.empty:
                    return frame, source_name
                errors.append(f"{name}[{attempt}]: empty")
            except Exception as exc:  # noqa: BLE001 - fallback chain
                errors.append(f"{name}[{attempt}]: {type(exc).__name__}: {exc}")
            if attempt < attempts:
                _time.sleep(0.5 * attempt)
    raise RuntimeError("all spot sources failed: " + "; ".join(errors))


def _atomic_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.stem}.", suffix=".parquet.tmp", dir=str(path.parent)
    )
    os.close(fd)
    temp = Path(temp_name)
    try:
        frame.to_parquet(temp, index=False, engine="pyarrow")
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    os.replace(temp, path)


def snapshot_paths(out_dir: Path, as_of: str) -> tuple[Path, Path]:
    day = str(as_of)[:10]
    return Path(out_dir) / f"{day}.parquet", Path(out_dir) / f"{day}.meta.json"


def write_snapshot(
    frame: pd.DataFrame,
    *,
    out_dir: Path,
    as_of: str,
    source: str,
    captured_at: str,
    force: bool = False,
    extra_meta: Optional[Mapping[str, Any]] = None,
) -> tuple[Path, Path]:
    parquet_path, meta_path = snapshot_paths(out_dir, as_of)
    if parquet_path.exists() and not force:
        raise SystemExit(
            f"snapshot exists: {parquet_path}; rerun with --force to overwrite"
        )
    _atomic_parquet(frame, parquet_path)
    meta = {
        "trade_date": str(as_of)[:10],
        "captured_at": captured_at,
        "source": source,
        "rows": int(len(frame)),
        "codes": int(frame["code"].nunique()) if not frame.empty else 0,
        "columns": list(frame.columns),
        "total_morning_amount": float(frame["morning_amount"].sum())
        if not frame.empty else 0.0,
        "suspended": int(frame["is_suspended"].sum()) if not frame.empty else 0,
    }
    if extra_meta:
        meta.update(dict(extra_meta))
    _atomic_json(meta_path, meta)
    return parquet_path, meta_path


def read_snapshot_store(out_dir: Path, as_of: str) -> pd.DataFrame:
    root = Path(out_dir)
    frames: list[pd.DataFrame] = []
    for path in sorted(root.glob("*.parquet")):
        day = path.stem
        if day > str(as_of)[:10]:
            continue
        try:
            frame = pd.read_parquet(path)
        except Exception:  # noqa: BLE001 - corrupt snapshot should be visible, not fatal
            continue
        if "trade_date" not in frame.columns:
            frame["trade_date"] = day
        frames.append(frame)
    if not frames:
        return pd.DataFrame(columns=OUTPUT_COLUMNS)
    return pd.concat(frames, ignore_index=True)


def _load_intraday_factors():
    """Load Node 2's 30m factor module without importing the GOT package.

    Same file-load discipline as `_load_defensive_supply`. The factor module in
    turn file-loads `src/got/v7/intraday_window.py`, so the fresh 13:30 pipeline
    never executes `src/got/__init__.py` (and never drags in the orchestrator).
    """
    import importlib.util

    path = ROOT / "src" / "got" / "node2" / "intraday_30m_factors.py"
    spec = importlib.util.spec_from_file_location("dsa_intraday_30m_factors", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def compute_vol_surge(
    codes: Sequence[Any],
    *,
    as_of: str,
    factor_path: Optional[Path] = None,
) -> tuple[dict[str, Optional[float]], dict[str, Any]]:
    """Measure `vol_surge_ret_15d` per code from the 30m store.

    Never fatal: a missing 30m fetch / factor sidecar leaves every value
    ``None`` (rendered as NaN in the frame) and reports ``basis="missing"`` so
    the supply snapshot still builds. Missing is never written as 0.
    """
    ordered = list(
        dict.fromkeys(
            text
            for text in (str(code).strip() for code in codes if code is not None)
            if text
        )
    )
    factor = Path(factor_path) if factor_path else DEFAULT_LIVE_FACTOR
    values: dict[str, Optional[float]] = {code: None for code in ordered}
    meta: dict[str, Any] = {
        "basis": "missing",
        "coverage": 0.0,
        "n_codes": len(ordered),
        "resolved": 0,
        "factor_path": str(factor),
    }
    if not ordered:
        return values, meta
    try:
        module = _load_intraday_factors()
        mapping, module_meta = module.compute_vol_surge_ret_15d(
            str(as_of)[:10], ordered, factor_path=factor
        )
    except Exception as exc:  # noqa: BLE001 - supply must survive missing 30m data
        meta["error"] = f"{type(exc).__name__}: {exc}"
        return values, meta

    module_meta = module_meta or {}
    for code, value in dict(mapping or {}).items():
        key = str(code)
        if key not in values or value is None:
            continue
        number = float(value)
        if math.isfinite(number):
            values[key] = number
    meta.update(
        {
            "basis": str(module_meta.get("basis") or "missing"),
            "coverage": float(module_meta.get("coverage") or 0.0),
            "n_codes": int(module_meta.get("n_codes") or len(ordered)),
            "resolved": sum(1 for value in values.values() if value is not None),
        }
    )
    return values, meta


def attach_vol_surge(
    frame: pd.DataFrame,
    *,
    as_of: str,
    factor_path: Optional[Path] = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Merge `vol_surge_ret_15d` onto a freshly normalized spot frame."""
    if frame is None or frame.empty or "code" not in frame.columns:
        return frame, {"basis": "missing", "coverage": 0.0, "n_codes": 0, "resolved": 0}
    values, meta = compute_vol_surge(
        frame["code"].tolist(), as_of=as_of, factor_path=factor_path
    )
    frame = frame.copy()
    frame[VOL_SURGE_COLUMN] = pd.to_numeric(frame["code"].map(values), errors="coerce")
    return frame, meta


def vol_surge_meta_payload(meta: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten the vol-surge meta for the snapshot sidecar."""
    payload: dict[str, Any] = {
        "vol_surge_basis": meta.get("basis") or "missing",
        "vol_surge_coverage": float(meta.get("coverage") or 0.0),
        "vol_surge_codes": int(meta.get("n_codes") or 0),
        "vol_surge_resolved": int(meta.get("resolved") or 0),
        "vol_surge_factor_path": meta.get("factor_path"),
    }
    if meta.get("method"):
        payload["vol_surge_method"] = str(meta["method"])
    if meta.get("error"):
        payload["vol_surge_error"] = str(meta["error"])
    return payload


def _ensure_as_of_vol_surge(
    window: pd.DataFrame,
    *,
    as_of: str,
    factor_path: Optional[Path] = None,
) -> tuple[pd.DataFrame, Optional[dict[str, Any]]]:
    """Backfill `vol_surge_ret_15d` for `as_of` rows of a pre-existing snapshot.

    Only the requested fresh date is measured; bootstrap history keeps whatever
    values it already carries. A snapshot written by this collector already has
    the column, so this is a no-op on the normal path.
    """
    if window.empty or "trade_date" not in window.columns:
        return window, None
    mask = window["trade_date"].astype(str).str.slice(0, 10) == str(as_of)[:10]
    if not mask.any():
        return window, None
    existing = window.get(VOL_SURGE_COLUMN)
    if existing is not None and pd.to_numeric(existing[mask], errors="coerce").notna().any():
        return window, None

    values, meta = compute_vol_surge(
        window.loc[mask, "code"].tolist(), as_of=as_of, factor_path=factor_path
    )
    window = window.copy()
    if VOL_SURGE_COLUMN in window.columns:
        window[VOL_SURGE_COLUMN] = pd.to_numeric(
            window[VOL_SURGE_COLUMN], errors="coerce"
        )
    else:
        window[VOL_SURGE_COLUMN] = pd.Series(
            float("nan"), index=window.index, dtype="float64"
        )
    window.loc[mask, VOL_SURGE_COLUMN] = pd.to_numeric(
        window.loc[mask, "code"].map(values), errors="coerce"
    )
    return window, meta


def _ensure_as_of_vol_surge_proxy(
    window: pd.DataFrame,
    *,
    as_of: str,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Fill `as_of` rows with the daily + 13:30 snapshot proxy (scheme B).

    Other rows keep their existing `vol_surge_ret_15d` values (bootstrap).
    Missing history stays NaN; never fabricated as 0.
    """
    day = str(as_of)[:10]
    frame = window.copy()
    if VOL_SURGE_COLUMN in frame.columns:
        frame[VOL_SURGE_COLUMN] = pd.to_numeric(
            frame[VOL_SURGE_COLUMN], errors="coerce"
        )
    else:
        frame[VOL_SURGE_COLUMN] = pd.Series(
            float("nan"), index=frame.index, dtype="float64"
        )
    meta: dict[str, Any] = {
        "basis": "missing",
        "method": "top20_amount_days_mean_return_15d",
        "lookback_days": 15,
        "min_days": 10,
        "n_codes": 0,
        "resolved": 0,
        "coverage": 0.0,
        "value_date": day,
    }
    try:
        supply_module = _load_defensive_supply()
        values, proxy_meta = supply_module.compute_daily_vol_surge_proxy(frame, day)
        if isinstance(proxy_meta, Mapping):
            meta.update(proxy_meta)
    except Exception as exc:  # noqa: BLE001 - supply must survive proxy failure
        meta["error"] = f"{type(exc).__name__}: {exc}"
        values = {}
    if "trade_date" in frame.columns and "code" in frame.columns:
        mask = frame["trade_date"].astype(str).str.slice(0, 10) == day
        if mask.any():
            frame.loc[mask, VOL_SURGE_COLUMN] = pd.to_numeric(
                frame.loc[mask, "code"].map(values), errors="coerce"
            )
    return frame, meta


def _read_bootstrap(
    path: Path,
    *,
    as_of: str,
    days: int,
    exclude_dates: set[str],
) -> pd.DataFrame:
    if not path.exists() or days <= 0:
        return pd.DataFrame()
    try:
        dates = pd.read_parquet(path, columns=["trade_date"])
    except Exception:  # noqa: BLE001 - optional warm-up only
        return pd.DataFrame()
    ordered = sorted(
        {
            str(value)[:10]
            for value in dates["trade_date"].dropna().unique()
            if str(value)[:10] <= str(as_of)[:10]
            and str(value)[:10] not in exclude_dates
        }
    )
    if not ordered:
        return pd.DataFrame()
    available = set(ordered[-int(days):])
    try:
        import pyarrow.parquet as pq

        schema_names = set(pq.ParquetFile(path).schema.names)
        columns = [c for c in BOOTSTRAP_COLUMNS if c in schema_names]
        frame = pd.read_parquet(path, columns=columns or None)
    except Exception:  # noqa: BLE001 - fallback to full-column read
        frame = pd.read_parquet(path)
    frame = frame.copy()
    frame["trade_date"] = frame["trade_date"].astype(str).str.slice(0, 10)
    frame = frame.loc[frame["trade_date"].isin(available)].copy()
    if frame.empty:
        return frame
    if "list_trading_days" in frame.columns and "listed_days" not in frame.columns:
        frame = frame.rename(columns={"list_trading_days": "listed_days"})
    if "amount" not in frame.columns and "morning_amount" in frame.columns:
        frame["amount"] = frame["morning_amount"]
    if "turnover" not in frame.columns and "turnover_1330" in frame.columns:
        frame["turnover"] = frame["turnover_1330"]
    if "source" not in frame.columns:
        frame["source"] = "bootstrap_v7_panel"
    if "captured_at" not in frame.columns:
        frame["captured_at"] = None
    return frame


def build_window(
    *,
    out_dir: Path,
    as_of: str,
    history_days: int,
    bootstrap_panel: Optional[Path] = DEFAULT_BOOTSTRAP,
    allow_cold_start: bool = False,
    factor_path: Optional[Path] = None,
    vol_surge_mode: str = "daily_proxy",
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Build the last `history_days` trading dates, fresh rows winning.

    `vol_surge_mode="daily_proxy"` (default) fills `as_of` rows from the
    daily + 13:30 snapshot proxy; `"30m"` uses the explicit 30m store path.
    """
    if vol_surge_mode not in VOL_SURGE_MODES:
        raise ValueError(f"unknown vol_surge_mode: {vol_surge_mode!r}")
    day = str(as_of)[:10]
    fresh = read_snapshot_store(out_dir, day)
    fresh_dates = sorted(
        {
            str(value)[:10]
            for value in fresh.get("trade_date", pd.Series(dtype=str)).dropna().unique()
        }
    ) if not fresh.empty else []

    bootstrap_dates: list[str] = []
    bootstrap = pd.DataFrame()
    if bootstrap_panel is not None and len(fresh_dates) < history_days:
        missing_days = history_days - len(fresh_dates)
        bootstrap = _read_bootstrap(
            Path(bootstrap_panel),
            as_of=day,
            days=missing_days,
            exclude_dates=set(fresh_dates),
        )
        if not bootstrap.empty:
            bootstrap_dates = sorted(bootstrap["trade_date"].unique().tolist())

    frames = [frame for frame in (bootstrap, fresh) if frame is not None and not frame.empty]
    if not frames:
        raise SystemExit(
            f"no 13:30 data <= {day}; run the collector first and/or provide --bootstrap-panel"
        )
    window = pd.concat(frames, ignore_index=True)
    window["trade_date"] = window["trade_date"].astype(str).str.slice(0, 10)
    window = window.loc[window["trade_date"] <= day].copy()
    # Fresh wins on a duplicate (code, date), even if bootstrap was read first.
    rank = window["source"].eq("bootstrap_v7_panel").astype(int)
    window = (
        window.assign(_src_rank=rank)
        .sort_values(["trade_date", "code", "_src_rank"], kind="mergesort")
        .drop_duplicates(["trade_date", "code"], keep="first")
        .drop(columns="_src_rank")
    )
    dates = sorted(window["trade_date"].unique())[-int(history_days):]
    window = window.loc[window["trade_date"].isin(dates)].copy()

    if vol_surge_mode == "30m":
        # Explicit 30m path: backfill `as_of` rows from the 30m store.
        window, vol_surge_meta = _ensure_as_of_vol_surge(
            window, as_of=day, factor_path=factor_path
        )
    else:
        window, vol_surge_meta = _ensure_as_of_vol_surge_proxy(window, as_of=day)

    if not allow_cold_start and len(dates) < min(20, int(history_days)):
        raise SystemExit(
            f"window only has {len(dates)} dates; need >=20 for vol/abn features. "
            "Provide --bootstrap-panel or --allow-cold-start."
        )

    # Attach latest listing age / industry from the bootstrap for fresh rows.
    # Fresh rows do not carry listing age (the spot APIs do not expose it).
    if not bootstrap.empty:
        for column in ("listed_days", "industry"):
            if column not in bootstrap.columns:
                continue
            latest = (
                bootstrap.sort_values("trade_date")
                .groupby("code", sort=False)[column]
                .last()
                .dropna()
            )
            if latest.empty:
                continue
            if column in window.columns:
                window[column] = window[column].where(
                    window[column].notna(), window["code"].map(latest)
                )
            else:
                window[column] = window["code"].map(latest)

    meta = {
        "as_of": day,
        "history_days": int(history_days),
        "window_dates": dates,
        "fresh_dates": fresh_dates,
        "bootstrap_dates": bootstrap_dates,
        "bootstrap_panel": str(bootstrap_panel) if bootstrap_panel else None,
        "bootstrap_used": bool(bootstrap_dates),
        "rows": int(len(window)),
        "codes": int(window["code"].nunique()),
        "vol_surge_mode": vol_surge_mode,
        "vol_surge": vol_surge_meta,
    }
    return window.reset_index(drop=True), meta


# ---------------------------------------------------------------------------
# supply / GOT
# ---------------------------------------------------------------------------


def _constituents_path(
    as_of: str, root: Path, static: Path, *, allow_static: bool = False
) -> Path:
    candidate = Path(root) / str(as_of)[:10] / "tdx_board_constituents.json"
    if candidate.exists():
        return candidate
    if allow_static:
        return Path(static)
    return candidate


def _load_defensive_supply():
    """Load the standalone Node 2 module without importing the GOT package.

    The ECS runtime can be a hybrid during a staged rollout; importing
    ``src.got.node2`` executes ``src/got/__init__.py`` and drags in the whole
    orchestrator. This module has no ``src.got`` imports, so file loading keeps
    the fresh-data pipeline independent from unrelated runtime drift.
    """
    import importlib.util

    path = ROOT / "src" / "got" / "node2" / "defensive_supply.py"
    spec = importlib.util.spec_from_file_location("dsa_defensive_supply", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    # Python 3.14 dataclasses look the defining module up in sys.modules while
    # processing fields; a file-loaded module must be registered first.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_amount_history():
    """Load Node 2's amount-history module without importing ``src.got``.

    Same file-load discipline as ``_load_defensive_supply``: the collector
    stays independent from package initialization while sharing the exact
    same-time 13:30 history builder.
    """
    import importlib.util

    path = ROOT / "src" / "got" / "node2" / "amount_history.py"
    spec = importlib.util.spec_from_file_location("dsa_amount_history", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def build_supply(
    *,
    window: pd.DataFrame,
    as_of: str,
    constituents: Path,
    supply_dir: Path,
    history_days: int,
    vol_surge_meta: Optional[Mapping[str, Any]] = None,
    amount_1330_history: Optional[Mapping[str, float]] = None,
    amount_1330_history_meta: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Build the v5-defensive supply snapshot.

    No `capital.json` flow metrics are read any more: Node 6 `v5_defensive`
    (turnover share + layer3 net-flow z-score) is the sole crowding source, so
    `flow_metrics` is left at its None default and `crowded_divergence` cannot
    be produced on this path.
    """
    supply_module = _load_defensive_supply()
    build_supply_for_date = supply_module.build_supply_for_date
    load_board_members = supply_module.load_board_members
    save_supply_snapshot = supply_module.save_supply_snapshot

    members = load_board_members(constituents)
    if not members:
        raise SystemExit(f"constituents empty/missing: {constituents}")
    board_position = None
    if hasattr(supply_module, "compute_board_position_ma60"):
        board_position = supply_module.compute_board_position_ma60(
            window, members, as_of=as_of
        )
    supply = build_supply_for_date(
        window,
        members,
        as_of,
        history_days=history_days,
        board_position=board_position,
        vol_surge_meta=vol_surge_meta,
        amount_1330_history=amount_1330_history,
    )
    supply.meta["input_constituents"] = str(constituents)
    if amount_1330_history_meta is not None:
        supply.meta["amount_1330_history_meta"] = dict(amount_1330_history_meta)
    else:
        supply.meta["amount_1330_history_meta"] = {
            "basis": "missing",
            "dates": [],
            "warnings": ["amount_1330_history not provided"],
        }
    supply.meta["input_window_dates"] = sorted(window["trade_date"].unique().tolist())
    supply.meta["input_window_sources"] = sorted(
        window.get("source", pd.Series(dtype=str)).dropna().unique().tolist()
    )
    if board_position is not None:
        supply.meta["input_board_position"] = int(len(board_position))
    path = save_supply_snapshot(supply, supply_dir)
    return {
        "supply_path": path,
        "tier_counts": supply.meta.get("tier_counts", {}),
        "stocks": len(supply.stocks),
        "sectors": len(supply.sectors),
        "board_position": 0 if board_position is None else int(len(board_position)),
        "vol_surge_resolved": supply.meta.get("vol_surge_resolved"),
    }


def _got_env(as_of: str) -> dict[str, str]:
    env = os.environ.copy()
    env["GOT_DEFENSIVE_SUPPLY_DATE"] = str(as_of)[:10]
    return env


def _run_got(
    as_of: str,
    got_args: Sequence[str],
    timeout: int,
) -> None:
    env = _got_env(as_of)
    command = [sys.executable, str(ROOT / "main.py"), "--got", *got_args]
    result = subprocess.run(
        command,
        cwd=str(ROOT),
        env=env,
        timeout=timeout,
    )
    if result.returncode != 0:
        raise SystemExit(f"GOT run failed with code {result.returncode}")


def _verify_flow(as_of: str) -> dict[str, Any]:
    day_dir = ROOT / "data" / "got_daily" / str(as_of).replace("-", "")
    path = day_dir / "capital.json"
    if not path.exists():
        return {"ok": False, "reason": f"missing {path}"}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    flow = ((payload.get("evidence") or {}).get("sector_flow") or {})
    metrics = flow.get("sector_flow_metrics")
    ok = isinstance(metrics, dict) and bool(metrics)
    return {
        "ok": ok,
        "path": str(path),
        "metrics": len(metrics) if isinstance(metrics, dict) else 0,
        "capital_missing": flow.get("capital_missing"),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _clock_check(now: datetime, max_delay_minutes: int) -> bool:
    current = now.time()
    if current < CUTOFF:
        return False
    delay = (now - now.replace(hour=13, minute=30, second=0, microsecond=0)).total_seconds() / 60.0
    return delay <= float(max_delay_minutes)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Collect 13:30 A-share snapshot and build v5 defensive supply"
    )
    parser.add_argument("--date", default=date.today().isoformat(), help="trade date YYYY-MM-DD")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT, help="daily snapshot root")
    parser.add_argument(
        "--source",
        choices=("auto", "sina", "efinance", "akshare"),
        default="auto",
        help="spot source; auto tries sina, then efinance/akshare",
    )
    parser.add_argument("--force", action="store_true", help="overwrite today's snapshot")
    parser.add_argument("--dry-run", action="store_true", help="fetch and normalize, do not write")
    parser.add_argument("--allow-after-close", action="store_true", help="bypass clock guard (smoke only)")
    parser.add_argument(
        "--allow-late-capture",
        action="store_true",
        help="explicit backfill after 13:35: bypass clock guard and record late_capture metadata",
    )
    parser.add_argument("--max-delay-minutes", type=int, default=MAX_DELAY_MINUTES)
    parser.add_argument("--skip-fetch", action="store_true", help="use an existing snapshot")
    parser.add_argument("--build-supply", action="store_true", help="build data/defensive_supply/<date>.json")
    parser.add_argument("--history-days", type=int, default=DEFAULT_HISTORY_DAYS)
    parser.add_argument("--bootstrap-panel", type=Path, default=DEFAULT_BOOTSTRAP)
    parser.add_argument(
        "--factor-path",
        type=Path,
        default=DEFAULT_LIVE_FACTOR,
        help="live qfq adj_factor sidecar used by vol_surge_ret_15d (30m mode)",
    )
    parser.add_argument(
        "--vol-surge-mode",
        choices=VOL_SURGE_MODES,
        default="daily_proxy",
        help=(
            "vol_surge_ret_15d basis: daily_proxy (daily + 13:30 snapshot "
            "proxy, default) or 30m (explicit 30m store)"
        ),
    )
    parser.add_argument("--no-bootstrap", action="store_true", help="fail instead of using warm-up panel")
    parser.add_argument("--allow-cold-start", action="store_true")
    parser.add_argument("--supply-dir", type=Path, default=DEFAULT_SUPPLY)
    parser.add_argument("--constituents-root", type=Path, default=DEFAULT_CONSTITUENTS_ROOT)
    parser.add_argument("--static-constituents", type=Path, default=DEFAULT_STATIC_CONSTITUENTS)
    parser.add_argument(
        "--allow-static-constituents",
        action="store_true",
        help="explicitly allow the mutable static table when today's PIT snapshot is absent",
    )
    parser.add_argument("--require-fresh", action="store_true", help="require a fresh snapshot for --date")
    parser.add_argument("--run-got", action="store_true", help="run main.py --got (v5-defensive default core)")
    parser.add_argument("--got-args", default="", help="extra args for main.py --got")
    parser.add_argument("--got-timeout", type=int, default=5400)
    parser.add_argument("--verify-flow", action="store_true", help="check Node 3 sector_flow_metrics")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    as_of = str(args.date)[:10]
    captured_at = datetime.now().isoformat(timespec="seconds")
    supplemented: list[str] = []
    supplement_error: Optional[str] = None

    if not args.skip_fetch:
        if (
            not args.allow_late_capture
            and not args.allow_after_close
            and not _clock_check(datetime.now(), args.max_delay_minutes)
        ):
            raise SystemExit(
                "outside 13:30 capture window; schedule at 13:30 or pass "
                "--allow-late-capture for an explicit backfill "
                "(or --allow-after-close with --dry-run for smoke only)"
            )
        if args.allow_after_close and not args.dry_run:
            raise SystemExit(
                "--allow-after-close is smoke-only; add --dry-run, or collect "
                "inside the 13:30-13:35 window"
            )
        raw, source = fetch_spot(args.source)
        frame = normalize_spot_frame(
            raw, trade_date=as_of, captured_at=captured_at, source=source
        )
        if frame.empty:
            raise SystemExit("normalized snapshot is empty")
        if "最新交易日" in raw.columns:
            latest = str(raw["最新交易日"].dropna().iloc[0])[:10]
            if latest and latest != as_of:
                raise SystemExit(
                    f"spot data is for {latest}, not requested {as_of}; refusing stale snapshot"
                )
        constituents_for_coverage = _constituents_path(
            as_of,
            args.constituents_root,
            args.static_constituents,
            allow_static=args.allow_static_constituents,
        )
        try:
            frame, supplemented = _supplement_missing_constituents(
                frame,
                _constituent_codes(constituents_for_coverage),
                trade_date=as_of,
                captured_at=captured_at,
            )
        except Exception as exc:  # noqa: BLE001 - supplemental source must not kill primary snapshot
            supplement_error = f"{type(exc).__name__}: {exc}"
            supplemented = []
            print(
                f"[1330] WARNING tencent supplement failed: {supplement_error}; "
                "continuing with primary spot snapshot",
                file=sys.stderr,
            )
        print(
            f"[1330] {as_of} source={source} raw={len(raw)} kept={len(frame)} "
            f"amount={frame['morning_amount'].sum():.0f}"
        )
        if supplemented:
            print(
                f"[1330] supplemented={len(supplemented)} "
                f"source={TENCENT_SOURCE} codes={','.join(supplemented)}"
            )
        if args.vol_surge_mode == "30m":
            frame, vol_surge_meta = attach_vol_surge(
                frame, as_of=as_of, factor_path=args.factor_path
            )
        else:
            frame = frame.copy()
            frame[VOL_SURGE_COLUMN] = pd.Series(
                float("nan"), index=frame.index, dtype="float64"
            )
            vol_surge_meta = {
                "basis": "daily_proxy_pending",
                "method": "top20_amount_days_mean_return_15d",
                "lookback_days": 15,
                "min_days": 10,
                "coverage": 0.0,
                "n_codes": int(frame["code"].nunique()) if "code" in frame.columns else len(frame),
                "resolved": 0,
            }
        print(
            f"[1330] vol_surge mode={args.vol_surge_mode} basis={vol_surge_meta['basis']} "
            f"resolved={int(vol_surge_meta.get('resolved') or 0)}/{len(frame)}"
        )
        if args.dry_run:
            print(frame.head(3).to_string())
            return 0
        extra_meta = vol_surge_meta_payload(vol_surge_meta)
        if args.allow_late_capture:
            extra_meta["late_capture"] = True
        if supplemented:
            extra_meta["supplement_source"] = TENCENT_SOURCE
            extra_meta["supplement_codes"] = supplemented
        if supplement_error:
            extra_meta["supplement_error"] = supplement_error
        parquet_path, meta_path = write_snapshot(
            frame,
            out_dir=args.out_dir,
            as_of=as_of,
            source=source,
            captured_at=captured_at,
            force=args.force,
            extra_meta=extra_meta,
        )
        print(f"[1330] wrote {parquet_path} / {meta_path}")
    elif args.dry_run:
        raise SystemExit("--skip-fetch and --dry-run are mutually exclusive")

    if not args.build_supply and not args.run_got and not args.verify_flow:
        return 0

    bootstrap = None if args.no_bootstrap else args.bootstrap_panel
    window, window_meta = build_window(
        out_dir=args.out_dir,
        as_of=as_of,
        history_days=int(args.history_days),
        bootstrap_panel=bootstrap,
        allow_cold_start=args.allow_cold_start,
        factor_path=args.factor_path,
        vol_surge_mode=args.vol_surge_mode,
    )
    print(
        f"[1330] window dates={len(window_meta['window_dates'])} "
        f"fresh={len(window_meta['fresh_dates'])} "
        f"bootstrap={len(window_meta['bootstrap_dates'])}"
    )
    backfilled = window_meta.get("vol_surge")
    if backfilled:
        print(
            f"[1330] vol_surge backfilled basis={backfilled.get('basis')} "
            f"resolved={int(backfilled.get('resolved') or 0)}"
        )
    # A GOT run must never be backed by the bootstrap warm-up alone.
    # Without this check, a stale panel could masquerade as a fresh snapshot.
    if args.require_fresh or args.run_got:
        if as_of not in set(window_meta["fresh_dates"]):
            raise SystemExit(
                f"no fresh 13:30 snapshot for {as_of}; refusing stale/bootstrap-only run "
                "(use --require-fresh for build-only checks, or collect first)"
            )

    if args.build_supply:
        constituents = _constituents_path(
            as_of,
            args.constituents_root,
            args.static_constituents,
            allow_static=args.allow_static_constituents,
        )
        if not constituents.exists():
            raise SystemExit(
                f"constituents missing: {constituents}; run "
                "scripts/archive_pit_tdx_snapshot.py --refresh first"
            )
        amount_history: dict[str, float] = {}
        amount_history_meta: dict[str, Any] = {}
        try:
            amount_module = _load_amount_history()
            amount_history, amount_history_meta = (
                amount_module.build_1330_amount_history(
                    as_of,
                    store_dir=DEFAULT_30M_STORE,
                    snapshot_dir=args.out_dir,
                    bootstrap_panel=(
                        None if args.no_bootstrap else args.bootstrap_panel
                    ),
                )
            )
        except Exception as exc:  # noqa: BLE001 - history is optional; fallback basis applies
            amount_history = {}
            amount_history_meta = {
                "basis": "intraday_1330_same_time",
                "dates": [],
                "warnings": [f"{type(exc).__name__}: {exc}"],
            }
        history_dates = list(amount_history_meta.get("dates") or [])
        history_window = (
            f" window={history_dates[0]}..{history_dates[-1]}"
            if history_dates
            else ""
        )
        print(
            f"[1330] amount_history basis={amount_history_meta.get('basis')} "
            f"dates={len(history_dates)}{history_window} "
            f"sources={json.dumps(amount_history_meta.get('sources') or {}, ensure_ascii=False)}"
        )
        overlap_latest = amount_history_meta.get("overlap_latest")
        if overlap_latest:
            print(
                f"[1330] amount_history overlap date={overlap_latest.get('date')} "
                f"ratio={overlap_latest.get('snapshot_to_30m_ratio')}"
            )
        if amount_history_meta.get("coverage_note"):
            print(f"[1330] amount_history note={amount_history_meta['coverage_note']}")
        supply = build_supply(
            window=window,
            as_of=as_of,
            constituents=constituents,
            supply_dir=args.supply_dir,
            history_days=int(args.history_days),
            vol_surge_meta=window_meta.get("vol_surge"),
            amount_1330_history=amount_history,
            amount_1330_history_meta=amount_history_meta,
        )
        print(
            f"[1330] supply={supply['supply_path']} stocks={supply['stocks']} "
            f"sectors={supply['sectors']} tiers={supply['tier_counts']} "
            f"amount_pct60_basis={amount_history_meta.get('basis')}"
        )

    if args.run_got:
        _run_got(
            as_of,
            shlex.split(args.got_args),
            int(args.got_timeout),
        )
        print(f"[1330] GOT finished for {as_of}")

    if args.verify_flow:
        result = _verify_flow(as_of)
        print("[1330] Node3 sector_flow_metrics:", json.dumps(result, ensure_ascii=False))
        if not result.get("ok"):
            raise SystemExit("Node 3 sector_flow_metrics missing; inspect capital.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
