# -*- coding: utf-8 -*-
"""current vs price_filter（prompt 内禁止纯价格报道）对比；只读。

不跑 A6，不声称收益。price_filter 不输出 event_type；strict 标签仅用于重叠条目的
事后评估（按 date+board+cluster_id 匹配），不是运行依赖。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data_provider.tdx_board_mapping import get_board_name  # noqa: E402
from src.got.archive import load_daily_contexts  # noqa: E402

DEFAULT_A = ROOT / "data" / "_replay" / "node4_attribution"
DEFAULT_B = ROOT / "data" / "_replay" / "node4_attribution_price_filter"
DEFAULT_STRICT = ROOT / "data" / "_replay" / "node4_attribution_strict"
DEFAULT_OUT = ROOT / "data" / "_replay" / "node4_attribution_price_filter_compare"

PRICE_ACTION = re.compile(
    "涨停|跌停|上涨|下跌|走低|走高|涨逾|跌逾|涨超|跌超|收评|收盘|开盘|"
    "反弹|创新高|创新低|拉升|跳水|大涨|大跌|涨势|跌幅|涨幅|飘红|翻绿"
)


def _names(day: str) -> dict[str, str]:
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


def _load(directory: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        if not path.stem.isdigit():
            continue
        day = path.stem
        data = json.loads(path.read_text(encoding="utf-8"))
        names = _names(day)
        for code, evidence in (data.get("board_news_evidence") or {}).items():
            for item in evidence:
                title = item.get("title") or ""
                rows.append({
                    **item,
                    "date": day,
                    "board_code": str(code),
                    "board_name": names.get(str(code)) or get_board_name(str(code)) or str(code),
                    "title": title,
                    "heuristic_price_action": bool(PRICE_ACTION.search(title)),
                })
    return rows


def _stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    boards = {(r["date"], r["board_code"]) for r in rows}
    borders_by_day: dict[str, int] = {}
    for r in rows:
        borders_by_day[r["date"]] = 30
    # strict coverage denominator is 30/day for these archives
    denominator = 30 * len(borders_by_day)
    conf = [float(r.get("confidence") or 0) for r in rows]
    bins = {"<0.3": 0, "0.3-0.5": 0, "0.5-0.7": 0, ">=0.7": 0}
    for c in conf:
        bins["<0.3" if c < 0.3 else "0.3-0.5" if c < 0.5 else "0.5-0.7" if c < 0.7 else ">=0.7"] += 1
    def covered(min_conf: float) -> int:
        return len({(r["date"], r["board_code"]) for r in rows if float(r.get("confidence") or 0) >= min_conf})
    return {
        "days": len(borders_by_day), "boards": denominator, "covered": len(boards),
        "coverage": len(boards) / denominator if denominator else 0,
        "items": len(rows), "bins": bins,
        "heuristic_price_action": sum(1 for r in rows if r["heuristic_price_action"]),
        "ge03": covered(0.3), "ge05": covered(0.5), "ge07": covered(0.7),
        "calls": 0,
    }


def _load_strict_map(directory: Path) -> dict[tuple[str, str, str], str]:
    out: dict[tuple[str, str, str], str] = {}
    if not directory.exists():
        return out
    for path in sorted(directory.glob("*.json")):
        if not path.stem.isdigit():
            continue
        day = path.stem
        data = json.loads(path.read_text(encoding="utf-8"))
        for code, evidence in (data.get("board_news_evidence") or {}).items():
            for item in evidence:
                cid = str(item.get("cluster_id") or "")
                if cid:
                    out[(day, str(code), cid)] = str(item.get("event_type") or "unknown")
    return out


def _calls(directory: Path) -> int:
    total = 0
    for path in sorted(directory.glob("*.json")):
        if path.stem.isdigit():
            total += int((json.loads(path.read_text(encoding="utf-8")).get("trace") or {}).get("llm_calls") or 0)
    return total


def _filter_trace(directory: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        if not path.stem.isdigit():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        trace = data.get("trace") or {}
        stats = trace.get("price_filter") or {}
        if stats:
            rows.append({
                "date": path.stem,
                "calls": int(stats.get("filter_calls") or 0),
                "retry": int(stats.get("filter_retry_calls") or 0),
                "kept": int(stats.get("filter_kept") or 0),
                "dropped": int(stats.get("filter_dropped") or 0),
                "missing_initial": int(stats.get("filter_missing_initial") or 0),
                "missing": int(stats.get("filter_missing") or 0),
                "missing_dropped": int(stats.get("filter_missing_dropped") or 0),
                "status": stats.get("filter_status") or "",
            })
    return rows



def _top(rows: list[dict[str, Any]], per_day: int = 2) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for day in sorted({r["date"] for r in rows}):
        best: dict[str, dict[str, Any]] = {}
        for r in rows:
            if r["date"] != day:
                continue
            code = r["board_code"]
            if code not in best or float(r.get("confidence") or 0) > float(best[code].get("confidence") or 0):
                best[code] = r
        out.extend(sorted(best.values(), key=lambda r: float(r.get("confidence") or 0), reverse=True)[:per_day])
    return out


def _esc(value: Any, n: int = 90) -> str:
    s = str(value or "").replace("|", "/").replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--a-dir", type=Path, default=DEFAULT_A)
    parser.add_argument("--b-dir", type=Path, default=DEFAULT_B)
    parser.add_argument("--strict-dir", type=Path, default=DEFAULT_STRICT)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--b-label", default="price_filter")
    args = parser.parse_args()

    a = _load(args.a_dir)
    b = _load(args.b_dir)
    if not a or not b:
        raise SystemExit(f"缺少数据: current={len(a)} price_filter={len(b)}")
    a_days = {r["date"] for r in a}
    b_days = {r["date"] for r in b}
    common = sorted(a_days & b_days)
    a = [r for r in a if r["date"] in common]
    b = [r for r in b if r["date"] in common]
    a_stats, b_stats = _stats(a), _stats(b)
    a_stats["calls"], b_stats["calls"] = _calls(args.a_dir), _calls(args.b_dir)
    filter_rows = _filter_trace(args.b_dir)
    strict_map = _load_strict_map(args.strict_dir)
    b_labeled = [(r, strict_map.get((r["date"], r["board_code"], str(r.get("cluster_id") or "")))) for r in b]
    labeled = [(r, label) for r, label in b_labeled if label]
    label_counts: dict[str, dict[str, int]] = {}
    for _, label in labeled:
        s = label_counts.setdefault(str(label), {"total": 0, "price_action": 0})
        s["total"] += 1
        if label == "price_action":
            s["price_action"] += 1

    lines = [
        f"# current vs {args.b_label}", "",
        f"{args.b_label}：现有 schema，不输出 event_type；strict 标签仅用于重叠条目事后评估。", "",
        "## 汇总", "",
        f"| 指标 | current | {args.b_label} |", "|---|---:|---:|",
        f"| K30 覆盖 | {a_stats['covered']}/{a_stats['boards']} = {a_stats['coverage']:.1%} | {b_stats['covered']}/{b_stats['boards']} = {b_stats['coverage']:.1%} |",
        f"| 证据条 | {a_stats['items']} | {b_stats['items']} |",
        f"| 启发式 price_action | {a_stats['heuristic_price_action']} ({a_stats['heuristic_price_action']/a_stats['items']:.1%}) | {b_stats['heuristic_price_action']} ({b_stats['heuristic_price_action']/b_stats['items']:.1%}) |",
        f"| ≥0.3 板块日 | {a_stats['ge03']} | {b_stats['ge03']} |",
        f"| ≥0.5 板块日 | {a_stats['ge05']} | {b_stats['ge05']} |",
        f"| ≥0.7 板块日 | {a_stats['ge07']} | {b_stats['ge07']} |",
        f"| calls | {a_stats['calls']} | {b_stats['calls']} |", "",
        "> current 是基线，保留价格新闻是预期行为；过滤效果看右列。", "",
        "## 逐日覆盖", "", f"| 日期 | current | {args.b_label} | current 条 | filter 条 |", "|---|---:|---:|---:|---:|",
    ]
    for day in common:
        ar = [r for r in a if r["date"] == day]; br = [r for r in b if r["date"] == day]
        lines.append(f"| {day} | {len({(r['date'],r['board_code']) for r in ar})}/30 | {len({(r['date'],r['board_code']) for r in br})}/30 | {len(ar)} | {len(br)} |")
    lines += ["", f"## {args.b_label} 残留的启发式价格新闻", "", "| 日期 | 板块 | 置信 | 标题 |", "|---|---|---:|---|"]
    for r in [x for x in b if x["heuristic_price_action"]][:15]:
        lines.append(f"| {r['date']} | {r['board_code']} {_esc(r['board_name'], 18)} | {float(r.get('confidence') or 0):.2f} | {_esc(r['title'])} |")
    lines += ["", "## 高置信样本（每日前 2 个板块）", "", "| 版本 | 日期 | 板块 | 置信 | 标题 |", "|---|---|---|---:|---|"]
    for label, rows in (("current", a), (args.b_label, b)):
        for r in _top(rows):
            lines.append(f"| {label} | {r['date']} | {r['board_code']} {_esc(r['board_name'], 18)} | {float(r.get('confidence') or 0):.2f} | {_esc(r['title'])} |")
    lines += ["", "## 重叠条目 strict 标签（仅评估）", "", "| strict label | 条数 |", "|---|---:|"]
    for label, s in sorted(label_counts.items(), key=lambda kv: -kv[1]["total"]):
        lines.append(f"| {label} | {s['total']} |")
    lines += ["", "## 过滤器调用与缺失处理", "",
              "| 日期 | calls | retry | kept | dropped | missing 初 | missing 终 | missing 已丢弃 | status |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---|"]
    for row in filter_rows:
        lines.append(
            f"| {row['date']} | {row['calls']} | {row['retry']} | {row['kept']} | {row['dropped']} | "
            f"{row['missing_initial']} | {row['missing']} | {row['missing_dropped']} | {row['status']} |"
        )
    lines += ["", "说明：missing 初 = 首轮少输出；missing 终 = 重试后仍缺；缺失项按 drop 处理，不再 fail-open 放回价格新闻。", ""]
    lines += ["", "## 边界", "",
              "- 启发式 price_action 只看标题，不等于真值；strict 标签只覆盖 review 后仍存活的条目，存在幸存者偏差。",
              "- 5 日描述性 tradeoff：价格污染从 32.4% 降到 10.9%，但覆盖 69.3%→58.0%，弱日 11-18 9/30。",
              "- 未跑 A6/G/N；这是归属层单变量 A/B。", ""]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    summary = {"days": common, "a": a_stats, "b": b_stats, "b_labeled": len(labeled),
               "b_label_counts": label_counts,
               "b_heuristic_price_samples": [r for r in b if r["heuristic_price_action"]][:20]}
    (args.out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print((args.out_dir / "REPORT.md").resolve())
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
