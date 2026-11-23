# -*- coding: utf-8 -*-
"""用纯提示词过滤价格新闻：不输出 event_type 标签，只做 keep/drop 判断。

实验对象：strict 归属结果（169 条），因为其 event_type 可作为事后评估标签；
prompt 本身**不读 event_type/board_name**，只看标题事实，避免标签依赖。

输出：
- data/_replay/node4_price_filter/filtered.json
- data/_replay/node4_price_filter/REPORT.md

只读；不写生产归档/DB。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data_provider.tdx_board_mapping import get_board_name  # noqa: E402
from src.got.agent_runtime import GOTAgentRuntime  # noqa: E402
from src.got.archive import load_daily_contexts  # noqa: E402

SRC_DIR = ROOT / "data" / "_replay" / "node4_attribution_strict"
OUT_DIR = ROOT / "data" / "_replay" / "node4_price_filter"
BATCH_SIZE = 12
CATALYST_TYPES = {"policy", "earnings", "order", "supply"}


def _board_names(day: str) -> dict[str, str]:
    names: dict[str, str] = {}
    try:
        ctx = load_daily_contexts(date(int(day[:4]), int(day[4:6]), int(day[6:])))
        sec = ctx.get("sector")
        for feature in (getattr(sec, "features", None) or []):
            code = str(getattr(feature, "code", "") or "")
            name = str(getattr(feature, "name", "") or "")
            if code and name:
                names[code] = name
    except Exception:
        pass
    return names


def _load_items(directory: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        if not path.stem.isdigit():
            continue
        day = path.stem
        data = json.loads(path.read_text(encoding="utf-8"))
        names = _board_names(day)
        seq = 0
        for code, evidence in (data.get("board_news_evidence") or {}).items():
            for item in evidence:
                seq += 1
                items.append({
                    "id": f"{day}-{code}-{seq}",
                    "date": day,
                    "board_code": str(code),
                    "board_name": names.get(str(code)) or get_board_name(str(code)) or str(code),
                    "title": item.get("title") or "",
                    "direction": item.get("direction"),
                    "confidence": float(item.get("confidence") or 0.0),
                    "event_type": item.get("event_type") or "unknown",
                })
    return items


def _prompt(batch: list[dict[str, Any]]) -> str:
    lines = [
        f"- {item['id']} | {item['title']}"
        for item in batch
    ]
    return f"""你是 A 股新闻证据过滤器。只判断每条新闻是否值得作为“独立事实/催化”保留。

## 保留
政策/监管/审批、订单/合同、业绩/指引、供需/产能/投产/并网、宏观/行业数据、
公司重大事件、技术/产品突破（有具体事实）。

## 剔除
纯价格报道（涨/跌/涨停/跌停/收评/早盘/午评/创新高/新低/反弹/板块走强/走低）、
纯评论（券商晨会/期货早报/分析师观点）、软新闻（奖项/影视/产品八卦）。
混合标题只要含具体事实/催化就保留；不要因为提到涨跌就剔除。
不要用板块名称判断，只看标题事实。

只输出 JSON，不要思维链：
{{"decisions":[{{"id":"...","keep":true,"reason":"20字内"}}]}}

