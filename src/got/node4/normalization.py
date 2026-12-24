# -*- coding: utf-8 -*-
"""Node 4 v3.0 共享归一化工具（纯标准库，零重依赖）。

职责：
- ``normalize_title``：与 ``src.got.news_retrieval.normalize_title`` 同口径；
- ``normalize_published_at`` / ``normalize_created_at``：统一为 UTC-naive
  ``YYYY-MM-DD HH:MM:SS`` 字符串；
- ``compute_raw_key``：跨机稳定原始新闻业务键；
- ``infer_source_type``：历史行 / 新采集条的确定性 ``source_type`` 兜底。

注意：本模块会被 ``src/storage.py`` 的迁移代码在运行时导入，因此只允许依赖标准库。
"""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, time, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

UTC_NAIVE_FORMAT = "%Y-%m-%d %H:%M:%S"
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_NORM_PUNCT_RE = re.compile(r"[^\w一-鿿]")
_SPACE_RE = re.compile(r"\s+")

#: 渠道类型 → source_type（历史行与缺失字段兜底；显式值优先）。
_SOURCE_TYPE_BY_SOURCE: dict[str, str] = {
    "cls": "cls",
    "cls_telegraph": "cls",
    "sina": "sina",
    "eastmoney": "eastmoney",
    "wallstreetcn": "wallstreetcn",
    "wallstcn": "wallstreetcn",
    "gov": "gov",
    "stats": "stats",
    "global_tech": "global_tech",
    "openai_blog": "global_tech",
    "openai_news": "global_tech",
    "nvidia_newsroom": "global_tech",
    "anthropic_news": "global_tech",
    "deepmind_blog": "global_tech",
    "huggingface_blog": "global_tech",
    "techcrunch": "global_tech",
    "newsnow": "newsnow",
    "ths_hot": "ths_hot",
    "nga_forum": "nga_forum",
    "announcement": "announcement",
}

_UTC_NAIVE_SOURCE_PREFIXES = (
    "intelligence",
    "global_tech",
    "openai",
    "nvidia",
    "anthropic",
    "deepmind",
    "huggingface",
    "techcrunch",
    "rss",
)


def normalize_title(title: Any) -> str:
    """标题归一化：去标点/统一小写/压缩空白（与 news_retrieval 同口径）。"""
    text = str(title or "").strip().lower()
    text = _NORM_PUNCT_RE.sub("", text)
    text = _SPACE_RE.sub("", text)
    return text[:200]


def infer_source_type(source: Any, explicit: Any = None) -> str:
    """确定性 ``source_type``：显式有效值优先，否则按 source 映射。"""
    explicit_text = str(explicit or "").strip()
    if explicit_text and explicit_text != "intelligence":
        return explicit_text
    raw = str(source or "").strip()
    lowered = raw.lower()
    if lowered in _SOURCE_TYPE_BY_SOURCE:
        return _SOURCE_TYPE_BY_SOURCE[lowered]
    for known, mapped in _SOURCE_TYPE_BY_SOURCE.items():
        if lowered.startswith(known + "_"):
            return mapped
    if lowered.startswith("intelligence_"):
        return explicit_text or "intelligence"
    if any(lowered.startswith(prefix) for prefix in ("openai", "nvidia", "anthropic", "techcrunch")):
        return "global_tech"
    if lowered.startswith("rss-"):
        return "intelligence"
    return explicit_text or (raw[:32] if raw else "unknown")


def _source_is_utc_naive(source: Any) -> bool:
    lowered = str(source or "").strip().lower()
    return any(lowered.startswith(prefix) for prefix in _UTC_NAIVE_SOURCE_PREFIXES)


def _to_utc_naive_datetime(dt: datetime) -> datetime:
    if dt.tzinfo is not None and dt.utcoffset() is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.replace(tzinfo=None)


def _parse_datetime(value: Any) -> Optional[datetime]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time.min)
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    normalized = text.replace("Z", "+00:00") if text.endswith("Z") else text
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        pass
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y/%m/%d",
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def normalize_published_at(
    value: Any,
    *,
    source: Any = "",
    source_type: Any = "",
) -> str:
    """published_at → UTC-naive ``YYYY-MM-DD HH:MM:SS``。

    - 带时区/偏移量（含 ``Z``）的 ISO/RFC 时间：按原偏移转 UTC；
    - 无时区：中国快讯/公告/未知源按 Asia/Shanghai 解释；已知 UTC-naive 渠道
      （intelligence/global_tech 等）按 UTC 解释；
    - 空值/不可解析：返回空串（保留旧行缺失语义，不伪造时间）。
    """
    parsed = _parse_datetime(value)
    if parsed is None:
        return ""
    if parsed.tzinfo is not None and parsed.utcoffset() is not None:
        utc_dt = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    elif _source_is_utc_naive(source) or str(source_type or "").strip() == "global_tech":
        utc_dt = parsed.replace(tzinfo=None)
    else:
        local_dt = parsed.replace(tzinfo=SHANGHAI_TZ)
        utc_dt = local_dt.astimezone(timezone.utc).replace(tzinfo=None)
    return utc_dt.strftime(UTC_NAIVE_FORMAT)


def normalize_created_at(value: Any) -> str:
    """created_at → UTC-naive ``YYYY-MM-DD HH:MM:SS``（aware 转 UTC，naive 原样）。"""
    parsed = _parse_datetime(value)
    if parsed is None:
        return ""
    return _to_utc_naive_datetime(parsed).strftime(UTC_NAIVE_FORMAT)


def utc_naive_string(dt: Optional[datetime]) -> str:
    if dt is None:
        return ""
    return _to_utc_naive_datetime(dt).strftime(UTC_NAIVE_FORMAT)


def compute_raw_key(source: Any, published_at_utc: Any, title: Any) -> str:
    """跨机稳定业务键：``sha1(source|published_at_utc|normalize_title)[:16]``。"""
    payload = f"{str(source or '').strip()}|{str(published_at_utc or '').strip()}|{normalize_title(title)}"
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


__all__ = [
    "UTC_NAIVE_FORMAT",
    "SHANGHAI_TZ",
    "compute_raw_key",
    "infer_source_type",
    "normalize_created_at",
    "normalize_published_at",
    "normalize_title",
    "utc_naive_string",
]
