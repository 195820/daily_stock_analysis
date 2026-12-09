#!/usr/bin/env python
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Phase 4：Node 6 LLM 直判对照臂（匿名化 + 冻结 prompt + 同口径 top-k 超额 CI）。

回答：因子加权 + 手工闸门栈 vs LLM 直接排序，Node 6 的复杂度值不值。

设计约束（计划 Phase 4，缺一实验作废）：
1. 匿名化：只喂数值因子（strength_score 与 4 维百分位），板块名替换为 A01..A30，
   标签按日期种子打乱；不含日期、板块名、事件叙事。映射全量归档。
2. 可复算：temperature=0、prompt 版本冻结 + `sha256` 登记、响应全量归档。
3. 结构化输出：要求 JSON `{"ranking": ["Axx", ...]}`（30 项全排列）；解析失败记 invalid。
4. 成本：只喂 `_pre_rank_features` 的 K=30 短名单，一次调用给全部 30 行（listwise），
   每交易日每框架 1 次（57 日 × 3 框架 = 171 次，低于计划预算）。
5. 框架敏感性：neutral / bull / bear 三套 system 模板，差异仅一句框架提示。

口径：收益 T+1 open → T+h close；基准 = 同日全宇宙等权；日期簇 bootstrap CI95。
对照臂：`universe`（短名单内按 strength 排序）与 `inverse`（短名单内按 strength 最低）。

用法：
    python scripts/audit_node2_llm_direct.py --window 2026-08-01~2026-11-30 \
        --forward-days 5 --framings neutral,bull,bear \
        --json data/_replay/node2_llm_direct/summary.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import date_cluster_bootstrap_ci  # noqa: E402
from src.got.node2.constants import STRENGTH_FACTORS  # noqa: E402
from src.got.nodes.aggregator import AggregatorNode  # noqa: E402

from scripts.backtest_node2_v2 import (  # noqa: E402
    OhlcvCache,
    _archive_days,
    _load_json,
    _mean,
    _parse_window,
)
from scripts.backtest_node2_v2_universe import (  # noqa: E402
    DEFAULT_KS,
    OHLCV_CACHE,
    build_universe_features,
)

PROMPT_VERSION = "node2-llm-direct-v2"
SHORTLIST_K = 30
MAX_TOKENS = 1200
RETRIES = 3

SYSTEM_TEMPLATES: dict[str, str] = {
    "neutral": (
        "你是 A 股板块轮动排序评委。只依据给定的数值因子，对全部候选板块做"
        "从「未来相对收益最好」到「最差」的全排列。不要引入外部知识、行业叙事或"
        "对板块身份的猜测。输出严格 JSON：{\"ranking\": [\"A01\", ...]}，"
        "必须包含全部候选且每个只出现一次。"
    ),
    "bull": (
        "你是 A 股板块轮动排序评委。当前市场框架：进攻/上行环境，优先选择弹性"
        "与趋势延续性最好的板块。只依据给定的数值因子，对全部候选板块做"
        "从「未来相对收益最好」到「最差」的全排列。不要引入外部知识、行业叙事或"
        "对板块身份的猜测。输出严格 JSON：{\"ranking\": [\"A01\", ...]}，"
        "必须包含全部候选且每个只出现一次。"
    ),
    "bear": (
        "你是 A 股板块轮动排序评委。当前市场框架：防守/下行环境，优先选择"
        "抗跌与低波动属性最好的板块。只依据给定的数值因子，对全部候选板块做"
        "从「未来相对收益最好」到「最差」的全排列。不要引入外部知识、行业叙事或"
        "对板块身份的猜测。输出严格 JSON：{\"ranking\": [\"A01\", ...]}，"
        "必须包含全部候选且每个只出现一次。"
    ),
}

PROMPT_HASHES = {
    name: hashlib.sha256(template.encode("utf-8")).hexdigest()
    for name, template in SYSTEM_TEMPLATES.items()
}


