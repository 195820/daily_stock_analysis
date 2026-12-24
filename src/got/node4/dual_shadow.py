# -*- coding: utf-8 -*-
"""Node 4 v3.0 影子期双跑（v2 主决策 + v3 并行只读观测）。

定位：**纯观测**，不改变 v2 主输出，不改变 Node 6/7 决策。
- v2 继续走生产主链路并归档 ``news.json`` / ``node4_v2_trace.json``；
- v3 在独立 SQLite 副本上跑完整流水线，写 ``node4_v3_trace.json``；
- 本模块对比两者板块/行级/major/fast_catalysts 与唤醒板覆盖，写
  ``node4_v3_dual_shadow.json`` 供人工审核。
"""

from __future__ import annotations

import json
import math
import os
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from src.got.node4.normalization import normalize_title

SCHEMA = "node4-v3-dual-shadow/v1"
ARTIFACT_FILENAME = "node4_v3_dual_shadow.json"
TRACE_FILENAME = "node4_v3_trace.json"
VERSION = "v1"


def _as_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            data = dump(mode="json")
        except TypeError:
            data = dump()
        return data if isinstance(data, Mapping) else {}
    return {}


def _clean_json(value: Any) -> Any:
    """递归清洗 NaN/Inf，保证 allow_nan=False 可落盘。"""
    if isinstance(value, float):
        return None if (math.isnan(value) or math.isinf(value)) else value
    if isinstance(value, Mapping):
        return {str(k): _clean_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_clean_json(item) for item in value]
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    return value


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _title(item: Mapping[str, Any]) -> str:
    for key in ("title", "event_title", "headline"):
        text = str(item.get(key) or "").strip()
        if text:
            return text
    return ""


def _board_rows(news: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    raw = news.get("board_events")
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, list[dict[str, Any]]] = {}
    for code, rows in raw.items():
        if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
            continue
        clean = [dict(row) for row in rows if isinstance(row, Mapping)]
        if clean:
            out[str(code)] = clean
    return out


def _board_row_counts(boards: Mapping[str, list[dict[str, Any]]]) -> dict[str, int]:
    return {code: len(rows) for code, rows in sorted(boards.items())}


def _compact_board_row(board_code: str, row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "board_code": board_code,
        "title": _title(row),
        "event_type": str(row.get("event_type") or ""),
        "direction": str(row.get("direction") or ""),
        "confidence": _num(row.get("confidence")),
        "v3_priority_score": _num(row.get("v3_priority_score") or row.get("priority_score")),
        "primary_board": str(row.get("primary_board") or row.get("event_primary_board") or ""),
        "event_id": str(row.get("event_id") or ""),
        "cluster_id": str(row.get("cluster_id") or ""),
    }


