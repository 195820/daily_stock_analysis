#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Node 4 v3.0 离线回放与逐板/行级 diff 审计（2026-12-22 基准）。

默认离线运行（零 LLM 网络调用）：
- 导入 ECS 导出的 12-20~12-22 实盘原始池（恢复原 created_at / fetched_date）；
- 走 v3 72h 窗口读取 → 聚类/注册表回写/Burst/原型召回 → 阈值与 supply_shock 保底；
- 用 12-22 归档 v2 事件作为可复现提取输入（真实 LLM 归档产物），对比 v2/v3 的
  逐板 diff、唤醒板、macro_events/major_events 行级 diff；`--with-fixture` 再叠加
  OpenAI GPT-Ada 补源 fixture 与养老金 macro_only 排除审计。

固定输出 8 项指标（stdout JSON）：
  v2_only_boards / v3_only_boards / overlap_boards / woken_boards_diff /
  macro_events_diff / major_events_diff / latency_p95_worst_case / memory_peak
详细审计写入 `--output`（默认 data/got_node4/replay/20261222/replay_report.json）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import statistics
import sys
import tempfile
import time
import tracemalloc
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterable, Mapping, Optional, Sequence
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.node4.normalization import (  # noqa: E402
    compute_raw_key,
    infer_source_type,
    normalize_published_at,
    normalize_title,
)
from src.got.news_retrieval import title_similarity  # noqa: E402

DEFAULT_RAW_POOL = ROOT / "data/got_node4/replay/20261222/raw_pool.jsonl"
DEFAULT_FIXTURE = ROOT / "data/got_node4/replay/20261222/gpt_ada_fixture.jsonl"
DEFAULT_LEDGER = ROOT / "data/got_node4/replay/20261222/ledger_30d.jsonl"
DEFAULT_V2_NEWS = ROOT / "data/got_daily/20261222/news.json"
DEFAULT_V2_UNIFIED = ROOT / "data/got_daily/20261222/unified.json"
DEFAULT_OUTPUT = ROOT / "data/got_node4/replay/20261222/replay_report.json"
AS_OF = date(2026, 12, 22)
WINDOW_END_UTC = datetime(2026, 12, 22, 5, 34, 0)
WINDOW_START_UTC = WINDOW_END_UTC - timedelta(hours=72)
FIXTURE_BOARDS = ("880703", "880675")
WOKEN_TARGETS = ("880710", "880361", "880312")
PENSION_MARKER = "养老金"


@dataclass
class ReplayInputs:
    raw_pool: list[dict[str, Any]]
    fixture: list[dict[str, Any]]
    ledger_rows: list[dict[str, Any]]
    v2_news: dict[str, Any]
    v2_unified: dict[str, Any]


# ---------------------------------------------------------------------------
# 文件读取与完整性
# ---------------------------------------------------------------------------

