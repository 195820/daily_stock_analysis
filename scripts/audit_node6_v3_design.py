# -*- coding: utf-8 -*-
# HISTORICAL READ-ONLY (2026-12-09 Node 6 v2.0): 依赖已退役的 Node 6 v2/v3/A6/埋伏/K30 接口，仅保留供历史审计阅读，不可直接运行；现行核心见 src/got/node6/regime.py + v5_defensive.py。
"""Node 6 v3 预注册回测（Phase 3）：veto / a6 / n / compare。

只读离线；口径见 `docs/got/archive/node2_node6/GOT_NODE6_V3_PREREGISTRATION_20261118.md`。
- 价格层：`board_ohlcv_cache` 358 板 × 581 日；T+1 open → T+h close。
- 证据层：32 日 raw_news ∩ agent_glue 归档；R/G 评分用归档 contexts 重算。
- 基准：B0 = 短名单等权（无 Node 6 精度）。

用法：
    python scripts/audit_node6_v3_design.py --stage n
    python scripts/audit_node6_v3_design.py --stage veto|a6|n_evidence|compare
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from datetime import date
from pathlib import Path
from statistics import mean, pstdev
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.archive import load_daily_contexts  # noqa: E402
from src.got.backtest_discipline import block_bootstrap_stats  # noqa: E402
from src.got.node2.constants import PRE_RANK_PRIMARY_FACTOR  # noqa: E402
from src.got.node6.aperture import build_aperture  # noqa: E402
from src.got.node6.evidence import board_events, build_evidence_package  # noqa: E402
from src.got.node6.identity import IdentityIndex  # noqa: E402
from src.got.node6.policy import VETO_PACKS, Node6V3Policy, resolve_veto_set  # noqa: E402
from src.got.node6.risk import apply_vetoes  # noqa: E402
from src.got.node6.select import select_boards, v3_position  # noqa: E402
from src.got.nodes.aggregator import AggregatorNode  # noqa: E402
from src.got.schemas import MarketRegime, SemanticGlueResult  # noqa: E402

CACHE = ROOT / "data" / "_replay" / "board_ohlcv_cache.json"
ARCHIVE_ROOT = ROOT / "data" / "got_daily"
OUT_DIR = ROOT / "data" / "_replay"
PREREG = ROOT / "docs" / "got" / "archive" / "node2_node6" / "GOT_NODE6_V3_PREREGISTRATION_20261118.md"
PREREG_DIRECT = ROOT / "docs" / "got" / "archive" / "node2_node6" / "GOT_NODE6_V3_DIRECT_SWITCH_PREREGISTRATION_20261123.md"
THRESHOLDS = ROOT / "docs" / "got" / "archive" / "node2_node6" / "GOT_NODE6_V3_DIRECT_SWITCH_THRESHOLDS_20261123.json"
A6_REPLAY_DIR = ROOT / "data" / "_replay" / "node6_v3_a6"
ATTR_DIR = ROOT / "data" / "_replay" / "node4_attribution_price_prefilter"
ATTR_COMPARE = ROOT / "data" / "_replay" / "node4_attribution_price_prefilter_compare" / "summary.json"

HORIZONS = (5, 10)
N_GRID = (3, 5, 8, 10, 12, 15, 20, 30)
TRAIN_START, TRAIN_END = "2026-08-03", "2026-11-09"
MIN_DAYS = 10
BLOCK_LEN = 5
SEED = 42
VETO_KEYS = (
    "g1_negative_catalyst", "invalid_data_or_suspended", "overheat_admission",
    "crowded_blacklist", "anti_top_buy", "hard_exclude", "entry_at_high",
)


# ── 基础 ────────────────────────────────────────────────────────────────

def _json(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _protocol_hash(path: Optional[Path] = None) -> str:
    target = path or (PREREG_DIRECT if PREREG_DIRECT.exists() else PREREG)
    return hashlib.sha256(target.read_bytes()).hexdigest() if target.exists() else ""


def _thresholds_hash() -> str:
    return hashlib.sha256(THRESHOLDS.read_bytes()).hexdigest() if THRESHOLDS.exists() else ""


def _norm(name: str) -> str:
    return (name or "").replace("\x00", "").strip()


class PriceBook:
    def __init__(self, payload: dict):
        self.boards: dict[str, dict] = payload
        self.name_to_code = {
            _norm(entry.get("name") or ""): code
            for code, entry in payload.items() if entry.get("name")
        }
        self.dates = sorted({d for entry in payload.values() for d in (entry.get("dates") or [])})
        self._index = {code: {d: i for i, d in enumerate(entry.get("dates") or [])}
                       for code, entry in payload.items()}

    def forward(self, code: str, day: str, horizon: int) -> Optional[float]:
        entry = self.boards.get(code) or {}
        idx = (self._index.get(code) or {}).get(day)
        if idx is None:
            return None
        opens, closes = entry.get("open") or [], entry.get("close") or []
        if idx + 1 >= len(opens) or idx + horizon >= len(closes):
            return None
        entry_px, exit_px = opens[idx + 1], closes[idx + horizon]
        if not entry_px or entry_px <= 0 or exit_px is None:
            return None
        return float(exit_px) / float(entry_px) - 1.0

    def ma60_bias(self, code: str, day: str) -> Optional[float]:
        entry = self.boards.get(code) or {}
        idx = (self._index.get(code) or {}).get(day)
        closes = entry.get("close") or []
        if idx is None or idx < 59 or idx >= len(closes):
            return None
        window = closes[idx - 59: idx + 1]
        if any(v is None for v in window):
            return None
        ma60 = mean(float(v) for v in window)
        if ma60 <= 0:
            return None
        return float(closes[idx]) / ma60 - 1.0

    def universe_day(self, day: str, horizon: int) -> dict[str, float]:
        out = {}
        for code in self.boards:
            ret = self.forward(code, day, horizon)
            if ret is not None:
                out[code] = ret
        return out

    def shortlist(self, day: str, k: int = 30) -> list[str]:
        ranked = []
        for code in self.boards:
            value = self.ma60_bias(code, day)
            if value is not None and math.isfinite(value):
                ranked.append((value, code))
        ranked.sort(key=lambda row: (-row[0], row[1]))
        return [code for _value, code in ranked[:k]]


def _excess_stats(by_day: dict[str, list[float]], block_len: int = BLOCK_LEN) -> dict:
    if not by_day:
        return {"mean": 0.0, "ci95": [0.0, 0.0], "n_days": 0, "n_blocks": 0,
                "effective_days": 0.0, "block_len": block_len}
    return block_bootstrap_stats(by_day, block_len=block_len, n_bootstrap=2000, seed=SEED)


# ── 价格层 N ────────────────────────────────────────────────────────────

def stage_n(book: PriceBook) -> dict:
    result: dict[str, Any] = {
        "stage": "n", "protocol_sha256": _protocol_hash(),
        "data": {"boards": len(book.boards), "dates": len(book.dates),
                 "start": book.dates[0], "end": book.dates[-1]},
        "horizons": {},
    }
    for horizon in HORIZONS:
        per_n = {n: {} for n in N_GRID}
        marginal_pick = {n: {} for n in N_GRID}
        shortlist_excess: dict[str, list[float]] = {}
        for day in book.dates:
            universe = book.universe_day(day, horizon)
            if len(universe) < 20:
                continue
            bench = mean(universe.values())
            short = [code for code in book.shortlist(day, 30) if code in universe]
            if not short:
                continue
            shortlist_excess[day] = [mean(universe[c] for c in short) - bench]
            for n in N_GRID:
                picks = short[:n]
                if not picks:
                    continue
                per_n[n][day] = [mean(universe[c] for c in picks) - bench]
                if len(picks) >= n:
                    marginal_pick[n][day] = [universe[picks[n - 1]] - bench]
        result["horizons"][f"h{horizon}"] = {
            "shortlist": _excess_stats(shortlist_excess, block_len=horizon),
            "top_n": {str(n): _excess_stats(per_n[n], block_len=horizon) for n in N_GRID},
            "marginal_pick": {str(n): _excess_stats(marginal_pick[n], block_len=horizon) for n in N_GRID},
            "marginal_grid": {
                str(n): _grid_diff(per_n, n, horizon) for n in N_GRID if n != N_GRID[0]
            },
        }
    return result


def _grid_diff(per_n: dict[int, dict[str, list[float]]], n: int, horizon: int) -> dict:
    idx = N_GRID.index(n)
    prev = N_GRID[idx - 1]
    by_day = {}
    for day in set(per_n[n]) & set(per_n[prev]):
        by_day[day] = [mean(per_n[n][day]) - mean(per_n[prev][day])]
    return _excess_stats(by_day, block_len=horizon)


# ── 证据层公共 ──────────────────────────────────────────────────────────

def _evidence_days() -> list[date]:
    days = []
    for path in sorted(ARCHIVE_ROOT.iterdir()):
        if not path.is_dir() or not path.name.isdigit():
            continue
        if not (path / "agent_glue.json").exists() or not (path / "unified.json").exists():
            continue
        days.append(date(int(path.name[:4]), int(path.name[4:6]), int(path.name[6:])))
    return days


def _load_glue(day: date) -> Optional[SemanticGlueResult]:
    raw = _json(ARCHIVE_ROOT / day.strftime("%Y%m%d") / "agent_glue.json")
    if not raw:
        return None
    try:
        return SemanticGlueResult.model_validate(raw)
    except Exception:
        return None


def _day_rows(day: date, book: PriceBook, horizon: int) -> tuple[dict[str, float], float]:
    universe = book.universe_day(day.isoformat(), horizon)
    if not universe:
        return {}, 0.0
    return universe, mean(universe.values())


# ── 否决集 ──────────────────────────────────────────────────────────────

def stage_veto(book: PriceBook) -> dict:
    result: dict[str, Any] = {
        "stage": "veto", "protocol_sha256": _protocol_hash(),
        "data": {"days": len(_evidence_days())}, "horizons": {},
    }
    for horizon in HORIZONS:
        suppressed: dict[str, dict[str, list[float]]] = {key: {} for key in VETO_KEYS}
        kept_global: dict[str, dict[str, list[float]]] = {key: {} for key in VETO_KEYS}
        for day in _evidence_days():
            unified = _json(ARCHIVE_ROOT / day.strftime("%Y%m%d") / "unified.json") or {}
            universe, bench = _day_rows(day, book, horizon)
            if not universe:
                continue
            log = " | ".join(unified.get("ambush_veto_log") or [])
            for row in unified.get("confirmed_sectors") or []:
                name = _norm(row.get("sector_name") or "")
                code = book.name_to_code.get(name)
                if not code or code not in universe:
                    continue
                excess = universe[code] - bench
                keys = _veto_keys_for_row(row, name, log)
                for key in VETO_KEYS:
                    if key in keys:
                        suppressed[key].setdefault(day.isoformat(), []).append(excess)
                    else:
                        kept_global[key].setdefault(day.isoformat(), []).append(excess)
        horizons = {}
        for key in VETO_KEYS:
            deltas = {}
            for day in set(suppressed[key]) & set(kept_global[key]):
                deltas[day] = [mean(suppressed[key][day]) - mean(kept_global[key][day])]
            stats = _excess_stats(deltas, block_len=horizon)
            horizons[key] = {
                **stats,
                "suppressed_days": len(suppressed[key]),
                "verdict": _verdict(stats),
            }
        result["horizons"][f"h{horizon}"] = horizons
    return result


def _veto_keys_for_row(row: dict, name: str, log: str) -> set[str]:
    keys: set[str] = set()
    if float(row.get("overheat_severity") or 0.0) > 0.3:
        keys.add("overheat_admission")
    if (row.get("classification") or "") == "exclude":
        keys.add("hard_exclude")
    if name and f"{name}: ★★★利空否决" in log:
        keys.add("g1_negative_catalyst")
    if name and f"{name}: 防买顶否决" in log:
        keys.add("anti_top_buy")
    if name and f"{name}: 拥挤度黑名单" in log:
        keys.add("crowded_blacklist")
    lifecycle = row.get("lifecycle") or {}
    if isinstance(lifecycle, dict) and lifecycle.get("data_status") not in (None, "ok"):
        keys.add("invalid_data_or_suspended")
    return keys


def _coverage_ok(coverage: float) -> bool:
    """预注册 §5.2：A6 覆盖率 <60% 的交易日不计入主比较。"""
    return float(coverage or 0.0) >= 0.6


def _verdict(stats: dict) -> str:
    lo, hi = stats.get("ci95") or [0.0, 0.0]
    if stats.get("n_days", 0) < MIN_DAYS or stats.get("effective_days", 0) < 6:
        return "insufficient_power"
    if hi < 0:
        return "protective"
    if lo > 0:
        return "harmful"
    return "null"


# ── A6 形态 ─────────────────────────────────────────────────────────────

def stage_a6(book: PriceBook) -> dict:
    result: dict[str, Any] = {
        "stage": "a6", "protocol_sha256": _protocol_hash(),
        "data": {"days": 0}, "horizons": {},
    }
    node = AggregatorNode(use_mock=True)
    policy = Node6V3Policy()
    rows: dict[str, dict[str, dict[str, list[float]]]] = {
        f"h{h}": {arm: {} for arm in ("R", "G")} for h in HORIZONS
    }
    coverage_by_day: dict[str, float] = {}
    for day in _evidence_days():
        contexts = load_daily_contexts(day)
        if not contexts:
            continue
        sector, capital, news, sentiment = (
            contexts.get("sector"), contexts.get("capital"),
            contexts.get("news"), contexts.get("sentiment"),
        )
        if not all([sector, capital, news, sentiment]):
            continue
        glue = _load_glue(day)
        if glue is None or glue.status != "ok":
            continue
        shortlist = node._pre_rank_features(
            list(sector.features or []), universe=list(sector.candidate_universe or []),
        )
        aperture = build_aperture(shortlist, list(sector.holdings_sectors or []))
        identity = IdentityIndex(aperture.entries)
        covered = 0
        for entry in aperture.entries:
            if any(item.board_code == entry.code for item in (glue.strengths or [])):
                covered += 1
        coverage = (covered / len(aperture.entries)) if aperture.entries else 0.0
        coverage_by_day[day.isoformat()] = coverage
        # 预注册 §5.2：覆盖率 <60% 的交易日不计入主比较
        if not _coverage_ok(coverage):
            continue
        for horizon in HORIZONS:
            universe, bench = _day_rows(day, book, horizon)
            if not universe:
                continue
            for arm in ("R", "G"):
                package = build_evidence_package(
                    aperture, sector, capital, news, sentiment,
                    None if arm == "R" else glue, mode=arm, as_of=day,
                    identity=identity, policy=policy,
                )
                selection = select_boards(package, {}, n=10, family_cap=policy.family_cap)
                picks = [
                    board.code for board in package
                    if selection.selections[board.code].classification == "actionable"
                    and board.code in universe
                ]
                if not picks:
                    continue
                rows[f"h{horizon}"][arm].setdefault(day.isoformat(), []).append(
                    mean(universe[c] for c in picks) - bench
                )
    result["data"]["days"] = len(coverage_by_day)
    result["data"]["coverage_mean"] = round(mean(coverage_by_day.values()), 4) if coverage_by_day else 0.0
    result["data"]["coverage_masked_days"] = sorted(
        day for day, value in coverage_by_day.items() if value < 0.6
    )
    for horizon in HORIZONS:
        arms = {}
        r_days = rows[f"h{horizon}"]["R"]
        g_days = rows[f"h{horizon}"]["G"]
        for arm, series in (("R", r_days), ("G", g_days)):
            arms[arm] = {
                **_excess_stats(series, block_len=horizon),
                "verdict": _verdict(_excess_stats(series, block_len=horizon)),
            }
        paired = {
            day: [mean(g_days[day]) - mean(r_days[day])]
            for day in set(r_days) & set(g_days)
        }
        arms["G_minus_R"] = {
            **_excess_stats(paired, block_len=horizon),
            "verdict": _verdict(_excess_stats(paired, block_len=horizon)),
        }
        result["horizons"][f"h{horizon}"] = arms
    return result


# ── 总闸门 ──────────────────────────────────────────────────────────────

def stage_n_evidence(book: PriceBook) -> dict:
    """证据层 N：完整 Node 6 v3 评分 → 按 evidence_score 取 top-N。

    与 `stage_n` 的区别：`stage_n` 是价格层短名单顺序（ma60_bias 近似），
    不能回答「v3 评分 top-N」。本 stage 只在 32 个证据日可跑，样本少，
    读数只作描述性/预注册停止规则使用，不据此冻结 N。
    """
    result: dict[str, Any] = {
        "stage": "n_evidence",
        "protocol_sha256": _protocol_hash(),
        "data": {"days": len(_evidence_days()), "n_grid": list(N_GRID)},
        "horizons": {},
    }
    node = AggregatorNode(use_mock=True)
    policy = Node6V3Policy()
    result["data"]["family_cap"] = policy.family_cap
    for horizon in HORIZONS:
        per_n: dict[int, dict[str, list[float]]] = {n: {} for n in N_GRID}
        abs_n: dict[int, dict[str, list[float]]] = {n: {} for n in N_GRID}
        pick_ex: dict[int, list[float]] = {n: [] for n in N_GRID}
        pick_count: dict[int, list[int]] = {n: [] for n in N_GRID}
        days = 0
        for day in _evidence_days():
            contexts = load_daily_contexts(day)
            if not contexts:
                continue
            sector, capital, news, sentiment = (
                contexts.get("sector"), contexts.get("capital"),
                contexts.get("news"), contexts.get("sentiment"),
            )
            if not all([sector, capital, news, sentiment]):
                continue
            universe, bench = _day_rows(day, book, horizon)
            if not universe:
                continue
            shortlist = node._pre_rank_features(
                list(sector.features or []), universe=list(sector.candidate_universe or []),
            )
            aperture = build_aperture(shortlist, list(sector.holdings_sectors or []))
            package = build_evidence_package(
                aperture, sector, capital, news, sentiment, None,
                mode="R", as_of=day, identity=IdentityIndex(aperture.entries),
                policy=policy,
            )
            selection = select_boards(
                package, {}, n=max(N_GRID), family_cap=policy.family_cap,
            )
            ranked = sorted(
                (
                    item for item in selection.selections.values()
                    if item.classification == "actionable"
                    and item.code in universe and item.selection_rank
                ),
                key=lambda item: item.selection_rank,
            )
            if not ranked:
                continue
            days += 1
            for n in N_GRID:
                picks = [item for item in ranked if item.selection_rank <= n]
                if not picks:
                    continue
                excess = [universe[item.code] - bench for item in picks]
                absolute = [universe[item.code] for item in picks]
                per_n[n].setdefault(day.isoformat(), [mean(excess)])
                abs_n[n].setdefault(day.isoformat(), [mean(absolute)])
                pick_ex[n].extend(excess)
                pick_count[n].append(len(picks))
        result["data"]["days"] = max(result["data"]["days"], days)
        block: dict[str, Any] = {"days": days}
        for n in N_GRID:
            stats = _excess_stats(per_n[n], block_len=horizon)
            abs_stats = _excess_stats(abs_n[n], block_len=horizon)
            wins = sum(1 for value in pick_ex[n] if value > 0)
            day_wins = sum(1 for values in per_n[n].values() if values and values[0] > 0)
            block[str(n)] = {
                **stats,
                "abs_mean": abs_stats["mean"],
                "pick_win_rate": round(wins / len(pick_ex[n]), 4) if pick_ex[n] else 0.0,
                "day_win_rate": round(day_wins / len(per_n[n]), 4) if per_n[n] else 0.0,
                "avg_selected": round(mean(pick_count[n]), 2) if pick_count[n] else 0.0,
            }
        result["horizons"][f"h{horizon}"] = block
    return result


def stage_compare(book: PriceBook) -> dict:
    result: dict[str, Any] = {
        "stage": "compare", "protocol_sha256": _protocol_hash(),
        "definition": "B0=shortlist equal-weight; v3=R top10; paired diff v3-B0",
        "horizons": {},
    }
    node = AggregatorNode(use_mock=True)
    policy = Node6V3Policy()
    for horizon in HORIZONS:
        v3_days: dict[str, list[float]] = {}
        b0_days: dict[str, list[float]] = {}
        for day in _evidence_days():
            contexts = load_daily_contexts(day)
            sector, capital, news, sentiment = (
                contexts.get("sector") if contexts else None,
                contexts.get("capital") if contexts else None,
                contexts.get("news") if contexts else None,
                contexts.get("sentiment") if contexts else None,
            )
            if not all([sector, capital, news, sentiment]):
                continue
            shortlist = node._pre_rank_features(
                list(sector.features or []), universe=list(sector.candidate_universe or []),
            )
            aperture = build_aperture(shortlist, list(sector.holdings_sectors or []))
            universe, bench = _day_rows(day, book, horizon)
            if not universe:
                continue
            b0_picks = [entry.code for entry in aperture.entries[:30] if entry.code in universe]
            if not b0_picks:
                continue
            b0_days[day.isoformat()] = [mean(universe[c] for c in b0_picks) - bench]
            package = build_evidence_package(
                aperture, sector, capital, news, sentiment, None, mode="R",
                as_of=day, policy=policy,
            )
            selection = select_boards(package, {}, n=10, family_cap=policy.family_cap)
            picks = [
                board.code for board in package
                if selection.selections[board.code].classification == "actionable"
                and board.code in universe
            ]
            if picks:
                v3_days[day.isoformat()] = [mean(universe[c] for c in picks) - bench]
        paired = {
            day: [mean(v3_days[day]) - mean(b0_days[day])]
            for day in set(v3_days) & set(b0_days)
        }
        stats = _excess_stats(paired, block_len=horizon)
        result["horizons"][f"h{horizon}"] = {
            "v3": _excess_stats(v3_days, block_len=horizon),
            "b0": _excess_stats(b0_days, block_len=horizon),
            "v3_minus_b0": {**stats, "verdict": _verdict(stats)},
        }
    return result


# ── v3 通用原语（B1–B5）─────────────────────────────────────────────────

def _policy(pack: str = "no_veto", **overrides: Any) -> Node6V3Policy:
    return Node6V3Policy(veto_pack=pack, **overrides)


def _contexts(day: date) -> dict:
    try:
        return load_daily_contexts(day) or {}
    except Exception:
        return {}


def _aperture_for_day(node: AggregatorNode, sector: Any):
    shortlist = node._pre_rank_features(
        list(getattr(sector, "features", None) or []),
        universe=list(getattr(sector, "candidate_universe", None) or []),
    )
    return build_aperture(shortlist, list(getattr(sector, "holdings_sectors", None) or []))


def _b0_codes(aperture: Any, universe: dict[str, float]) -> list[str]:
    """B0 = 孔径前 30（K30）等权。"""
    return [entry.code for entry in aperture.entries[:30] if entry.code in universe]


def _selection_picks(package: list, selection: Any, universe: dict[str, float]) -> list[str]:
    return [
        board.code for board in package
        if selection.selections[board.code].classification == "actionable"
        and board.code in universe
    ]


def _coverage_and_tie(package: list) -> tuple[float, float]:
    if not package:
        return 0.0, 0.0
    cov = package[0].match_meta.get("_coverage", {}).get("by_term") or {}
    coverage = mean(list(cov.values())) if cov else 0.0
    tie = mean([1.0 if board.evidence_score == 0.5 else 0.0 for board in package])
    return round(coverage, 4), round(tie, 4)


def _stability_blocks(by_day: dict[str, list[float]], blocks: int = 3) -> list[dict]:
    """时间三等分（连续日切块）；每块 mean / win_rate / n。"""
    days = sorted(by_day)
    if not days:
        return []
    size = max(1, math.ceil(len(days) / blocks))
    out: list[dict] = []
    for start in range(0, len(days), size):
        chunk = days[start:start + size]
        values = [mean(by_day[key]) for key in chunk if by_day[key]]
        if not values:
            continue
        wins = sum(1 for value in values if value > 0)
        out.append({
            "start": chunk[0], "end": chunk[-1], "n": len(values),
            "mean": round(mean(values), 6),
            "win_rate": round(wins / len(values), 4),
        })
    return out


def _power_stats(by_day: dict[str, list[float]], horizon: int) -> dict:
    stats = _excess_stats(by_day, block_len=horizon)
    daily = [mean(values) for values in by_day.values() if values]
    sigma = pstdev(daily) if len(daily) > 1 else 0.0
    return {
        **stats,
        "blocks": _stability_blocks(by_day),
        "mde_0.5sigma": round(0.5 * sigma, 6),
    }


def _base_stage(stage: str, **extra: Any) -> dict:
    return {
        "stage": stage,
        "protocol_sha256": _protocol_hash(),
        "thresholds_sha256": _thresholds_hash(),
        "data": {"days": len(_evidence_days()), **extra},
        "status": "ok",
        "n_days": 0,
        "n_blocks": 0,
        "effective_days": 0.0,
        "coverage": 0.0,
        "tie_rate": 0.0,
        "policy_snapshot": _policy().snapshot(),
        "horizons": {},
    }


def _mark_power(result: dict, horizon_block: dict) -> None:
    result["n_days"] = horizon_block.get("n_days", 0)
    result["n_blocks"] = horizon_block.get("n_blocks", 0)
    result["effective_days"] = horizon_block.get("effective_days", 0.0)


# ── B1：否决集在 K30 孔径上重跑 ─────────────────────────────────────────

def stage_veto_aperture(book: PriceBook) -> dict:
    result = _base_stage("veto_aperture", veto_keys=list(VETO_KEYS))
    node = AggregatorNode(use_mock=True)
    policy = _policy("no_veto")
    coverages: list[float] = []
    ties: list[float] = []
    for horizon in HORIZONS:
        suppressed: dict[str, dict[str, list[float]]] = {key: {} for key in VETO_KEYS}
        kept: dict[str, dict[str, list[float]]] = {key: {} for key in VETO_KEYS}
        pack_abs: dict[str, dict[str, list[float]]] = {pack: {} for pack in VETO_PACKS}
        for day in _evidence_days():
            contexts = _contexts(day)
            sector = contexts.get("sector")
            capital, news = contexts.get("capital"), contexts.get("news")
            sentiment = contexts.get("sentiment")
            if not all([sector, capital, news, sentiment]):
                continue
            universe = book.universe_day(day.isoformat(), horizon)
            if not universe:
                continue
            aperture = _aperture_for_day(node, sector)
            b0 = _b0_codes(aperture, universe)
            if not aperture.entries or not b0:
                continue
            b0_ret = mean(universe[code] for code in b0)
            identity = IdentityIndex(aperture.entries)
            package = build_evidence_package(
                aperture, sector, capital, news, sentiment, None,
                mode="R", as_of=day, identity=identity, policy=policy,
            )
            coverage, tie = _coverage_and_tie(package)
            coverages.append(coverage)
            ties.append(tie)
            events = {
                board.code: board_events(news, board.code, board.name, identity)
                for board in package
            }
            hot = list((getattr(sector, "ths_hot_sectors", None) or {}).keys())
            for key in VETO_KEYS:
                v_sup: list[float] = []
                v_keep: list[float] = []
                for board in package:
                    if board.code not in universe:
                        continue
                    veto = apply_vetoes(
                        board, events[board.code], hot_sectors=hot,
                        as_of=day, veto_set=(key,),
                    )
                    target = v_sup if veto.vetoed else v_keep
                    target.append(universe[board.code] - b0_ret)
                if v_sup and v_keep:
                    suppressed[key][day.isoformat()] = [mean(v_sup)]
                    kept[key][day.isoformat()] = [mean(v_keep)]
            for pack in VETO_PACKS:
                pack_policy = _policy(pack)
                enabled = resolve_veto_set(pack_policy)
                vetoes = {
                    board.code: apply_vetoes(
                        board, events[board.code], hot_sectors=hot,
                        as_of=day, policy=pack_policy, veto_set=enabled,
                    )
                    for board in package
                }
                selection = select_boards(
                    package, vetoes, n=10, family_cap=policy.family_cap,
                )
                picks = _selection_picks(package, selection, universe)
                if picks:
                    pack_abs[pack][day.isoformat()] = [mean(universe[code] for code in picks)]
        block: dict[str, Any] = {}
        for key in VETO_KEYS:
            deltas = {
                day: [mean(suppressed[key][day]) - mean(kept[key][day])]
                for day in set(suppressed[key]) & set(kept[key])
            }
            stats = _power_stats(deltas, horizon)
            block[key] = {
                **stats,
                "suppressed_days": len(suppressed[key]),
                "kept_days": len(kept[key]),
                "verdict": _verdict(stats),
            }
        packs: dict[str, Any] = {}
        for pack in VETO_PACKS:
            stats = _power_stats(pack_abs[pack], horizon)
            packs[pack] = {**stats, "verdict": _verdict(stats)}
        paired = {
            day: [mean(pack_abs["risk_only"][day]) - mean(pack_abs["no_veto"][day])]
            for day in set(pack_abs["risk_only"]) & set(pack_abs["no_veto"])
        }
        paired_stats = _power_stats(paired, horizon)
        packs["risk_only_minus_no_veto"] = {**paired_stats, "verdict": _verdict(paired_stats)}
        block["packs"] = packs
        result["horizons"][f"h{horizon}"] = block
    result["coverage"] = round(mean(coverages), 4) if coverages else 0.0
    result["tie_rate"] = round(mean(ties), 4) if ties else 0.0
    _mark_power(result, result["horizons"].get("h5", {}).get(
        "packs", {}).get("risk_only_minus_no_veto", {}))
    return result


# ── B2：A6 孔径现场回放读数 ─────────────────────────────────────────────

def _load_a6_replay(day: date) -> tuple[Optional[SemanticGlueResult], dict]:
    raw = _json(A6_REPLAY_DIR / f"{day.isoformat()}.json")
    if not raw:
        return None, {}
    glue_raw = raw.get("glue") or raw
    try:
        return SemanticGlueResult.model_validate(glue_raw), raw
    except Exception:
        return None, raw


def stage_a6_live(book: PriceBook) -> dict:
    result = _base_stage("a6_live")
    files = sorted(A6_REPLAY_DIR.glob("*.json")) if A6_REPLAY_DIR.exists() else []
    result["data"]["replay_days"] = len(files)
    if not files:
        result["status"] = "not_evaluated"
        result["reason"] = "no_replay_files"
        return result
    node = AggregatorNode(use_mock=True)
    n_grid_rows: dict[str, dict[str, dict]] = {str(grid): {} for grid in N_GRID}
    for horizon in HORIZONS:
        arm_days: dict[str, dict[int, dict[str, list[float]]]] = {
            "R": {grid: {} for grid in N_GRID},
            "G": {grid: {} for grid in N_GRID},
        }
        marginal_days: dict[int, dict[str, list[float]]] = {grid: {} for grid in N_GRID}
        coverages: list[float] = []
        for day in _evidence_days():
            glue, raw = _load_a6_replay(day)
            if glue is None or getattr(glue, "status", "") != "ok":
                continue
            coverage = float(raw.get("coverage") or 0.0)
            coverages.append(coverage)
            if not _coverage_ok(coverage):
                continue
            contexts = _contexts(day)
            sector = contexts.get("sector")
            capital, news = contexts.get("capital"), contexts.get("news")
            sentiment = contexts.get("sentiment")
            if not all([sector, capital, news, sentiment]):
                continue
            universe = book.universe_day(day.isoformat(), horizon)
            if not universe:
                continue
            aperture = _aperture_for_day(node, sector)
            b0 = _b0_codes(aperture, universe)
            if not b0:
                continue
            b0_ret = mean(universe[code] for code in b0)
            identity = IdentityIndex(aperture.entries)
            for arm in ("R", "G"):
                package = build_evidence_package(
                    aperture, sector, capital, news, sentiment,
                    None if arm == "R" else glue, mode=arm, as_of=day,
                    identity=identity, policy=_policy("no_veto", scoring_mode=arm),
                )
                selection = select_boards(package, {}, n=max(N_GRID), family_cap=2)
                ranked = sorted(
                    (item for item in selection.selections.values()
                     if item.classification == "actionable"
                     and item.code in universe and item.selection_rank),
                    key=lambda item: item.selection_rank,
                )
                for grid in N_GRID:
                    picks = [item for item in ranked if item.selection_rank <= grid]
                    if not picks:
                        continue
                    arm_days[arm][grid].setdefault(day.isoformat(), []).append(
                        mean(universe[item.code] for item in picks) - b0_ret
                    )
                    if arm == "G" and len(ranked) >= grid:
                        marginal_days[grid].setdefault(day.isoformat(), []).append(
                            universe[ranked[grid - 1].code] - b0_ret
                        )
        block: dict[str, Any] = {}
        for arm in ("R", "G"):
            block[arm] = {}
            for grid in N_GRID:
                stats = _power_stats(arm_days[arm][grid], horizon)
                block[arm][str(grid)] = {
                    **stats,
                    "pick_win_rate": round(mean([
                        1.0 if value > 0 else 0.0
                        for values in arm_days[arm][grid].values() for value in values
                    ]), 4) if arm_days[arm][grid] else 0.0,
                    "day_win_rate": round(mean([
                        1.0 if mean(values) > 0 else 0.0
                        for values in arm_days[arm][grid].values() if values
                    ]), 4) if arm_days[arm][grid] else 0.0,
                    "marginal": _power_stats(marginal_days[grid], horizon),
                    "coverage_mean": round(mean(coverages), 4) if coverages else 0.0,
                    "verdict": _verdict(stats),
                }
        block["G_minus_R"] = {}
        for grid in N_GRID:
            paired = {
                day: [mean(arm_days["G"][grid][day]) - mean(arm_days["R"][grid][day])]
                for day in set(arm_days["G"][grid]) & set(arm_days["R"][grid])
            }
            stats = _power_stats(paired, horizon)
            block["G_minus_R"][str(grid)] = {**stats, "verdict": _verdict(stats)}
        result["horizons"][f"h{horizon}"] = block
        for grid in N_GRID:
            n_grid_rows[str(grid)][f"h{horizon}"] = block["G"][str(grid)]
    result["coverage"] = round(mean([
        float((raw or {}).get("coverage") or 0.0)
        for day in _evidence_days()
        for _glue, raw in [_load_a6_replay(day)]
        if raw
    ]), 4) if files else 0.0
    result["n_grid"] = n_grid_rows
    h5 = result["horizons"].get("h5", {})
    _mark_power(result, (h5.get("G") or {}).get("10", {}))
    if (h5.get("G") or {}).get("10", {}).get("n_days", 0) < MIN_DAYS or \
            (h5.get("G") or {}).get("10", {}).get("effective_days", 0.0) < 6:
        result["status"] = "insufficient_power"
    return result


# ── B3：归属注入与 R+AI ─────────────────────────────────────────────────

def _load_attr(day: date) -> Optional[dict]:
    raw = _json(ATTR_DIR / f"{day.isoformat()}.json")
    return raw if isinstance(raw, dict) else None


def _attr_gate(files: list[dict]) -> dict:
    coverages = [float((row.get("coverage") or {}).get("coverage") or 0.0) for row in files]
    traces = [row.get("trace") or {} for row in files]
    voids = sum(1 for row in files if (row.get("trace") or {}).get("status") == "day_void"
                or row.get("status") == "day_void")
    invalid = sum(int((row.get("trace") or {}).get("invalid") or 0) for row in files)
    clusters = sum(int((row.get("trace") or {}).get("cluster_count") or 0) for row in files)
    coverage_mean = mean(coverages) if coverages else 0.0
    return {
        "days_available": len(files),
        "days_required": 20,
        "attr_coverage_mean": round(coverage_mean, 4),
        "coverage_ok": coverage_mean >= 0.6,
        "invalid_rate": round(invalid / clusters, 4) if clusters else 0.0,
        "invalid_ok": (invalid / clusters if clusters else 0.0) < 0.05,
        "day_void_rate": round(voids / len(files), 4) if files else 0.0,
        "day_void_ok": (voids / len(files) if files else 0.0) < 0.10,
        "days_ok": len(files) >= 20,
        "llm_calls": sum(int((row.get("trace") or {}).get("llm_calls") or 0) for row in files),
    }


def stage_attr(book: PriceBook) -> dict:
    result = _base_stage("attr", variant="price_prefilter")
    files = []
    if ATTR_DIR.exists():
        for path in sorted(ATTR_DIR.glob("*.json")):
            row = _json(path)
            if isinstance(row, dict):
                files.append(row)
    gate = _attr_gate(files)
    compare = _json(ATTR_COMPARE) or {}
    result["data"].update({
        "attr_gate": gate,
        "precision_input": {
            "compare_available": bool(compare),
            "compare_days": compare.get("days"),
            "precision_evaluated": False,
            "reason": "compare summary 无 50 对抽样 precision；不伪造",
        },
    })
    gate_ok = all([
        gate["days_ok"], gate["coverage_ok"], gate["invalid_ok"], gate["day_void_ok"],
    ])
    if not gate_ok:
        result["status"] = "not_evaluated"
        result["reason"] = "attr_gate_failed"
        return result
    node = AggregatorNode(use_mock=True)
    for horizon in HORIZONS:
        arms: dict[str, dict[int, dict[str, list[float]]]] = {
            "R": {n: {} for n in N_GRID}, "R_AI": {n: {} for n in N_GRID},
        }
        coverages: list[float] = []
        for day in _evidence_days():
            raw = _load_attr(day)
            if not raw:
                continue
            contexts = _contexts(day)
            sector = contexts.get("sector")
            capital, news = contexts.get("capital"), contexts.get("news")
            sentiment = contexts.get("sentiment")
            if not all([sector, capital, news, sentiment]):
                continue
            universe = book.universe_day(day.isoformat(), horizon)
            if not universe:
                continue
            aperture = _aperture_for_day(node, sector)
            b0 = _b0_codes(aperture, universe)
            if not b0:
                continue
            b0_ret = mean(universe[code] for code in b0)
            evidence = raw.get("board_news_evidence") or {}
            coverages.append(float((raw.get("coverage") or {}).get("coverage") or 0.0))
            news_ai = news.model_copy(update={"board_news_evidence": evidence})
            identity = IdentityIndex(aperture.entries)
            for arm, news_ctx in (("R", news), ("R_AI", news_ai)):
                package = build_evidence_package(
                    aperture, sector, capital, news_ctx, sentiment, None,
                    mode="R", as_of=day, identity=identity, policy=_policy("no_veto"),
                )
                selection = select_boards(package, {}, n=max(N_GRID), family_cap=2)
                ranked = sorted(
                    (item for item in selection.selections.values()
                     if item.classification == "actionable"
                     and item.code in universe and item.selection_rank),
                    key=lambda item: item.selection_rank,
                )
                for n in N_GRID:
                    picks = [item for item in ranked if item.selection_rank <= n]
                    if picks:
                        arms[arm][n].setdefault(day.isoformat(), []).append(
                            mean(universe[item.code] for item in picks) - b0_ret
                        )
        block: dict[str, Any] = {}
        for arm in ("R", "R_AI"):
            block[arm] = {}
            for n in N_GRID:
                stats = _power_stats(arms[arm][n], horizon)
                block[arm][str(n)] = {**stats, "verdict": _verdict(stats)}
        block["AI_minus_R"] = {}
        for n in N_GRID:
            paired = {
                day: [mean(arms["R_AI"][n][day]) - mean(arms["R"][n][day])]
                for day in set(arms["R_AI"][n]) & set(arms["R"][n])
            }
            stats = _power_stats(paired, horizon)
            block["AI_minus_R"][str(n)] = {**stats, "verdict": _verdict(stats)}
        result["horizons"][f"h{horizon}"] = block
    result["n_grid"] = {
        str(grid): {
            f"h{horizon}": result["horizons"].get(f"h{horizon}", {})
            .get("R_AI", {}).get(str(grid), {})
            for horizon in HORIZONS
        }
        for grid in N_GRID
    }
    result["coverage"] = round(mean(coverages), 4) if coverages else 0.0
    _mark_power(result, result["horizons"].get("h5", {}).get("R_AI", {}).get("10", {}))
    return result


# ── B4：组合级现金/仓位回测 ─────────────────────────────────────────────

def _max_drawdown(returns: list[float]) -> float:
    equity = peak = 1.0
    worst = 0.0
    for value in returns:
        equity *= 1.0 + value
        peak = max(peak, equity)
        worst = min(worst, equity / peak - 1.0)
    return round(worst, 6)


def _non_overlapping_days(days: list[str], book: PriceBook, horizon: int) -> list[str]:
    index = {day: idx for idx, day in enumerate(book.dates)}
    out: list[str] = []
    next_idx = -1
    for day in sorted(days):
        idx = index.get(day)
        if idx is None or idx < next_idx:
            continue
        out.append(day)
        next_idx = idx + horizon
    return out


def _regime_for_day(day: date) -> Any:
    unified = _json(ARCHIVE_ROOT / day.strftime("%Y%m%d") / "unified.json") or {}
    raw = unified.get("market_regime")
    if isinstance(raw, dict):
        try:
            return MarketRegime(**raw)
        except Exception:
            pass
    return None


def stage_portfolio(
    book: PriceBook, *, veto_pack: str = "risk_only", n: int = 10, mode: str = "R",
) -> dict:
    mode = (mode or "R").upper()
    result = _base_stage("portfolio", veto_pack=veto_pack, primary_n=n, scoring_mode=mode)
    node = AggregatorNode(use_mock=True)
    policy = _policy(veto_pack, scoring_mode=mode)
    positions: dict[str, list[float]] = {}
    b0_abs: dict[str, list[float]] = {}
    apertures: dict[str, Any] = {}
    picks_by_day: dict[str, list[str]] = {}
    coverages: list[float] = []
    ties: list[float] = []
    for day in _evidence_days():
        contexts = _contexts(day)
        sector = contexts.get("sector")
        capital, news = contexts.get("capital"), contexts.get("news")
        sentiment, market = contexts.get("sentiment"), contexts.get("market")
        regime = _regime_for_day(day)
        if not all([sector, capital, news, sentiment, market]) or regime is None:
            continue
        universe = book.universe_day(day.isoformat(), 5)
        if not universe:
            continue
        aperture = _aperture_for_day(node, sector)
        b0 = _b0_codes(aperture, universe)
        if not b0:
            continue
        apertures[day.isoformat()] = aperture
        b0_ret = mean(universe[code] for code in b0)
        identity = IdentityIndex(aperture.entries)
        glue = None
        if mode == "G":
            glue, _raw = _load_a6_replay(day)
            if glue is None or getattr(glue, "status", "") != "ok":
                continue
        package = build_evidence_package(
            aperture, sector, capital, news, sentiment, glue,
            mode=mode, as_of=day, identity=identity, policy=policy,
        )
        coverage, tie = _coverage_and_tie(package)
        coverages.append(coverage)
        ties.append(tie)
        enabled = resolve_veto_set(policy)
        hot = list((getattr(sector, "ths_hot_sectors", None) or {}).keys())
        vetoes = {
            board.code: apply_vetoes(
                board, board_events(news, board.code, board.name, identity),
                hot_sectors=hot, as_of=day, policy=policy, veto_set=enabled,
            )
            for board in package
        }
        selection = select_boards(
            package, vetoes, n=max(N_GRID), family_cap=policy.family_cap,
        )
        ranked = sorted(
            (item for item in selection.selections.values()
             if item.classification == "actionable"
             and item.code in universe and item.selection_rank),
            key=lambda item: item.selection_rank,
        )
        if not ranked:
            continue
        pos = v3_position(market, regime)
        positions[day.isoformat()] = [pos]
        b0_abs[day.isoformat()] = [pos * b0_ret]
        picks_by_day[day.isoformat()] = [item.code for item in ranked]
    result["coverage"] = round(mean(coverages), 4) if coverages else 0.0
    result["tie_rate"] = round(mean(ties), 4) if ties else 0.0
    grids = tuple(sorted(set(N_GRID) | {int(n)}))
    result["n_grid"] = {str(grid): {} for grid in grids}
    portfolio: dict[str, Any] = {}
    for horizon in HORIZONS:
        excess_by_n: dict[int, dict[str, list[float]]] = {grid: {} for grid in grids}
        abs_by_n: dict[int, dict[str, list[float]]] = {grid: {} for grid in grids}
        marginal_by_n: dict[int, dict[str, list[float]]] = {grid: {} for grid in grids}
        for key, codes in picks_by_day.items():
            aperture = apertures.get(key)
            universe = book.universe_day(key, horizon)
            if aperture is None or not universe:
                continue
            b0 = _b0_codes(aperture, universe)
            if not b0:
                continue
            b0_ret = mean(universe[code] for code in b0)
            pos = positions.get(key, [0.5])[0]
            eligible = [code for code in codes if code in universe]
            for grid in grids:
                picks = eligible[:grid]
                if not picks:
                    continue
                selected = mean(universe[code] for code in picks)
                excess_by_n[grid].setdefault(key, []).append(pos * (selected - b0_ret))
                abs_by_n[grid].setdefault(key, []).append(pos * selected)
                if len(eligible) >= grid:
                    marginal_by_n[grid].setdefault(key, []).append(
                        universe[eligible[grid - 1]] - b0_ret
                    )
        for grid in grids:
            stats = _power_stats(excess_by_n[grid], horizon)
            result["n_grid"][str(grid)][f"h{horizon}"] = {
                **stats,
                "abs_mean": round(mean([
                    mean(values) for values in abs_by_n[grid].values() if values
                ]), 6) if abs_by_n[grid] else 0.0,
                "pick_win_rate": round(mean([
                    1.0 if value > 0 else 0.0
                    for values in excess_by_n[grid].values() for value in values
                ]), 4) if excess_by_n[grid] else 0.0,
                "day_win_rate": round(mean([
                    1.0 if mean(values) > 0 else 0.0
                    for values in excess_by_n[grid].values() if values
                ]), 4) if excess_by_n[grid] else 0.0,
                "marginal": _power_stats(marginal_by_n[grid], horizon),
                "verdict": _verdict(stats),
            }
        stats = _power_stats(excess_by_n[n], horizon)
        abs_days = abs_by_n[n]
        abs_stats = _excess_stats(abs_days, block_len=horizon)
        non_overlap = _non_overlapping_days(list(abs_days), book, horizon)
        path = [mean(abs_days[day]) for day in non_overlap if abs_days.get(day)]
        b0_path = [mean(b0_abs[day]) for day in non_overlap if b0_abs.get(day)]
        v3_dd = _max_drawdown(path)
        b0_dd = _max_drawdown(b0_path)
        cost_rows = {}
        for cost in (0.0, 0.001, 0.002):
            net_days = {
                day: [value[0] - positions.get(day, [0.5])[0] * cost]
                for day, value in abs_days.items()
            }
            net_stats = _excess_stats(net_days, block_len=horizon)
            cost_rows[str(cost)] = {**net_stats, "net_point": net_stats["mean"]}
        portfolio[f"h{horizon}"] = {
            "v3_abs": abs_stats,
            "v3_minus_b0": {**stats, "verdict": _verdict(stats)},
            "max_dd": v3_dd,
            "b0_max_dd": b0_dd,
            "max_dd_gap": round(v3_dd - b0_dd, 6),
            "cost": cost_rows,
        }
    result["horizons"] = portfolio
    _mark_power(result, portfolio.get("h5", {}).get("v3_minus_b0", {}))
    return result


# ── N 冻结规则（预注册机械执行）─────────────────────────────────────────

def freeze_n_from_grid(n_grid: dict, *, pick_win_rate_min: float) -> dict:
    """按预注册规则冻结 N：CI 下界>0、胜率≥阈值、marginal≥0、相邻 N 不为负。

    从最小 N 开始连续判定；第一处失败即停止。无 N 过线 → frozen=None。
    """
    chain: list[int] = []
    prev_mean: Optional[float] = None
    prev_win: Optional[float] = None
    for grid in sorted(int(n) for n in n_grid):
        row = (n_grid.get(str(grid)) or n_grid.get(grid) or {}).get("h5") or {}
        ci_low = float((row.get("ci95") or [0.0, 0.0])[0])
        win = float(row.get("pick_win_rate") or 0.0)
        marginal_mean = float(((row.get("marginal") or {}).get("mean")) or 0.0)
        if ci_low <= 0.0 or win < pick_win_rate_min or marginal_mean < 0.0:
            break
        if prev_mean is not None and float(row.get("mean") or 0.0) < prev_mean:
            break
        if prev_win is not None and win < prev_win:
            break
        chain.append(grid)
        prev_mean = float(row.get("mean") or 0.0)
        prev_win = win
    return {"frozen_n": chain[-1] if chain else None, "chain": chain}


# ── CLI ─────────────────────────────────────────────────────────────────

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--stage", default="n",
        choices=(
            "veto", "a6", "n", "n_evidence", "compare",
            "veto_aperture", "a6_live", "attr", "portfolio",
        ),
    )
    parser.add_argument("--out", default="")
    parser.add_argument("--veto-pack", default="risk_only")
    parser.add_argument("--n", type=int, default=10)
    parser.add_argument("--mode", default="R", choices=("R", "G"))
    args = parser.parse_args()

    book = PriceBook(_json(CACHE) or {})
    if not book.boards:
        print("board_ohlcv_cache 不可用", file=sys.stderr)
        return 2
    stage = {
        "n": stage_n, "n_evidence": stage_n_evidence, "veto": stage_veto,
        "a6": stage_a6, "compare": stage_compare,
        "veto_aperture": stage_veto_aperture, "a6_live": stage_a6_live,
        "attr": stage_attr,
        "portfolio": lambda cached: stage_portfolio(
            cached, veto_pack=args.veto_pack, n=args.n, mode=args.mode,
        ),
    }[args.stage](book)
    suffix = "_g" if args.stage == "portfolio" and args.mode == "G" else ""
    out = Path(args.out) if args.out else OUT_DIR / f"node6_v3_{args.stage}{suffix}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(stage, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"written {out}")
    if args.stage == "n":
        for horizon, block in stage["horizons"].items():
            print(f"\n== {horizon} ==")
            for n in N_GRID:
                row = block["top_n"][str(n)]
                print(f"N={n:>2} mean={row['mean']:+.4f} ci={row['ci95']} "
                      f"days={row['n_days']} blocks={row['n_blocks']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
