#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""主驱动板块归因离线回放（本地 PIT + 板块 OHLCV 缓存；不读 .env、不联网、不调 LLM）。

默认 dry-run：逐 PIT 日期回放个股所属 TDX 板块的双窗口（20d/60d）分位归因，
输出每行归因结果与覆盖率/旧 sector 别名命中率；``--apply`` 仅把最新 PIT 日期的
归因结果写入 ``holding_thesis_snapshots.primary_board_code IS NULL`` 的 open 行
（保留人工非空值，不覆盖）。
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any, Dict, Iterable, List, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.node7.primary_board import (  # noqa: E402
    MAX_METRICS_STALE_DAYS,
    board_returns_from_ohlcv,
    dual_window_attribution,
)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_date(text: str) -> str:
    value = str(text).strip()
    if not _DATE_RE.match(value):
        raise argparse.ArgumentTypeError(f"日期格式应为 YYYY-MM-DD: {text!r}")
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"非法日期: {text!r}") from exc
    return value


def _iso_date(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return None
    if "T" in text:
        text = text.split("T", 1)[0]
    elif " " in text and len(text) > 10:
        text = text.split(" ", 1)[0]
    return text


def _resolve(path_text: str, root: Path) -> Path:
    path = Path(path_text)
    return path if path.is_absolute() else root / path


def _list_pit_dates(pit_root: Path) -> List[str]:
    if not pit_root.is_dir():
        return []
    dates: List[str] = []
    for child in pit_root.iterdir():
        if not child.is_dir() or not _DATE_RE.match(child.name):
            continue
        if (child / "tdx_board_constituents.json").is_file():
            dates.append(child.name)
    return sorted(dates)


def _load_boards(path: Path) -> Dict[str, Dict[str, Any]]:
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    boards = payload.get("boards") if isinstance(payload, dict) else None
    return boards if isinstance(boards, dict) else {}


def _build_board_context(boards: Dict[str, Dict[str, Any]]):
    board_names: Dict[str, str] = {}
    name_to_code: Dict[str, str] = {}
    stock_to_boards: Dict[str, List[str]] = {}
    for code in sorted(boards):
        entry = boards.get(code)
        if not isinstance(entry, dict):
            continue
        board_code = str(code).strip()
        if not board_code:
            continue
        name = entry.get("name") or entry.get("cache_name") or board_code
        board_name = str(name).strip()
        board_names[board_code] = board_name
        for key in ("name", "cache_name"):
            raw_name = entry.get(key)
            if isinstance(raw_name, str) and raw_name.strip():
                name_to_code.setdefault(raw_name.strip(), board_code)
        stocks = entry.get("codes") or []
        if isinstance(stocks, (list, tuple, set)):
            for stock in stocks:
                stock_code = str(stock).strip()
                if not stock_code:
                    continue
                bucket = stock_to_boards.setdefault(stock_code, [])
                if not bucket or bucket[-1] != board_code:
                    bucket.append(board_code)
    for stock_code in stock_to_boards:
        stock_to_boards[stock_code].sort()
    return board_names, name_to_code, stock_to_boards


def _load_board_cache(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    return payload if isinstance(payload, dict) else {}


def _cache_latest_date(cache: Dict[str, Any]) -> Optional[str]:
    latest: Optional[str] = None
    for profile in cache.values():
        if not isinstance(profile, dict):
            continue
        dates = profile.get("dates")
        if not isinstance(dates, (list, tuple)):
            continue
        for raw in dates:
            iso = _iso_date(raw)
            if iso and (latest is None or iso > latest):
                latest = iso
    return latest


def _open_theses(db_path: Path) -> tuple[Dict[str, Dict[str, Any]], Optional[str]]:
    """读取 open HoldingThesisRecord（按 symbol 取最新 id）。"""
    if not db_path.is_file():
        return {}, f"SQLite 不存在: {db_path}"
    try:
        conn = sqlite3.connect(str(db_path))
    except sqlite3.Error as exc:
        return {}, f"SQLite 打开失败: {exc}"
    try:
        table_exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name='holding_thesis_snapshots'"
        ).fetchone()
        if not table_exists:
            return {}, "holding_thesis_snapshots 表不存在"
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(holding_thesis_snapshots)").fetchall()
        }
        select_cols = ["id", "symbol", "sector_name"]
        if "primary_board_code" in columns:
            select_cols.append("primary_board_code")
        if "secondary_driver_codes" in columns:
            select_cols.append("secondary_driver_codes")
        col_sql = ", ".join(select_cols)
        rows = conn.execute(
            f"SELECT {col_sql} FROM holding_thesis_snapshots "
            "WHERE is_open = 1 ORDER BY id ASC"
        ).fetchall()
        names = select_cols
        theses: Dict[str, Dict[str, Any]] = {}
        for raw_row in rows:
            row = dict(zip(names, raw_row))
            symbol = str(row.get("symbol") or "").strip()
            if not symbol:
                continue
            theses[symbol] = {
                "id": row.get("id"),
                "symbol": symbol,
                "sector_name": row.get("sector_name"),
                "primary_board_code": row.get("primary_board_code"),
                "secondary_driver_codes": row.get("secondary_driver_codes"),
            }
        warning = None
        if "primary_board_code" not in columns:
            warning = (
                "holding_thesis_snapshots 缺少 primary_board_code 列"
                "（尚未执行迁移，仅使用 legacy sector_name）"
            )
        return theses, warning
    except sqlite3.Error as exc:
        return {}, f"SQLite 读取失败: {exc}"
    finally:
        conn.close()


