# -*- coding: utf-8 -*-
"""TDX XDXR 除权除息 → 日线前复权因子（纯计算，零网络/零 IO）。

从 ``scripts/build_all_stock_ohlcv_2024_2026.py`` 抽出的唯一口径，供日线重建
与 30m 增量更新共用：

- 只认 ``category==1``（除权除息）事件；
- 每个事件的复权系数
  ``f = (prev_close - fenhong/10 + (peigu/10)*peigujia)
        / (prev_close * (1 + songzhuangu/10 + peigu/10))``，
  ``prev_close`` 为事件日之前最后一根 bar 的收盘价（``bisect_left - 1``）；
- 每根 bar 的 ``adj_factor = Π(f | event_date > bar_date)``（后缀乘积），
  即最新 bar 的因子为 1；
- 无效/零/负的 prev_close 或系数一律跳过，并计入 ``stats``。

本模块不读文件、不发请求，可安全用于离线回放与单元测试。
"""
from __future__ import annotations

import bisect
from typing import Any, Mapping, Sequence

__all__ = ["normalize_xdxr_events", "compute_adj_series"]


def normalize_xdxr_events(rows: Sequence[Mapping[str, Any]] | None) -> list[dict]:
    """把 TDX ``get_xdxr_info`` 原始行规整为 cat1 事件列表（按日期升序）。"""
    out: list[dict] = []
    for row in rows or []:
        try:
            if int(row.get("category") if row.get("category") is not None else -1) != 1:
                continue
            year = int(row.get("year"))
            month = int(row.get("month"))
            day = int(row.get("day"))
            if not (1990 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31):
                continue
        except Exception:  # noqa: BLE001
            continue
        out.append({
            "date": f"{year:04d}-{month:02d}-{day:02d}",
            "category": 1,
            "fenhong": float(row.get("fenhong") or 0.0),
            "songzhuangu": float(row.get("songzhuangu") or 0.0),
            "peigu": float(row.get("peigu") or 0.0),
            "peigujia": float(row.get("peigujia") or 0.0),
        })
    out.sort(key=lambda e: e["date"])
    return out


def compute_adj_series(
    bar_dates: list[str],
    bar_closes: list[float],
    events: list[dict],
) -> tuple[list[float], dict]:
    """返回 (每根 bar 的 adj_factor, 统计)。factors 与 bar_dates 等长。"""
    valid: list[tuple[str, float]] = []
    skipped = 0
    for ev in events:
        idx = bisect.bisect_left(bar_dates, ev["date"]) - 1
        if idx < 0:
            skipped += 1
            continue
        prev_close = bar_closes[idx]
        if prev_close is None or prev_close <= 0:
            skipped += 1
            continue
        fenhong = ev["fenhong"]
        song = ev["songzhuangu"]
        peigu = ev["peigu"]
        peigujia = ev["peigujia"]
        denom = prev_close * (1.0 + song / 10.0 + peigu / 10.0)
        if denom <= 0:
            skipped += 1
            continue
        factor = (prev_close - fenhong / 10.0 + (peigu / 10.0) * peigujia) / denom
        if not (0.0 < factor < 100.0):
            skipped += 1
            continue
        valid.append((ev["date"], factor))

    event_dates = [d for d, _ in valid]
    suffix = [1.0] * (len(valid) + 1)
    for i in range(len(valid) - 1, -1, -1):
        suffix[i] = suffix[i + 1] * valid[i][1]

    factors: list[float] = []
    for d in bar_dates:
        k = bisect.bisect_right(event_dates, d)
        factors.append(suffix[k])
    stats = {
        "events_total": len(events),
        "events_used": len(valid),
        "events_skipped": skipped,
    }
    return factors, stats
