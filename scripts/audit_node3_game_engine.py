#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Node 3 v2.0 博弈观测引擎验收审计（只读 · 零网络 · 零 LLM）。

Phase 3 验收口径：逐日回读 `data/got_daily/YYYYMMDD/capital.json`，检查
`board_capital_state`、`evidence.sector_flow.sector_flow_metrics`、
`data_quality_metrics` 是否落地且未被降级，以及 Layer 3 是否真正完成
THS 名称 -> 314 board_code 映射并产出 zscore 观察。

clean day 判定（五条同时满足）：
1. `board_capital_state` 非空（至少一个 board_code）；
2. `evidence.sector_flow.sector_flow_metrics` 非空（旧归档缺该键 -> 计数 0，判不 clean）；
3. `data_quality_metrics.layer3_mapped_count` > 0（Layer 3 实际映射到 314 码）；
4. `data_quality_metrics.zscore_blocked` 不为真；
5. `status` 不在 {failed, degraded, degraded_industry_only,
   degraded_concept_only, degraded_no_netflow}。

zscore 就绪：逐板块读 `board_capital_state[*].layer3_netflow.zscore_20d`，
非空（非 null / 非 NaN）的板块数记为 `zscore_ready`。
`zscore_unlocked` 仅在「已收集的 requested_days 个 clean day 中最旧的那个」
`zscore_ready > 0` 时为真（即第 5 个 clean 观察已产出 zscore）；`--days 0` 视为真。
`ok` = `clean_days >= requested_days` 且 `zscore_unlocked`。

缺文件 / JSON 损坏 / 顶层非对象的日期目录直接跳过（不计入 examined_days）。
日期目录按倒序扫描，累计 clean_days 达到 `--days` 后提前停止。
`--days 0` 直接返回空结果且 ok=True（不扫描任何日期目录）。

输出 JSON:
{
  "requested_days": int, "examined_days": int, "clean_days": int,
  "zscore_unlocked": bool,
  "dates": [{"date": "YYYYMMDD", "state_count": int,
             "sector_flow_metrics_count": int, "layer3_mapped_count": int,
             "zscore_ready": int, "phase_counts": {...},
             "zscore_blocked": bool, "status": str, "clean": bool}],
  "ok": bool
}

用法:
    python scripts/audit_node3_game_engine.py --days 5
    python scripts/audit_node3_game_engine.py --archive-dir data/got_daily --days 5

退出码: 0 = ok；1 = 不满足。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ARCHIVE_DIR = ROOT / "data" / "got_daily"

BAD_STATUSES = frozenset({
    "failed",
    "degraded",
    "degraded_industry_only",
    "degraded_concept_only",
    "degraded_no_netflow",
})
_DATE_FMT = "%Y%m%d"


def _iter_date_dirs(archive_dir: Path) -> list[tuple[str, Path]]:
    """返回 [(YYYYMMDD, path)]，按日期倒序，忽略非法日期名。"""
    if not archive_dir.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    try:
        entries = list(archive_dir.iterdir())
    except OSError:
        return []
    for entry in entries:
        name = entry.name
        if len(name) != 8 or not name.isdigit():
            continue
        try:
            datetime.strptime(name, _DATE_FMT)
        except ValueError:
            continue
        if entry.is_dir():
            found.append((name, entry))
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def _coerce_blocked(value: Any) -> bool:
    """把 zscore_blocked 的各种写法规整为 bool（None/0/空 = False）。"""
    if value is None or value is False:
        return False
    if value is True:
        return True
    if isinstance(value, (int, float)):
        return value > 0
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "none", "no"}
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return bool(value)


def _coerce_count(value: Any) -> int:
    """把计数类字段规整为非负 int（None/非法/NaN -> 0）。"""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return 0
        return max(int(value), 0)
    if isinstance(value, str):
        try:
            return max(int(float(value.strip())), 0)
        except (TypeError, ValueError):
            return 0
    return 0


def _zscore_present(value: Any) -> bool:
    """zscore_20d 是否已产出（None/NaN/占位字符串均视为未就绪）。"""
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return False
        return True
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"", "nan", "none", "null"}:
            return False
        try:
            float(text)
        except ValueError:
            return False
        return True
    return False