def _parse_symbols(text: Optional[str]) -> List[str]:
    if not text:
        return []
    out: List[str] = []
    seen: set[str] = set()
    for part in text.split(","):
        symbol = part.strip()
        if symbol and symbol not in seen:
            seen.add(symbol)
            out.append(symbol)
    return out


def _apply_primary_board(
    db_path: Path,
    date_rows: Sequence[Dict[str, Any]],
    open_theses: Dict[str, Dict[str, Any]],
) -> tuple[int, Optional[str]]:
    if not db_path.is_file():
        return 0, f"SQLite 不存在: {db_path}"
    try:
        conn = sqlite3.connect(str(db_path))
    except sqlite3.Error as exc:
        return 0, f"SQLite 打开失败: {exc}"
    applied = 0
    try:
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(holding_thesis_snapshots)").fetchall()
        }
        required = {"primary_board_code", "secondary_driver_codes", "is_open"}
        missing = sorted(required - columns)
        if missing:
            return 0, (
                "holding_thesis_snapshots 缺少列: "
                + ", ".join(missing)
                + "（请先运行应用迁移）"
            )
        for row in date_rows:
            symbol = row["symbol"]
            primary = row.get("primary_board_code")
            if not primary or symbol not in open_theses:
                continue
            thesis = open_theses[symbol]
            secondary = list(row.get("secondary_driver_codes") or ())
            cursor = conn.execute(
                "UPDATE holding_thesis_snapshots "
                "SET primary_board_code = ?, secondary_driver_codes = ? "
                "WHERE id = ? AND is_open = 1 AND primary_board_code IS NULL",
                (
                    primary,
                    json.dumps(secondary, ensure_ascii=False),
                    thesis.get("id"),
                ),
            )
            applied += int(cursor.rowcount or 0)
        conn.commit()
        return applied, None
    except sqlite3.Error as exc:
        conn.rollback()
        return 0, f"SQLite 写入失败: {exc}"
    finally:
        conn.close()