def _build_panel(day_dir: Path, cache_payload: dict, i: int) -> Optional[dict[str, Any]]:
    """构造当日匿名面板：短名单 30 行 + 标签映射（标签按日期种子打乱）。"""
    features_all, _stats = build_universe_features(cache_payload, i, gate=False)
    if not features_all:
        return None
    node = AggregatorNode(use_mock=True)
    shortlist = node._pre_rank_features(features_all, k=SHORTLIST_K)
    if len(shortlist) < 2:
        return None

    rng = random.Random(f"{day_dir.name}:{PROMPT_VERSION}")
    rows = list(shortlist)
    rng.shuffle(rows)
    labels = [f"A{j + 1:02d}" for j in range(len(rows))]
    label_to_code = {label: row.code for label, row in zip(labels, rows)}
    code_to_label = {row.code: label for label, row in zip(labels, rows)}

    panel_rows = []
    for label, row in zip(labels, rows):
        indicators = row.indicators or {}
        panel_rows.append({
            "label": label,
            "strength_score": round(float(row.strength_score), 2),
            **{
                factor: round(float(indicators.get(factor, 0.5)), 4)
                for factor in STRENGTH_FACTORS
            },
        })
    header = "label,strength_score," + ",".join(STRENGTH_FACTORS)
    body = "\n".join(
        f"{r['label']},{r['strength_score']}," +
        ",".join(f"{r[f]:.4f}" for f in STRENGTH_FACTORS)
        for r in panel_rows
    )
    return {
        "date": day_dir.name,
        "panel_rows": panel_rows,
        "label_to_code": label_to_code,
        "code_to_label": code_to_label,
        "prompt_header": header,
        "prompt_body": body,
    }


def _build_messages(framing: str, panel: dict) -> list[dict[str, str]]:
    user = (
        f"候选板块数值因子表（{len(panel['panel_rows'])} 行，全部为同日截面百分位，"
        "越大越强）：\n"
        f"{panel['prompt_header']}\n{panel['prompt_body']}\n\n"
        f"请输出全部 {len(panel['panel_rows'])} 个 label 的排序（最好→最差），"
        "只输出 JSON，不要解释。"
    )
    return [
        {"role": "system", "content": SYSTEM_TEMPLATES[framing]},
        {"role": "user", "content": user},
    ]


def _parse_ranking(content: str, labels: list[str]) -> Optional[list[str]]:
    """解析 JSON ranking；必须是 labels 的完整排列，否则返回 None。"""
    text = (content or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.S)
        if not match:
            return None
        try:
            payload = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
    ranking = payload.get("ranking") if isinstance(payload, dict) else payload
    if not isinstance(ranking, list) or not all(isinstance(x, str) for x in ranking):
        return None
    if sorted(ranking) != sorted(labels):
        return None
    return ranking


def _call_llm(adapter: Any, messages: list[dict[str, str]]) -> dict[str, Any]:
    """调用一次 LLM（temperature=0），返回 content/usage/model/耗时；失败抛异常。"""
    started = time.time()
    response = adapter.call_text(
        messages,
        temperature=0.0,
        max_tokens=MAX_TOKENS,
        timeout=120,
    )
    return {
        "content": response.content or "",
        "usage": response.usage or {},
        "model": response.model or "",
        "elapsed_s": round(time.time() - started, 3),
        "finish_reason": response.finish_reason,
    }


