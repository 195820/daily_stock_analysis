#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""重建 2024-06-18..2026-11-09 全 A 股日线缓存（真实前复权 = TDX XDXR 事件）。

口径
----
- universe：TDX `get_security_count` + `get_security_list` 1000 行分页，
  仅保留沪深 A 股前缀（SH 600/601/603/605/688/689；SZ 000/001/002/003/300/301），
  排除 B 股/基金/债券/指数；
- raw：mootdx `bars(frequency=9)` 未复权日线，`[date, open, high, low, close, volume, amount]`，
  只保留 [start, end] 区间（volume = 手，amount = 元）；
- qfq：只用 XDXR `category==1`（除权除息）事件，逐事件求
  `f = (prev_close - fenhong/10 + (peigu/10)*peigujia) / (prev_close * (1 + songzhuangu/10 + peigu/10))`，
  每根 bar 的 `adj_factor = Π(f | event_date > bar_date)`，`qfq_close = raw_close * adj_factor`；
  不用 DataFrame 自算的 `pct_chg`（非官方口径）；
- 断点：每只股票落 `data/_replay/_v5_history_parts/<code>.json`，中断可续跑；
- mask：扫描 raw 中超过涨跌停上限且无 cat1 解释的缺口，对候选股各调用一次 XDXR
  确认 `category∈{9,15}`（转配股上市/股本变动）后，把事件 bar 前后各 5 根本股交易日
  写入 `mask_dates`（顶层 `masks` 汇总）；loader 只读 meta+symbols，忽略新增字段；
- 产物：`data/_replay/stock_ohlcv_cache_all_2024_2026.json`（紧凑 JSON，meta+symbols+masks）
  + `data/_replay/v5_data_fix_stock_validation.json`（逐项 pass/fail）。

用法
----
    python scripts/build_all_stock_ohlcv_2024_2026.py --limit 20 \
        --cache-out data/_replay/_v5_history_parts/_smoke_cache.json \
        --validation-out data/_replay/_v5_history_parts/_smoke_validation.json
    python scripts/build_all_stock_ohlcv_2024_2026.py --workers 8
    python scripts/build_all_stock_ohlcv_2024_2026.py --skip-fetch      # 仅装配+校验
