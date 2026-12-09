# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Node 4 归属回采：用历史 `node4_raw_news` 重跑 K=30 板块归属。

背景：归档 `news.json` 的 `major_events/catalyst_calendar` 对 K=30 孔径覆盖只有
0.8/30（major）和 3.1/30（catalyst），不是 raw news 缺失。要得到 Node 4 的
board-level 证据，必须用当日已落库的原始新闻重跑归属，而不是重新爬取历史推送流。

只读：不写 DB、不写生产归档；结果落 `data/_replay/node4_attribution/YYYYMMDD.json`。
LLM 预算：`--max-calls` 每日上限（默认 13），`--days` 是**目标有效日数**
（自动跳过无 raw news / 无归档的日期，直到凑满或扫完归档）。

用法：
    python scripts/replay_node4_attribution.py --days 5
    python scripts/replay_node4_attribution.py --days 33 --max-calls 13
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.agent_runtime import GOTAgentRuntime  # noqa: E402
from src.got.archive import load_daily_contexts  # noqa: E402
from src.got.news_attribution import load_raw_news, run_attribution  # noqa: E402
from src.got.nodes.aggregator import AggregatorNode  # noqa: E402

ARCHIVE_ROOT = ROOT / "data" / "got_daily"
OUT_DIR = ROOT / "data" / "_replay" / "node4_attribution"
STRICT_OUT_DIR = ROOT / "data" / "_replay" / "node4_attribution_strict"
PRICE_FILTER_OUT_DIR = ROOT / "data" / "_replay" / "node4_attribution_price_filter"
PRICE_PREFILTER_OUT_DIR = ROOT / "data" / "_replay" / "node4_attribution_price_prefilter"


def _evidence_days() -> list[date]:
    days: list[date] = []
    for path in sorted(ARCHIVE_ROOT.iterdir()):
        if not path.is_dir() or not path.name.isdigit():
            continue
        if not (path / "unified.json").exists():
            continue
        days.append(date(int(path.name[:4]), int(path.name[4:6]), int(path.name[6:])))
    return days


async def _run_day(
    day: date,
    max_calls: int,
    concurrency: int,
    force: bool,
    out_dir: Path,
    variant: str,
) -> dict[str, Any]:
    out_path = out_dir / f"{day.strftime('%Y%m%d')}.json"
    if out_path.exists() and not force:
        return {"date": day.isoformat(), "variant": variant, "status": "cached", "path": str(out_path)}

    contexts = load_daily_contexts(day)
    sector = contexts.get("sector")
    if sector is None:
        return {"date": day.isoformat(), "status": "no_sector"}

    raw_news = load_raw_news(day)
    if not raw_news:
        return {"date": day.isoformat(), "status": "no_raw_news"}

    node = AggregatorNode(use_mock=True)
    shortlist = node._pre_rank_features(
        list(sector.features or []), universe=list(sector.candidate_universe or []),
    )
    runtime = GOTAgentRuntime(day, archive_root=ROOT / "data" / "_replay" / "agent_runtime")

    async def llm(task_id: str, prompt: str, max_tokens: int) -> str:
        step = await runtime.call_text(
            task_id=task_id, prompt=prompt, temperature=0.0,
            max_tokens=max_tokens, timeout=120.0,
        )
        if step.status == "ok" and isinstance(step.output, str):
            return step.output.strip()
        return ""

    attribution = await run_attribution(
        raw_news, shortlist, day, llm,
        max_llm_calls=max_calls, concurrency=concurrency,
        prompt_variant=variant,
    )
    payload = {
        "date": day.isoformat(),
        "variant": variant,
        "status": attribution.attribution_trace.get("status"),
        "raw_news": len(raw_news),
        "boards": len(shortlist),
        "coverage": attribution.board_attribution_coverage,
        "board_news_evidence": attribution.board_news_evidence,
        "trace": attribution.attribution_trace,
        "unread_clusters": attribution.unread_clusters,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out_path)
    return {
        "date": day.isoformat(),
        "variant": variant,
        "status": payload["status"],
        "raw_news": len(raw_news),
        "covered": attribution.board_attribution_coverage.get("covered", 0),
        "boards": len(shortlist),
        "calls": attribution.attribution_trace.get("llm_calls", 0),
        "path": str(out_path),
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--days", type=int, default=5,
        help="目标有效证据日数（自动跳过 no_raw_news/no_sector，默认 5）",
    )
    parser.add_argument("--max-calls", type=int, default=13, help="每日 LLM 调用上限")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--force", action="store_true", help="覆盖已有结果")
    parser.add_argument(
        "--date", default=None,
        help="只跑指定 YYYYMMDD（用于单日 force 验证）",
    )
    parser.add_argument(
        "--variant", choices=("current", "strict", "price_filter", "price_prefilter"), default="current",
        help="current=现有；strict=event_type；price_filter=prompt 内禁止；price_prefilter=review 前独立过滤调用",
    )
    parser.add_argument(
        "--out-dir", type=Path, default=None,
        help="输出目录；缺省 current/strict/price_filter 各自独立",
    )
    args = parser.parse_args()

    target = max(1, args.days)
    if args.date:
        raw_date = str(args.date)
        if len(raw_date) != 8 or not raw_date.isdigit():
            raise SystemExit("--date 必须是 YYYYMMDD")
        all_days = [date(int(raw_date[:4]), int(raw_date[4:6]), int(raw_date[6:]))]
        target = 1
    else:
        all_days = list(reversed(_evidence_days()))
    default_out = {
        "current": OUT_DIR,
        "strict": STRICT_OUT_DIR,
        "price_filter": PRICE_FILTER_OUT_DIR,
        "price_prefilter": PRICE_PREFILTER_OUT_DIR,
    }[args.variant]
    out_dir = args.out_dir or default_out
    print(
        f"[node4-replay] variant={args.variant} out={out_dir} target_valid_days={target} "
        f"archive_days={len(all_days)} max_calls={args.max_calls}",
        flush=True,
    )
    results: list[dict[str, Any]] = []
    valid_days = 0
    scanned = 0
    for day in all_days:
        if valid_days >= target:
            break
        scanned += 1
        result = await _run_day(
            day, args.max_calls, args.concurrency, args.force, out_dir, args.variant,
        )
        results.append(result)
        if result.get("status") in {"ok", "cached"}:
            valid_days += 1
        print(
            json.dumps(
                {**result, "valid_progress": f"{valid_days}/{target}", "scanned": scanned},
                ensure_ascii=False,
            ),
            flush=True,
        )
    summary = {
        "variant": args.variant,
        "out_dir": str(out_dir),
        "requested_valid_days": target,
        "valid_days": valid_days,
        "scanned_archive_days": scanned,
        "exhausted": valid_days < target,
        "results": results,
    }
    print(json.dumps({"summary": summary}, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
