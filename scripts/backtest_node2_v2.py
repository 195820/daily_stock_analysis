# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Node 2 v2 离线回测（确定性路径）：lane/短名单/主线分组 → top-k 前向收益。

证据边界（计划 §9.4）：
- 只回放**确定性**部分：`_pre_rank_features` / `_build_groups_from_features` /
  `lane_hint` / `tier_hint`；A6 glue 用归档 `agent_glue.json` 中可对齐的 strength，
  对不齐的候选按 `strength_score` 走确定性 fallback 并单独计数。
- 归档不保存全量 analyzed 板块的原始 K 线/成分/宽度/资金流，因此「覆盖」只对
  `board_ohlcv_cache`（358 板块）与归档 lookups 的交集成效，不伪造缺失板块。

用法：
    python scripts/backtest_node2_v2.py --window 2026-08-01~2026-11-30 \
        --point-in-time close_after_1500 --json out/node2_v2_backtest.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import date_cluster_bootstrap_ci  # noqa: E402
from src.got.node2.legacy_v1 import is_v1_payload, sector_context_from_v1  # noqa: E402
from src.got.nodes.aggregator import AggregatorNode  # noqa: E402
from src.got.schemas import SectorContext  # noqa: E402

ARCHIVE_ROOT = ROOT / "data" / "got_daily"
OHLCV_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
DEFAULT_KS = (1, 3, 5)
FORWARD_DAYS = 5


# ── 归档读取 ────────────────────────────────────────────────────────────

