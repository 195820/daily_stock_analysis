#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""汇总 Node 4 v3 影子期双跑日报，供每日人工审核。

读取 ``data/got_daily/YYYYMMDD/node4_v3_dual_shadow.json``（缺省最近 15 个存在
双跑产物的自然归档日），输出 Markdown 表或 JSON；可配合 ``--fail-on-review-needed``
用于巡检。纯离线、确定性，不访问网络/数据库。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ARTIFACT_FILENAME = "node4_v3_dual_shadow.json"


def _load_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def discover_reports(got_daily_dir: Path, days: int = 15) -> list[tuple[str, Path, dict[str, Any]]]:
    """按归档目录名升序返回最近 ``days`` 份可读双跑报告。"""
    if not got_daily_dir.is_dir():
        return []
    found: list[tuple[str, Path, dict[str, Any]]] = []
    for entry in sorted(got_daily_dir.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or len(entry.name) != 8 or not entry.name.isdigit():
            continue
        artifact = entry / ARTIFACT_FILENAME
        if not artifact.is_file():
            continue
        payload = _load_json(artifact)
        if payload is not None:
            found.append((entry.name, artifact, payload))
    if days and days > 0:
        found = found[-days:]
    return found


def summarize_report(date_label: str, artifact_path: Path, payload: Mapping[str, Any]) -> dict[str, Any]:
    board_diff = payload.get("board_diff") if isinstance(payload.get("board_diff"), Mapping) else {}
    row_diff = payload.get("row_diff") if isinstance(payload.get("row_diff"), Mapping) else {}
    woken = payload.get("woken_boards") if isinstance(payload.get("woken_boards"), Mapping) else {}
    review = payload.get("review") if isinstance(payload.get("review"), Mapping) else {}
    checks = review.get("checks") if isinstance(review.get("checks"), Mapping) else {}
    shadow = payload.get("shadow") if isinstance(payload.get("shadow"), Mapping) else {}
    fast = shadow.get("fast_catalysts") if isinstance(shadow.get("fast_catalysts"), list) else []
    flags = review.get("flags") if isinstance(review.get("flags"), list) else []
    return {
        "date": date_label,
        "as_of": payload.get("as_of"),
        "auto_status": str(review.get("auto_status") or "unknown"),
        "decision_impact": str(payload.get("decision_impact") or review.get("decision_impact") or "unknown"),
        "v2_boards": len(board_diff.get("v2_boards") or []),
        "v3_boards": len(board_diff.get("v3_boards") or []),
        "overlap_boards": len(board_diff.get("overlap") or []),
        "v2_only_boards": len(board_diff.get("v2_only") or []),
        "v3_only_boards": len(board_diff.get("v3_only") or []),
        "v2_rows": int(row_diff.get("v2_rows") or 0),
        "v3_rows": int(row_diff.get("v3_rows") or 0),
        "macro_only": int(((shadow.get("counts") or {}).get("macro_only")) or 0),
        "macro_only_ratio": checks.get("macro_only_ratio"),
        "woken_required": len(woken.get("v2_actionable_dormant_woken") or []),
        "woken_missing": list(woken.get("v3_missing") or []),
        "fast_catalysts_count": len(fast),
        "fast_catalysts_titles": [
            str(item.get("title") or "") for item in fast if isinstance(item, Mapping)
        ][:5],
        "rerank_llm_used": bool(checks.get("rerank_llm_used")),
        "v3_status": str(shadow.get("status") or ""),
        "flags": [str(item) for item in flags],
        "artifact": str(artifact_path),
    }


def build_summary(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    status_counts: dict[str, int] = {}
    missing_woken_dates: list[str] = []
    for row in rows:
        status = str(row.get("auto_status") or "unknown")
        status_counts[status] = status_counts.get(status, 0) + 1
        if row.get("woken_missing"):
            missing_woken_dates.append(str(row.get("date") or ""))
    return {
        "days": len(rows),
        "status_counts": status_counts,
        "missing_woken_dates": missing_woken_dates,
        "decision_impact_all_none": all(
            str(row.get("decision_impact") or "none") == "none" for row in rows
        ),
        "latest": dict(rows[-1]) if rows else None,
    }


def render_markdown(rows: Sequence[Mapping[str, Any]]) -> str:
    header = (
        "| 日期 | 状态 | v2板 | v3板 | 重合 | v2独有 | v3独有 | macro_only | 唤醒板缺失 | Listwise | flags |"
    )
    divider = "|---|---|---:|---:|---:|---:|---:|---:|---|---|---|"
    lines = [header, divider]
    for row in rows:
        missing = ",".join(row.get("woken_missing") or []) or "-"
        flags = ",".join(row.get("flags") or []) or "-"
        llm = "yes" if row.get("rerank_llm_used") else "no"
        lines.append(
            f"| {row.get('date')} | {row.get('auto_status')} | {row.get('v2_boards')} | "
            f"{row.get('v3_boards')} | {row.get('overlap_boards')} | {row.get('v2_only_boards')} | "
            f"{row.get('v3_only_boards')} | {row.get('macro_only')} | {missing} | {llm} | {flags} |"
        )
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="汇总 Node 4 v3 影子期双跑报告")
    parser.add_argument("--got-daily-dir", default="data/got_daily")
    parser.add_argument("--days", type=int, default=15)
    parser.add_argument("--json", action="store_true", help="输出 JSON 而非 Markdown 表")
    parser.add_argument("--fail-on-review-needed", action="store_true")
    args = parser.parse_args(argv)

    reports = discover_reports(Path(args.got_daily_dir), days=args.days)
    rows = [summarize_report(day, path, payload) for day, path, payload in reports]
    summary = build_summary(rows)
    if args.json:
        print(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(rows))
        print()
        print(json.dumps(summary, ensure_ascii=False, indent=2))

    if args.fail_on_review_needed and any(
        row.get("auto_status") != "ok" for row in rows
    ):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
