#!/usr/bin/env python
# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Node 6 v4 召回层离线审计（A 段门禁 1，零生产写入）。

预注册：`docs/got/archive/node2_node6/GOT_NODE6_V4_RECALL_PREREGISTRATION_20261202.md`

口径（冻结，第二轮）：
  1. 二路并集：LLM 全量事件归属 ∪ T2 资金提名（自身时序 Z-Score，前序观测 < 15 日
     回退当日绝对额 Top-40）；埋伏路已删除。
  2. 先否决（A 段只启用 invalid_data）后折叠 fold_to_cap(60, family_cap=2)
  3. 指标 Recall@Cap60（主）/ Recall@Raw（次）
  4. 对照：同日 ma60 Top30（`AggregatorNode._pre_rank_features` 口径）、
     等权 77 因子 Top-60（缓存于 data/_replay/node6_v4_eq77.npy）
  5. 案例日 2026-08-12 不计入 H1/H2 主统计，单独留痕

H1：recall_cap60_mean >= 0.50
H2：fold_loss_mean = mean(recall_raw - recall_cap60) <= 0.08

LLM relations 缓存优先复用第一轮（`data/_replay/node6_v4_recall/`），因为
`build_relations_prompt` / `register_evidence` / `parse_relations` 本轮零改动。

