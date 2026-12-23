#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Node 4 v3.0 观察期离线盲评采样脚本。

口径（见 ``docs/got/plans/GOT_NODE4_V3_0_20261222.md`` Phase 3）：

- 连续 15 个交易日，每日取 ``fast_catalysts`` Top 5，固定分母 ``15 * 5 = 75``；
- 空日/缺档顺延到后续可用交易日补齐；全局按归一化标题去重；
- 若可用样本不足目标数，如实输出 ``shortfall``，绝不补假样本；
- 样本 CSV 仅保留 ``sample_id,date,title,summary`` 四列，隐藏分数/档位字段；
- 可选写入 ``ratings_template.csv``（``sample_id,rating(A/B/C),reviewer,note``）；
- 可选读取人工评分 CSV/JSON，计算 A/B/C 计数、有效总数与
  ``c_rate = count(C) / denominator``（分母固定为目标样本数，默认 75）。

本脚本纯离线、确定性：不访问网络、不读写数据库。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

TARGET_TRADING_DAYS = 15
TOP_K_PER_DAY = 5
SAMPLE_FILENAME = "samples.csv"
TEMPLATE_FILENAME = "ratings_template.csv"
SAMPLE_COLUMNS = ("sample_id", "date", "title", "summary")
TEMPLATE_COLUMNS = ("sample_id", "rating", "reviewer", "note")
VALID_GRADES = ("A", "B", "C")
TRACE_FILENAME = "node4_v3_trace.json"
NEWS_FILENAME = "news.json"

_PUNCT_RE = re.compile(r"[^\w\u4e00-\u9fff]")
_SPACE_RE = re.compile(r"\s+")


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def normalize_title(title: Any) -> str:
    """标题归一化（与 ``src.got.node4.normalization.normalize_title`` 同口径）。"""
    text = str(title or "").strip().lower()
    text = _PUNCT_RE.sub("", text)
    text = _SPACE_RE.sub("", text)
    return text[:200]


def parse_date_arg(value: Optional[str], label: str) -> Optional[date]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    normalized = text.replace("/", "-")
    try:
        if len(normalized) == 8 and normalized.isdigit():
            return datetime.strptime(normalized, "%Y%m%d").date()
        return date.fromisoformat(normalized[:10])
    except ValueError as exc:
        raise ValueError(f"invalid --{label} date: {value!r}") from exc


def is_trading_day(day: date) -> bool:
    """周末硬跳过；其余走 A 股交易日历，日历不可用/异常时按工作日放行。"""
    if day.weekday() >= 5:
        return False
    try:
        from src.core.trading_calendar import is_market_open

        return bool(is_market_open("cn", day))
    except Exception:  # noqa: BLE001 — 日历不可用 fail-open
        return True


def resolve_trading_days(
    start: Optional[date],
    end: Optional[date],
    *,
    target_days: int = TARGET_TRADING_DAYS,
) -> list[date]:
    """解析目标交易日窗口。

    - 未给 ``start``：取截至 ``end``（缺省今天）的最近 ``target_days`` 个交易日；
    - 给了 ``start``：从 ``start`` 起向后取最多 ``target_days`` 个交易日，
      若同时给了 ``end`` 则不超过 ``end``。
    """
    if start is not None and end is not None and end < start:
        raise ValueError("--end must be on or after --start")

    days: list[date] = []
    if start is None:
        cursor = end or date.today()
        scanned = 0
        while len(days) < target_days and scanned < 400:
            if is_trading_day(cursor):
                days.append(cursor)
            cursor -= timedelta(days=1)
            scanned += 1
        days.reverse()
        return days

    cursor = start
    scanned = 0
    while len(days) < target_days and scanned < 400:
        if end is not None and cursor > end:
            break
        if is_trading_day(cursor):
            days.append(cursor)
        cursor += timedelta(days=1)
        scanned += 1
    return days


# --------------------------------------------------------------------------- #
# 每日归档读取
# --------------------------------------------------------------------------- #
def _day_dir(got_daily_dir: Path, day: date) -> Path:
    compact = day.strftime("%Y%m%d")
    primary = got_daily_dir / compact
    if primary.exists():
        return primary
    dashed = got_daily_dir / day.isoformat()
    if dashed.exists():
        return dashed
    return primary