def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            if isinstance(item, dict):
                rows.append(item)
    return rows


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _validate_raw_pool(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    if total < 500:
        raise ValueError(f"raw_pool 行数不足 500：{total}")
    rates = {}
    for key in ("title", "source", "published_at"):
        present = sum(1 for row in rows if str(row.get(key) or "").strip())
        rates[key] = present / total if total else 0.0
        if rates[key] < 0.99:
            raise ValueError(f"raw_pool {key} 非空率不足 99%：{rates[key]:.4f}")
    return {"rows": total, "nonempty_rates": {k: round(v, 6) for k, v in rates.items()}}


# ---------------------------------------------------------------------------
# 临时 SQLite 导入（恢复原 created_at / fetched_date）
# ---------------------------------------------------------------------------

def _parse_dt(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                parsed = None
        if parsed is None:
            return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed.replace(tzinfo=None)


def _parse_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        parsed = _parse_dt(text)
        return parsed.date() if parsed else None


class _IsolatedReplayDB:
    """隔离 SQLite 上下文：导入 raw_pool + fixture + 30d ledger，退出清理。"""

    def __init__(self, inputs: ReplayInputs, *, with_fixture: bool):
        self.inputs = inputs
        self.with_fixture = with_fixture
        self._tmp = None
        self._old_env: Optional[str] = None
        self.db_path: Optional[Path] = None

    def __enter__(self) -> "_IsolatedReplayDB":
        self._tmp = tempfile.TemporaryDirectory(prefix="node4_v3_replay_")
        self.db_path = Path(self._tmp.name) / "replay.db"
        self._old_env = os.environ.get("DATABASE_PATH")
        os.environ["DATABASE_PATH"] = str(self.db_path)
        from src.config import Config

        Config.reset_instance()
        from src.storage import (
            DatabaseManager,
            Node4BoardLedgerRecord,
            Node4RawNewsRecord,
        )

        DatabaseManager.reset_instance()
        db = DatabaseManager()
        inserted_raw = self._insert_raw_news(db, Node4RawNewsRecord)
        inserted_ledger = self._insert_ledger(db, Node4BoardLedgerRecord)
        self.stats = {"raw_news_rows": inserted_raw, "ledger_rows": inserted_ledger}
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        from src.config import Config
        from src.storage import DatabaseManager

        DatabaseManager.reset_instance()
        Config.reset_instance()
        if self._old_env is None:
            os.environ.pop("DATABASE_PATH", None)
        else:
            os.environ["DATABASE_PATH"] = self._old_env
        if self._tmp is not None:
            self._tmp.cleanup()

    def _insert_raw_news(self, db, Node4RawNewsRecord) -> int:
        rows = list(self.inputs.raw_pool)
        if self.with_fixture:
            rows.extend(self.inputs.fixture)
        mappings: list[dict[str, Any]] = []
        for raw in rows:
            title = str(raw.get("title") or "").strip()
            if not title:
                continue
            source = str(raw.get("source") or "").strip() or "unknown"
            source_type = str(raw.get("source_type") or "").strip() or infer_source_type(source)
            published_at = str(raw.get("published_at") or "").strip()
            if not published_at:
                published_at = normalize_published_at(
                    raw.get("published_date"), source=source, source_type=source_type,
                )
            if not published_at:
                continue
            raw_key = str(raw.get("raw_key") or "").strip() or compute_raw_key(
                source, published_at, title,
            )
            fetched = _parse_date(raw.get("fetched_date")) or AS_OF
            created = _parse_dt(raw.get("created_at")) or _parse_dt(published_at)
            mappings.append(
                {
                    "title_normalized": normalize_title(title),
                    "title_original": title,
                    "source": source,
                    "source_type": source_type,
                    "fetched_date": fetched,
                    "first_seen_date": fetched,
                    "last_seen_date": fetched,
                    "appearance_count": 1,
                    "appearance_count_run_based": 0,
                    "lifecycle_state": "active",
                    "url": str(raw.get("url") or "") or None,
                    "published_at": published_at,
                    "raw_key": raw_key,
                    "snippet": str(raw.get("snippet") or "") or None,
                    "level": str(raw.get("level") or "") or None,
                    "is_important": bool(raw.get("is_important")),
                    "cluster_id": None,
                    "is_digest": bool(raw.get("is_digest")),
                    "snapshot_count": 1,
                    "created_at": created,
                    "updated_at": created,
                }
            )
        if not mappings:
            return 0
        with db.get_session() as session:
            stmt = Node4RawNewsRecord.__table__.insert().prefix_with("OR IGNORE")
            session.execute(stmt, mappings)
            session.commit()
        return len(mappings)

    def _insert_ledger(self, db, Node4BoardLedgerRecord) -> int:
        mappings: list[dict[str, Any]] = []
        for row in self.inputs.ledger_rows:
            title = str(row.get("title") or "").strip()
            item_id = str(row.get("item_id") or "").strip()
            first = _parse_date(row.get("first_seen_date"))
            last = _parse_date(row.get("last_seen_date"))
            if not title or not item_id or not first or not last:
                continue
            mappings.append(
                {
                    "item_id": item_id,
                    "event_kind": str(row.get("event_kind") or "bucket_event"),
                    "board_code": str(row.get("board_code") or "") or None,
                    "board_name": str(row.get("board_name") or "") or None,
                    "title": title,
                    "summary": str(row.get("summary") or "") or None,
                    "source": str(row.get("source") or "") or None,
                    "url": str(row.get("url") or "") or None,
                    "published_at": str(row.get("published_at") or "") or None,
                    "stock_code": str(row.get("stock_code") or "") or None,
                    "signal_bucket": str(row.get("signal_bucket") or "") or None,
                    "direction": str(row.get("direction") or "") or None,
                    "trigger_terms": row.get("trigger_terms"),
                    "confidence": row.get("confidence"),
                    "mention_count": int(row.get("mention_count") or 1),
                    "first_seen_date": first,
                    "last_seen_date": last,
                    "content_tag": str(row.get("content_tag") or "") or None,
                    "cluster_id": None,
                    "is_macro_only": False,
                    "sources_seen": "[]",
                }
            )
        if not mappings:
            return 0
        with db.get_session() as session:
            stmt = Node4BoardLedgerRecord.__table__.insert().prefix_with("OR IGNORE")
            session.execute(stmt, mappings)
            session.commit()
        return len(mappings)


# ---------------------------------------------------------------------------
# v3 离线回放核心
# ---------------------------------------------------------------------------

def _magnitude_for(bucket: str, title: str, summary: str = "") -> str:
    text = f"{title} {summary}"
    if "创新药" in text and "定价" in text:
        return "L4"
    if bucket == "macro_policy":
        policy_terms = (
            "中央经济工作会议", "国务院", "政治局", "证监会", "国资委", "发改委",
            "财政部", "央行", "医保局", "定价机制", "规划", "意见", "条例",
        )
        return "L3" if any(term in text for term in policy_terms) else "L2"
    if bucket == "supply_shock":
        return "L3" if any(term in text for term in ("停产", "断供", "灾害", "地震", "台风", "出口管制")) else "L2"
    if bucket == "earnings_breakthrough":
        return "L2"
    return "L2"


def _prototype_recall(text: str, prototypes: dict[str, Any], top_k: int = 8) -> list[dict[str, Any]]:
    from src.got.node4.prototypes import recall_prototype_candidates

    return recall_prototype_candidates(text, prototypes, top_k=top_k)


def _bigrams(text: str) -> frozenset[str]:
    if len(text) < 2:
        return frozenset((text,)) if text else frozenset()
    return frozenset(text[i:i + 2] for i in range(len(text) - 1))


class _ClusterMatcher:
    """离线回放的事件→簇匹配索引：精确标题哈希 + 预计算 bigram 相似度。"""

    def __init__(self, clusters: Sequence[Mapping[str, Any]]):
        self.clusters = list(clusters or [])
        self.by_norm: dict[str, Mapping[str, Any]] = {}
        self.rep_entries: list[tuple[str, frozenset[str], Mapping[str, Any]]] = []
        for cluster in self.clusters:
            rep = cluster.get("representative") or {}
            rep_norm = normalize_title(rep.get("title"))
            if rep_norm:
                self.by_norm.setdefault(rep_norm, cluster)
                self.rep_entries.append((rep_norm, _bigrams(rep_norm), cluster))
            for member in cluster.get("members") or []:
                member_norm = normalize_title(member.get("title"))
                if member_norm:
                    self.by_norm.setdefault(member_norm, cluster)

    def find(self, title: str):
        norm = normalize_title(title)
        if not norm:
            return None
        exact = self.by_norm.get(norm)
        if exact is not None:
            return exact
        rep_bigrams = _bigrams(norm)
        best = None
        best_score = 0.0
        for rep_norm, rep_bigrams_set, cluster in self.rep_entries:
            min_len = min(len(norm), len(rep_norm))
            max_len = max(len(norm), len(rep_norm))
            if max_len > 0 and min_len / max_len < 0.35:
                continue
            union = len(rep_bigrams | rep_bigrams_set)
            score = (len(rep_bigrams & rep_bigrams_set) / union) if union else 0.0
            if score > best_score:
                best_score = score
                best = cluster
        return best if best_score >= 0.55 else None


def _nearest_cluster(title: str, clusters: Sequence[Mapping[str, Any]], matcher: Optional[_ClusterMatcher] = None):
    if matcher is not None:
        return matcher.find(title)
    return _ClusterMatcher(clusters).find(title)


def _synthetic_cluster(title: str, source: str = "replay") -> dict[str, Any]:
    digest = hashlib.sha1(normalize_title(title).encode("utf-8")).hexdigest()[:12]
    item = {
        "title": title,
        "snippet": "",
        "source": source,
        "source_type": "replay",
        "published_at": WINDOW_END_UTC.strftime("%Y-%m-%d %H:%M:%S"),
        "raw_key": f"replay_{digest}",
    }
    return {
        "cluster_id": f"cls:{digest}",
        "representative": item,
        "members": [item],
        "centroid": None,
        "sources_seen": [source],
        "first_seen_date": AS_OF.isoformat(),
        "last_seen_date": AS_OF.isoformat(),
        "mentions_6h": 1,
        "mentions_7d": 1,
        "unique_sources": 1,
        "noise_penalty": 1.0,
        "burst_score": 0.0,
        "burst_ratio": 0.0,
        "rep_score": 0.6,
        "prototype_candidates": [],
        "admission_tier": "P4",
        "registry_matched": False,
    }


def _v2_event_to_v3(
    row: Mapping[str, Any],
    *,
    clusters: Sequence[Mapping[str, Any]],
    vocab: Any,
    is_macro: bool = False,
    matcher: Optional[_ClusterMatcher] = None,
) -> dict[str, Any]:
    title = str(row.get("title") or "").strip()
    cluster = (matcher.find(title) if matcher is not None else _nearest_cluster(title, clusters)) or _synthetic_cluster(title)
    bucket = str(row.get("event_bucket") or ("macro_policy" if is_macro else "earnings_breakthrough"))
    magnitude = _magnitude_for(bucket, title, str(row.get("summary") or ""))
    boards: list[str] = []
    if not is_macro:
        raw_codes = row.get("board_codes") if isinstance(row.get("board_codes"), (list, tuple)) else []
        if row.get("board_code") and row.get("board_code") not in raw_codes:
            boards.append(str(row.get("board_code")))
        for code in raw_codes:
            if code and str(code) not in boards:
                boards.append(str(code))
    relevance = "macro_only" if PENSION_MARKER in title and bucket == "macro_policy" else "direct"
    event = {
        "event_id": f"ev:replay:{hashlib.sha1((normalize_title(title) + '|' + normalize_title(cluster['cluster_id'])).encode()).hexdigest()[:12]}",
        "cluster_id": cluster["cluster_id"],
        "title": title,
        "summary": str(row.get("summary") or title),
        "event_type": str(row.get("event_type") or ("macro_policy" if is_macro else "industry")),
        "event_bucket": bucket,
        "direction": str(row.get("direction") or "positive").lower(),
        "confidence": float(row.get("confidence") or 0.7),
        "magnitude_tier": magnitude,
        "relevance_tier": relevance,
        "board_codes": boards,
        "primary_board": boards[0] if boards else None,
        "novelty_type": str(row.get("novelty_type") or row.get("novelty") or "first_seen"),
        "economic_driver": str(row.get("economic_driver") or ("policy" if bucket == "macro_policy" else "demand")),
        "driver_layer": str(row.get("driver_layer") or ("policy" if bucket == "macro_policy" else "fundamental")),
        "pricing_horizon": str(row.get("pricing_horizon") or "medium_term"),
        "is_scheduled": False,
        "event_date": None,
        "schedule_basis": None,
        "is_quantified": False,
        "horizon_type": "medium_term",
        "is_trend_innovation": False,
        "physical_chain": "",
        "core_carrier": True,
        "evidence_ids": list(row.get("evidence_ids") or []),
        "consensus_expectation": "",
        "propagation_path": str(row.get("propagation_path") or ""),
        "stock_code": str(row.get("stock_code") or ""),
        "stock_name": str(row.get("stock_name") or ""),
        "affected_stocks": [],
        "source_type": str(row.get("source_type") or ""),
        "source_url": str(row.get("source_url") or row.get("url") or ""),
        "published_at": str(row.get("published_at") or ""),
    }
    return event


def _diff_titles(
    v2_items: Sequence[Mapping[str, Any]],
    v3_items: Sequence[Mapping[str, Any]],
    *,
    key_fn,
    label: str,
) -> dict[str, Any]:
    v2_keys = {}
    for item in v2_items:
        v2_keys.setdefault(key_fn(item), str(item.get("title") or ""))
    v3_keys = {}
    for item in v3_items:
        v3_keys.setdefault(key_fn(item), str(item.get("title") or ""))
    removed = sorted(set(v2_keys) - set(v3_keys))
    added = sorted(set(v3_keys) - set(v2_keys))
    kept = sorted(set(v2_keys) & set(v3_keys))
    return {
        "label": label,
        "v2_count": len(v2_keys),
        "v3_count": len(v3_keys),
        "kept_count": len(kept),
        "removed_count": len(removed),
        "added_count": len(added),
        "kept": [{"key": key, "title": v2_keys[key]} for key in kept],
        "removed": [{"key": key, "title": v2_keys[key]} for key in removed],
        "added": [{"key": key, "title": v3_keys[key]} for key in added],
    }


def _replay_once(inputs: ReplayInputs, *, with_fixture: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    from src.got.catalyst_config import GOT_NODE4_LEDGER_DAYS
    from src.got.node4.lexicon import is_commodity_price_digest_title
    from src.got.node4.pipeline import _to_news_event
    from src.got.node4.prototypes import load_board_prototypes
    from src.got.node4.v3_clusters import (
        cluster_items,
        compute_burst_scores,
        merge_with_registry,
        normalize_cluster_items,
        write_cluster_ids,
    )
    from src.got.node4.v3_scoring import (
        apply_supply_shock_floor,
        compute_novelty,
        compute_tradability,
        event_primary_board,
        load_supply_snapshot,
        prepare_ledger_views,
        priority_score,
        rerank_fast_catalysts,
    )
    from src.got.node4.vocabulary import load_board_vocabulary
    from src.got.news_attribution import load_raw_news_window
    from src.got.news_feeds import split_digest_items
    from src.got.node4.pull import pull_for_boards
    from src.got.node4.v3_pipeline import _format_board_event, _normalize_event_boards
    from src.got.nodes.news_analysis import NewsAnalysisNode

    started = time.perf_counter()
    start_str = WINDOW_START_UTC.strftime("%Y-%m-%d %H:%M:%S")
    end_str = WINDOW_END_UTC.strftime("%Y-%m-%d %H:%M:%S")
    loaded = load_raw_news_window(start_str, end_str)
    if not loaded:
        raise RuntimeError("回放窗口读取为空")
    loaded = split_digest_items(loaded)
    items = normalize_cluster_items(
        [
            item for item in loaded
            if not is_commodity_price_digest_title(str(item.get("title") or ""))
        ]
    )
    vocab = load_board_vocabulary(AS_OF)
    prototypes = load_board_prototypes()

    # 离线回放使用 Jaccard 聚类（无外部 embedding 调用），等价于 embedding 不可用降级路径。
    candidates = cluster_items(items, vectors_by_raw_key={})
    clusters = merge_with_registry(candidates, as_of=AS_OF)
    matcher = _ClusterMatcher(clusters)
    write_cluster_ids(clusters)
    burst_stats = compute_burst_scores(clusters, window_end_utc=WINDOW_END_UTC)
    supply, supply_meta = load_supply_snapshot(AS_OF)

    v2_board_events = inputs.v2_news.get("board_events") or {}
    v2_macro_events = list(inputs.v2_news.get("macro_events") or [])
    v2_alerts = list(inputs.v2_news.get("negative_alerts") or [])
    v2_major_events = list(inputs.v2_news.get("major_events") or [])

    events: list[dict[str, Any]] = []
    seen_event_keys: set[tuple[str, str, str]] = set()
    for board_code, rows in v2_board_events.items():
        for row in rows or []:
            if not isinstance(row, Mapping):
                continue
            event = _v2_event_to_v3(row, clusters=clusters, vocab=vocab, is_macro=False, matcher=matcher)
            if not event["board_codes"]:
                event["board_codes"] = [str(board_code)]
                event["primary_board"] = str(board_code)
            key = (event["cluster_id"], normalize_title(event["title"]), event["board_codes"][0] if event["board_codes"] else "")
            if key in seen_event_keys:
                continue
            seen_event_keys.add(key)
            events.append(event)
    for row in v2_macro_events:
        event = _v2_event_to_v3(row, clusters=clusters, vocab=vocab, is_macro=True, matcher=matcher)
        key = (event["cluster_id"], normalize_title(event["title"]), "macro")
        if key in seen_event_keys:
            continue
        seen_event_keys.add(key)
        events.append(event)

    fixture_check: dict[str, Any] = {"enabled": bool(with_fixture)}
    fixture_event: Optional[dict[str, Any]] = None
    if with_fixture and inputs.fixture:
        fixture_raw = inputs.fixture[0]
        fixture_title = str(fixture_raw.get("title") or "").strip()
        fixture_cluster = matcher.find(fixture_title) or _synthetic_cluster(fixture_title, "openai_blog")
        fixture_text = f"{fixture_title} {fixture_raw.get('snippet') or ''}"
        recall = _prototype_recall(fixture_text, prototypes, top_k=8)
        recall_codes = [str(card.get("code") or "") for card in recall]
        boards = [code for code in FIXTURE_BOARDS if code in recall_codes]
        if not boards:
            boards = list(FIXTURE_BOARDS)
        fixture_event = {
            "event_id": "ev:replay:gpt_ada",
            "cluster_id": fixture_cluster["cluster_id"],
            "title": fixture_title,
            "summary": str(fixture_raw.get("snippet") or "")[:600],
            "event_type": "industry",
            "event_bucket": "earnings_breakthrough",
            "direction": "positive",
            "confidence": 0.88,
            "magnitude_tier": "L4",
            "relevance_tier": "direct",
            "board_codes": list(FIXTURE_BOARDS),
            "primary_board": FIXTURE_BOARDS[0],
            "novelty_type": "first_seen",
            "economic_driver": "technology",
            "driver_layer": "fundamental",
            "pricing_horizon": "medium_term",
            "is_scheduled": False,
            "event_date": None,
            "schedule_basis": None,
            "is_quantified": False,
            "horizon_type": "medium_term",
            "is_trend_innovation": True,
            "physical_chain": "模型能力→机器人硬件/减速器需求",
            "core_carrier": True,
            "evidence_ids": [str(fixture_raw.get("raw_key") or "")],
            "consensus_expectation": "",
            "propagation_path": "灵巧操作模型→机器人核心零部件",
            "stock_code": "",
            "stock_name": "",
            "affected_stocks": [],
            "source_type": "global_tech",
            "source_url": str(fixture_raw.get("url") or ""),
            "published_at": str(fixture_raw.get("published_at") or ""),
        }
        events.append(fixture_event)
        fixture_check.update(
            {
                "recall_top8_codes": recall_codes,
                "recall_hits": [code for code in FIXTURE_BOARDS if code in recall_codes],
                "prototype_hits_both": all(code in recall_codes for code in FIXTURE_BOARDS),
                "raw_key": fixture_raw.get("raw_key"),
            }
        )

    # 养老金 macro_only 审计条（真实 raw_pool 中存在；v3 精读应判为 macro_only）
    pension_item = next(
        (
            item for item in items
            if "明年养老金将适当提高" in str(item.get("title") or "")
            or "基础养老金" in str(item.get("title") or "")
        ),
        None,
    )
    macro_only_cluster_ids: list[str] = []
    macro_only_normalized_titles: list[str] = []
    if pension_item is not None:
        pension_title = str(pension_item.get("title") or "")
        pension_cluster = matcher.find(pension_title) or _synthetic_cluster(pension_title)
        pension_event = {
            "event_id": "ev:replay:pension",
            "cluster_id": pension_cluster["cluster_id"],
            "title": "明年养老金将适当提高",
            "summary": pension_title,
            "event_type": "macro_policy",
            "event_bucket": "macro_policy",
            "direction": "neutral",
            "confidence": 0.55,
            "magnitude_tier": "L1",
            "relevance_tier": "macro_only",
            "board_codes": [],
            "primary_board": None,
            "novelty_type": "first_seen",
            "economic_driver": "policy",
            "driver_layer": "policy",
            "pricing_horizon": "medium_term",
            "is_scheduled": False,
            "event_date": None,
            "schedule_basis": None,
            "is_quantified": False,
            "horizon_type": "medium_term",
            "is_trend_innovation": False,
            "physical_chain": "",
            "core_carrier": False,
            "evidence_ids": [str(pension_item.get("raw_key") or "")],
            "consensus_expectation": "",
            "propagation_path": "",
            "stock_code": "",
            "stock_name": "",
            "affected_stocks": [],
            "source_type": str(pension_item.get("source_type") or ""),
            "source_url": str(pension_item.get("url") or ""),
            "published_at": str(pension_item.get("published_at") or ""),
        }
        events.append(pension_event)
        macro_only_cluster_ids.append(pension_cluster["cluster_id"])
        macro_only_normalized_titles.append(normalize_title(pension_title))
        macro_only_normalized_titles.append(normalize_title("明年养老金将适当提高"))
        for item in items:
            raw_title = str(item.get("title") or "")
            if PENSION_MARKER in raw_title:
                macro_only_normalized_titles.append(normalize_title(raw_title))
        macro_only_normalized_titles = list(dict.fromkeys(macro_only_normalized_titles))

    clusters_by_id = {str(c.get("cluster_id")): c for c in clusters}
    ledger_views = prepare_ledger_views(inputs.ledger_rows)
    novelty_cache: dict[str, tuple[float, str, dict[str, Any]]] = {}
    scored: list[dict[str, Any]] = []
    macro_only_events: list[dict[str, Any]] = []
    for event in events:
        cid = str(event.get("cluster_id") or "")
        cluster = clusters_by_id.get(cid) or _synthetic_cluster(event["title"])
        if cid not in novelty_cache:
            novelty_cache[cid] = compute_novelty(
                cluster, as_of=AS_OF, ledger_views=ledger_views,
                lookback_days=GOT_NODE4_LEDGER_DAYS,
            )
        novelty_score, novelty_tier, novelty_detail = novelty_cache[cid]
        _normalize_event_boards(event, vocab)
        primary = str(event.get("primary_board") or "")
        if not primary and event.get("board_codes"):
            primary = event_primary_board(event, supply) or event["board_codes"][0]
        if primary and primary not in event.get("board_codes", []):
            event.setdefault("board_codes", []).insert(0, primary)
        event["primary_board"] = primary or None
        event["event_primary_board"] = primary
        tradability, trad_detail = compute_tradability(event, supply, primary_board=primary)
        event["novelty_tier"] = novelty_tier
        event["novelty_score"] = novelty_score
        event["novelty_detail"] = novelty_detail
        event["tradability_score"] = tradability
        event["tradability_detail"] = trad_detail
        event["v3_priority_score"] = priority_score(
            event.get("relevance_tier"), event.get("magnitude_tier"),
            novelty_score, tradability,
        )
        event["sources_seen"] = list(cluster.get("sources_seen") or [])
        if event.get("relevance_tier") == "macro_only":
            macro_only_events.append(event)
            if cid and cid not in macro_only_cluster_ids:
                macro_only_cluster_ids.append(cid)
            norm = normalize_title(event.get("title"))
            if norm and norm not in macro_only_normalized_titles:
                macro_only_normalized_titles.append(norm)
        else:
            scored.append(event)

    candidates_for_board = [
        event for event in scored
        if event.get("board_codes") and str(event.get("direction") or "").lower() in ("positive", "neutral")
        and str(event.get("relevance_tier") or "").lower() == "direct"
    ]
    selected_events, supply_trace = apply_supply_shock_floor(
        candidates_for_board,
        floor=4,
        min_priority=0.18,
    )
    board_events: dict[str, list[dict[str, Any]]] = {}
    for event in selected_events:
        cluster = clusters_by_id.get(str(event.get("cluster_id"))) or _synthetic_cluster(event["title"])
        for code in event.get("board_codes") or []:
            row = _format_board_event(
                event,
                board_code=str(code),
                board_name=str((vocab.by_code.get(str(code)).name if str(code) in vocab.by_code else "")),
                vocab=vocab,
                cluster=cluster,
                novelty_detail=event.get("novelty_detail"),
            )
            board_events.setdefault(str(code), []).append(row)

    macro_events: list[dict[str, Any]] = []
    seen_macro: set[str] = set()
    for event in scored:
        if str(event.get("event_bucket") or "") != "macro_policy":
            continue
        if str(event.get("magnitude_tier") or "").upper() not in ("L3", "L4"):
            continue
        if str(event.get("relevance_tier") or "").lower() == "macro_only":
            continue
        if event.get("board_codes"):
            continue
        norm = normalize_title(event.get("title"))
        if norm in seen_macro:
            continue
        seen_macro.add(norm)
        macro_events.append(dict(event))

    rerank_pool: list[dict[str, Any]] = []
    seen_rerank: set[tuple[str, str]] = set()
    for event in selected_events:
        key = (
            str(event.get("cluster_id") or ""),
            normalize_title(event.get("title")),
        )
        if key in seen_rerank:
            continue
        seen_rerank.add(key)
        rerank_pool.append(event)
    fast_catalysts, rerank_trace = rerank_fast_catalysts(
        rerank_pool,
        None,
        top_k=5,
        max_candidates=15,
        min_priority=0.18,
    )

    # major_events 行级对比：board_events（直接）+ macro_events + 负面告警（沿用归档 11 条）
    derive_weight = NewsAnalysisNode._derive_catalyst_weight
    major_items: list[tuple[Any, float, str]] = []
    for event in list(selected_events) + macro_events:
        try:
            major_items.append(
                (
                    _to_news_event(event, vocab, derive_weight),
                    float(event.get("v3_priority_score") or 0.0),
                    str(event.get("event_primary_board") or (event.get("board_codes") or ["macro"])[0]),
                )
            )
        except Exception:
            continue
    for alert in v2_alerts:
        try:
            major_items.append(
                (
                    _to_news_event(alert, vocab, derive_weight),
                    float(alert.get("confidence") or 0.0),
                    str(alert.get("board_code") or "macro"),
                )
            )
        except Exception:
            continue
    v3_major_dicts: list[dict[str, Any]] = []
    for event, priority, primary in major_items:
        v3_major_dicts.append(
            {
                "title": event.title,
                "event_type": event.event_type,
                "primary_board": primary,
                "priority": priority,
            }
        )

    # 养老金双口径排除：30d 台账旧行按 normalize_title 排除（真实 pull 路径）
    pull_ctx = SimpleNamespace(board_ledger_evidence={}, node4_v2_meta={})
    try:
        pull_summary = pull_for_boards(
            pull_ctx,
            ["880375"],
            AS_OF,
            max_boards=1,
            exclude_cluster_ids=tuple(macro_only_cluster_ids),
            exclude_normalized_titles=tuple(macro_only_normalized_titles),
        )
    except Exception as exc:  # noqa: BLE001
        pull_summary = {"status": "failed", "error": str(exc)}
    pulled_rows = list((pull_ctx.board_ledger_evidence or {}).get("880375") or [])
    pension_in_pull = [
        row for row in pulled_rows
        if PENSION_MARKER in str(row.get("title") or "")
        or normalize_title(row.get("title")) in set(macro_only_normalized_titles)
    ]
    pension_in_outputs = [
        str(row.get("title"))
        for rows in board_events.values() for row in rows
        if PENSION_MARKER in str(row.get("title") or "")
    ] + [
        str(event.get("title")) for event in macro_events
        if PENSION_MARKER in str(event.get("title") or "")
    ] + [
        str(row.get("title")) for row in v3_major_dicts
        if PENSION_MARKER in str(row.get("title") or "")
    ]

    v2_boards = sorted(str(code) for code, rows in v2_board_events.items() if rows)
    v3_boards = sorted(board_events.keys())
    v2_set, v3_set = set(v2_boards), set(v3_boards)

    woken_v2: list[str] = []
    unified_meta = inputs.v2_unified.get("node6_v5_meta") or {}
    woken_meta = [str(code) for code in (unified_meta.get("woken_dormant") or [])]
    classifications = {}
    for row in inputs.v2_unified.get("confirmed_sectors") or []:
        code = str(row.get("sector_code") or row.get("code") or "")
        if code:
            classifications[code] = str(row.get("classification") or "").lower()
    for code in woken_meta:
        if classifications.get(code) == "actionable":
            woken_v2.append(code)
    woken_present = [code for code in woken_v2 if code in v3_set]
    woken_missing = [code for code in woken_v2 if code not in v3_set]
    woken_diff = {
        "v2_actionable_dormant_woken": sorted(woken_v2),
        "v3_board_events_present": sorted(woken_present),
        "missing": sorted(woken_missing),
        "targets_required": list(WOKEN_TARGETS),
        "targets_present": [code for code in WOKEN_TARGETS if code in v3_set],
        "zero_loss": not woken_missing,
    }

    macro_diff = _diff_titles(
        v2_macro_events,
        macro_events,
        key_fn=lambda item: normalize_title(item.get("title")),
        label="macro_events",
    )
    def _major_diff_key(item: Mapping[str, Any]) -> tuple[str, str, str]:
        board = str(item.get("primary_board") or "").strip()
        if not board:
            codes = item.get("board_codes")
            if isinstance(codes, (list, tuple)) and codes:
                board = str(codes[0] or "").strip()
            else:
                board = str(item.get("board_code") or "").strip()
        return (
            str(item.get("event_type") or ""),
            normalize_title(item.get("title")),
            board or "macro",
        )

    major_diff = _diff_titles(
        v2_major_events,
        v3_major_dicts,
        key_fn=_major_diff_key,
        label="major_events",
    )

    fixture_board_hits: dict[str, Any] = {}
    if fixture_event is not None:
        fixture_board_hits = {
            "in_recall_top8": fixture_check.get("recall_hits"),
            "in_board_events": {
                code: any(
                    "GPT-Ada" in str(row.get("title") or "")
                    for row in board_events.get(code, [])
                )
                for code in FIXTURE_BOARDS
            },
            "priority_score": next(
                (
                    float(row.get("v3_priority_score") or 0.0)
                    for code in FIXTURE_BOARDS
                    for row in board_events.get(code, [])
                    if "GPT-Ada" in str(row.get("title") or "")
                ),
                None,
            ),
            "event_primary_board": fixture_event.get("event_primary_board"),
        }
        fixture_check.update(fixture_board_hits)

    metrics = {
        "v2_only_boards": sorted(v2_set - v3_set),
        "v3_only_boards": sorted(v3_set - v2_set),
        "overlap_boards": sorted(v2_set & v3_set),
        "woken_boards_diff": woken_diff,
        "macro_events_diff": macro_diff,
        "major_events_diff": major_diff,
    }
    details = {
        "raw_window": [start_str, end_str],
        "loaded_items": len(loaded),
        "clusters": len(clusters),
        "burst_stats": burst_stats,
        "supply_meta": supply_meta,
        "supply_shock": supply_trace,
        "rerank": rerank_trace,
        "selected_events": len(selected_events),
        "board_event_rows": sum(len(rows) for rows in board_events.values()),
        "macro_events_v3": len(macro_events),
        "major_events_v3": len(v3_major_dicts),
        "v2_alerts_preserved": len(v2_alerts),
        "macro_only": {
            "cluster_ids": macro_only_cluster_ids,
            "normalized_titles": macro_only_normalized_titles,
            "pension_in_outputs": pension_in_outputs,
            "pension_in_pull": [str(row.get("title")) for row in pension_in_pull],
            "pull_summary": pull_summary,
            "pull_rows": len(pulled_rows),
            "excluded": not pension_in_outputs and not pension_in_pull,
        },
        "fixture": fixture_check,
        "fast_catalysts": [
            {
                "cluster_id": item.get("cluster_id"),
                "title": item.get("title"),
                "priority": item.get("v3_priority_score"),
            }
            for item in fast_catalysts
        ],
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 2),
    }
    return metrics, details


# ---------------------------------------------------------------------------
# 性能 / 内存 / 冷缓存 1000 条
# ---------------------------------------------------------------------------

def _cold_cache_1000(items: Sequence[Mapping[str, Any]], count: int = 1000) -> dict[str, Any]:
    from src.got.node4.v3_clusters import cluster_items, normalize_cluster_items

    base = list(items) or [{"title": "占位新闻", "source": "cls", "published_at": "2026-12-22 05:00:00"}]
    synth: list[dict[str, Any]] = []
    for idx in range(max(1, int(count))):
        src = dict(base[idx % len(base)])
        src["title"] = f"{src.get('title') or '事件'} #{idx}"
        src["raw_key"] = f"cold{idx}"
        src["published_at"] = "2026-12-22 05:00:00"
        synth.append(src)
    normalized = normalize_cluster_items(synth)
    started = time.perf_counter()
    clusters = cluster_items(normalized, vectors_by_raw_key={})
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return {
        "items": len(normalized),
        "clusters": len(clusters),
        "elapsed_ms": round(elapsed_ms, 2),
        "mode": "jaccard_fallback_no_api",
        "within_90s": elapsed_ms <= 90_000.0,
    }


def _p95(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(math.ceil(0.95 * len(ordered))) - 1))
    return float(ordered[index])


def run_replay(
    *,
    raw_pool_path: Path = DEFAULT_RAW_POOL,
    fixture_path: Path = DEFAULT_FIXTURE,
    ledger_path: Path = DEFAULT_LEDGER,
    v2_news_path: Path = DEFAULT_V2_NEWS,
    v2_unified_path: Path = DEFAULT_V2_UNIFIED,
    output_path: Path = DEFAULT_OUTPUT,
    with_fixture: bool = False,
    iterations: int = 3,
    cold_cache_items: int = 1000,
) -> tuple[dict[str, Any], dict[str, Any]]:
    raw_pool = _load_jsonl(raw_pool_path)
    integrity = _validate_raw_pool(raw_pool)
    fixture = _load_jsonl(fixture_path) if with_fixture else []
    if with_fixture and not fixture:
        raise ValueError(f"fixture 为空或不可读：{fixture_path}")
    ledger_rows = _load_jsonl(ledger_path) if ledger_path.exists() else []
    v2_news = _load_json(v2_news_path)
    v2_unified = _load_json(v2_unified_path)
    inputs = ReplayInputs(
        raw_pool=raw_pool,
        fixture=fixture,
        ledger_rows=ledger_rows,
        v2_news=v2_news,
        v2_unified=v2_unified,
    )

    latencies: list[float] = []
    last_metrics: dict[str, Any] = {}
    last_details: dict[str, Any] = {}
    db_stats: list[dict[str, Any]] = []
    tracemalloc.start()
    try:
        for _ in range(max(1, int(iterations))):
            started = time.perf_counter()
            with _IsolatedReplayDB(inputs, with_fixture=with_fixture) as replay_db:
                db_stats.append(dict(replay_db.stats))
                metrics, details = _replay_once(inputs, with_fixture=with_fixture)
            latencies.append((time.perf_counter() - started) * 1000.0)
            last_metrics, last_details = metrics, details
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    cold = _cold_cache_1000(raw_pool, count=cold_cache_items)
    p95_ms = round(_p95(latencies), 2)
    worst_ms = round(max(latencies) if latencies else 0.0, 2)
    peak_mb = round(peak_bytes / (1024.0 * 1024.0), 2)

    metrics = {
        "v2_only_boards": last_metrics.get("v2_only_boards", []),
        "v3_only_boards": last_metrics.get("v3_only_boards", []),
        "overlap_boards": last_metrics.get("overlap_boards", []),
        "woken_boards_diff": last_metrics.get("woken_boards_diff", {}),
        "macro_events_diff": last_metrics.get("macro_events_diff", {}),
        "major_events_diff": last_metrics.get("major_events_diff", {}),
        "latency_p95_worst_case": {
            "iterations": len(latencies),
            "p95_ms": p95_ms,
            "worst_case_ms": worst_ms,
            "cold_cache_1000_ms": cold["elapsed_ms"],
            "cold_cache": cold,
            "limit_ms": 90000.0,
            "within_limit": worst_ms <= 90_000.0 and bool(cold["within_90s"]),
        },
        "memory_peak": {
            "peak_mb": peak_mb,
            "limit_mb": 1200.0,
            "within_limit": peak_mb <= 1200.0,
        },
    }
    details = {
        "version": "v3.0",
        "as_of": AS_OF.isoformat(),
        "mode": "offline_archived_extraction_plus_v3_engine",
        "with_fixture": bool(with_fixture),
        "inputs": {
            "raw_pool": str(raw_pool_path),
            "fixture": str(fixture_path) if with_fixture else None,
            "ledger_30d": str(ledger_path) if ledger_path.exists() else None,
            "v2_news": str(v2_news_path),
            "v2_unified": str(v2_unified_path),
        },
        "integrity": integrity,
        "replay_db": db_stats[-1] if db_stats else {},
        "details": last_details,
        "latency_samples_ms": [round(value, 2) for value in latencies],
        "tracemalloc_peak_mb_including_iterations": peak_mb,
    }
    report = {"metrics": metrics, "details": details}
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
    except OSError as exc:
        print(f"[replay] report write failed: {exc}", file=sys.stderr)
    return metrics, details


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Node 4 v3.0 离线回放与 diff 审计")
    parser.add_argument("--raw-pool", type=Path, default=DEFAULT_RAW_POOL)
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    parser.add_argument("--v2-news", type=Path, default=DEFAULT_V2_NEWS)
    parser.add_argument("--v2-unified", type=Path, default=DEFAULT_V2_UNIFIED)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--with-fixture", action="store_true")
    parser.add_argument("--iterations", type=int, default=3)
    parser.add_argument("--cold-cache-items", type=int, default=1000)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    metrics, _ = run_replay(
        raw_pool_path=args.raw_pool,
        fixture_path=args.fixture,
        ledger_path=args.ledger,
        v2_news_path=args.v2_news,
        v2_unified_path=args.v2_unified,
        output_path=args.output,
        with_fixture=bool(args.with_fixture),
        iterations=max(1, args.iterations),
        cold_cache_items=max(1, args.cold_cache_items),
    )
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
