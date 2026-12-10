#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Offline backfill of ``node4_board_ledger`` from a raw-news SQLite copy.

Why
---
The ECS production box keeps a ``node4_raw_news`` history that local dev
machines do not have. To give the local Node 4 ledger 30 days of forward
memory we pull that table into a *staging* SQLite file and replay it, one
business day at a time, through the same v2.0 pipeline pieces production uses:
dedupe + HK routine-disclosure filter -> four-bucket extraction -> negative
gate -> ledger UPSERT.

Constraints (plan §4, Step 2)
-----------------------------
* ``--source-db`` is opened **read-only** (``sqlite3`` URI ``mode=ro``); the
  production ``data/stock_analysis.db`` is never touched as a source.
* No feeds, no catalyst-calendar build, no attention/archive writes, no
  ``run_v2`` call. Only ``node4_board_ledger`` is written (plus the sidecar
  metadata file).
* The true historical ``biz_date`` is preserved as the ledger ``as_of`` day;
  this ledger intentionally has look-ahead for forward-ambush memory and must
  not be used for bias-free historical backtests.
* A sidecar ``data/_staging/backfill_meta_<asof>.json`` records
  ``origin="ecs_raw_backfill"``, per-day input/extracted/suppressed/HK-filtered
  counts and skip/error notes. The DB schema is not altered.
* ``--dry-run`` performs read-only grouping/filtering and writes nothing:
  no LLM call, no ledger mount, no sidecar.
* LLM-backed (non-dry-run) execution is **refused by default** unless
  ``--allow-llm`` (``allow_llm=True``) or ``GOT_AUDIT_ALLOW_LLM=1`` is set.
  This honours the project rule that agent/temp scripts must not spend
  ``.env`` LLM keys without explicit authorization. ``--dry-run`` needs no
  authorization and never builds or calls the adapter.

Idempotence
-----------
Ledger persistence is UPSERT keyed by ``(item_id, board_code, event_kind)``.
Re-running the same days therefore does not create duplicate rows;
``mention_count`` is incremented only when ``last_seen_date`` advances (see
``ledger._apply_update``). Days are processed oldest-first, so reruns converge
on the same snapshot.

The LLM call is injectable via ``run_backfill(..., llm_call=...)``. The default
lazily builds the repo ``LLMToolAdapter``; tests must always inject a fake.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.news_retrieval import normalize_title
from src.got.node4.buckets import extract_buckets, merge_bucket_events
from src.got.node4.ledger import mount_events
from src.got.node4.negative import (
    classify_negative_alerts,
    load_board_metrics,
    load_stock_identity,
)
from src.got.node4.vocabulary import load_board_vocabulary

logger = logging.getLogger("backfill_node4_ledger")

LLMCall = Callable[[str, str, int], str]

ORIGIN = "ecs_raw_backfill"
DEFAULT_META_DIR = ROOT / "data" / "_staging"
DEFAULT_SUPPLY_DIR = "data/defensive_supply"
DEFAULT_DAYS = 30
DEFAULT_BUCKET_CAP = 60
DEFAULT_BUCKET_MAX_TOKENS = 1600

#: Local fallback mirrors ``negative.is_hk_routine_disclosure`` (parallel change
#: may not be present). Same conservative rule: HK-channel URL + routine
#: disposal wording.
_HK_STOCK_URL_MARKER = "/stock/hkstock/"
_HK_ROUTINE_TITLE_RE = re.compile(r"减持.{0,20}(?:万股|亿股)|每股作价")

_IMPORT_WARNINGS: list[str] = []

try:  # pragma: no cover - exercised only when the parallel change is absent
    from src.got.node4.negative import is_hk_routine_disclosure as _is_hk_routine_disclosure
except ImportError:  # noqa: BLE001 - fallback keeps the backfill runnable
    _is_hk_routine_disclosure = None
    _IMPORT_WARNINGS.append(
        "src.got.node4.negative.is_hk_routine_disclosure 缺失，"
        "回退到本地同规则实现"
    )


def _fallback_is_hk_routine_disclosure(title: Any, url: Any) -> bool:
    """Conservative HK routine-disclosure detector (same rule as negative.py)."""
    if _HK_STOCK_URL_MARKER not in str(url or ""):
        return False
    return bool(_HK_ROUTINE_TITLE_RE.search(str(title or "")))


