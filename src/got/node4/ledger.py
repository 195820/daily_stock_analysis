# -*- coding: utf-8 -*-
"""Node 4 v2.0 板块台账（item × board 行）。

把每条原始新闻/抽取事件按 314 板块白名单接地后落 ``node4_board_ledger``：

- **100% 挂载**：无显式板块字段的条目落一行 ``board_code=""``
  （``board_name="unmapped"``），保证「当日新闻总量」与台账行数可对账；
- **一拍多板**：同一事件最多扇出 ``MAX_BOARDS_PER_ITEM``（4）个板块行；
- **跨日发酵**：``(item_id, board_code, event_kind)`` 唯一键 UPSERT，
  同日重跑幂等，只有日期推进才累加 ``mention_count``；
- **窗口修剪**：``last_seen_date < as_of - GOT_NODE4_LEDGER_DAYS`` 的行在写入时删除；
- **全路径 fail-open**：任何 DB 异常 warning 后返回零/空结果，绝不阻断 GOT。

本模块零 LLM、零网络：只做显式 board 字段接地（``vocab.resolve``）与 SQLite 读写。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import date, datetime, timedelta
from typing import Any, Mapping, Optional, Sequence

from sqlalchemy import delete, select

from src.got.node4.announcements import is_negative_announcement_title
from src.got.node4.lexicon import (
    BUCKET_KEYS,
    classify_event_bucket,
    detect_direction,
    is_macro_digest_title,
)
from src.got.news_retrieval import normalize_title
from src.storage import DatabaseManager, Node4BoardLedgerRecord

logger = logging.getLogger(__name__)

# ── 稳定 event_kind 口径 ──
EVENT_KIND_RAW_NEWS = "raw_news"
EVENT_KIND_BUCKET = "bucket_event"
EVENT_KIND_ANNOUNCEMENT = "announcement"
EVENT_KIND_COMMODITY = "commodity"

MAX_BOARDS_PER_ITEM = 4
UNMAPPED_BOARD_CODE = ""
UNMAPPED_BOARD_NAME = "unmapped"
QUERY_LIMIT = 200
DEFAULT_LOOKBACK_DAYS = 14
DEFAULT_LEDGER_DAYS = 30
DEFAULT_FERMENT_MIN_MENTIONS = 3
CLUSTER_SCAN_LIMIT = 5000
#: 台账规模越大，发酵簇的提及门禁越严：effective = max(min_mentions, ceil(rows / 500))。
CLUSTER_DENSITY_DIVISOR = 500


#: 各来源的默认证据置信度（无显式 confidence 时）。
_CONFIDENCE_BY_KIND = {
    EVENT_KIND_RAW_NEWS: 0.5,
    EVENT_KIND_BUCKET: 0.7,
    EVENT_KIND_ANNOUNCEMENT: 1.0,
    EVENT_KIND_COMMODITY: 0.7,
}

_KIND_ALIASES = {
    "raw_news": EVENT_KIND_RAW_NEWS,
    "news": EVENT_KIND_RAW_NEWS,
    "bucket_event": EVENT_KIND_BUCKET,
    "event": EVENT_KIND_BUCKET,
    "announcement": EVENT_KIND_ANNOUNCEMENT,
    "announcements": EVENT_KIND_ANNOUNCEMENT,
    "ann": EVENT_KIND_ANNOUNCEMENT,
    "commodity": EVENT_KIND_COMMODITY,
    "commodities": EVENT_KIND_COMMODITY,
    "futures": EVENT_KIND_COMMODITY,
}

_DIRECTIONS = ("positive", "negative", "neutral")

#: 原始新闻中的明显谣言/标题党标记：撤销台账挂载（仅 raw_news 生效）。
_RAW_NEWS_NOISE_TITLE_MARKERS = (
    "谣言",
    "传闻",
    "网传",
    "据说",
    "真的假的",
)

#: 低可信社媒/热搜来源：原始新闻一律不入台账。
_LOW_TRUST_RAW_NEWS_SOURCES = (
    "抖音",
    "快手",
    "小红书",
    "B站热搜",
    "百度热搜",
)


def _is_raw_news_noise(title: str, source: str) -> bool:
    """原始新闻噪声判定：谣言/标题党标题 + 低可信社媒来源 + 今日头条问句。"""
    text = str(title or "")
    source_text = str(source or "")
    if any(marker in text for marker in _RAW_NEWS_NOISE_TITLE_MARKERS):
        return True
    if any(noisy in source_text for noisy in _LOW_TRUST_RAW_NEWS_SOURCES):
        return True
    if "今日头条" in source_text and ("？" in text or "?" in text):
        return True
    return False


# =============================================================================
# 基础工具
# =============================================================================

def _config_int(name: str, default: int) -> int:
    """读取 catalyst_config 常量，缺省回退环境变量，再回退内置默认。"""
    try:
        from src.got import catalyst_config

        value = getattr(catalyst_config, name, None)
        if value is not None:
            return max(1, int(value))
    except Exception:
        pass
    try:
        return max(1, int(os.environ.get(name, str(default))))
    except (TypeError, ValueError):
        return default


def _coerce_date(value: Any) -> date:
    """把 date/datetime/ISO 字符串规整成 date；无法解析时取今天。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text:
            try:
                return date.fromisoformat(text[:10])
            except ValueError:
                return date.today()
    return date.today()