def _extract_fast_catalysts(data: Any, depth: int = 0) -> Optional[list[Any]]:
    """从 trace/news JSON 中定位 ``fast_catalysts`` 列表。"""
    if depth > 4 or not isinstance(data, dict):
        return None
    for key in ("fast_catalysts", "fast_catalysts_top5", "node4_fast_catalysts"):
        value = data.get(key)
        if isinstance(value, list):
            return value
    for container in (
        "node4_v3_trace",
        "node4_v3",
        "node4",
        "trace",
        "payload",
        "output",
        "outputs",
        "news",
        "news_context",
        "result",
        "results",
        "data",
        "context",
    ):
        nested = data.get(container)
        if isinstance(nested, dict):
            found = _extract_fast_catalysts(nested, depth + 1)
            if found is not None:
                return found
    return None


def _extract_metadata(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    meta: dict[str, Any] = {}
    for key in (
        "version",
        "as_of",
        "generated_at",
        "date",
        "run_id",
        "metadata",
        "meta",
        "node4_v3_meta",
        "feed_diagnostics",
        "counts",
        "metrics",
        "alert_counts",
        "bucket_stats",
    ):
        if key in data and data[key] is not None:
            meta[key] = data[key]
    return meta


def _read_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def load_daily_fast_catalysts(
    got_daily_dir: Path, day: date
) -> tuple[list[Any], dict[str, Any], Optional[str], list[str]]:
    """读取单日 Top 5 列表、元数据、来源文件名与解析错误。"""
    day_dir = _day_dir(got_daily_dir, day)
    errors: list[str] = []
    trace_fc: Optional[list[Any]] = None
    trace_meta: dict[str, Any] = {}
    news_fc: Optional[list[Any]] = None
    news_meta: dict[str, Any] = {}

    trace_path = day_dir / TRACE_FILENAME
    if trace_path.exists():
        trace_data = _read_json(trace_path)
        if trace_data is None:
            errors.append(f"{TRACE_FILENAME}:unreadable")
        else:
            trace_fc = _extract_fast_catalysts(trace_data)
            trace_meta = _extract_metadata(trace_data)
            if trace_fc is None:
                errors.append(f"{TRACE_FILENAME}:missing_fast_catalysts")

    news_path = day_dir / NEWS_FILENAME
    if news_path.exists():
        news_data = _read_json(news_path)
        if news_data is None:
            errors.append(f"{NEWS_FILENAME}:unreadable")
        else:
            news_fc = _extract_fast_catalysts(news_data)
            news_meta = _extract_metadata(news_data)
            if news_fc is None:
                errors.append(f"{NEWS_FILENAME}:missing_fast_catalysts")

    if trace_fc is not None and trace_fc:
        return trace_fc, trace_meta, TRACE_FILENAME, errors
    if news_fc is not None and news_fc:
        return news_fc, news_meta, NEWS_FILENAME, errors
    if trace_fc is not None:
        return trace_fc, trace_meta, TRACE_FILENAME, errors
    if news_fc is not None:
        return news_fc, news_meta, NEWS_FILENAME, errors
    return [], {}, None, errors


def _normalize_entry(item: Any) -> Optional[dict[str, str]]:
    if not isinstance(item, dict):
        return None
    title = str(item.get("title") or item.get("event_title") or item.get("headline") or "").strip()
    if not title:
        return None
    summary = ""
    for key in (
        "summary",
        "event_summary",
        "snippet",
        "description",
        "content",
    ):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            summary = value.strip()
            break
    return {"title": title, "summary": summary}


def make_sample_id(day: date, normalized_title: str) -> str:
    digest = hashlib.sha1(f"{day.isoformat()}|{normalized_title}".encode("utf-8")).hexdigest()[:12]
    return f"s_{digest}"


# --------------------------------------------------------------------------- #
# 采样
# --------------------------------------------------------------------------- #
def collect_samples(
    got_daily_dir: Path,
    target_days: list[date],
) -> tuple[list[dict[str, str]], list[dict[str, Any]], dict[str, Any]]:
    """按交易日顺序收集样本；空日顺延至后续可用交易日补齐。"""
    target_count = len(target_days) * TOP_K_PER_DAY
    summary_stats: dict[str, Any] = {
        "target_days": len(target_days),
        "target_samples": target_count,
        "sample_count": 0,
        "shortfall": target_count,
        "duplicate_titles_skipped": 0,
        "invalid_entries_skipped": 0,
        "scan_end": None,
    }
    if not target_days:
        return [], [], summary_stats

    target_set = set(target_days)
    samples: list[dict[str, str]] = []
    seen_titles: set[str] = set()
    daily_records: list[dict[str, Any]] = []
    metadata_by_date: dict[str, Any] = {}

    scan_limit = max(len(target_days) * 3, 45)
    cursor = target_days[0]
    scanned_trading_days = 0

    while len(samples) < target_count and scanned_trading_days < scan_limit:
        if not is_trading_day(cursor):
            cursor += timedelta(days=1)
            continue
        scanned_trading_days += 1
        day_iso = cursor.isoformat()
        raw_entries, meta, source, errors = load_daily_fast_catalysts(got_daily_dir, cursor)
        top_entries = raw_entries[:TOP_K_PER_DAY]
        used_this_day = 0

        for raw in top_entries:
            if len(samples) >= target_count:
                break
            entry = _normalize_entry(raw)
            if entry is None:
                summary_stats["invalid_entries_skipped"] += 1
                continue
            norm = normalize_title(entry["title"])
            if not norm or norm in seen_titles:
                summary_stats["duplicate_titles_skipped"] += 1
                continue
            seen_titles.add(norm)
            samples.append(
                {
                    "sample_id": make_sample_id(cursor, norm),
                    "date": day_iso,
                    "title": entry["title"],
                    "summary": entry["summary"],
                }
            )
            used_this_day += 1

        if source is not None or cursor in target_set:
            daily_records.append(
                {
                    "date": day_iso,
                    "source": source,
                    "available": len(raw_entries),
                    "top5_available": len(top_entries),
                    "used": used_this_day,
                    "errors": errors,
                }
            )
        if meta:
            metadata_by_date[day_iso] = meta
        summary_stats["scan_end"] = day_iso
        cursor += timedelta(days=1)

    summary_stats["sample_count"] = len(samples)
    summary_stats["shortfall"] = max(target_count - len(samples), 0)
    summary_stats["days_with_samples"] = len({row["date"] for row in samples})
    summary_stats["extension_days_used"] = sorted(
        {row["date"] for row in samples if date.fromisoformat(row["date"]) not in target_set}
    )
    return samples, daily_records, {"stats": summary_stats, "metadata": metadata_by_date}


# --------------------------------------------------------------------------- #
# 输出
# --------------------------------------------------------------------------- #
def write_samples_csv(path: Path, samples: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(SAMPLE_COLUMNS), lineterminator="\n")
        writer.writeheader()
        for sample in samples:
            writer.writerow({key: sample.get(key, "") for key in SAMPLE_COLUMNS})


def write_ratings_template(path: Path, samples: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(TEMPLATE_COLUMNS)
        for sample in samples:
            writer.writerow([sample["sample_id"], "", "", ""])


# --------------------------------------------------------------------------- #
# 评分汇总
# --------------------------------------------------------------------------- #
def _rating_records_from_json(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("ratings", "items", "rows", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
            if isinstance(value, dict):
                payload = value
                break
        records: list[dict[str, Any]] = []
        for sample_id, value in payload.items():
            if isinstance(value, dict):
                row = dict(value)
                row.setdefault("sample_id", sample_id)
                records.append(row)
            else:
                records.append({"sample_id": sample_id, "rating": value})
        return records
    raise ValueError("ratings JSON must be a list or object")


def load_ratings(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8-sig")
    suffix = path.suffix.lower()
    if suffix == ".json":
        return _rating_records_from_json(json.loads(text))
    if suffix == ".csv":
        reader = csv.DictReader(text.splitlines())
        if reader.fieldnames is None:
            raise ValueError("ratings CSV is empty")
        return [dict(row) for row in reader]
    # 未知后缀：先尝试 JSON，再回退 CSV
    try:
        return _rating_records_from_json(json.loads(text))
    except (ValueError, TypeError):
        reader = csv.DictReader(text.splitlines())
        if reader.fieldnames is None:
            raise ValueError("ratings file is empty or invalid")
        return [dict(row) for row in reader]


def summarize_ratings(
    ratings_path: Path,
    samples: list[dict[str, str]],
    denominator: int,
) -> dict[str, Any]:
    records = load_ratings(ratings_path)
    sample_ids = {sample["sample_id"] for sample in samples}
    valid_by_id: dict[str, str] = {}
    invalid = 0
    unknown = 0
    duplicates = 0

    for row in records:
        sample_id = str(row.get("sample_id") or "").strip()
        grade = str(row.get("rating") or "").strip().upper()
        if not sample_id or grade not in VALID_GRADES:
            invalid += 1
            continue
        if sample_id not in sample_ids:
            unknown += 1
            continue
        if sample_id in valid_by_id:
            duplicates += 1
        valid_by_id[sample_id] = grade

    counts = {grade: 0 for grade in VALID_GRADES}
    for grade in valid_by_id.values():
        counts[grade] += 1
    total = len(valid_by_id)
    c_rate = (counts["C"] / denominator) if denominator > 0 else None
    return {
        "grade_counts": counts,
        "total": total,
        "invalid": invalid,
        "unknown_sample_ids": unknown,
        "duplicate_sample_ids": duplicates,
        "denominator": denominator,
        "c_rate": c_rate,
    }


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Node 4 v3.0 观察期 Top 5 盲评采样与 C 档误报率汇总（离线确定性）"
    )
    parser.add_argument("--start", help="起始交易日 YYYY-MM-DD（可选；缺省取 end 前 15 个交易日）")
    parser.add_argument("--end", help="结束交易日 YYYY-MM-DD（可选；缺省今天）")
    parser.add_argument(
        "--got-daily-dir",
        default="data/got_daily",
        help="每日归档根目录（默认 data/got_daily）",
    )
    parser.add_argument(
        "--output-dir",
        default="data/got_node4/v3_observational",
        help="输出目录（默认 data/got_node4/v3_observational）",
    )
    parser.add_argument("--ratings", help="人工评分文件（CSV 或 JSON，可选）")
    parser.add_argument(
        "--write-template",
        action="store_true",
        help="写出 ratings_template.csv 供人工评分",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        start = parse_date_arg(args.start, "start")
        end = parse_date_arg(args.end, "end")
        target_days = resolve_trading_days(start, end)
    except ValueError as exc:
        print(f"[eval_node4_v3_observational] {exc}", file=sys.stderr)
        return 2

    got_daily_dir = Path(args.got_daily_dir)
    if got_daily_dir.exists() and not got_daily_dir.is_dir():
        print(f"[eval_node4_v3_observational] not a directory: {got_daily_dir}", file=sys.stderr)
        return 2

    output_dir = Path(args.output_dir)
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"[eval_node4_v3_observational] cannot create output dir: {exc}", file=sys.stderr)
        return 2

    samples, daily_records, collection = collect_samples(got_daily_dir, target_days)
    stats = collection["stats"]
    denominator = stats["target_samples"]

    samples_path = output_dir / SAMPLE_FILENAME
    try:
        write_samples_csv(samples_path, samples)
    except OSError as exc:
        print(f"[eval_node4_v3_observational] cannot write samples: {exc}", file=sys.stderr)
        return 2

    template_path: Optional[Path] = None
    if args.write_template:
        template_path = output_dir / TEMPLATE_FILENAME
        try:
            write_ratings_template(template_path, samples)
        except OSError as exc:
            print(f"[eval_node4_v3_observational] cannot write template: {exc}", file=sys.stderr)
            return 2

    ratings_summary: Optional[dict[str, Any]] = None
    if args.ratings:
        ratings_path = Path(args.ratings)
        try:
            ratings_summary = summarize_ratings(ratings_path, samples, denominator)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            print(f"[eval_node4_v3_observational] invalid ratings file: {exc}", file=sys.stderr)
            return 2

    summary: dict[str, Any] = {
        "window": {
            "start": target_days[0].isoformat() if target_days else None,
            "end": target_days[-1].isoformat() if target_days else None,
        },
        "trading_days": [day.isoformat() for day in target_days],
        "target_days": stats["target_days"],
        "target_samples": stats["target_samples"],
        "sample_count": stats["sample_count"],
        "shortfall": stats["shortfall"],
        "duplicate_titles_skipped": stats["duplicate_titles_skipped"],
        "invalid_entries_skipped": stats["invalid_entries_skipped"],
        "days_with_samples": stats.get("days_with_samples", 0),
        "extension_days_used": stats.get("extension_days_used", []),
        "scan_end": stats.get("scan_end"),
        "samples_file": str(samples_path),
        "ratings_template_file": str(template_path) if template_path else None,
        "ratings_file": str(args.ratings) if args.ratings else None,
        "daily": daily_records,
        "metadata": collection["metadata"],
        "ratings": ratings_summary,
    }
    if ratings_summary is not None:
        summary["grade_counts"] = ratings_summary["grade_counts"]
        summary["total"] = ratings_summary["total"]
        summary["denominator"] = ratings_summary["denominator"]
        summary["c_rate"] = ratings_summary["c_rate"]

    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