新闻：
{chr(10).join(lines)}
"""


async def _run_batch(runtime: GOTAgentRuntime, batch: list[dict[str, Any]], index: int) -> dict[str, Any]:
    prompt = _prompt(batch)
    step = await runtime.call_text(
        task_id=f"node4.price_filter.{index}", prompt=prompt,
        temperature=0.0, max_tokens=1800, timeout=120.0,
    )
    raw = step.output if step.status == "ok" and isinstance(step.output, str) else ""
    parsed = None
    try:
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            parsed = json.loads(raw[start:end + 1])
    except Exception:
        parsed = None
    decisions = parsed.get("decisions") if isinstance(parsed, dict) else None
    by_id: dict[str, dict[str, Any]] = {}
    if isinstance(decisions, list):
        for row in decisions:
            if not isinstance(row, dict):
                continue
            rid = str(row.get("id") or "")
            if rid:
                by_id[rid] = row
    missing = [item["id"] for item in batch if item["id"] not in by_id]
    return {
        "index": index,
        "status": step.status if step.status else "failed",
        "raw_len": len(raw),
        "decision_count": len(by_id),
        "missing": missing,
        "decisions": by_id,
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-dir", type=Path, default=SRC_DIR)
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR)
    parser.add_argument("--batch-size", type=int, default=BATCH_SIZE)
    parser.add_argument("--concurrency", type=int, default=2)
    args = parser.parse_args()

    items = _load_items(args.source_dir)
    if not items:
        raise SystemExit("没有可过滤证据")
    batches = [items[i:i + args.batch_size] for i in range(0, len(items), args.batch_size)]
    runtime = GOTAgentRuntime(date.today(), archive_root=ROOT / "data" / "_replay" / "agent_runtime")
    semaphore = asyncio.Semaphore(max(1, args.concurrency))

    async def run(batch: list[dict[str, Any]], index: int) -> dict[str, Any]:
        async with semaphore:
            return await _run_batch(runtime, batch, index)

    batch_results = await asyncio.gather(*[run(batch, i) for i, batch in enumerate(batches)])
    decisions: dict[str, dict[str, Any]] = {}
    for result in batch_results:
        decisions.update(result["decisions"])

    rows: list[dict[str, Any]] = []
    for item in items:
        decision = decisions.get(item["id"])
        keep = bool(decision.get("keep")) if decision else True
        rows.append({
            **item,
            "keep": keep,
            "filter_reason": str((decision or {}).get("reason") or ("missing_decision_fail_open" if not decision else "")),
        })

    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "filtered.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8",
    )

    total = len(rows)
    kept = sum(1 for row in rows if row["keep"])
    dropped = total - kept
    by_type: dict[str, dict[str, int]] = {}
    for row in rows:
        event_type = row["event_type"]
        stats = by_type.setdefault(event_type, {"total": 0, "kept": 0, "dropped": 0})
        stats["total"] += 1
        stats["kept" if row["keep"] else "dropped"] += 1
    board_before = {(row["date"], row["board_code"]) for row in rows}
    board_after = {(row["date"], row["board_code"]) for row in rows if row["keep"]}
    hi_before = {(row["date"], row["board_code"]) for row in rows if row["confidence"] >= 0.5}
    hi_after = {(row["date"], row["board_code"]) for row in rows if row["keep"] and row["confidence"] >= 0.5}
    false_drop = [row for row in rows if not row["keep"] and row["event_type"] in CATALYST_TYPES]
    false_keep = [row for row in rows if row["keep"] and row["event_type"] == "price_action"]
    dropped_price = [row for row in rows if not row["keep"] and row["event_type"] == "price_action"]
    kept_catalyst = [row for row in rows if row["keep"] and row["event_type"] in CATALYST_TYPES]

    lines = [
        "# 纯提示词价格新闻过滤器",
        "",
        "实验：只看标题做 keep/drop；prompt 不使用 event_type/board_name。strict 的 event_type 仅用于事后评估。",
        "",
        "## 汇总",
        "",
        f"- 总证据：{total}",
        f"- 保留：{kept}；剔除：{dropped}",
        f"- 板块日：过滤前 {len(board_before)}，过滤后 {len(board_after)}",
        f"- ≥0.5 板块日：过滤前 {len(hi_before)}，过滤后 {len(hi_after)}",
        f"- 剔除 price_action：{len(dropped_price)}/55（strict 标签）；误杀催化：{len(false_drop)}；漏放 price_action：{len(false_keep)}",
        "",
        "## 按 strict event_type 评估",
        "",
        "| event_type | total | kept | dropped | drop rate |",
        "|---|---:|---:|---:|---:|",
    ]
    for event_type, stats in sorted(by_type.items(), key=lambda kv: -kv[1]["total"]):
        lines.append(
            f"| {event_type} | {stats['total']} | {stats['kept']} | {stats['dropped']} | "
            f"{stats['dropped'] / stats['total']:.0%} |"
        )
    lines.extend([
        "",
        "## 剔除的 price_action 样本",
        "",
        "| 日期 | 板块 | 置信 | 标题 | 理由 |",
        "|---|---|---:|---|---|",
    ])
    for row in dropped_price[:12]:
        lines.append(
            f"| {row['date']} | {row['code'] if 'code' in row else row['board_code']} {row['board_name']} | "
            f"{row['confidence']:.2f} | {str(row['title'])[:80]} | {row['filter_reason'][:40]} |"
        )
    lines.extend([
        "",
        "## 保留下来的催化样本",
        "",
        "| 日期 | 板块 | 置信 | event_type | 标题 | 理由 |",
        "|---|---|---:|---|---|---|",
    ])
    for row in kept_catalyst[:12]:
        lines.append(
            f"| {row['date']} | {row['board_code']} {row['board_name']} | {row['confidence']:.2f} | "
            f"{row['event_type']} | {str(row['title'])[:80]} | {row['filter_reason'][:40]} |"
        )
    lines.extend([
        "",
        "## 误杀（strict 催化但被剔除）",
        "",
        "| 日期 | 板块 | event_type | 标题 | 理由 |",
        "|---|---|---|---|---|",
    ])
    for row in false_drop[:12]:
        lines.append(
            f"| {row['date']} | {row['board_code']} {row['board_name']} | {row['event_type']} | "
            f"{str(row['title'])[:80]} | {row['filter_reason'][:40]} |"
        )
    lines.extend([
        "",
        "## 边界",
        "",
        "- 评估标签来自 strict LLM，不是人工金标；误杀/漏放需要人工复核。",
        "- 本实验不跑 A6、不改生产开关；prompt 不输出 event_type，只输出 keep/drop。",
        "- 如果误杀率高，优先调整“混合标题保留”规则，不要加事件词表。",
        "",
    ])
    (args.out_dir / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    summary = {
        "total": total, "kept": kept, "dropped": dropped,
        "boards_before": len(board_before), "boards_after": len(board_after),
        "hi_before": len(hi_before), "hi_after": len(hi_after),
        "dropped_price_action": len(dropped_price),
        "false_drop_catalyst": len(false_drop),
        "false_keep_price_action": len(false_keep),
        "by_type": by_type,
        "batches": len(batches),
        "batch_status": [{"index": r["index"], "status": r["status"], "missing": r["missing"]} for r in batch_results],
    }
    (args.out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print((args.out_dir / "REPORT.md").resolve())
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
