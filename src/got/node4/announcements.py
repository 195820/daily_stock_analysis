# -*- coding: utf-8 -*-
"""Node 4 v2.0：结构化公告负面事件（东方财富公告接口）。

与新闻流互补：公告是「已披露事实」，标题含预亏/减持/立案等词时直接构成负面证据，
无需 LLM 再判。只保留负面类型，正向公告（预增/回购/中标等）一律丢弃。

供数 fail-open：网络失败/解析异常返回空列表 + ``failed`` 状态，不阻断 GOT。
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import Any, Mapping, Optional

import requests

from src.got.node4.lexicon import ANNOUNCEMENT_EVENT_TYPES

logger = logging.getLogger(__name__)

__all__ = [
    "fetch_announcements",
    "is_negative_announcement_title",
    "parse_announcement_payload",
    "map_announcements_to_boards",
    "build_announcement_feed",
]

_ANNOUNCEMENT_URL = "https://np-anotice-stock.eastmoney.com/api/security/ann"
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
_HEADERS = {
    "User-Agent": _UA,
    "Referer": "https://data.eastmoney.com/",
    "Accept": "application/json, text/plain, */*",
}

#: 公告词表中的负面类型（正向类型在解析阶段丢弃）。
_NEGATIVE_ANNOUNCEMENT_TYPES = frozenset({
    "major_reduction",
    "earnings_downgrade",
    "regulatory_inquiry",
    "investigation",
    "lockup_release",
    "suspension_risk",
})


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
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


def _parse_date(value: Any) -> Optional[date]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _norm_stock(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value or "").strip()
    if not text:
        return ""
    if text.isdigit():
        return text.zfill(6)
    digits = "".join(ch for ch in text if ch.isdigit())
    return digits[:6].zfill(6) if len(digits) >= 6 else text


def _payload_items(payload: Any) -> list[dict]:
    """从接口 payload / 列表里取公告条目。"""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, Mapping)]
    if not isinstance(payload, Mapping):
        return []
    data = payload.get("data")
    if isinstance(data, Mapping):
        items = data.get("list")
        if isinstance(items, list):
            return [item for item in items if isinstance(item, Mapping)]
    if isinstance(payload.get("list"), list):
        return [item for item in payload["list"] if isinstance(item, Mapping)]
    return []


#: 减持类公告中的「未减持/终止/取消」否定句式：判定 ``major_reduction`` 前先剥离。
_MAJOR_REDUCTION_NEGATION_RE = re.compile(
    r"(?:股份)?(?:减持计划)?(?:实施)?(?:期限|时间)?届满(?:暨)?未减持(?:公司)?(?:股份)?"
    r"|提前终止(?:股份)?减持(?:计划)?"
    r"|取消(?:股份)?减持(?:计划)?"
)
#: 剥离否定句式后的实质减持关键词（``major_reduction`` 专用）。
_MAJOR_REDUCTION_ACTIVE_KEYWORDS = ("拟减持", "继续减持", "减持计划", "减持股份")


def _match_negative_type(text: str) -> str:
    """按标题/公告栏目命中负面事件类型；声明序首个命中定性。"""
    if not text:
        return ""
    for event_type, keywords in ANNOUNCEMENT_EVENT_TYPES.items():
        if event_type not in _NEGATIVE_ANNOUNCEMENT_TYPES:
            continue
        if event_type == "major_reduction":
            # 否定句式（期限届满未减持 / 提前终止 / 取消减持计划）先剥离，
            # 残余文本仍含实质减持词才认定为减持利空。
            residual = _MAJOR_REDUCTION_NEGATION_RE.sub("", text)
            if any(word in residual for word in _MAJOR_REDUCTION_ACTIVE_KEYWORDS):
                return event_type
            continue
        if any(keyword and keyword in text for keyword in keywords or ()):
            return event_type
    return ""


def is_negative_announcement_title(title: str) -> bool:
    """公告标题是否仍构成负面事件（复用 `_match_negative_type` 否定豁免语义）。

    期限届满未减持 / 提前终止减持 / 取消减持计划等否定句式不算负面；
    「期限届满未减持及后续拟减持」残余仍含实质减持词，仍判负面。
    """
    return bool(_match_negative_type(str(title or "")))


#: 问询函程序性回复/中介意见标题标记：不构成新增监管风险，解析阶段跳过。
_PROCEDURAL_INQUIRY_MARKERS = (
    "回复",
    "核查意见",
    "法律意见",
    "评估报告",
    "评估事项",
    "财务事项的说明",
)


def _is_procedural_inquiry_reply(event_type: str, title: str) -> bool:
    """问询函的中介/回复类程序性公告；实际收到问询函的公告仍保留。"""
    if event_type != "regulatory_inquiry":
        return False
    if "问询函" not in title:
        return False
    return any(marker in title for marker in _PROCEDURAL_INQUIRY_MARKERS)


# --------------------------------------------------------------------------- #
# 采集 / 解析
# --------------------------------------------------------------------------- #
def fetch_announcements(as_of: Any, limit: int = 200, timeout: int = 10) -> list[dict]:
    """拉取东方财富 A 股公告列表（原始条目，未过滤）。失败返回空列表。"""
    try:
        params = {
            "sr": -1,
            "page_size": int(limit),
            "page_index": 1,
            "ann_type": "A",
            "client_source": "web",
        }
        response = requests.get(
            _ANNOUNCEMENT_URL,
            params=params,
            headers=_HEADERS,
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # noqa: BLE001 — 公告源失败不阻断 GOT
        logger.warning("[Node4/announcements] 公告拉取失败: %s", exc)
        return []
    return _payload_items(payload)


def parse_announcement_payload(payload: Any, as_of: Any) -> list[dict]:
    """解析公告 payload：日期窗口 ``[as_of-1, as_of]`` + 只留负面类型。"""
    day = _as_date(as_of)
    low = day - timedelta(days=1)
    events: list[dict] = []
    seen_clusters: set[tuple[str, str, str]] = set()
    for item in _payload_items(payload):
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        published = _parse_date(item.get("notice_date") or item.get("display_time"))
        if published is None or not (low <= published <= day):
            continue
        art_code = str(item.get("art_code") or "").strip()
        if not art_code:
            continue
        columns = [
            str(column.get("column_name") or "").strip()
            for column in (item.get("columns") or [])
            if isinstance(column, Mapping) and column.get("column_name")
        ]
        event_type = _match_negative_type(" ".join([title, *columns]))
        if not event_type:
            continue
        if _is_procedural_inquiry_reply(event_type, title):
            continue
        codes = [code for code in (item.get("codes") or []) if isinstance(code, Mapping)]
        stock_code = _norm_stock(codes[0].get("stock_code")) if codes else ""
        stock_name = str(codes[0].get("short_name") or "").strip() if codes else ""
        cluster_key = (stock_code or art_code, event_type, published.isoformat())
        if cluster_key in seen_clusters:
            continue
        seen_clusters.add(cluster_key)
        events.append({
            "title": title,
            "summary": " / ".join(columns) or title,
            "stock_code": stock_code,
            "stock_name": stock_name,
            "event_type": event_type,
            "direction": "negative",
            "confidence": 1.0,
            "evidence_ids": [f"ann:{art_code}"],
            "source_channel": "structured_announcement",
            "published_at": published.isoformat(),
            "url": f"https://data.eastmoney.com/notices/detail/{art_code}.html",
        })
    logger.info("[Node4/announcements] 负面公告: %d 条（窗口 %s~%s）", len(events), low, day)
    return events


def map_announcements_to_boards(events: list[dict], vocab: Any) -> list[dict]:
    """用 ``stock_to_boards`` 把个股公告映射到板块（行业板块优先）。"""
    by_code = getattr(vocab, "by_code", {}) or {}
    stock_to_boards = getattr(vocab, "stock_to_boards", {}) or {}
    mapped: list[dict] = []
    for event in events or []:
        stock_code = _norm_stock(event.get("stock_code"))
        refs = stock_to_boards.get(stock_code) or []
        entries = []
        for ref in refs:
            code = str(getattr(ref, "code", "") or ref)
            entry = by_code.get(code)
            if entry is not None and entry not in entries:
                entries.append(entry)
        if not entries:
            continue
        industry = next(
            (entry for entry in entries if getattr(entry, "board_type", "") == "industry"),
            None,
        )
        primary = industry or entries[0]
        enriched = dict(event)
        enriched["board_code"] = str(getattr(primary, "code", "") or "")
        enriched["board_name"] = str(getattr(primary, "name", "") or "")
        enriched["board_codes"] = [str(getattr(entry, "code", "") or "") for entry in entries]
        mapped.append(enriched)
    return mapped


def build_announcement_feed(
    as_of: Any,
    vocab: Any,
    *,
    enabled: bool = True,
    limit: int = 200,
) -> tuple[list[dict], str]:
    """采集 + 解析 + 板块映射。

    Returns:
        ``(events, status)``，status ∈ ``ok / empty / disabled / failed``。
    """
    if not enabled:
        return [], "disabled"
    try:
        payload = fetch_announcements(as_of, limit=limit)
        if not payload:
            return [], "failed"
        events = parse_announcement_payload(payload, as_of)
        if not events:
            return [], "empty"
        events = map_announcements_to_boards(events, vocab)
        return (events, "ok") if events else ([], "empty")
    except Exception as exc:  # noqa: BLE001 — fail-open
        logger.warning("[Node4/announcements] 公告流构建失败: %s", exc)
        return [], "failed"
