# -*- coding: utf-8 -*-
"""Node 4 v2.0 主链路：事实源采集 → 四桶抽取 → 台账 → 负面门禁 → NewsContext。

由 ``NewsAnalysisNode.run`` 在 ``GOT_NODE4_V2_ENABLED`` 打开时懒加载调用；
``GOT_NODE4_V2_ENABLED=0`` 时本模块不参与执行，旧链路逐字保留。

设计约束：
- 所有旁路（台账挂载 / 负面分类 / 公告 / 商品 / 日历 / 影子）fail-open，
  任一侧路异常只降级，不上抛；
- 只落 ``node4_v2_trace.json`` 的结构化读数，不落 prompt / 全文；
- 不新增影子开关：v2 本身由 ``GOT_NODE4_V2_ENABLED`` 三态开关控制。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from datetime import date
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from src.got.catalyst_config import (
    GOT_NODE4_ANNOUNCEMENTS_ENABLED,
    GOT_NODE4_BUCKET_MAX_TOKENS,
    GOT_NODE4_COMMODITY_ENABLED,
    GOT_NODE4_COMMODITY_THRESHOLD_PCT,
    GOT_NODE4_FERMENT_LOOKBACK_DAYS,
    GOT_NODE4_FERMENT_MIN_MENTIONS,
    GOT_NODE4_LEDGER_DAYS,
    GOT_NODE4_NEGATIVE_MAX_TOKENS,
    GOT_NODE4_NEGATIVE_QUOTA,
)
from src.got.news_attribution import load_raw_news
from src.got.news_feeds import _deduplicate
from src.got.node4.announcements import build_announcement_feed
from src.got.node4.buckets import (
    DRIVER_LAYERS,
    ECONOMIC_DRIVERS,
    NOVELTY_TYPES,
    PRICING_HORIZONS,
    BucketExtractionResult,
    BucketLLMError,
    _assign_item_ids,
    extract_buckets,
    merge_bucket_events,
)
from src.got.node4.commodity import build_commodity_events
from src.got.node4.ledger import (
    EVENT_KIND_ANNOUNCEMENT,
    EVENT_KIND_BUCKET,
    EVENT_KIND_COMMODITY,
    EVENT_KIND_RAW_NEWS,
    fermenting_clusters,
    ledger_total_items,
    mount_events,
    mount_raw_news,
)
from src.got.node4.lexicon import (
    detect_direction,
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
from src.got.node4.vocabulary import load_board_vocabulary
from src.got.schemas import DataQuality, NewsContext, NewsEvent

logger = logging.getLogger(__name__)

VERSION = "v2.0"
MAJOR_EVENT_CONFIDENCE = 0.70
#: 归档前直写当日目录；须在 ``src/got/archive.py`` 的 PRE_ARCHIVE_ARTIFACTS 登记。
TRACE_DIR = Path("data/got_daily")
TRACE_FILENAME = "node4_v2_trace.json"


# =============================================================================
# 小工具
# =============================================================================

def _as_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return max(0.0, min(1.0, number))


def _confidence(event: Mapping[str, Any]) -> float:
    return _as_float(event.get("confidence")) or 0.0


def _direction(event: Mapping[str, Any]) -> str:
    text = str(event.get("direction") or "").strip().lower()
    return text if text in ("positive", "negative", "neutral") else "neutral"


def _enum_or_unknown(value: Any, allowed: tuple[str, ...]) -> str:
    """机制枚举白名单接地；缺失/非法归一为 ``unknown``。"""
    text = str(value or "").strip().lower()
    return text if text in allowed else "unknown"


#: 事实池排除的热榜/情绪源（四桶抽取只吃事实源，避免热榜噪声占配额）。
HOTLIST_SOURCES = frozenset({"newsnow", "nga_forum", "ths_hot", "NGA论坛", "同花顺热榜"})
_HOTLIST_SOURCES_CACHE: Optional[frozenset[str]] = None


def _hotlist_sources() -> frozenset[str]:
    """热榜源集合（含 NewsNow 平台展示名）；懒加载避免模块级重依赖。"""
    global _HOTLIST_SOURCES_CACHE
    if _HOTLIST_SOURCES_CACHE is None:
        sources = set(HOTLIST_SOURCES)
        try:
            from src.got.news_feeds import _NEWSNOW_PLATFORMS

            sources.update(name for _, name in _NEWSNOW_PLATFORMS)
        except Exception as exc:  # noqa: BLE001 — 平台名单缺失不阻断过滤
            logger.warning("[Node 4 v2] NewsNow 平台名单读取失败（已忽略）: %s", exc)
        _HOTLIST_SOURCES_CACHE = frozenset(sources)
    return _HOTLIST_SOURCES_CACHE


def _is_hotlist_item(item: Any) -> bool:
    """热榜/论坛/情绪源判定（``source`` / ``source_type`` 任一命中即排除）。"""
    if not isinstance(item, Mapping):
        return False
    sources = _hotlist_sources()
    for key in ("source", "source_type"):
        value = str(item.get(key) or "").strip()
        if value in sources or value.startswith("intelligence_newsnow"):
            return True
    return False


def _item_direction(item: Mapping[str, Any]) -> str:
    """条目方向：优先显式 direction，否则按标题+摘要词频判定。"""
    explicit = str(item.get("direction") or "").strip().lower()
    if explicit in ("positive", "negative", "neutral"):
        return explicit
    text = (
        f"{item.get('title') or ''} "
        f"{item.get('summary') or item.get('snippet') or ''}"
    ).strip()
    try:
        derived = detect_direction(text)
    except Exception:  # noqa: BLE001 — 方向旁路失败按中性分组
        derived = "neutral"
    return derived if derived in ("positive", "negative", "neutral") else "neutral"


def _item_completeness(item: Mapping[str, Any]) -> int:
    """字段完整度（用于同方向去重时优先保留字段更完整的条目）。"""
    return sum(
        1 for value in item.values() if value not in (None, "", [], {}, (), set())
    )


def _prefilter_bucket_input(items: Iterable[Any]) -> list[dict[str, Any]]:
    """bucket_input 前置处理：热榜/宏观综述/纯期货涨跌播报过滤 + 同方向去重。

    去重与 ``news_feeds._deduplicate`` 协同但按方向分组，避免跨方向误合并；
    输入条目一律浅拷贝，不修改采集/台账回读对象。
    """
    filtered: list[dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        if _is_hotlist_item(item):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        if is_macro_digest_title(title):
            continue
        if is_commodity_price_digest_title(title):
            continue
        filtered.append(dict(item))

    groups: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for index, item in enumerate(filtered):
        groups.setdefault(_item_direction(item), []).append((index, item))
    kept_ids: set[int] = set()
    for group in groups.values():
        ordered = sorted(
            group,
            key=lambda pair: (-_item_completeness(pair[1]), pair[0]),
        )
        deduped = _deduplicate([item for _, item in ordered])
        for item in deduped:
            kept_ids.add(id(item))
    return [item for item in filtered if id(item) in kept_ids]


def _apply_scan_attribution(
    bucket_input: list[dict[str, Any]],
    normalized: Iterable[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], float, int]:
    """把扫描事件按 evidence_ids 回填到候选 item 副本，并计算 unmapped_rate。

    返回 ``(candidate_rows, unmapped_rate, unmapped_count)``；候选行仍保留未映射项，
    以便台账落 unmapped 行。
    """
    pairs = _assign_item_ids(bucket_input)
    attribution: dict[str, dict[str, Any]] = {}
    for event in normalized or []:
        if not isinstance(event, Mapping):
            continue
        codes = _board_codes(event)
        direction = _direction(event)
        bucket = str(
            event.get("event_bucket") or event.get("signal_bucket") or ""
        ).strip()
        for item_id in _evidence_ids(event.get("evidence_ids")):
            entry = attribution.setdefault(
                item_id, {"board_codes": [], "direction": None, "event_bucket": None}
            )
            for code in codes:
                if code not in entry["board_codes"]:
                    entry["board_codes"].append(code)
            if not entry["direction"] or (
                entry["direction"] == "neutral" and direction != "neutral"
            ):
                entry["direction"] = direction
            if bucket and not entry["event_bucket"]:
                entry["event_bucket"] = bucket

    mapped_ids: set[str] = set()
    candidates: list[dict[str, Any]] = []
    for item_id, item in pairs:
        copy = dict(item)
        info = attribution.get(item_id)
        if info:
            codes = list(info.get("board_codes") or [])
            if codes:
                copy["board_code"] = codes[0]
                copy["board_codes"] = codes
                mapped_ids.add(item_id)
            if info.get("direction"):
                copy["direction"] = info["direction"]
            if info.get("event_bucket"):
                copy["event_bucket"] = info["event_bucket"]
        if copy.get("board_code") or copy.get("board_codes"):
            mapped_ids.add(item_id)
        candidates.append(copy)

    total = len(pairs)
    unmapped = max(0, total - sum(1 for item_id, _ in pairs if item_id in mapped_ids))
    unmapped_rate = (unmapped / total) if total else 0.0
    return candidates, unmapped_rate, unmapped


def _load_watchlist() -> list[str]:
    """自选股（``STOCK_LIST``）→ 负面闸门 watchlist；配置不可用返回空（fail-open）。"""
    try:
        from src.config import get_config

        raw = getattr(get_config(), "stock_list", None) or []
        if isinstance(raw, str):
            raw = raw.split(",")
        return [str(item).strip() for item in raw if str(item).strip()]
    except Exception as exc:  # noqa: BLE001 — 配置旁路失败不阻断 GOT
        logger.warning("[Node 4 v2] 自选股读取失败（降级空）: %s", exc)
        return []


def _vocab_status_ok(vocab: Any) -> bool:
    status = getattr(vocab, "status", None)
    if isinstance(status, Mapping):
        return status.get("status") == "ok"
    return status == "ok"


def _normalize_title(node: Any, title: Any) -> str:
    normalizer = getattr(node, "_normalize_title", None)
    text = str(title or "")
    if callable(normalizer):
        try:
            return str(normalizer(text) or "")
        except Exception:  # noqa: BLE001 — 归一化旁路失败退回原串
            pass
    return text.strip().lower()


def _board_name_list(event: Mapping[str, Any], vocab: Any) -> list[str]:
    """事件板块名（board_name / board_names / board_codes → 词表名）。"""
    names: list[str] = []
    seen: set[str] = set()

    def _add(value: Any) -> None:
        text = str(value or "").strip()
        if text and text not in seen:
            seen.add(text)
            names.append(text)

    _add(event.get("board_name"))
    board_names = event.get("board_names")
    if isinstance(board_names, Mapping):
        for name in board_names.values():
            _add(name)
    by_code = getattr(vocab, "by_code", {}) or {}
    for code in event.get("board_codes") or []:
        entry = by_code.get(str(code))
        if entry is not None:
            _add(getattr(entry, "name", ""))
    return names


def _stock_list(event: Mapping[str, Any]) -> list[str]:
    stocks: list[str] = []
    seen: set[str] = set()

    def _add(value: Any) -> None:
        text = str(value or "").strip()
        if text and text not in seen:
            seen.add(text)
            stocks.append(text)

    raw = event.get("affected_stocks")
    if isinstance(raw, str):
        _add(raw)
    elif isinstance(raw, (list, tuple, set)):
        for item in raw:
            _add(item)
    _add(event.get("stock_code"))
    _add(event.get("stock_name"))
    return stocks


def _normalize_stock_code(value: Any) -> str:
    """股票代码归一化（6 位补零；与 ``announcements._norm_stock`` 同口径）。"""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value or "").strip()
    if not text:
        return ""
    if text.isdigit():
        return text.zfill(6)
    digits = "".join(ch for ch in text if ch.isdigit())
    return digits[:6].zfill(6) if len(digits) >= 6 else text


def _blocked_symbols(events: Iterable[Mapping[str, Any]]) -> list[str]:
    """从净化后的公告事件预计算买端硬否决标的（去重、去空、排序）。"""
    symbols: set[str] = set()
    for event in events or []:
        if not isinstance(event, Mapping):
            continue
        code = _normalize_stock_code(event.get("stock_code"))
        if code:
            symbols.add(code)
    return sorted(symbols)


def _board_codes(event: Mapping[str, Any]) -> list[str]:
    codes: list[str] = []
    for code in event.get("board_codes") or []:
        text = str(code or "").strip()
        if text and text not in codes:
            codes.append(text)
    board_code = str(event.get("board_code") or "").strip()
    if board_code and board_code not in codes:
        codes.insert(0, board_code)
    return codes


def _default_derive_weight(impact_level: str, sentiment: str) -> float:
    """缺省催化剂权重（懒加载 Node 4 实现，避免模块级循环依赖）。"""
    from src.got.nodes.news_analysis import NewsAnalysisNode

    return NewsAnalysisNode._derive_catalyst_weight(impact_level, sentiment)


def _to_news_event(
    event: Mapping[str, Any],
    vocab: Any,
    derive_weight: Optional[Callable[[str, str], float]] = None,
) -> NewsEvent:
    """桶事件 / 公告 / 商品 / 负面告警 → ``NewsEvent``（受控字段映射）。"""
    weight_fn = derive_weight or _default_derive_weight
    confidence = _as_float(event.get("confidence"))
    level_conf = confidence if confidence is not None else 0.0
    if level_conf >= 0.8:
        impact_level = "high"
    elif level_conf >= 0.7:
        impact_level = "medium"
    else:
        impact_level = "low"

    sentiment = _direction(event)
    title = str(event.get("title") or "").strip()
    summary = str(event.get("summary") or title).strip()
    raw_type = str(event.get("event_type") or "").strip()
    bucket = str(event.get("event_bucket") or event.get("signal_bucket") or "").strip()
    event_type = "policy" if raw_type == "macro_policy" or bucket == "macro_policy" else "industry"
    source_channel = str(event.get("source_channel") or "").strip()

    return NewsEvent(
        event_type=event_type,
        title=title,
        summary=summary,
        impact_level=impact_level,
        sentiment=sentiment,
        affected_sectors=_board_name_list(event, vocab),
        affected_stocks=_stock_list(event),
        timestamp=str(event.get("published_at") or "").strip() or None,
        source_type=str(event.get("source_type") or "").strip() or "unknown",
        source_url=str(event.get("source_url") or event.get("url") or "").strip() or None,
        confidence=confidence,
        board_codes=_board_codes(event),
        event_bucket=bucket or None,
        novelty=str(event.get("novelty") or "").strip() or None,
        ferment_days=event.get("ferment_days"),
        evidence_ids=[str(item) for item in (event.get("evidence_ids") or []) if str(item).strip()],
        evidence_tier="confirmed" if source_channel == "structured_announcement" else "reported",
        catalyst_weight=weight_fn(impact_level, sentiment),
        catalyst_onset_days=None,
        novelty_type=str(event.get("novelty_type") or "").strip() or None,
        economic_driver=str(event.get("economic_driver") or "").strip() or None,
        driver_layer=str(event.get("driver_layer") or "").strip() or None,
        pricing_horizon=str(event.get("pricing_horizon") or "").strip() or None,
    )


def _dedupe_major_events(node: Any, events: Iterable[NewsEvent]) -> list[NewsEvent]:
    """按 ``(normalize_title, board_code)`` 去重，保留最高 confidence。"""
    kept: dict[tuple[str, str], NewsEvent] = {}
    order: list[tuple[str, str]] = []
    for event in events:
        board = event.board_codes[0] if event.board_codes else ""
        key = (_normalize_title(node, event.title), board)
        previous = kept.get(key)
        if previous is None:
            kept[key] = event
            order.append(key)
        elif (event.confidence or 0.0) > (previous.confidence or 0.0):
            kept[key] = event
    return [kept[key] for key in order]


def _impact_score(node: Any, events: Iterable[NewsEvent]) -> float:
    """置信度加权情感均值；不使用 source_count 倍数（v2 口径）。"""
    total = 0.0
    weight_total = 0.0
    for event in events:
        weight = event.confidence or 0.7
        total += node._sentiment_to_float(event.sentiment) * weight
        weight_total += weight
    if weight_total <= 0:
        return 0.0
    return max(-1.0, min(1.0, total / weight_total))


def _bucket_metrics(
    results: Iterable[BucketExtractionResult],
) -> tuple[dict[str, int], dict[str, float | int]]:
    result_list = list(results or [])
    bucket_counts: dict[str, int] = {}
    calls = 0
    truncated_calls = 0
    parse_failures = 0
    invalid_refs = 0
    output_items = 0
    evidence_dropped = 0
    first_stats: dict[str, Any] = {}
    for index, result in enumerate(result_list):
        stats = result.stats or {}
        if index == 0:
            first_stats = stats
        bucket_counts[result.bucket] = len(result.events or [])
        invalid_refs += int(stats.get("invalid_board_refs") or 0)
        output_items += int(stats.get("output_items") or 0)
        evidence_dropped += int(stats.get("dropped_evidence") or 0)

    if "batches" in first_stats:
        calls = int(first_stats.get("batches") or 0)
        truncated_calls = int(first_stats.get("truncated_batches") or 0)
        parse_failures = int(first_stats.get("parse_failures") or 0)
    else:
        # 兼容旧单桶 stats（无 batches 字段）：按 input_items>0 的桶计调用数。
        for result in result_list:
            stats = result.stats or {}
            if int(stats.get("input_items") or 0) > 0:
                calls += 1
                if stats.get("truncated"):
                    truncated_calls += 1
                if not stats.get("parse_ok"):
                    parse_failures += 1
    metrics: dict[str, float | int] = {
        "llm_truncation_rate": (truncated_calls / calls) if calls else 0.0,
        "board_hallucination_rate": (
            invalid_refs / max(1, invalid_refs + output_items)
        ),
        "evidence_dropped": evidence_dropped,
        "scan_batches": calls,
        "parse_failures": parse_failures,
        "truncated_batches": truncated_calls,
    }
    return bucket_counts, metrics


def _evidence_impact(confidence: float) -> int:
    """置信度 → impact 分级（与 v5 板块事件口径一致：≥0.8→3 / ≥0.7→2 / 其余 1）。"""
    if confidence >= 0.8:
        return 3
    if confidence >= 0.7:
        return 2
    return 1


def _evidence_ids(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, Iterable) and not isinstance(value, (Mapping, bytes)):
        return [str(item) for item in value if str(item or "").strip()]
    return []


def _evidence_cluster_id(title: str, board_code: str, explicit: Any) -> str:
    """证据行 cluster_id：优先显式 ID，否则 ``node4_v2:<sha1(title|code)[:12]>``。"""
    text = str(explicit or "").strip()
    if text:
        return text
    digest = hashlib.sha1(f"{title}|{board_code}".encode("utf-8")).hexdigest()[:12]
    return f"node4_v2:{digest}"


def _build_board_news_evidence(
    board_events: Mapping[str, list[dict[str, Any]]],
    alerts: Iterable[dict[str, Any]],
    by_code: Mapping[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    """v2 证据 → 既有 ``board_news_evidence`` 契约（A6 / Node 6 旧消费方直读）。

    ``relevance`` 保持数值（= confidence）以满足 Node 6 证据包 ``impact/3 ×
    confidence × relevance`` 的数值契约；v2 来源标记走 ``relevance_source`` /
    ``match_method``，不复用 legacy 的 0~1 语义歧义。
    """
    evidence: dict[str, list[dict[str, Any]]] = {}

    def _valid(code: str) -> bool:
        return bool(code) and (not by_code or code in by_code)

    for raw_code, events in (board_events or {}).items():
        board_code = str(raw_code or "").strip()
        if not _valid(board_code):
            continue
        rows = evidence.setdefault(board_code, [])
        if isinstance(events, Mapping) or not isinstance(events, Iterable):
            events = []
        for event in events:
            if not isinstance(event, Mapping):
                continue
            confidence = _confidence(event)
            title = str(event.get("title") or event.get("summary") or "").strip()
            event_id = str(event.get("event_id") or "").strip()
            rows.append({
                "cluster_id": _evidence_cluster_id(
                    title, board_code, event.get("cluster_id") or event_id
                ),
                "board_code": board_code,
                "title": title,
                "direction": _direction(event),
                "impact": _evidence_impact(confidence),
                "confidence": confidence,
                "relevance": confidence,
                "relevance_source": "node4_v2",
                "match_method": "node4_v2",
                "match_confidence": confidence,
                "reviewed": False,
                "event_id": event_id,
                "event_type": str(event.get("event_type") or "").strip(),
                "source_channel": str(event.get("source_channel") or "").strip(),
                "change_pct": event.get("change_pct"),
                "window_days": event.get("window_days"),
                "evidence_ids": _evidence_ids(event.get("evidence_ids")),
                "summary": str(event.get("summary") or title).strip(),
                "novelty_type": _enum_or_unknown(
                    event.get("novelty_type"), NOVELTY_TYPES
                ),
                "economic_driver": _enum_or_unknown(
                    event.get("economic_driver"), ECONOMIC_DRIVERS
                ),
                "driver_layer": _enum_or_unknown(
                    event.get("driver_layer"), DRIVER_LAYERS
                ),
                "pricing_horizon": _enum_or_unknown(
                    event.get("pricing_horizon"), PRICING_HORIZONS
                ),
            })

    for alert in alerts or []:
        if not isinstance(alert, Mapping):
            continue
        confidence = _confidence(alert)
        title = str(alert.get("title") or alert.get("summary") or "").strip()
        summary = str(alert.get("summary") or title).strip()
        alert_id = str(alert.get("alert_id") or "").strip()
        event_type = str(alert.get("event_type") or "").strip()
        alert_evidence_ids = _evidence_ids(alert.get("evidence_ids"))
        codes: list[str] = []
        raw_codes: list[Any] = [alert.get("board_code")]
        extra_codes = alert.get("board_codes") or []
        if isinstance(extra_codes, str):
            extra_codes = [extra_codes]
        if isinstance(extra_codes, Iterable):
            raw_codes.extend(extra_codes)
        for raw_code in raw_codes:
            code = str(raw_code or "").strip()
            if _valid(code) and code not in codes:
                codes.append(code)
        for board_code in codes:
            evidence.setdefault(board_code, []).append({
                "cluster_id": _evidence_cluster_id(title, board_code, alert_id),
                "board_code": board_code,
                "alert_id": alert_id,
                "alert_scope": str(alert.get("alert_scope") or "").strip(),
                "impact_scope": str(alert.get("impact_scope") or "company").strip(),
                "event_type": event_type,
                "source_channel": str(alert.get("source_channel") or "").strip(),
                "change_pct": alert.get("change_pct"),
                "window_days": alert.get("window_days"),
                "title": title,
                "direction": "negative",
                "impact": _evidence_impact(confidence),
                "confidence": confidence,
                "relevance": confidence,
                "relevance_source": "node4_v2_negative",
                "match_method": "node4_v2",
                "match_confidence": confidence,
                "reviewed": False,
                "evidence_ids": alert_evidence_ids,
                "summary": summary,
                "novelty_type": _enum_or_unknown(
                    alert.get("novelty_type"), NOVELTY_TYPES
                ),
                "economic_driver": _enum_or_unknown(
                    alert.get("economic_driver"), ECONOMIC_DRIVERS
                ),
                "driver_layer": _enum_or_unknown(
                    alert.get("driver_layer"), DRIVER_LAYERS
                ),
                "pricing_horizon": _enum_or_unknown(
                    alert.get("pricing_horizon"), PRICING_HORIZONS
                ),
            })
    return evidence


def _write_trace(as_of: date, payload: Mapping[str, Any]) -> Optional[Path]:
    """原子写 ``data/got_daily/YYYYMMDD/node4_v2_trace.json``（fail-open）。"""
    try:
        day = as_of if isinstance(as_of, date) else date.today()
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
    except Exception as exc:  # noqa: BLE001 — trace 落盘失败不阻断主流程
        logger.warning("[Node 4 v2] trace 落盘失败（已忽略）: %s", exc)
        return None


# =============================================================================
# 主链路
# =============================================================================

async def run_v2(
    node: Any,
    bar_complete: bool,
    as_of: date,
    holdings_context: Any = None,
) -> NewsContext:
    """Node 4 v2.0 主链路（由 ``NewsAnalysisNode.run`` 三态开关调用）。"""
    # ── a. 事实源采集（跳过论坛/热榜/情报热榜） ──
    raw_news, raw_pool, data_quality = await node._fetch_news(
        skip_sources=("newsnow", "nga_forum", "ths_hot")
    )
    try:
        node._persist_raw_news(raw_pool, as_of=as_of)
    except Exception as exc:  # noqa: BLE001 — 落库失败不阻断
        logger.warning("[Node 4 v2] 原始新闻持久化失败（已忽略）: %s", exc)
    vocab = load_board_vocabulary(as_of)

    # ── b. 当日台账全量行（落库后回读，失败回退采集池） ──
    try:
        ledger_items = await asyncio.to_thread(load_raw_news, as_of)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v2] 台账原始行回读失败（回退采集池）: %s", exc)
        ledger_items = []
    if not ledger_items:
        ledger_items = list(raw_pool or [])

    # bucket_input 前置：热榜/宏观综述/纯期货涨跌播报过滤 + 同方向标题聚类去重。
    # 不再先 mount_raw_news 落 unmapped 再补挂：等批扫归属完成后一次性挂载候选行。
    bucket_input = _prefilter_bucket_input(ledger_items)
    if not bucket_input:
        bucket_input = _prefilter_bucket_input(list(raw_pool or raw_news or []))

    # ── c. 公告 / 商品事实源（并行，各自 fail-open） ──
    async def _safe_feed(factory: Callable[..., Any], *args: Any, **kwargs: Any) -> tuple[list[dict[str, Any]], str]:
        try:
            try:
                events, status = await asyncio.to_thread(factory, *args, **kwargs)
            except TypeError as exc:
                # 兼容不接收 detail_sink 的旧 monkeypatch / 旧签名
                if "detail_sink" in kwargs and "detail_sink" in str(exc):
                    fallback_kwargs = {
                        key: value
                        for key, value in kwargs.items()
                        if key != "detail_sink"
                    }
                    events, status = await asyncio.to_thread(
                        factory, *args, **fallback_kwargs
                    )
                else:
                    raise
            return list(events or []), str(status or "failed")
        except Exception as exc:  # noqa: BLE001 — 单源失败只降级
            logger.warning(
                "[Node 4 v2] 事实源失败（降级 failed）: %s", exc, exc_info=True
            )
            return [], "failed"

    commodity_detail: dict[str, Any] = {}
    (ann_events, ann_status), (com_events, com_status) = await asyncio.gather(
        _safe_feed(
            build_announcement_feed,
            as_of,
            vocab,
            enabled=GOT_NODE4_ANNOUNCEMENTS_ENABLED,
        ),
        _safe_feed(
            build_commodity_events,
            as_of,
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
            mount_events(ann_events, vocab, as_of, event_kind=EVENT_KIND_ANNOUNCEMENT)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v2] 公告挂载失败（已忽略）: %s", exc)
    if com_events:
        try:
            mount_events(com_events, vocab, as_of, event_kind=EVENT_KIND_COMMODITY)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v2] 商品事件挂载失败（已忽略）: %s", exc)

    # ── d. 四桶独立抽取 ──
    def llm_call(prompt: str, task_id: str, max_tokens: int) -> str:
        step_fn = getattr(node, "_call_llm_step", None)
        if callable(step_fn):
            step = step_fn(
                prompt,
                temperature=0.2,
                max_tokens=max_tokens,
                task_id=task_id,
            )
            status = getattr(step, "status", None)
            finish_reason = getattr(step, "finish_reason", None)
            finish_text = str(finish_reason or "").strip()
            if status != "ok" or finish_text.lower() == "length":
                error_text = str(getattr(step, "error", None) or "")
                if not error_text:
                    error_text = (
                        f"finish_reason=length (truncated; no retry)"
                        if finish_text.lower() == "length"
                        else f"llm_not_ok:status={status},finish_reason={finish_reason}"
                    )
                truncated = (
                    finish_text.lower() == "length"
                    or "truncated" in error_text.lower()
                )
                raise BucketLLMError(
                    error_text,
                    truncated=truncated,
                    finish_reason=finish_reason,
                )
            output = str(getattr(step, "output", None) or "")
            if not output.strip():
                # status=ok 但 finish_reason 缺失/空串且输出为空：视为截断失败
                reason = finish_text or "empty_output"
                raise BucketLLMError(
                    f"finish_reason={reason} (truncated; empty output)",
                    truncated=True,
                    finish_reason=reason,
                )
            return output
        fallback_output = node._call_llm(
            prompt,
            temperature=0.2,
            max_tokens=max_tokens,
            task_id=task_id,
        )
        text = "" if fallback_output is None else str(fallback_output)
        if not text.strip():
            raise BucketLLMError(
                "finish_reason=empty_output (truncated; empty output)",
                truncated=True,
                finish_reason="empty_output",
            )
        return text

    bucket_extract_failed = False
    try:
        bucket_results = await asyncio.to_thread(
            extract_buckets,
            bucket_input,
            vocab,
            llm_call,
            max_tokens=GOT_NODE4_BUCKET_MAX_TOKENS,
            negative_max_tokens=GOT_NODE4_NEGATIVE_MAX_TOKENS,
            negative_quota=GOT_NODE4_NEGATIVE_QUOTA,
            as_of=as_of,
        )
    except Exception as exc:  # noqa: BLE001 — 抽取整体失败只降级
        logger.warning("[Node 4 v2] 全量批扫抽取失败（降级空结果）: %s", exc)
        bucket_results = []
        bucket_extract_failed = True
    bucket_results = list(bucket_results or [])
    try:
        board_events_raw, macro_events_raw, normalized = merge_bucket_events(bucket_results)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v2] 桶结果合并失败（降级空结果）: %s", exc)
        board_events_raw, macro_events_raw, normalized = {}, [], []
        bucket_extract_failed = True
    board_events_raw = board_events_raw or {}
    macro_events_raw = macro_events_raw or []
    normalized = list(normalized or [])

    # ── e. 候选原始行一次性入账（含扫描归属回填/unmapped）+ 桶事件入账 + 负面门禁 ──
    candidate_rows, unmapped_rate, unmapped_count = _apply_scan_attribution(
        bucket_input, normalized
    )
    if candidate_rows:
        try:
            mount_raw_news(candidate_rows, vocab, as_of)
        except Exception as exc:  # noqa: BLE001 — 台账 fail-open
            logger.warning("[Node 4 v2] 候选原始新闻挂载失败（已忽略）: %s", exc)
    if normalized:
        try:
            mount_events(normalized, vocab, as_of, event_kind=EVENT_KIND_BUCKET)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v2] 桶事件挂载失败（已忽略）: %s", exc)

    negative_candidates: list[dict[str, Any]] = [
        event for event in normalized if _direction(event) == "negative"
    ]
    negative_candidates.extend(ann_events)
    negative_candidates.extend(
        event for event in com_events if _direction(event) == "negative"
    )
    # 港股例行权益披露（减持数量/每股作价）只落台账，不进板块级硬删候选。
    kept_candidates: list[dict[str, Any]] = []
    hk_routine_filtered = 0
    for candidate in negative_candidates:
        if isinstance(candidate, Mapping):
            url = candidate.get("url") or candidate.get("source_url") or ""
            if is_hk_routine_disclosure(candidate.get("title"), url):
                hk_routine_filtered += 1
                continue
        kept_candidates.append(candidate)
    negative_candidates = kept_candidates
    try:
        board_metrics = load_board_metrics(as_of, vocab)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v2] 防御供数画像读取失败（降级空）: %s", exc)
        board_metrics = {}
    try:
        stock_name_index, stock_boards = load_stock_identity(as_of)
    except Exception as exc:  # noqa: BLE001 — 个股身份兜底失败降级空
        logger.warning("[Node 4 v2] 个股身份快照读取失败（降级空）: %s", exc)
        stock_name_index, stock_boards = {}, {}
    watchlist = _load_watchlist()
    try:
        alerts, suppressed, counts = classify_negative_alerts(
            negative_candidates,
            holdings_context,
            vocab,
            board_metrics,
            as_of=as_of,
            watchlist=watchlist,
            stock_name_index=stock_name_index,
            stock_boards=stock_boards,
        )
    except Exception as exc:  # noqa: BLE001 — 负面闸门失败不阻断
        logger.warning("[Node 4 v2] 负面告警分类失败（降级空）: %s", exc)
        alerts, suppressed = [], []
        counts = {scope: 0 for scope in SCOPE_KEYS}
    alerts = list(alerts or [])
    suppressed = list(suppressed or [])
    counts = dict(counts or {})

    suppressed_by_kind: dict[str, list[dict[str, Any]]] = {}
    for row in suppressed:
        kind = str(row.get("event_kind") or EVENT_KIND_RAW_NEWS)
        suppressed_by_kind.setdefault(kind, []).append(row)
    for kind, rows in suppressed_by_kind.items():
        try:
            mount_events(rows, vocab, as_of, event_kind=kind)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v2] 静默入账挂载失败（%s，已忽略）: %s", kind, exc)

    # ── f. 发酵簇 / 台账覆盖度 ──
    try:
        clusters = fermenting_clusters(
            as_of,
            lookback_days=GOT_NODE4_FERMENT_LOOKBACK_DAYS,
            min_mentions=GOT_NODE4_FERMENT_MIN_MENTIONS,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v2] 发酵簇读取失败（降级空）: %s", exc)
        clusters = []
    try:
        ledger_total = ledger_total_items(as_of, days=GOT_NODE4_LEDGER_DAYS)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v2] 台账总量读取失败（降级 0）: %s", exc)
        ledger_total = 0

    # ── g. major_events（桶事件 confidence 闸 + 推送告警） ──
    derive_weight = getattr(node, "_derive_catalyst_weight")
    major_events: list[NewsEvent] = []
    for event in normalized:
        if _confidence(event) < MAJOR_EVENT_CONFIDENCE:
            continue
        try:
            major_events.append(_to_news_event(event, vocab, derive_weight))
        except Exception as exc:  # noqa: BLE001 — 单条映射失败不影响其余
            logger.warning("[Node 4 v2] 事件映射失败（已跳过）: %s", exc)
    for alert in alerts:
        try:
            major_events.append(_to_news_event(alert, vocab, derive_weight))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v2] 告警映射失败（已跳过）: %s", exc)
    major_events = _dedupe_major_events(node, major_events)

    try:
        node._assign_stable_event_ids(major_events, as_of)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v2] 稳定事件 ID 生成失败（已忽略）: %s", exc)
    try:
        node._save_events_to_db(major_events, raw_news, as_of=as_of)
    except Exception as exc:  # noqa: BLE001 — 事件持久化 fail-open
        logger.warning("[Node 4 v2] 事件持久化失败（已忽略）: %s", exc)

    # ── h. 对外暴露的板块/宏观事件（非负面且过置信闸） ──
    board_events: dict[str, list[dict[str, Any]]] = {}
    for board_code, events in (board_events_raw or {}).items():
        kept = [
            event
            for event in (events or [])
            if _direction(event) in ("positive", "neutral")
            and _confidence(event) >= MAJOR_EVENT_CONFIDENCE
        ]
        if kept:
            board_events[str(board_code)] = kept
    by_code = getattr(vocab, "by_code", {}) or {}
    # 商品事件改走独立 commodity_signals 通道，不再混入 board_events（防二次共振）。

    macro_events: list[dict[str, Any]] = []
    seen_macro: set[str] = set()
    for event in macro_events_raw:
        if _confidence(event) < MAJOR_EVENT_CONFIDENCE:
            continue
        key = _normalize_title(node, event.get("title"))
        if key in seen_macro:
            continue
        seen_macro.add(key)
        macro_events.append(event)

    # ── h2. v2 证据投影（board_events / 负面告警 → board_news_evidence 契约）──
    board_news_evidence = _build_board_news_evidence(board_events, alerts, by_code)
    board_news_evidence_rows = sum(
        len(rows) for rows in board_news_evidence.values()
    )

    # ── i. 评分 / 风险 ──
    # 负面桶失败（解析失败/LLM 报错/截断）时不得输出正向影响：利空缺失不能当利好。
    negative_risk_failed = any(
        result.bucket == "negative_risk"
        and int((result.stats or {}).get("input_items") or 0) > 0
        and (
            not (result.stats or {}).get("parse_ok")
            or bool((result.stats or {}).get("llm_error"))
            or bool((result.stats or {}).get("truncated"))
        )
        for result in bucket_results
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
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Node 4 v2] 风险兜底失败（已忽略）: %s", exc)
            key_risks = []

    # ── j. 催化剂日历 + attention 影子（与旧链路同语义） ──
    catalyst_calendar = None
    try:
        from src.got.catalyst_calendar import CatalystCalendarBuilder

        builder = CatalystCalendarBuilder(got_runtime=getattr(node, "got_runtime", None))
        catalyst_calendar = await builder.build_calendar(
            target_date=as_of, bar_complete=bar_complete
        )
        logger.info(
            "[Node 4 v2] 催化剂日历: %d 事件, mode=%s, bar_complete=%s",
            len(catalyst_calendar.events),
            catalyst_calendar.refresh_mode,
            bar_complete,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v2] 催化剂日历构建失败（已降级）: %s", exc)
    try:
        node._write_attention_shadow()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v2] attention 影子失败（已忽略）: %s", exc)

    # ── k. 质量字段 ──
    bucket_counts, metrics = _bucket_metrics(bucket_results)
    metrics["unmapped_rate"] = float(unmapped_rate)
    feed_status = {"announcements": ann_status, "commodity": com_status}
    commodity_feed_detail: dict[str, Any] = {
        "raw_rows": 0,
        "valid_rows": 0,
        "null_count": 0,
        "exact_coverage": None,
        "root_coverage": None,
        "reason": None,
        "history_gap_days": None,
    }
    commodity_feed_detail.update(commodity_detail or {})
    feed_detail = {"commodity": commodity_feed_detail}
    if isinstance(data_quality, DataQuality):
        data_quality.bucket_counts = bucket_counts
        data_quality.llm_truncation_rate = float(metrics["llm_truncation_rate"])
        data_quality.board_hallucination_rate = float(metrics["board_hallucination_rate"])
        data_quality.evidence_dropped = int(metrics["evidence_dropped"])
        data_quality.negative_alerts_by_scope = dict(counts)
        data_quality.hk_routine_filtered = int(hk_routine_filtered)
        data_quality.ledger_total_items_30d = int(ledger_total)
        data_quality.feed_status = dict(feed_status)

    # ── l. 状态 / reasoning ──
    all_empty = not raw_news and not ann_events and not com_events and not normalized
    bucket_llm_error = any(
        (result.stats or {}).get("llm_error") for result in bucket_results
    )
    if all_empty and not negative_risk_failed:
        status = "failed"
    elif (
        not _vocab_status_ok(vocab)
        or bucket_llm_error
        or bucket_extract_failed
        or negative_risk_failed
        or ann_status == "failed"
        or com_status == "failed"
    ):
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
        f"{reasoning}四桶={bucket_counts}；负面告警={len(alerts)}；"
        f"公告={ann_status}；商品={com_status}；台账={ledger_total}。"
    )

    node4_v2_meta = {
        "version": VERSION,
        "bucket_counts": bucket_counts,
        "feed_status": feed_status,
        "feed_detail": feed_detail,
        "alert_counts": dict(counts),
        "hk_routine_filtered": int(hk_routine_filtered),
        "ledger": {"total_items": int(ledger_total), "clusters": len(clusters)},
        "metrics": dict(metrics),
        "negative_risk_failed": bool(negative_risk_failed),
        "vocab_status": getattr(vocab, "status", None),
        "raw_pool_items": len(raw_pool or []),
        "ledger_items": len(ledger_items),
        "bucket_input_items": len(bucket_input),
        "commodity_signals": len(commodity_signals),
        "unmapped_count": int(unmapped_count),
        "unmapped_rate": float(unmapped_rate),
        "board_news_evidence_boards": len(board_news_evidence),
        "board_news_evidence_rows": board_news_evidence_rows,
    }

    # ── m. trace（结构化读数，无 prompt/全文） ──
    _write_trace(
        as_of,
        {
            "version": VERSION,
            "as_of": as_of.isoformat() if isinstance(as_of, date) else str(as_of),
            "inputs": {
                "raw_pool": len(raw_pool or []),
                "ledger_items": len(ledger_items),
                "bucket_input": len(bucket_input),
                "feeds": {
                    "announcements": len(ann_events),
                    "commodity": len(com_events),
                },
                "commodity_signals": len(commodity_signals),
                "feeds_detail": feed_detail,
            },
            "vocab": {
                "status": getattr(vocab, "status", None),
                "entries": len(getattr(vocab, "entries", []) or []),
            },
            "bucket_stats": [
                {
                    "bucket": result.bucket,
                    "input_items": (result.stats or {}).get("input_items"),
                    "raw_items": (result.stats or {}).get("raw_items"),
                    "output_items": (result.stats or {}).get("output_items"),
                    "batches": (result.stats or {}).get("batches"),
                    "parse_ok": (result.stats or {}).get("parse_ok"),
                    "parse_failures": (result.stats or {}).get("parse_failures"),
                    "truncated": (result.stats or {}).get("truncated"),
                    "truncated_batches": (result.stats or {}).get("truncated_batches"),
                    "invalid_board_refs": (result.stats or {}).get("invalid_board_refs"),
                    "dropped_evidence": (result.stats or {}).get("dropped_evidence"),
                    "dropped_invalid_board": (result.stats or {}).get("dropped_invalid_board"),
                    "unmapped_count": (result.stats or {}).get("unmapped_count"),
                    "unmapped_rate": (result.stats or {}).get("unmapped_rate"),
                    "llm_error": (result.stats or {}).get("llm_error"),
                    "finish_reason": (result.stats or {}).get("finish_reason"),
                    "quota_trimmed": (result.stats or {}).get("quota_trimmed"),
                }
                for result in bucket_results
            ],
            "counts": {
                "bucket_events": len(normalized),
                "major_events": len(major_events),
                "board_events": sum(len(items) for items in board_events.values()),
                "macro_events": len(macro_events),
                "commodity_signals": len(commodity_signals),
                "unmapped_count": int(unmapped_count),
                "unmapped_rate": float(unmapped_rate),
                "board_news_evidence_boards": len(board_news_evidence),
                "board_news_evidence_rows": board_news_evidence_rows,
            },
            "alert_counts": dict(counts),
            "ledger": {"total_items": int(ledger_total), "clusters": len(clusters)},
            "metrics": dict(metrics),
            "negative_risk_failed": bool(negative_risk_failed),
        },
    )

    # ── n. 返回 ──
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
        fermenting_clusters=clusters,
        macro_events=macro_events,
        commodity_signals=commodity_signals,
        board_ledger_evidence={},
        node4_v2_meta=node4_v2_meta,
        blocked_symbols=blocked_symbols,
    )


async def run_v3(
    node: Any,
    bar_complete: bool,
    as_of: date,
    holdings_context: Any = None,
) -> NewsContext:
    """Node 4 v3.0 主链路懒加载入口（由 ``node4_mode() == "v3"`` 调用）。"""
    from src.got.node4.v3_pipeline import run_v3 as _run_v3

    return await _run_v3(node, bar_complete, as_of, holdings_context)


__all__ = ["run_v2", "run_v3", "VERSION", "TRACE_DIR", "TRACE_FILENAME"]