def _as_str(value: Any, limit: Optional[int] = None) -> str:
    """安全转字符串（None → ""），可选截断。"""
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        text = value.isoformat()
    elif isinstance(value, str):
        text = value.strip()
    else:
        text = str(value).strip()
    if limit and len(text) > limit:
        text = text[:limit]
    return text


def _pick(item: Any, keys: Sequence[str]) -> Any:
    """按顺序取第一个非空字段（Mapping 兼容）。"""
    if not isinstance(item, Mapping):
        return None
    for key in keys:
        try:
            value = item.get(key)
        except Exception:
            continue
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, (list, tuple, set, dict)) and not value:
            continue
        return value
    return None


def _canonical_kind(event_kind: Any) -> str:
    text = _as_str(event_kind).lower()
    return _KIND_ALIASES.get(text, text or EVENT_KIND_RAW_NEWS)


def _digest(*parts: Any) -> str:
    payload = "|".join(_as_str(part) for part in parts)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _title_digest(title: str) -> str:
    return hashlib.sha1(normalize_title(title).encode("utf-8")).hexdigest()[:12]


def _empty_stats() -> dict[str, int]:
    return {"rows": 0, "inserted": 0, "updated": 0, "pruned": 0, "unmapped": 0}


def _empty_query(board_code: str, lookback_days: int) -> dict[str, Any]:
    return {
        "board_code": board_code,
        "lookback_days": int(lookback_days or 0),
        "items": [],
        "count": 0,
        "fermenting_cluster": False,
        "ferment_days": 0,
        "first_seen": None,
        "last_seen": None,
    }


