#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Phase 3：Node 6 闸门消融审计（只读离线，零生产写入）。

预注册/清单：`docs/got/archive/node2_node6/GOT_NODE6_GATE_ABLATION_PREREGISTRATION_20261118.md`
（口径、分组、判定规则在正式运行前冻结；本脚本只实现，不改判定）。

回答的问题：各闸门**压制掉的板块**与**保留的板块**，前向超额谁更好；
压制集显著更好 → `value_destroying`（退役候选）；显著更差 → `protective`；
CI 跨 0 → `null`（保留，不得用点估计退役）。

主指标：T+1 open → T+5 close 超额（基准 = 当日全部可回测板块等权），
日配对差 Δ_t = mean(suppressed) − mean(kept)，日期簇 bootstrap CI95（2000, seed=42）。

用法：
    python scripts/audit_node6_gate_ablation.py --json data/_replay/node6_gate_ablation.json
    python scripts/audit_node6_gate_ablation.py --max-days 5   # 冒烟
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from statistics import mean, median
from typing import Any, Iterable, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.got.backtest_discipline import date_cluster_bootstrap_ci  # noqa: E402

from scripts.backtest_node2_v2 import OhlcvCache, _load_json  # noqa: E402

ARCHIVE_ROOT = ROOT / "data" / "got_daily"
OHLCV_CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
PREREG = ROOT / "docs" / "got" / "archive" / "node2_node6" / "GOT_NODE6_GATE_ABLATION_PREREGISTRATION_20261118.md"
OUT_DEFAULT = ROOT / "data" / "_replay" / "node6_gate_ablation.json"
# 运行前冻结的 prereg 哈希（JSON 记录此值；文件在运行后追加过更正追记，
# 当前文件哈希另见 protocol_sha256_current）。
FROZEN_PROTOCOL_SHA256 = "dde689130dcef803b80975d834ba8fb58b897758e6a90ad0e699f27c3daa39d6"

V2_CLASSES = {"actionable", "caution", "exclude"}
QUIET_THRESHOLD = 0.08
BURST_THRESHOLD = 0.04
MIN_SUPPRESSED = 5
MIN_DAYS = 10

MAINLINE_BUCKETS = ("overheat", "truncation", "low_score")
AMBUSH_GATES = ("G4 accumulation", "G3 crowded", "G2 anti-top", "G1 negative")

# 对比臂：suppressed 集合 key → 对照 kept 集合 key
COMPARISONS: tuple[tuple[str, str, str], ...] = (
    ("mainline/overheat", "mainline/kept", "主线过热准入 >0.3"),
    ("mainline/truncation", "mainline/kept", "主线 TOP-N/score 截断"),
    ("mainline/low_score", "mainline/kept", "主线低分（<50）"),
    ("mainline/hard_exclude", "mainline/kept", "主线硬拒绝"),
    ("ambush/G4 accumulation", "ambush/pool", "埋伏 G4 吸筹"),
    ("ambush/G3 crowded", "ambush/pool", "埋伏 G3 拥挤黑名单"),
    ("ambush/G2 anti-top", "ambush/pool", "埋伏 G2 防买顶"),
    ("ambush/G1 negative", "ambush/pool", "埋伏 G1 利空否决"),
    ("ambush/pool_admission", "ambush/pool", "埋伏池准入（蓄水池/驱逐/排队）"),
    ("ambush/reservoir", "ambush/pool", "埋伏蓄水池（post-hoc 分解）"),
    ("ambush/unadmitted_other", "ambush/pool", "埋伏未准入-其他（post-hoc 分解）"),
    ("risk/cooling", "mainline/kept", "cooling 风险标注"),
    ("ambush/promoted", "ambush/caution", "确定性提升（加成）"),
)


# ── 基础读取 ────────────────────────────────────────────────────────────


def _v2_day_dirs() -> list[Path]:
    days: list[Path] = []
    for path in sorted(ARCHIVE_ROOT.iterdir()):
        if not path.is_dir() or not path.name.isdigit():
            continue
        raw = _load_json(path / "unified.json")
        if not raw:
            continue
        rows = raw.get("confirmed_sectors") or []
        if any(row.get("classification") in V2_CLASSES for row in rows):
            days.append(path)
    return days


