#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Node 6 v4 否决与折叠离线审计（B 段门禁 2，零生产写入）。

预注册：`docs/got/archive/node2_node6/GOT_NODE6_V4_RECALL_PREREGISTRATION_20261202.md`

口径（冻结，第二轮）：
  1. 并集层与 A 段完全一致（LLM relations 缓存 ∪ T2 资金 Z-Score），B 段不调 LLM。
  2. 顺序固定：并集 → `apply_vetoes`（四键）→ `fold_to_cap(60, family_cap=2)`。
  3. 基线（无 overheat 否决）active={"stale","invalid_data","negative_catalyst"}；
     扫描 `ma60_bias` 截面分位阈值 0.80/0.85/0.90（前 20%/15%/10% 高位），
     取「Recall@Cap60 下降 ≤ 1pp」的最大分位。
  4. 精评去留（B2）：folded 池内 tie_rate / top15_excess / rank_ic 决定 rules vs llm；
     另记录固定的 `r_score ≥ 0.35` actionable 切点的超额（`actionable_excess`），仅记录。
  5. 案例日 2026-08-12 不计入任何均值，单独留痕。

只写 `data/_replay/**`，不触碰生产归档。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_full_sample_factor_panel import _load_data  # noqa: E402
from scripts.audit_node6_v4_recall import (  # noqa: E402
    CASE_DATE,
    DEFAULT_RELATIONS_DIR,
    _load_ohlcv,
    _mean,
    _relations_cache_path,
    build_case_0812,
    features_payload,
    load_contexts,
    load_evidence_days,
    load_flow_history,
    sector_flow_of,
)
from src.got.node6.recall import (  # noqa: E402
    VETO_KEYS,
    Row,
    apply_vetoes,
    build_rows,
    build_universe,
    compute_recalls,
    fold_to_cap,
    ma60_bias_pct,
    t2_zscore_nominees,
)

DEFAULT_OUT = ROOT / "data" / "_replay" / "node6_v4_veto.json"
PREREG_PATH = ROOT / "docs" / "got" / "archive" / "node2_node6" / "GOT_NODE6_V4_RECALL_PREREGISTRATION_20261202.md"

#: 基线（不含 extreme_overheat）
BASELINE_VETO_KEYS: tuple[str, ...] = ("stale", "invalid_data", "negative_catalyst")

#: extreme_overheat 的 `ma60_bias` 截面分位扫描阈值（> 阈值即否决）
OVERHEAT_PCT_LIMITS: tuple[float, ...] = (0.80, 0.85, 0.90)
FALLBACK_OVERHEAT_PCT_LIMIT = 0.85
MAX_RECALL_DROP = 0.01

#: actionable 准入固定切点（B2 用 rank_ic 校验该切点是否可用，不扫参）
ACTIONABLE_R_THRESHOLD = 0.35


# ----------------------------------------------------------------------
# 关系缓存 / U 列
# ----------------------------------------------------------------------
def load_relations_cache(iso: str, relations_dir: Path) -> tuple[list[dict], str]:
    """读 A 段落盘的每日 relations 缓存；缺失/损坏 → ([], "missing_cache")，绝不调 LLM。"""
    path = _relations_cache_path(relations_dir, iso)
    if not path.exists():
        return [], "missing_cache"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], "missing_cache"
    if str(payload.get("date") or "") != iso:
        return [], "missing_cache"
    relations = [rel for rel in (payload.get("relations") or []) if isinstance(rel, dict)]
    return relations, str(payload.get("llm_status") or "missing_cache")