"""

from __future__ import annotations

import argparse
import bisect
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from statistics import median
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

OUT = ROOT / "data" / "_replay" / "stock_ohlcv_cache_all_2024_2026.json"
VALIDATION_OUT = ROOT / "data" / "_replay" / "v5_data_fix_stock_validation.json"
PARTS_DIR = ROOT / "data" / "_replay" / "_v5_history_parts"
OLD_CACHE = ROOT / "data" / "_replay" / "stock_ohlcv_cache.json"

DEFAULT_START = "2024-06-18"
DEFAULT_END = "2026-11-09"

SH_PREFIXES = ("600", "601", "603", "605", "688", "689")
SZ_PREFIXES = ("000", "001", "002", "003", "300", "301")

FOCUS_CODES = ("000001", "600036", "601318", "000858", "600519")

# 涨跌停近似上限（仅用于"raw 跳空无事件解释"诊断，不做交易判定）
GROWTH_PREFIXES = ("300", "301", "688", "689")

QFQ_CROSSCHECK_MAD_LIMIT = 0.005  # 0.5%
ZERO_BAR_SHARE_LIMIT = 0.02
CALENDAR_MIN = 550
COVERAGE_MIN = 4800
ANOMALY_SAMPLE_CAP = 200

# TDX category 9（转配股上市）/ 15（股本变动）不在 cat1 前复权口径内，
# 事件日常伴随超涨跌停的 raw 缺口；用车内 ±5 根 bar 的 mask 把这些日期排除出交易/标签计算。
MASK_EVENT_CATEGORIES = (9, 15)
MASK_REASON = "cr_9_15_unadjusted"
MASK_BAR_RADIUS = 5
MASK_GAP_LIMIT_PAD = 0.01  # 与 raw 跳空诊断一致：超过涨跌停上限 +1pp 才算缺口

_PROGRESS_LOCK = threading.Lock()


# ── 基础工具 ──────────────────────────────────────────────────────────


def _clean_name(value: Any) -> str:
    return str(value or "").replace("\x00", "").strip()


def _iso_now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def _read_json(path: Path) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return None


def _limit_of(code: str) -> float:
    return 0.20 if code.startswith(GROWTH_PREFIXES) else 0.10


def _mask_window(raw_dates: list[str], event_date: str, radius: int = MASK_BAR_RADIUS) -> list[str]:
    """事件所在 bar 前后各 radius 根（含事件 bar）的本股交易日。"""
    if not raw_dates:
        return []
    idx = bisect.bisect_left(raw_dates, event_date)
    if idx >= len(raw_dates):
        idx = len(raw_dates) - 1
    lo = max(0, idx - radius)
    hi = min(len(raw_dates), idx + radius + 1)
    return raw_dates[lo:hi]


def _raw_gap_bars(part: dict) -> list[dict]:
    """本股窗口内超过涨跌停上限的相邻日 raw 缺口（排除新股前 10 根/长停牌/cat1 事件）。"""
    code = str(part.get("code") or "")
    raw = part.get("raw") or []
    if len(raw) < 2:
        return []
    limit = _limit_of(code)
    event_dates = sorted({
        e.get("date") for e in (part.get("xdxr") or []) if e.get("date")
    })
    out: list[dict] = []
    for i in range(1, len(raw)):
        prev_d, cur_d = raw[i - 1][0], raw[i][0]
        try:
            prev_c, cur_c = float(raw[i - 1][4]), float(raw[i][4])
        except (TypeError, ValueError, IndexError):
            continue
        if prev_c <= 0:
            continue
        ret = cur_c / prev_c - 1.0
        if abs(ret) <= limit + MASK_GAP_LIMIT_PAD:
            continue
        if i <= 9:
            continue
        if _date_gap_days(prev_d, cur_d) > 4:
            continue
        if any(prev_d < e <= cur_d for e in event_dates):
            continue
        out.append({
            "idx": i,
            "prev_date": prev_d,
            "date": cur_d,
            "ret": round(ret, 6),
            "limit": limit,
        })
    return out


def _fetch_cr_events(fetcher, market: int, code: str) -> list[dict]:
    """单只股票拉一次 XDXR，仅保留 category 9/15（用于确认转配股/股本变动事件）。"""
    with fetcher._mootdx_session() as client:
        rows = client.client.get_xdxr_info(int(market), code) or []
    out: list[dict] = []
    for row in rows:
        try:
            category = int(row.get("category") if row.get("category") is not None else -1)
            if category not in MASK_EVENT_CATEGORIES:
                continue
            year = int(row.get("year"))
            month = int(row.get("month"))
            day = int(row.get("day"))
            if not (1990 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31):
                continue
        except Exception:  # noqa: BLE001
            continue
        out.append({"date": f"{year:04d}-{month:02d}-{day:02d}", "category": category})
    out.sort(key=lambda e: (e["date"], e["category"]))
    return out


def detect_masks(codes: list[dict], *, start: str, end: str,
                 fetcher=None) -> dict[str, dict]:
    """扫描全部 part 的 raw 缺口；仅对候选股各调用一次 XDXR 确认 cat9/15 后生成 mask。

    返回 {code: {"event_date","dates","reason"}}；dates 为事件 bar 前后各 5 根的
    本股交易日（含事件 bar）。已确认过的 part 会缓存 `xdxr_cr_9_15`，
    重跑不再发起 XDXR 调用。
    """
    candidates: dict[str, dict] = {}
    for m in codes:
        code = m["code"]
        part = _read_json(PARTS_DIR / f"{code}.json")
        if not part or str(part.get("status") or "") != "ok":
            continue
        gaps = _raw_gap_bars(part)
        if gaps:
            candidates[code] = {"part": part, "gaps": gaps}

    masks: dict[str, dict] = {}
    n_fetched = 0
    for code in sorted(candidates):
        part = candidates[code]["part"]
        gaps = candidates[code]["gaps"]
        raw_dates = [r[0] for r in (part.get("raw") or [])]
        events = part.get("xdxr_cr_9_15")
        if events is None:
            if fetcher is None:
                continue
            try:
                events = _fetch_cr_events(fetcher, int(part.get("market") or 0), code)
            except Exception as exc:  # noqa: BLE001
                print(f"mask 事件抓取失败 {code}: {type(exc).__name__}: {exc}", flush=True)
                continue
            n_fetched += 1
            part["xdxr_cr_9_15"] = events
            _atomic_write_json(PARTS_DIR / f"{code}.json", part)

        cr_dates = sorted({
            e["date"] for e in events
            if int(e.get("category") or -1) in MASK_EVENT_CATEGORIES
            and start <= e["date"] <= end
        })
        hit_dates = sorted({
            ed for ed in cr_dates
            for g in gaps if g["prev_date"] < ed <= g["date"]
        })
        if not hit_dates:
            continue
        mask_dates: set[str] = set()
        for ed in hit_dates:
            mask_dates.update(_mask_window(raw_dates, ed))
        masks[code] = {
            "event_date": hit_dates[0],
            "dates": sorted(mask_dates),
            "reason": MASK_REASON,
        }

    print(
        f"mask 检测: 候选缺口股 {len(candidates)} 只，确认 cat9/15 事件 {len(masks)} 只，"
        f"新增 XDXR 调用 {n_fetched} 次",
        flush=True,
    )
    return masks


def _fmt_eta(seconds: float) -> str:
    seconds = max(0.0, seconds)
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}h{m:02d}m"
    return f"{m}m{s:02d}s"


# ── universe ──────────────────────────────────────────────────────────


def fetch_universe(fetcher, *, refresh: bool = False) -> list[dict]:
    """返回 [{code,name,market}]，SH/SZ A 股前缀过滤后按 code 升序。"""
    cache_path = PARTS_DIR / "_universe.json"
    if not refresh:
        cached = _read_json(cache_path)
        if cached and cached.get("items"):
            print(f"universe 复用 {cache_path.name}: {len(cached['items'])} 只")
            return cached["items"]

    last_err: Optional[str] = None
    for attempt in range(1, 4):
        try:
            with fetcher._mootdx_session() as client:
                api = client.client
                items: list[dict] = []
                seen: set[str] = set()
                counts: dict[str, int] = {}
                for market, prefixes in ((1, SH_PREFIXES), (0, SZ_PREFIXES)):
                    total = int(api.get_security_count(market) or 0)
                    counts["SH" if market == 1 else "SZ"] = total
                    for start in range(0, total, 1000):
                        batch = api.get_security_list(market, start) or []
                        if not batch:
                            break
                        for row in batch:
                            code = str(row.get("code") or "").strip()
                            if len(code) != 6 or not code.isdigit():
                                continue
                            if not code.startswith(prefixes) or code in seen:
                                continue
                            seen.add(code)
                            items.append({
                                "code": code,
                                "name": _clean_name(row.get("name")),
                                "market": market,
                            })
            items.sort(key=lambda x: x["code"])
            payload = {
                "built_at": _iso_now(),
                "market_counts": counts,
                "n_ashares": len(items),
                "sh_count": sum(1 for i in items if i["market"] == 1),
                "sz_count": sum(1 for i in items if i["market"] == 0),
                "items": items,
            }
            _atomic_write_json(cache_path, payload)
            print(
                f"universe 构建完成: A股 {len(items)} 只 "
                f"(SH {payload['sh_count']} / SZ {payload['sz_count']}; "
                f"TDX 全量 SH {counts.get('SH')} / SZ {counts.get('SZ')})"
            )
            return items
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
            print(f"universe 第 {attempt} 次失败: {last_err}", flush=True)
            time.sleep(2.0 * attempt)
    raise RuntimeError(f"无法获取 TDX 证券列表: {last_err}")


# ── 单只股票抓取 / qfq ───────────────────────────────────────────────


def _df_dates(df) -> list[str]:
    """mootdx bars 返回 DatetimeIndex；兼容 datetime 列。"""
    try:
        import pandas as pd  # 局部导入，避免无 pandas 环境无法跑 --skip-fetch
        has_dt_index = isinstance(df.index, pd.DatetimeIndex)
    except Exception:  # noqa: BLE001
        has_dt_index = hasattr(df.index, "strftime")
    if has_dt_index or "datetime" not in df.columns:
        return [str(v)[:10] for v in df.index]
    return [str(v)[:10] for v in df["datetime"]]


def _normalize_xdxr(raw_events) -> list[dict]:
    out: list[dict] = []
    for row in raw_events or []:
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


def _build_part(
    code: str,
    name: str,
    market: int,
    df,
    raw_xdxr,
    start: str,
    end: str,
) -> dict:
    dates = _df_dates(df)
    cols = set(df.columns)
    vol_col = "vol" if "vol" in cols else ("volume" if "volume" in cols else None)
    opens = df["open"].tolist() if "open" in cols else [None] * len(dates)
    highs = df["high"].tolist() if "high" in cols else [None] * len(dates)
    lows = df["low"].tolist() if "low" in cols else [None] * len(dates)
    closes = df["close"].tolist() if "close" in cols else [None] * len(dates)
    vols = df[vol_col].tolist() if vol_col else [None] * len(dates)
    amounts = df["amount"].tolist() if "amount" in cols else [None] * len(dates)

    full: list[tuple[str, float, float, float, float, float, float]] = []
    for i in range(min(len(dates), len(closes))):
        d = dates[i]
        if not (len(d) == 10 and d[4] == "-" and d[7] == "-"):
            continue
        try:
            closes_i = float(closes[i])
        except (TypeError, ValueError):
            continue
        if closes_i != closes_i or closes_i <= 0:  # NaN / 非正
            continue
        try:
            o = float(opens[i] or 0.0)
            h = float(highs[i] or 0.0)
            lo = float(lows[i] or 0.0)
            v = float(vols[i] or 0.0)
            a = float(amounts[i] or 0.0)
        except (TypeError, ValueError):
            o = h = lo = v = a = 0.0
        full.append((d, o, h, lo, closes_i, v, a))
    full.sort(key=lambda r: r[0])

    events = _normalize_xdxr(raw_xdxr)
    full_dates = [r[0] for r in full]
    full_closes = [r[4] for r in full]
    factors, fstats = compute_adj_series(full_dates, full_closes, events)

    window = [(i, r) for i, r in enumerate(full) if start <= r[0] <= end]
    raw_rows: list[list] = []
    qfq_rows: list[list] = []
    adj_rows: list[list] = []
    for i, (d, o, h, lo, c, v, a) in window:
        f = factors[i]
        raw_rows.append([d, round(o, 4), round(h, 4), round(lo, 4), round(c, 4), round(v, 2), round(a, 2)])
        qfq_rows.append([d, round(c * f, 4)])
        adj_rows.append([d, round(f, 8)])

    return {
        "name": name,
        "raw": raw_rows,
        "qfq_close": qfq_rows,
        "adj_factor": adj_rows,
        "xdxr": events,
        "raw_source": "MootdxFetcher(未复权)",
        "qfq_source": "TDX XDXR 前复权(close×adj_factor)",
        "factor_stats": fstats,
        "bars_total": len(full),
    }


def fetch_one(fetcher, meta: dict, start: str, end: str, attempts: int = 3) -> dict:
    """抓取单只股票并写 checkpoint；返回 part（含 status）。"""
    code = meta["code"]
    name = meta["name"]
    market = int(meta["market"])
    last_err = ""
    for attempt in range(1, attempts + 1):
        try:
            with fetcher._mootdx_session() as client:
                df = client.bars(symbol=code, frequency=9, start=0, offset=800)
                if df is None or len(df) == 0:
                    part = {
                        "code": code, "name": name, "market": market,
                        "status": "empty", "bars_total": 0,
                        "raw": [], "qfq_close": [], "adj_factor": [], "xdxr": [],
                        "raw_source": "", "qfq_source": "",
                        "factor_stats": {"events_total": 0, "events_used": 0, "events_skipped": 0},
                        "error": "",
                    }
                    _atomic_write_json(PARTS_DIR / f"{code}.json", part)
                    return part
                raw_xdxr = client.client.get_xdxr_info(market, code) or []
            part = {"code": code, "name": name, "market": market, "status": "ok"}
            part.update(_build_part(code, name, market, df, raw_xdxr, start, end))
            part["error"] = ""
            _atomic_write_json(PARTS_DIR / f"{code}.json", part)
            return part
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt < attempts:
                time.sleep(0.6 * attempt)
    part = {
        "code": code, "name": name, "market": market,
        "status": "error", "bars_total": 0,
        "raw": [], "qfq_close": [], "adj_factor": [], "xdxr": [],
        "raw_source": "", "qfq_source": "",
        "factor_stats": {"events_total": 0, "events_used": 0, "events_skipped": 0},
        "error": last_err,
    }
    _atomic_write_json(PARTS_DIR / f"{code}.json", part)
    return part


# ── 抓取调度 ──────────────────────────────────────────────────────────


def _part_status(code: str) -> Optional[str]:
    path = PARTS_DIR / f"{code}.json"
    if not path.exists():
        return None
    part = _read_json(path)
    if not part:
        return None
    return str(part.get("status") or "")


def run_fetch(fetcher, metas: list[dict], start: str, end: str, *, workers: int,
              force: bool = False, retry_passes: int = 2) -> dict[str, str]:
    """多线程抓取；返回 {code: status}。仅 ok/empty 视为完成。"""
    status: dict[str, str] = {}
    todo: list[dict] = []
    for m in metas:
        st = None if force else _part_status(m["code"])
        if st in ("ok", "empty"):
            status[m["code"]] = st
        else:
            todo.append(m)

    total = len(metas)
    done = len(status)
    print(f"待抓取 {len(todo)} / {total}（已完成 {done}）", flush=True)
    if not todo:
        return status

    t0 = time.time()
    try:
        from data_provider.mootdx_fetcher import MootdxFetcher  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"mootdx 不可用: {exc}") from exc

    def _on_result(code: str, st: str, err: str) -> None:
        nonlocal done
        status[code] = st
        with _PROGRESS_LOCK:
            if code in counted:
                return
            counted.add(code)
            done += 1
            if done % 200 == 0 or done == total:
                elapsed = time.time() - t0
                rate = done / elapsed if elapsed else 0.0
                remaining = total - done
                eta = remaining / rate if rate else 0
                n_ok = sum(1 for v in status.values() if v == "ok")
                n_empty = sum(1 for v in status.values() if v == "empty")
                n_err = sum(1 for v in status.values() if v == "error")
                print(
                    f"[{done}/{total}] ok={n_ok} empty={n_empty} err={n_err} "
                    f"{_fmt_eta(elapsed)} ETA={_fmt_eta(eta)} ({rate:.2f}/s)"
                    + (f" last_err={err}" if err else ""),
                    flush=True,
                )

    counted: set[str] = set(status)

    def _work(m: dict) -> dict:
        part = fetch_one(fetcher, m, start, end)
        _on_result(m["code"], str(part.get("status") or "error"), str(part.get("error") or ""))
        return part

    for p in range(retry_passes + 1):
        if not todo:
            break
        if p:
            print(f"重试轮 {p}: {len(todo)} 只", flush=True)
        failed: list[dict] = []
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {pool.submit(_work, m): m for m in todo}
            for fut in as_completed(futures):
                m = futures[fut]
                try:
                    part = fut.result()
                except Exception as exc:  # noqa: BLE001
                    _on_result(m["code"], "error", f"{type(exc).__name__}: {exc}")
                    failed.append(m)
                    continue
                if str(part.get("status") or "error") == "error":
                    failed.append(m)
        todo = failed

    print(
        f"抓取结束: ok={sum(1 for v in status.values() if v == 'ok')} "
        f"empty={sum(1 for v in status.values() if v == 'empty')} "
        f"err={sum(1 for v in status.values() if v == 'error')} "
        f"耗时 {_fmt_eta(time.time() - t0)}",
        flush=True,
    )
    return status


# ── 装配 ──────────────────────────────────────────────────────────────


def assemble(codes: list[dict], *, start: str, end: str, out_path: Path,
             n_ashares: int, masks: Optional[dict] = None) -> dict[str, Any]:
    """逐只读 checkpoint，流式写紧凑 JSON，避免整份 payload 驻留内存。

    头部 meta 先以空格占位（PAD 字节），统计完再用等长 blob 覆盖，
    因此只需单遍读取 parts，也不会把整份 symbols 读进内存。
    masks 写在 symbols 之后（loader 只读 meta+symbols，忽略尾部新键）。
    """
    masks = masks or {}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".tmp")

    calendar: set[str] = set()
    n_zero = 0
    n_error = 0
    n_missing = 0
    written = 0

    head = b'{\n"meta":'
    pad = 8192
    with open(tmp, "wb") as fh:
        fh.write(head)
        fh.write(b" " * pad)
        fh.write(b',\n"symbols": {\n')
        for i, m in enumerate(codes):
            code = m["code"]
            part = _read_json(PARTS_DIR / f"{code}.json")
            if not part:
                n_missing += 1
                entry = {
                    "name": m["name"], "raw": [], "qfq_close": [], "adj_factor": [],
                    "xdxr": [], "raw_source": "", "qfq_source": "",
                    "factor_stats": {"events_total": 0, "events_used": 0, "events_skipped": 0},
                    "error": "missing_part",
                }
            else:
                if part.get("status") == "error":
                    n_error += 1
                raw_rows = part.get("raw") or []
                if not raw_rows:
                    n_zero += 1
                for row in raw_rows:
                    calendar.add(row[0])
                entry = {
                    "name": part.get("name") or m["name"],
                    "raw": raw_rows,
                    "qfq_close": part.get("qfq_close") or [],
                    "adj_factor": part.get("adj_factor") or [],
                    "xdxr": part.get("xdxr") or [],
                    "raw_source": part.get("raw_source") or "",
                    "qfq_source": part.get("qfq_source") or "",
                    "factor_stats": part.get("factor_stats") or {},
                }
                if part.get("error"):
                    entry["error"] = part["error"]
            mask_entry = masks.get(code)
            if mask_entry:
                entry["mask_dates"] = mask_entry.get("dates") or []
                entry["mask_reason"] = mask_entry.get("reason") or MASK_REASON
                entry["mask_event_date"] = mask_entry.get("event_date") or ""
            fh.write(json.dumps(code, ensure_ascii=False).encode("utf-8"))
            fh.write(b":")
            fh.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            fh.write(b",\n" if i + 1 < len(codes) else b"\n")
            written += 1
        fh.write(b'},\n"masks":')
        fh.write(json.dumps(masks, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        fh.write(b"\n}\n")

    meta: dict[str, Any] = {
        "built_at": _iso_now(),
        "start": start,
        "end": end,
        "n_symbols": written,
        "n_ashares": n_ashares,
        "calendar_days": len(calendar),
        "calendar_first": min(calendar) if calendar else "",
        "calendar_last": max(calendar) if calendar else "",
        "qfq_source": "tdx_xdxr",
        "raw_source": "MootdxFetcher(未复权)",
        "adjust_policy": "raw=成交/涨跌停；qfq=TDX XDXR 事件前复权 close×adj_factor",
        "mask_rule": f"category{{{','.join(str(c) for c in MASK_EVENT_CATEGORIES)}}} 事件日超涨跌停缺口 → 事件 bar±{MASK_BAR_RADIUS} 根 mask",
        "masked_codes": len(masks),
        "focus_codes": list(FOCUS_CODES),
        "n_zero_bar": n_zero,
        "n_error": n_error,
        "n_missing_part": n_missing,
    }
    blob = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(blob) > pad:
        raise RuntimeError(f"meta 占位不足: {len(blob)} > {pad}")
    with open(tmp, "r+b") as fh:
        fh.seek(len(head))
        fh.write(blob + b" " * (pad - len(blob)))

    os.replace(tmp, out_path)
    print(
        f"装配完成 -> {out_path} ({out_path.stat().st_size / 1e6:.1f} MB) "
        f"symbols={written} calendar={len(calendar)} zero_bar={n_zero} err={n_error} "
        f"missing={n_missing}",
        flush=True,
    )
    return meta


# ── 校验 ──────────────────────────────────────────────────────────────


def _read_cache_masks(path: Path) -> dict:
    """从缓存尾部读取顶层 `masks`（symbols 之后追加的键，loader 不感知）。"""
    size = path.stat().st_size
    tail_size = min(size, 1 << 20)
    with open(path, "rb") as fh:
        fh.seek(size - tail_size)
        tail = fh.read().decode("utf-8", errors="ignore")
    pos = tail.rfind('"masks":')
    if pos < 0:
        return {}
    try:
        payload = json.loads("{" + tail[pos:])
    except json.JSONDecodeError:
        return {}
    return payload.get("masks") or {}


def _read_cache_meta(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        first = fh.readline().strip()
        if first != "{":
            raise ValueError(f"非法缓存头: {first[:20]}")
        meta_line = fh.readline().strip().rstrip(",")
    return json.loads("{" + meta_line + "}")["meta"]


def _iter_symbols(path: Path):
    """逐行解析装配产物：首行 '{'，第二行 meta，第三行 symbols 起点。"""
    with open(path, "r", encoding="utf-8") as fh:
        first = fh.readline().strip()
        if first != "{":
            raise ValueError(f"非法缓存头: {first[:20]}")
        meta_line = fh.readline().strip().rstrip(",")
        meta = json.loads("{" + meta_line + "}")["meta"]
        header = fh.readline().strip()
        if not header.startswith('"symbols"'):
            raise ValueError(f"非法 symbols 头: {header[:40]}")
        for line in fh:
            s = line.strip()
            if not s:
                continue
            if s in ("}", "}}", "},") or s.startswith('"masks"'):
                break
            s = s.rstrip(",")
            if not s or s == "}":
                continue
            obj = json.loads("{" + s + "}")
            code, entry = next(iter(obj.items()))
            yield code, entry


def _returns(dates: list[str], closes: list[float]) -> list[tuple[str, str, float]]:
    out = []
    for i in range(1, len(dates)):
        prev, cur = closes[i - 1], closes[i]
        if prev and prev > 0 and cur is not None:
            out.append((dates[i - 1], dates[i], cur / prev - 1.0))
    return out


def _date_gap_days(a: str, b: str) -> int:
    try:
        return (datetime.strptime(b, "%Y-%m-%d") - datetime.strptime(a, "%Y-%m-%d")).days
    except ValueError:
        return 999


def validate(path: Path, *, out_path: Path, old_cache_path: Path = OLD_CACHE) -> dict:
    meta: dict = {}
    n_stocks = 0
    n_with_bars = 0
    bar_counts: list[int] = []
    zero_codes: list[str] = []
    calendar: set[str] = set()
    loader_bad: list[str] = []
    focus: dict[str, dict] = {}
    cross_stats: list[dict] = []
    qfq_jump_samples: list[dict] = []
    qfq_jump_count = 0
    raw_gap_samples: list[dict] = []
    raw_gap_count = 0
    qfq_causes: dict[str, int] = {
        "new_listing_first10": 0, "gap_gt4d": 0, "xd_event": 0,
        "board_limit_rounding": 0, "masked_cr_9_15": 0, "other": 0,
    }
    raw_gap_causes: dict[str, int] = {
        "new_listing_first10": 0, "masked_cr_9_15": 0, "other": 0,
    }
    residual_gaps: list[dict] = []
    masked_gap_details: list[dict] = []
    mask_bad: list[dict] = []
    masks = _read_cache_masks(path)
    qfq_other_all: list[dict] = []
    raw_other_all: list[dict] = []
    event_dates_in_window: set[str] = set()
    n_events_in_window = 0
    n_total_bars = 0

    old_symbols: dict[str, Any] = {}
    if old_cache_path.exists():
        old_payload = _read_json(old_cache_path) or {}
        old_symbols = old_payload.get("symbols") or {}

    meta = _read_cache_meta(path)
    window_start = str(meta.get("start") or DEFAULT_START)
    window_end = str(meta.get("end") or DEFAULT_END)
    t0 = time.time()
    for code, entry in _iter_symbols(path):
        n_stocks += 1
        raw = entry.get("raw") or []
        qfq = entry.get("qfq_close") or []
        events = entry.get("xdxr") or []
        n_total_bars += len(raw)
        if raw:
            n_with_bars += 1
            bar_counts.append(len(raw))
        else:
            zero_codes.append(code)

        if raw and (any(len(r) < 6 for r in raw) or any(len(q) < 2 for q in qfq)):
            loader_bad.append(code)
        if raw and not qfq:
            loader_bad.append(code)

        raw_dates: list[str] = []
        raw_close: list[float] = []
        for r in raw:
            if len(r) >= 6:
                raw_dates.append(r[0])
                raw_close.append(float(r[4]))
                calendar.add(r[0])
        qfq_map = {r[0]: float(r[1]) for r in qfq if len(r) >= 2}
        qfq_dates = sorted(qfq_map)
        qfq_close = [qfq_map[d] for d in qfq_dates]

        event_dates = sorted({e.get("date") for e in events if e.get("date")})
        mask_entry = masks.get(code) or {}
        mask_dates = set(mask_entry.get("dates") or [])
        if mask_entry and raw_dates:
            expected = _mask_window(raw_dates, str(mask_entry.get("event_date") or ""))
            if expected != list(mask_entry.get("dates") or []):
                mask_bad.append({
                    "code": code,
                    "event_date": mask_entry.get("event_date"),
                    "expected_n": len(expected),
                    "actual_n": len(mask_entry.get("dates") or []),
                })
            if (
                entry.get("mask_dates") != list(mask_entry.get("dates") or [])
                or entry.get("mask_reason") != mask_entry.get("reason")
                or entry.get("mask_event_date") != mask_entry.get("event_date")
            ):
                mask_bad.append({
                    "code": code,
                    "issue": "symbol_mask_fields_mismatch",
                    "symbol_mask_dates": entry.get("mask_dates"),
                })

        # qfq 单日异常
        if len(qfq_dates) >= 2:
            growth = code.startswith(GROWTH_PREFIXES)
            for i in range(1, len(qfq_dates)):
                prev_d, cur_d = qfq_dates[i - 1], qfq_dates[i]
                if qfq_close[i - 1] <= 0:
                    continue
                ret = qfq_close[i] / qfq_close[i - 1] - 1.0
                if abs(ret) <= 0.2005:
                    continue
                if i <= 9:
                    cause = "new_listing_first10"
                elif _date_gap_days(prev_d, cur_d) > 4:
                    cause = "gap_gt4d"
                elif any(prev_d < e <= cur_d for e in event_dates):
                    cause = "xd_event"
                elif cur_d in mask_dates:
                    cause = "masked_cr_9_15"
                elif growth and abs(ret) <= 0.205:
                    cause = "board_limit_rounding"
                else:
                    cause = "other"
                qfq_causes[cause] += 1
                qfq_jump_count += 1
                if cause == "other":
                    qfq_other_all.append({
                        "code": code, "name": entry.get("name") or "",
                        "date": cur_d, "prev_date": prev_d, "ret": round(ret, 6),
                    })
                if len(qfq_jump_samples) < ANOMALY_SAMPLE_CAP:
                    qfq_jump_samples.append({
                        "code": code, "name": entry.get("name") or "",
                        "date": cur_d, "prev_date": prev_d, "ret": round(ret, 6),
                        "cause": cause,
                    })

        # raw 跳空无事件解释（连续交易日、超涨跌停、窗口内无除权事件）
        if len(raw_dates) >= 2:
            limit = _limit_of(code)
            for i in range(1, len(raw_dates)):
                prev_d, cur_d = raw_dates[i - 1], raw_dates[i]
                if raw_close[i - 1] <= 0:
                    continue
                ret = raw_close[i] / raw_close[i - 1] - 1.0
                if abs(ret) <= limit + 0.01:
                    continue
                if _date_gap_days(prev_d, cur_d) > 4:
                    continue
                if any(prev_d < e <= cur_d for e in event_dates):
                    continue
                if i <= 9:
                    cause = "new_listing_first10"
                elif cur_d in mask_dates:
                    cause = "masked_cr_9_15"
                else:
                    cause = "other"
                raw_gap_causes[cause] += 1
                raw_gap_count += 1
                if cause == "masked_cr_9_15":
                    masked_gap_details.append({
                        "code": code, "name": entry.get("name") or "",
                        "date": cur_d, "prev_date": prev_d, "ret": round(ret, 6),
                        "event_date": mask_entry.get("event_date"),
                        "reason": mask_entry.get("reason"),
                    })
                if cause == "other":
                    residual_gaps.append({
                        "code": code, "name": entry.get("name") or "",
                        "date": cur_d, "prev_date": prev_d, "ret": round(ret, 6),
                    })
                    raw_other_all.append({
                        "code": code, "name": entry.get("name") or "",
                        "date": cur_d, "prev_date": prev_d, "ret": round(ret, 6),
                    })
                if len(raw_gap_samples) < ANOMALY_SAMPLE_CAP:
                    raw_gap_samples.append({
                        "code": code, "name": entry.get("name") or "",
                        "date": cur_d, "prev_date": prev_d, "ret": round(ret, 6),
                        "limit": limit, "cause": cause,
                    })

        # 窗口内 cat1 事件计数
        for ev in events:
            ed = ev.get("date")
            if ed and window_start <= ed <= window_end:
                n_events_in_window += 1
                event_dates_in_window.add(ed)

        # 与旧 efinance qfq 交叉校验
        if code in old_symbols:
            efi_map = {
                r[0]: float(r[1])
                for r in (old_symbols[code].get("qfq_close") or [])
                if len(r) >= 2
            }
            ratios = []
            for d in qfq_dates:
                efi = efi_map.get(d)
                ours = qfq_map.get(d)
                if efi and ours and efi > 0 and ours > 0:
                    ratios.append(ours / efi)
            if len(ratios) >= 5:
                med = median(ratios)
                mad = median([abs(r - med) for r in ratios])
                cross_stats.append({
                    "code": code,
                    "name": entry.get("name") or old_symbols[code].get("name") or "",
                    "n": len(ratios),
                    "median_ratio": round(med, 8),
                    "mad_pct": round(100.0 * mad / med, 6) if med else None,
                })

        # 5 只重点标的：除权日 raw vs qfq
        if code in FOCUS_CODES:
            ev_records = []
            for ev in events:
                ed = ev.get("date")
                if not ed or not (meta.get("start", DEFAULT_START) <= ed <= meta.get("end", DEFAULT_END)):
                    continue
                pos = bisect.bisect_left(raw_dates, ed)
                if pos <= 0 or pos >= len(raw_dates):
                    continue
                prev_d, cur_d = raw_dates[pos - 1], raw_dates[pos]
                if prev_d not in qfq_map or cur_d not in qfq_map:
                    continue
                raw_ret = raw_close[pos] / raw_close[pos - 1] - 1.0
                qfq_ret = qfq_map[cur_d] / qfq_map[prev_d] - 1.0
                ev_records.append({
                    "event_date": ed,
                    "bar_date": cur_d,
                    "fenhong": ev.get("fenhong"),
                    "songzhuangu": ev.get("songzhuangu"),
                    "peigu": ev.get("peigu"),
                    "peigujia": ev.get("peigujia"),
                    "raw_ret": round(raw_ret, 6),
                    "qfq_ret": round(qfq_ret, 6),
                    "raw_minus_qfq": round(raw_ret - qfq_ret, 6),
                    "fake_drop_avoided": bool(qfq_ret > -_limit_of(code) - 0.005),
                })
            q_returns = [abs(r[2]) for r in _returns(qfq_dates, qfq_close)]
            r_returns = [abs(r[2]) for r in _returns(raw_dates, raw_close)]
            focus[code] = {
                "name": entry.get("name") or "",
                "bars": len(raw),
                "first": raw_dates[0] if raw_dates else "",
                "last": raw_dates[-1] if raw_dates else "",
                "events_in_window": ev_records,
                "max_abs_raw_ret": round(max(r_returns), 6) if r_returns else None,
                "max_abs_qfq_ret": round(max(q_returns), 6) if q_returns else None,
                "pass_no_fake_drop": all(x["fake_drop_avoided"] for x in ev_records)
                if ev_records else True,
            }

    # 交叉校验汇总
    pass_cross = [s for s in cross_stats if s["mad_pct"] is not None and s["mad_pct"] < 100 * QFQ_CROSSCHECK_MAD_LIMIT]
    cross_stats.sort(key=lambda s: (s["mad_pct"] if s["mad_pct"] is not None else 1e9), reverse=True)
    cross_fail = [
        s for s in cross_stats
        if s["mad_pct"] is None or s["mad_pct"] >= 100 * QFQ_CROSSCHECK_MAD_LIMIT
    ]
    cross_mads = [s["mad_pct"] for s in cross_stats if s["mad_pct"] is not None]

    n_ashares = int(meta.get("n_ashares") or 0)
    zero_share = (len(zero_codes) / n_stocks) if n_stocks else 1.0

    criteria = {
        "coverage_gt_4800": {
            "pass": n_ashares > COVERAGE_MIN,
            "value": n_ashares,
            "threshold": f"> {COVERAGE_MIN}",
        },
        "calendar_days_ge_550": {
            "pass": len(calendar) >= CALENDAR_MIN,
            "value": len(calendar),
            "threshold": f">= {CALENDAR_MIN}",
        },
        "zero_bar_share_lt_2pct": {
            "pass": zero_share < ZERO_BAR_SHARE_LIMIT,
            "value": round(zero_share, 6),
            "zero_bar_codes": len(zero_codes),
            "n_stocks": n_stocks,
            "threshold": "< 0.02",
        },
        "qfq_crosscheck_mad_lt_0p5pct": {
            "pass": len(cross_fail) == 0,
            "n_overlap_stocks": len(cross_stats),
            "n_pass": len(pass_cross),
            "n_fail": len(cross_fail),
            "median_of_mad_pct": round(median(cross_mads), 6) if cross_mads else None,
            "max_mad_pct": round(max(cross_mads), 6) if cross_mads else None,
            "fail_codes": cross_fail[:100],
        },
        "loader_compat": {
            "pass": len(loader_bad) == 0,
            "bad_codes": loader_bad[:100],
            "n_bad": len(loader_bad),
        },
        "unadjusted_gap_after_mask": {
            "pass": len(residual_gaps) == 0 and len(mask_bad) == 0,
            "value": len(residual_gaps),
            "threshold": "== 0（排除新股前 10 根 bar）",
            "masked_codes": len(masks),
            "masked_gap_events": masked_gap_details,
            "mask_windows_ok": len(mask_bad) == 0,
            "mask_window_bad": mask_bad,
            "residual_gaps": residual_gaps[:100],
        },
    }
    overall = all(c["pass"] for c in criteria.values())

    result = {
        "meta": {
            "generated_at": _iso_now(),
            "cache": str(path),
            "cache_bytes": path.stat().st_size,
            "start": meta.get("start"),
            "end": meta.get("end"),
            "validation_seconds": round(time.time() - t0, 1),
        },
        "cache_meta": meta,
        "criteria": criteria,
        "overall_pass": overall,
        "calendar": {
            "master_days": len(calendar),
            "first": min(calendar) if calendar else "",
            "last": max(calendar) if calendar else "",
        },
        "coverage": {
            "n_ashares": n_ashares,
            "n_symbols": n_stocks,
            "n_with_bars": n_with_bars,
            "n_zero_bar": len(zero_codes),
            "zero_bar_share": round(zero_share, 6),
            "zero_bar_codes_sample": zero_codes[:200],
        },
        "bars": {
            "total": n_total_bars,
            "median": median(bar_counts) if bar_counts else 0,
            "min": min(bar_counts) if bar_counts else 0,
            "max": max(bar_counts) if bar_counts else 0,
            "mean": round(sum(bar_counts) / len(bar_counts), 2) if bar_counts else 0,
            "p10": sorted(bar_counts)[max(0, int(0.1 * len(bar_counts)) - 1)] if bar_counts else 0,
        },
        "focus": focus,
        "masks": {
            "count": len(masks),
            "entries": masks,
            "masked_gap_events": masked_gap_details,
        },
        "crosscheck": {
            "old_cache": str(old_cache_path),
            "n_overlap_stocks": len(cross_stats),
            "n_pass": len(pass_cross),
            "n_fail": len(cross_fail),
            "mad_limit_pct": 100 * QFQ_CROSSCHECK_MAD_LIMIT,
            "fail_codes": cross_fail,
            "worst": cross_stats[:20],
            "per_stock": sorted(cross_stats, key=lambda s: s["code"]),
        },
        "anomalies": {
            "qfq_abs_daily_ret_gt_20pct": {
                "count": qfq_jump_count,
                "breakdown": qfq_causes,
                "samples": qfq_jump_samples,
                "other_all": qfq_other_all,
            },
            "raw_gap_unexplained": {
                "count": raw_gap_count,
                "breakdown": raw_gap_causes,
                "samples": raw_gap_samples,
                "other_all": raw_other_all,
                "residual": residual_gaps,
                "rule": "相邻交易日(日历间隔<=4d) |raw_ret| > 涨跌停近似上限+1pp，且 (prev, cur] 内无 category=1 事件；落在 masks 日期内的归入 masked_cr_9_15",
            },
            "cat1_event_dates_in_window": len(event_dates_in_window),
            "cat1_events_in_window": n_events_in_window,
        },
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    return result


def _print_validation(res: dict) -> None:
    print("\n================ 校验结果 ================")
    for name, c in res["criteria"].items():
        flag = "PASS" if c.get("pass") else "FAIL"
        detail = {k: v for k, v in c.items() if k not in ("pass", "fail_codes")}
        print(f"[{flag}] {name}: {json.dumps(detail, ensure_ascii=False)}")
    b = res["bars"]
    cal = res["calendar"]
    cov = res["coverage"]
    print(
        f"calendar={cal['master_days']} ({cal['first']}..{cal['last']}) "
        f"symbols={cov['n_symbols']}/{cov['n_ashares']} with_bars={cov['n_with_bars']} "
        f"zero_bar={cov['n_zero_bar']} ({cov['zero_bar_share']*100:.2f}%)"
    )
    print(f"bars/stock: total={b['total']} median={b['median']} mean={b['mean']} p10={b['p10']} min={b['min']} max={b['max']}")
    cc = res["crosscheck"]
    print(
        f"qfq 交叉校验: overlap={cc['n_overlap_stocks']} pass={cc['n_pass']} fail={cc['n_fail']} "
        f"limit={cc['mad_limit_pct']}%"
    )
    for s in cc["fail_codes"][:10]:
        print(f"  FAIL {s['code']} {s['name']} n={s['n']} med={s['median_ratio']} mad={s['mad_pct']}%")
    for code, f in res["focus"].items():
        evs = f["events_in_window"]
        print(
            f"  focus {code} {f['name']}: bars={f['bars']} events={len(evs)} "
            f"max|raw|={f['max_abs_raw_ret']} max|qfq|={f['max_abs_qfq_ret']} "
            f"no_fake_drop={f['pass_no_fake_drop']}"
        )
        for e in evs:
            print(
                f"    {e['event_date']} raw={e['raw_ret']*100:.2f}% qfq={e['qfq_ret']*100:.2f}% "
                f"diff={e['raw_minus_qfq']*100:.2f}pp fenhong={e['fenhong']}"
            )
    an = res["anomalies"]
    print(
        f"anomalies: qfq|ret|>20% = {an['qfq_abs_daily_ret_gt_20pct']['count']} "
        f"{an['qfq_abs_daily_ret_gt_20pct']['breakdown']}; "
        f"raw gap unexplained = {an['raw_gap_unexplained']['count']} "
        f"{an['raw_gap_unexplained']['breakdown']}"
    )
    mk = res["masks"]
    print(f"masks: {mk['count']} 只 -> {sorted(mk['entries'])}")
    for e in mk["masked_gap_events"]:
        print(
            f"  mask {e['code']} {e['name']} event={e['event_date']} "
            f"gap={e['prev_date']}->{e['date']} ret={e['ret']*100:.2f}%"
        )
    print(f"cat1 events in window: {an['cat1_events_in_window']} on {an['cat1_event_dates_in_window']} dates")
    print(f"overall_pass = {res['overall_pass']}")
    print("==========================================\n")


# ── 主流程 ────────────────────────────────────────────────────────────


def _select_codes(items: list[dict], limit: Optional[int]) -> list[dict]:
    if not limit or limit >= len(items):
        return items
    by_code = {m["code"]: m for m in items}
    focus = [by_code[c] for c in FOCUS_CODES if c in by_code]
    rest = [m for m in items if m["code"] not in set(FOCUS_CODES)]
    chosen = focus[:limit]
    need = max(0, limit - len(chosen))
    chosen += rest[:need]
    chosen.sort(key=lambda x: x["code"])
    return chosen


def main() -> int:
    ap = argparse.ArgumentParser(description="重建 2024-06-18..2026-11-09 全 A 股日线（TDX 真实前复权）")
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--end", default=DEFAULT_END)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0, help="仅抓前 N 只（含 5 只重点标的）")
    ap.add_argument("--force", action="store_true", help="忽略 checkpoint 全量重拉")
    ap.add_argument("--refresh-universe", action="store_true")
    ap.add_argument("--skip-fetch", action="store_true")
    ap.add_argument("--skip-validate", action="store_true")
    ap.add_argument("--no-mask-fetch", action="store_true",
                    help="只复用 part 内已缓存的 cat9/15 事件，不为新候选股发起 XDXR 调用")
    ap.add_argument("--retry-passes", type=int, default=2)
    ap.add_argument("--cache-out", default=str(OUT))
    ap.add_argument("--validation-out", default=str(VALIDATION_OUT))
    args = ap.parse_args()

    PARTS_DIR.mkdir(parents=True, exist_ok=True)
    cache_out = Path(args.cache_out)
    validation_out = Path(args.validation_out)

    from data_provider.mootdx_fetcher import MootdxFetcher

    fetcher = MootdxFetcher()
    universe = fetch_universe(fetcher, refresh=args.refresh_universe)
    codes = _select_codes(universe, args.limit or None)
    print(
        f"本次标的 {len(codes)} 只（universe {len(universe)} 只，"
        f"区间 {args.start}..{args.end}）",
        flush=True,
    )

    status: dict[str, str] = {}
    if not args.skip_fetch:
        status = run_fetch(
            fetcher, codes, args.start, args.end,
            workers=args.workers, force=args.force, retry_passes=args.retry_passes,
        )
    errors = [c for c, s in status.items() if s == "error"]
    if errors:
        print(f"警告: {len(errors)} 只抓取失败（已写 error checkpoint）: {errors[:20]}")

    masks = detect_masks(
        codes, start=args.start, end=args.end,
        fetcher=None if args.no_mask_fetch else fetcher,
    )

    meta = assemble(
        codes, start=args.start, end=args.end, out_path=cache_out,
        n_ashares=len(universe), masks=masks,
    )

    if not args.skip_validate:
        res = validate(cache_out, out_path=validation_out)
        _print_validation(res)
        if not res["overall_pass"]:
            print(f"校验未全过；明细见 {validation_out}")
    print(f"cache -> {cache_out}\nvalidation -> {validation_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