def _name_index(payload: dict[str, dict]) -> dict[str, str]:
    index: dict[str, str] = {}
    for code, entry in payload.items():
        name = entry.get("name")
        if name and name not in index:
            index[name] = code
    return index


def _norm(name: str) -> str:
    """归档板块名的归一化：剥离 NUL 幽灵字符与首尾空白（2026-09 历史脏行）。"""
    return (name or "").replace("\x00", "").strip()


def _sector_rows(unified: dict) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in unified.get("confirmed_sectors") or []:
        rows.append(
            {
                "name": _norm(item.get("sector_name") or ""),
                "code": item.get("sector_code") or "",
                "role": item.get("sector_role") or "",
                "classification": item.get("classification") or "",
                "severity": float(item.get("overheat_severity") or 0.0),
                "composite": float(item.get("composite_score") or 0.0),
                "reasoning": item.get("reasoning") or "",
                "has_lane_hint": "lane_hint" in item,
            }
        )
    return rows


def _veto_names(unified: dict) -> dict[str, str]:
    """{板块名: 否决类别}；同名多因取首个。"""
    out: dict[str, str] = {}
    for entry in unified.get("ambush_veto_log") or []:
        if not isinstance(entry, str) or ": " not in entry:
            continue
        name = _norm(entry.split(": ", 1)[0])
        if "利空否决" in entry:
            tag = "G1 negative"
        elif "防买顶" in entry:
            tag = "G2 anti-top"
        elif "拥挤度黑名单" in entry:
            tag = "G3 crowded"
        elif "吸筹观察" in entry:
            tag = "G4 accumulation"
        else:
            continue
        out.setdefault(name, tag)
    return out