def _relation_conf(rel: dict) -> float:
    try:
        return float(rel.get("confidence") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def u_by_code(iso: str, dates: np.ndarray, codes: np.ndarray, u: np.ndarray) -> dict[str, float]:
    """当日 code → U（`(ret5 - bench) / (vol20·√N)`），只保留有限值。"""
    out: dict[str, float] = {}
    for idx in np.flatnonzero(dates == iso).tolist():
        code = str(codes[idx])
        value = float(u[idx])
        if code in out or not np.isfinite(value):
            continue
        out[code] = value
    return out


# ----------------------------------------------------------------------
# B2 排序区分度
# ----------------------------------------------------------------------
def _spearman(xs: list[float], ys: list[float]) -> Optional[float]:
    try:
        from scipy.stats import spearmanr

        result = spearmanr(xs, ys)
        rho = getattr(result, "statistic", None)
        if rho is None:
            rho = result[0]
        rho = float(rho)
    except (ImportError, TypeError, ValueError):
        return None
    return rho if np.isfinite(rho) else None


def final_metrics(folded: list[Row], u_map: dict[str, float]) -> dict[str, Any]:
    """folded 池内：tie_rate / top15_excess / rank_ic。

    `folded` 已按 `(-r_score, -len(sources), code)` 排序，因此前 15 行即 top15 by r_score。
    """
    n_pool = len(folded)

    tie_rate: Optional[float] = None
    if n_pool:
        top_score = max(row.r_score for row in folded)
        ties = sum(1 for row in folded if row.r_score == top_score)
        tie_rate = ties / float(n_pool)

    ordered = [row for row in folded if row.code in u_map]
    top15_excess: Optional[float] = None
    if len(ordered) >= 15:
        all_u = [u_map[row.code] for row in ordered]
        top15_u = [u_map[row.code] for row in ordered[:15]]
        top15_excess = float(np.mean(top15_u)) - float(np.mean(all_u))

    rank_ic: Optional[float] = None
    if len(ordered) >= 10:
        rank_ic = _spearman([row.r_score for row in ordered], [u_map[row.code] for row in ordered])

    # B2：固定切点 r_score >= 0.35 的 actionable 池 vs watch 池前向 U 超额（仅记录）
    actionable_u = [u_map[row.code] for row in ordered if row.r_score >= ACTIONABLE_R_THRESHOLD]
    watch_u = [u_map[row.code] for row in ordered if row.r_score < ACTIONABLE_R_THRESHOLD]
    actionable_excess: Optional[float] = None
    if actionable_u and watch_u:
        actionable_excess = float(np.mean(actionable_u) - np.mean(watch_u))

    return {
        "n_final": n_pool,
        "n_u_valid": len(ordered),
        "tie_rate": tie_rate,
        "top15_excess": top15_excess,
        "rank_ic": rank_ic,
        "n_actionable": len(actionable_u),
        "actionable_excess": actionable_excess,
    }


# ----------------------------------------------------------------------
# 单日
# ----------------------------------------------------------------------
def run_day(
    iso: str,
    *,
    args: argparse.Namespace,
    universe: dict[str, dict],
    ohlcv: dict[str, dict],
    labels: set[str],
    relations_dir: Path,
    flow_hist: dict[str, dict[str, float]],
    resolver,
) -> tuple[dict[str, Any], dict[str, list[Row]], bool]:
    """跑一日：基线 + 三档 overheat 分位扫描；返回 (记录, {limit_key: folded}, t2_abs)。"""
    sector, capital, _news, _sentiment, _unified = load_contexts(iso)
    features, features_by_code = features_payload(sector)
    sector_flow = sector_flow_of(capital)

    relations, llm_status = load_relations_cache(iso, relations_dir)

    today_flow = sector_flow.get("sector_flow_all") or {}
    history = [
        flow_hist[day] for day in sorted(flow_hist) if day < iso
    ][-max(int(args.z_window), 1):]
    t2_scores, t2_counters = t2_zscore_nominees(
        today_flow,
        history,
        universe,
        top_k=args.t2_top_k,
        window=args.z_window,
        min_obs=args.z_min_obs,
        resolver=resolver,
    )
    t2_mode = str(t2_counters.get("t2_mode") or "")
    t2_abs = t2_mode == "abs"

    llm_set = {
        str(rel.get("board_code"))
        for rel in relations
        if str(rel.get("board_code")) in universe
        and _relation_conf(rel) >= args.min_conf
        and rel.get("direction") != "negative"
    }
    t2_set = set(t2_scores)

    sources_by_code: dict[str, list[str]] = {}
    for route, route_codes in (("llm", llm_set), ("t2", t2_set)):
        for code in sorted(route_codes):
            sources_by_code.setdefault(code, []).append(route)

    rows = build_rows(
        universe,
        sources_by_code,
        {},
        relations,
        features,
        t2_scores=t2_scores,
        t2_mode=t2_mode,
    )

    overheat_pct = ma60_bias_pct(ohlcv, iso)

    # 基线：无 extreme_overheat 否决
    base_kept, base_veto, _base_keys = apply_vetoes(
        rows,
        universe,
        ohlcv,
        iso,
        relations,
        active=set(BASELINE_VETO_KEYS),
        features_by_code=features_by_code,
    )
    base_folded, _base_fold = fold_to_cap(base_kept, cap=args.cap, family_cap=args.family_cap)
    base_recalls = compute_recalls(base_folded, rows, labels)

    sweep: dict[str, dict[str, Any]] = {}
    folded_by_limit: dict[str, list[Row]] = {}
    for limit in OVERHEAT_PCT_LIMITS:
        kept, veto_by_key, _veto_keys = apply_vetoes(
            rows,
            universe,
            ohlcv,
            iso,
            relations,
            active=set(VETO_KEYS),
            features_by_code=features_by_code,
            overheat_pct=overheat_pct,
            overheat_pct_limit=limit,
        )
        folded, _fold = fold_to_cap(kept, cap=args.cap, family_cap=args.family_cap)
        recalls = compute_recalls(folded, rows, labels)
        key = f"{limit:g}"
        folded_by_limit[key] = folded
        sweep[key] = {
            "recall_cap60": recalls.get("recall_cap60"),
            "recall_raw": recalls.get("recall_raw"),
            "n_folded": len(folded),
            "veto_by_key": dict(veto_by_key),
        }

    record: dict[str, Any] = {
        "date": iso,
        "n_universe": len(universe),
        "n_llm": len(llm_set),
        "n_t2": len(t2_set),
        "n_raw": len(rows),
        "t2_mode": t2_mode,
        "n_history_days": int(t2_counters.get("n_history_days", 0)),
        "n_flow_matched": int(t2_counters.get("n_flow_matched", 0)),
        "n_resolver_matched": int(t2_counters.get("n_resolver_matched", 0)),
        "n_overheat_pct_defined": len(overheat_pct),
        "n_vetoed_baseline": len(rows) - len(base_kept),
        "veto_by_key_baseline": dict(base_veto),
        "baseline_recall_cap60": base_recalls.get("recall_cap60"),
        "baseline_recall_raw": base_recalls.get("recall_raw"),
        "n_baseline_folded": len(base_folded),
        "sweep": sweep,
        "llm_status": llm_status,
        "n_relations": len(relations),
        "capital_fallback": bool(t2_abs),
    }
    return record, folded_by_limit, bool(t2_abs)


# ----------------------------------------------------------------------
# 汇总
# ----------------------------------------------------------------------
def sweep_totals(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """三档 overheat 分位的均值与否决键总量（已排除案例日）。"""
    main_days = [rec for rec in records if rec["date"] != CASE_DATE]
    out: dict[str, dict[str, Any]] = {}
    for limit in OVERHEAT_PCT_LIMITS:
        key = f"{limit:g}"
        recalls: list[Optional[float]] = []
        drops: list[float] = []
        totals: Counter[str] = Counter()
        for rec in main_days:
            item = rec["sweep"].get(key) or {}
            recall = item.get("recall_cap60")
            base = rec.get("baseline_recall_cap60")
            recalls.append(recall)
            if recall is not None and base is not None:
                drops.append(float(base) - float(recall))
            for veto_key, count in (item.get("veto_by_key") or {}).items():
                totals[str(veto_key)] += int(count)
        out[key] = {
            "recall_cap60": _mean(recalls),
            "drop_vs_baseline": float(np.mean(drops)) if drops else None,
            "veto_by_key": dict(totals),
        }
    return out


def choose_overheat_pct_limit(totals: dict[str, dict[str, Any]]) -> Optional[float]:
    """下降 ≤ 1pp 的最大分位阈值；全部超出则 None。"""
    eligible: list[float] = []
    for limit in OVERHEAT_PCT_LIMITS:
        drop = (totals.get(f"{limit:g}") or {}).get("drop_vs_baseline")
        if drop is not None and float(drop) <= MAX_RECALL_DROP:
            eligible.append(limit)
    return max(eligible) if eligible else None


def summarize(
    records: list[dict[str, Any]],
    n_days: int,
    *,
    totals: dict[str, dict[str, Any]],
    chosen: Optional[float],
    final_key: str,
) -> dict[str, Any]:
    main_days = [rec for rec in records if rec["date"] != CASE_DATE]

    baseline_recall = _mean([rec.get("baseline_recall_cap60") for rec in main_days])
    final_recall = _mean([(rec.get("sweep") or {}).get(final_key, {}).get("recall_cap60") for rec in main_days])
    tie_rate = _mean([rec.get("tie_rate") for rec in main_days])
    top15_excess = _mean([rec.get("top15_excess") for rec in main_days])
    rank_ic = _mean([rec.get("rank_ic") for rec in main_days])
    actionable_excess = _mean([rec.get("actionable_excess") for rec in main_days])
    n_actionable = _mean([rec.get("n_actionable") for rec in main_days])

    refine_mode = (
        "rules"
        if (
            tie_rate is not None
            and tie_rate < 0.30
            and top15_excess is not None
            and top15_excess > 0
            and rank_ic is not None
            and rank_ic > 0
        )
        else "llm"
    )

    status_counts = Counter(str(rec.get("llm_status") or "") for rec in records)

    return {
        "overheat_pct_sweep": totals,
        "baseline_recall_cap60": baseline_recall,
        "chosen_overheat_pct_limit": chosen,
        "final_recall_cap60": final_recall,
        "tie_rate_mean": tie_rate,
        "top15_excess_mean": top15_excess,
        "rank_ic_mean": rank_ic,
        "actionable_excess_mean": actionable_excess,
        "n_actionable_mean": n_actionable,
        "actionable_r_threshold": ACTIONABLE_R_THRESHOLD,
        "refine_mode": refine_mode,
        "n_days": n_days,
        "n_labeled": len(main_days),
        "llm_status_counts": dict(status_counts),
        "final_key": final_key,
    }


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Node 6 v4 veto/fold audit (offline, gate 2)")
    parser.add_argument("--cap", type=int, default=60)
    parser.add_argument("--family-cap", type=int, default=2)
    parser.add_argument("--t2-top-k", type=int, default=40)
    parser.add_argument("--z-window", type=int, default=20)
    parser.add_argument("--z-min-obs", type=int, default=15)
    parser.add_argument("--min-conf", type=float, default=0.5)
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--relations-dir", default=str(DEFAULT_RELATIONS_DIR))
    parser.add_argument("--days", type=int, default=0, help="只跑最后 N 个证据日（0=全部）")
    return parser.parse_args(argv)


def _resolve(path_text: str) -> Path:
    path = Path(path_text)
    return path if path.is_absolute() else ROOT / path


def _fmt(value: Optional[float]) -> str:
    return "None" if value is None else f"{float(value):.4f}"


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    relations_dir = _resolve(args.relations_dir)
    out_path = _resolve(args.out)

    dates, codes, _ret, _b, u, _x, _regime, panel_days = _load_data()
    label_by_date = {
        str(day["date"]): {str(codes[i]) for i in day["y_set"]}
        for day in panel_days
    }

    evidence_days = load_evidence_days(set(label_by_date))
    if args.days and args.days > 0:
        evidence_days = evidence_days[-int(args.days):]

    ohlcv = _load_ohlcv()
    universe = build_universe(ohlcv)
    flow_hist = load_flow_history()
    try:
        from src.services.board_name_resolver import get_board_name_resolver

        resolver = get_board_name_resolver()
    except Exception as exc:  # noqa: BLE001 — 别名文件缺失不得阻断审计
        print(f"[warn] BoardNameResolver 不可用（resolver=None）: {exc}", flush=True)
        resolver = None

    records: list[dict[str, Any]] = []
    folded_state: dict[str, dict[str, list[Row]]] = {}
    capital_fallback_state: dict[str, bool] = {}
    u_state: dict[str, dict[str, float]] = {}

    for iso in evidence_days:
        record, folded_by_limit, capital_fallback = run_day(
            iso,
            args=args,
            universe=universe,
            ohlcv=ohlcv,
            labels=label_by_date.get(iso, set()),
            relations_dir=relations_dir,
            flow_hist=flow_hist,
            resolver=resolver,
        )
        records.append(record)
        folded_state[iso] = folded_by_limit
        capital_fallback_state[iso] = capital_fallback
        u_state[iso] = u_by_code(iso, dates, codes, u)

    totals = sweep_totals(records)
    chosen = choose_overheat_pct_limit(totals)
    final_key = f"{(chosen if chosen is not None else FALLBACK_OVERHEAT_PCT_LIMIT):g}"

    # 用选定的 overheat 阈值定稿每日最终池，并计算 B2 指标
    for record in records:
        iso = record["date"]
        folded = folded_state[iso].get(final_key, [])
        record["final_overheat_pct_limit"] = float(final_key)
        record["final_recall_cap60"] = (record["sweep"].get(final_key) or {}).get("recall_cap60")
        record.update(final_metrics(folded, u_state[iso]))

    summary = summarize(
        records,
        len(evidence_days),
        totals=totals,
        chosen=chosen,
        final_key=final_key,
    )

    case_folded = folded_state.get(CASE_DATE, {}).get(final_key, [])
    case_0812 = (
        build_case_0812(case_folded, capital_fallback_state.get(CASE_DATE, False))
        if CASE_DATE in folded_state
        else None
    )

    payload = {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "prereg": str(PREREG_PATH.relative_to(ROOT)),
            "relations_dir": str(relations_dir),
            "cap": int(args.cap),
            "family_cap": int(args.family_cap),
            "min_conf": float(args.min_conf),
            "t2_top_k": int(args.t2_top_k),
            "z_window": int(args.z_window),
            "z_min_obs": int(args.z_min_obs),
            "n_evidence_days": len(evidence_days),
            "overheat_pct_limits": list(OVERHEAT_PCT_LIMITS),
            "baseline_active": list(BASELINE_VETO_KEYS),
            "veto_keys": list(VETO_KEYS),
            "actionable_r_threshold": ACTIONABLE_R_THRESHOLD,
            "case_date": CASE_DATE,
            "resolver": "ok" if resolver is not None else "unavailable",
            "n_flow_history_days": len(flow_hist),
        },
        "overheat_pct_sweep": summary["overheat_pct_sweep"],
        "baseline_recall_cap60": summary["baseline_recall_cap60"],
        "chosen_overheat_pct_limit": summary["chosen_overheat_pct_limit"],
        "final_recall_cap60": summary["final_recall_cap60"],
        "tie_rate_mean": summary["tie_rate_mean"],
        "top15_excess_mean": summary["top15_excess_mean"],
        "rank_ic_mean": summary["rank_ic_mean"],
        "actionable_excess_mean": summary["actionable_excess_mean"],
        "n_actionable_mean": summary["n_actionable_mean"],
        "actionable_r_threshold": summary["actionable_r_threshold"],
        "refine_mode": summary["refine_mode"],
        "n_days": summary["n_days"],
        "n_labeled": summary["n_labeled"],
        "llm_status_counts": summary["llm_status_counts"],
        "days": records,
        "case_0812": case_0812,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    chosen_text = (
        f"{summary['chosen_overheat_pct_limit']:g}"
        if summary["chosen_overheat_pct_limit"] is not None
        else "None"
    )
    print(
        "B: chosen_overheat_pct_limit={chosen} baseline_recall={base} final_recall={final} "
        "tie_rate={tie} top15_excess={top15} rank_ic={ic} actionable_excess={act} "
        "-> refine_mode={mode}".format(
            chosen=chosen_text,
            base=_fmt(summary["baseline_recall_cap60"]),
            final=_fmt(summary["final_recall_cap60"]),
            tie=_fmt(summary["tie_rate_mean"]),
            top15=_fmt(summary["top15_excess_mean"]),
            ic=_fmt(summary["rank_ic_mean"]),
            act=_fmt(summary["actionable_excess_mean"]),
            mode=summary["refine_mode"],
        )
    )
    print(
        "B overheat pct sweep: 0.8={a} 0.85={b} 0.9={c}".format(
            a=_fmt((summary["overheat_pct_sweep"].get("0.8") or {}).get("recall_cap60")),
            b=_fmt((summary["overheat_pct_sweep"].get("0.85") or {}).get("recall_cap60")),
            c=_fmt((summary["overheat_pct_sweep"].get("0.9") or {}).get("recall_cap60")),
        )
    )
    return 0


if __name__ == "__main__":
    main()