def _load_json(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _parse_window(text: str) -> tuple[date, date]:
    if "~" in text:
        lo, hi = text.split("~", 1)
    else:
        lo = hi = text
    return datetime.strptime(lo.strip(), "%Y-%m-%d").date(), datetime.strptime(hi.strip(), "%Y-%m-%d").date()


def _archive_days(window: tuple[date, date]) -> list[Path]:
    lo, hi = window
    days: list[Path] = []
    for path in sorted(ARCHIVE_ROOT.iterdir()):
        if not path.is_dir() or not path.name.isdigit():
            continue
        try:
            day = datetime.strptime(path.name, "%Y%m%d").date()
        except ValueError:
            continue
        if not (lo <= day <= hi):
            continue
        if not (path / "sector.json").exists():
            continue
        days.append(path)
    return days


def load_sector_context(day_dir: Path) -> Optional[SectorContext]:
    raw = _load_json(day_dir / "sector.json")
    if not raw:
        return None
    if is_v1_payload(raw):
        return sector_context_from_v1(raw)
    try:
        return SectorContext.model_validate(raw)
    except Exception:  # noqa: BLE001
        return None


# ── 前向收益 ────────────────────────────────────────────────────────────

class OhlcvCache:
    def __init__(self, payload: dict[str, dict], forward_days: int = FORWARD_DAYS) -> None:
        self.forward_days = forward_days
        self._payload = payload
        self._index = {
            code: {d: i for i, d in enumerate(entry.get("dates") or [])}
            for code, entry in payload.items()
        }

    def forward_return(self, code: str, day: date) -> Optional[float]:
        """T+1 开盘 → T+`forward_days` 收盘 收益（缺任一端 → None，不插值）。"""
        entry = self._payload.get(code)
        if not entry:
            return None
        dates = entry.get("dates") or []
        idx = self._index[code]
        iso = day.isoformat()
        if iso not in idx:
            return None
        i = idx[iso]
        enter_i = i + 1
        exit_i = i + self.forward_days
        if exit_i >= len(dates):
            return None
        opens = entry.get("open") or []
        closes = entry.get("close") or []
        entry_px = opens[enter_i] if enter_i < len(opens) else None
        exit_px = closes[exit_i] if exit_i < len(closes) else None
        if not entry_px or exit_px is None or entry_px <= 0:
            return None
        return exit_px / entry_px - 1.0

    def universe(self) -> set[str]:
        return set(self._payload)

    def day_mean_return(self, day: date, codes: set[str]) -> Optional[float]:
        values = [r for c in codes if (r := self.forward_return(c, day)) is not None]
        return sum(values) / len(values) if values else None


# ── 选择逻辑（确定性路径 + 可选 glue 对齐）─────────────────────────────

def _glue_strength_map(day_dir: Path) -> dict[str, float]:
    glue = _load_json(day_dir / "agent_glue.json") or {}
    out: dict[str, float] = {}
    for item in glue.get("strengths") or []:
        code = str(item.get("board_code") or "")
        try:
            out[code] = float(item.get("strength"))
        except (TypeError, ValueError):
            continue
    return out


def select_topk(
    node: AggregatorNode,
    ctx: SectorContext,
    cache: OhlcvCache,
    *,
    k: int,
    glue_map: dict[str, float],
    use_glue: bool,
) -> tuple[list[tuple[str, float]], dict[str, int]]:
    """短名单 → composite 排序 → top-k（返回 [(code, composite)] + 统计）。"""
    features = [f for f in (ctx.features or []) if f.code in cache.universe()]
    shortlist = node._pre_rank_features(features)
    stats = {"shortlist": len(shortlist), "glue_aligned": 0, "fallback": 0}
    scored: list[tuple[str, float]] = []
    for detail in shortlist:
        base = float(detail.strength_score)
        if use_glue and detail.code in glue_map:
            base = glue_map[detail.code] * 100.0
            stats["glue_aligned"] += 1
        else:
            stats["fallback"] += 1
        weight = 1.0
        if detail.lifecycle is not None:
            try:
                weight = float(detail.lifecycle.time_weight or 1.0)
            except (TypeError, ValueError):
                weight = 1.0
        scored.append((detail.code, base * weight))
    scored.sort(key=lambda row: (-row[1], row[0]))
    return scored[:k], stats


def v1_selection(ctx: SectorContext, features_all: list, cache: OhlcvCache, k: int) -> list[tuple[str, float]]:
    """v1 基线：归档桶成员（projection 保留车道）按 strength 排序取 top-k。"""
    candidates = [
        f for f in features_all
        if f.lane_hint in ("mainline", "launch", "ambush") and f.code in cache.universe()
    ]
    ranked = sorted(candidates, key=lambda f: (-float(f.strength_score), f.code))
    return [(f.code, float(f.strength_score)) for f in ranked[:k]]


# ── 统计 ────────────────────────────────────────────────────────────────

def _rank(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    for pos, i in enumerate(order):
        ranks[i] = float(pos + 1)
    return ranks


def spearman(xs: list[float], ys: list[float]) -> Optional[float]:
    if len(xs) < 3 or len(xs) != len(ys):
        return None
    rx, ry = _rank(xs), _rank(ys)
    n = len(rx)
    mx, my = sum(rx) / n, sum(ry) / n
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if dx == 0 or dy == 0:
        return None
    return cov / (dx * dy)


def _mean(values: list[float]) -> Optional[float]:
    return sum(values) / len(values) if values else None


# ── 主流程 ──────────────────────────────────────────────────────────────

def run_backtest(
    *,
    window: tuple[date, date],
    point_in_time: str,
    ks: tuple[int, ...] = DEFAULT_KS,
    use_glue: bool = True,
    max_days: int = 80,
) -> dict[str, Any]:
    cache = OhlcvCache(_load_json(OHLCV_CACHE) or {})
    if not cache.universe():
        raise SystemExit("缺少 board_ohlcv_cache.json，无法计算前向收益")
    node = AggregatorNode(use_mock=True)

    days = _archive_days(window)[-max_days:]
    per_k: dict[int, dict[str, Any]] = {
        k: {"excess_by_date": {}, "abs": [], "excess": [], "wins": [], "coverage": [],
            "ic": [], "v1_excess_by_date": {}, "paired_diff": []}
        for k in ks
    }
    day_records: list[dict[str, Any]] = []
    universe_day_mean: dict[str, float] = {}

    for day_dir in days:
        ctx = load_sector_context(day_dir)
        if ctx is None or not ctx.features:
            continue
        day = datetime.strptime(day_dir.name, "%Y%m%d").date()
        benchmark = cache.day_mean_return(day, cache.universe())
        if benchmark is None:
            continue
        universe_day_mean[day_dir.name] = benchmark
        glue_map = _glue_strength_map(day_dir) if use_glue else {}

        record: dict[str, Any] = {
            "date": day_dir.name,
            "features": len(ctx.features),
            "candidate_universe": len(ctx.candidate_universe or []),
            "benchmark": round(benchmark, 6),
            "schema_version": ctx.schema_version,
        }
        for k in ks:
            picked, stats = select_topk(
                node, ctx, cache, k=k, glue_map=glue_map, use_glue=use_glue,
            )
            bucket = per_k[k]
            returns = [
                cache.forward_return(code, day) for code, _score in picked
            ]
            valid = [r for r in returns if r is not None]
            bucket["coverage"].append(len(valid) / len(picked) if picked else 0.0)
            if valid:
                avg = sum(valid) / len(valid)
                excess = avg - benchmark
                bucket["abs"].append(avg)
                bucket["excess"].append(excess)
                bucket["wins"].append(1.0 if excess > 0 else 0.0)
                bucket["excess_by_date"].setdefault(day_dir.name, []).append(excess)
            # 日 rank IC：短名单 composite vs 前向收益
            shortlist = [f for f in (ctx.features or []) if f.code in cache.universe()]
            shortlist = node._pre_rank_features(shortlist)
            ranked_scores: list[float] = []
            ranked_returns: list[float] = []
            for detail in shortlist:
                r = cache.forward_return(detail.code, day)
                if r is None:
                    continue
                score = detail.strength_score
                if use_glue and detail.code in glue_map:
                    score = glue_map[detail.code] * 100.0
                ranked_scores.append(float(score))
                ranked_returns.append(r)
            ic = spearman(ranked_scores, ranked_returns)
            if ic is not None:
                bucket["ic"].append(ic)

            # v1 对照（同 k、同 metric）
            v1_picked = v1_selection(ctx, ctx.features or [], cache, k)
            v1_returns = [cache.forward_return(code, day) for code, _ in v1_picked]
            v1_valid = [r for r in v1_returns if r is not None]
            if v1_valid:
                v1_excess = sum(v1_valid) / len(v1_valid) - benchmark
                bucket["v1_excess_by_date"].setdefault(day_dir.name, []).append(v1_excess)
                if valid:
                    bucket["paired_diff"].append((sum(valid) / len(valid) - benchmark) - v1_excess)
            record[f"top{k}"] = {
                "codes": [code for code, _ in picked],
                "glue_aligned": stats["glue_aligned"],
                "fallback": stats["fallback"],
                "excess": round(sum(valid) / len(valid) - benchmark, 6) if valid else None,
            }
        day_records.append(record)

    summary: dict[str, Any] = {
        "window": f"{window[0]}~{window[1]}",
        "point_in_time": point_in_time,
        "days": len(day_records),
        "use_glue": use_glue,
        "metrics": {},
    }
    for k, bucket in per_k.items():
        lo, hi = date_cluster_bootstrap_ci(bucket["excess_by_date"])
        summary["metrics"][f"top{k}"] = {
            "abs_mean": _mean(bucket["abs"]),
            "excess_mean": _mean(bucket["excess"]),
            "excess_ci95": [lo, hi],
            "win_rate": _mean(bucket["wins"]),
            "coverage": _mean(bucket["coverage"]),
            "rank_ic_mean": _mean(bucket["ic"]),
            "v1_excess_mean": _mean([
                sum(v) / len(v) for v in bucket["v1_excess_by_date"].values() if v
            ]),
            "paired_diff_mean": _mean(bucket["paired_diff"]),
            "n_days": len(bucket["excess_by_date"]),
        }
    summary["days_detail"] = day_records
    return summary


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 v2 离线回测（确定性路径）")
    parser.add_argument(
        "--window", default="2026-08-01~2026-11-30",
        help="归档窗口 YYYY-MM-DD~YYYY-MM-DD",
    )
    parser.add_argument(
        "--point-in-time", default="close_after_1500",
        help="口径标记（board_ohlcv_cache 为日线；入场取 T+1 开盘，止盈取 T+5 收盘）",
    )
    parser.add_argument("--k", default=",".join(str(k) for k in DEFAULT_KS))
    parser.add_argument("--no-glue", action="store_true", help="只用 strength_score（关闭 glue 对齐）")
    parser.add_argument("--max-days", type=int, default=80)
    parser.add_argument("--json", default="", help="结果输出路径")
    args = parser.parse_args(argv)

    ks = tuple(int(x) for x in args.k.split(",") if x.strip())
    summary = run_backtest(
        window=_parse_window(args.window),
        point_in_time=args.point_in_time,
        ks=ks,
        use_glue=not args.no_glue,
        max_days=args.max_days,
    )

    print(f"窗口 {summary['window']}（{summary['days']} 个归档日，glue={summary['use_glue']}）")
    for key, m in summary["metrics"].items():
        print(
            f"{key}: abs={m['abs_mean']:.4%} excess={m['excess_mean']:.4%} "
            f"CI95=[{m['excess_ci95'][0]:.4%}, {m['excess_ci95'][1]:.4%}] "
            f"win={m['win_rate']:.1%} coverage={m['coverage']:.1%} "
            f"IC={m['rank_ic_mean']:.3f} v1={m['v1_excess_mean']:.4%} "
            f"Δ(v2-v1)={m['paired_diff_mean']:.4%} n={m['n_days']}"
        )

    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