def _rows_index(boards: Mapping[str, list[dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for code, rows in boards.items():
        for idx, row in enumerate(rows):
            title = _title(row)
            key_part = normalize_title(title) or str(row.get("event_id") or f"row{idx}")
            key = f"{code}|{key_part}"
            if key not in index:
                index[key] = _compact_board_row(code, row)
    return index


def _major_index(news: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    rows = news.get("major_events")
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        return {}
    index: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        title = _title(row)
        key = normalize_title(title) or str(row.get("event_id") or title)
        if not key or key in index:
            continue
        index[key] = {
            "title": title,
            "event_type": str(row.get("event_type") or ""),
            "board_codes": list(row.get("board_codes") or []),
            "confidence": _num(row.get("confidence")),
        }
    return index


def _compact_fast_catalyst(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "cluster_id": str(item.get("cluster_id") or ""),
        "title": _title(item),
        "summary": str(item.get("summary") or item.get("event_summary") or ""),
        "board_code": str(item.get("board_code") or item.get("event_primary_board") or item.get("primary_board") or ""),
        "event_bucket": str(item.get("event_bucket") or ""),
        "direction": str(item.get("direction") or ""),
        "confidence": _num(item.get("confidence")),
        "v3_priority_score": _num(item.get("v3_priority_score")),
    }


def _alert_count(news: Mapping[str, Any]) -> int:
    rows = news.get("negative_alerts")
    return len(rows) if isinstance(rows, Sequence) and not isinstance(rows, (str, bytes)) else 0


def derive_woken_actionable(v2_unified: Mapping[str, Any] | None) -> list[str]:
    """从 v2 unified 推导「休眠被唤醒 + Node 6 actionable」板块（不硬编码）。"""
    unified = _as_dict(v2_unified)
    meta = _as_dict(unified.get("node6_v5_meta"))
    woken = [str(code).strip() for code in (meta.get("woken_dormant") or []) if str(code).strip()]
    classifications: dict[str, str] = {}
    confirmed = unified.get("confirmed_sectors") or []
    if isinstance(confirmed, Mapping):
        items = []
        for code, value in confirmed.items():
            if isinstance(value, Mapping):
                row = dict(value)
                row.setdefault("sector_code", code)
                items.append(row)
        confirmed = items
    for row in confirmed:
        if not isinstance(row, Mapping):
            continue
        code = str(row.get("sector_code") or row.get("code") or "").strip()
        if code:
            classifications[code] = str(row.get("classification") or "").strip().lower()
    return sorted({code for code in woken if classifications.get(code) == "actionable"})


def build_dual_shadow_report(
    *,
    business_date: date | str,
    v2_news: Any,
    v2_unified: Any,
    v3_context: Any,
    v3_trace: Mapping[str, Any] | None = None,
    v3_runtime: Mapping[str, Any] | None = None,
    raw_news_source: str = "primary_node4_raw_news",
    holdings_context_provided: bool = False,
) -> dict[str, Any]:
    """构造双跑审核 JSON（纯函数，不写文件）。"""
    date_text = business_date.isoformat() if isinstance(business_date, date) else str(business_date)[:10]
    v2 = _as_dict(v2_news)
    unified = _as_dict(v2_unified)
    v3 = _as_dict(v3_context)
    trace = _as_dict(v3_trace)
    runtime = _as_dict(v3_runtime)

    v2_boards = _board_rows(v2)
    v3_boards = _board_rows(v3)
    trace_boards = [str(code) for code in (trace.get("board_events_boards") or []) if str(code)]
    v3_board_codes = sorted(set(v3_boards) | set(trace_boards)) if not v3_boards else sorted(v3_boards)
    v2_board_codes = sorted(v2_boards)

    v2_row_index = _rows_index(v2_boards)
    v3_row_index = _rows_index(v3_boards)
    shared_rows = sorted(set(v2_row_index) & set(v3_row_index))
    v2_only_rows = [v2_row_index[key] for key in sorted(set(v2_row_index) - set(v3_row_index))]
    v3_only_rows = [v3_row_index[key] for key in sorted(set(v3_row_index) - set(v2_row_index))]

    v2_major = _major_index(v2)
    v3_major = _major_index(v3)
    major_shared = sorted(set(v2_major) & set(v3_major))
    major_removed = [v2_major[key] for key in sorted(set(v2_major) - set(v3_major))]
    major_added = [v3_major[key] for key in sorted(set(v3_major) - set(v2_major))]

    meta = _as_dict(v3.get("node4_v3_meta")) or _as_dict(trace.get("node4_v3_meta"))
    counts = _as_dict(meta.get("counts"))
    if not counts:
        counts = {
            "board_events_rows": sum(len(rows) for rows in v3_boards.values()),
            "board_events_boards": len(v3_board_codes),
            "major_events": len(v3.get("major_events") or []),
            "macro_events": len(v3.get("macro_events") or []),
            "negative_alerts": _alert_count(v3),
            "fast_catalysts": len(v3.get("fast_catalysts") or []),
        }
    deepread = _as_dict(meta.get("deepread"))
    embedding = _as_dict(meta.get("embedding"))
    rerank = _as_dict(meta.get("rerank"))
    timings = _as_dict(meta.get("timings_ms"))

    fast_raw = v3.get("fast_catalysts") or trace.get("fast_catalysts") or []
    fast_catalysts = [
        _compact_fast_catalyst(row)
        for row in fast_raw
        if isinstance(row, Mapping)
    ][:5]

    woken = derive_woken_actionable(unified)
    woken_present = [code for code in woken if code in set(v3_board_codes)]
    woken_missing = [code for code in woken if code not in set(v3_board_codes)]

    v3_status = str(v3.get("status") or meta.get("status") or "unknown")
    macro_only = int(counts.get("macro_only") or 0)
    direct = int(counts.get("scored_direct_events") or 0)
    indirect = int(counts.get("indirect_1hop") or 0)
    total_events = direct + indirect + macro_only
    macro_only_ratio = round(macro_only / total_events, 4) if total_events else None

    flags: list[str] = []
    if not v2:
        flags.append("v2_archive_missing")
    if v3_status != "normal":
        flags.append(f"v3_status_{v3_status}")
    if deepread.get("error"):
        flags.append("v3_deepread_error")
    if woken_missing:
        flags.append("woken_missing")
    if not v3_board_codes and v2_board_codes:
        flags.append("v3_no_board_events")
    if macro_only_ratio is not None and macro_only_ratio > 0.5:
        flags.append("v3_macro_only_gt_50pct")

    auto_status = "failed" if not v3 else ("review_needed" if flags else "ok")
    return {
        "schema": SCHEMA,
        "version": VERSION,
        "as_of": date_text,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": "dual_shadow_v2_primary",
        "decision_impact": "none",
        "primary": {
            "engine": "v2",
            "status": str(v2.get("status") or ""),
            "board_count": len(v2_board_codes),
            "row_count": len(v2_row_index),
            "major_events_count": len(v2_major),
            "negative_alerts_count": _alert_count(v2),
        },
        "shadow": {
            "engine": "v3",
            "status": v3_status,
            "board_count": len(v3_board_codes),
            "row_count": sum(len(rows) for rows in v3_boards.values()),
            "window_items": int(counts.get("window_items") or 0),
            "clusters": int(counts.get("clusters") or 0),
            "major_events_count": len(v3_major),
            "negative_alerts_count": _alert_count(v3),
            "impact_score": _num(v3.get("impact_score")),
            "counts": counts,
            "deepread": deepread,
            "embedding": embedding,
            "rerank": rerank,
            "timings_ms": timings,
            "runtime": runtime,
            "fast_catalysts": fast_catalysts,
            "macro_only_cluster_ids": list(
                meta.get("macro_only_cluster_ids") or v3.get("macro_only_cluster_ids") or []
            ),
        },
        "board_diff": {
            "v2_boards": v2_board_codes,
            "v3_boards": v3_board_codes,
            "overlap": sorted(set(v2_board_codes) & set(v3_board_codes)),
            "v2_only": sorted(set(v2_board_codes) - set(v3_board_codes)),
            "v3_only": sorted(set(v3_board_codes) - set(v2_board_codes)),
            "v2_board_row_counts": _board_row_counts(v2_boards),
            "v3_board_row_counts": _board_row_counts(v3_boards),
        },
        "row_diff": {
            "v2_rows": len(v2_row_index),
            "v3_rows": len(v3_row_index),
            "shared_count": len(shared_rows),
            "v2_only_count": len(v2_only_rows),
            "v3_only_count": len(v3_only_rows),
            "v2_only": v2_only_rows,
            "v3_only": v3_only_rows,
        },
        "major_events_diff": {
            "v2_count": len(v2_major),
            "v3_count": len(v3_major),
            "shared_count": len(major_shared),
            "removed_count": len(major_removed),
            "added_count": len(major_added),
            "removed": major_removed,
            "added": major_added,
        },
        "woken_boards": {
            "v2_actionable_dormant_woken": woken,
            "v3_present": woken_present,
            "v3_missing": woken_missing,
            "zero_loss": (not woken_missing) if woken else None,
            "status": (
                "not_applicable"
                if not woken
                else ("ok" if not woken_missing else "missing")
            ),
        },
        "inputs": {
            "raw_news_source": raw_news_source,
            "holdings_context_provided": bool(holdings_context_provided),
        },
        "review": {
            "decision_impact": "none",
            "auto_status": auto_status,
            "flags": flags,
            "checks": {
                "v3_ran": bool(v3),
                "v3_status_normal": v3_status == "normal",
                "v3_has_board_events": bool(v3_board_codes),
                "woken_zero_loss": (not woken_missing) if woken else None,
                "macro_only_ratio": macro_only_ratio,
                "rerank_llm_used": bool(rerank.get("llm_used")),
                "v2_archive_present": bool(v2),
            },
        },
        "artifacts": {
            "dual_shadow": ARTIFACT_FILENAME,
            "v3_trace": TRACE_FILENAME,
        },
    }


def build_failure_report(
    *,
    business_date: date | str,
    error: str,
    archive_dir: str | Path,
    output_dir: str | Path,
) -> dict[str, Any]:
    date_text = business_date.isoformat() if isinstance(business_date, date) else str(business_date)[:10]
    return {
        "schema": SCHEMA,
        "version": VERSION,
        "as_of": date_text,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": "dual_shadow_v2_primary",
        "decision_impact": "none",
        "primary": {"engine": "v2"},
        "shadow": {"engine": "v3", "status": "failed", "error": str(error)},
        "inputs": {
            "archive_dir": str(archive_dir),
            "output_dir": str(output_dir),
        },
        "review": {
            "decision_impact": "none",
            "auto_status": "failed",
            "flags": ["dual_shadow_error"],
            "checks": {"v3_ran": False},
        },
        "error": str(error),
        "artifacts": {
            "dual_shadow": ARTIFACT_FILENAME,
            "v3_trace": TRACE_FILENAME,
        },
    }


def write_dual_shadow_artifact(output_dir: Path, payload: Mapping[str, Any]) -> Path:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / ARTIFACT_FILENAME
    tmp = path.with_name(path.name + ".tmp")
    clean = _clean_json(dict(payload))
    tmp.write_text(
        json.dumps(clean, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)
    return path


__all__ = [
    "ARTIFACT_FILENAME",
    "TRACE_FILENAME",
    "SCHEMA",
    "build_dual_shadow_report",
    "build_failure_report",
    "derive_woken_actionable",
    "write_dual_shadow_artifact",
]