def _resolve(rows: Iterable[dict], name_index: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """→ ({code: name}, [unresolved names])"""
    resolved: dict[str, str] = {}
    unresolved: list[str] = []
    for row in rows:
        name = _norm(row.get("name") or "")
        code = row.get("code") or name_index.get(name, "")
        if code:
            resolved[code] = name
        elif name:
            unresolved.append(name)
    return resolved, unresolved


def _build_day_sets(unified: dict, name_index: dict[str, str]) -> dict[str, Any]:
    rows = _sector_rows(unified)
    mainline_rows = [r for r in rows if r["role"] in ("mainline", "cooling")]
    ambush_rows = [r for r in rows if r["role"] == "ambush"]

    kept = [r for r in mainline_rows if r["classification"] == "actionable"]
    hard = [r for r in mainline_rows if r["classification"] == "exclude"]

    buckets: dict[str, list[dict]] = {key: [] for key in MAINLINE_BUCKETS}
    for row in mainline_rows:
        if row["classification"] not in ("actionable", "caution"):
            continue
        if row["classification"] == "actionable":
            continue
        if row["severity"] > 0.3:
            buckets["overheat"].append(row)
        elif row["composite"] >= 50:
            buckets["truncation"].append(row)
        else:
            buckets["low_score"].append(row)

    pool = unified.get("ambush_pool") or []
    pool_names = {_norm(c.get("sector_name")) for c in pool if c.get("sector_name")}
    pool_rows = [{"name": n, "code": ""} for n in pool_names]
    reservoir = unified.get("ambush_reservoir") or []
    reservoir_names = {_norm(x.get("sector_name")) for x in reservoir if x.get("sector_name")}
    veto = _veto_names(unified)
    # 归档完整度标记：早期 v2 日可能整段未落 ambush 产物（pool/veto/reservoir 全空），
    # 这类行的「未入池」是归档缺口而非池准入决定，比较时按天剔除（见 _pair_stats 调用侧的
    # artifacts_ok 过滤）。ambush 侧只接受 artifacts_ok 的天参与配对。
    ambush_artifacts_ok = bool(pool_names or reservoir_names or veto)
    veto_rows: dict[str, list[dict]] = {tag: [] for tag in AMBUSH_GATES}
    for name, tag in veto.items():
        veto_rows.setdefault(tag, []).append({"name": name, "code": ""})
    reservoir_rows = [
        r for r in ambush_rows
        if r["classification"] == "caution" and r["name"] in reservoir_names
    ]
    unadmitted_other = [
        r for r in ambush_rows
        if r["classification"] == "caution"
        and r["name"] not in pool_names
        and r["name"] not in veto
        and r["name"] not in reservoir_names
    ]
    unadmitted = reservoir_rows + unadmitted_other
    caution_rows = [
        r for r in ambush_rows
        if r["classification"] == "caution" and r["name"] not in pool_names
    ]
    cooling = [r for r in rows if r["role"] == "cooling"]
    promoted = [r for r in ambush_rows if "[确定性提升" in (r["reasoning"] or "")]

    raw_sets: dict[str, list[dict]] = {
        "mainline/kept": kept,
        "mainline/hard_exclude": hard,
        "mainline/overheat": buckets["overheat"],
        "mainline/truncation": buckets["truncation"],
        "mainline/low_score": buckets["low_score"],
        "ambush/pool": pool_rows,
        "ambush/pool_admission": unadmitted,
        "ambush/reservoir": reservoir_rows,
        "ambush/unadmitted_other": unadmitted_other,
        "ambush/caution": caution_rows,
        "ambush/promoted": promoted,
        "risk/cooling": cooling,
    }
    for tag in AMBUSH_GATES:
        raw_sets[f"ambush/{tag}"] = veto_rows.get(tag, [])

    sets: dict[str, dict[str, str]] = {}
    unresolved: dict[str, list[str]] = {}
    for key, items in raw_sets.items():
        codes, missing = _resolve(items, name_index)
        sets[key] = codes
        if missing:
            unresolved[key] = missing
    return {
        "sets": sets,
        "unresolved": unresolved,
        "n_rows": len(rows),
        "ambush_artifacts_ok": ambush_artifacts_ok,
        # 批次口径：lane_hint 字段存在 = node2.v2 契约（2026-11-16 起）；
        # 缺失 = v1 桶时代（node6 候选来自 v1 桶，不是 lane 扫描）。
        "schema_era": "v2" if any(r.get("has_lane_hint") for r in rows) else "v1",
    }


# ── 前向与赢家 ──────────────────────────────────────────────────────────


def _has_burst(entry: dict, idx: int, horizon: int) -> bool:
    closes = entry.get("close") or []
    end = min(idx + horizon, len(closes) - 1)
    for k in range(idx + 1, end + 1):
        prev = closes[k - 1]
        cur = closes[k]
        if prev and prev > 0 and cur is not None and cur / prev - 1.0 >= BURST_THRESHOLD:
            return True
    return False


def _quiet_winner(payload: dict, index: dict, code: str, day: date, horizon: int) -> bool:
    entry = payload.get(code) or {}
    idx = index.get(code, {}).get(day.isoformat())
    if idx is None:
        return False
    dates = entry.get("dates") or []
    opens = entry.get("open") or []
    closes = entry.get("close") or []
    if idx + 1 >= len(dates) or idx + horizon >= len(dates):
        return False
    entry_px = opens[idx + 1] if idx + 1 < len(opens) else None
    exit_px = closes[idx + horizon]
    if not entry_px or exit_px is None or entry_px <= 0:
        return False
    ret = exit_px / entry_px - 1.0
    if ret < QUIET_THRESHOLD:
        return False
    return not _has_burst(entry, idx, horizon)


# ── 统计 ────────────────────────────────────────────────────────────────


def _excess_for(cache: OhlcvCache, codes: dict[str, str], day: date, bench: float) -> list[float]:
    out: list[float] = []
    for code in codes:
        ret = cache.forward_return(code, day)
        if ret is not None:
            out.append(ret - bench)
    return out


def _pair_stats(
    cache: OhlcvCache,
    payload: dict,
    index: dict,
    daily: list[dict[str, Any]],
    suppressed_key: str,
    kept_key: str,
    horizon: int,
) -> dict[str, Any]:
    supp_by_day: dict[str, list[float]] = {}
    kept_by_day: dict[str, list[float]] = {}
    delta_by_date: dict[str, list[float]] = {}
    require_artifacts = kept_key.startswith("ambush/")
    for rec in daily:
        bench = rec["benchmark"]
        if bench is None:
            continue
        if require_artifacts and not rec.get("ambush_artifacts_ok", False):
            continue  # 早期 v2 日整段未落 ambush 产物：未入池=归档缺口，不作池准入证据
        day = datetime.strptime(rec["date"], "%Y-%m-%d").date()
        supp = _excess_for(cache, rec["sets"].get(suppressed_key, {}), day, bench)
        kept = _excess_for(cache, rec["sets"].get(kept_key, {}), day, bench)
        if not supp or not kept:
            continue
        supp_by_day[rec["date"]] = supp
        kept_by_day[rec["date"]] = kept
        delta_by_date[rec["date"]] = [mean(supp) - mean(kept)]

    recall_delta: dict[str, float] = {}
    recall_base: list[float] = []
    for rec in daily:
        if kept_key.startswith("ambush/") and not rec.get("ambush_artifacts_ok", False):
            continue
        day = datetime.strptime(rec["date"], "%Y-%m-%d").date()
        universe = set(rec["sets"].get(kept_key, {})) | set(rec["sets"].get(suppressed_key, {}))
        if not universe:
            continue
        winners = {c for c in universe if _quiet_winner(payload, index, c, day, horizon)}
        if not winners:
            continue
        kept_hits = len(winners & set(rec["sets"].get(kept_key, {})))
        supp_hits = len(winners & set(rec["sets"].get(suppressed_key, {})))
        recall_base.append(kept_hits / len(winners))
        recall_delta[rec["date"]] = supp_hits / len(winners)

    delta_ci = (
        date_cluster_bootstrap_ci(delta_by_date, n_bootstrap=2000, seed=42)
        if delta_by_date else (None, None)
    )
    kept_ci = (
        date_cluster_bootstrap_ci(
            {d: [mean(v)] for d, v in kept_by_day.items()}, n_bootstrap=2000, seed=42,
        ) if kept_by_day else (None, None)
    )
    recall_ci = (
        date_cluster_bootstrap_ci(
            {d: [v] for d, v in recall_delta.items()}, n_bootstrap=2000, seed=42,
        ) if recall_delta else (None, None)
    )

    supp_vals = [v for vals in supp_by_day.values() for v in vals]
    kept_vals = [v for vals in kept_by_day.values() for v in vals]
    return {
        "n_suppressed": len(supp_vals),
        "n_kept": len(kept_vals),
        "n_paired_days": len(delta_by_date),
        "suppressed_excess_mean": mean(supp_vals) if supp_vals else None,
        "kept_excess_mean": mean(kept_vals) if kept_vals else None,
        "delta_mean": mean([v[0] for v in delta_by_date.values()]) if delta_by_date else None,
        "delta_median": median([v[0] for v in delta_by_date.values()]) if delta_by_date else None,
        "delta_ci95": list(delta_ci),
        "kept_mean_ci95": list(kept_ci),
        "suppressed_winners_share": mean(recall_delta.values()) if recall_delta else None,
        "base_recall": mean(recall_base) if recall_base else None,
        "recall_delta_mean": mean(recall_delta.values()) if recall_delta else None,
        "recall_delta_ci95": list(recall_ci) if recall_delta else [None, None],
        "recall_n_days": len(recall_delta),
    }


def _verdict(stats: dict[str, Any]) -> str:
    n = stats.get("n_suppressed") or 0
    days = stats.get("n_paired_days") or 0
    if n == 0:
        return "inert"
    if n < MIN_SUPPRESSED or days < MIN_DAYS:
        return "insufficient_power"
    lo, hi = stats.get("delta_ci95") or [0.0, 0.0]
    if hi < 0:
        return "protective"
    if lo > 0:
        return "value_destroying"
    return "null"


# ── 主流程 ──────────────────────────────────────────────────────────────


def run(*, horizons: tuple[int, ...] = (5, 10), max_days: int = 0) -> dict[str, Any]:
    payload = _load_json(OHLCV_CACHE) or {}
    if not payload:
        raise SystemExit(f"缺少板块前向缓存: {OHLCV_CACHE}")
    name_index = _name_index(payload)
    caches = {h: OhlcvCache(payload, forward_days=h) for h in horizons}

    day_dirs = _v2_day_dirs()
    if max_days:
        day_dirs = day_dirs[-max_days:]

    daily: list[dict[str, Any]] = []
    for path in day_dirs:
        unified = _load_json(path / "unified.json") or {}
        if not unified:
            continue
        built = _build_day_sets(unified, name_index)
        daily.append({"date": f"{path.name[:4]}-{path.name[4:6]}-{path.name[6:8]}", **built})

    results: dict[str, Any] = {}
    for horizon in horizons:
        cache = caches[horizon]
        index = cache._index
        for rec in daily:
            day = datetime.strptime(rec["date"], "%Y-%m-%d").date()
            rec["benchmark"] = cache.day_mean_return(day, cache.universe())

        def compute(subset: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
            groups: dict[str, Any] = {}
            for supp_key, kept_key, label in COMPARISONS:
                stats = _pair_stats(cache, payload, index, subset, supp_key, kept_key, horizon)
                stats["label"] = label
                if supp_key in (
                    "ambush/promoted", "ambush/reservoir", "ambush/unadmitted_other",
                ):
                    stats["verdict"] = "descriptive_only"
                elif supp_key == "ambush/pool_admission":
                    # 归档可证定义只有：role=ambush、classification=caution、未入正式池
                    # 且不在当日否决日志（含蓄水池/驱逐/排队/名字漂移，原因不可区分）。
                    stats["verdict"] = (
                        "inert" if not stats["n_suppressed"] else "pool_admission"
                    )
                else:
                    stats["verdict"] = _verdict(stats)
                stats["unresolved_names"] = sorted(
                    {name for rec in subset for name in rec["unresolved"].get(supp_key, [])}
                )
                groups[f"{supp_key} vs {kept_key}"] = stats

            stability: dict[str, Any] = {}
            for supp_key, kept_key, _label in COMPARISONS:
                rows: list[tuple[str, float]] = []
                for rec in subset:
                    bench = rec["benchmark"]
                    if bench is None:
                        continue
                    if kept_key.startswith("ambush/") and not rec.get("ambush_artifacts_ok", False):
                        continue
                    day = datetime.strptime(rec["date"], "%Y-%m-%d").date()
                    supp = _excess_for(cache, rec["sets"].get(supp_key, {}), day, bench)
                    kept = _excess_for(cache, rec["sets"].get(kept_key, {}), day, bench)
                    if supp and kept:
                        rows.append((rec["date"], mean(supp) - mean(kept)))
                if len(rows) < 4:
                    continue
                mid = len(rows) // 2
                stability[f"{supp_key} vs {kept_key}"] = {
                    "first_half": mean([v for _, v in rows[:mid]]),
                    "second_half": mean([v for _, v in rows[mid:]]),
                }

            kept_excess: dict[str, list[float]] = {}
            for rec in subset:
                bench = rec["benchmark"]
                if bench is None:
                    continue
                day = datetime.strptime(rec["date"], "%Y-%m-%d").date()
                vals = _excess_for(cache, rec["sets"].get("mainline/kept", {}), day, bench)
                if vals:
                    kept_excess[rec["date"]] = [mean(vals)]
            if kept_excess:
                lo, hi = date_cluster_bootstrap_ci(kept_excess, n_bootstrap=2000, seed=42)
            else:
                lo, hi = None, None
            groups["context/kept_absolute"] = {
                "n_days": len(kept_excess),
                "excess_mean": mean([v[0] for v in kept_excess.values()]) if kept_excess else None,
                "excess_ci95": [lo, hi],
            }
            return groups, stability

        groups_all, stability_all = compute(daily)
        by_era: dict[str, Any] = {}
        for era in ("v2", "v1"):
            subset = [rec for rec in daily if rec.get("schema_era") == era]
            if not subset:
                continue
            era_groups, era_stability = compute(subset)
            by_era[era] = {
                "n_days": len(subset),
                "day_list": [rec["date"] for rec in subset],
                "groups": era_groups,
                "stability": era_stability,
            }
        results[f"h{horizon}"] = {
            "groups": groups_all,
            "stability": stability_all,
            "by_era": by_era,
        }

    era_days: dict[str, int] = {}
    for rec in daily:
        era_days[rec.get("schema_era", "?")] = era_days.get(rec.get("schema_era", "?"), 0) + 1

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "protocol": str(PREREG.relative_to(ROOT)),
        "protocol_sha256": FROZEN_PROTOCOL_SHA256,
        "protocol_sha256_current": hashlib.sha256(PREREG.read_bytes()).hexdigest()
        if PREREG.exists() else "",
        "protocol_sha256_note": (
            "protocol_sha256 = 运行前冻结值；文件在 2026-11-18 运行后追加过"
            "「unevaluated→pool_admission」更正追记（不改口径），当前文件哈希见 "
            "protocol_sha256_current。"
        ),
        "days": len(daily),
        "day_list": [rec["date"] for rec in daily],
        "schema_era_days": era_days,
        "rows_total": sum(rec["n_rows"] for rec in daily),
        "horizons": results,
        "notes": {
            "candidate_set": "归档 confirmed_sectors（Node 6 实际候选），非全宇宙短名单",
            "schema_era": (
                "v2 = confirmed_sectors 行带 lane_hint（node2.v2，2026-11-16 起）；"
                "v1 = 缺 lane_hint（旧桶时代，node6 候选来自 v1 桶）。两层不得混池解读。"
            ),
            "delta_sign": "Δ = suppressed − kept；CI 上界<0=保护性，下界>0=价值破坏",
            "stability": "first/second half 仅点估计，不参与判定",
            "phase2_overheat_penalty": "个股缓存+候选池标签覆盖不足 → unmeasured",
            "ambush_pool_admission": "role=ambush×caution 且未入正式池、不在否决日志（蓄水池/驱逐/排队/名字漂移，原因不可归档区分）",
            "ambush_bucket_split": "reservoir / unadmitted_other 为冻结桶的 post-hoc 分解，descriptive_only",
            "ambush_artifacts_ok": "pool/veto/reservoir 全空且存在 ambush 行的日子按归档缺口剔除",
        },
    }


def _fmt(value: Optional[float], scale: float = 100.0) -> str:
    return "—" if value is None else f"{value * scale:+.2f}pp"


def _fmt_ci(ci: Iterable[Optional[float]], scale: float = 100.0) -> str:
    ci = list(ci or [])
    if not ci or ci[0] is None:
        return "—"
    return f"[{ci[0] * scale:+.2f}, {ci[1] * scale:+.2f}]"


def _print_summary(out: dict[str, Any]) -> None:
    print(
        f"days={out['days']} rows={out['rows_total']} "
        f"eras={out.get('schema_era_days')} protocol={out['protocol_sha256'][:12]}"
    )
    for horizon, block in out["horizons"].items():
        print(f"\n== {horizon} ==")
        header = f"{'comparison':52s} {'n_supp':>6s} {'days':>5s} {'Δ':>10s} {'CI95':>20s} {'verdict':>20s}"
        print(header)
        for name, stats in block["groups"].items():
            if name.startswith("context/"):
                continue
            print(
                f"{name:52s} {stats.get('n_suppressed', 0):6d} "
                f"{stats.get('n_paired_days', 0):5d} "
                f"{_fmt(stats.get('delta_mean')):>10s} "
                f"{_fmt_ci(stats.get('delta_ci95')):>20s} "
                f"{stats.get('verdict', ''):>20s}"
            )
        for era, era_block in (block.get("by_era") or {}).items():
            ctx_era = era_block["groups"].get("context/kept_absolute") or {}
            print(
                f"  era={era} n_days={era_block['n_days']} "
                f"kept_excess={_fmt(ctx_era.get('excess_mean'))} "
                f"{_fmt_ci(ctx_era.get('excess_ci95'))}"
            )
        ctx = block["groups"].get("context/kept_absolute") or {}
        if ctx:
            print(
                f"kept absolute excess: {_fmt(ctx.get('excess_mean'))} "
                f"{_fmt_ci(ctx.get('excess_ci95'))} (n_days={ctx.get('n_days')})"
            )


def main() -> int:
    parser = argparse.ArgumentParser(description="Node 6 闸门消融审计（只读）")
    parser.add_argument("--json", default=str(OUT_DEFAULT), help="输出 JSON 路径")
    parser.add_argument("--max-days", type=int, default=0, help="只跑最后 N 个 v2 日（冒烟）")
    parser.add_argument("--horizons", default="5,10", help="逗号分隔的前向窗口")
    args = parser.parse_args()

    horizons = tuple(int(x) for x in args.horizons.split(",") if x.strip())
    out = run(horizons=horizons, max_days=args.max_days)
    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    _print_summary(out)
    print(f"\nwritten: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