def _iso_date(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()[:10]
    text = _as_str(value)
    return text[:10] if text else None


def _parse_terms(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(term).strip() for term in value if str(term).strip()]
    text = _as_str(value)
    if not text:
        return []
    try:
        data = json.loads(text)
        if isinstance(data, list):
            return [str(term).strip() for term in data if str(term).strip()]
    except (TypeError, ValueError):
        pass
    return [part.strip() for part in text.split(",") if part.strip()]


def _as_bool(value: Any, default: bool = False) -> bool:
    """安全转布尔：兼容 bool/int/常见字符串；无法判定时回退 default。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    text = _as_str(value).lower()
    if text in ("1", "true", "yes", "y", "on"):
        return True
    if text in ("0", "false", "no", "n", "off", ""):
        return False
    return default


def _parse_sources(value: Any) -> list[str]:
    """sources_seen 规范化为去重排序后的字符串列表。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        candidates: Any = value
    else:
        text = _as_str(value)
        if not text:
            return []
        try:
            candidates = json.loads(text)
        except (TypeError, ValueError):
            candidates = [part.strip() for part in text.split(",")]
    if isinstance(candidates, str):
        candidates = [candidates]
    elif isinstance(candidates, (list, tuple, set)):
        candidates = list(candidates)
    else:
        return []
    out = {_as_str(item) for item in candidates}
    out.discard("")
    return sorted(out)


def _sources_json(value: Any) -> str:
    """sources_seen → 规范 JSON 列表字符串（排序去重，空列表为 "[]"）。"""
    return json.dumps(_parse_sources(value), ensure_ascii=False)


# =============================================================================
# 词汇表接地
# =============================================================================

def _board_name(vocab: Any, code: str) -> str:
    by_code = getattr(vocab, "by_code", {}) or {}
    entry = by_code.get(code)
    if entry is None:
        return ""
    if isinstance(entry, Mapping):
        return _as_str(entry.get("name"), 64)
    return _as_str(getattr(entry, "name", None), 64)


def _resolve_board_ref(ref: Any, vocab: Any) -> str:
    """把 board_code / board_name / 别名解析成白名单 code；无命中返回 ""。"""
    text = _as_str(ref, 64)
    if not text:
        return ""
    by_code = getattr(vocab, "by_code", {}) or {}
    if text in by_code:
        return text
    resolver = getattr(vocab, "resolve", None)
    if callable(resolver):
        try:
            resolved = resolver(text)
        except Exception:
            resolved = None
        if isinstance(resolved, str) and resolved in by_code:
            return resolved
        code = getattr(resolved, "code", None) if resolved is not None else None
        if code and (not by_code or str(code) in by_code):
            return str(code)
    by_name = getattr(vocab, "by_name", {}) or {}
    entry = by_name.get(text)
    if entry is not None:
        code = getattr(entry, "code", None)
        if isinstance(entry, Mapping):
            code = entry.get("code", code)
        if code:
            return str(code)
    return ""


def _explicit_boards(item: Mapping[str, Any], vocab: Any) -> list[tuple[str, str]]:
    """抽取事件显式携带的板块（board_codes / board_code / board_names）。"""
    refs: list[Any] = []
    for key in ("board_code", "board_name"):
        raw = item.get(key)
        if raw:
            refs.append(raw)
    for key in ("board_codes", "board_names"):
        raw = item.get(key)
        if isinstance(raw, (list, tuple, set)):
            refs.extend(value for value in raw if value)
        elif isinstance(raw, Mapping):
            # board_names 可能为 {board_code: board_name}；按 code 解析（名称亦可 resolve）。
            refs.extend(raw.keys())

    out: list[tuple[str, str]] = []
    for ref in refs:
        code = _resolve_board_ref(ref, vocab)
        if not code:
            continue
        if any(code == existing for existing, _ in out):
            continue
        name = _board_name(vocab, code) or _as_str(ref, 64)
        out.append((code, name or code))
        if len(out) >= MAX_BOARDS_PER_ITEM:
            break
    return out


# =============================================================================
# 稳定 item_id
# =============================================================================

def _announcement_art_code(item: Mapping[str, Any]) -> str:
    art = _as_str(_pick(item, ("art_code", "artCode", "announcement_id")))
    if art:
        return art
    evidence = item.get("evidence_ids")
    if isinstance(evidence, (list, tuple, set)):
        for ref in evidence:
            text = _as_str(ref)
            if text.startswith("ann:"):
                return text[4:].strip()
    return ""


def _build_item_id(
    item: Mapping[str, Any],
    event_kind: str,
    day: date,
    title: str,
    source: str,
    published_at: str,
) -> str:
    if event_kind == EVENT_KIND_ANNOUNCEMENT:
        art = _announcement_art_code(item)
        return f"ann:{art}" if art else f"ann:{_digest(title, source)}"
    if event_kind == EVENT_KIND_COMMODITY:
        code = _as_str(_pick(item, ("code", "symbol", "commodity_code")))
        stamp = published_at[:10] if published_at else ""
        event_id = _as_str(_pick(item, ("event_id",)))
        if event_id.startswith("n4c_"):
            parts = event_id.split("_")
            if not code and len(parts) >= 2:
                code = parts[-1]
            if not stamp and len(parts) >= 3:
                candidate = parts[-2]
                try:
                    stamp = date.fromisoformat(candidate[:10]).isoformat()
                except ValueError:
                    stamp = ""
        if not code:
            code = _as_str(_pick(item, ("name",))) or "unknown"
        return f"commodity:{code}:{stamp or day.isoformat()}"
    if event_kind == EVENT_KIND_RAW_NEWS:
        return f"news:{source}:{_title_digest(title)}"
    event_id = _as_str(_pick(item, ("event_id", "cluster_id")))
    if event_id:
        return f"evt:{event_id}"
    return f"{event_kind}:{_digest(title, source)}"


# =============================================================================
# 行构建（纯函数）
# =============================================================================

def _signal_bucket(item: Mapping[str, Any], title: str, summary: str, event_type: str) -> str:
    explicit = _as_str(item.get("signal_bucket")) or _as_str(item.get("event_bucket"))
    if explicit in BUCKET_KEYS:
        return explicit
    try:
        derived = classify_event_bucket(title, summary, event_type)
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning("[Node4/ledger] 事件分桶失败（回退 macro_policy）: %s", exc)
        derived = ""
    return derived if derived in BUCKET_KEYS else BUCKET_KEYS[0]


def _direction(item: Mapping[str, Any], text: str) -> str:
    explicit = _as_str(item.get("direction")).lower()
    if explicit in _DIRECTIONS:
        return explicit
    try:
        derived = detect_direction(text)
    except Exception:  # noqa: BLE001 - fail-open
        derived = "neutral"
    return derived if derived in _DIRECTIONS else "neutral"


def _confidence(item: Mapping[str, Any], event_kind: str) -> float:
    raw = item.get("confidence")
    if raw is not None:
        try:
            value = float(raw)
            if 0.0 <= value <= 1.0:
                return value
        except (TypeError, ValueError):
            pass
    return _CONFIDENCE_BY_KIND.get(event_kind, 0.5)


def _row(
    *,
    item_id: str,
    event_kind: str,
    board_code: str,
    board_name: str,
    title: str,
    summary: str,
    source: str,
    url: str,
    published_at: str,
    stock_code: str,
    signal_bucket: str,
    direction: str,
    trigger_terms: list[str],
    confidence: float,
    day: date,
    content_tag: Optional[str] = None,
    cluster_id: Optional[str] = None,
    is_macro_only: bool = False,
    sources_seen: str = "[]",
    relevance_tier: Optional[str] = None,
    magnitude_tier: Optional[str] = None,
    is_scheduled: bool = False,
    is_quantified: bool = False,
    horizon_type: Optional[str] = None,
    is_trend_innovation: bool = False,
    physical_chain: Optional[str] = None,
) -> dict[str, Any]:
    return {
        "item_id": item_id,
        "event_kind": event_kind,
        "board_code": board_code,
        "board_name": board_name,
        "title": title,
        "summary": summary or None,
        "source": source or None,
        "url": url or None,
        "published_at": published_at or None,
        "stock_code": stock_code or None,
        "signal_bucket": signal_bucket,
        "direction": direction,
        "trigger_terms": json.dumps(trigger_terms, ensure_ascii=False),
        "confidence": confidence,
        "mention_count": 1,
        "first_seen_date": day,
        "last_seen_date": day,
        "content_tag": content_tag,
        "cluster_id": cluster_id,
        "is_macro_only": is_macro_only,
        "sources_seen": sources_seen,
        "relevance_tier": relevance_tier,
        "magnitude_tier": magnitude_tier,
        "is_scheduled": is_scheduled,
        "is_quantified": is_quantified,
        "horizon_type": horizon_type,
        "is_trend_innovation": is_trend_innovation,
        "physical_chain": physical_chain,
    }


def build_ledger_rows(
    items: Optional[Sequence[Mapping[str, Any]]],
    vocab: Any,
    as_of: Any,
    *,
    event_kind: str = EVENT_KIND_RAW_NEWS,
) -> list[dict[str, Any]]:
    """把条目接地为台账行（纯函数，无 IO）。

    只按显式 ``board_code/board_codes/board_name/board_names`` 字段接地
    （调用 ``vocab.resolve``），不做任何文本规则映射；每条 item 产出 1~4 行
    （``MAX_BOARDS_PER_ITEM``），无显式板块时产 1 行 ``board_code=""`` /
    ``board_name="unmapped"``。同一 item 的重复板块只留首行。
    """
    day = _coerce_date(as_of)
    kind = _canonical_kind(event_kind)
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        title = _as_str(_pick(item, ("title", "headline", "name")))
        if not title:
            continue
        summary = _as_str(
            _pick(item, ("summary", "snippet", "description", "content", "digest"))
        )
        source = _as_str(_pick(item, ("source", "channel", "source_channel")), 50) or "unknown"
        if kind == EVENT_KIND_RAW_NEWS and _is_raw_news_noise(title, source):
            continue
        url = _as_str(_pick(item, ("url", "link", "source_url")), 500)
        published_at = _as_str(
            _pick(item, ("published_at", "publish_time", "time", "date", "datetime")), 32
        )
        stock_code = _as_str(
            _pick(
                item,
                ("stock_code",) if kind == EVENT_KIND_COMMODITY else ("stock_code", "symbol"),
            ),
            16,
        )
        event_type = _as_str(_pick(item, ("event_type", "category")))
        text = f"{title} {summary}".strip()
        content_tag = "macro_digest" if is_macro_digest_title(title) else None

        item_id = _build_item_id(item, kind, day, title, source, published_at)
        bucket = _signal_bucket(item, title, summary, event_type)
        direction = _direction(item, text)
        confidence = _confidence(item, kind)
        cluster_id = (
            _as_str(_pick(item, ("cluster_id", "event_cluster_id")), 64) or None
        )
        is_macro_only = _as_bool(item.get("is_macro_only"))
        sources_seen = _sources_json(item.get("sources_seen"))
        relevance_tier = _as_str(item.get("relevance_tier"), 16) or None
        magnitude_tier = _as_str(item.get("magnitude_tier"), 16) or None
        is_scheduled = _as_bool(item.get("is_scheduled"))
        is_quantified = _as_bool(item.get("is_quantified"))
        horizon_type = _as_str(item.get("horizon_type"), 16) or None
        is_trend_innovation = _as_bool(item.get("is_trend_innovation"))
        physical_chain = _as_str(item.get("physical_chain")) or None

        # 仅按显式 board 字段挂载；无显式 board 时落 unmapped 行（规则词表映射已废除）。
        mentions = _explicit_boards(item, vocab)
        if not mentions:
            mentions = [(UNMAPPED_BOARD_CODE, UNMAPPED_BOARD_NAME)]

        for board_code, term in mentions[:MAX_BOARDS_PER_ITEM]:
            key = (item_id, board_code, kind)
            if key in seen:
                continue
            seen.add(key)
            terms: list[str] = []
            for candidate in (term, _board_name(vocab, board_code)):
                if candidate and candidate not in terms:
                    terms.append(candidate)
            rows.append(
                _row(
                    item_id=item_id,
                    event_kind=kind,
                    board_code=board_code,
                    board_name=(
                        UNMAPPED_BOARD_NAME
                        if board_code == UNMAPPED_BOARD_CODE
                        else _board_name(vocab, board_code) or term
                    ),
                    title=title,
                    summary=summary,
                    source=source,
                    url=url,
                    published_at=published_at,
                    stock_code=stock_code,
                    signal_bucket=bucket,
                    direction=direction,
                    trigger_terms=terms,
                    confidence=confidence,
                    day=day,
                    content_tag=content_tag,
                    cluster_id=cluster_id,
                    is_macro_only=is_macro_only,
                    sources_seen=sources_seen,
                    relevance_tier=relevance_tier,
                    magnitude_tier=magnitude_tier,
                    is_scheduled=is_scheduled,
                    is_quantified=is_quantified,
                    horizon_type=horizon_type,
                    is_trend_innovation=is_trend_innovation,
                    physical_chain=physical_chain,
                )
            )
    return rows


# =============================================================================
# 持久化
# =============================================================================

def _dedupe_rows(rows: Optional[Sequence[Mapping[str, Any]]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for row in rows or []:
        if not isinstance(row, Mapping):
            continue
        item_id = _as_str(row.get("item_id"))
        if not item_id:
            continue
        key = (
            item_id,
            _as_str(row.get("board_code")),
            _canonical_kind(row.get("event_kind")),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(row))
    return out


def _model_kwargs(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "item_id": _as_str(row.get("item_id"), 64),
        "event_kind": _canonical_kind(row.get("event_kind")),
        "board_code": _as_str(row.get("board_code"), 16),
        "board_name": _as_str(row.get("board_name"), 64),
        "title": _as_str(row.get("title")),
        "summary": _as_str(row.get("summary")) or None,
        "source": _as_str(row.get("source"), 50) or None,
        "url": _as_str(row.get("url"), 500) or None,
        "published_at": _as_str(row.get("published_at"), 32) or None,
        "stock_code": _as_str(row.get("stock_code"), 16) or None,
        "signal_bucket": _as_str(row.get("signal_bucket"), 32) or None,
        "direction": _as_str(row.get("direction"), 16) or None,
        "trigger_terms": _as_str(row.get("trigger_terms")) or None,
        "confidence": row.get("confidence"),
        "mention_count": int(row.get("mention_count") or 1),
        "first_seen_date": _coerce_date(row.get("first_seen_date")),
        "last_seen_date": _coerce_date(row.get("last_seen_date")),
        "content_tag": _as_str(row.get("content_tag"), 32) or None,
        "cluster_id": _as_str(row.get("cluster_id"), 64) or None,
        "is_macro_only": _as_bool(row.get("is_macro_only")),
        "sources_seen": _sources_json(row.get("sources_seen")),
        "relevance_tier": _as_str(row.get("relevance_tier"), 16) or None,
        "magnitude_tier": _as_str(row.get("magnitude_tier"), 16) or None,
        "is_scheduled": _as_bool(row.get("is_scheduled")),
        "is_quantified": _as_bool(row.get("is_quantified")),
        "horizon_type": _as_str(row.get("horizon_type"), 16) or None,
        "is_trend_innovation": _as_bool(row.get("is_trend_innovation")),
        "physical_chain": _as_str(row.get("physical_chain")) or None,
    }


def _apply_update(existing: Node4BoardLedgerRecord, row: Mapping[str, Any]) -> None:
    """刷新快照字段；只有日期推进才累加 mention_count。"""
    new_last = _coerce_date(row.get("last_seen_date"))
    prev_last = _coerce_date(existing.last_seen_date) if existing.last_seen_date else None

    if prev_last is None or new_last > prev_last:
        existing.last_seen_date = new_last
        existing.mention_count = max(1, int(existing.mention_count or 1)) + 1
    elif new_last < prev_last:
        # 补写旧日期：不回退 last_seen，只在 first_seen 上向前扩展
        pass

    new_first = _coerce_date(row.get("first_seen_date"))
    prev_first = _coerce_date(existing.first_seen_date) if existing.first_seen_date else None
    if prev_first is None or new_first < prev_first:
        existing.first_seen_date = new_first

    existing.board_name = _as_str(row.get("board_name"), 64)
    existing.title = _as_str(row.get("title"))
    existing.summary = _as_str(row.get("summary")) or None
    existing.source = _as_str(row.get("source"), 50) or None
    existing.url = _as_str(row.get("url"), 500) or None
    existing.published_at = _as_str(row.get("published_at"), 32) or None
    existing.stock_code = _as_str(row.get("stock_code"), 16) or None
    existing.signal_bucket = _as_str(row.get("signal_bucket"), 32) or None
    existing.direction = _as_str(row.get("direction"), 16) or None
    existing.trigger_terms = _as_str(row.get("trigger_terms")) or None
    existing.confidence = row.get("confidence")
    existing.content_tag = _as_str(row.get("content_tag"), 32) or None
    new_cluster_id = _as_str(row.get("cluster_id"), 64)
    if new_cluster_id:
        existing.cluster_id = new_cluster_id
    existing.is_macro_only = _as_bool(row.get("is_macro_only"))
    existing.sources_seen = _sources_json(row.get("sources_seen"))
    existing.relevance_tier = _as_str(row.get("relevance_tier"), 16) or None
    existing.magnitude_tier = _as_str(row.get("magnitude_tier"), 16) or None
    existing.is_scheduled = _as_bool(row.get("is_scheduled"))
    existing.is_quantified = _as_bool(row.get("is_quantified"))
    existing.horizon_type = _as_str(row.get("horizon_type"), 16) or None
    existing.is_trend_innovation = _as_bool(row.get("is_trend_innovation"))
    existing.physical_chain = _as_str(row.get("physical_chain")) or None


def _upsert_row(session: Any, row: Mapping[str, Any]) -> str:
    item_id = _as_str(row.get("item_id"), 64)
    board_code = _as_str(row.get("board_code"), 16)
    event_kind = _canonical_kind(row.get("event_kind"))

    stmt = select(Node4BoardLedgerRecord).where(
        Node4BoardLedgerRecord.item_id == item_id,
        Node4BoardLedgerRecord.board_code == board_code,
        Node4BoardLedgerRecord.event_kind == event_kind,
    )
    existing = session.execute(stmt).scalar_one_or_none()
    if existing is None:
        session.add(Node4BoardLedgerRecord(**_model_kwargs(row)))
        return "inserted"
    _apply_update(existing, row)
    return "updated"


def _prune(session: Any, day: date) -> int:
    days = _config_int("GOT_NODE4_LEDGER_DAYS", DEFAULT_LEDGER_DAYS)
    cutoff = day - timedelta(days=days)
    result = session.execute(
        delete(Node4BoardLedgerRecord)
        .where(Node4BoardLedgerRecord.last_seen_date < cutoff)
        .execution_options(synchronize_session=False)
    )
    return max(0, int(getattr(result, "rowcount", 0) or 0))


def persist_ledger_rows(
    rows: Optional[Sequence[Mapping[str, Any]]],
    as_of: Any,
    *,
    session: Any = None,
    db: Any = None,
) -> dict[str, int]:
    """UPSERT 台账行并修剪过期行；返回 ``{rows, inserted, updated, pruned, unmapped}``。"""
    prepared = _dedupe_rows(rows)
    day = _coerce_date(as_of)
    stats = _empty_stats()
    stats["rows"] = len(prepared)
    stats["unmapped"] = sum(
        1 for row in prepared if not _as_str(row.get("board_code"))
    )

    own_session = session is None
    try:
        if own_session:
            manager = db if db is not None else DatabaseManager.get_instance()
            session = manager.get_session()

        for row in prepared:
            outcome = _upsert_row(session, row)
            stats["inserted" if outcome == "inserted" else "updated"] += 1

        session.flush()
        stats["pruned"] = _prune(session, day)
        if own_session:
            session.commit()
        return stats
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning("[Node4/ledger] 台账写入失败（fail-open，返回零计数）: %s", exc)
        if own_session and session is not None:
            try:
                session.rollback()
            except Exception:
                pass
        return _empty_stats()
    finally:
        if own_session and session is not None:
            try:
                session.close()
            except Exception:
                pass


# =============================================================================
# 挂载入口
# =============================================================================

def mount_raw_news(
    items: Optional[Sequence[Mapping[str, Any]]],
    vocab: Any,
    as_of: Any,
    *,
    event_kind: str = EVENT_KIND_RAW_NEWS,
    db: Any = None,
) -> dict[str, int]:
    """原始新闻 → 板块台账。异常一律 warning + 零计数（fail-open）。"""
    try:
        rows = build_ledger_rows(items, vocab, as_of, event_kind=event_kind)
        return persist_ledger_rows(rows, as_of, db=db)
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning("[Node4/ledger] 原始新闻挂载失败（fail-open）: %s", exc)
        return _empty_stats()


def mount_events(
    events: Optional[Sequence[Mapping[str, Any]]],
    vocab: Any,
    as_of: Any,
    *,
    event_kind: str = EVENT_KIND_BUCKET,
    db: Any = None,
) -> dict[str, int]:
    """抽取事件（bucket/公告/商品）→ 板块台账。"""
    try:
        rows = build_ledger_rows(events, vocab, as_of, event_kind=event_kind)
        return persist_ledger_rows(rows, as_of, db=db)
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning("[Node4/ledger] 事件挂载失败（fail-open）: %s", exc)
        return _empty_stats()


# =============================================================================
# 查询
# =============================================================================

def _is_exempted_announcement_row(
    event_kind: Any, direction: Any, title: Any
) -> bool:
    """旧误标公告负面行：标题已被否定句式豁免（期限届满未减持等）。"""
    return (
        _canonical_kind(event_kind) == EVENT_KIND_ANNOUNCEMENT
        and _as_str(direction).strip().lower() == "negative"
        and not is_negative_announcement_title(_as_str(title))
    )


def _row_to_item(row: Node4BoardLedgerRecord) -> Optional[dict[str, Any]]:
    item = {
        "item_id": _as_str(row.item_id),
        "event_kind": _as_str(row.event_kind),
        "board_code": _as_str(row.board_code),
        "board_name": _as_str(row.board_name) or None,
        "title": _as_str(row.title),
        "summary": _as_str(row.summary) or None,
        "source": _as_str(row.source) or None,
        "url": _as_str(row.url) or None,
        "published_at": _as_str(row.published_at) or None,
        "stock_code": _as_str(row.stock_code) or None,
        "signal_bucket": _as_str(row.signal_bucket) or None,
        "direction": _as_str(row.direction) or None,
        "confidence": row.confidence,
        "trigger_terms": _parse_terms(row.trigger_terms),
        "mention_count": int(row.mention_count or 0),
        "first_seen": _iso_date(row.first_seen_date),
        "last_seen": _iso_date(row.last_seen_date),
        "content_tag": _as_str(row.content_tag, 32) or None,
        "cluster_id": _as_str(row.cluster_id, 64) or None,
        "is_macro_only": bool(row.is_macro_only),
        "sources_seen": _parse_sources(row.sources_seen),
        "relevance_tier": _as_str(row.relevance_tier, 16) or None,
        "magnitude_tier": _as_str(row.magnitude_tier, 16) or None,
        "is_scheduled": bool(row.is_scheduled),
        "is_quantified": bool(row.is_quantified),
        "horizon_type": _as_str(row.horizon_type, 16) or None,
        "is_trend_innovation": bool(row.is_trend_innovation),
        "physical_chain": _as_str(row.physical_chain) or None,
    }
    if _is_exempted_announcement_row(
        item.get("event_kind"), item.get("direction"), item.get("title")
    ):
        return None
    return item


def _run_board_query(
    session: Any,
    board_code: str,
    lookback_days: int,
    day: date,
) -> dict[str, Any]:
    cutoff = day - timedelta(days=max(0, int(lookback_days or 0)))
    stmt = (
        select(Node4BoardLedgerRecord)
        .where(
            Node4BoardLedgerRecord.board_code == board_code,
            Node4BoardLedgerRecord.last_seen_date >= cutoff,
        )
        .order_by(
            Node4BoardLedgerRecord.last_seen_date.desc(),
            Node4BoardLedgerRecord.id.desc(),
        )
        .limit(QUERY_LIMIT)
    )
    rows = session.execute(stmt).scalars().all()
    items = []
    for row in rows:
        item = _row_to_item(row)
        if item is None:
            continue
        items.append(item)
    item_ids = {item["item_id"] for item in items if item["item_id"]}
    dates = {item["last_seen"] for item in items if item["last_seen"]}
    firsts = [item["first_seen"] for item in items if item["first_seen"]]

    min_mentions = _config_int(
        "GOT_NODE4_FERMENT_MIN_MENTIONS", DEFAULT_FERMENT_MIN_MENTIONS
    )
    return {
        "board_code": board_code,
        "lookback_days": int(lookback_days or 0),
        "items": items,
        "count": len(items),
        "fermenting_cluster": len(item_ids) >= min_mentions and len(dates) >= 2,
        "ferment_days": len(dates),
        "first_seen": min(firsts) if firsts else None,
        "last_seen": max(dates) if dates else None,
    }


def query_board_ledger(
    board_code: Any,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    as_of: Any = None,
    *,
    session: Any = None,
) -> dict[str, Any]:
    """单板块台账查询：一次索引查询 + 内存聚合。DB 异常返回空结果。"""
    board = _as_str(board_code, 16)
    own_session = session is None
    try:
        day = _coerce_date(as_of)
        if own_session:
            session = DatabaseManager.get_instance().get_session()
        return _run_board_query(session, board, lookback_days, day)
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning(
            "[Node4/ledger] 板块台账查询失败（fail-open，board=%s）: %s", board, exc
        )
        return _empty_query(board, lookback_days)
    finally:
        if own_session and session is not None:
            try:
                session.close()
            except Exception:
                pass


def _majority(values: Sequence[str], tie_default: Optional[str] = None) -> Optional[str]:
    counts: dict[str, int] = {}
    for value in values:
        text = _as_str(value)
        if text:
            counts[text] = counts.get(text, 0) + 1
    if not counts:
        return None
    top = max(counts.values())
    winners = [text for text, count in counts.items() if count == top]
    if len(winners) > 1:
        return tie_default
    return winners[0]


def fermenting_clusters(
    as_of: Any = None,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    min_mentions: int = DEFAULT_FERMENT_MIN_MENTIONS,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """发酵簇：窗口内同板块 distinct item_id >= min_mentions 且跨 >=2 个日期。"""
    day = _coerce_date(as_of)
    cutoff = day - timedelta(days=max(0, int(lookback_days or 0)))
    session = None
    try:
        session = DatabaseManager.get_instance().get_session()
        stmt = (
            select(
                Node4BoardLedgerRecord.board_code,
                Node4BoardLedgerRecord.board_name,
                Node4BoardLedgerRecord.item_id,
                Node4BoardLedgerRecord.event_kind,
                Node4BoardLedgerRecord.title,
                Node4BoardLedgerRecord.signal_bucket,
                Node4BoardLedgerRecord.direction,
                Node4BoardLedgerRecord.mention_count,
                Node4BoardLedgerRecord.last_seen_date,
                Node4BoardLedgerRecord.content_tag,
            )
            .where(
                Node4BoardLedgerRecord.board_code.isnot(None),
                Node4BoardLedgerRecord.board_code != UNMAPPED_BOARD_CODE,
                Node4BoardLedgerRecord.last_seen_date >= cutoff,
            )
            .order_by(
                Node4BoardLedgerRecord.last_seen_date.desc(),
                Node4BoardLedgerRecord.id.desc(),
            )
            .limit(CLUSTER_SCAN_LIMIT)
        )
        rows = session.execute(stmt).all()
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning("[Node4/ledger] 发酵簇查询失败（fail-open）: %s", exc)
        return []
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass

    filtered_rows = [
        row
        for row in rows
        if not _is_exempted_announcement_row(
            row.event_kind, row.direction, row.title,
        )
    ]
    total_rows = len(filtered_rows)
    groups: dict[str, dict[str, Any]] = {}
    for row in filtered_rows:
        code = _as_str(row.board_code)
        if not code:
            continue
        title = _as_str(row.title)
        if _as_str(row.content_tag) == "macro_digest" or is_macro_digest_title(title):
            continue
        group = groups.setdefault(
            code,
            {
                "board_name": "",
                "item_ids": set(),
                "dates": set(),
                "titles": {},
                "buckets": [],
                "item_directions": {},
            },
        )
        if not group["board_name"] and row.board_name:
            group["board_name"] = _as_str(row.board_name)
        if row.item_id:
            group["item_ids"].add(row.item_id)
            direction = _as_str(row.direction).lower()
            if direction:
                group["item_directions"].setdefault(row.item_id, direction)
        seen = _iso_date(row.last_seen_date)
        if seen:
            group["dates"].add(seen)
        if title:
            group["titles"][title] = max(
                group["titles"].get(title, 0), int(row.mention_count or 0)
            )
        group["buckets"].append(_as_str(row.signal_bucket))

    base_threshold = max(1, int(min_mentions or DEFAULT_FERMENT_MIN_MENTIONS))
    density_threshold = (
        total_rows + CLUSTER_DENSITY_DIVISOR - 1
    ) // CLUSTER_DENSITY_DIVISOR
    threshold = max(base_threshold, density_threshold, 1)
    clusters: list[dict[str, Any]] = []
    for code, group in groups.items():
        mentions = len(group["item_ids"])
        ferment_days = len(group["dates"])
        if mentions < threshold or ferment_days < 2:
            continue
        direction_counts: dict[str, int] = {}
        for direction in group["item_directions"].values():
            direction_counts[direction] = direction_counts.get(direction, 0) + 1
        direction = _majority(
            list(group["item_directions"].values()), tie_default="neutral"
        ) or "neutral"
        positive_ratio = (
            direction_counts.get("positive", 0) / mentions if mentions else 0.0
        )
        titles = [
            title
            for title, _ in sorted(
                group["titles"].items(), key=lambda kv: (-kv[1], kv[0])
            )[:5]
        ]
        clusters.append(
            {
                "board_code": code,
                "board_name": group["board_name"],
                "mentions": mentions,
                "ferment_days": ferment_days,
                "first_seen": min(group["dates"]),
                "last_seen": max(group["dates"]),
                "signal_bucket": _majority(group["buckets"]),
                "direction": direction,
                "direction_counts": direction_counts,
                "positive_ratio": positive_ratio,
                "titles": titles,
            }
        )

    clusters.sort(
        key=lambda item: (-item["mentions"], item["last_seen"], item["board_code"])
    )
    cap = 20 if limit is None else max(0, int(limit))
    return clusters[:cap]


def pull_ledger_for_boards(
    board_codes: Optional[Sequence[Any]],
    as_of: Any,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
) -> dict[str, dict[str, Any]]:
    """批量拉取多个板块的台账（共享一个 session，避免重复建连）。"""
    codes: list[str] = []
    try:
        for ref in board_codes or []:
            code = _as_str(ref, 16)
            if code and code not in codes:
                codes.append(code)
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning("[Node4/ledger] 板块列表解析失败（fail-open）: %s", exc)
        return {}
    if not codes:
        return {}

    day = _coerce_date(as_of)
    result: dict[str, dict[str, Any]] = {}
    session = None
    try:
        session = DatabaseManager.get_instance().get_session()
        for code in codes:
            try:
                result[code] = _run_board_query(session, code, lookback_days, day)
            except Exception as exc:  # noqa: BLE001 - fail-open
                logger.warning(
                    "[Node4/ledger] 板块查询失败（board=%s）: %s", code, exc
                )
                result[code] = _empty_query(code, lookback_days)
        return result
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning("[Node4/ledger] 批量台账查询失败（fail-open）: %s", exc)
        return {code: _empty_query(code, lookback_days) for code in codes}
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass


def ledger_total_items(as_of: Any = None, days: int = 30) -> int:
    """窗口内台账 distinct item_id 数（含未挂载行）。异常返回 0。"""
    day = _coerce_date(as_of)
    cutoff = day - timedelta(days=max(0, int(days or 0)))
    session = None
    try:
        session = DatabaseManager.get_instance().get_session()
        stmt = (
            select(
                Node4BoardLedgerRecord.item_id,
                Node4BoardLedgerRecord.event_kind,
                Node4BoardLedgerRecord.direction,
                Node4BoardLedgerRecord.title,
            )
            .where(Node4BoardLedgerRecord.last_seen_date >= cutoff)
            .distinct()
        )
        rows = session.execute(stmt).all()
        item_ids = {
            _as_str(row.item_id)
            for row in rows
            if _as_str(row.item_id)
            and not _is_exempted_announcement_row(
                row.event_kind, row.direction, row.title,
            )
        }
        return len(item_ids)
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning("[Node4/ledger] 台账总量统计失败（fail-open）: %s", exc)
        return 0
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
