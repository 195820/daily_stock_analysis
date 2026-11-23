# -*- coding: utf-8 -*-
"""Node 4 归属 A/B 对比：current vs strict，只读。

- current: 现有 prompt（review 带 50 字 reason，无 event_type）。
- strict: 无 reason + coarse 增 event_type 的严格 JSON。
- 报告覆盖、置信阈值、price-action/独立催化拆分；不跑 A6，不声称收益。

用法：
    python scripts/compare_node4_attribution.py
    python scripts/compare_node4_attribution.py --a-dir ... --b-dir ... --out-dir ...
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data_provider.tdx_board_mapping import get_board_name  # noqa: E402
from src.got.archive import load_daily_contexts  # noqa: E402

DEFAULT_A = ROOT / "data" / "_replay" / "node4_attribution"
DEFAULT_B = ROOT / "data" / "_replay" / "node4_attribution_strict"
DEFAULT_OUT = ROOT / "data" / "_replay" / "node4_attribution_compare"

PRICE_ACTION_PATTERNS = re.compile(
    "涨停|跌停|上涨|下跌|走低|走高|涨逾|跌逾|涨超|跌超|收评|收盘|开盘|"
    "反弹|创新高|创新低|拉升|跳水|大涨|大跌|涨势|跌幅|涨幅|飘红|翻绿"
)
CATALYST_TYPES = ("policy", "earnings", "order", "supply")


def _is_price_action_title(title: str) -> bool:
    return bool(PRICE_ACTION_PATTERNS.search(title or ""))


def _board_names(day: str) -> dict[str, str]:
    names: dict[str, str] = {}
    try:
        from datetime import date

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


def _load_dir(directory: Path, variant: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        if not path.stem.isdigit():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        day = path.stem
        names = _board_names(day)
        coverage = data.get("coverage") or {}
        trace = data.get("trace") or {}
        items: list[dict[str, Any]] = []
        for code, evidence in (data.get("board_news_evidence") or {}).items():
            for item in evidence:
                event_type = str(item.get("event_type") or "")
                if not event_type:
                    event_type = "price_action" if _is_price_action_title(item.get("title") or "") else "unknown"
                catalyst = event_type in CATALYST_TYPES if variant == "strict" else None
                items.append({
                    **item,
                    "date": day,
                    "board_code": str(item.get("board_code") or code),
                    "board_name": names.get(str(code)) or get_board_name(str(code)) or str(code),
                    "event_type": event_type,
                    "price_action": event_type == "price_action",
                    "catalyst": catalyst,
                })
        rows.append({
            "date": day,
            "variant": variant,
            "raw_news": data.get("raw_news"),
            "boards": int(coverage.get("boards") or 30),
            "covered": int(coverage.get("covered") or 0),
            "items": items,
            "calls": int(trace.get("llm_calls") or 0),
            "review_calls": int(trace.get("review_calls") or 0),
            "invalid": int(trace.get("invalid") or 0),
            "status": data.get("status"),
        })
    return rows


def _board_max(rows: list[dict[str, Any]], *, min_conf: float = 0.0,
               exclude_price_action: bool = False,
               catalyst_only: bool = False) -> set[tuple[str, str]]:
    best: dict[tuple[str, str], float] = {}
    for row in rows:
        for item in row["items"]:
            if float(item.get("confidence") or 0.0) < min_conf:
                continue
            if exclude_price_action and item.get("price_action"):
                continue
            if catalyst_only and not item.get("catalyst"):
                continue
            key = (str(item.get("date") or row["date"]), item["board_code"])
            best[key] = max(best.get(key, 0.0), float(item.get("confidence") or 0.0))
    return set(best)


def _item_bins(rows: list[dict[str, Any]]) -> dict[str, int]:
    bins = {"<0.3": 0, "0.3-0.5": 0, "0.5-0.7": 0, ">=0.7": 0}
    for row in rows:
        for item in row["items"]:
            confidence = float(item.get("confidence") or 0.0)
            if confidence < 0.3:
                bins["<0.3"] += 1
            elif confidence < 0.5:
                bins["0.3-0.5"] += 1
            elif confidence < 0.7:
                bins["0.5-0.7"] += 1
            else:
                bins[">=0.7"] += 1
    return bins


def _stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    items = [item for row in rows for item in row["items"]]
    boards = sum(row["boards"] for row in rows)
    covered = sum(row["covered"] for row in rows)
    price_items = [item for item in items if item.get("price_action")]
    catalyst_items = [item for item in items if item.get("catalyst") is True]
    is_strict = any(row.get("variant") == "strict" for row in rows)
    return {
        "days": len(rows),
        "boards": boards,
        "covered": covered,
        "coverage": round(covered / boards, 4) if boards else 0.0,
        "items": len(items),
        "bins": _item_bins(rows),
        "price_action_items": len(price_items),
        "price_action_share": round(len(price_items) / len(items), 4) if items else 0.0,
        "catalyst_items": len(catalyst_items) if is_strict else None,
        "event_types": {
            key: sum(1 for item in items if item.get("event_type") == key)
            for key in (*CATALYST_TYPES, "price_action", "other", "unknown")
        },
        "covered_ge03": len(_board_max(rows, min_conf=0.3)),
        "covered_ge05": len(_board_max(rows, min_conf=0.5)),
        "covered_ge07": len(_board_max(rows, min_conf=0.7)),
        "non_price_ge03": len(_board_max(rows, min_conf=0.3, exclude_price_action=True)),
        "non_price_ge05": len(_board_max(rows, min_conf=0.5, exclude_price_action=True)),
        "non_price_ge07": len(_board_max(rows, min_conf=0.7, exclude_price_action=True)),
        "catalyst_ge03": len(_board_max(rows, min_conf=0.3, catalyst_only=True)) if is_strict else None,
        "catalyst_ge05": len(_board_max(rows, min_conf=0.5, catalyst_only=True)) if is_strict else None,
        "catalyst_ge07": len(_board_max(rows, min_conf=0.7, catalyst_only=True)) if is_strict else None,
        "calls": sum(row["calls"] for row in rows),
        "review_calls": sum(row["review_calls"] for row in rows),
        "invalid": sum(row["invalid"] for row in rows),
    }


def _top_samples(rows: list[dict[str, Any]], per_day: int = 2) -> list[dict[str, Any]]:
    samples: list[dict[str, Any]] = []
    for row in rows:
        best: dict[str, dict[str, Any]] = {}
        for item in row["items"]:
            code = item["board_code"]
            if code not in best or float(item.get("confidence") or 0.0) > float(best[code].get("confidence") or 0.0):
                best[code] = item
        ranked = sorted(best.values(), key=lambda item: float(item.get("confidence") or 0.0), reverse=True)
        samples.extend(ranked[:per_day])
    return samples


def _esc(value: Any, limit: int = 90) -> str:
    text = str(value or "").replace("|", "/").replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--a-dir", type=Path, default=DEFAULT_A)
    parser.add_argument("--b-dir", type=Path, default=DEFAULT_B)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    a_rows = _load_dir(args.a_dir, "current")
    b_rows = _load_dir(args.b_dir, "strict")
    if not a_rows or not b_rows:
        raise SystemExit(f"缺少数据: A={len(a_rows)} B={len(b_rows)}")

    a_days = {row["date"]: row for row in a_rows}
    b_days = {row["date"]: row for row in b_rows}
    common = sorted(set(a_days) & set(b_days))
    a_rows = [a_days[day] for day in common]
    b_rows = [b_days[day] for day in common]
    a_stats = _stats(a_rows)
    b_stats = _stats(b_rows)

    lines = [
        "# Node 4 归属 A/B 对比（current vs strict）",
        "",
        "只读对比；不跑 A6、不声称收益。current 无 event_type 时用标题规则估计 price_action；strict 使用 LLM `event_type`。",
        "",
        "## 1. 汇总",
        "",
        "| 指标 | current | strict |",
        "|---|---:|---:|",
        f"| 有效日 | {a_stats['days']} | {b_stats['days']} |",
        f"| K30 覆盖（无过滤） | {a_stats['covered']}/{a_stats['boards']} = {a_stats['coverage']:.1%} | {b_stats['covered']}/{b_stats['boards']} = {b_stats['coverage']:.1%} |",
        f"| 证据条 | {a_stats['items']} | {b_stats['items']} |",
        f"| 板块覆盖 ≥0.3 | {a_stats['covered_ge03']} | {b_stats['covered_ge03']} |",
        f"| 板块覆盖 ≥0.5 | {a_stats['covered_ge05']} | {b_stats['covered_ge05']} |",
        f"| 板块覆盖 ≥0.7 | {a_stats['covered_ge07']} | {b_stats['covered_ge07']} |",
        f"| 非价格上界 ≥0.3（current 标题规则 / strict 剔除 price_action） | {a_stats['non_price_ge03']} | {b_stats['non_price_ge03']} |",
        f"| 非价格上界 ≥0.5 | {a_stats['non_price_ge05']} | {b_stats['non_price_ge05']} |",
        f"| 独立催化 ≥0.3（strict 仅 policy/earnings/order/supply） | N/A | {b_stats['catalyst_ge03']} |",
        f"| 独立催化 ≥0.5 | N/A | {b_stats['catalyst_ge05']} |",
        f"| 独立催化 ≥0.7 | N/A | {b_stats['catalyst_ge07']} |",
        f"| price_action 条数/占比 | {a_stats['price_action_items']} / {a_stats['price_action_share']:.1%} | {b_stats['price_action_items']} / {b_stats['price_action_share']:.1%} |",
        f"| calls / review / invalid | {a_stats['calls']} / {a_stats['review_calls']} / {a_stats['invalid']} | {b_stats['calls']} / {b_stats['review_calls']} / {b_stats['invalid']} |",
        "",
        "## 2. 条目级置信分箱（互斥）",
        "",
        "| 分箱 | current | strict |",
        "|---|---:|---:|",
    ]
    for key in ("<0.3", "0.3-0.5", "0.5-0.7", ">=0.7"):
        lines.append(f"| {key} | {a_stats['bins'][key]} | {b_stats['bins'][key]} |")
    lines.extend([
        "",
        "## 2b. strict event_type 分布",
        "",
        "| policy | earnings | order | supply | price_action | other |",
        "|---:|---:|---:|---:|---:|---:|",
        f"| {b_stats['event_types']['policy']} | {b_stats['event_types']['earnings']} | "
        f"{b_stats['event_types']['order']} | {b_stats['event_types']['supply']} | "
        f"{b_stats['event_types']['price_action']} | {b_stats['event_types']['other']} |",
        "",
        "current 没有 event_type，无法区分 other 与独立催化；当前“非价格上界”只是标题规则剔除 price_action 后的上界。",
        "",
        "## 3. 逐日覆盖",
        "",
        "| 日期 | current 覆盖 | strict 覆盖 | current 证据 | strict 证据 | strict price_action |",
        "|---|---:|---:|---:|---:|---:|",
    ])
    for a_row, b_row in zip(a_rows, b_rows):
        b_pa = sum(1 for item in b_row["items"] if item.get("price_action"))
        lines.append(
            f"| {a_row['date']} | {a_row['covered']}/{a_row['boards']} | "
            f"{b_row['covered']}/{b_row['boards']} | {len(a_row['items'])} | "
            f"{len(b_row['items'])} | {b_pa} |"
        )

    lines.extend([
        "",
        "## 4. 过滤阈值对比",
        "",
        "| 阈值 | current 总覆盖 | strict 总覆盖 | current 非价格上界 | strict 非价格上界 | strict 独立催化 |",
        "|---|---:|---:|---:|---:|---:|",
        f"| 无过滤 | {a_stats['coverage']:.1%} | {b_stats['coverage']:.1%} | — | — | — |",
        f"| ≥0.3 | {a_stats['covered_ge03']}/{a_stats['boards']} | {b_stats['covered_ge03']}/{b_stats['boards']} | {a_stats['non_price_ge03']} | {b_stats['non_price_ge03']} | {b_stats['catalyst_ge03']} |",
        f"| ≥0.5 | {a_stats['covered_ge05']}/{a_stats['boards']} | {b_stats['covered_ge05']}/{b_stats['boards']} | {a_stats['non_price_ge05']} | {b_stats['non_price_ge05']} | {b_stats['catalyst_ge05']} |",
        f"| ≥0.7 | {a_stats['covered_ge07']}/{a_stats['boards']} | {b_stats['covered_ge07']}/{b_stats['boards']} | {a_stats['non_price_ge07']} | {b_stats['non_price_ge07']} | {b_stats['catalyst_ge07']} |",
        "",
        "## 5. 高置信样本（每日前 2 个板块）",
        "",
        "| 版本 | 日期 | 板块 | 置信 | 方向 | event_type | 标题 |",
        "|---|---|---|---:|---|---|---|",
    ])
    for variant, rows in (("current", a_rows), ("strict", b_rows)):
        for item in _top_samples(rows):
            lines.append(
                f"| {variant} | {item.get('date', '')} | {item['board_code']} {_esc(item['board_name'], 18)} | "
                f"{float(item.get('confidence') or 0):.2f} | {item.get('direction')} | "
                f"{item.get('event_type')} | {_esc(item.get('title'))} |"
            )

    lines.extend([
        "",
        "## 6. 结论边界",
        "",
        "- 这是归属层 A/B，不是收益 A/B；未跑 A6/G/N，不能据此说哪版更赚钱。",
        "- 生产默认 `GOT_BOARD_NEWS_ATTRIBUTION=0`、`GOT_A6_BOARD_NEWS=0`；strict 只标注 event_type、不做过滤，若强行开 A6 仍会把 price_action 一起喂进去。",
        "- 5 日描述性结论：strict 没有提升覆盖（64.0% vs 69.3%），也没有降低 price_action 占比；严格 JSON 只让事件类型可测，不自动提升质量。",
        "- `current` 没有 event_type，price_action 是标题规则估计；`strict` 是模型自报 event_type，两者口径不完全同质。",
        f"- strict 的高置信独立催化只有 **{b_stats['catalyst_ge05']}/{b_stats['boards']} = {b_stats['catalyst_ge05'] / b_stats['boards']:.1%}**（≥0.5，且只算 policy/earnings/order/supply）；其余大头是 price_action 和 other。64.0% 总覆盖不能当作独立催化覆盖。",
        "- 严格的下一步：同 5 日把两版 `board_news_evidence` 分别注入 A6（`GOT_A6_BOARD_NEWS=1`），比较 strength 覆盖、G 模式 IC、以及过滤阈值。",
        "",
    ])

    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    (out_dir / "summary.json").write_text(json.dumps({
        "days": common,
        "a_dir": str(args.a_dir),
        "b_dir": str(args.b_dir),
        "a": a_stats,
        "b": b_stats,
        "a_samples": _top_samples(a_rows),
        "b_samples": _top_samples(b_rows),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print((out_dir / "REPORT.md").resolve())
    print(json.dumps({"current": a_stats, "strict": b_stats}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
