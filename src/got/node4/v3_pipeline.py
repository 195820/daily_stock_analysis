# -*- coding: utf-8 -*-
"""Node 4 v3.0 主链路：四阶段流水线 + 三轨一锚事件驱动情报引擎。

开关矩阵由 ``catalyst_config.node4_mode()`` 统一解析；本模块只在 mode == "v3"
时经 ``pipeline.run_v3`` 懒加载调用，v1/v2 行为保持不变。

边界：
- 采集补盲：CLS 隔夜回溯 / global_tech RSS 由采集层提供，本模块负责 global_tech
  合并、72h UTC 窗口加载、先拆早报后过滤；
- 聚类只复用 ``news_retrieval.index_news_clusters`` 内核，不调用 ``read_news()``；
- 精读池硬上限 48（6 批 × 8 簇，并发 3 = 严格 2 波），全局 85s deadline；
- 三轨输出：轨 A ``board_events`` / ``fast_catalysts``，轨 B 日历富化/新建，
  轨 C ``slow_burn_radar``；商品锚只落 ``commodity_snapshot`` trace，
  ``commodity_signals`` 继续给 Node 6；
- 只读旁路全部 fail-open，异常只降级并写 ``node4_v3_trace.json``。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence
from zoneinfo import ZoneInfo

from src.got.catalyst_config import (
    GOT_NODE4_ANNOUNCEMENTS_ENABLED,
    GOT_NODE4_COMMODITY_ENABLED,
    GOT_NODE4_COMMODITY_THRESHOLD_PCT,
    GOT_NODE4_FERMENT_LOOKBACK_DAYS,
    GOT_NODE4_FERMENT_MIN_MENTIONS,
    GOT_NODE4_LEDGER_DAYS,
    GOT_NODE4_V3_DEEPREAD_MAX,
    GOT_NODE4_V3_MIN_PRIORITY,
)
from src.got.node4.announcements import build_announcement_feed
from src.got.node4.commodity import build_commodity_events
from src.got.node4.ledger import (
    EVENT_KIND_ANNOUNCEMENT,
    EVENT_KIND_BUCKET,
    EVENT_KIND_COMMODITY,
    fermenting_clusters,
    ledger_total_items,
    mount_events,
)
from src.got.node4.lexicon import (
    classify_event_bucket,
    is_commodity_price_digest_title,
    is_macro_digest_title,
)
from src.got.node4.negative import (
    SCOPE_KEYS,
    classify_negative_alerts,
    is_hk_routine_disclosure,
    load_board_metrics,
    load_stock_identity,
)
from src.got.node4.normalization import normalize_published_at
from src.got.node4.prototypes import (
    load_board_prototypes,
    prototype_embedding_text,
)
from src.got.node4.v3_anchors import (
    build_commodity_snapshot,
    update_slow_burn_radar,
)
from src.got.node4.v3_clusters import (
    cluster_items,
    cluster_text,
    compute_burst_scores,
    embed_cluster_items,
    merge_with_registry,
    normalize_cluster_items,
    prototype_recall_for_clusters,
    rank_deepread_pool,
    write_cluster_ids,
)
from src.got.node4.v3_extract import (
    backfill_cluster_snippets,
    run_deepread_waves,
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
from src.got.news_attribution import (
    load_raw_news_window,
    update_raw_news_cluster_ids,
)
from src.got.news_feeds import split_digest_items
from src.got.news_retrieval import normalize_title
from src.got.schemas import DataQuality, NewsContext, NewsEvent

from src.got.node4.pipeline import (
    TRACE_DIR as _V2_TRACE_DIR,
    _blocked_symbols,
    _build_board_news_evidence,
    _confidence,
    _dedupe_major_events,
    _direction,
    _evidence_ids,
    _impact_score,
    _is_hotlist_item,
    _load_watchlist,
    _normalize_title,
    _to_news_event,
    _vocab_status_ok,
    _write_trace,
)

logger = logging.getLogger(__name__)

VERSION = "v3.0"
TRACE_FILENAME = "node4_v3_trace.json"
TRACE_DIR = _V2_TRACE_DIR
WINDOW_HOURS = 72
EMBED_DEADLINE_S = 15.0
SELECTED_CLUSTER_EMBED_DEADLINE_S = 5.0
URL_BACKFILL_BUDGET_S = 12.0
DEEPREAD_BATCH_SIZE = 8
DEEPREAD_CONCURRENCY = 3
DEEPREAD_BATCH_TIMEOUT_S = 20.0
RERANK_BUDGET_S = 10.0
GLOBAL_DEADLINE_S = 85.0
LISTWISE_SKIP_AFTER_S = 75.0
SUPPLY_SHOCK_FLOOR = 4

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_MAJOR_EVENT_CONFIDENCE = 0.70


# =============================================================================
# 基础工具
# =============================================================================

def _safe_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return max(0.0, min(1.0, number))


def _as_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if text:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
    return date.today()


def _window_bounds_utc(as_of: date) -> tuple[datetime, datetime]:
    """as_of 当日 13:30 Asia/Shanghai 向前 72h，UTC-naive 边界。"""
    end_local = datetime.combine(as_of, dtime(13, 30), tzinfo=_SHANGHAI_TZ)
    end_utc = end_local.astimezone(timezone.utc).replace(tzinfo=None)
    return end_utc - timedelta(hours=WINDOW_HOURS), end_utc


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _write_v3_trace(as_of: date, payload: Mapping[str, Any]) -> Optional[Path]:
    """原子写 ``data/got_daily/YYYYMMDD/node4_v3_trace.json``（fail-open）。"""
    try:
        day = _as_date(as_of)
        day_dir = TRACE_DIR / day.strftime("%Y%m%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        path = day_dir / TRACE_FILENAME
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, default=str),
            encoding="utf-8",
        )
        os.replace(tmp, path)
        return path
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] trace 落盘失败（已忽略）: %s", exc)
        return None


def _event_cluster_id(event: Mapping[str, Any]) -> str:
    return str(event.get("cluster_id") or "").strip()


def _event_boards(event: Mapping[str, Any]) -> list[str]:
    codes: list[str] = []
    for raw in event.get("board_codes") or []:
        code = str(raw or "").strip()
        if code and code not in codes:
            codes.append(code)
    primary = str(event.get("primary_board") or event.get("event_primary_board") or "").strip()
    if primary and primary not in codes:
        codes.insert(0, primary)
    direct = str(event.get("board_code") or "").strip()
    if direct and direct not in codes:
        codes.insert(0, direct)
    return codes


def _board_name(vocab: Any, code: str) -> str:
    entry = (getattr(vocab, "by_code", {}) or {}).get(str(code))
    return str(getattr(entry, "name", "") or "").strip()


def _normalize_event_boards(event: dict[str, Any], vocab: Any) -> dict[str, Any]:
    codes = _event_boards(event)
    names: dict[str, str] = {}
    valid: list[str] = []
    by_code = getattr(vocab, "by_code", {}) or {}
    for code in codes:
        if code and (not by_code or code in by_code):
            if code not in valid:
                valid.append(code)
            name = _board_name(vocab, code)
            if name:
                names[code] = name
    event["board_codes"] = valid
    event["board_names"] = names
    if valid:
        event["board_code"] = valid[0]
        event["board_name"] = names.get(valid[0], "")
    else:
        event.pop("board_code", None)
        event.pop("board_name", None)
    return event


def _normalize_short_title(node: Any, title: Any) -> str:
    return _normalize_title(node, title)


# =============================================================================
# 采集 / 窗口 / 预处理
# =============================================================================

def _fetch_global_tech_items() -> list[dict[str, Any]]:
    """显式 global_tech RSS 取片（48h 上限 30 条，fail-open）。"""
    try:
        from src.got.intelligence_service import (
            fetch_intelligence_items,
            initialize_builtin_sources,
        )

        # 影子隔离库的 _fetch_news 被绕过时，也确保内置海外源已注册/失效源已停用。
        try:
            initialize_builtin_sources()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v3] intelligence 源初始化失败（继续采集）: %s", exc)
        items = fetch_intelligence_items(days=2, market="global")
        return [dict(item) for item in (items or []) if isinstance(item, Mapping)]
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] global_tech 采集失败（降级跳过）: %s", exc)
        return []


def _merge_extra_items(node: Any, base: list[dict[str, Any]], extra: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not extra:
        return list(base or [])
    merger = getattr(node, "_merge_with_intelligence", None)
    if callable(merger):
        try:
            return list(merger(list(base or []), list(extra)))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v3] global_tech 合并失败（降级追加）: %s", exc)
    seen = {normalize_title(item.get("title")) for item in base or [] if isinstance(item, Mapping)}
    merged = list(base or [])
    for item in extra:
        key = normalize_title(item.get("title"))
        if key and key not in seen:
            seen.add(key)
            merged.append(item)
    return merged


def _fallback_window_items(
    raw_pool: Iterable[Mapping[str, Any]],
    start_dt: datetime,
    end_dt: datetime,
) -> list[dict[str, Any]]:
    start_str = _fmt(start_dt)
    end_str = _fmt(end_dt)
    floor_str = _fmt(start_dt - timedelta(hours=24))
    out: list[dict[str, Any]] = []
    for raw in raw_pool or []:
        if not isinstance(raw, Mapping):
            continue
        item = dict(raw)
        source = str(item.get("source") or "")
        source_type = str(item.get("source_type") or "")
        published = str(item.get("published_at") or "").strip()
        if not published:
            published = normalize_published_at(
                item.get("published_date"), source=source, source_type=source_type,
            )
            if published:
                item["published_at"] = published
        if not published:
            continue
        in_published = start_str <= published <= end_str
        in_late_created = False
        if not in_published and published >= floor_str:
            raw_created = item.get("created_at")
            if isinstance(raw_created, datetime):
                created = _fmt(raw_created)
            else:
                created = normalize_published_at(
                    raw_created, source=source, source_type=source_type,
                )
            if created and start_str <= created <= end_str:
                in_late_created = True
        if not (in_published or in_late_created):
            continue
        out.append(item)
    return out


def _prefilter_v3(items: Iterable[Any]) -> list[dict[str, Any]]:
    """v3 前置过滤：只剔热榜/空标题/纯商品涨跌播报；不可拆综述保留并标 is_digest。"""
    filtered: list[dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        if _is_hotlist_item(item):
            continue
        copy = dict(item)
        title = str(copy.get("title") or "").strip()
        if not title:
            continue
        if is_commodity_price_digest_title(title):
            continue
        if is_macro_digest_title(title) and not copy.get("is_digest"):
            copy["is_digest"] = True
        filtered.append(copy)
    return filtered


def _load_ledger_rows_30d(as_of: date) -> list[dict[str, Any]]:
    try:
        from src.storage import DatabaseManager, Node4BoardLedgerRecord

        cutoff = (as_of - timedelta(days=GOT_NODE4_LEDGER_DAYS)).isoformat()
        columns = tuple(Node4BoardLedgerRecord.__table__.columns)
        with DatabaseManager().session_scope() as session:
            rows = (
                session.query(Node4BoardLedgerRecord)
                .filter(Node4BoardLedgerRecord.last_seen_date >= cutoff)
                .all()
            )
            # session_scope commits and expires ORM instances on exit; copy scalar
            # columns while the session is active so downstream novelty/snapshot
            # views never hit DetachedInstanceError in real runs.
            return [
                {column.name: getattr(record, column.name) for column in columns}
                for record in rows
            ]
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 30d 台账读取失败（降级空）: %s", exc)
        return []


def _load_active_calendar_events(as_of: date) -> list[Any]:
    try:
        from src.got.catalyst_calendar import CatalystCalendarBuilder

        builder = CatalystCalendarBuilder()
        return list(builder._load_active_events(as_of) or [])
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 活跃日历读取失败（降级空）: %s", exc)
        return []


def _make_llm_call(node: Any) -> Callable[[str, str, int], str]:
    """把 NewsAnalysisNode 的 LLM 接口适配成 v3 同步调用（支持 _call_llm_step / _call_llm）。"""

    def _llm_call(prompt: str, task_id: str, max_tokens: int) -> str:
        step_fn = getattr(node, "_call_llm_step", None)
        if callable(step_fn):
            try:
                step = step_fn(
                    prompt,
                    temperature=0.2,
                    max_tokens=max_tokens,
                    task_id=task_id,
                )
            except TypeError:
                step = step_fn(
                    prompt,
                    max_tokens=max_tokens,
                    task_id=task_id,
                )
            status = getattr(step, "status", None)
            finish_reason = str(getattr(step, "finish_reason", None) or "")
            output = str(getattr(step, "output", None) or "")
            if status != "ok" or finish_reason.lower() == "length" or not output.strip():
                raise RuntimeError(
                    f"llm_not_ok:status={status},finish_reason={finish_reason or 'empty'}"
                )
            return output
        fallback = getattr(node, "_call_llm", None)
        if not callable(fallback):
            raise RuntimeError("node 缺少 LLM 调用接口")
        try:
            output = fallback(
                prompt,
                temperature=0.2,
                max_tokens=max_tokens,
                task_id=task_id,
            )
        except TypeError:
            output = fallback(prompt)
        text = "" if output is None else str(output)
        if not text.strip():
            raise RuntimeError("llm_empty_output")
        return text

    return _llm_call


def _safe_feed(factory: Callable[..., Any], *args: Any, **kwargs: Any) -> tuple[list[dict[str, Any]], str]:
    """单个事实源 fail-open 调用（兼容不接收 detail_sink 的旧接口）。"""
    try:
        try:
            events, status = factory(*args, **kwargs)
        except TypeError as exc:
            if "detail_sink" in kwargs and "detail_sink" in str(exc):
                fallback_kwargs = {k: v for k, v in kwargs.items() if k != "detail_sink"}
                events, status = factory(*args, **fallback_kwargs)
            else:
                raise
        return list(events or []), str(status or "failed")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 事实源失败（降级 failed）: %s", exc)
        return [], "failed"


# =============================================================================
# 事件输出构造
# =============================================================================

def _novelty_label(novelty_tier: str) -> str:
    if novelty_tier == "first_seen":
        return "first_seen"
    if novelty_tier == "fermenting":
        return "recurring"
    return "recurring"


def _v3_lifecycle_state(novelty_tier: str) -> str:
    if novelty_tier == "fermenting":
        return "fermenting"
    if novelty_tier == "stale":
        return "fading"
    return "emerging"


def _format_board_event(
    event: Mapping[str, Any],
    *,
    board_code: str,
    board_name: str,
    vocab: Any,
    cluster: Optional[Mapping[str, Any]] = None,
    novelty_detail: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """构造 23 字段齐全的 board_events 行（Node 6 机制枚举不退化为 unknown）。"""
    row = dict(event)
    rep = (cluster or {}).get("representative") or {}
    novelty_tier = str(row.get("novelty_tier") or "first_seen")
    source = str(rep.get("source") or row.get("source") or "")
    row.update(
        {
            "board_code": board_code,
            "board_name": board_name or _board_name(vocab, board_code),
            "board_codes": _event_boards(row),
            "event_bucket": str(row.get("event_bucket") or "earnings_breakthrough"),
            "direction": _direction(row),
            "confidence": _confidence(row),
            "novelty": _novelty_label(novelty_tier),
            "novelty_type": str(row.get("novelty_type") or "first_seen"),
            "economic_driver": str(row.get("economic_driver") or "demand"),
            "driver_layer": str(row.get("driver_layer") or "fundamental"),
            "pricing_horizon": str(row.get("pricing_horizon") or "short_term"),
            "lifecycle_state": _v3_lifecycle_state(novelty_tier),
            "ferment_days": int((novelty_detail or {}).get("age_days") or 1),
            "propagation_path": str(row.get("propagation_path") or "")[:30],
            "evidence_ids": list(row.get("evidence_ids") or []),
            "source_channel": str(row.get("source_channel") or "llm_extracted"),
            "title": str(row.get("title") or rep.get("title") or "").strip(),
            "summary": str(row.get("summary") or "").strip(),
            "source_type": str(row.get("source_type") or rep.get("source_type") or "").strip(),
            "source_url": str(row.get("source_url") or rep.get("url") or "").strip() or None,
            "published_at": str(row.get("published_at") or rep.get("published_at") or "").strip() or None,
            "affected_stocks": list(row.get("affected_stocks") or []),
            "impact_scope": str(row.get("impact_scope") or "sector"),
            "source": source or "unknown",
            "url": str(row.get("source_url") or rep.get("url") or "").strip(),
            "stock_code": str(row.get("stock_code") or "").strip(),
            "event_type": str(row.get("event_type") or "").strip(),
            "v3_priority_score": float(row.get("v3_priority_score") or 0.0),
            "event_primary_board": str(row.get("event_primary_board") or board_code),
        }
    )
    return row


def _dedupe_major_events_v3(
    node: Any,
    items: Sequence[tuple[NewsEvent, float, str]],
) -> list[NewsEvent]:
    """按 ``(event_type, normalize_title, primary_board_or_macro)`` 去重。"""
    kept: dict[tuple[str, str, str], tuple[NewsEvent, float]] = {}
    order: list[tuple[str, str, str]] = []
    for event, priority, primary_board in items:
        board_key = str(primary_board or "").strip()
        if not board_key:
            board_key = event.board_codes[0] if event.board_codes else "macro"
        key = (str(event.event_type or ""), _normalize_title(node, event.title), board_key)
        previous = kept.get(key)
        if previous is None:
            kept[key] = (event, float(priority or 0.0))
            order.append(key)
            continue
        old_event, old_priority = previous
        if float(priority or 0.0) > old_priority or (
            float(priority or 0.0) == old_priority
            and (event.confidence or 0.0) > (old_event.confidence or 0.0)
        ):
            kept[key] = (event, float(priority or 0.0))
    return [kept[key][0] for key in order]


def _embed_prototype_vectors(
    prototypes: Mapping[str, Mapping[str, Any]],
    *,
    deadline_seconds: float,
    stats_sink: Optional[dict[str, Any]] = None,
) -> dict[str, list[float]]:
    """并发复用跨日 embedding 缓存计算 314 原型向量；缺 key/超时静默降级空映射。"""
    if stats_sink is not None:
        stats_sink.setdefault("cards", len(prototypes or {}))
    if not prototypes or deadline_seconds <= 0.2:
        return {}
    try:
        from src.got.news_retrieval import embed_texts_cached_v3

        texts_by_code = {
            str(code): prototype_embedding_text(card)
            for code, card in prototypes.items()
            if isinstance(card, Mapping)
        }
        unique_texts = list(dict.fromkeys(texts_by_code.values()))
        if not unique_texts:
            return {}
        vectors_by_text, embed_stats = embed_texts_cached_v3(
            unique_texts,
            deadline_seconds=max(0.2, float(deadline_seconds)),
            max_miss=len(unique_texts),
        )
        if stats_sink is not None:
            stats_sink.update(dict(embed_stats or {}))
            stats_sink["vectors"] = len(vectors_by_text)
        return {
            code: list(vectors_by_text[text])
            for code, text in texts_by_code.items()
            if text in vectors_by_text
        }
    except Exception as exc:  # noqa: BLE001 — 语义召回不可用时降级词法
        logger.warning("[Node 4 v3] 原型语义向量不可用（降级词法召回）: %s", exc)
        if stats_sink is not None:
            stats_sink["error"] = str(exc)
        return {}


def _selected_cluster_embedding_text(cluster: Mapping[str, Any]) -> str:
    rep = cluster.get("representative") or {}
    rep = rep if isinstance(rep, Mapping) else {}
    parts: list[str] = []
    title = str(rep.get("title") or "").strip()
    if title:
        parts.append(title)
    for member in list(cluster.get("members") or [])[:3]:
        if not isinstance(member, Mapping):
            continue
        member_title = str(member.get("title") or "").strip()
        if member_title and member_title not in parts:
            parts.append(member_title)
    return " ".join(parts)


def _embed_selected_cluster_vectors(
    selected_clusters: Sequence[Mapping[str, Any]],
    existing_vectors: Mapping[str, Sequence[float]],
    *,
    deadline_seconds: float,
    stats_sink: Optional[dict[str, Any]] = None,
) -> dict[str, list[float]]:
    """为精读池中无成员向量的旧簇补嵌簇代表向量（≤48，独立预算 fail-open）。

    这一步解决冷缓存仅嵌最新 300 条时，72h 窗口内较早催化簇没有向量而被迫
    退化为词法空候选的问题；结果按 cluster_id 写入向量表。
    """
    if not selected_clusters or deadline_seconds <= 0.2:
        return {}
    missing: list[tuple[str, str]] = []
    for cluster in selected_clusters:
        if not isinstance(cluster, Mapping):
            continue
        cid = str(cluster.get("cluster_id") or "")
        if not cid or cid in existing_vectors:
            continue
        has_member_vec = any(
            str(member.get("raw_key") or "") in existing_vectors
            for member in (cluster.get("members") or [])
            if isinstance(member, Mapping)
        )
        if not has_member_vec:
            rep = cluster.get("representative") or {}
            if isinstance(rep, Mapping) and str(rep.get("raw_key") or "") in existing_vectors:
                has_member_vec = True
        if has_member_vec:
            continue
        text = _selected_cluster_embedding_text(cluster)
        if text:
            missing.append((cid, text))
    if stats_sink is not None:
        stats_sink["missing_clusters"] = len(missing)
    if not missing:
        return {}
    try:
        from src.got.news_retrieval import embed_texts_cached_v3

        texts = list(dict.fromkeys(text for _cid, text in missing))
        vectors_by_text, embed_stats = embed_texts_cached_v3(
            texts,
            deadline_seconds=max(0.2, float(deadline_seconds)),
            max_miss=len(texts),
            batch_size=25,
            max_workers=4,
        )
        if stats_sink is not None:
            stats_sink.update(dict(embed_stats or {}))
            stats_sink["vectors"] = len(vectors_by_text)
        return {
            cid: list(vectors_by_text[text])
            for cid, text in missing
            if text in vectors_by_text
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 精读池簇向量补嵌失败（降级 word/lexical）: %s", exc)
        if stats_sink is not None:
            stats_sink["error"] = str(exc)
        return {}


def _attach_holding_primary_candidates(
    clusters: Sequence[Mapping[str, Any]],
    holdings_context: Any,
    prototypes: Mapping[str, Mapping[str, Any]],
) -> None:
    """为持仓主驱动板做轻量 P1 候选匹配（完整 Top12 召回留给精读池）。"""
    if not clusters or not prototypes or holdings_context is None:
        return
    positions = list(getattr(holdings_context, "positions", None) or [])
    if not positions:
        return
    cards: list[tuple[str, Mapping[str, Any]]] = []
    seen_codes: set[str] = set()
    for position in positions:
        code = str(getattr(position, "primary_board_code", "") or "").strip()
        if not code or code in seen_codes:
            continue
        card = prototypes.get(code)
        if isinstance(card, Mapping):
            seen_codes.add(code)
            cards.append((code, card))
    if not cards:
        return
    from src.got.node4.prototypes import lexical_recall_score

    for cluster in clusters:
        if not isinstance(cluster, dict):
            continue
        rep = cluster.get("representative") or {}
        titles = [str(rep.get("title") or "")]
        for member in (cluster.get("members") or [])[:3]:
            if isinstance(member, Mapping):
                titles.append(str(member.get("title") or ""))
        text = " ".join(title for title in titles if title)
        if not text:
            continue
        existing = list(cluster.get("prototype_candidates") or [])
        existing_codes = {
            str(card.get("code") or "") for card in existing if isinstance(card, Mapping)
        }
        for code, card in cards:
            if code in existing_codes:
                continue
            score = lexical_recall_score(text, card)
            if score > 0.0:
                existing.append(
                    {
                        "code": code,
                        "name": str(card.get("name") or ""),
                        "score": round(float(score), 6),
                        "method": "holding_primary",
                    }
                )
                existing_codes.add(code)
        cluster["prototype_candidates"] = existing


# =============================================================================
# 主链路
# =============================================================================

async def run_v3(
    node: Any,
    bar_complete: bool,
    as_of: date,
    holdings_context: Any = None,
) -> NewsContext:
    """Node 4 v3.0 主链路（由 ``NewsAnalysisNode.run`` 在 mode == "v3" 时调用）。"""
    business_date = _as_date(as_of)
    timings: dict[str, float] = {}
    trace_payload: dict[str, Any] = {"version": VERSION, "as_of": business_date.isoformat()}

    # ── 1. 采集（核心源 + global_tech + 早报先拆条） ──
    raw_news, raw_pool, data_quality = await node._fetch_news(
        skip_sources=("newsnow", "nga_forum", "ths_hot")
    )
    global_tech_started = time.monotonic()
    global_items = await asyncio.to_thread(_fetch_global_tech_items)
    timings["global_tech_ms"] = round((time.monotonic() - global_tech_started) * 1000.0, 2)
    if global_items:
        raw_news = _merge_extra_items(node, raw_news, global_items)
        raw_pool = _merge_extra_items(node, raw_pool, global_items)
    try:
        raw_pool = split_digest_items(raw_pool)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 早报拆条失败（保持原池）: %s", exc)
    try:
        node._persist_raw_news(raw_pool, as_of=business_date)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 原始新闻持久化失败（已忽略）: %s", exc)

    window_start, window_end = _window_bounds_utc(business_date)
    start_str, end_str = _fmt(window_start), _fmt(window_end)
    try:
        window_items = await asyncio.to_thread(
            load_raw_news_window, start_str, end_str,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 72h 窗口读取失败（回退 raw_pool）: %s", exc)
        window_items = []
    if not window_items:
        window_items = _fallback_window_items(raw_pool, window_start, window_end)
    try:
        window_items = split_digest_items(window_items)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 窗口早报拆条失败（保持原池）: %s", exc)
    items = _prefilter_v3(window_items)
    if not items:
        items = _prefilter_v3(_fallback_window_items(raw_pool, window_start, window_end))
    items = normalize_cluster_items(items)

    vocab = load_board_vocabulary(business_date)
    prototypes = load_board_prototypes()

    # ── 2. 聚类（72h / 30d 注册表 / 回写 / 共振 / 原型召回 / 硬上限 48） ──
    stage_start = time.monotonic()
    deadline = stage_start + GLOBAL_DEADLINE_S
    vectors: dict[str, list[float]] = {}
    embed_stats: dict[str, Any] = {}
    clusters: list[dict[str, Any]] = []
    proto_vectors: dict[str, list[float]] = {}
    proto_embed_stats: dict[str, Any] = {}
    proto_task: Optional[asyncio.Future] = None
    try:
        embed_started = time.monotonic()
        if prototypes:
            # 与簇文本 embedding 并行起步，避免 314 原型向量被 15s 共享预算挤掉。
            proto_task = asyncio.create_task(
                asyncio.to_thread(
                    _embed_prototype_vectors,
                    prototypes,
                    deadline_seconds=EMBED_DEADLINE_S,
                    stats_sink=proto_embed_stats,
                )
            )
        vectors, embed_stats = await asyncio.to_thread(
            embed_cluster_items,
            items,
            deadline_seconds=EMBED_DEADLINE_S,
            max_miss=300,
            batch_size=25,
            max_workers=4,
        )
        timings["embed_ms"] = round((time.monotonic() - embed_started) * 1000.0, 2)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] embedding 阶段失败（降级 Jaccard）: %s", exc)
        embed_stats = {"error": str(exc)}
    try:
        t0 = time.monotonic()
        candidates = cluster_items(items, vectors_by_raw_key=vectors)
        timings["cluster_ms"] = round((time.monotonic() - t0) * 1000.0, 2)
        t1 = time.monotonic()
        clusters = await asyncio.to_thread(
            merge_with_registry, candidates, as_of=business_date,
        )
        timings["registry_ms"] = round((time.monotonic() - t1) * 1000.0, 2)
        t2 = time.monotonic()
        await asyncio.to_thread(write_cluster_ids, clusters)
        timings["write_cluster_ids_ms"] = round((time.monotonic() - t2) * 1000.0, 2)
        t3 = time.monotonic()
        burst_stats = await asyncio.to_thread(
            compute_burst_scores, clusters, window_end_utc=window_end,
        )
        timings["burst_ms"] = round((time.monotonic() - t3) * 1000.0, 2)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 聚类/注册表失败（降级空）: %s", exc)
        clusters = []
        burst_stats = {}

    _attach_holding_primary_candidates(clusters, holdings_context, prototypes)

    t_rank = time.monotonic()
    active_events = await asyncio.to_thread(_load_active_calendar_events, business_date)
    selected_clusters, rank_meta = rank_deepread_pool(
        clusters,
        holdings_context=holdings_context,
        active_events=active_events,
        max_pool=GOT_NODE4_V3_DEEPREAD_MAX,
        prototypes=prototypes,
        as_of=business_date,
    )
    timings["rank_ms"] = round((time.monotonic() - t_rank) * 1000.0, 2)
    if proto_task is not None:
        try:
            proto_vectors = await proto_task
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v3] 原型向量任务失败（降级词法召回）: %s", exc)
            proto_vectors = {}
    embed_stats["prototype_embedding"] = dict(proto_embed_stats or {})
    embed_stats["prototype_cards"] = len(prototypes or {})
    embed_stats["prototype_vectors"] = len(proto_vectors)
    cluster_vectors_for_recall: dict[str, list[float]] = dict(vectors)
    if selected_clusters and proto_vectors:
        selected_embed_stats: dict[str, Any] = {}
        remaining_selected_embed = max(
            0.2,
            min(
                SELECTED_CLUSTER_EMBED_DEADLINE_S,
                deadline - time.monotonic() - 40.0,
            ),
        )
        if deadline - time.monotonic() - 40.0 > 0.2:
            try:
                extra_vectors = await asyncio.to_thread(
                    _embed_selected_cluster_vectors,
                    selected_clusters,
                    vectors,
                    deadline_seconds=remaining_selected_embed,
                    stats_sink=selected_embed_stats,
                )
                cluster_vectors_for_recall.update(extra_vectors)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[Node 4 v3] 精读池簇向量补嵌失败（降级词法）: %s", exc)
                selected_embed_stats["error"] = str(exc)
        embed_stats["selected_cluster_backfill"] = dict(selected_embed_stats)
    if selected_clusters:
        t_recall = time.monotonic()
        try:
            prototype_recall_for_clusters(
                selected_clusters,
                prototypes,
                prototype_vectors_by_code=proto_vectors,
                cluster_vectors_by_raw_key=cluster_vectors_for_recall,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v3] 原型召回失败（降级空）: %s", exc)
        timings["recall_ms"] = round((time.monotonic() - t_recall) * 1000.0, 2)

    # URL 正文补读（Top 簇；预算 ≤12s，为精读与重排留足时间）
    backfill_stats: dict[str, Any] = {}
    if selected_clusters:
        t_backfill = time.monotonic()
        remaining = deadline - time.monotonic() - 40.0
        if remaining > 0.5:
            try:
                backfill_stats = await asyncio.to_thread(
                    backfill_cluster_snippets,
                    selected_clusters,
                    max_clusters=len(selected_clusters),
                    concurrency=4,
                    per_call_timeout=4.0,
                    total_budget_seconds=min(URL_BACKFILL_BUDGET_S, remaining),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("[Node 4 v3] URL 正文补读失败（已忽略）: %s", exc)
        timings["backfill_ms"] = round((time.monotonic() - t_backfill) * 1000.0, 2)

    # ── 3. 精读（≤48 簇、严格 2 波） ──
    llm_call = _make_llm_call(node)
    prototypes_by_cluster = {
        str(cluster.get("cluster_id")): list(cluster.get("prototype_candidates") or [])
        for cluster in selected_clusters
    }
    deepread_events: list[dict[str, Any]] = []
    deepread_stats: dict[str, Any] = {}
    try:
        deepread_started = time.monotonic()
        deepread_events, deepread_stats = await asyncio.to_thread(
            run_deepread_waves,
            selected_clusters,
            prototypes_by_cluster,
            llm_call,
            as_of=business_date,
            batch_size=DEEPREAD_BATCH_SIZE,
            concurrency=DEEPREAD_CONCURRENCY,
            batch_timeout_s=DEEPREAD_BATCH_TIMEOUT_S,
            deadline_monotonic=deadline,
        )
        timings["deepread_ms"] = round((time.monotonic() - deepread_started) * 1000.0, 2)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 精读失败（降级空事件）: %s", exc)
        deepread_stats = {"error": str(exc)}

    clusters_by_id = {str(c.get("cluster_id")): c for c in clusters}
    supply, supply_meta = load_supply_snapshot(business_date)
    ledger_rows = await asyncio.to_thread(_load_ledger_rows_30d, business_date)
    ledger_views = await asyncio.to_thread(prepare_ledger_views, ledger_rows)
    novelty_cache: dict[str, tuple[float, str, dict[str, Any]]] = {}
    novelty_distribution: dict[str, int] = {"first_seen": 0, "fermenting": 0, "stale": 0}

    scored_events: list[dict[str, Any]] = []
    macro_only_events: list[dict[str, Any]] = []
    indirect_events: list[dict[str, Any]] = []
    macro_only_cluster_ids: list[str] = []
    macro_only_normalized_titles: list[str] = []
    for raw_event in deepread_events or []:
        if not isinstance(raw_event, Mapping):
            continue
        event = dict(raw_event)
        cluster = clusters_by_id.get(_event_cluster_id(event))
        if not cluster:
            continue
        cluster_id = _event_cluster_id(event)
        if cluster_id not in novelty_cache:
            try:
                novelty_cache[cluster_id] = compute_novelty(
                    cluster,
                    as_of=business_date,
                    ledger_views=ledger_views,
                    lookback_days=GOT_NODE4_LEDGER_DAYS,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("[Node 4 v3] novelty 计算失败（fallback first_seen）: %s", exc)
                novelty_cache[cluster_id] = (1.0, "first_seen", {})
        novelty_score, novelty_tier, novelty_detail = novelty_cache[cluster_id]
        novelty_distribution[novelty_tier] = novelty_distribution.get(novelty_tier, 0) + 1

        _normalize_event_boards(event, vocab)
        primary = str(event.get("primary_board") or "").strip()
        if not primary:
            primary = event_primary_board(event, supply) or (event.get("board_codes") or [""])[0]
        event["event_primary_board"] = primary
        if primary and not event.get("primary_board"):
            event["primary_board"] = primary

        tradability, trad_detail = compute_tradability(
            event, supply, primary_board=primary,
        )
        priority = priority_score(
            event.get("relevance_tier"), event.get("magnitude_tier"),
            novelty_score, tradability,
        )
        event.update(
            {
                "novelty_tier": novelty_tier,
                "novelty_score": novelty_score,
                "novelty_detail": novelty_detail,
                "v3_priority_score": priority,
                "tradability_score": tradability,
                "tradability_detail": trad_detail,
                "sources_seen": list(cluster.get("sources_seen") or []),
            }
        )
        relevance = str(event.get("relevance_tier") or "").strip().lower()
        if relevance == "macro_only":
            event["board_codes"] = []
            event["board_code"] = ""
            event["macro_only"] = True
            macro_only_events.append(event)
            if cluster_id and cluster_id not in macro_only_cluster_ids:
                macro_only_cluster_ids.append(cluster_id)
            norm_title = normalize_title(event.get("title"))
            if norm_title and norm_title not in macro_only_normalized_titles:
                macro_only_normalized_titles.append(norm_title)
            if cluster:
                for member in [cluster.get("representative") or {}] + list(cluster.get("members") or []):
                    if not isinstance(member, Mapping):
                        continue
                    member_norm = normalize_title(member.get("title"))
                    if member_norm and member_norm not in macro_only_normalized_titles:
                        macro_only_normalized_titles.append(member_norm)
        elif relevance == "indirect_1hop":
            indirect_events.append(event)
        else:
            scored_events.append(event)

    # direct 事件（含负数）挂载台账/负面门禁；macro_only 绝不入账。
    direct_events = [e for e in scored_events if str(e.get("relevance_tier") or "").lower() == "direct"]

    # 商品 / 公告异步源与聚类并行后的收集（各自 fail-open）
    commodity_detail: dict[str, Any] = {}
    (ann_events, ann_status), (com_events, com_status) = await asyncio.gather(
        asyncio.to_thread(
            _safe_feed,
            build_announcement_feed,
            business_date,
            vocab,
            enabled=GOT_NODE4_ANNOUNCEMENTS_ENABLED,
        ),
        asyncio.to_thread(
            _safe_feed,
            build_commodity_events,
            business_date,
            vocab,
            enabled=GOT_NODE4_COMMODITY_ENABLED,
            threshold_pct=GOT_NODE4_COMMODITY_THRESHOLD_PCT,
            detail_sink=commodity_detail,
        ),
    )
    ann_events = list(ann_events or [])
    com_events = list(com_events or [])
    commodity_signals = list(com_events)
    blocked_symbols = _blocked_symbols(ann_events)
    if ann_events:
        try:
            mount_events(ann_events, vocab, business_date, event_kind=EVENT_KIND_ANNOUNCEMENT)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v3] 公告挂载失败（已忽略）: %s", exc)
    if com_events:
        try:
            mount_events(com_events, vocab, business_date, event_kind=EVENT_KIND_COMMODITY)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v3] 商品事件挂载失败（已忽略）: %s", exc)

    # 精读 direct 事件挂载台账（macro_only/indirect_1hop 不入账）
    ledger_events = [
        dict(event) for event in direct_events
        if event.get("board_codes")
    ]
    if ledger_events:
        try:
            mount_events(ledger_events, vocab, business_date, event_kind=EVENT_KIND_BUCKET)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v3] 精读事件挂载失败（已忽略）: %s", exc)

    # ── 4. 负面门禁 ──
    negative_candidates: list[dict[str, Any]] = [
        event for event in direct_events if _direction(event) == "negative"
    ]
    negative_candidates.extend(ann_events)
    negative_candidates.extend(event for event in com_events if _direction(event) == "negative")
    kept_candidates: list[dict[str, Any]] = []
    hk_routine_filtered = 0
    for candidate in negative_candidates:
        if isinstance(candidate, Mapping):
            url = candidate.get("url") or candidate.get("source_url") or ""
            if is_hk_routine_disclosure(candidate.get("title"), url):
                hk_routine_filtered += 1
                continue
        kept_candidates.append(candidate)
    try:
        board_metrics = load_board_metrics(business_date, vocab)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 防御供数画像读取失败（降级空）: %s", exc)
        board_metrics = {}
    try:
        stock_name_index, stock_boards = load_stock_identity(business_date)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 个股身份快照读取失败（降级空）: %s", exc)
        stock_name_index, stock_boards = {}, {}
    watchlist = _load_watchlist()
    negative_trace: dict[str, Any] = {}
    try:
        alerts, suppressed, counts = classify_negative_alerts(
            kept_candidates,
            holdings_context,
            vocab,
            board_metrics,
            as_of=business_date,
            watchlist=watchlist,
            stock_name_index=stock_name_index,
            stock_boards=stock_boards,
            trace=negative_trace,
        )
    except TypeError:
        try:
            alerts, suppressed, counts = classify_negative_alerts(
                kept_candidates,
                holdings_context,
                vocab,
                board_metrics,
                as_of=business_date,
                watchlist=watchlist,
                stock_name_index=stock_name_index,
                stock_boards=stock_boards,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v3] 负面告警分类失败（降级空）: %s", exc)
            alerts, suppressed = [], []
            counts = {scope: 0 for scope in SCOPE_KEYS}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 负面告警分类失败（降级空）: %s", exc)
        alerts, suppressed = [], []
        counts = {scope: 0 for scope in SCOPE_KEYS}
    alerts = list(alerts or [])
    suppressed = list(suppressed or [])
    counts = dict(counts or {})
    suppressed_by_kind: dict[str, list[dict[str, Any]]] = {}
    for row in suppressed:
        kind = str(row.get("event_kind") or "raw_news")
        suppressed_by_kind.setdefault(kind, []).append(row)
    for kind, rows in suppressed_by_kind.items():
        try:
            mount_events(rows, vocab, business_date, event_kind=kind)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v3] 静默入账挂载失败（%s，已忽略）: %s", kind, exc)

    # ── 5. 打分产出：supply_shock 保底 + board_events + fast_catalysts ──
    candidates_for_board = [
        event for event in direct_events
        if event.get("board_codes") and _direction(event) in ("positive", "neutral")
    ]
    selected_events, supply_trace = apply_supply_shock_floor(
        candidates_for_board,
        floor=SUPPLY_SHOCK_FLOOR,
        min_priority=GOT_NODE4_V3_MIN_PRIORITY,
    )

    board_events: dict[str, list[dict[str, Any]]] = {}
    for event in selected_events:
        cluster = clusters_by_id.get(_event_cluster_id(event))
        for code in _event_boards(event):
            row = _format_board_event(
                event,
                board_code=code,
                board_name=_board_name(vocab, code),
                vocab=vocab,
                cluster=cluster,
                novelty_detail=event.get("novelty_detail"),
            )
            board_events.setdefault(code, []).append(row)

    macro_events: list[dict[str, Any]] = []
    seen_macro: set[str] = set()
    for event in direct_events:
        if str(event.get("event_bucket") or "") != "macro_policy":
            continue
        if str(event.get("magnitude_tier") or "").upper() not in ("L4", "L3"):
            continue
        if str(event.get("relevance_tier") or "").lower() == "macro_only":
            continue
        # 有明确板块归属的宏观政策已进入 board_events；macro_events 保留纯宏观/无板实质政策。
        if event.get("board_codes"):
            continue
        key = normalize_title(event.get("title"))
        if key and key in seen_macro:
            continue
        if key:
            seen_macro.add(key)
        macro_events.append(dict(event))

    # Listwise 重排 Top5（≤5 跳过；已用 ≥75s 跳过；失败确定性补齐）
    rerank_trace: dict[str, Any] = {}
    unique_rerank_pool: list[dict[str, Any]] = []
    seen_rerank_keys: set[tuple[str, str]] = set()
    for event in selected_events:
        cid = _event_cluster_id(event)
        rerank_key = (cid, normalize_title(event.get("title")))
        if rerank_key in seen_rerank_keys:
            continue
        seen_rerank_keys.add(rerank_key)
        primary = str(event.get("event_primary_board") or "").strip()
        if primary and not event.get("board_code"):
            event = dict(event)
            event["board_code"] = primary
            event["board_name"] = _board_name(vocab, primary)
        unique_rerank_pool.append(event)
    llm_for_rerank = None
    elapsed = time.monotonic() - stage_start
    if len(unique_rerank_pool) > 5 and elapsed < LISTWISE_SKIP_AFTER_S:
        timeout_s = min(RERANK_BUDGET_S, max(0.5, deadline - time.monotonic()))

        def _rerank_llm(prompt: str) -> str:
            return llm_call(prompt, "node4.v3_rerank", 1200)

        llm_for_rerank = _rerank_llm
    else:
        timeout_s = RERANK_BUDGET_S
    try:
        rerank_started = time.monotonic()
        fast_catalysts, rerank_trace = await asyncio.to_thread(
            rerank_fast_catalysts,
            unique_rerank_pool,
            llm_for_rerank,
            top_k=5,
            max_candidates=15,
            min_priority=GOT_NODE4_V3_MIN_PRIORITY,
            timeout_s=timeout_s,
        )
        timings["rerank_ms"] = round((time.monotonic() - rerank_started) * 1000.0, 2)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] Listwise 重排失败（确定性回退）: %s", exc)
        deterministic = sorted(
            unique_rerank_pool,
            key=lambda e: (-float(e.get("v3_priority_score") or 0.0), str(e.get("cluster_id") or "")),
        )
        fast_catalysts = deterministic[:5]
        rerank_trace = {"rerank_fallback_reason": f"exception:{exc}", "llm_used": False}

    # ── 6. 证据投影 / major_events / 风险评分 ──
    by_code = getattr(vocab, "by_code", {}) or {}
    board_news_evidence = _build_board_news_evidence(board_events, alerts, by_code)
    major_items: list[tuple[NewsEvent, float, str]] = []
    derive_weight = getattr(node, "_derive_catalyst_weight")
    for event in selected_events:
        try:
            major_items.append((
                _to_news_event(event, vocab, derive_weight),
                float(event.get("v3_priority_score") or 0.0),
                str(event.get("event_primary_board") or (event.get("board_codes") or [""])[0]),
            ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v3] board 事件转 NewsEvent 失败（已跳过）: %s", exc)
    for event in macro_events:
        try:
            major_items.append((
                _to_news_event(event, vocab, derive_weight),
                float(event.get("v3_priority_score") or 0.0),
                "macro",
            ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v3] macro 事件转 NewsEvent 失败（已跳过）: %s", exc)
    for alert in alerts:
        try:
            major_items.append((
                _to_news_event(alert, vocab, derive_weight),
                _confidence(alert),
                str(alert.get("board_code") or "macro"),
            ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v3] 告警转 NewsEvent 失败（已跳过）: %s", exc)
    major_events = _dedupe_major_events_v3(node, major_items)
    try:
        node._assign_stable_event_ids(major_events, business_date)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 稳定事件 ID 生成失败（已忽略）: %s", exc)
    try:
        node._save_events_to_db(major_events, raw_news, as_of=business_date)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 事件持久化失败（已忽略）: %s", exc)

    batches_total = int(deepread_stats.get("batches_total", 0) or 0)
    failed_batches = (
        int(deepread_stats.get("batch_timeouts", 0) or 0)
        + int(deepread_stats.get("parse_failures", 0) or 0)
    )
    negative_risk_failed = bool(selected_clusters) and (
        bool(deepread_stats.get("error"))
        or (batches_total > 0 and failed_batches >= batches_total and not deepread_events)
    )
    impact_score = _impact_score(node, major_events)
    if negative_risk_failed:
        impact_score = min(impact_score, 0.0)
    overall_impact = node._score_to_impact(impact_score)

    key_risks: list[str] = []
    for alert in alerts:
        text = str(alert.get("summary") or alert.get("title") or "").strip()
        if text and text not in key_risks:
            key_risks.append(text)
    for event in major_events:
        if event.sentiment != "negative":
            continue
        text = str(event.summary or event.title).strip()
        if text and text not in key_risks:
            key_risks.append(text)
    key_risks = key_risks[:5]
    if not key_risks:
        try:
            key_risks = list(node._parse_risks("", major_events) or [])
        except Exception:  # noqa: BLE001
            key_risks = []

    # ── 7. 轨 B 日历 / 轨 C 慢变量 / 商品锚 / 发酵簇 ──
    catalyst_calendar = None
    calendar_v3_summary: dict[str, Any] = {}
    try:
        from src.got.catalyst_calendar import CatalystCalendarBuilder, apply_v3_calendar_events

        builder = CatalystCalendarBuilder(got_runtime=getattr(node, "got_runtime", None))
        catalyst_calendar = await builder.build_calendar(
            target_date=business_date, bar_complete=bar_complete,
        )
        calendar_input = [
            event for event in scored_events + indirect_events
            if str(event.get("relevance_tier") or "").lower() != "macro_only"
        ]
        calendar_v3_summary = await asyncio.to_thread(
            apply_v3_calendar_events,
            calendar_input,
            target_date=business_date,
            bar_complete=bar_complete,
            existing_events=list(getattr(catalyst_calendar, "events", []) or []),
            builder=builder,
        )
        if (
            isinstance(calendar_v3_summary, Mapping)
            and int(calendar_v3_summary.get("created") or 0)
            + int(calendar_v3_summary.get("enriched") or 0) > 0
        ):
            try:
                loaded = list(builder._load_active_events(business_date) or [])
                if hasattr(catalyst_calendar, "model_copy"):
                    catalyst_calendar = catalyst_calendar.model_copy(update={"events": loaded})
                else:
                    catalyst_calendar.events = loaded
            except Exception as exc:  # noqa: BLE001
                logger.warning("[Node 4 v3] 日历回读合并失败（保留原日历）: %s", exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 催化剂日历构建/应用失败（已降级）: %s", exc)

    slow_burn_radar: list[dict[str, Any]] = []
    if indirect_events:
        try:
            slow_burn_radar = await asyncio.to_thread(
                update_slow_burn_radar, indirect_events, as_of=business_date,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v3] 慢变量池更新失败（降级空）: %s", exc)

    commodity_snapshot: dict[str, Any] = {}
    try:
        ledger_recent = await asyncio.to_thread(_load_ledger_rows_30d, business_date)
        news_titles = [str(item.get("title") or "") for item in items if item.get("title")]
        commodity_snapshot = await asyncio.to_thread(
            build_commodity_snapshot,
            business_date,
            vocab,
            board_ledger_rows=ledger_recent,
            slow_burn_rows=slow_burn_radar,
            news_titles=news_titles,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 商品快照构建失败（降级空）: %s", exc)

    try:
        clusters_fermenting = fermenting_clusters(
            business_date,
            lookback_days=GOT_NODE4_FERMENT_LOOKBACK_DAYS,
            min_mentions=GOT_NODE4_FERMENT_MIN_MENTIONS,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 发酵簇读取失败（降级空）: %s", exc)
        clusters_fermenting = []
    try:
        ledger_total = ledger_total_items(business_date, days=GOT_NODE4_LEDGER_DAYS)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 台账总量读取失败（降级 0）: %s", exc)
        ledger_total = 0

    try:
        node._write_attention_shadow()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] attention 影子失败（已忽略）: %s", exc)

    # ── 8. 质量 / 状态 / trace ──
    try:
        from src.got import news_feeds as _news_feeds

        getter = getattr(_news_feeds, "get_last_feed_diagnostics", None)
        feed_diagnostics = getter() if callable(getter) else {}
        if not isinstance(feed_diagnostics, dict):
            feed_diagnostics = {}
    except Exception:  # noqa: BLE001
        feed_diagnostics = {}
    feed_diagnostics = dict(feed_diagnostics)
    global_tech_by_source: dict[str, Any] = {}
    try:
        from src.got.intelligence_service import get_last_global_tech_diagnostics

        global_tech_by_source = get_last_global_tech_diagnostics()
    except Exception:  # noqa: BLE001
        global_tech_by_source = {}
    feed_diagnostics["global_tech"] = {
        "status": "ok" if global_items else "empty",
        "count": len(global_items),
        "by_source": global_tech_by_source,
    }

    feed_status = {"announcements": ann_status, "commodity": com_status}
    commodity_feed_detail = {
        "raw_rows": 0, "valid_rows": 0, "null_count": 0,
        "exact_coverage": None, "root_coverage": None,
        "reason": None, "history_gap_days": None,
    }
    commodity_feed_detail.update(commodity_detail or {})
    feed_detail = {"commodity": commodity_feed_detail}

    if isinstance(data_quality, DataQuality):
        try:
            data_quality.bucket_counts = {
                bucket: sum(
                    1 for event in direct_events
                    if str(event.get("event_bucket") or "") == bucket
                )
                for bucket in ("macro_policy", "supply_shock", "earnings_breakthrough", "negative_risk")
            }
            data_quality.negative_alerts_by_scope = dict(counts)
            data_quality.hk_routine_filtered = int(hk_routine_filtered)
            data_quality.ledger_total_items_30d = int(ledger_total)
            data_quality.feed_status = dict(feed_status)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v3] DataQuality 回填失败（已忽略）: %s", exc)

    all_empty = (
        not raw_news and not items and not ann_events and not com_events
        and not deepread_events
    )
    vocab_ok = _vocab_status_ok(vocab)
    extract_failed = bool(deepread_stats.get("error"))
    degraded = (
        not vocab_ok
        or extract_failed
        or bool(deepread_stats.get("batch_timeouts"))
        or bool(deepread_stats.get("parse_failures"))
        or ann_status == "failed"
        or com_status == "failed"
        or bool(embed_stats.get("error"))
    )
    if all_empty:
        status = "failed"
    elif degraded:
        status = "degraded"
    else:
        status = "normal"

    try:
        reasoning = node._fallback_reasoning(
            overall_impact, impact_score, major_events, [], key_risks,
        )
    except Exception:  # noqa: BLE001
        reasoning = f"消息面整体{overall_impact}（评分 {impact_score:.2f}）。"
    reasoning = (
        f"{reasoning} v3：簇={len(clusters)}/精读池={len(selected_clusters)}"
        f"/事件={len(scored_events)}；板块事件={sum(len(v) for v in board_events.values())}；"
        f"宏观={len(macro_events)}；告警={len(alerts)}；商品={com_status}。"
    )

    timings["total_ms"] = round((time.monotonic() - stage_start) * 1000.0, 2)
    commodity_summary = {
        "status": commodity_snapshot.get("status"),
        "commodities": len(commodity_snapshot.get("commodities") or {}),
        "alerts": len(commodity_snapshot.get("alerts") or []),
        "coverage": commodity_snapshot.get("coverage") or {},
    }
    node4_v3_meta = {
        "version": VERSION,
        "as_of": business_date.isoformat(),
        "status": status,
        "counts": {
            "raw_pool": len(raw_pool or []),
            "window_items": len(window_items),
            "clusters": len(clusters),
            "deepread_pool": len(selected_clusters),
            "deepread_events": len(deepread_events),
            "scored_direct_events": len(direct_events),
            "board_events_rows": sum(len(v) for v in board_events.values()),
            "board_events_boards": len(board_events),
            "macro_events": len(macro_events),
            "macro_only": len(macro_only_events),
            "indirect_1hop": len(indirect_events),
            "major_events": len(major_events),
            "fast_catalysts": len(fast_catalysts),
            "negative_alerts": len(alerts),
            "slow_burn_radar": len(slow_burn_radar),
            "ledger_total_items": int(ledger_total),
            "fermenting_clusters": len(clusters_fermenting),
        },
        "embedding": dict(embed_stats),
        "cluster_rank": dict(rank_meta),
        "burst": dict(burst_stats),
        "backfill": dict(backfill_stats),
        "deepread": dict(deepread_stats),
        "supply_shock": dict(supply_trace),
        "rerank": dict(rerank_trace),
        "macro_only_cluster_ids": list(macro_only_cluster_ids),
        "macro_only_normalized_titles": list(macro_only_normalized_titles),
        "novelty_distribution": novelty_distribution,
        "tradability": {
            "supply_source": supply_meta.get("source"),
            "day_change_coverage": supply_meta.get("tradability_day_change_coverage"),
            "ma60_coverage": supply_meta.get("ma60_coverage"),
        },
        "holding_primary_board_coverage": rank_meta.get("holding_primary_board_coverage"),
        "negative": {
            "alert_counts": dict(counts),
            "hk_routine_filtered": int(hk_routine_filtered),
            "trigger_board_fallback_count": int(negative_trace.get("trigger_board_fallback_count") or 0),
        },
        "calendar_v3": dict(calendar_v3_summary),
        "commodity": commodity_summary,
        "feed_status": feed_status,
        "feed_detail": feed_detail,
        "feed_diagnostics": feed_diagnostics,
        "timings_ms": dict(timings),
        "vocab_status": getattr(vocab, "status", None),
    }

    trace_payload = {
        **trace_payload,
        "node4_v3_meta": node4_v3_meta,
        "macro_only_cluster_ids": list(macro_only_cluster_ids),
        "macro_only_normalized_titles": list(macro_only_normalized_titles),
        "fast_catalysts": [
            {
                "cluster_id": e.get("cluster_id"),
                "title": e.get("title"),
                "summary": e.get("summary"),
                "board_code": e.get("board_code") or e.get("event_primary_board"),
                "event_bucket": e.get("event_bucket"),
                "direction": e.get("direction"),
                "confidence": e.get("confidence"),
                "v3_priority_score": e.get("v3_priority_score"),
            }
            for e in fast_catalysts
        ],
        "slow_burn_radar": slow_burn_radar,
        "commodity_snapshot": commodity_snapshot,
        "feed_diagnostics": feed_diagnostics,
        "macro_events": [
            {"event_id": e.get("event_id"), "title": e.get("title"), "magnitude_tier": e.get("magnitude_tier")}
            for e in macro_events
        ],
        "major_events": [
            {"event_id": e.event_id, "title": e.title, "event_type": e.event_type, "board_codes": list(e.board_codes)}
            for e in major_events
        ],
        "board_events_boards": sorted(board_events.keys()),
    }
    _write_v3_trace(business_date, trace_payload)

    v2_meta = {
        "version": VERSION,
        "bucket_counts": {},
        "feed_status": feed_status,
        "feed_detail": feed_detail,
        "alert_counts": dict(counts),
        "ledger": {"total_items": int(ledger_total), "clusters": len(clusters_fermenting)},
        "metrics": {},
        "negative_risk_failed": bool(negative_risk_failed),
        "raw_pool_items": len(raw_pool or []),
        "v3": node4_v3_meta,
    }

    return NewsContext(
        status=status,
        overall_impact=overall_impact,
        impact_score=impact_score,
        major_events=major_events,
        concept_suggestions=[],
        key_risks=key_risks,
        reasoning=reasoning,
        data_quality=data_quality,
        catalyst_calendar=catalyst_calendar,
        board_news_evidence=board_news_evidence,
        board_events=board_events,
        negative_alerts=alerts,
        fermenting_clusters=clusters_fermenting,
        macro_events=macro_events,
        commodity_signals=commodity_signals,
        board_ledger_evidence={},
        node4_v2_meta=v2_meta,
        blocked_symbols=blocked_symbols,
        feed_diagnostics=feed_diagnostics,
        fast_catalysts=fast_catalysts,
        slow_burn_radar=slow_burn_radar,
        commodity_snapshot=commodity_snapshot,
        macro_only_cluster_ids=macro_only_cluster_ids,
        macro_only_normalized_titles=macro_only_normalized_titles,
        node4_v3_meta=node4_v3_meta,
    )


__all__ = ["run_v3", "VERSION", "TRACE_DIR", "TRACE_FILENAME"]
