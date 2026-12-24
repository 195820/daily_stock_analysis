# -*- coding: utf-8 -*-
"""Node 4 v3.0 Phase 2：72h 聚类、30d 注册表归并与受控粗排。

职责边界：
- 仅复用 ``news_retrieval.index_news_clusters`` 聚类内核，绝不调用 ``read_news``；
- Embedding 缺失/超时/部分缺失全部 fail-open，必要时降级 Jaccard 与词法原型召回；
- 跨 72h 窗口通过 ``node4_cluster_registry`` 保持稳定 ``cls:`` 身份；
- 纯确定性计算（代表条目 / BurstScore / 保送等级），零 LLM、零网络。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional, Sequence

from src.got.news_attribution import update_raw_news_cluster_ids
from src.got.news_retrieval import (
    index_news_clusters,
    normalize_title,
    title_similarity,
)
from src.got.node4.lexicon import (
    classify_event_bucket,
    classify_noise_penalty,
)
from src.got.node4.normalization import (
    compute_raw_key,
    infer_source_type,
    normalize_published_at,
)
from src.got.node4.prototypes import (
    MIN_RECALL_SCORE,
    lexical_recall_score,
    recall_prototype_candidates,
)

logger = logging.getLogger(__name__)

#: Node 4 v3.0 精读池硬上限（6 批 × 8 簇）。
DEFAULT_DEEPREAD_MAX = 48
#: 跨日注册表活跃窗口（天）。
REGISTRY_LOOKBACK_DAYS = 30
#: 簇内成员 published_at 最大跨度。
MAX_CLUSTER_SPAN_HOURS = 72
#: 注册表向量/成员匹配阈值。
REGISTRY_COSINE_THRESHOLD = 0.78
REGISTRY_TITLE_SIMILARITY_THRESHOLD = 0.55
#: 72h 内爆发的固定基准口径（7 天 ≈ 28 个 6h 桶）。
BURST_BASELINE_BUCKETS = 28.0
BURST_RATIO_CAP = 5.0
#: 选池前置原型词法打分权重（仅用于 pool admission，不改变最终 Top12 召回阈值）。
PROTOTYPE_PREFILTER_NAME_WEIGHT = 8.0
PROTOTYPE_PREFILTER_ALIAS_WEIGHT = 5.0
PROTOTYPE_PREFILTER_CACHE_NAME_WEIGHT = 4.0
PROTOTYPE_PREFILTER_FAMILY_WEIGHT = 4.0
#: 同一板块主题族最多进入精读池的簇数，防止单一热点淹没 48 池。
PROTOTYPE_PREFILTER_FAMILY_CAP = 4
PREFILTER_P2_QUOTA_RATIO = 1.0 / 3.0
PREFILTER_P3_QUOTA_RATIO = 1.0 / 4.0

_HIGH_QUALITY_SOURCES = {
    "cls",
    "wallstcn",
    "wallstreetcn",
    "sina",
    "gov",
    "stats",
    "global_tech",
}
_TOP_POLICY_KEYWORDS = (
    "国务院",
    "中共中央",
    "政治局",
    "央行",
    "证监会",
    "发改委",
    "财政部",
    "货币政策",
    "财政政策",
    "中央经济工作会议",
)
_UTC_NAIVE_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
_DISASTER_SUPPLY_WORDS = (
    "停产",
    "减产",
    "限产",
    "短缺",
    "紧缺",
    "断供",
    "供给收缩",
    "供给",
    "涨价",
    "提价",
    "干旱",
    "洪涝",
    "台风",
    "暴雨",
    "地震",
    "海啸",
    "厄尔尼诺",
    "拉尼娜",
    "极端天气",
    "出口管制",
    "反倾销",
    "事故",
    "爆炸",
    "起火",
    "运输中断",
    "港口拥堵",
    "罢工",
    "灾害",
    "灾情",
)


# --------------------------------------------------------------------------- #
# 通用小工具
# --------------------------------------------------------------------------- #
def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _as_date_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return _to_utc_naive(value).date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return ""
    parsed = _parse_utc_naive(text)
    if parsed is not None:
        return parsed.date().isoformat()
    return text[:10]


def _to_utc_naive(dt: datetime) -> datetime:
    if dt.tzinfo is not None and dt.utcoffset() is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.replace(tzinfo=None)


def _parse_utc_naive(value: Any) -> Optional[datetime]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return _to_utc_naive(value)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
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
        return _to_utc_naive(datetime.fromisoformat(normalized))
    except ValueError:
        pass
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _normalize_utc_string(value: Any) -> str:
    parsed = _parse_utc_naive(value)
    if parsed is None:
        return ""
    return parsed.strftime("%Y-%m-%d %H:%M:%S")


def _vector_of(value: Any) -> Optional[list[float]]:
    if value is None:
        return None
    if isinstance(value, str):
        value = _parse_json(value, None)
    if not isinstance(value, (list, tuple)) or not value:
        return None
    try:
        return [float(x) for x in value]
    except (TypeError, ValueError):
        return None


def _mean_vectors(vectors: Sequence[Sequence[float]]) -> Optional[list[float]]:
    valid = [_vector_of(v) for v in vectors]
    valid = [v for v in valid if v]
    if not valid:
        return None
    dim = len(valid[0])
    matching = [v for v in valid if len(v) == dim]
    if not matching:
        return None
    count = float(len(matching))
    return [sum(v[i] for v in matching) / count for i in range(dim)]


def _cosine(a: Optional[Sequence[float]], b: Optional[Sequence[float]]) -> float:
    va = _vector_of(a) if not isinstance(a, (list, tuple)) else a
    vb = _vector_of(b) if not isinstance(b, (list, tuple)) else b
    if not va or not vb or len(va) != len(vb):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(va, vb):
        fx = float(x)
        fy = float(y)
        dot += fx * fy
        na += fx * fx
        nb += fy * fy
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


def _parse_json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (list, tuple, dict)):
        return value
    text = str(value).strip()
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _parse_str_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        parsed: Any = list(value)
    else:
        parsed = _parse_json(value, [])
    if isinstance(parsed, str):
        parsed = [parsed]
    if not isinstance(parsed, (list, tuple)):
        return []
    out: list[str] = []
    for item in parsed:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _member_sort_key(item: Mapping[str, Any]) -> tuple:
    return (
        str(item.get("published_at") or "9999-12-31 23:59:59"),
        str(item.get("raw_key") or item.get("title") or ""),
    )


def _earliest_member(members: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    if not members:
        return {}
    return min(members, key=_member_sort_key)


# --------------------------------------------------------------------------- #
# 归一化 / 文本
# --------------------------------------------------------------------------- #
def normalize_cluster_items(items: Sequence[Mapping[str, Any]]) -> list[dict]:
    """规范化窗口原始条目：补 raw_key、published_at UTC-naive、过滤空标题。"""
    normalized: list[dict] = []
    for raw in items or []:
        if not isinstance(raw, Mapping):
            continue
        title = str(raw.get("title") or raw.get("title_original") or "").strip()
        if not title:
            continue
        item = dict(raw)
        source = str(item.get("source") or "").strip()
        source_type = infer_source_type(source, item.get("source_type"))
        raw_published = item.get("published_at")
        if isinstance(raw_published, str) and _UTC_NAIVE_RE.match(raw_published.strip()):
            # load_raw_news_window 回读的 published_at 已是 UTC-naive，原样保留。
            published_at = raw_published.strip()
        else:
            published_at = normalize_published_at(
                raw_published,
                source=source,
                source_type=source_type,
            )
        raw_key = str(item.get("raw_key") or "").strip()
        if not raw_key:
            raw_key = compute_raw_key(source, published_at, title)
        item["title"] = title
        item["source"] = source
        item["source_type"] = source_type
        item["published_at"] = published_at
        item["raw_key"] = raw_key
        item["snippet"] = str(item.get("snippet") or "")
        normalized.append(item)
    return normalized


def cluster_text(item: Mapping[str, Any]) -> str:
    """聚类/嵌入文本：标题 + 换行 + 正文前 300 字。"""
    title = str(item.get("title") or "").strip()
    snippet = str(item.get("snippet") or "")
    return f"{title}\n{snippet[:300]}"


# --------------------------------------------------------------------------- #
# Embedding 阶段
# --------------------------------------------------------------------------- #
def embed_cluster_items(
    items: Sequence[Mapping[str, Any]],
    *,
    cache_path: Optional[Any] = None,
    deadline_seconds: float = 15.0,
    max_miss: int = 300,
    batch_size: int = 25,
    max_workers: int = 4,
) -> tuple[dict[str, list[float]], dict[str, Any]]:
    """按 published_at 倒序去重文本嵌入并映射回 raw_key；全链路 fail-open。"""
    normalized = normalize_cluster_items(items)
    total = len(normalized)
    ordered = sorted(
        normalized,
        key=lambda item: (
            str(item.get("published_at") or ""),
            str(item.get("raw_key") or ""),
        ),
        reverse=True,
    )
    texts: list[str] = []
    seen_texts: set[str] = set()
    for item in ordered:
        text = cluster_text(item)
        if text not in seen_texts:
            seen_texts.add(text)
            texts.append(text)

    base_stats: dict[str, Any] = {
        "cache_hits": 0,
        "misses": 0,
        "embedded": 0,
        "cancelled": 0,
        "deadline_exceeded": 0,
        "skipped": 0,
    }
    vectors_by_text: dict[str, list[float]] = {}
    if texts:
        try:
            from src.got.news_retrieval import embed_texts_cached_v3

            vectors_by_text, embed_stats = embed_texts_cached_v3(
                texts,
                cache_path=cache_path,
                deadline_seconds=deadline_seconds,
                batch_size=batch_size,
                max_workers=max_workers,
                max_miss=max_miss,
            )
            if isinstance(embed_stats, Mapping):
                base_stats.update(dict(embed_stats))
        except Exception as exc:  # noqa: BLE001 —— embedding 失败必须 fail-open
            logger.warning("[Node 4 v3] embedding 阶段失败（fail-open）: %s", exc)
            vectors_by_text = {}

    vectors_by_raw_key: dict[str, list[float]] = {}
    for item in normalized:
        text = cluster_text(item)
        vector = vectors_by_text.get(text)
        if vector:
            raw_key = str(item.get("raw_key") or "")
            if raw_key:
                vectors_by_raw_key[raw_key] = list(vector)
    base_stats["embedded_items"] = len(vectors_by_raw_key)
    base_stats["missing_items"] = max(0, total - len(vectors_by_raw_key))
    return vectors_by_raw_key, base_stats


# --------------------------------------------------------------------------- #
# 代表条目选择
# --------------------------------------------------------------------------- #
def _source_quality(item: Mapping[str, Any]) -> float:
    source = str(item.get("source") or "").strip().lower()
    source_type = str(item.get("source_type") or "").strip().lower()
    inferred = infer_source_type(source, item.get("source_type")).lower()
    if source_type == "global_tech" or inferred == "global_tech":
        return 1.0
    if source in _HIGH_QUALITY_SOURCES or source_type in _HIGH_QUALITY_SOURCES or inferred in _HIGH_QUALITY_SOURCES:
        return 1.0
    if "eastmoney" in {source, source_type, inferred}:
        return 0.9
    return 0.6


def select_representative(
    members: Sequence[Mapping[str, Any]],
    *,
    window_end_utc: Any = None,
) -> tuple[dict, float]:
    """代表条目：近 24h 优先 → RepScore=SourceQuality×FulltextBonus → 时间/长度/raw_key。"""
    candidates = [dict(item) for item in (members or []) if isinstance(item, Mapping)]
    if not candidates:
        return {}, 0.0

    end_dt = _parse_utc_naive(window_end_utc)
    if end_dt is None:
        parsed_times = [
            _parse_utc_naive(item.get("published_at")) for item in candidates
        ]
        parsed_times = [dt for dt in parsed_times if dt is not None]
        if parsed_times:
            end_dt = max(parsed_times)
    if end_dt is not None:
        recent_floor = end_dt - timedelta(hours=24)
        recent = []
        for item in candidates:
            dt = _parse_utc_naive(item.get("published_at"))
            if dt is not None and recent_floor <= dt <= end_dt:
                recent.append(item)
        if recent:
            candidates = recent

    def _rank(item: Mapping[str, Any]) -> tuple:
        snippet = str(item.get("snippet") or "")
        score = _source_quality(item) * (1.2 if len(snippet) >= 200 else 1.0)
        dt = _parse_utc_naive(item.get("published_at"))
        ts = dt.timestamp() if dt is not None else float("-inf")
        raw_key = str(item.get("raw_key") or "")
        # RepScore 降序 → published_at 降序 → len(snippet) 降序 → raw_key 升序
        return (-score, -ts, -len(snippet), raw_key)

    best = min(candidates, key=_rank)
    best_score = float(_source_quality(best) * (1.2 if len(str(best.get("snippet") or "")) >= 200 else 1.0))
    return dict(best), best_score


# --------------------------------------------------------------------------- #
# 簇内聚类（72h + 精确标题归并 + embedding/Jaccard 降级）
# --------------------------------------------------------------------------- #
def _split_members_by_span(
    members: Sequence[Mapping[str, Any]],
    max_hours: float = MAX_CLUSTER_SPAN_HOURS,
) -> list[list[dict]]:
    if not members:
        return []
    decorated = []
    for item in members:
        dt = _parse_utc_naive(item.get("published_at"))
        decorated.append((dt is None, dt or datetime.min, str(item.get("raw_key") or ""), item))
    decorated.sort(key=lambda entry: (entry[0], entry[1], entry[2]))
    groups: list[list[dict]] = []
    current: list[dict] = []
    group_start: Optional[datetime] = None
    span = timedelta(hours=max_hours)
    for missing, dt, _raw_key, item in decorated:
        if current:
            if not missing and group_start is not None and dt - group_start > span:
                groups.append(current)
                current = []
                group_start = None
        if not current:
            group_start = None if missing else dt
        elif group_start is None and not missing:
            group_start = dt
        current.append(dict(item))
    if current:
        groups.append(current)
    return groups


def _cluster_members_bases(
    members: Sequence[Mapping[str, Any]],
    vectors_by_raw_key: Optional[Mapping[str, Sequence[float]]] = None,
) -> list[tuple[dict, Optional[list[float]]]]:
    """精确归一化标题归并：每个 base 记录成员条目与平均向量。"""
    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    for raw in members:
        item = dict(raw)
        norm = normalize_title(item.get("title"))
        if not norm:
            continue
        if norm not in groups:
            groups[norm] = []
            order.append(norm)
        groups[norm].append(item)

    vector_map = vectors_by_raw_key or {}
    result: list[tuple[dict, Optional[list[float]]]] = []
    for norm in order:
        grouped = groups[norm]
        item = dict(grouped[0])
        item["_items"] = grouped
        vecs = []
        for member in grouped:
            raw_key = str(member.get("raw_key") or "")
            vector = vector_map.get(raw_key)
            if vector is not None:
                vecs.append(vector)
        result.append((item, _mean_vectors(vecs) if vecs else None))
    return result


def _collapse_cluster_groups(
    bases: Sequence[dict],
    vectors: Optional[Sequence[Sequence[float]]],
) -> list[list[int]]:
    """调用唯一聚类内核 index_news_clusters，返回 base 索引分组。"""
    clusters = index_news_clusters(list(bases), vectors=vectors)
    groups: list[list[int]] = []
    for cluster in clusters:
        member_ids: list[int] = []
        for member in cluster.members:
            base_id = member.get("_base_idx")
            if isinstance(base_id, int) and base_id not in member_ids:
                member_ids.append(base_id)
        if member_ids:
            groups.append(sorted(member_ids))
    groups.sort(key=lambda ids: ids[0])
    return groups


def _merge_partial_groups(
    bases: Sequence[dict],
    groups: list[list[int]],
) -> list[list[int]]:
    """部分向量场景：合并代表标题相似度 ≥0.45 的向量化/非向量化簇。

    使用 character bigram 倒排索引 + 精确交集计数替代 O(N²) 两两比较，
    在 3,000+ 簇规模下保持与 `title_similarity >= 0.45` 严格等价且耗时约 1s（<2s）。
    """
    if len(groups) <= 1:
        return groups
    parent = list(range(len(groups)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    threshold = 0.45
    rep_titles = [
        normalize_title(str(bases[min(group)].get("title") or ""))
        for group in groups
    ]
    exact_first: dict[str, int] = {}
    bigram_sets: list[set[str]] = []
    bigram_index: dict[str, list[int]] = {}
    for idx, title in enumerate(rep_titles):
        if title:
            prev = exact_first.get(title)
            if prev is not None:
                union(prev, idx)
            else:
                exact_first[title] = idx
        bgs = {title[k:k + 2] for k in range(len(title) - 1)} if len(title) >= 2 else set()
        bigram_sets.append(bgs)
        for bg in bgs:
            bigram_index.setdefault(bg, []).append(idx)

    bg_lens = [len(bgs) for bgs in bigram_sets]
    for i, bgs in enumerate(bigram_sets):
        li = bg_lens[i]
        if not li:
            continue
        overlaps: dict[int, int] = {}
        for bg in bgs:
            for j in bigram_index[bg]:
                if j > i:
                    overlaps[j] = overlaps.get(j, 0) + 1
        for j, inter in overlaps.items():
            if find(i) == find(j):
                continue
            lj = bg_lens[j]
            if inter / (li + lj - inter) >= threshold:
                union(i, j)

    merged: dict[int, list[int]] = {}
    for idx, group in enumerate(groups):
        merged.setdefault(find(idx), []).extend(group)
    result = [sorted(dict.fromkeys(ids)) for ids in merged.values()]
    result.sort(key=lambda ids: ids[0])
    return result


def _sources_of_members(members: Sequence[Mapping[str, Any]]) -> list[str]:
    sources: set[str] = set()
    for member in members:
        source = str(member.get("source") or "").strip()
        if source:
            sources.add(source)
    return sorted(sources)


def _dates_of_members(members: Sequence[Mapping[str, Any]]) -> tuple[str, str]:
    dates = []
    for member in members:
        dt = _parse_utc_naive(member.get("published_at"))
        if dt is not None:
            dates.append(dt.date().isoformat())
    if not dates:
        return "", ""
    return min(dates), max(dates)


def _make_generated_cluster_id(
    members: Sequence[Mapping[str, Any]],
    reserved: set[str],
) -> str:
    earliest = _earliest_member(members)
    title = str(earliest.get("title") or "")
    digest = hashlib.sha1(normalize_title(title).encode("utf-8")).hexdigest()[:12]
    base = f"cls:{digest}"
    candidate = base
    suffix = 2
    while candidate in reserved:
        candidate = f"{base}-{suffix}"
        suffix += 1
    reserved.add(candidate)
    return candidate


def _build_cluster_dict(
    members: Sequence[Mapping[str, Any]],
    vectors_by_raw_key: Optional[Mapping[str, Sequence[float]]],
    reserved_ids: set[str],
) -> dict:
    member_list = [dict(member) for member in members]
    representative, rep_score = select_representative(member_list)
    vecs = []
    for member in member_list:
        vector = (vectors_by_raw_key or {}).get(str(member.get("raw_key") or ""))
        if vector is not None:
            vecs.append(vector)
    centroid = _mean_vectors(vecs) if vecs else None
    sources_seen = _sources_of_members(member_list)
    first_seen, last_seen = _dates_of_members(member_list)
    rep_title = str(representative.get("title") or "")
    rep_snippet = str(representative.get("snippet") or "")
    _, noise_penalty = classify_noise_penalty(
        rep_title,
        is_digest=bool(representative.get("is_digest")),
        source=str(representative.get("source") or ""),
        snippet=rep_snippet,
    )
    return {
        "cluster_id": _make_generated_cluster_id(member_list, reserved_ids),
        "representative": representative,
        "members": member_list,
        "centroid": centroid,
        "sources_seen": sources_seen,
        "first_seen_date": first_seen,
        "last_seen_date": last_seen,
        "mentions_6h": 0,
        "mentions_7d": 0,
        "unique_sources": len(sources_seen),
        "noise_penalty": float(noise_penalty),
        "burst_score": 0.0,
        "burst_ratio": 0.0,
        "rep_score": float(rep_score),
        "prototype_candidates": [],
        "admission_tier": "P4",
        "registry_matched": False,
    }


def cluster_items(
    items: Sequence[Mapping[str, Any]],
    vectors_by_raw_key: Optional[Mapping[str, Sequence[float]]] = None,
) -> list[dict]:
    """72h 候选聚类：精确标题归并 → 向量/Jaccard 内核 → 72h 时间切分。"""
    normalized = normalize_cluster_items(items)
    if not normalized:
        return []

    base_pairs = _cluster_members_bases(normalized, vectors_by_raw_key)
    bases: list[dict] = []
    base_vectors: list[Optional[list[float]]] = []
    for idx, (base, vec) in enumerate(base_pairs):
        base["_base_idx"] = idx
        bases.append(base)
        base_vectors.append(vec)

    all_have = bool(bases) and all(vec is not None for vec in base_vectors)
    none_have = all(vec is None for vec in base_vectors)

    if all_have:
        groups = _collapse_cluster_groups(
            bases,
            [vec for vec in base_vectors if vec is not None],
        )
    elif none_have:
        groups = _collapse_cluster_groups(bases, None)
    else:
        vectorized = [idx for idx, vec in enumerate(base_vectors) if vec is not None]
        unvectorized = [idx for idx, vec in enumerate(base_vectors) if vec is None]
        combined: list[list[int]] = []
        if vectorized:
            sub_bases = [bases[idx] for idx in vectorized]
            # 子集内 _base_idx 保持全局索引，便于回填。
            sub_groups = _collapse_cluster_groups(
                sub_bases,
                [base_vectors[idx] for idx in vectorized],
            )
            combined.extend(sub_groups)
        if unvectorized:
            sub_bases = [bases[idx] for idx in unvectorized]
            sub_groups = _collapse_cluster_groups(sub_bases, None)
            combined.extend(sub_groups)
        groups = _merge_partial_groups(bases, combined)

    reserved_ids: set[str] = set()
    result: list[dict] = []
    for group in groups:
        members: list[dict] = []
        for base_idx in group:
            members.extend(dict(m) for m in (bases[base_idx].get("_items") or []))
        for split_members in _split_members_by_span(members):
            result.append(
                _build_cluster_dict(split_members, vectors_by_raw_key, reserved_ids)
            )
    return result


# --------------------------------------------------------------------------- #
# 30d 注册表归并
# --------------------------------------------------------------------------- #
def _resolve_session(session: Any, db: Any) -> tuple[Any, bool]:
    if session is not None:
        return session, False
    from src.storage import DatabaseManager

    if db is not None:
        if hasattr(db, "get_session"):
            return db.get_session(), True
        if hasattr(db, "query") and hasattr(db, "add"):
            return db, False
    return DatabaseManager.get_instance().get_session(), True


def _row_std(candidate: Mapping[str, Any]) -> tuple[dict, Optional[list[float]], set[str], str]:
    rep = candidate.get("representative") or {}
    centroid = _vector_of(candidate.get("centroid"))
    if centroid is None:
        centroid = _vector_of(candidate.get("centroid_embedding"))
    member_ids: set[str] = set()
    for member_id in _parse_str_list(candidate.get("member_ids")):
        member_ids.add(member_id)
    for member in candidate.get("members") or []:
        raw_key = str(_get(member, "raw_key", "") or "").strip()
        if raw_key:
            member_ids.add(raw_key)
    title = str(_get(rep, "title", "") or candidate.get("title") or "")
    return dict(rep), centroid, member_ids, normalize_title(title)


def _row_keys(row: Any) -> list[str]:
    return _parse_str_list(getattr(row, "member_ids", None))


def _row_sources(row: Any) -> list[str]:
    return _parse_str_list(getattr(row, "sources_seen", None))


class _RegistryIndex:
    """30 天簇注册表的内存倒排 + 向量矩阵索引，消除每次匹配重复 JSON 解析与 O(N×M) 扫描。"""

    def __init__(self, rows: Sequence[Any]) -> None:
        self.rows: list[Any] = list(rows)
        self.row_centroids: list[Optional[list[float]]] = []
        self.row_norm_titles: list[str] = []
        self.row_bigram_lens: list[int] = []
        self.member_key_to_rows: dict[str, list[int]] = {}
        self.norm_title_to_rows: dict[str, list[int]] = {}
        self.bigram_to_rows: dict[str, list[int]] = {}
        self._vec_by_dim: dict[int, tuple[list[int], Any]] = {}

        raw_vecs_by_dim: dict[int, tuple[list[int], list[list[float]]]] = {}
        for idx, row in enumerate(self.rows):
            centroid = _vector_of(getattr(row, "centroid_embedding", None))
            self.row_centroids.append(centroid)
            if centroid is not None:
                dim = len(centroid)
                bucket = raw_vecs_by_dim.setdefault(dim, ([], []))
                bucket[0].append(idx)
                bucket[1].append(centroid)

            for key in _row_keys(row):
                self.member_key_to_rows.setdefault(key, []).append(idx)

            norm_title = normalize_title(getattr(row, "first_member_title", "") or "")
            self.row_norm_titles.append(norm_title)
            if norm_title:
                self.norm_title_to_rows.setdefault(norm_title, []).append(idx)
                bgs = {norm_title[k:k + 2] for k in range(len(norm_title) - 1)} if len(norm_title) >= 2 else set()
                self.row_bigram_lens.append(len(bgs))
                for bg in bgs:
                    self.bigram_to_rows.setdefault(bg, []).append(idx)
            else:
                self.row_bigram_lens.append(0)

        if raw_vecs_by_dim:
            try:
                import numpy as np  # noqa: PLC0415

                for dim, (idxs, vecs) in raw_vecs_by_dim.items():
                    mat = np.asarray(vecs, dtype=float)
                    norms = np.linalg.norm(mat, axis=1)
                    norms[norms == 0] = 1e-12
                    mat = mat / norms[:, None]
                    self._vec_by_dim[dim] = (idxs, mat)
            except Exception:  # noqa: BLE001 — 无 numpy 时回退逐条余弦
                self._vec_by_dim = {}

    def match(self, candidate: Mapping[str, Any]) -> list[tuple[Any, float]]:
        if not self.rows:
            return []
        _rep, centroid, member_ids, norm_title = _row_std(candidate)
        scores_by_idx: dict[int, float] = {}

        # 1. 向量余弦匹配（批量矩阵乘）
        if centroid is not None:
            dim = len(centroid)
            vec_entry = self._vec_by_dim.get(dim)
            if vec_entry is not None:
                idxs, mat = vec_entry
                import numpy as np  # noqa: PLC0415

                q = np.asarray(centroid, dtype=float)
                q_norm = float(np.linalg.norm(q))
                if q_norm > 0:
                    sims = mat @ (q / q_norm)
                    hits = np.where(sims >= REGISTRY_COSINE_THRESHOLD)[0]
                    for pos in hits.tolist():
                        row_idx = idxs[pos]
                        cos = float(sims[pos])
                        if cos > scores_by_idx.get(row_idx, -1.0):
                            scores_by_idx[row_idx] = cos
            else:
                for row_idx, row_centroid in enumerate(self.row_centroids):
                    if row_centroid is not None and len(row_centroid) == dim:
                        cos = _cosine(centroid, row_centroid)
                        if cos >= REGISTRY_COSINE_THRESHOLD and cos > scores_by_idx.get(row_idx, -1.0):
                            scores_by_idx[row_idx] = cos

        # 2. 成员 raw_key 交集匹配
        if member_ids:
            for key in member_ids:
                for row_idx in self.member_key_to_rows.get(key, ()):
                    scores_by_idx[row_idx] = 1.0

        # 3. 缺向量时的精确标题 / bigram Jaccard 匹配
        if norm_title:
            for row_idx in self.norm_title_to_rows.get(norm_title, ()):
                if row_idx not in scores_by_idx and (centroid is None or self.row_centroids[row_idx] is None):
                    scores_by_idx[row_idx] = 1.0
            if len(norm_title) >= 2:
                cand_bgs = {norm_title[k:k + 2] for k in range(len(norm_title) - 1)}
                cand_len = len(cand_bgs)
                overlaps: dict[int, int] = {}
                for bg in cand_bgs:
                    for row_idx in self.bigram_to_rows.get(bg, ()):
                        if row_idx in scores_by_idx:
                            continue
                        if centroid is not None and self.row_centroids[row_idx] is not None:
                            continue
                        overlaps[row_idx] = overlaps.get(row_idx, 0) + 1
                for row_idx, inter in overlaps.items():
                    row_len = self.row_bigram_lens[row_idx]
                    if row_len <= 0:
                        continue
                    sim = inter / (cand_len + row_len - inter)
                    if sim >= REGISTRY_TITLE_SIMILARITY_THRESHOLD:
                        scores_by_idx[row_idx] = max(scores_by_idx.get(row_idx, 0.0), sim)

        matches = [(self.rows[idx], score) for idx, score in scores_by_idx.items()]
        matches.sort(
            key=lambda pair: (
                str(getattr(pair[0], "first_seen_date", "") or "9999-99-99"),
                -pair[1],
                str(getattr(pair[0], "cluster_id", "") or ""),
            )
        )
        return matches


def _match_registry(candidate: Mapping[str, Any], rows: Sequence[Any]) -> list[tuple[Any, float]]:
    return _RegistryIndex(rows).match(candidate)


def merge_with_registry(
    candidate_clusters: Sequence[Mapping[str, Any]],
    *,
    as_of: Any,
    session: Any = None,
    db: Any = None,
) -> list[dict]:
    """将候选簇归并到近 30 天注册表，继承稳定 cluster_id 并更新统计。"""
    clusters = [dict(cluster) for cluster in (candidate_clusters or []) if isinstance(cluster, Mapping)]
    if not clusters:
        return []
    as_of_str = _as_date_str(as_of) or date.today().isoformat()
    cutoff_str = (date.fromisoformat(as_of_str) - timedelta(days=REGISTRY_LOOKBACK_DAYS)).isoformat()

    own_session = session is None
    resolved = None
    reserved_ids: set[str] = set()
    try:
        from src.storage import Node4ClusterRegistryRecord

        resolved, own_session = _resolve_session(session, db)
        active_rows = (
            resolved.query(Node4ClusterRegistryRecord)
            .filter(Node4ClusterRegistryRecord.last_seen_date >= cutoff_str)
            .all()
        )
        all_ids = [
            str(row[0])
            for row in resolved.query(Node4ClusterRegistryRecord.cluster_id).all()
        ]
        reserved_ids = set(all_ids)
        registry_index = _RegistryIndex(active_rows)

        for cluster in clusters:
            rep, centroid, member_ids, _norm_title = _row_std(cluster)
            matches = registry_index.match(cluster)

            if matches:
                row, _score = matches[0]
                cluster_id = str(getattr(row, "cluster_id", "") or "")
                old_keys = _row_keys(row)
                new_keys = sorted(set(old_keys) | member_ids)
                old_sources = _row_sources(row)
                new_sources = sorted(
                    set(old_sources)
                    | set(_parse_str_list(cluster.get("sources_seen")))
                )
                old_centroid = _vector_of(getattr(row, "centroid_embedding", None))
                old_weight = max(len(old_keys), int(getattr(row, "mention_count_30d", 0) or 0), 1)
                new_weight = max(len(member_ids), 1)
                if centroid is not None and old_centroid is not None and len(centroid) == len(old_centroid):
                    total_weight = float(old_weight + new_weight)
                    merged_centroid = [
                        (old_centroid[i] * old_weight + centroid[i] * new_weight) / total_weight
                        for i in range(len(centroid))
                    ]
                elif centroid is not None:
                    merged_centroid = centroid
                else:
                    merged_centroid = old_centroid

                if not getattr(row, "first_seen_date", None):
                    first_seen, _last_seen = _dates_of_members(cluster.get("members") or [])
                    row.first_seen_date = first_seen or as_of_str
                if not getattr(row, "first_member_title", None):
                    row.first_member_title = str(rep.get("title") or "")
                row.last_seen_date = max(str(row.last_seen_date or ""), as_of_str)
                row.member_ids = json.dumps(new_keys, ensure_ascii=False)
                row.sources_seen = json.dumps(new_sources, ensure_ascii=False)
                old_key_set = set(old_keys)
                added_keys = len(member_ids - old_key_set)
                row.mention_count_30d = (
                    int(getattr(row, "mention_count_30d", 0) or 0) + added_keys
                )
                row.centroid_embedding = (
                    json.dumps([float(x) for x in merged_centroid])
                    if merged_centroid is not None
                    else None
                )
                resolved.add(row)

                cluster["cluster_id"] = cluster_id
                cluster["registry_matched"] = True
                cluster["centroid"] = merged_centroid
                cluster["first_seen_date"] = str(row.first_seen_date or cluster.get("first_seen_date") or "")
                cluster["last_seen_date"] = str(row.last_seen_date or as_of_str)
                cluster["sources_seen"] = new_sources
                cluster["unique_sources"] = len(new_sources)
                cluster["member_ids"] = new_keys
                cluster["mention_count_30d"] = int(row.mention_count_30d or 0)
            else:
                cluster_id = _make_generated_cluster_id(
                    cluster.get("members") or [rep],
                    reserved_ids,
                )
                earliest = _earliest_member(cluster.get("members") or [rep])
                first_seen, _last_seen = _dates_of_members(cluster.get("members") or [])
                member_list = sorted(member_ids)
                source_list = sorted(
                    set(_parse_str_list(cluster.get("sources_seen")))
                    | set(_sources_of_members(cluster.get("members") or []))
                )
                record = Node4ClusterRegistryRecord(
                    cluster_id=cluster_id,
                    first_seen_date=first_seen or as_of_str,
                    last_seen_date=as_of_str,
                    first_member_title=str(earliest.get("title") or rep.get("title") or ""),
                    centroid_embedding=(
                        json.dumps([float(x) for x in centroid])
                        if centroid is not None
                        else None
                    ),
                    member_ids=json.dumps(member_list, ensure_ascii=False),
                    sources_seen=json.dumps(source_list, ensure_ascii=False),
                    mention_count_30d=len(member_list),
                )
                resolved.add(record)

                cluster["cluster_id"] = cluster_id
                cluster["registry_matched"] = False
                cluster["first_seen_date"] = record.first_seen_date
                cluster["last_seen_date"] = as_of_str
                cluster["sources_seen"] = source_list
                cluster["unique_sources"] = len(source_list)
                cluster["member_ids"] = member_list
                cluster["mention_count_30d"] = len(member_list)

        resolved.flush()
        if own_session:
            resolved.commit()
        return clusters
    except Exception as exc:  # noqa: BLE001 —— 注册表不可用时 fail-open 生成簇 ID
        logger.warning("[Node 4 v3] 簇注册表归并失败（fail-open 生成临时 ID）: %s", exc)
        if resolved is not None and own_session:
            try:
                resolved.rollback()
            except Exception:  # noqa: BLE001
                pass
        fallback_reserved: set[str] = set()
        for cluster in clusters:
            current = str(cluster.get("cluster_id") or "")
            if not current or current in fallback_reserved:
                members = cluster.get("members") or []
                if members:
                    generated = _make_generated_cluster_id(members, fallback_reserved)
                else:
                    digest = hashlib.sha1(
                        str(cluster.get("first_seen_date") or as_of_str).encode("utf-8")
                    ).hexdigest()[:12]
                    generated = f"cls:{digest}"
                    suffix = 2
                    while generated in fallback_reserved:
                        generated = f"cls:{digest}-{suffix}"
                        suffix += 1
                    fallback_reserved.add(generated)
                cluster["cluster_id"] = generated
            else:
                fallback_reserved.add(current)
            cluster.setdefault("registry_matched", False)
        return clusters
    finally:
        if resolved is not None and own_session:
            try:
                resolved.close()
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------- #
# 回写 node4_raw_news.cluster_id
# --------------------------------------------------------------------------- #
def write_cluster_ids(clusters: Sequence[Mapping[str, Any]]) -> int:
    """展平 raw_key→cluster_id 并单事务批量回写；fail-open 返回 0。"""
    mapping: dict[str, str] = {}
    try:
        for cluster in clusters or []:
            if not isinstance(cluster, Mapping):
                continue
            cluster_id = str(cluster.get("cluster_id") or "").strip()
            if not cluster_id:
                continue
            for member in cluster.get("members") or []:
                raw_key = str(_get(member, "raw_key", "") or "").strip()
                if raw_key:
                    mapping[raw_key] = cluster_id
        if not mapping:
            return 0
        return int(update_raw_news_cluster_ids(mapping) or 0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node 4 v3] 回写 cluster_id 失败（fail-open）: %s", exc)
        return 0


# --------------------------------------------------------------------------- #
# BurstScore
# --------------------------------------------------------------------------- #
def _member_window_counts(
    members: Sequence[Mapping[str, Any]],
    start_6h: datetime,
    start_7d: datetime,
    end_dt: datetime,
) -> tuple[int, int]:
    mentions_6h = 0
    mentions_7d = 0
    for member in members:
        dt = _parse_utc_naive(_get(member, "published_at", None))
        if dt is None:
            continue
        if start_7d <= dt <= end_dt:
            mentions_7d += 1
            if start_6h <= dt <= end_dt:
                mentions_6h += 1
    return mentions_6h, mentions_7d


BURST_NULL_FALLBACK_RATIO = 0.20


def compute_burst_scores(
    clusters: Sequence[Mapping[str, Any]],
    *,
    window_end_utc: Any,
    session: Any = None,
    db: Any = None,
    null_fallback_ratio: float = BURST_NULL_FALLBACK_RATIO,
) -> dict[str, Any]:
    """计算 mentions_6h/7d、NoisePenalty 与 BurstScore（DB 失败/空时回退成员时间）。"""
    cluster_list = [c for c in (clusters or []) if isinstance(c, dict)]
    end_dt = _parse_utc_naive(window_end_utc)
    if end_dt is None:
        end_dt = datetime.utcnow()
    start_6h = end_dt - timedelta(hours=6)
    start_7d = end_dt - timedelta(days=7)
    end_str = end_dt.strftime("%Y-%m-%d %H:%M:%S")
    start_6h_str = start_6h.strftime("%Y-%m-%d %H:%M:%S")
    start_7d_str = start_7d.strftime("%Y-%m-%d %H:%M:%S")

    stats: dict[str, Any] = {
        "total_clusters": len(cluster_list),
        "db_available": False,
        "total_rows_7d": 0,
        "null_cluster_rows_7d": 0,
        "null_ratio_7d": 0.0,
        "null_fallback": False,
        "member_fallback_clusters": 0,
        "mentions_6h_total": 0,
        "mentions_7d_total": 0,
    }
    counts_by_cluster: dict[str, dict[str, int]] = {}
    total_rows_7d = 0
    null_rows_7d = 0
    own_session = session is None
    resolved = None
    try:
        from src.storage import Node4RawNewsRecord

        resolved, own_session = _resolve_session(session, db)
        rows = (
            resolved.query(
                Node4RawNewsRecord.cluster_id,
                Node4RawNewsRecord.published_at,
            )
            .filter(
                Node4RawNewsRecord.published_at >= start_7d_str,
                Node4RawNewsRecord.published_at <= end_str,
            )
            .all()
        )
        stats["db_available"] = True
        total_rows_7d = len(rows)
        for row in rows:
            cluster_id = str(row[0] or "").strip()
            published_at = str(row[1] or "")
            if not cluster_id:
                null_rows_7d += 1
                continue
            bucket = counts_by_cluster.setdefault(cluster_id, {"6h": 0, "7d": 0})
            bucket["7d"] += 1
            if published_at >= start_6h_str:
                bucket["6h"] += 1
    except Exception as exc:  # noqa: BLE001 —— 计数旁路 fail-open
        logger.warning("[Node 4 v3] BurstScore 查询 node4_raw_news 失败（回退成员时间）: %s", exc)
        stats["db_error"] = str(exc)
    finally:
        if resolved is not None and own_session:
            try:
                resolved.close()
            except Exception:  # noqa: BLE001
                pass

    null_ratio_7d = (null_rows_7d / total_rows_7d) if total_rows_7d > 0 else 0.0
    threshold = max(0.0, float(null_fallback_ratio))
    null_fallback = total_rows_7d > 0 and null_ratio_7d >= threshold
    stats["total_rows_7d"] = total_rows_7d
    stats["null_cluster_rows_7d"] = null_rows_7d
    stats["null_ratio_7d"] = round(null_ratio_7d, 4)
    stats["null_fallback"] = null_fallback

    for cluster in cluster_list:
        cluster_id = str(cluster.get("cluster_id") or "").strip()
        if cluster_id and cluster_id in counts_by_cluster:
            mentions_6h = int(counts_by_cluster[cluster_id]["6h"])
            mentions_7d = int(counts_by_cluster[cluster_id]["7d"])
        else:
            mentions_6h, mentions_7d = _member_window_counts(
                cluster.get("members") or [],
                start_6h,
                start_7d,
                end_dt,
            )
            stats["member_fallback_clusters"] += 1

        rep = cluster.get("representative") or {}
        sources = _parse_str_list(cluster.get("sources_seen"))
        unique_sources = len(set(sources))
        _, noise_penalty = classify_noise_penalty(
            str(_get(rep, "title", "") or ""),
            is_digest=bool(_get(rep, "is_digest", False)),
            source=str(_get(rep, "source", "") or ""),
            snippet=str(_get(rep, "snippet", "") or ""),
        )
        if mentions_6h <= 0 and mentions_7d <= 0:
            burst_ratio = 0.0
        elif null_fallback:
            burst_ratio = 1.0
        else:
            baseline_6h = max(mentions_7d / BURST_BASELINE_BUCKETS, 1.0)
            burst_ratio = min(mentions_6h / baseline_6h, BURST_RATIO_CAP)
        burst_score = (
            math.log(1.0 + unique_sources) * burst_ratio * float(noise_penalty)
        )

        cluster["mentions_6h"] = mentions_6h
        cluster["mentions_7d"] = mentions_7d
        cluster["unique_sources"] = unique_sources
        cluster["sources_seen"] = sources
        cluster["noise_penalty"] = float(noise_penalty)
        cluster["burst_ratio"] = float(burst_ratio)
        cluster["burst_score"] = float(burst_score)
        stats["mentions_6h_total"] += mentions_6h
        stats["mentions_7d_total"] += mentions_7d

    return stats


# --------------------------------------------------------------------------- #
# 原型召回
# --------------------------------------------------------------------------- #
def _iter_prototype_cards(prototypes: Any) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    if prototypes is None:
        return cards
    if isinstance(prototypes, Mapping):
        boards = prototypes.get("boards")
        items = boards.items() if isinstance(boards, Mapping) else prototypes.items()
        for key, card in items:
            if not isinstance(card, Mapping):
                continue
            item = dict(card)
            if not item.get("code"):
                item["code"] = str(key)
            cards.append(item)
        return cards
    if isinstance(prototypes, Iterable):
        for card in prototypes:
            if isinstance(card, Mapping):
                cards.append(dict(card))
    return cards


def _cluster_vector(
    cluster: Mapping[str, Any],
    cluster_vectors_by_raw_key: Optional[Mapping[str, Sequence[float]]],
) -> Optional[list[float]]:
    if not cluster_vectors_by_raw_key:
        return None
    cid = str(cluster.get("cluster_id") or "")
    if cid and cid in cluster_vectors_by_raw_key:
        return _vector_of(cluster_vectors_by_raw_key.get(cid))
    vecs = []
    for member in cluster.get("members") or []:
        raw_key = str(_get(member, "raw_key", "") or "")
        vector = cluster_vectors_by_raw_key.get(raw_key)
        if vector is not None:
            vecs.append(vector)
    if not vecs:
        rep = cluster.get("representative") or {}
        raw_key = str(_get(rep, "raw_key", "") or "")
        if raw_key in cluster_vectors_by_raw_key:
            vecs.append(cluster_vectors_by_raw_key.get(raw_key))
    return _mean_vectors(vecs) if vecs else None


def prototype_recall_for_clusters(
    clusters: Sequence[Mapping[str, Any]],
    prototypes: Any,
    *,
    top_k: int = 12,
    cos_threshold: float = 0.35,
    prototype_vectors_by_code: Optional[Mapping[str, Sequence[float]]] = None,
    cluster_vectors_by_raw_key: Optional[Mapping[str, Sequence[float]]] = None,
) -> None:
    """为每个簇写入 prototype_candidates：向量可用走 cosine，否则词法降级。"""
    cards = _iter_prototype_cards(prototypes)
    vector_map = prototype_vectors_by_code or {}

    def _candidate_dict(card: Mapping[str, Any], score: float, method: str) -> dict[str, Any]:
        return {
            "code": str(card.get("code") or ""),
            "name": str(card.get("name") or ""),
            "score": float(score),
            "method": method,
        }

    for cluster in clusters or []:
        if not isinstance(cluster, dict):
            continue
        try:
            cluster_vec = _cluster_vector(cluster, cluster_vectors_by_raw_key)
            embedding_scored: list[tuple[float, dict[str, Any]]] = []
            lexical_scored: list[tuple[float, dict[str, Any]]] = []
            card_vectors: dict[str, list[float]] = {}
            if cluster_vec is not None and vector_map:
                for card in cards:
                    code = str(card.get("code") or "")
                    vec = _vector_of(vector_map.get(code))
                    if vec is None or len(vec) != len(cluster_vec):
                        continue
                    card_vectors[code] = vec
                    score = _cosine(cluster_vec, vec)
                    if score >= cos_threshold:
                        embedding_scored.append(
                            (score, _candidate_dict(card, score, "embedding"))
                        )
            if card_vectors:
                # 部分原型向量缺失时不再整批退化词法：有向量的卡走 cosine，
                # 缺向量/维度不匹配的卡仅对这些缺失卡补词法召回后合并。
                missing_cards = [
                    card
                    for card in cards
                    if str(card.get("code") or "") not in card_vectors
                ]
            else:
                missing_cards = list(cards)
            if missing_cards:
                rep = cluster.get("representative") or {}
                rep = rep if isinstance(rep, Mapping) else {}
                parts: list[str] = []
                rep_title = str(_get(rep, "title", "") or "").strip()
                if rep_title:
                    parts.append(rep_title)
                for member in cluster.get("members") or []:
                    title = str(_get(member, "title", "") or "").strip()
                    if title and title not in parts:
                        parts.append(title)
                snippet = str(_get(rep, "snippet", "") or "").strip()
                if snippet and snippet not in parts:
                    parts.append(snippet)
                text = "\n".join(parts)
                for card in missing_cards:
                    score = lexical_recall_score(text, card)
                    if score >= MIN_RECALL_SCORE:
                        lexical_scored.append(
                            (
                                float(score),
                                _candidate_dict(card, float(score), "lexical"),
                            )
                        )
            embedding_scored.sort(
                key=lambda pair: (-pair[0], pair[1]["code"], pair[1]["name"])
            )
            lexical_scored.sort(
                key=lambda pair: (-pair[0], pair[1]["code"], pair[1]["name"])
            )
            # 部分向量覆盖时先保留可信的 cosine 候选，再以缺失卡词法候选补齐；
            # 不同量纲的 score 不直接混排，避免词法高分挤掉语义命中。
            ordered_candidates: list[dict[str, Any]] = []
            seen_codes: set[str] = set()
            for _score, item in embedding_scored + lexical_scored:
                code = str(item.get("code") or "")
                if code in seen_codes:
                    continue
                seen_codes.add(code)
                ordered_candidates.append(item)
            cluster["prototype_candidates"] = ordered_candidates[: max(0, int(top_k))]
        except Exception as exc:  # noqa: BLE001 —— 原型召回旁路 fail-open
            logger.warning("[Node 4 v3] 原型召回失败（fail-open）: %s", exc)
            cluster["prototype_candidates"] = []


# --------------------------------------------------------------------------- #
# 受控粗排与精读池
# --------------------------------------------------------------------------- #
def _cluster_match_text(cluster: Mapping[str, Any]) -> str:
    rep = cluster.get("representative") or {}
    rep = rep if isinstance(rep, Mapping) else {}
    parts: list[str] = []
    rep_title = str(_get(rep, "title", "") or "").strip()
    if rep_title:
        parts.append(rep_title)
    for member in cluster.get("members") or []:
        title = str(_get(member, "title", "") or "").strip()
        if title and title not in parts:
            parts.append(title)
    snippet = str(_get(rep, "snippet", "") or "").strip()
    if snippet:
        parts.append(snippet)
    return "\n".join(parts)


def _active_event_list(active_events: Any) -> list[Any]:
    if active_events is None:
        return []
    events = _get(active_events, "events", None)
    if isinstance(events, (list, tuple)):
        return list(events)
    if isinstance(active_events, Mapping):
        return []
    if isinstance(active_events, Iterable) and not isinstance(active_events, (str, bytes)):
        return list(active_events)
    return []


def _matches_active_event(cluster: Mapping[str, Any], active_events: list[Any]) -> bool:
    if not active_events:
        return False
    rep = cluster.get("representative") or {}
    rep = rep if isinstance(rep, Mapping) else {}
    cluster_titles_norm: list[str] = []
    rep_title = normalize_title(_get(rep, "title", ""))
    if rep_title:
        cluster_titles_norm.append(rep_title)
    for member in cluster.get("members") or []:
        norm = normalize_title(_get(member, "title", ""))
        if norm and norm not in cluster_titles_norm:
            cluster_titles_norm.append(norm)
    if not cluster_titles_norm:
        return False
    for event in active_events:
        for field in ("title", "source_news"):
            raw = str(_get(event, field, "") or "").strip()
            if not raw:
                continue
            norm = normalize_title(raw)
            if not norm:
                continue
            for cluster_norm in cluster_titles_norm:
                if cluster_norm == norm or title_similarity(cluster_norm, norm) >= 0.55:
                    return True
    return False


def _is_holding_p1(cluster: Mapping[str, Any], positions: Sequence[Any]) -> bool:
    if not positions:
        return False
    text = _cluster_match_text(cluster).lower()
    candidate_codes = {
        str(card.get("code") or "")
        for card in (cluster.get("prototype_candidates") or [])
        if isinstance(card, Mapping)
    }
    for position in positions:
        name = str(_get(position, "name", "") or "").strip()
        if name and name.lower() in text:
            return True
        symbol = str(_get(position, "symbol", "") or "").strip()
        if symbol and symbol.lower() in text:
            return True
        primary_code = str(_get(position, "primary_board_code", "") or "").strip()
        if primary_code and primary_code in candidate_codes:
            return True
    return False


def _admission_tier(
    cluster: Mapping[str, Any],
    positions: Sequence[Any],
    active_events: list[Any],
) -> str:
    if _is_holding_p1(cluster, positions):
        return "P1"
    if _matches_active_event(cluster, active_events):
        return "P1"

    rep = cluster.get("representative") or {}
    rep = rep if isinstance(rep, Mapping) else {}
    members = [m for m in (cluster.get("members") or []) if isinstance(m, Mapping)]
    all_members = members or [rep]

    # P2：global_tech / CLS-A / 顶层政策关键词
    for member in all_members:
        source = str(_get(member, "source", "") or "").strip()
        source_type = infer_source_type(source, _get(member, "source_type", None))
        if source_type == "global_tech":
            return "P2"
        level = str(_get(member, "level", "") or "").strip().upper()
        if level == "A" and source_type == "cls":
            return "P2"
    text = _cluster_match_text(cluster)
    rep_title = str(_get(rep, "title", "") or "")
    rep_snippet = str(_get(rep, "snippet", "") or "")
    if (
        any(keyword in text for keyword in _TOP_POLICY_KEYWORDS)
        and classify_event_bucket(rep_title, rep_snippet) != "negative_risk"
    ):
        return "P2"

    # P3：供给冲击桶 / 灾害供给词
    if classify_event_bucket(rep_title, rep_snippet) == "supply_shock":
        return "P3"
    if classify_event_bucket(text) == "supply_shock":
        return "P3"
    if any(word in text for word in _DISASTER_SUPPLY_WORDS):
        return "P3"
    return "P4"


def _prefilter_norm(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"\s+", "", text)


def _as_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, Iterable):
        return [str(item) for item in value if item is not None]
    return []


def _prototype_prefilter_scores(
    clusters: Sequence[Mapping[str, Any]],
    prototypes: Any,
) -> dict[str, dict[str, Any]]:
    """轻量确定性原型词法预筛：输出每簇最强候选板/主题族，仅用于选池。"""
    cards = _iter_prototype_cards(prototypes)
    if not cards:
        return {}
    term_index: dict[str, list[tuple[str, float]]] = {}
    families: dict[str, str] = {}
    for card in cards:
        code = str(card.get("code") or "")
        if not code:
            continue
        families[code] = str(card.get("family") or card.get("name") or code)
        terms: dict[str, float] = {}

        def _add_term(raw: Any, weight: float) -> None:
            key = _prefilter_norm(raw)
            if len(key) < 2:
                return
            if weight > terms.get(key, 0.0):
                terms[key] = weight

        _add_term(card.get("name"), PROTOTYPE_PREFILTER_NAME_WEIGHT)
        for alias in _as_str_list(card.get("aliases")):
            _add_term(alias, PROTOTYPE_PREFILTER_ALIAS_WEIGHT)
        _add_term(card.get("cache_name"), PROTOTYPE_PREFILTER_CACHE_NAME_WEIGHT)
        for keyword in _as_str_list(card.get("family_keywords")):
            _add_term(keyword, PROTOTYPE_PREFILTER_FAMILY_WEIGHT)
        for term, weight in terms.items():
            term_index.setdefault(term, []).append((code, weight))

    result: dict[str, dict[str, Any]] = {}
    for cluster in clusters:
        text = _prefilter_norm(_cluster_match_text(cluster))
        if not text:
            continue
        scores: dict[str, float] = {}
        for term, entries in term_index.items():
            if term in text:
                for code, weight in entries:
                    scores[code] = scores.get(code, 0.0) + weight
        if not scores:
            continue
        primary_code, score = sorted(
            scores.items(), key=lambda pair: (-pair[1], pair[0])
        )[0]
        result[str(cluster.get("cluster_id") or "")] = {
            "score": round(float(score), 6),
            "board": primary_code,
            "family": families.get(primary_code) or primary_code,
        }
    return result


def rank_deepread_pool(
    clusters: Sequence[Mapping[str, Any]],
    *,
    holdings_context: Any = None,
    active_events: Any = None,
    max_pool: int = DEFAULT_DEEPREAD_MAX,
    prototypes: Any = None,
    as_of: Any = None,
) -> tuple[list[dict], dict[str, Any]]:
    """按保送等级/Burst/Rep 排序截断精读池（硬上限 max_pool）。

    传入 ``prototypes`` 时启用轻量原型词法预筛 + 分档配额 + 主题族去重：
    P1 仍绝对优先；P2/P3 设上限，P4 补足余量，避免宏观/单一热点占满 48 池。
    未传 ``prototypes`` 时保留原 tier→burst→rep 排序（兼容旧调用/单测）。
    """
    cluster_list = [c for c in (clusters or []) if isinstance(c, dict)]
    positions = list(_get(holdings_context, "positions", []) or []) if holdings_context is not None else []
    events = _active_event_list(active_events)

    coverage = None
    if holdings_context is not None:
        raw_coverage = _get(holdings_context, "primary_board_coverage", None)
        if isinstance(raw_coverage, Mapping):
            coverage = dict(raw_coverage)
    if coverage is None:
        total_positions = len(positions)
        present = sum(
            1
            for pos in positions
            if str(_get(pos, "primary_board_code", "") or "").strip()
        )
        coverage = {
            "positions_total": total_positions,
            "primary_board_present": present,
            "coverage": (present / total_positions) if total_positions else 0.0,
        }

    tier_counts = {"P1": 0, "P2": 0, "P3": 0, "P4": 0}
    for cluster in cluster_list:
        tier = _admission_tier(cluster, positions, events)
        cluster["admission_tier"] = tier
        tier_counts[tier] = tier_counts.get(tier, 0) + 1

    def _sort_key(cluster: Mapping[str, Any]) -> tuple:
        return (
            str(cluster.get("admission_tier") or "P4"),
            -float(cluster.get("burst_score") or 0.0),
            -float(cluster.get("rep_score") or 0.0),
            str(cluster.get("cluster_id") or ""),
        )

    try:
        limit = max(0, int(max_pool))
    except (TypeError, ValueError):
        limit = DEFAULT_DEEPREAD_MAX

    selected: list[dict[str, Any]] = []
    selection_meta: dict[str, Any] = {
        "strategy": "tier_burst_rep",
        "tier_quotas": {},
        "family_cap": 0,
        "prefiltered_clusters": 0,
        "selected_tier_counts": {},
    }
    if not prototypes:
        ordered = sorted(cluster_list, key=_sort_key)
        selected = ordered[:limit]
    else:
        prefiltered = _prototype_prefilter_scores(cluster_list, prototypes)
        for cluster in cluster_list:
            info = prefiltered.get(str(cluster.get("cluster_id") or ""))
            if info:
                cluster["prototype_prefilter_score"] = float(info.get("score") or 0.0)
                cluster["prototype_prefilter_board"] = str(info.get("board") or "")
                cluster["prototype_prefilter_family"] = str(info.get("family") or "")
            else:
                cluster["prototype_prefilter_score"] = 0.0
                cluster["prototype_prefilter_board"] = ""
                cluster["prototype_prefilter_family"] = ""

        def _proto_sort_key(cluster: Mapping[str, Any]) -> tuple:
            return (
                -float(cluster.get("prototype_prefilter_score") or 0.0),
                -float(cluster.get("burst_score") or 0.0),
                -float(cluster.get("rep_score") or 0.0),
                str(cluster.get("cluster_id") or ""),
            )

        selected_ids: set[str] = set()
        family_counts: dict[str, int] = {}

        def _pick(cluster: dict[str, Any], *, enforce_family: bool) -> bool:
            cid = str(cluster.get("cluster_id") or "")
            if cid in selected_ids or len(selected) >= limit:
                return False
            family = str(cluster.get("prototype_prefilter_family") or "")
            if enforce_family and family:
                if family_counts.get(family, 0) >= PROTOTYPE_PREFILTER_FAMILY_CAP:
                    return False
                family_counts[family] = family_counts.get(family, 0) + 1
            selected.append(cluster)
            selected_ids.add(cid)
            return True

        p1_sorted = sorted(
            [c for c in cluster_list if str(c.get("admission_tier") or "") == "P1"],
            key=lambda c: (
                -float(c.get("burst_score") or 0.0),
                -float(c.get("rep_score") or 0.0),
                str(c.get("cluster_id") or ""),
            ),
        )
        for cluster in p1_sorted:
            if not _pick(cluster, enforce_family=False):
                break
        p2_quota = max(1, int(round(limit * PREFILTER_P2_QUOTA_RATIO))) if limit else 0
        p3_quota = max(1, int(round(limit * PREFILTER_P3_QUOTA_RATIO))) if limit else 0
        quotas = {"P2": p2_quota, "P3": p3_quota, "P4": max(0, limit - len(selected))}
        for tier in ("P2", "P3", "P4"):
            if len(selected) >= limit:
                break
            tier_candidates = sorted(
                [
                    c
                    for c in cluster_list
                    if str(c.get("admission_tier") or "") == tier
                    and str(c.get("cluster_id") or "") not in selected_ids
                ],
                key=_proto_sort_key,
            )
            tier_limit = quotas.get(tier, 0) if tier != "P4" else max(0, limit - len(selected))
            picked = 0
            for cluster in tier_candidates:
                if len(selected) >= limit or picked >= tier_limit:
                    break
                if _pick(cluster, enforce_family=True):
                    picked += 1
        # 配额/主题族 cap 造成池未满时，按 tier→prefilter→burst 顺序补齐。
        if len(selected) < limit:
            tier_order = {"P1": 0, "P2": 1, "P3": 2, "P4": 3}
            rest = sorted(
                [c for c in cluster_list if str(c.get("cluster_id") or "") not in selected_ids],
                key=lambda c: (
                    tier_order.get(str(c.get("admission_tier") or "P4"), 3),
                    *_proto_sort_key(c),
                ),
            )
            for cluster in rest:
                if len(selected) >= limit:
                    break
                _pick(cluster, enforce_family=False)
        selection_meta = {
            "strategy": "prototype_prefilter_quota",
            "tier_quotas": {"P2": p2_quota, "P3": p3_quota},
            "family_cap": PROTOTYPE_PREFILTER_FAMILY_CAP,
            "prefiltered_clusters": len(prefiltered),
            "selected_tier_counts": {
                tier: sum(
                    1
                    for c in selected
                    if str(c.get("admission_tier") or "") == tier
                )
                for tier in ("P1", "P2", "P3", "P4")
            },
        }
    overflow = max(0, len(cluster_list) - len(selected))
    meta = {
        "deepread_overflow": overflow,
        "total_clusters": len(cluster_list),
        "selected_count": len(selected),
        "max_pool": limit,
        "holding_primary_board_coverage": coverage,
        "tier_counts": tier_counts,
        "selection": selection_meta,
    }
    return selected, meta


__all__ = [
    "compute_burst_scores",
    "cluster_items",
    "cluster_text",
    "embed_cluster_items",
    "merge_with_registry",
    "normalize_cluster_items",
    "prototype_recall_for_clusters",
    "rank_deepread_pool",
    "select_representative",
    "write_cluster_ids",
]