只写 data/_replay/**（JSON 结果 + 每日 relations 缓存），不触碰生产归档。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.audit_node2_full_sample_factor_panel import _load_data  # noqa: E402
from src.got.node6.recall import (  # noqa: E402
    Row,
    apply_vetoes,
    build_relations_prompt,
    build_rows,
    build_universe,
    compute_recalls,
    fold_to_cap,
    map_flows_to_codes,
    parse_relations,
    register_evidence,
    resolve_flows,
    t2_zscore_nominees,
)
from src.got.schemas import (  # noqa: E402
    CapitalContext,
    NewsContext,
    SectorContext,
    SentimentContext,
    UnifiedContext,
)

ARCHIVE_ROOT = ROOT / "data" / "got_daily"
BOARD_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
DATASET_CACHE = ROOT / "data" / "_replay" / "node2_single_ranking_dataset.npz"
DEDUP_CACHE = ROOT / "data" / "_replay" / "node2_canonical_dedup.json"
PREREG_PATH = ROOT / "docs" / "got" / "archive" / "node2_node6" / "GOT_NODE6_V4_RECALL_PREREGISTRATION_20261202.md"

DEFAULT_OUT = ROOT / "data" / "_replay" / "node6_v4_recall_r2.json"
DEFAULT_RELATIONS_DIR = ROOT / "data" / "_replay" / "node6_v4_recall_r2"
DEFAULT_RELATIONS_R1_DIR = ROOT / "data" / "_replay" / "node6_v4_recall"
DEFAULT_MISS_OUT = ROOT / "data" / "_replay" / "node6_v4_recall_r2" / "miss_report.json"
DEFAULT_EQ77_CACHE = ROOT / "data" / "_replay" / "node6_v4_eq77.npy"

CASE_DATE = "2026-08-12"
CASE_KEYWORDS = ("种业", "化肥", "煤炭", "铁路")
ARCHIVE_FILES = ("sector", "capital", "news", "sentiment", "unified")
EQ77_DROP_UNITS = frozenset({"c_reversal_5", "vwap_dev20", "breadth_price_divergence_5"})
EMPTY_COUNTERS: dict[str, int] = {
    "board_total": 0,
    "board_dropped": 0,
    "evidence_dropped": 0,
    "n_out": 0,
}


# ----------------------------------------------------------------------
# 基础 IO / 统计
# ----------------------------------------------------------------------
def _mean(values: list[Optional[float]]) -> Optional[float]:
    vals = [float(v) for v in values if v is not None]
    return float(np.mean(vals)) if vals else None


def _recall(codes: set[str], labels: set[str]) -> Optional[float]:
    if not labels:
        return None
    return len(codes & labels) / float(len(labels))


def _load_ohlcv() -> dict[str, dict]:
    return json.loads(BOARD_CACHE.read_text(encoding="utf-8"))


def load_flow_history() -> dict[str, dict[str, float]]:
    """全部归档日的 `sector_flow_all`（升序 `{iso: flow_map}`），非空才收。

    归档目录遍历走 `persistence.list_archive_dirs`（全仓唯一权威实现，自动过滤
    `_backup` / `_pre_fix` / `.tmp` / `.old`），禁止自行 iterdir()。
    """
    from src.got.persistence import list_archive_dirs

    history: dict[str, dict[str, float]] = {}
    for path in list_archive_dirs(reverse=False, base_dir=ARCHIVE_ROOT):
        try:
            payload = json.loads((path / "capital.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        evidence = payload.get("evidence") or {}
        flow = (evidence.get("sector_flow") or {}).get("sector_flow_all") or {}
        if not isinstance(flow, dict) or not flow:
            continue
        compact = path.name
        history[f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"] = {
            str(key): value for key, value in flow.items()
        }
    return history


def load_evidence_days(label_dates: set[str]) -> list[str]:
    """四 context + unified 齐全且当日有标签的归档日（升序）。"""
    if not ARCHIVE_ROOT.exists():
        return []
    out: list[str] = []
    for path in sorted(ARCHIVE_ROOT.iterdir()):
        if not path.is_dir():
            continue
        compact = path.name
        if len(compact) != 8 or not compact.isdigit():
            continue
        iso = f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"
        if iso not in label_dates:
            continue
        if all((path / f"{name}.json").exists() for name in ARCHIVE_FILES):
            out.append(iso)
    return out


def _load_sector_context(path: Path) -> SectorContext:
    """读 `sector.json`：v1 归档按 `legacy_v1.sector_context_from_v1` 只读投影。

    证据日全部是 v1 结构（无 `features` 键）；直接 `model_validate_json` 会把
    `features`/`candidate_universe` 读成空，导致家族折叠与 stale/overheat 否决静默失效。
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    from src.got.node2.legacy_v1 import is_v1_payload, sector_context_from_v1

    if is_v1_payload(raw):
        return sector_context_from_v1(raw)
    return SectorContext.model_validate(raw)


def load_contexts(iso: str) -> tuple[SectorContext, CapitalContext, NewsContext, SentimentContext, UnifiedContext]:
    base = ARCHIVE_ROOT / iso.replace("-", "")
    return (
        _load_sector_context(base / "sector.json"),
        CapitalContext.model_validate_json((base / "capital.json").read_text(encoding="utf-8")),
        NewsContext.model_validate_json((base / "news.json").read_text(encoding="utf-8")),
        SentimentContext.model_validate_json((base / "sentiment.json").read_text(encoding="utf-8")),
        UnifiedContext.model_validate_json((base / "unified.json").read_text(encoding="utf-8")),
    )


def sector_flow_of(capital: CapitalContext) -> dict:
    evidence = getattr(capital, "evidence", None)
    flow = getattr(evidence, "sector_flow", None) if evidence is not None else None
    return flow if isinstance(flow, dict) else {}


# ----------------------------------------------------------------------
# 特征供数
# ----------------------------------------------------------------------
def features_payload(sector: SectorContext) -> tuple[list[dict], dict[str, dict]]:
    features: list[dict] = []
    features_by_code: dict[str, dict] = {}
    for feat in sector.features or []:
        lifecycle = feat.lifecycle
        item = {
            "code": feat.code,
            "name": feat.name,
            "frame_group": feat.frame_group or "其他",
            "lifecycle": {
                "days_since_launch": getattr(lifecycle, "days_since_launch", None) if lifecycle else None,
            },
            "overheat_severity": feat.overheat_severity,
        }
        features.append(item)
        features_by_code[feat.code] = item
    return features, features_by_code


# ----------------------------------------------------------------------
# 对照 1：ma60 Top30
# ----------------------------------------------------------------------
def ma60_top30(sector: SectorContext) -> Optional[set[str]]:
    """ma60 Top30 对照臂；归档无 `features` 时返回 None（对照不可计算，不是 0 召回）。"""
    if not (sector.features or []):
        return None
    from src.got.nodes.aggregator import AggregatorNode

    ranked = AggregatorNode._pre_rank_features(
        list(sector.features or []),
        universe=list(sector.candidate_universe or []),
    )
    return {str(f.code) for f in ranked}


# ----------------------------------------------------------------------
# 对照 2：等权 77 因子 Top-60
# ----------------------------------------------------------------------
def eq77_scores(
    dates: np.ndarray,
    codes: np.ndarray,
    x: np.ndarray,
    cache_path: Path,
    *,
    skip: bool,
) -> tuple[Optional[np.ndarray], str]:
    if skip:
        return None, "skipped"

    if cache_path.exists():
        try:
            cached = np.load(cache_path, allow_pickle=False)
            if cached.shape == (len(dates),) and np.isfinite(cached).any():
                return cached.astype(float), "ok"
        except Exception:  # noqa: BLE001 - 缓存损坏则重建
            pass

    try:
        from scripts.audit_node2_canonical_dedup import _build_new_factors
        from scripts.audit_node2_canonical_supervised import _build_group_scores
        from scripts.audit_node2_weighted_composite import WEIGHTED_KEYS

        units = list(json.loads(DEDUP_CACHE.read_text(encoding="utf-8"))["s3"]["units"])
        print(f"[eq77] building from {len(units)} units ...", flush=True)
        new_raw, new_keys = _build_new_factors(dates, codes)
        factors = list(WEIGHTED_KEYS) + list(new_keys)
        matrix = np.concatenate([x.astype(float), new_raw], axis=1)
        grouped = _build_group_scores(matrix, factors, dates, [[k] for k in units])
        filled = np.where(np.isfinite(grouped), grouped, 0.5)
        keep = [i for i, key in enumerate(units) if key not in EQ77_DROP_UNITS]
        if not keep:
            raise RuntimeError("all eq77 units dropped")
        score = filled[:, keep].mean(axis=1)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        np.save(cache_path, score.astype(np.float32))
        print(f"[eq77] built {len(keep)} units -> {cache_path}", flush=True)
        return score, "ok"
    except Exception as exc:  # noqa: BLE001 - 对照失败不影响主指标
        return None, f"failed: {exc}"


def eq77_top60(iso: str, dates: np.ndarray, codes: np.ndarray, score: Optional[np.ndarray]) -> Optional[set[str]]:
    if score is None:
        return None
    rows = np.flatnonzero(dates == iso)
    rows = [int(i) for i in rows if np.isfinite(score[i])]
    if not rows:
        return set()
    ordered = sorted(rows, key=lambda i: (-float(score[i]), str(codes[i])))[:60]
    return {str(codes[i]) for i in ordered}


# ----------------------------------------------------------------------
# LLM relations（全量事件归属）
# ----------------------------------------------------------------------
def _relation_conf(rel: dict) -> float:
    try:
        return float(rel.get("confidence") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _relations_cache_path(relations_dir: Path, iso: str) -> Path:
    return relations_dir / f"{iso}_relations.json"


def _empty_relations_payload(iso: str, status: str) -> dict:
    return {
        "date": iso,
        "llm_status": status,
        "relations": [],
        "counters": dict(EMPTY_COUNTERS),
        "n_evidence_registered": 0,
    }


async def load_relations(
    iso: str,
    *,
    universe: dict[str, dict],
    news: NewsContext,
    capital: CapitalContext,
    sentiment: SentimentContext,
    relations_dir: Path,
    dry_run: bool,
    force: bool,
    llm_timeout_s: float = 300.0,
    allow_llm: bool = False,
    r1_dir: Optional[Path] = None,
) -> dict:
    cache_path = _relations_cache_path(relations_dir, iso)
    if dry_run:
        # 冒烟仍走证据注册 + prompt 装配，验证闭包规模；只跳过 LLM 调用。
        from src.got.agent_runtime import GOTAgentRuntime
        from src.got.nodes.aggregator import AggregatorNode

        node = AggregatorNode(use_mock=False)
        node._run_date = date.fromisoformat(iso)
        node.got_runtime = GOTAgentRuntime(node._run_date)
        refs = register_evidence(node, universe, news, capital, sentiment)
        prompt = build_relations_prompt(universe, news, capital, sentiment, evidence=refs)
        payload = _empty_relations_payload(iso, "dry_run")
        payload["n_evidence_registered"] = len(refs)
        payload["n_board_refs"] = sum(1 for ref in refs if ref.locator.startswith("board:"))
        payload["prompt_bytes"] = len(prompt.encode("utf-8"))
        return payload
    if cache_path.exists() and not force:
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if str(cached.get("date")) == iso:
                cached.setdefault("counters", dict(EMPTY_COUNTERS))
                cached.setdefault("n_evidence_registered", 0)
                cached.setdefault("n_board_refs", 0)
                return cached
        except (OSError, ValueError):
            pass

    # 第一轮复用的前提：`build_relations_prompt` / `register_evidence` /
    # `parse_relations` 本轮零改动，LLM 输入块与 12-01 完全一致。
    if r1_dir is not None:
        r1_path = _relations_cache_path(Path(r1_dir), iso)
        if r1_path != cache_path and r1_path.exists():
            try:
                cached = json.loads(r1_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cached = None
            if isinstance(cached, dict) and str(cached.get("date")) == iso:
                cached.setdefault("counters", dict(EMPTY_COUNTERS))
                cached.setdefault("n_evidence_registered", 0)
                cached.setdefault("n_board_refs", 0)
                cached["reused_from_r1"] = True
                relations_dir.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(
                    json.dumps(cached, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                return cached

    if not allow_llm:
        raise RuntimeError(
            "拒绝直接调用 .env 中的 API key：agent/临时脚本默认禁用 LLM。"
            "请由用户显式传入 --allow-llm（或 GOT_AUDIT_ALLOW_LLM=1）后重跑。"
        )

    from src.got.agent_runtime import GOTAgentRuntime
    from src.got.nodes.aggregator import AggregatorNode

    node = AggregatorNode(use_mock=False)
    node._run_date = date.fromisoformat(iso)
    node.got_runtime = GOTAgentRuntime(node._run_date)

    refs = register_evidence(node, universe, news, capital, sentiment)
    closure = {ref.evidence_id for ref in refs}
    prompt = build_relations_prompt(universe, news, capital, sentiment, evidence=refs)
    # A 段冻结 max_tokens=8000；`_call_llm_async` 在 finish_reason=length 时直接
    # 返回空串，会丢弃 A4 `parse_relations` 明确要求的「截断抢救」。此处直接拿
    # runtime step 的 raw_response：只有 JSON 本身不可抢救时才记失败。
    step = await node.got_runtime.call_text(
        task_id="node6.v4_relations",
        prompt=prompt,
        temperature=0.2,
        max_tokens=8000,
        timeout=float(llm_timeout_s),
        evidence_refs=refs,
    )
    raw = str(getattr(step, "raw_response", "") or "")
    truncated = getattr(step, "finish_reason", None) == "length"

    if not raw.strip():
        signal = " ".join(
            str(part or "")
            for part in (
                getattr(step, "error", ""),
                getattr(step, "finish_reason", ""),
                getattr(step, "status", ""),
            )
        ).lower()
        status = "S2_parse_failed" if ("length" in signal or "parse" in signal or "truncat" in signal) else "S1_empty"
        payload = _empty_relations_payload(iso, status)
    else:
        try:
            relations, counters = parse_relations(raw, universe, closure)
        except (ValueError, json.JSONDecodeError):
            payload = _empty_relations_payload(iso, "S2_parse_failed")
        else:
            payload = {
                "date": iso,
                "llm_status": "ok",
                "relations": relations,
                "counters": counters,
                "n_evidence_registered": len(refs),
                "n_board_refs": sum(1 for ref in refs if ref.locator.startswith("board:")),
            }
        payload["truncated"] = bool(truncated)

    payload["n_evidence_registered"] = len(refs)
    relations_dir.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


# ----------------------------------------------------------------------
# 单日
# ----------------------------------------------------------------------
def build_case_0812(folded: list[Row], capital_fallback: bool) -> dict:
    folded_hits = {
        keyword: any(keyword in (row.name or "") for row in folded)
        for keyword in CASE_KEYWORDS
    }
    return {
        "capital_fallback": bool(capital_fallback),
        "folded_hits": folded_hits,
        "n_hits": int(sum(1 for hit in folded_hits.values() if hit)),
        "n_folded": len(folded),
    }


async def run_day(
    iso: str,
    *,
    args: argparse.Namespace,
    universe: dict[str, dict],
    ohlcv: dict[str, dict],
    labels: set[str],
    dates: np.ndarray,
    codes: np.ndarray,
    eq77_score: Optional[np.ndarray],
    relations_dir: Path,
    r1_dir: Optional[Path],
    flow_hist: dict[str, dict[str, float]],
    resolver,
) -> tuple[dict, list[Row], bool]:
    sector, capital, news, sentiment, _unified = load_contexts(iso)
    features, features_by_code = features_payload(sector)

    sector_flow = sector_flow_of(capital)
    relations_payload = await load_relations(
        iso,
        universe=universe,
        news=news,
        capital=capital,
        sentiment=sentiment,
        relations_dir=relations_dir,
        dry_run=args.dry_run,
        force=args.force,
        llm_timeout_s=args.llm_timeout_s,
        allow_llm=bool(args.allow_llm or os.getenv("GOT_AUDIT_ALLOW_LLM") == "1"),
        r1_dir=r1_dir,
    )
    relations = list(relations_payload.get("relations") or [])
    llm_status = str(relations_payload.get("llm_status") or "")
    counters = relations_payload.get("counters") or {}

    # T2 路：当日 flow + 前 N 个有 flow 的归档日（严格早于当日），自身时序 Z-Score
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

    flows, _capital_fallback = resolve_flows(sector_flow)
    flows_by_code, flow_counters = map_flows_to_codes(flows, universe, resolver=resolver)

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
        flows_by_code,
        relations,
        features,
        t2_scores=t2_scores,
        t2_mode=t2_mode,
    )
    kept, veto_by_key, _veto_keys = apply_vetoes(
        rows,
        universe,
        ohlcv,
        iso,
        relations,
        active={"invalid_data"},
        features_by_code=features_by_code,
    )
    folded, fold_counts = fold_to_cap(kept, cap=args.cap, family_cap=args.family_cap)
    recalls = compute_recalls(folded, rows, labels)

    ma60_codes = ma60_top30(sector)
    ma60_recall = _recall(ma60_codes, labels) if ma60_codes is not None else None
    eq77_codes = eq77_top60(iso, dates, codes, eq77_score)
    eq77_recall = _recall(eq77_codes, labels) if eq77_codes is not None else None

    per_source_recall = {
        "llm": _recall(llm_set, labels),
        "t2": _recall(t2_set, labels),
    }

    record = {
        "date": iso,
        "n_universe": len(universe),
        "n_features": len(sector.features or []),
        "ma60_defined": ma60_codes is not None,
        "n_llm": len(llm_set),
        "n_t2": len(t2_set),
        "n_raw": len(rows),
        "n_kept": len(kept),
        "n_folded": len(folded),
        "n_vetoed": len(rows) - len(kept),
        "veto_by_key": dict(veto_by_key),
        "family_trimmed": int(fold_counts.get("family_trimmed", 0)),
        "cap_trimmed": int(fold_counts.get("cap_trimmed", 0)),
        "recall_raw": recalls.get("recall_raw"),
        "recall_cap60": recalls.get("recall_cap60"),
        "ma60_top30": ma60_recall,
        "eq77_top60": eq77_recall,
        "per_source_recall": per_source_recall,
        "llm_status": llm_status,
        "llm_truncated": bool(relations_payload.get("truncated", False)),
        "relations_reused_from_r1": bool(relations_payload.get("reused_from_r1", False)),
        "n_relations": len(relations),
        "board_total": int(counters.get("board_total", 0)),
        "board_dropped": int(counters.get("board_dropped", 0)),
        "evidence_dropped": int(counters.get("evidence_dropped", 0)),
        "n_evidence_registered": int(relations_payload.get("n_evidence_registered", 0)),
        "n_board_refs": int(relations_payload.get("n_board_refs", 0)),
        "n_unmatched_flow_keys": int(flow_counters.get("n_unmatched", 0)),
        "n_flow_matched": int(t2_counters.get("n_flow_matched", 0)),
        "n_resolver_matched": int(t2_counters.get("n_resolver_matched", 0)),
        "n_history_days": int(t2_counters.get("n_history_days", 0)),
        "t2_mode": t2_mode,
        "n_zscore_ok": int(t2_counters.get("n_zscore_ok", 0)),
        "n_zero_var": int(t2_counters.get("n_zero_var", 0)),
        "capital_fallback": t2_mode == "abs",
    }
    if args.miss_report:
        raw_codes = {row.code for row in rows}
        missed = sorted(str(code) for code in labels if str(code) not in raw_codes)
        record["n_missed"] = len(missed)
        record["missed"] = [
            {"code": code, "name": str((universe.get(code) or {}).get("name", ""))}
            for code in missed
        ]
    return record, folded, t2_mode == "abs"


# ----------------------------------------------------------------------
# 汇总
# ----------------------------------------------------------------------
def summarize(records: list[dict]) -> dict:
    main_days = [rec for rec in records if rec["date"] != CASE_DATE]

    recall_cap60_mean = _mean([rec["recall_cap60"] for rec in main_days])
    recall_raw_mean = _mean([rec["recall_raw"] for rec in main_days])
    ma60_mean = _mean([rec["ma60_top30"] for rec in main_days])
    eq77_mean = _mean([rec["eq77_top60"] for rec in main_days])
    fold_losses = [
        float(rec["recall_raw"]) - float(rec["recall_cap60"])
        for rec in main_days
        if rec["recall_raw"] is not None and rec["recall_cap60"] is not None
    ]
    fold_loss_mean = float(np.mean(fold_losses)) if fold_losses else None

    n_raw_values = [int(rec["n_raw"]) for rec in main_days]
    if n_raw_values:
        union_p10, union_p50, union_p90 = (float(v) for v in np.percentile(n_raw_values, [10, 50, 90]))
    else:
        union_p10 = union_p50 = union_p90 = None

    per_source_mean = {
        route: _mean([rec["per_source_recall"].get(route) for rec in main_days])
        for route in ("llm", "t2")
    }
    t2_mode_counts = dict(Counter(rec["t2_mode"] for rec in main_days))
    t2_recall_by_mode = {
        mode: _mean(
            [rec["per_source_recall"].get("t2") for rec in main_days if rec["t2_mode"] == mode]
        )
        for mode in sorted(t2_mode_counts)
    }

    board_total_sum = sum(int(rec["board_total"]) for rec in main_days)
    board_dropped_sum = sum(int(rec["board_dropped"]) for rec in main_days)
    board_rate = (board_dropped_sum / float(board_total_sum)) if board_total_sum else None
    evidence_dropped_total = sum(int(rec["evidence_dropped"]) for rec in main_days)

    h1_pass = bool(recall_cap60_mean is not None and recall_cap60_mean >= 0.5)
    h2_pass = bool(fold_loss_mean is not None and fold_loss_mean <= 0.08)

    return {
        "recall_cap60_mean": recall_cap60_mean,
        "recall_raw_mean": recall_raw_mean,
        "ma60_top30_mean": ma60_mean,
        "eq77_top60_mean": eq77_mean,
        "fold_loss_mean": fold_loss_mean,
        "union_p10": union_p10,
        "union_p50": union_p50,
        "union_p90": union_p90,
        "per_source_recall": per_source_mean,
        "t2_mode_counts": t2_mode_counts,
        "t2_recall_by_mode": t2_recall_by_mode,
        "n_flow_matched_mean": _mean([rec["n_flow_matched"] for rec in main_days]),
        "n_resolver_matched_mean": _mean([rec["n_resolver_matched"] for rec in main_days]),
        "n_history_days_mean": _mean([rec["n_history_days"] for rec in main_days]),
        "board_hallucination_rate": board_rate,
        "evidence_dropped_total": evidence_dropped_total,
        "h1_pass": h1_pass,
        "h2_pass": h2_pass,
        "n_labeled": len(main_days),
        "n_days_total": len(records),
        "days_with_features": sum(1 for rec in main_days if int(rec.get("n_features", 0)) > 0),
        "ma60_top30_defined_days": sum(1 for rec in main_days if rec.get("ma60_defined")),
        "llm_status_counts": dict(Counter(rec["llm_status"] for rec in records)),
    }


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Node 6 v4 recall audit (offline, gate 1)")
    parser.add_argument("--days", type=int, default=0, help="只跑最近的 N 个证据日（0=全部）")
    parser.add_argument("--cap", type=int, default=60)
    parser.add_argument("--family-cap", type=int, default=2)
    parser.add_argument("--t2-top-k", type=int, default=40)
    parser.add_argument("--z-window", type=int, default=20, help="Z-Score 前序窗口（有 flow 的归档日）")
    parser.add_argument("--z-min-obs", type=int, default=15, help="前序观测 < 该值 → 回退绝对额")
    parser.add_argument("--min-conf", type=float, default=0.5)
    parser.add_argument("--dry-run", action="store_true", help="不调 LLM，llm_status=dry_run")
    parser.add_argument("--force", action="store_true", help="忽略每日 relations 缓存重新调用")
    parser.add_argument("--skip-eq77", action="store_true", help="跳过等权 77 因子对照")
    parser.add_argument(
        "--miss-report", action="store_true",
        help="额外输出每日漏单（labels − raw 并集），仅供 T3 预注册取样",
    )
    parser.add_argument(
        "--llm-timeout-s", type=float, default=300.0,
        help="单次 relations 调用超时（A 段 25k 输入 + 8k 输出需 >60s）",
    )
    parser.add_argument("--concurrency", type=int, default=4, help="并行的 relations 调用数")
    parser.add_argument(
        "--allow-llm", action="store_true",
        help="显式授权使用用户提供的 LLM key；agent/临时脚本默认禁止直接调用 .env key",
    )
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--relations-dir", default=str(DEFAULT_RELATIONS_DIR))
    parser.add_argument("--eq77-cache", default=str(DEFAULT_EQ77_CACHE))
    return parser.parse_args(argv)


async def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    out_path = Path(args.out)
    relations_dir = Path(args.relations_dir)
    eq77_cache = Path(args.eq77_cache)

    dates_raw, codes_raw, _ret, _b, _U, x, _regime, days = _load_data()
    dates = dates_raw.astype(str)
    codes = codes_raw.astype(str)
    label_by_date = {
        str(day["date"]): {str(codes[i]) for i in day["y_set"]}
        for day in days
    }

    evidence_days = load_evidence_days(set(label_by_date))
    if args.days and args.days > 0:
        evidence_days = evidence_days[-args.days:]
    if not evidence_days:
        raise SystemExit("no evidence days with labels found")

    ohlcv = _load_ohlcv()
    universe = build_universe(ohlcv)
    flow_hist = load_flow_history()
    try:
        from src.services.board_name_resolver import get_board_name_resolver

        resolver = get_board_name_resolver()
    except Exception as exc:  # noqa: BLE001 — 别名文件缺失不得阻断审计
        print(f"[warn] BoardNameResolver 不可用（resolver=None）: {exc}", flush=True)
        resolver = None
    eq77_score, eq77_status = eq77_scores(dates, codes, x, eq77_cache, skip=args.skip_eq77)

    records: list[dict] = []
    case_0812: dict = {}
    sem = asyncio.Semaphore(max(1, int(args.concurrency)))
    done = 0
    total = len(evidence_days)

    async def _one(iso: str) -> tuple[dict, list[Row], bool]:
        nonlocal done
        labels = label_by_date.get(iso) or set()
        async with sem:
            result = await run_day(
                iso,
                args=args,
                universe=universe,
                ohlcv=ohlcv,
                labels=labels,
                dates=dates,
                codes=codes,
                eq77_score=eq77_score,
                relations_dir=relations_dir,
                r1_dir=DEFAULT_RELATIONS_R1_DIR,
                flow_hist=flow_hist,
                resolver=resolver,
            )
        record = result[0]
        done += 1
        print(
            f"[{done}/{total}][{iso}] universe={record['n_universe']} t2_mode={record['t2_mode']} "
            f"llm={record['n_llm']} t2={record['n_t2']} raw={record['n_raw']} "
            f"folded={record['n_folded']} recall_cap60={record['recall_cap60']} "
            f"recall_raw={record['recall_raw']} status={record['llm_status']}",
            flush=True,
        )
        return result

    results = await asyncio.gather(*[_one(iso) for iso in evidence_days])
    for iso, (record, folded, capital_fallback) in zip(evidence_days, results):
        records.append(record)
        if iso == CASE_DATE:
            case_0812 = build_case_0812(folded, capital_fallback)

    summary = summarize(records)

    meta = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "parameters": {
            "days": args.days,
            "cap": args.cap,
            "family_cap": args.family_cap,
            "t2_top_k": args.t2_top_k,
            "z_window": args.z_window,
            "z_min_obs": args.z_min_obs,
            "min_conf": args.min_conf,
            "llm_timeout_s": args.llm_timeout_s,
            "concurrency": args.concurrency,
            "allow_llm": bool(args.allow_llm),
            "llm_truncation_rescue": True,
            "dry_run": bool(args.dry_run),
            "force": bool(args.force),
            "skip_eq77": bool(args.skip_eq77),
            "miss_report": bool(args.miss_report),
        },
        "prereg": str(PREREG_PATH),
        "dataset_cache": str(DATASET_CACHE),
        "board_cache": str(BOARD_CACHE),
        "dry_run": bool(args.dry_run),
        "eq77_status": eq77_status,
        "case_date_excluded": CASE_DATE,
        "n_evidence_days": len(evidence_days),
        "n_universe": len(universe),
        "resolver": "ok" if resolver is not None else "unavailable",
        "n_flow_history_days": len(flow_hist),
        "relations_reused_from_r1": sum(
            1 for rec in records if rec.get("relations_reused_from_r1")
        ),
    }

    payload = {
        "meta": meta,
        "summary": summary,
        "days": records,
        "case_0812": case_0812,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[out] {out_path}", flush=True)

    if args.miss_report:
        miss_days = [
            {
                "date": rec["date"],
                "n_labels": len(label_by_date.get(rec["date"]) or set()),
                "n_missed": int(rec.get("n_missed", 0)),
                "missed": rec.get("missed") or [],
            }
            for rec in records
        ]
        main_missed = [len(day["missed"]) for day in miss_days if day["date"] != CASE_DATE]
        miss_payload = {
            "meta": {
                "generated_at": datetime.now().isoformat(timespec="seconds"),
                "prereg": str(PREREG_PATH),
                "source": str(out_path),
                "case_date_excluded": CASE_DATE,
            },
            "summary": {
                "total_missed": int(sum(len(day["missed"]) for day in miss_days)),
                "total_missed_main": int(sum(main_missed)),
                "missed_per_day_mean": float(np.mean(main_missed)) if main_missed else None,
                "n_days": len(miss_days),
                "n_labeled_main": len(main_missed),
            },
            "days": miss_days,
        }
        miss_path = DEFAULT_MISS_OUT
        miss_path.parent.mkdir(parents=True, exist_ok=True)
        miss_path.write_text(
            json.dumps(miss_payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            f"[miss] {miss_path} total={miss_payload['summary']['total_missed']} "
            f"mean/day={miss_payload['summary']['missed_per_day_mean']}",
            flush=True,
        )

    def _fmt(value: Optional[float]) -> str:
        return "nan" if value is None else f"{float(value):.4f}"

    print(
        f"H1 {'PASS' if summary['h1_pass'] else 'FAIL'} "
        f"(recall_cap60_mean={_fmt(summary['recall_cap60_mean'])})  "
        f"H2 {'PASS' if summary['h2_pass'] else 'FAIL'} "
        f"(fold_loss_mean={_fmt(summary['fold_loss_mean'])})  "
        f"n_labeled={summary['n_labeled']}"
    )
    print(
        "T2 modes: {modes}  t2_recall_by_mode={by_mode}  "
        "n_flow_matched_mean={flow}  n_resolver_matched_mean={resolver}".format(
            modes=summary["t2_mode_counts"],
            by_mode={k: _fmt(v) for k, v in summary["t2_recall_by_mode"].items()},
            flow=_fmt(summary["n_flow_matched_mean"]),
            resolver=_fmt(summary["n_resolver_matched_mean"]),
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