def _zscore_ready_count(states: dict[str, Any]) -> int:
    ready = 0
    for row in states.values():
        if not isinstance(row, dict):
            continue
        netflow = row.get("layer3_netflow")
        if not isinstance(netflow, dict):
            continue
        if _zscore_present(netflow.get("zscore_20d")):
            ready += 1
    return ready


def _phase_counts(states: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in states.values():
        phase = "unknown"
        if isinstance(row, dict):
            raw = row.get("capital_phase")
            if isinstance(raw, str) and raw.strip():
                phase = raw.strip()
        elif isinstance(row, str) and row.strip():
            phase = row.strip()
        counts[phase] = counts.get(phase, 0) + 1
    return {key: counts[key] for key in sorted(counts)}


def audit_day(day_dir: Path, date_str: str) -> Optional[dict[str, Any]]:
    """回读单日 capital.json；缺文件或损坏返回 None。"""
    path = day_dir / "capital.json"
    try:
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None

    states = payload.get("board_capital_state")
    if not isinstance(states, dict):
        states = {}
    metrics = payload.get("data_quality_metrics")
    if not isinstance(metrics, dict):
        metrics = {}

    status = payload.get("status")
    if not isinstance(status, str) or not status.strip():
        alt = metrics.get("status")
        status = alt.strip() if isinstance(alt, str) else ""
    else:
        status = status.strip()

    zscore_blocked = _coerce_blocked(metrics.get("zscore_blocked"))
    layer3_mapped_count = _coerce_count(metrics.get("layer3_mapped_count"))
    state_count = len(states)
    zscore_ready = _zscore_ready_count(states)

    # evidence.sector_flow.sector_flow_metrics 逐层容错：缺键/类型错 -> 空 dict
    sector_flow_metrics: dict[str, Any] = {}
    evidence = payload.get("evidence")
    if isinstance(evidence, dict):
        sector_flow = evidence.get("sector_flow")
        if isinstance(sector_flow, dict):
            raw_metrics = sector_flow.get("sector_flow_metrics")
            if isinstance(raw_metrics, dict):
                sector_flow_metrics = raw_metrics
    sector_flow_metrics_count = len(sector_flow_metrics)

    clean = (
        state_count > 0
        and sector_flow_metrics_count > 0
        and layer3_mapped_count > 0
        and not zscore_blocked
        and status not in BAD_STATUSES
    )
    return {
        "date": date_str,
        "state_count": state_count,
        "sector_flow_metrics_count": sector_flow_metrics_count,
        "layer3_mapped_count": layer3_mapped_count,
        "zscore_ready": zscore_ready,
        "phase_counts": _phase_counts(states),
        "zscore_blocked": zscore_blocked,
        "status": status,
        "clean": clean,
    }


def run_audit(archive_dir: Path, days: int) -> dict[str, Any]:
    requested = max(int(days), 0)
    if requested == 0:
        return {
            "requested_days": 0,
            "examined_days": 0,
            "clean_days": 0,
            "zscore_unlocked": True,
            "dates": [],
            "ok": True,
        }

    dates: list[dict[str, Any]] = []
    examined = 0
    clean_days = 0

    for date_str, day_dir in _iter_date_dirs(archive_dir):
        record = audit_day(day_dir, date_str)
        if record is None:
            continue
        dates.append(record)
        examined += 1
        if record["clean"]:
            clean_days += 1
            if clean_days >= requested:
                break

    # 倒序扫描 -> 已收集 clean day 列表从新到旧；最后一个即最旧观察
    collected_clean = [rec for rec in dates if rec["clean"]][:requested]
    zscore_unlocked = bool(collected_clean) and collected_clean[-1]["zscore_ready"] > 0

    return {
        "requested_days": requested,
        "examined_days": examined,
        "clean_days": clean_days,
        "zscore_unlocked": zscore_unlocked,
        "dates": dates,
        "ok": clean_days >= requested and zscore_unlocked,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Node 3 v2.0 博弈观测引擎验收审计（只读，无网络）",
    )
    parser.add_argument(
        "--archive-dir",
        default=str(DEFAULT_ARCHIVE_DIR),
        help="归档根目录，默认 data/got_daily",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=5,
        help="需要的 clean day 数量，默认 5",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    report = run_audit(Path(args.archive_dir), args.days)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
