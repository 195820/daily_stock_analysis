# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Node 6 v3 A6 孔径现场回放（B2）：K30 ∪ 持仓上的 glue 现场重跑。

只读归档 contexts；唯一写入：
- `data/got_daily/YYYYMMDD/_replay/node6_v3_a6/agent_glue.json`（框架轨迹）
- `data/_replay/node6_v3_a6/YYYYMMDD.json`（本脚本汇总：glue + coverage + 孔径）

不写生产 `agent_glue.json`、不写 DB、不改归档。LLM 失败按状态落盘，不伪造。

用法：
    AGENT_SEMANTIC_GLUE_IN_REPLAY=true python scripts/replay_node6_v3_a6.py --days 36
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 必须在导入 aggregator 前设置（模块级常量）
os.environ["AGENT_SEMANTIC_GLUE_IN_REPLAY"] = "true"
os.environ.setdefault("GLUE_REPLAY_VARIANT", "node6_v3_a6")

from src.got.archive import load_daily_contexts  # noqa: E402
from src.got.node6.aperture import build_aperture  # noqa: E402
from src.got.node6.identity import IdentityIndex  # noqa: E402
from src.got.nodes.aggregator import AggregatorNode  # noqa: E402

ARCHIVE_ROOT = ROOT / "data" / "got_daily"
OUT_DIR = ROOT / "data" / "_replay" / "node6_v3_a6"
GLUE_REPLAY_DIR = "node6_v3_a6"


def evidence_days() -> list[date]:
    days = []
    for path in sorted(ARCHIVE_ROOT.iterdir()):
        if not path.is_dir() or not path.name.isdigit():
            continue
        if not (path / "agent_glue.json").exists() or not (path / "unified.json").exists():
            continue
        days.append(date(int(path.name[:4]), int(path.name[4:6]), int(path.name[6:])))
    return days


def aperture_for(node: AggregatorNode, sector) -> tuple[list, list[tuple[str, object, dict]]]:
    candidates = node._collect_v3_candidates(sector)
    detail_by_name = {
        name: detail for name, detail, _meta in candidates
    }
    shortlist = [
        detail_by_name[name] for name, _detail, meta in candidates
        if meta.get("selection_source") == "shortlist" and name in detail_by_name
    ]
    holdings = [
        detail_by_name[name] for name, _detail, meta in candidates
        if meta.get("selection_source") == "holdings" and name in detail_by_name
    ]
    aperture = build_aperture(shortlist, holdings)
    return aperture, candidates


def coverage_of(aperture, glue) -> tuple[float, list[str], list[str]]:
    strengths = {
        str(getattr(item, "board_code", "") or "")
        for item in (getattr(glue, "strengths", None) or [])
    }
    codes = aperture.codes
    covered = [code for code in codes if code in strengths]
    missing = [code for code in codes if code not in strengths]
    return (len(covered) / len(codes) if codes else 0.0), covered, missing


async def replay_day(node: AggregatorNode, day: date) -> dict:
    contexts = load_daily_contexts(day)
    sector = contexts.get("sector")
    capital, news = contexts.get("capital"), contexts.get("news")
    sentiment = contexts.get("sentiment")
    if not all([sector, capital, news, sentiment]):
        return {"date": day.isoformat(), "status": "missing_contexts", "coverage": 0.0}
    node._run_date = day
    node._replay_mode = True
    aperture, candidates = aperture_for(node, sector)
    if not aperture.entries:
        return {"date": day.isoformat(), "status": "empty_aperture", "coverage": 0.0}
    glue = await node._agent_semantic_glue(candidates, news, capital, sentiment)
    coverage, covered, missing = coverage_of(aperture, glue)
    return {
        "date": day.isoformat(),
        "status": getattr(glue, "status", "unknown"),
        "degraded": bool(getattr(glue, "degraded", False)),
        "warnings": list(getattr(glue, "warnings", None) or []),
        "coverage": round(coverage, 4),
        "aperture_size": len(aperture.entries),
        "aperture_codes": aperture.codes,
        "covered_codes": covered,
        "missing_codes": missing,
        "identity_boards": [board.code for board in IdentityIndex(aperture.entries).boards],
        "glue": glue.model_dump(mode="json"),
    }


async def run(days: int, only_missing: bool) -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    selected = evidence_days()
    if days > 0:
        selected = selected[-days:]
    node = AggregatorNode(use_mock=False)
    node._replay_mode = True
    written = 0
    for day in selected:
        target = OUT_DIR / f"{day.isoformat()}.json"
        if only_missing and target.exists():
            continue
        payload = await replay_day(node, day)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        written += 1
        print(
            f"{day.isoformat()} status={payload.get('status')} "
            f"coverage={payload.get('coverage')} aperture={payload.get('aperture_size', 0)}"
        )
    print(f"written {written} files -> {OUT_DIR}")
    return 0 if written or only_missing else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=36, help="最近 N 个证据日；0=全部")
    parser.add_argument("--only-missing", action="store_true", help="跳过已存在的回放文件")
    args = parser.parse_args()
    return asyncio.run(run(args.days, args.only_missing))


if __name__ == "__main__":
    raise SystemExit(main())
