#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Node 2 L1/L2 审计: abs8 诊断 + TDX→EM 映射覆盖率 + 板块→成分股离散度(只读离线)。

口径:
- 板块收益: T+1 open → T+5 close, 5 个交易日; quiet8 = abs8 且窗口内无单日 close-to-close >=4%。
- L2 个股收益: 用 stock_ohlcv_cache 的 raw open + qfq_close 复权; T+1 一字涨停/停牌买不进,
  T+5 一字跌停/停牌卖不出, 均剔除并单独计数; ST 按名称识别, 涨跌停阈值按代码板/ST 取近似。
- 映射: TDX 880xxx 板块名 → 东财概念/行业成分表; 先精确, 再别名, 再 difflib 模糊(>=0.68)。
  同名跨 concept/industry 的板块取成分并集; 模糊匹配只取最高分单板。

用法:
python scripts/audit_node2_board_stock_dilution.py \
  --json data/_replay/node2_board_stock_dilution.json --scope top30
python scripts/audit_node2_board_stock_dilution.py --scope all --skip-l2   # 只看 A/B
"""
from __future__ import annotations

import argparse
import csv
import difflib
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean, median
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from src.got.board_aliases import SECTOR_NAME_CANONICAL  # noqa: E402
from src.services.board_name_resolver import clean_board_name  # noqa: E402

BOARD_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
STOCK_CACHE = ROOT / "data" / "_replay" / "stock_ohlcv_cache.json"
CONCEPT_CSV = ROOT / "data" / "board_constituents" / "concept_em.csv"
INDUSTRY_CSV = ROOT / "data" / "board_constituents" / "industry_em.csv"
ALIAS_JSON = ROOT / "data" / "wencai_board_aliases.json"

BURST_THRESHOLD = 0.04
QUIET_THRESHOLD = 0.08
FORWARD_DAYS = 5
TOP_K = 30
MIN_BOARDS = 50
FUZZY_CUTOFF = 0.68
LIMIT_EPS = 0.002

_REVERSE_CANONICAL = {v: k for k, v in SECTOR_NAME_CANONICAL.items()}


# ── 通用 ──────────────────────────────────────────────────────────────

def _load_json(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _calendar(payload: dict) -> list[str]:
    days: set[str] = set()
    for v in payload.values():
        days.update(v.get("dates") or [])
    return sorted(days)


def _bias_at(entry: dict, j: int) -> Optional[float]:
    closes = entry["close"]
    if j < 59 or j >= len(closes):
        return None
    window = closes[j - 59:j + 1]
    if any(x is None for x in window):
        return None
    ma = sum(window) / 60.0
    if ma <= 0 or not closes[j]:
        return None
    return closes[j] / ma - 1.0


def _fwd(entry: dict, j: int, n: int = FORWARD_DAYS) -> Optional[float]:
    closes = entry["close"]
    opens = entry["open"]
    if j + n >= len(closes) or j + 1 >= len(opens):
        return None
    entry_px = opens[j + 1]
    exit_px = closes[j + n]
    if not entry_px or entry_px <= 0 or exit_px is None:
        return None
    return exit_px / entry_px - 1.0


def _has_burst(entry: dict, j: int, n: int = FORWARD_DAYS, th: float = BURST_THRESHOLD) -> bool:
    closes = entry["close"]
    for k in range(j + 1, min(j + n, len(closes) - 1) + 1):
        a, b = closes[k - 1], closes[k]
        if a and b and b / a - 1.0 >= th:
            return True
    return False


def _pct(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(x * 100.0, 2)


# ── A. abs8 诊断 ──────────────────────────────────────────────────────

def abs8_diagnostic(payload: dict, calendar: list[str], k: int = TOP_K) -> dict:
    idx = {c: {d: i for i, d in enumerate(v.get("dates") or [])} for c, v in payload.items()}
    top30 = {"abs": 0, "quiet": 0, "burst": 0}
    all_ = {"abs": 0, "quiet": 0, "burst": 0}
    all_board_days = 0
    n_days = 0
    rank_burst: list[int] = []
    rank_quiet: list[int] = []
    bias_burst: list[float] = []
    bias_quiet: list[float] = []

    for iso in calendar:
        rows = []
        for code, entry in payload.items():
            j = idx[code].get(iso)
            if j is None:
                continue
            b = _bias_at(entry, j)
            r = _fwd(entry, j)
            if b is None or r is None:
                continue
            rows.append((b, code, j, r, _has_burst(entry, j)))
        if len(rows) < MIN_BOARDS:
            continue
        n_days += 1
        all_board_days += len(rows)
        rows.sort(key=lambda x: (-x[0], x[1]))
        top_codes = {c for _, c, _, _, _ in rows[:k]}
        for rk, (b, code, j, r, burst) in enumerate(rows, 1):
            if r < QUIET_THRESHOLD:
                continue
            all_["abs"] += 1
            if burst:
                all_["burst"] += 1
            else:
                all_["quiet"] += 1
            if code in top_codes:
                top30["abs"] += 1
                if burst:
                    top30["burst"] += 1
                else:
                    top30["quiet"] += 1
            if burst:
                rank_burst.append(rk)
                bias_burst.append(b)
            else:
                rank_quiet.append(rk)
                bias_quiet.append(b)

    denom = k * n_days
    p_abs = top30["abs"] / denom if denom else None
    p_quiet = top30["quiet"] / denom if denom else None
    b_abs = all_["abs"] / all_board_days if all_board_days else None
    b_quiet = all_["quiet"] / all_board_days if all_board_days else None
    lift_abs = p_abs / b_abs if p_abs and b_abs else None
    lift_quiet = p_quiet / b_quiet if p_quiet and b_quiet else None
    top_burst_share = top30["burst"] / top30["abs"] if top30["abs"] else None
    all_burst_share = all_["burst"] / all_["abs"] if all_["abs"] else None
    penalty = (
        (1.0 - top_burst_share) / (1.0 - all_burst_share)
        if top_burst_share is not None and all_burst_share is not None
        else None
    )
    return {
        "n_days": n_days,
        "n_board_days": all_board_days,
        "top30": top30,
        "all": all_,
        "precision": {
            "abs8": _pct(p_abs),
            "quiet8": _pct(p_quiet),
            "abs8_lift": round(lift_abs, 3) if lift_abs is not None else None,
            "quiet8_lift": round(lift_quiet, 3) if lift_quiet is not None else None,
        },
        "base": {
            "abs8": _pct(b_abs),
            "quiet8": _pct(b_quiet),
        },
        "capture_at_top30": {
            "abs8": _pct(top30["abs"] / all_["abs"]) if all_["abs"] else None,
            "quiet8": _pct(top30["quiet"] / all_["quiet"]) if all_["quiet"] else None,
            "burst": _pct(top30["burst"] / all_["burst"]) if all_["burst"] else None,
        },
        "burst_share_among_abs8_winners": {
            "top30": _pct(top_burst_share),
            "all": _pct(all_burst_share),
        },
        "winner_rank": {
            "burst_median": median(rank_burst) if rank_burst else None,
            "quiet_median": median(rank_quiet) if rank_quiet else None,
            "burst_mean": round(mean(rank_burst), 1) if rank_burst else None,
            "quiet_mean": round(mean(rank_quiet), 1) if rank_quiet else None,
        },
        "winner_bias": {
            "burst_mean_pct": _pct(mean(bias_burst)) if bias_burst else None,
            "quiet_mean_pct": _pct(mean(bias_quiet)) if bias_quiet else None,
        },
        "decomposition": {
            "abs8_lift": round(lift_abs, 3) if lift_abs is not None else None,
            "burst_share_penalty": round(penalty, 3) if penalty is not None else None,
            "quiet8_lift_calc": round(lift_abs * penalty, 3)
            if lift_abs is not None and penalty is not None
            else None,
            "quiet8_lift_observed": round(lift_quiet, 3) if lift_quiet is not None else None,
        },
    }


# ── B. TDX → EM 映射 ──────────────────────────────────────────────────

def load_em_boards() -> dict[str, dict]:
    """EM 板块名 → {codes, names, sources, board_codes}；同名跨表取并集。"""
    out: dict[str, dict] = {}
    for path, source in ((CONCEPT_CSV, "concept"), (INDUSTRY_CSV, "industry")):
        with open(path, "r", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                name = clean_board_name(row.get("板块名称", ""))
                if not name:
                    continue
                code = (row.get("股票代码") or "").strip().split(".")[0].zfill(6)
                if not code or len(code) != 6:
                    continue
                bucket = out.setdefault(
                    name,
                    {"codes": set(), "names": {}, "sources": set(), "board_codes": set()},
                )
                bucket["codes"].add(code)
                bucket["names"].setdefault(code, (row.get("股票名称") or "").strip())
                bucket["sources"].add(source)
                if row.get("板块代码"):
                    bucket["board_codes"].add(row["板块代码"].strip())
    return out


def load_aliases() -> dict[str, set[str]]:
    aliases: dict[str, set[str]] = defaultdict(set)
    for src, dst in SECTOR_NAME_CANONICAL.items():
        aliases[src].add(dst)
        aliases[dst].add(src)
    try:
        raw = _load_json(ALIAS_JSON)
        for src, entry in (raw.get("aliases") or {}).items():
            # 只信手工别名；auto 别名（如 化工机械→工程机械、房产服务→托育服务）
            # 未经过人工确认，不能进入 strict 映射，否则 L2 会被错误成分污染。
            if isinstance(entry, dict) and entry.get("source") != "manual":
                continue
            target = entry if isinstance(entry, str) else (entry.get("target") or "")
            if src and target:
                aliases[clean_board_name(src)].add(clean_board_name(target))
    except Exception:
        pass
    return aliases


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def match_board(
    name: str,
    em: dict[str, dict],
    em_names: list[str],
    aliases: dict[str, set[str]],
) -> dict:
    clean = clean_board_name(name)
    variants = [clean]
    variants += sorted(aliases.get(clean, set()))
    for v in variants:
        if v in em:
            bucket = em[v]
            return {
                "matched": True,
                "usable": True,
                "match_type": "exact" if v == clean else "alias",
                "matched_name": v,
                "score": 1.0,
                "sources": sorted(bucket["sources"]),
                "n_constituents": len(bucket["codes"]),
                "codes": sorted(bucket["codes"]),
                "names": bucket["names"],
            }
    candidates = []
    for v in variants:
        for cand in difflib.get_close_matches(v, em_names, n=3, cutoff=FUZZY_CUTOFF):
            candidates.append((_ratio(v, cand), cand))
    candidates.sort(key=lambda x: (-x[0], x[1]))
    if candidates:
        score, cand = candidates[0]
        bucket = em[cand]
        return {
            "matched": True,
            "usable": False,
            "match_type": "fuzzy",
            "matched_name": cand,
            "score": round(score, 3),
            "sources": sorted(bucket["sources"]),
            "n_constituents": len(bucket["codes"]),
            "codes": sorted(bucket["codes"]),
            "names": bucket["names"],
            "candidates": [{"name": c, "score": round(s, 3)} for s, c in candidates[:5]],
        }
    return {
        "matched": False,
        "usable": False,
        "match_type": "unmatched",
        "matched_name": None,
        "score": None,
        "sources": [],
        "n_constituents": 0,
        "codes": [],
        "names": {},
    }


def mapping_coverage(
    payload: dict,
    stock_symbols: dict,
    em: dict[str, dict],
    aliases: dict[str, set[str]],
    stock_start: Optional[str],
    stock_end: Optional[str],
) -> dict:
    em_names = sorted(em)
    boards = []
    counts = defaultdict(int)
    constituent_codes: set[str] = set()
    for code, entry in payload.items():
        name = clean_board_name(entry.get("name", ""))
        m = match_board(name, em, em_names, aliases)
        in_cache = sum(1 for s in m["codes"] if s in stock_symbols)
        counts[f"match_{m['match_type']}"] += 1
        if m["usable"]:
            counts["strict_matched"] += 1
            if m["n_constituents"] == 0:
                counts["matched_zero_constituents"] += 1
            else:
                counts["matched_with_constituents"] += 1
            counts["constituents_total"] += m["n_constituents"]
            counts["constituents_in_stock_cache"] += in_cache
            constituent_codes.update(m["codes"])
        elif m["match_type"] == "fuzzy":
            counts["fuzzy_candidate"] += 1
        else:
            counts["unmatched"] += 1
        boards.append(
            {
                "code": code,
                "name": name,
                "match_type": m["match_type"],
                "usable": m["usable"],
                "matched_name": m["matched_name"],
                "score": m["score"],
                "sources": m["sources"],
                "n_constituents": m["n_constituents"],
                "n_in_stock_cache": in_cache,
                "codes": m["codes"],
                "names": m["names"],
                "candidates": m.get("candidates", []),
            }
        )

    board_days_total = sum(len(v.get("dates") or []) for v in payload.values())
    board_days_matched = sum(
        len(payload[b["code"]].get("dates") or [])
        for b in boards
        if b["usable"]
    )
    board_days_loose = sum(
        len(payload[b["code"]].get("dates") or [])
        for b in boards
        if b["match_type"] != "unmatched"
    )
    window_days = 0
    window_matched = 0
    window_loose = 0
    for b in boards:
        dates = payload[b["code"]].get("dates") or []
        for d in dates:
            if stock_start and d < stock_start:
                continue
            if stock_end and d > stock_end:
                continue
            window_days += 1
            if b["usable"]:
                window_matched += 1
            if b["match_type"] != "unmatched":
                window_loose += 1

    n_boards = len(boards)
    strict = counts["strict_matched"]
    loose = strict + counts["fuzzy_candidate"]
    return {
        "summary": {
            "n_tdx_boards": n_boards,
            "strict_matched": strict,
            "strict_pct": _pct(strict / n_boards) if n_boards else None,
            "loose_matched": loose,
            "loose_pct": _pct(loose / n_boards) if n_boards else None,
            "fuzzy_candidate": counts["fuzzy_candidate"],
            "unmatched": counts["unmatched"],
            "match_exact": counts["match_exact"],
            "match_alias": counts["match_alias"],
            "match_fuzzy": counts["match_fuzzy"],
            "matched_with_constituents": counts["matched_with_constituents"],
            "matched_zero_constituents": counts["matched_zero_constituents"],
            "zero_constituent_pct": _pct(
                counts["matched_zero_constituents"] / strict
            )
            if strict
            else None,
            "constituents_total": counts["constituents_total"],
            "constituents_unique": len(constituent_codes),
            "constituents_in_stock_cache": counts["constituents_in_stock_cache"],
            "constituent_stock_cache_pct": _pct(
                counts["constituents_in_stock_cache"] / counts["constituents_total"]
            )
            if counts["constituents_total"]
            else None,
            "board_days_total": board_days_total,
            "board_days_matched": board_days_matched,
            "board_day_matched_pct": _pct(board_days_matched / board_days_total)
            if board_days_total
            else None,
            "board_days_loose": board_days_loose,
            "board_day_loose_pct": _pct(board_days_loose / board_days_total)
            if board_days_total
            else None,
            "window": {"start": stock_start, "end": stock_end},
            "window_board_days": window_days,
            "window_board_days_matched": window_matched,
            "window_board_day_matched_pct": _pct(window_matched / window_days)
            if window_days
            else None,
            "window_board_days_loose": window_loose,
            "window_board_day_loose_pct": _pct(window_loose / window_days)
            if window_days
            else None,
            "stock_cache_symbols": len(stock_symbols),
        },
        "examples": {
            "unmatched": [b for b in boards if b["match_type"] == "unmatched"][:20],
            "fuzzy": [b for b in boards if b["match_type"] == "fuzzy"][:20],
            "zero_constituents": [b for b in boards if b["matched_name"] and b["n_constituents"] == 0][:20],
        },
        "boards": boards,
    }


# ── C. L2 板块→成分股离散度 ──────────────────────────────────────────

def load_stock_data() -> tuple[dict[str, dict], dict[str, Any]]:
    payload = _load_json(STOCK_CACHE)
    meta = payload.get("meta") or {}
    out: dict[str, dict] = {}
    for code, v in (payload.get("symbols") or {}).items():
        raw = v.get("raw") or []
        qfq = v.get("qfq_close") or []
        raw_by_date = {}
        for row in raw:
            if len(row) >= 6:
                d, o, h, l, c, vol = row[:6]
                raw_by_date[d] = (o, h, l, c, vol)
        qfq_by_date = {row[0]: row[1] for row in qfq if len(row) >= 2}
        if not raw_by_date or not qfq_by_date:
            continue
        out[code] = {
            "name": v.get("name") or "",
            "raw": raw_by_date,
            "qfq": qfq_by_date,
            "dates": sorted(raw_by_date),
        }
    return out, meta


def _limit_threshold(code: str, is_st: bool) -> float:
    if code.startswith(("300", "301", "688", "689")):
        return 0.198 if not is_st else 0.198  # 创业板/科创板 ST 仍 20%
    if code.startswith(("8", "4")):
        return 0.298
    return 0.048 if is_st else 0.098


def _one_word(entry: dict, date: str, code: str, is_st: bool, direction: str) -> bool:
    """direction='up' 涨停买不进; 'down' 跌停卖不出。"""
    row = entry["raw"].get(date)
    if row is None:
        return True
    o, h, l, c, vol = row
    if vol is None or vol <= 0:
        return True
    if h is None or l is None or c is None or h != l:
        return False
    dates = entry["dates"]
    try:
        pos = dates.index(date)
    except ValueError:
        return False
    if pos == 0:
        return False
    prev = entry["raw"][dates[pos - 1]][3]
    if not prev:
        return False
    chg = c / prev - 1.0
    lim = _limit_threshold(code, is_st)
    if direction == "up":
        return chg >= lim - LIMIT_EPS
    return chg <= -(lim - LIMIT_EPS)


def _stock_ret_and_flags(
    code: str,
    entry_date: str,
    exit_date: str,
    is_st: bool,
) -> dict:
    entry = STOCK_DATA.get(code) if STOCK_DATA else None
    if entry is None:
        return {"status": "no_stock_cache"}
    raw_e = entry["raw"].get(entry_date)
    raw_x = entry["raw"].get(exit_date)
    qfq_e = entry["qfq"].get(entry_date)
    qfq_x = entry["qfq"].get(exit_date)
    if raw_e is None or raw_x is None or qfq_e is None or qfq_x is None:
        return {"status": "missing_price"}
    o, h, l, c, vol = raw_e
    if not o or not c or vol is None or vol <= 0:
        return {"status": "entry_suspended"}
    if _one_word(entry, entry_date, code, is_st, "up"):
        return {"status": "entry_limit_up"}
    if _one_word(entry, exit_date, code, is_st, "down"):
        return {"status": "exit_limit_down"}
    adj = qfq_e / c
    entry_px = o * adj
    ret = qfq_x / entry_px - 1.0 if entry_px > 0 else None
    # 个股 quiet8: T+1..T+5 qfq close-to-close 无 >=4%
    burst = False
    dates = entry["dates"]
    try:
        i0 = dates.index(entry_date)
        i1 = dates.index(exit_date)
    except ValueError:
        return {"status": "missing_price"}
    for k in range(i0 + 1, i1 + 1):
        a = entry["qfq"].get(dates[k - 1])
        b = entry["qfq"].get(dates[k])
        if a and b and b / a - 1.0 >= BURST_THRESHOLD:
            burst = True
            break
    return {"status": "ok", "ret": ret, "burst": burst}


def _quantile(values: list[float], q: float) -> Optional[float]:
    if not values:
        return None
    return float(np.percentile(values, q))


def l2_dispersion(
    payload: dict,
    mapping: dict,
    stock_data: dict[str, dict],
    start: Optional[str],
    end: Optional[str],
    scope: str,
    k: int = TOP_K,
) -> dict:
    global STOCK_DATA
    STOCK_DATA = stock_data
    mapping_by_code = {b["code"]: b for b in mapping["boards"]}
    idx = {c: {d: i for i, d in enumerate(v.get("dates") or [])} for c, v in payload.items()}

    top_by_date: dict[str, set[str]] = {}
    if scope == "top30":
        for iso in _calendar(payload):
            rows = []
            for code, entry in payload.items():
                j = idx[code].get(iso)
                if j is None:
                    continue
                b = _bias_at(entry, j)
                if b is None:
                    continue
                rows.append((b, code))
            if len(rows) >= MIN_BOARDS:
                rows.sort(key=lambda x: (-x[0], x[1]))
                top_by_date[iso] = {c for _, c in rows[:k]}

    rows = []
    status_counts = defaultdict(int)
    for code, entry in payload.items():
        m = mapping_by_code.get(code)
        if not m or not m.get("usable") or not m["matched_name"]:
            continue
        dates = entry.get("dates") or []
        for j, iso in enumerate(dates):
            if start and iso < start:
                continue
            if end and iso > end:
                continue
            if j + FORWARD_DAYS >= len(dates):
                continue
            if scope == "top30" and code not in top_by_date.get(iso, set()):
                continue
            board_ret = _fwd(entry, j)
            if board_ret is None:
                continue
            entry_date = dates[j + 1]
            exit_date = dates[j + FORWARD_DAYS]
            codes = [c for c in m.get("codes") or []]
            if not codes:
                continue
            rets = []
            quiet_flags = []
            for sc in codes:
                sname = (m.get("names") or {}).get(sc, "")
                is_st = "ST" in sname.upper()
                res = _stock_ret_and_flags(sc, entry_date, exit_date, is_st)
                status_counts[res["status"]] += 1
                if res["status"] == "ok" and res.get("ret") is not None:
                    rets.append(res["ret"])
                    quiet_flags.append(not res.get("burst"))
            if not rets:
                status_counts["board_day_no_tradable"] += 1
                continue
            tradable = len(rets)
            board_burst = _has_burst(entry, j)
            board_quiet = board_ret >= QUIET_THRESHOLD and not board_burst
            stock_abs8 = sum(1 for r in rets if r >= QUIET_THRESHOLD) / tradable
            stock_quiet8 = (
                sum(1 for r, q in zip(rets, quiet_flags) if r >= QUIET_THRESHOLD and q)
                / tradable
            )
            rows.append(
                {
                    "date": iso,
                    "code": code,
                    "board": m["name"],
                    "matched_name": m["matched_name"],
                    "board_ret": board_ret,
                    "board_abs8": board_ret >= QUIET_THRESHOLD,
                    "board_quiet8": board_quiet,
                    "n_constituents": len(codes),
                    "n_in_stock_cache": int(m.get("n_in_stock_cache") or 0),
                    "n_tradable": tradable,
                    "eq_mean": mean(rets),
                    "median": median(rets),
                    "std": float(np.std(rets)),
                    "iqr": (_quantile(rets, 75) - _quantile(rets, 25)) if len(rets) > 1 else 0.0,
                    "share_below_board": sum(1 for r in rets if r < board_ret) / tradable,
                    "stock_abs8": stock_abs8,
                    "stock_quiet8": stock_quiet8,
                }
            )

    def _avg(key: str) -> Optional[float]:
        vals = [r[key] for r in rows if r.get(key) is not None]
        return round(mean(vals), 6) if vals else None

    by_board: dict[str, dict] = {}
    for r in rows:
        b = by_board.setdefault(
            r["code"],
            {
                "board": r["board"],
                "matched_name": r["matched_name"],
                "n_days": 0,
                "board_ret": [],
                "eq_mean": [],
                "std": [],
                "share_below_board": [],
                "stock_abs8": [],
                "stock_quiet8": [],
                "n_constituents": [],
                "n_in_stock_cache": [],
                "n_tradable": [],
            },
        )
        b["n_days"] += 1
        for key in (
            "board_ret",
            "eq_mean",
            "std",
            "share_below_board",
            "stock_abs8",
            "stock_quiet8",
            "n_constituents",
            "n_in_stock_cache",
            "n_tradable",
        ):
            b[key].append(r[key])
    def _mean_ratio(nums: list[float], dens: list[float]) -> Optional[float]:
        vals = [n / d for n, d in zip(nums, dens) if d]
        return mean(vals) if vals else None

    by_board_out = []
    for code, b in by_board.items():
        lt3 = sum(1 for x in b["n_tradable"] if x < 3)
        by_board_out.append(
            {
                "code": code,
                "board": b["board"],
                "matched_name": b["matched_name"],
                "n_days": b["n_days"],
                "board_ret_mean_pct": _pct(mean(b["board_ret"])),
                "eq_mean_pct": _pct(mean(b["eq_mean"])),
                "std_mean_pct": _pct(mean(b["std"])),
                "share_below_board_pct": _pct(mean(b["share_below_board"])),
                "stock_abs8_pct": _pct(mean(b["stock_abs8"])),
                "stock_quiet8_pct": _pct(mean(b["stock_quiet8"])),
                "n_constituents_mean": round(mean(b["n_constituents"]), 1),
                "n_in_stock_cache_mean": round(mean(b["n_in_stock_cache"]), 1),
                "constituent_coverage_pct": _pct(
                    _mean_ratio(b["n_in_stock_cache"], b["n_constituents"])
                ),
                "n_tradable_mean": round(mean(b["n_tradable"]), 1),
                "n_tradable_p25": round(_quantile(b["n_tradable"], 25), 1),
                "n_tradable_median": round(_quantile(b["n_tradable"], 50), 1),
                "n_tradable_p75": round(_quantile(b["n_tradable"], 75), 1),
                "n_days_lt3": lt3,
                "pct_days_lt3": _pct(lt3 / b["n_days"]) if b["n_days"] else None,
            }
        )
    by_board_out.sort(key=lambda x: (-x["n_days"], x["code"]))

    no_tradable = status_counts.get("board_day_no_tradable", 0)
    all_tradable = [0] * no_tradable + [r["n_tradable"] for r in rows]
    total_board_days = len(all_tradable)
    lt3 = sum(1 for x in all_tradable if x < 3)
    hist = {"0": no_tradable, "1": 0, "2": 0, "3-5": 0, "6-10": 0, "11-20": 0, ">20": 0}
    for n in all_tradable:
        if n == 0:
            continue  # 已计入 hist["0"]
        if n == 1:
            hist["1"] += 1
        elif n == 2:
            hist["2"] += 1
        elif n <= 5:
            hist["3-5"] += 1
        elif n <= 10:
            hist["6-10"] += 1
        elif n <= 20:
            hist["11-20"] += 1
        else:
            hist[">20"] += 1
    cov_vals = [
        r["n_in_stock_cache"] / r["n_constituents"]
        for r in rows
        if r["n_constituents"]
    ]
    trad_vals = [
        r["n_tradable"] / r["n_in_stock_cache"]
        for r in rows
        if r["n_in_stock_cache"]
    ]
    quiet_gt_abs = sum(1 for r in rows if r["stock_quiet8"] > r["stock_abs8"] + 1e-9)
    quiet_eq_abs = sum(
        1
        for r in rows
        if r["stock_abs8"] > 0 and abs(r["stock_quiet8"] - r["stock_abs8"]) <= 1e-9
    )
    rows_with_abs = sum(1 for r in rows if r["stock_abs8"] > 0)

    return {
        "summary": {
            "scope": scope,
            "window": {"start": start, "end": end},
            "n_board_days": len(rows),
            "n_boards": len(by_board_out),
            "n_board_days_total": total_board_days,
            "n_board_days_no_tradable": no_tradable,
            "pct_board_days_no_tradable": _pct(no_tradable / total_board_days)
            if total_board_days
            else None,
            "n_board_days_lt3": lt3,
            "pct_board_days_lt3": _pct(lt3 / total_board_days) if total_board_days else None,
            "n_tradable_mean": round(mean(all_tradable), 2) if all_tradable else None,
            "n_tradable_quantiles": {
                "min": round(_quantile(all_tradable, 0), 1) if all_tradable else None,
                "p10": round(_quantile(all_tradable, 10), 1) if all_tradable else None,
                "p25": round(_quantile(all_tradable, 25), 1) if all_tradable else None,
                "median": round(_quantile(all_tradable, 50), 1) if all_tradable else None,
                "p75": round(_quantile(all_tradable, 75), 1) if all_tradable else None,
                "p90": round(_quantile(all_tradable, 90), 1) if all_tradable else None,
                "max": round(_quantile(all_tradable, 100), 1) if all_tradable else None,
            },
            "n_tradable_histogram": hist,
            "n_constituents_mean": round(mean([r["n_constituents"] for r in rows]), 1)
            if rows
            else None,
            "n_in_stock_cache_mean": round(mean([r["n_in_stock_cache"] for r in rows]), 1)
            if rows
            else None,
            "constituent_coverage_pct_mean": _pct(mean(cov_vals)) if cov_vals else None,
            "tradable_ratio_pct_mean": _pct(mean(trad_vals)) if trad_vals else None,
            "stock_quiet8_gt_abs8_violations": quiet_gt_abs,
            "stock_quiet8_eq_abs8_rows": quiet_eq_abs,
            "n_rows_with_abs8": rows_with_abs,
            "status_counts": dict(status_counts),
            "coverage_note": (
                "n_in_stock_cache = constituents present in the stock cache at mapping time "
                "(coverage audit); not a board-day temporal match"
            ),
            "board_ret_mean_pct": _pct(_avg("board_ret")),
            "eq_mean_pct": _pct(_avg("eq_mean")),
            "median_pct": _pct(_avg("median")),
            "std_mean_pct": _pct(_avg("std")),
            "iqr_mean_pct": _pct(_avg("iqr")),
            "share_below_board_pct": _pct(_avg("share_below_board")),
            "board_abs8_pct": _pct(_avg("board_abs8")),
            "board_quiet8_pct": _pct(_avg("board_quiet8")),
            "stock_abs8_pct": _pct(_avg("stock_abs8")),
            "stock_quiet8_pct": _pct(_avg("stock_quiet8")),
            "index_minus_eq_pct": _pct((_avg("board_ret") or 0) - (_avg("eq_mean") or 0))
            if rows
            else None,
        },
        "by_board": by_board_out,
        "examples": rows[:50],
    }


# ── CLI ───────────────────────────────────────────────────────────────

def _print_abs8(a: dict) -> None:
    print("\n=== A. abs8 / quiet8 诊断 ===")
    print(
        f"days={a['n_days']} board-days={a['n_board_days']} "
        f"top30 abs8={a['top30']['abs']} quiet8={a['top30']['quiet']} burst={a['top30']['burst']}"
    )
    print(
        f"precision abs8={a['precision']['abs8']}% quiet8={a['precision']['quiet8']}% "
        f"lift abs8={a['precision']['abs8_lift']}x quiet8={a['precision']['quiet8_lift']}x"
    )
    print(
        f"base abs8={a['base']['abs8']}% quiet8={a['base']['quiet8']}% "
        f"capture@30 abs8={a['capture_at_top30']['abs8']}% quiet8={a['capture_at_top30']['quiet8']}% "
        f"burst={a['capture_at_top30']['burst']}%"
    )
    print(
        f"burst share top30={a['burst_share_among_abs8_winners']['top30']}% "
        f"all={a['burst_share_among_abs8_winners']['all']}%"
    )
    print(
        f"winner rank burst={a['winner_rank']['burst_median']} quiet={a['winner_rank']['quiet_median']} "
        f"| bias burst={a['winner_bias']['burst_mean_pct']}% quiet={a['winner_bias']['quiet_mean_pct']}%"
    )
    d = a["decomposition"]
    print(
        f"decomposition: quiet8 lift {d['quiet8_lift_observed']}x = "
        f"abs8 {d['abs8_lift']}x × burst penalty {d['burst_share_penalty']}x "
        f"(calc {d['quiet8_lift_calc']}x)"
    )


def _print_mapping(m: dict) -> None:
    s = m["summary"]
    print("\n=== B. TDX→EM 映射覆盖率 ===")
    print(
        f"boards={s['n_tdx_boards']} strict={s['strict_matched']} ({s['strict_pct']}%) "
        f"exact={s['match_exact']} alias={s['match_alias']} | "
        f"fuzzy_candidate={s['fuzzy_candidate']} loose={s['loose_matched']} ({s['loose_pct']}%) "
        f"unmatched={s['unmatched']}"
    )
    print(
        f"zero-constituent strict={s['matched_zero_constituents']} ({s['zero_constituent_pct']}%) "
        f"constituents={s['constituents_total']} unique={s['constituents_unique']} "
        f"in_stock_cache={s['constituents_in_stock_cache']} ({s['constituent_stock_cache_pct']}%)"
    )
    print(
        f"board-days strict={s['board_days_matched']}/{s['board_days_total']} "
        f"({s['board_day_matched_pct']}%) | window {s['window']} "
        f"{s['window_board_days_matched']}/{s['window_board_days']} "
        f"({s['window_board_day_matched_pct']}%)"
    )
    print("fuzzy candidates are NOT used in L2; confirm aliases before use.")
    if m["examples"]["unmatched"]:
        print("unmatched sample:", [(b["code"], b["name"]) for b in m["examples"]["unmatched"][:10]])
    if m["examples"]["fuzzy"]:
        print(
            "fuzzy sample:",
            [(b["name"], b["matched_name"], b["score"]) for b in m["examples"]["fuzzy"][:10]],
        )
    if m["examples"]["zero_constituents"]:
        print(
            "zero-constituent sample:",
            [(b["name"], b["matched_name"]) for b in m["examples"]["zero_constituents"][:10]],
        )


def _print_l2(l: dict) -> None:
    s = l["summary"]
    print("\n=== C. L2 板块→成分股 (proxy) ===")
    print(f"scope={s['scope']} window={s['window']} board-days={s['n_board_days']} boards={s['n_boards']}")
    print(
        f"board_ret={s['board_ret_mean_pct']}% eq_mean={s['eq_mean_pct']}% "
        f"median={s['median_pct']}% std={s['std_mean_pct']}% iqr={s['iqr_mean_pct']}%"
    )
    print(
        f"share_below_board={s['share_below_board_pct']}% "
        f"board abs8={s['board_abs8_pct']}% quiet8={s['board_quiet8_pct']}% | "
        f"stock abs8={s['stock_abs8_pct']}% quiet8={s['stock_quiet8_pct']}%"
    )
    print("status:", s["status_counts"])
    print(
        f"n_tradable (incl. 0): mean={s['n_tradable_mean']} q={s['n_tradable_quantiles']} "
        f"hist={s['n_tradable_histogram']} <3={s['n_board_days_lt3']}/"
        f"{s['n_board_days_total']} ({s['pct_board_days_lt3']}%)"
    )
    print(
        f"coverage (stock-cache presence, not temporal): "
        f"n_const={s['n_constituents_mean']} n_cached={s['n_in_stock_cache_mean']} "
        f"({s['constituent_coverage_pct_mean']}%) "
        f"tradable/cached={s['tradable_ratio_pct_mean']}%"
    )
    print(
        f"quiet8<=abs8 check: violations={s['stock_quiet8_gt_abs8_violations']} "
        f"eq_rows={s['stock_quiet8_eq_abs8_rows']} rows_with_abs8={s['n_rows_with_abs8']}"
    )
    if l["by_board"]:
        print("top boards by days:")
        for b in l["by_board"][:8]:
            print(
                f"  {b['code']} {b['board']}->{b['matched_name']} days={b['n_days']} "
                f"board={b['board_ret_mean_pct']}% eq={b['eq_mean_pct']}% "
                f"std={b['std_mean_pct']}% below={b['share_below_board_pct']}% "
                f"stock_q8={b['stock_quiet8_pct']}% n={b['n_tradable_mean']}"
            )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 L1/L2 审计")
    parser.add_argument("--json", default=str(ROOT / "data" / "_replay" / "node2_board_stock_dilution.json"))
    parser.add_argument("--scope", choices=("top30", "all"), default="top30")
    parser.add_argument("--skip-l2", action="store_true")
    parser.add_argument("--max-days", type=int, default=None)
    parser.add_argument("--start", default=None)
    parser.add_argument("--end", default=None)
    args = parser.parse_args(argv)

    payload = _load_json(BOARD_CACHE)
    calendar = _calendar(payload)
    if args.max_days:
        calendar = calendar[-args.max_days:]

    abs8 = abs8_diagnostic(payload, calendar)
    _print_abs8(abs8)

    stock_payload = _load_json(STOCK_CACHE)
    stock_symbols = stock_payload.get("symbols") or {}
    meta = stock_payload.get("meta") or {}
    em = load_em_boards()
    aliases = load_aliases()
    mapping = mapping_coverage(
        payload,
        stock_symbols,
        em,
        aliases,
        meta.get("start"),
        meta.get("end"),
    )
    _print_mapping(mapping)

    result = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "board_cache": str(BOARD_CACHE),
            "stock_cache": str(STOCK_CACHE),
            "concept_csv": str(CONCEPT_CSV),
            "industry_csv": str(INDUSTRY_CSV),
            "stock_meta": {
                "start": meta.get("start"),
                "end": meta.get("end"),
                "built_at": meta.get("built_at"),
            },
            "args": vars(args),
        },
        "abs8_diagnostic": abs8,
        "mapping": mapping,
    }

    if not args.skip_l2:
        stock_data, stock_meta = load_stock_data()
        start = args.start or stock_meta.get("start")
        end = args.end or stock_meta.get("end")
        l2 = l2_dispersion(payload, mapping, stock_data, start, end, args.scope)
        _print_l2(l2)
        result["l2_dispersion"] = l2

    out = Path(args.json)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"\njson -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