def run_audit(
    *,
    window: tuple,
    forward_days: int = 5,
    framings: tuple[str, ...] = ("neutral",),
    ks: tuple[int, ...] = DEFAULT_KS,
    max_days: int = 80,
    dry_run: bool = False,
) -> dict[str, Any]:
    cache_payload = _load_json(OHLCV_CACHE) or {}
    if not cache_payload:
        raise SystemExit("缺少 board_ohlcv_cache.json")
    cache = OhlcvCache(cache_payload, forward_days=forward_days)
    dates = next(iter(cache_payload.values())).get("dates") or []
    date_index = {d: idx for idx, d in enumerate(dates)}

    summary: dict[str, Any] = {
        "prompt_version": PROMPT_VERSION,
        "prompt_hashes": PROMPT_HASHES,
        "window": f"{window[0]}~{window[1]}",
        "forward_days": forward_days,
        "shortlist_k": SHORTLIST_K,
        "temperature": 0.0,
        "framings": list(framings),
        "days": [],
        "metrics": {},
        "invalid": [],
        "notes": [
            "一次调用给全部 K=30 行（listwise）；低于计划的逐板 1700 次预算",
            "标签按日期种子打乱；映射与 prompt/响应全量归档",
            "输入只含 strength_score + STRENGTH_FACTORS 四维百分位；无名称/日期/叙事",
        ],
    }
    per_arm: dict[str, dict[int, dict[str, list]]] = {
        arm: {k: {} for k in ks}
        for arm in ("universe", "inverse", "shortlist_eq", *framings)
    }
    bench_values: list[float] = []

    archived = []
    for candidate in _archive_days(window):
        iso_candidate = datetime.strptime(candidate.name, "%Y%m%d").date().isoformat()
        idx_candidate = date_index.get(iso_candidate)
        if idx_candidate is None or idx_candidate + forward_days >= len(dates):
            continue
        archived.append(candidate)
    adapter = None
    if not dry_run:
        from src.agent.llm_adapter import LLMToolAdapter
        adapter = LLMToolAdapter()
    for day_dir in archived[-max_days:]:
        day = datetime.strptime(day_dir.name, "%Y%m%d").date()
        iso = day.isoformat()
        if iso not in date_index:
            continue
        i = date_index[iso]
        if i + forward_days >= len(dates):
            continue
        benchmark = cache.day_mean_return(day, cache.universe())
        if benchmark is None:
            continue
        panel = _build_panel(day_dir, cache_payload, i)
        if panel is None:
            continue
        labels = [row["label"] for row in panel["panel_rows"]]

        day_record: dict[str, Any] = {
            "date": day_dir.name,
            "benchmark": benchmark,
            "panel_size": len(labels),
        }

        # 短名单等权 null：任一随机 top-k 子集的期望均值 = 短名单等权均值
        shortlist_codes = list(panel["label_to_code"].values())
        shortlist_vals = [cache.forward_return(c, day) for c in shortlist_codes]
        shortlist_vals = [v for v in shortlist_vals if v is not None]
        if shortlist_vals:
            shortlist_excess = sum(shortlist_vals) / len(shortlist_vals) - benchmark
            for k in ks:
                per_arm["shortlist_eq"][k].setdefault(day_dir.name, []).append(shortlist_excess)

        # 对照臂：同一短名单内 strength 排序
        strength_by_code = {
            panel["label_to_code"][row["label"]]: float(row["strength_score"])
            for row in panel["panel_rows"]
        }
        for k in ks:
            ordered = sorted(strength_by_code, key=lambda c: (-strength_by_code[c], c))
            for arm, picked in (("universe", ordered[:k]), ("inverse", ordered[-k:])):
                vals = [cache.forward_return(c, day) for c in picked]
                vals = [v for v in vals if v is not None]
                if vals:
                    per_arm[arm][k].setdefault(day_dir.name, []).append(
                        sum(vals) / len(vals) - benchmark
                    )

        for framing in framings:
            messages = _build_messages(framing, panel)
            prompt_sha = hashlib.sha256(
                (messages[0]["content"] + "\n" + messages[1]["content"]).encode("utf-8")
            ).hexdigest()
            record = {
                "framing": framing,
                "prompt_sha256": prompt_sha,
                "system_sha256": PROMPT_HASHES[framing],
                "messages": messages,
                "panel": panel,
            }
            if dry_run:
                day_record[framing] = {
                    "prompt_sha256": prompt_sha,
                    "system_sha256": PROMPT_HASHES[framing],
                    "dry_run": True,
                }
                continue
            ranking = None
            last_error = None
            attempts: list[dict[str, Any]] = []
            for attempt in range(1, RETRIES + 1):
                try:
                    response = _call_llm(adapter, messages)
                    attempts.append({"attempt": attempt, "response": response})
                    ranking = _parse_ranking(response["content"], labels)
                    if ranking is not None:
                        break
                    last_error = "parse_failed"
                except Exception as exc:  # noqa: BLE001 — 逐次重试并归档错误
                    last_error = f"{type(exc).__name__}: {exc}"
                    attempts.append({"attempt": attempt, "error": last_error})
                    time.sleep(min(2 ** attempt, 8))
            record["attempts"] = attempts
            if attempts and "response" in attempts[-1]:
                record["response"] = attempts[-1]["response"]
            record["parsed"] = ranking is not None
            record["error"] = last_error
            day_record[framing] = {
                "prompt_sha256": prompt_sha,
                "system_sha256": PROMPT_HASHES[framing],
                "parsed": ranking is not None,
                "error": last_error,
            }
            summary["days"].append(record)
            if ranking is None:
                summary["invalid"].append({
                    "date": day_dir.name, "framing": framing, "error": last_error,
                })
                continue
            ranked_codes = [panel["label_to_code"][label] for label in ranking]
            for k in ks:
                picked = ranked_codes[:k]
                vals = [cache.forward_return(c, day) for c in picked]
                vals = [v for v in vals if v is not None]
                if vals:
                    per_arm[framing][k].setdefault(day_dir.name, []).append(
                        sum(vals) / len(vals) - benchmark
                    )

        bench_values.append(benchmark)

    summary["bench_mean"] = _mean(bench_values)
    summary["n_days"] = len(bench_values)
    for arm in per_arm:
        summary["metrics"][arm] = {}
        for k, by_date in per_arm[arm].items():
            lo, hi = date_cluster_bootstrap_ci(by_date)
            summary["metrics"][arm][f"top{k}"] = {
                "excess_mean": _mean([v for vals in by_date.values() for v in vals]),
                "excess_ci95": [lo, hi],
                "n_days": len(by_date),
            }
    return summary


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Node 2 LLM 直判对照臂（匿名 listwise）")
    parser.add_argument("--window", default="2026-08-01~2026-11-30")
    parser.add_argument("--k", default=",".join(str(k) for k in DEFAULT_KS))
    parser.add_argument("--forward-days", type=int, default=5)
    parser.add_argument("--max-days", type=int, default=80)
    parser.add_argument("--framings", default="neutral,bull,bear")
    parser.add_argument("--dry-run", action="store_true", help="只构造 prompt 与映射，不调用 LLM")
    parser.add_argument("--json", default="data/_replay/node2_llm_direct/summary.json")
    args = parser.parse_args(argv)

    ks = tuple(int(x) for x in args.k.split(",") if x.strip())
    framings = tuple(x.strip() for x in args.framings.split(",") if x.strip())
    unknown = [f for f in framings if f not in SYSTEM_TEMPLATES]
    if unknown:
        raise SystemExit(f"未知 framing: {unknown}")

    summary = run_audit(
        window=_parse_window(args.window),
        forward_days=args.forward_days,
        framings=framings,
        ks=ks,
        max_days=args.max_days,
        dry_run=args.dry_run,
    )

    bench_text = f"{summary['bench_mean']:.4%}" if summary["bench_mean"] is not None else "n/a"
    print(
        f"窗口 {summary['window']}（T+{summary['forward_days']}，{summary['n_days']} 天，"
        f"基准 {bench_text}，K={summary['shortlist_k']}，"
        f"prompt={summary['prompt_version']}）"
    )
    print(f"提示词 hash: {summary['prompt_hashes']}")
    print(f"{'arm':10s} {'k':4s} {'excess':>9s} {'CI95':>22s} {'n':>4s}")
    for arm, metrics in summary["metrics"].items():
        for key, m in metrics.items():
            lo, hi = m["excess_ci95"]
            mean_text = f"{m['excess_mean']:>9.4%}" if m["excess_mean"] is not None else f"{'n/a':>9}"
            print(
                f"{arm:10s} {key:4s} {mean_text} "
                f"[{lo:>8.4%},{hi:>8.4%}] {m['n_days']:>4d}"
            )
    if summary["invalid"]:
        print(f"无效响应 {len(summary['invalid'])} 条（已归档，未计入臂）")
    out = Path(args.json)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
