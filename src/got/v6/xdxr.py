# -*- coding: utf-8 -*-
"""TDX 除权除息（get_xdxr_info）PIT 股本模块（纯计算、零网络）。

TDX 的 ``panhouliutong`` / ``houzongguben`` 单位是「万股」，
本模块统一换算成「股」，并按交易日向前填充，得到时点（PIT）流通股本。

股本变动不只出现在 category=5：送配股上市（2）、非流通股上市（3）、
股本变化（5）、转配股上市（9）都会携带 ``panhouliutong``（除权后流通股本）。
category=15 是哨兵行（值不可信），必须排除。

设计约束：不读文件、不发请求、不写库，可在离线回放中安全调用。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date as _date
from typing import Any, Iterable, Mapping, Sequence

__all__ = [
    "ShareEvent",
    "parse_share_events",
    "build_pit_float_shares",
    "turnover_rate",
    "list_date_from_finance",
    "days_since_list",
    "tdx_market_of",
]

# TDX get_xdxr_info 中携带「除权后流通股本」的 category：
#   2=送配股上市, 3=非流通股上市, 5=股本变化, 9=转配股上市。
# category=15 为哨兵（例如 000520 2014-07-30 的 panhou=5.0），不参与解析。
_SHARE_CATEGORIES = frozenset({2, 3, 5, 9})
# 万股 -> 股
_WAN_TO_SHARES = 10_000.0


@dataclass(frozen=True)
class ShareEvent:
    """一次股本变动事件（单位：股）。"""

    date: str  # ISO 日期 YYYY-MM-DD
    raw_float_shares: float
    raw_total_shares: float


def _finite_positive(value: Any) -> float | None:
    """把任意数值转成正有限浮点数；失败返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out) or out <= 0.0:
        return None
    return out


def _to_iso(year: Any, month: Any, day: Any) -> str | None:
    try:
        return _date(int(year), int(month), int(day)).isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def parse_share_events(rows: Iterable[Mapping[str, Any]]) -> list[ShareEvent]:
    """从 TDX ``get_xdxr_info`` 行中解析股本事件。

    只保留 ``category`` 属于 ``{2, 3, 5, 9}`` 的行（2=送配股上市，
    3=非流通股上市，5=股本变化，9=转配股上市）；category 15 等其余行忽略。
    单位由万股换算为股：``panhouliutong × 1e4`` 即除权后流通股本。
    ``panhouliutong``（盘后流通）缺失/非有限/<=0 的行直接丢弃。
    输出按日期升序，且同日期只保留输入顺序中的最后一个事件。
    """
    by_date: dict[str, ShareEvent] = {}
    for row in rows or ():
        if not isinstance(row, Mapping):
            continue
        try:
            category = int(row.get("category"))
        except (TypeError, ValueError):
            continue
        if category not in _SHARE_CATEGORIES:
            continue

        iso = _to_iso(row.get("year"), row.get("month"), row.get("day"))
        if iso is None:
            continue

        float_wan = _finite_positive(row.get("panhouliutong"))
        if float_wan is None:
            continue
        raw_float_shares = float_wan * _WAN_TO_SHARES

        total_wan = _finite_positive(row.get("houzongguben"))
        raw_total_shares = (
            total_wan * _WAN_TO_SHARES if total_wan is not None else 0.0
        )

        by_date[iso] = ShareEvent(
            date=iso,
            raw_float_shares=raw_float_shares,
            raw_total_shares=raw_total_shares,
        )

    return [by_date[key] for key in sorted(by_date)]


def build_pit_float_shares(
    events: Sequence[ShareEvent], dates: Iterable[str]
) -> dict[str, float | None]:
    """为每个目标日期给出当日可见的最新流通股本（PIT）。

    ``date <= target`` 的最近事件向前填充；首个事件之前返回 None。
    """
    ordered = sorted(events, key=lambda e: e.date)
    out: dict[str, float | None] = {}
    for target in dates:
        latest: float | None = None
        for event in ordered:
            if event.date <= target:
                latest = event.raw_float_shares
            else:
                break
        out[target] = latest
    return out


def turnover_rate(
    raw_volume: float, pit_float_shares: float | None
) -> float | None:
    """换手率 = 成交量 / 流通股本，结果不做截断。"""
    if pit_float_shares is None:
        return None
    try:
        shares = float(pit_float_shares)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(shares) or shares <= 0.0:
        return None
    if raw_volume is None or isinstance(raw_volume, bool):
        return None
    try:
        volume = float(raw_volume)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(volume):
        return None
    return volume / shares


def list_date_from_finance(finance_row: Mapping[str, Any]) -> str | None:
    """从财务行 ``ipo_date``（整数 YYYYMMDD）取上市日 ISO；无效返回 None。"""
    if not isinstance(finance_row, Mapping):
        return None
    raw = finance_row.get("ipo_date")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if value <= 0:
        return None
    return _to_iso(value // 10_000, (value // 100) % 100, value % 100)


def days_since_list(list_date: str | None, trade_date: str) -> int | None:
    """上市日到交易日的自然日差；任一缺失/无效返回 None。"""
    if not list_date or not trade_date:
        return None
    try:
        start = _date.fromisoformat(list_date)
        end = _date.fromisoformat(trade_date)
    except (TypeError, ValueError):
        return None
    return (end - start).days


def tdx_market_of(code: str) -> int:
    """TDX 市场号：沪市（6/9 开头）为 1，其余为 0（深/北由调用方处理）。"""
    if not code:
        return 0
    core = str(code).strip().upper()
    if core[:2] in ("SH", "SZ", "BJ"):
        core = core[2:]
    core = core.split(".")[0].strip()
    return 1 if core[:1] in ("6", "9") else 0