def _render_markdown(payload: Dict[str, Any]) -> str:
    summary = payload["summary"]
    lines: List[str] = ["# Primary Board Attribution Replay", ""]
    lines.append(f"- as_of: {summary['as_of']}")
    lines.append(f"- pit_dates: {summary['n_pit_dates']} ({', '.join(summary['pit_dates'])})")
    lines.append(f"- symbols: {summary['n_symbols']} ({', '.join(summary['symbols'])})")
    lines.append(f"- rows: {summary['rows']}")
    lines.append(f"- coverage_rate(primary known): {summary['coverage_rate']:.4f}")
    lines.append(
        f"- legacy_alias_hit_rate: {summary['legacy_alias_hit_rate']:.4f}"
    )
    lines.append(f"- board_cache_latest_date: {summary['board_cache_latest_date']}")
    lines.append(f"- stale_pit_dates: {', '.join(summary['stale_pit_dates']) or 'none'}")
    if summary.get("cache_stale_note"):
        lines.append(f"- NOTE: {summary['cache_stale_note']}")
    if summary.get("thesis_db_note"):
        lines.append(f"- thesis_db_note: {summary['thesis_db_note']}")
    apply_info = summary["apply"]
    lines.append(
        f"- apply: {'applied' if not apply_info['dry_run'] else 'dry-run'} "
        f"(updated={apply_info['updated']})"
    )
    if apply_info.get("note"):
        lines.append(f"- apply_note: {apply_info['note']}")
    lines.append("")
    headers = [
        "date",
        "symbol",
        "n_boards",
        "primary_board_code",
        "primary_board_name",
        "method",
        "attribution_basis",
        "stale_metrics",
        "staleness_days",
        "preview_primary_board_code",
        "unknown_primary",
        "drift_detected",
        "matched_legacy_sector",
        "coverage",
    ]
    lines.append("| " + " | ".join(headers) + " |")
    lines.append("|" + "|".join("---" for _ in headers) + "|")
    for row in payload["rows"]:
        lines.append(
            "| "
            + " | ".join(
                str(row.get(key) if row.get(key) is not None else "-")
                for key in headers
            )
            + " |"
        )
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--as-of",
        type=_parse_date,
        default=None,
        help="回放截止日期 YYYY-MM-DD（默认最新 PIT 目录，回退 2026-12-17）",
    )
    parser.add_argument("--pit-root", default="data/pit/tdx")
    parser.add_argument(
        "--board-cache", default="data/_replay/board_ohlcv_cache.json"
    )
    parser.add_argument(
        "--symbols",
        default=None,
        help="逗号分隔股票代码（默认 open thesis symbols，空则 002009）",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="把最新 PIT 日期的归因写入 primary_board_code IS NULL 的 open 行",
    )
    parser.add_argument(
        "--db",
        default="data/stock_analysis.db",
        help="SQLite 路径（默认 data/stock_analysis.db）",
    )
    parser.add_argument(
        "--format",
        choices=("md", "json"),
        default="md",
        help="输出格式（默认 md）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="等价于 --format json",
    )
    args = parser.parse_args(argv)

    pit_root = _resolve(args.pit_root, ROOT)
    cache_path = _resolve(args.board_cache, ROOT)
    db_path = _resolve(args.db, ROOT)

    pit_dates = _list_pit_dates(pit_root)
    if args.as_of:
        as_of = args.as_of
    elif pit_dates:
        as_of = max(pit_dates)
    else:
        as_of = "2026-12-17"
    selected_pit_dates = [value for value in pit_dates if value <= as_of]

    open_theses, thesis_db_note = _open_theses(db_path)
    symbols = _parse_symbols(args.symbols)
    if not symbols:
        symbols = sorted(open_theses)
        if not symbols:
            symbols = ["002009"]

    cache = _load_board_cache(cache_path)
    cache_latest = _cache_latest_date(cache)
    stale_dates: List[str] = []

    rows: List[Dict[str, Any]] = []
    latest_date_rows: List[Dict[str, Any]] = []
    for pit_date in selected_pit_dates:
        board_path = pit_root / pit_date / "tdx_board_constituents.json"
        if not board_path.is_file():
            continue
        boards = _load_boards(board_path)
        board_names, name_to_code, stock_to_boards = _build_board_context(boards)
        metrics_as_of = pit_date
        if cache_latest and cache_latest < pit_date:
            metrics_as_of = cache_latest
            stale_dates.append(pit_date)
        metrics = (
            board_returns_from_ohlcv(cache, metrics_as_of) if cache else {}
        )
        current_date_rows: List[Dict[str, Any]] = []
        for symbol in symbols:
            board_codes = stock_to_boards.get(symbol, [])
            thesis = open_theses.get(symbol)
            current_primary = (
                thesis.get("primary_board_code") if thesis else None
            )
            sector_name = thesis.get("sector_name") if thesis else None
            attributed = dual_window_attribution(
                board_codes,
                metrics,
                current_primary=current_primary,
                existing_sector_name=sector_name,
                name_to_code=name_to_code,
                as_of=pit_date,
                metrics_as_of=metrics_as_of,
            )
            primary_code = attributed.get("primary_board_code")
            legacy_code = attributed.get("legacy_board_code")
            row = {
                "date": pit_date,
                "symbol": symbol,
                "n_boards": len(board_codes),
                "primary_board_code": primary_code,
                "primary_board_name": (
                    board_names.get(primary_code) if primary_code else None
                ),
                "secondary_driver_codes": list(
                    attributed.get("secondary_driver_codes") or ()
                ),
                "method": attributed.get("method"),
                "attribution_basis": attributed.get("attribution_basis"),
                "stale_metrics": bool(attributed.get("stale_metrics")),
                "staleness_days": attributed.get("staleness_days"),
                "preview_primary_board_code": attributed.get(
                    "preview_primary_board_code"
                ),
                "unknown_primary": bool(attributed.get("unknown_primary")),
                "drift_detected": bool(attributed.get("drift_detected")),
                "drift_from": attributed.get("drift_from"),
                "drift_to": attributed.get("drift_to"),
                "matched_legacy_sector": legacy_code,
                "matched_legacy_sector_name": (
                    board_names.get(legacy_code) if legacy_code else None
                ),
                "coverage": primary_code is not None,
                "scores": attributed.get("scores") or {},
                "window_basis": attributed.get("window_basis"),
                "metrics_as_of": metrics_as_of,
                "cache_stale": metrics_as_of < pit_date,
            }
            current_date_rows.append(row)
            rows.append(row)
        latest_date_rows = current_date_rows

    total_rows = len(rows)
    coverage_rate = (
        sum(1 for row in rows if row.get("primary_board_code")) / total_rows
        if total_rows
        else 0.0
    )
    legacy_hits = sum(
        1 for row in rows if row.get("matched_legacy_sector")
    )
    legacy_hit_rate = legacy_hits / total_rows if total_rows else 0.0

    cache_stale_note = None
    if stale_dates:
        cache_stale_note = (
            f"board_ohlcv_cache ends {cache_latest}; PIT dates "
            f"{', '.join(stale_dates)} clamp metrics_as_of to {cache_latest}; "
            f"staleness >{MAX_METRICS_STALE_DAYS} calendar days downgrades "
            "automatic attribution to unknown_primary (method=stale_metrics); "
            "preview_primary_board_code is diagnostic only, no threshold tuning; "
            "--apply skips unknown rows"
        )

    apply_info: Dict[str, Any] = {"dry_run": not args.apply, "updated": 0}
    if args.apply:
        updated, apply_note = _apply_primary_board(
            db_path, latest_date_rows, open_theses
        )
        apply_info["updated"] = updated
        if apply_note:
            apply_info["note"] = apply_note
    else:
        apply_info["note"] = "dry-run: 未写入数据库（使用 --apply 启用）"

    summary = {
        "as_of": as_of,
        "pit_dates": selected_pit_dates,
        "n_pit_dates": len(selected_pit_dates),
        "symbols": symbols,
        "n_symbols": len(symbols),
        "rows": total_rows,
        "coverage_rate": coverage_rate,
        "legacy_alias_hit_rate": legacy_hit_rate,
        "board_cache_latest_date": cache_latest,
        "stale_pit_dates": stale_dates,
        "cache_stale_note": cache_stale_note,
        "thesis_db_note": thesis_db_note,
        "apply": apply_info,
    }
    payload = {"summary": summary, "rows": rows}

    if args.json or args.format == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(_render_markdown(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