def is_hk_routine_disclosure(title: Any, url: Any) -> bool:
    """Dispatch to the pipeline rule when available, local fallback otherwise."""
    if _is_hk_routine_disclosure is None:
        return _fallback_is_hk_routine_disclosure(title, url)
    return bool(_is_hk_routine_disclosure(title, url))


# =============================================================================
# 日期 / 行读取
# =============================================================================

def _date_prefix(value: Any) -> Optional[date]:
    """Parse ``YYYY-MM-DD`` from a date/datetime/ISO-ish value."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    token = text[:10]
    try:
        return date.fromisoformat(token)
    except ValueError:
        return None


def derive_biz_date(row: Mapping[str, Any]) -> Optional[date]:
    """``published_at[:10]`` -> ``first_seen_date`` -> ``fetched_date``."""
    for field in ("published_at", "first_seen_date", "fetched_date"):
        parsed = _date_prefix(row.get(field))
        if parsed is not None:
            return parsed
    return None


def _readonly_uri(path: Path) -> str:
    resolved = path.resolve()
    return f"file:{quote(resolved.as_posix(), safe='/:')}?mode=ro"


def read_source_rows(source_db: str | Path) -> list[dict[str, Any]]:
    """Read ``node4_raw_news`` from a staging SQLite file (read-only)."""
    path = Path(source_db)
    if not path.exists():
        raise FileNotFoundError(f"source db 不存在: {path}")
    connection = sqlite3.connect(_readonly_uri(path), uri=True)
    connection.row_factory = sqlite3.Row
    try:
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if "node4_raw_news" not in tables:
            raise ValueError(f"source db 缺少 node4_raw_news 表: {path}")
        cursor = connection.execute(
            """
            SELECT id, title_original, source, url, published_at,
                   fetched_date, first_seen_date, last_seen_date
            FROM node4_raw_news
            ORDER BY id ASC
            """
        )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        connection.close()


# =============================================================================
# 分组 / 过滤
# =============================================================================

@dataclass
class _DayInput:
    biz_date: date
    raw_rows: list[dict[str, Any]]
    hk_filtered: int
    duplicates_removed: int
    kept: list[dict[str, Any]]
    selected: list[dict[str, Any]]


def _as_news_item(row: Mapping[str, Any]) -> dict[str, Any]:
    """Map a DB row to the shape ``extract_buckets`` expects."""
    return {
        "id": row.get("id"),
        "title": str(row.get("title_original") or "").strip(),
        "source": str(row.get("source") or "").strip(),
        "url": str(row.get("url") or "").strip(),
        "published_at": str(row.get("published_at") or "").strip(),
    }


def group_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    as_of: date,
    days: int,
    limit_per_day: Optional[int] = None,
) -> tuple[list[_DayInput], dict[str, int]]:
    """Filter to the last ``days`` natural days and group by true biz_date.

    Returns ``(days_payload, counters)`` where ``days_payload`` is ascending by
    date and ``counters`` tracks rows excluded before grouping.
    """
    window_start = as_of - timedelta(days=max(1, int(days)) - 1)
    buckets: dict[date, list[dict[str, Any]]] = {}
    counters = {
        "source_rows": 0,
        "excluded_out_of_window": 0,
        "excluded_unparseable_date": 0,
        "excluded_blank_title": 0,
    }

    for row in rows or ():
        counters["source_rows"] += 1
        title = str(row.get("title_original") or "").strip()
        if not title:
            counters["excluded_blank_title"] += 1
            continue
        biz_date = derive_biz_date(row)
        if biz_date is None:
            counters["excluded_unparseable_date"] += 1
            continue
        if biz_date > as_of or biz_date < window_start:
            counters["excluded_out_of_window"] += 1
            continue
        buckets.setdefault(biz_date, []).append(dict(row))

    days_payload: list[_DayInput] = []
    for biz_date in sorted(buckets):
        raw_rows = buckets[biz_date]
        seen: set[tuple[str, str]] = set()
        kept: list[dict[str, Any]] = []
        hk_filtered = 0
        duplicates_removed = 0
        for row in raw_rows:
            title = str(row.get("title_original") or "").strip()
            url = str(row.get("url") or "").strip()
            if is_hk_routine_disclosure(title, url):
                hk_filtered += 1
                continue
            key = (normalize_title(title), str(row.get("source") or "").strip())
            if key in seen:
                duplicates_removed += 1
                continue
            seen.add(key)
            kept.append(_as_news_item(row))
        selected = kept
        if limit_per_day is not None and int(limit_per_day) > 0:
            selected = kept[: int(limit_per_day)]
        days_payload.append(
            _DayInput(
                biz_date=biz_date,
                raw_rows=raw_rows,
                hk_filtered=hk_filtered,
                duplicates_removed=duplicates_removed,
                kept=kept,
                selected=selected,
            )
        )
    return days_payload, counters


# =============================================================================
# LLM
# =============================================================================

_TRUTHY = {"1", "true", "yes", "on"}


def _llm_authorized(allow_llm: bool) -> bool:
    """Explicit flag or ``GOT_AUDIT_ALLOW_LLM=1`` authorizes LLM spending."""
    if allow_llm:
        return True
    return os.environ.get("GOT_AUDIT_ALLOW_LLM", "").strip().lower() in _TRUTHY


def build_default_llm_call() -> LLMCall:
    """Lazily build the repo adapter; never executed in dry-run or tests."""
    from src.agent.llm_adapter import LLMToolAdapter

    adapter = LLMToolAdapter()

    def _call(prompt: str, task_id: str, max_tokens: int) -> str:
        response = adapter.call_text(
            [{"role": "user", "content": prompt}],
            temperature=0.2,
            max_tokens=max_tokens,
            timeout=90.0,
        )
        content = str(getattr(response, "content", "") or "")
        if str(getattr(response, "provider", "") or "") == "error":
            raise RuntimeError(content or "LLM provider error")
        return content

    return _call


# =============================================================================
# 单日回填
# =============================================================================

def _merge_stats(target: dict[str, int], stats: Optional[Mapping[str, Any]]) -> None:
    for key in ("rows", "inserted", "updated", "pruned", "unmapped"):
        target[key] = target.get(key, 0) + int((stats or {}).get(key, 0) or 0)


def _direction(value: Any) -> str:
    return str(value or "").strip().lower()


def _vocab_note(vocab: Any) -> str:
    status = getattr(vocab, "status", None)
    if isinstance(status, Mapping):
        text = str(status.get("status") or "")
    else:
        text = str(status or "") if not callable(status) else ""
    return "" if text in ("", "ok") else f"vocabulary status={text}"


def _process_day(
    day_input: _DayInput,
    *,
    llm_call: LLMCall,
    db: Any,
    supply_dir: str | Path,
    bucket_cap: int,
    bucket_max_tokens: int,
) -> dict[str, Any]:
    """Run extraction + negative gate for one business day."""
    biz_date = day_input.biz_date
    payload: dict[str, Any] = {
        "biz_date": biz_date.isoformat(),
        "input_rows": len(day_input.raw_rows),
        "hk_filtered": day_input.hk_filtered,
        "hk_filtered_post": 0,
        "duplicates_removed": day_input.duplicates_removed,
        "kept": len(day_input.kept),
        "selected": len(day_input.selected),
        "extracted": 0,
        "suppressed": 0,
        "ledger": {"rows": 0, "inserted": 0, "updated": 0, "pruned": 0, "unmapped": 0},
        "status": "ok",
        "note": "",
    }

    if not day_input.selected:
        payload["status"] = "empty"
        payload["note"] = "dedupe/HK filter left no rows"
        return payload

    vocab = load_board_vocabulary(biz_date)
    note = _vocab_note(vocab)

    results = extract_buckets(
        day_input.selected,
        vocab,
        llm_call,
        cap=bucket_cap,
        max_tokens=bucket_max_tokens,
        as_of=biz_date,
    )
    _board_events, _macro_events, normalized = merge_bucket_events(list(results or []))
    normalized = list(normalized or [])
    # 抽后港股过滤：LLM 可能从非港股候选行/重复行复述港股例行披露；
    # 必须在 mount_events 之前丢弃，否则会以 bucket_event 落账。
    before_hk = len(normalized)
    normalized = [
        event
        for event in normalized
        if not is_hk_routine_disclosure(
            event.get("title"), event.get("url") or event.get("source_url")
        )
    ]
    payload["hk_filtered_post"] = before_hk - len(normalized)
    payload["extracted"] = len(normalized)

    if normalized:
        _merge_stats(payload["ledger"], mount_events(normalized, vocab, biz_date, db=db))

    negative_candidates = [
        event for event in normalized if _direction(event.get("direction")) == "negative"
    ]
    negative_candidates = [
        event
        for event in negative_candidates
        if not is_hk_routine_disclosure(
            event.get("title"), event.get("url") or event.get("source_url")
        )
    ]
    if negative_candidates:
        board_metrics = load_board_metrics(biz_date, vocab, supply_dir=supply_dir)
        stock_name_index, stock_boards = load_stock_identity(
            biz_date, supply_dir=supply_dir
        )
        _alerts, suppressed, counts = classify_negative_alerts(
            negative_candidates,
            None,
            vocab,
            board_metrics,
            as_of=biz_date,
            watchlist=(),
            stock_name_index=stock_name_index,
            stock_boards=stock_boards,
        )
        suppressed = list(suppressed or [])
        payload["suppressed"] = len(suppressed)
        by_kind: dict[str, list[dict[str, Any]]] = {}
        for row in suppressed:
            kind = str(row.get("event_kind") or "raw_news")
            by_kind.setdefault(kind, []).append(row)
        for kind, rows in by_kind.items():
            _merge_stats(
                payload["ledger"],
                mount_events(rows, vocab, biz_date, event_kind=kind, db=db),
            )
        alert_counts = {str(k): int(v or 0) for k, v in (counts or {}).items()}
        payload["negative_scopes"] = alert_counts

    if note:
        payload["note"] = note
    return payload


# =============================================================================
# 主流程
# =============================================================================

def _sidecar_path(meta_dir: str | Path | None, as_of: date) -> Path:
    base = Path(meta_dir) if meta_dir is not None else DEFAULT_META_DIR
    return base / f"backfill_meta_{as_of.isoformat()}.json"


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def run_backfill(
    *,
    source_db: str | Path,
    days: int = DEFAULT_DAYS,
    as_of: date | str | None = None,
    dry_run: bool = False,
    limit_per_day: Optional[int] = None,
    llm_call: Optional[LLMCall] = None,
    allow_llm: bool = False,
    db: Any = None,
    meta_dir: str | Path | None = None,
    supply_dir: str | Path = DEFAULT_SUPPLY_DIR,
    bucket_cap: int = DEFAULT_BUCKET_CAP,
    bucket_max_tokens: int = DEFAULT_BUCKET_MAX_TOKENS,
) -> dict[str, Any]:
    """Backfill the local ledger from a staging raw-news DB.

    ``db`` is forwarded to ``ledger.mount_events`` (inject a tmp
    ``DatabaseManager`` in tests). ``llm_call`` is required in practice but is
    only built lazily when not dry-running and not injected.

    Non-dry-run execution refuses to start unless ``allow_llm=True`` or
    ``GOT_AUDIT_ALLOW_LLM=1``; this keeps agent/temp scripts from silently
    spending ``.env`` LLM keys (project ``docs/AGENTS.md`` rule).
    """
    if not dry_run and not _llm_authorized(allow_llm):
        raise PermissionError(
            "LLM-backed backfill refused: pass --allow-llm or set "
            "GOT_AUDIT_ALLOW_LLM=1 (agent/temp scripts must not use .env keys "
            "without explicit authorization). Use --dry-run for a read-only pass."
        )

    if isinstance(as_of, str):
        as_of_date = date.fromisoformat(as_of[:10])
    elif isinstance(as_of, datetime):
        as_of_date = as_of.date()
    elif isinstance(as_of, date):
        as_of_date = as_of
    else:
        as_of_date = date.today()

    rows = read_source_rows(source_db)
    day_inputs, counters = group_rows(
        rows,
        as_of=as_of_date,
        days=days,
        limit_per_day=limit_per_day,
    )

    warnings: list[str] = list(_IMPORT_WARNINGS)
    days_payload: list[dict[str, Any]] = []
    call = llm_call

    for day_input in day_inputs:
        if dry_run:
            days_payload.append(
                {
                    "biz_date": day_input.biz_date.isoformat(),
                    "input_rows": len(day_input.raw_rows),
                    "hk_filtered": day_input.hk_filtered,
                    "hk_filtered_post": 0,
                    "duplicates_removed": day_input.duplicates_removed,
                    "kept": len(day_input.kept),
                    "selected": len(day_input.selected),
                    "extracted": 0,
                    "suppressed": 0,
                    "ledger": {},
                    "status": "dry_run",
                    "note": "dry-run: no extraction/LLM/ledger writes",
                }
            )
            continue

        if call is None:
            call = build_default_llm_call()
        try:
            days_payload.append(
                _process_day(
                    day_input,
                    llm_call=call,
                    db=db,
                    supply_dir=supply_dir,
                    bucket_cap=bucket_cap,
                    bucket_max_tokens=bucket_max_tokens,
                )
            )
        except Exception as exc:  # noqa: BLE001 - one bad day must not kill the rest
            logger.warning(
                "[backfill] %s 处理失败（继续下一日）: %s", day_input.biz_date, exc
            )
            days_payload.append(
                {
                    "biz_date": day_input.biz_date.isoformat(),
                    "input_rows": len(day_input.raw_rows),
                    "hk_filtered": day_input.hk_filtered,
                    "hk_filtered_post": 0,
                    "duplicates_removed": day_input.duplicates_removed,
                    "kept": len(day_input.kept),
                    "selected": len(day_input.selected),
                    "extracted": 0,
                    "suppressed": 0,
                    "ledger": {},
                    "status": "error",
                    "note": f"{type(exc).__name__}: {exc}",
                }
            )

    summary = {
        "origin": ORIGIN,
        "source_db": str(Path(source_db)),
        "as_of": as_of_date.isoformat(),
        "days": int(days),
        "dry_run": bool(dry_run),
        "limit_per_day": limit_per_day,
        "biz_days": len(days_payload),
        "counters": counters,
        "totals": {
            "kept": sum(int(day.get("kept", 0) or 0) for day in days_payload),
            "selected": sum(int(day.get("selected", 0) or 0) for day in days_payload),
            "extracted": sum(int(day.get("extracted", 0) or 0) for day in days_payload),
            "suppressed": sum(int(day.get("suppressed", 0) or 0) for day in days_payload),
            "hk_filtered": sum(int(day.get("hk_filtered", 0) or 0) for day in days_payload),
            "hk_filtered_post": sum(
                int(day.get("hk_filtered_post", 0) or 0) for day in days_payload
            ),
            "duplicates_removed": sum(
                int(day.get("duplicates_removed", 0) or 0) for day in days_payload
            ),
        },
        "days_detail": days_payload,
        "warnings": warnings,
    }

    if dry_run:
        summary["meta_path"] = None
        return summary

    meta_path = _sidecar_path(meta_dir, as_of_date)
    meta_payload = {
        "origin": ORIGIN,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_db": str(Path(source_db)),
        "as_of": as_of_date.isoformat(),
        "window_days": int(days),
        "limit_per_day": limit_per_day,
        "counters": counters,
        "totals": summary["totals"],
        "biz_days": len(days_payload),
        "days": days_payload,
        "warnings": warnings,
        "notes": [
            "ledger UPSERT keyed by (item_id, board_code, event_kind); "
            "rerunning the same days does not duplicate rows",
            "true historical biz_date preserved; do not use for bias-free backtests",
        ],
    }
    _write_json(meta_path, meta_payload)
    summary["meta_path"] = str(meta_path)
    logger.info(
        "[backfill] 完成：%d 天，kept=%d，extracted=%d，suppressed=%d，sidecar=%s",
        summary["biz_days"],
        summary["totals"]["kept"],
        summary["totals"]["extracted"],
        summary["totals"]["suppressed"],
        meta_path,
    )
    return summary


# =============================================================================
# CLI
# =============================================================================

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only ECS raw-news staging DB -> local node4_board_ledger "
            "offline backfill (no feeds/calendar/archive; sidecar origin marker)."
        )
    )
    parser.add_argument(
        "--source-db",
        required=True,
        help="SQLite file containing the node4_raw_news table (opened mode=ro)",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=DEFAULT_DAYS,
        help=f"last N natural days ending at --as-of (default {DEFAULT_DAYS})",
    )
    parser.add_argument(
        "--as-of",
        default=None,
        help="business anchor date YYYY-MM-DD (default: today)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="group/filter only; no LLM, no ledger mount, no sidecar write",
    )
    parser.add_argument(
        "--limit-per-day",
        type=int,
        default=None,
        help="cap selected rows per business day after HK/dedupe filtering",
    )
    parser.add_argument(
        "--allow-llm",
        action="store_true",
        help=(
            "explicitly authorize LLM spending for extraction "
            "(or set GOT_AUDIT_ALLOW_LLM=1); ignored by --dry-run"
        ),
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error("--days 必须 >= 1")
    if args.limit_per_day is not None and args.limit_per_day < 1:
        parser.error("--limit-per-day 必须 >= 1")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        summary = run_backfill(
            source_db=args.source_db,
            days=args.days,
            as_of=args.as_of,
            dry_run=args.dry_run,
            limit_per_day=args.limit_per_day,
            allow_llm=args.allow_llm,
        )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        logger.error("[backfill] 失败: %s", exc)
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
