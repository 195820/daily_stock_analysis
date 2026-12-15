# -*- coding: utf-8 -*-
"""Node 4 v2.0：四桶独立配额抽取 + 314 白名单接地 + evidence_ids 闭包校验。

废除全局 Top-12 大锅饭：宏观政策 / 供给冲击 / 业绩突破 / 重大利空四桶各自独立
小批量调用 LLM，互不挤占名额（防截断 + 保供给冲击与利空供给）。

硬约束（全部在代码层执行，不信任 LLM 自由文本）：
- ``board_code`` 必须能接地到 Node 2 定稿 314 词表，编造代码/名称整条丢弃；
- ``evidence_ids`` 必须非空且是本次 prompt 输入 ID 集合的子集，否则整条丢弃；
- ``propagation_path`` 截断到 30 字，禁止长文发散。

侧路径全部 fail-open：单桶 LLM 失败只记录 warning 与统计，不影响其他桶与 GOT。
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from src.got.node4.lexicon import BUCKET_KEYS, classify_event_bucket, detect_direction
from src.got.node4.llm_json import extract_json
from src.got.node4.vocabulary import BoardVocabulary

logger = logging.getLogger(__name__)

LLMCall = Callable[[str, str, int], str]


class BucketLLMError(RuntimeError):
    """桶抽取 LLM 调用失败（可由 pipeline 透传截断/失败原因）。"""

    def __init__(
        self,
        message: str = "",
        truncated: bool = False,
        finish_reason: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.truncated = bool(truncated)
        self.finish_reason = finish_reason


# 每桶展示名 / 说明 / 独立配额（与修正稿 §三 表一致；negative_risk 配额由调用方覆盖/配置）。
BUCKET_META: dict[str, dict[str, Any]] = {
    "macro_policy": {
        "label": "宏观与重磅政策",
        "description": "改变市场风险偏好或顶层产业方向的实质政策（货币/财政/监管/贸易）",
        "quota": 4,
    },
    "supply_shock": {
        "label": "供给冲击 / 涨价 / 极端事件",
        "description": "天气灾害、停产事故、出口管制、原材料涨价、地缘中断等供给端冲击",
        "quota": 6,
    },
    "earnings_breakthrough": {
        "label": "业绩 / 订单 / 技术突破",
        "description": "业绩预增、大额中标、商业化落地、技术突破等基本面边际改善",
        "quota": 4,
    },
    "negative_risk": {
        "label": "重大利空与监管风险",
        "description": "减持、立案、问询、业绩预亏、大额解禁、退市风险等实质性利空",
    },
}

_VALID_DIRECTIONS = ("positive", "negative", "neutral")
_VALID_LIFECYCLE = ("emerging", "fermenting", "peak", "fading", "archived")
_NOVELTY_ALIASES = {"new": "first_seen", "followup": "recurring"}


@dataclass
class BucketExtractionResult:
    """单桶抽取结果：事件 + 可观测统计（原始条数/丢弃原因/截断标记）。"""

    bucket: str
    events: list[dict] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)


def _item_id(item: dict, index: int) -> str:
    """稳定输入 ID：优先复用采集层 ID，否则 ``news:<source>_<序号>``。"""
    for key in ("id", "news_id", "event_id", "url"):
        value = str(item.get(key) or "").strip()
        if value:
            return value
    source = str(item.get("source") or item.get("source_type") or "news").strip() or "news"
    return f"news:{source}_{index}"


def _assign_item_ids(items: list[dict]) -> list[tuple[str, dict]]:
    used: set[str] = set()
    pairs: list[tuple[str, dict]] = []
    for index, item in enumerate(items, 1):
        base = _item_id(item, index)
        item_id = base
        if item_id in used:
            item_id = f"{base}#{index}"
        used.add(item_id)
        pairs.append((item_id, item))
    return pairs


def route_news_to_buckets(items: list[dict], cap: int = 60) -> dict[str, list[dict]]:
    """按事件性质把原始新闻路由到四桶；每桶最多保留 ``cap`` 条（先到先得）。"""
    routed: dict[str, list[dict]] = {key: [] for key in BUCKET_KEYS}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        bucket = classify_event_bucket(
            title,
            str(item.get("snippet") or item.get("summary") or ""),
            str(item.get("event_type") or ""),
        )
        bucket_items = routed.setdefault(bucket, [])
        if len(bucket_items) < cap:
            bucket_items.append(item)
    return routed


def _candidate_lines(pairs: list[tuple[str, dict]]) -> str:
    lines: list[str] = []
    for item_id, item in pairs:
        title = str(item.get("title") or "").strip()
        snippet = str(item.get("snippet") or item.get("summary") or "").strip()
        if len(snippet) > 120:
            snippet = f"{snippet[:120]}…"
        source = str(item.get("source") or item.get("source_type") or "").strip()
        parts = [f"[{item_id}] {title}"]
        if snippet:
            parts.append(f"摘要: {snippet}")
        if source:
            parts.append(f"来源: {source}")
        lines.append(" | ".join(parts))
    return "\n".join(lines)


def _build_prompt(
    bucket: str,
    pairs: list[tuple[str, dict]],
    vocab: BoardVocabulary,
    quota: Optional[int] = None,
) -> str:
    meta = BUCKET_META.get(bucket) or {"label": bucket, "description": "", "quota": quota}
    limit = quota if quota is not None else meta.get("quota")
    board_lines = vocab.prompt_lines() if vocab is not None else []
    whitelist = "\n".join(board_lines) if board_lines else "（词表不可用：禁止输出 board_code）"
    if bucket == "negative_risk":
        quota_instruction = (
            f"最多输出 {limit} 条置信度最高的实质性利空事件；不要凑数。"
            if limit
            else "只输出置信度最高的实质性利空事件；不要凑数。"
        )
        return (
            "你是 A 股消息面事实抽取员。只处理单一事件桶，输出高信噪比的实质利空。\n"
            f"当前桶：{meta['label']}（{bucket}）\n"
            f"桶定义：{meta['description']}\n\n"
            "板块白名单（只能使用下列 board_code / board_name，禁止编造，禁止父级/风格板）：\n"
            f"{whitelist}\n\n"
            "候选新闻（输入 ID | 标题 | 摘要 | 来源）：\n"
            f"{_candidate_lines(pairs)}\n\n"
            "输出要求（紧凑 schema，只输出下列字段）：\n"
            f"1. {quota_instruction}\n"
            "2. 每条事件必须绑定白名单内的 board_code；纯宏观事件可不绑定 board_code。\n"
            "3. evidence_ids 只能取自上方输入 ID，至少 1 个，不得越界或编造。\n"
            "4. direction 固定 negative；confidence 为 0~1 置信度。\n"
            "5. 每条事件必须显式输出 impact_scope：板块级政策/行业普跌/关停限产取 "
            "sector；个股减持/立案/问询/业绩预亏取 company；不确定一律 company。\n"
            "6. 严格输出 JSON（不要 markdown 代码块）：\n"
            '{"events":[{"title":"...","summary":"...","board_code":"880xxx",'
            '"direction":"negative","confidence":0.0,"evidence_ids":["..."],'
            '"stock_code":"","stock_name":"","impact_scope":"company"}]}\n'
            "无合格事件时输出 {\"events\":[]}。"
        )
    quota_instruction = (
        f"最多输出 {limit} 条置信度 >= 0.70 的实质事件；不要凑数。"
        if limit
        else "输出所有命中准入的实质利空，不设条数上限。"
    )
    scope_instruction = ""
    scope_schema = ""
    return (
        "你是 A 股消息面事实抽取员。只处理单一事件桶，输出高信噪比的实质催化。\n"
        f"当前桶：{meta['label']}（{bucket}）\n"
        f"桶定义：{meta['description']}\n\n"
        "板块白名单（只能使用下列 board_code / board_name，禁止编造，禁止父级/风格板）：\n"
        f"{whitelist}\n\n"
        "候选新闻（输入 ID | 标题 | 摘要 | 来源）：\n"
        f"{_candidate_lines(pairs)}\n\n"
        "输出要求：\n"
        f"1. {quota_instruction}\n"
        "2. 每条事件必须绑定白名单内的 board_code；纯宏观事件可不绑定 board_code。\n"
        "3. evidence_ids 只能取自上方输入 ID，至少 1 个，不得越界或编造。\n"
        "4. propagation_path 不超过 30 字；禁止自由长文、禁止绝对数值打分。\n"
        "5. direction 只能是 positive / negative / neutral；novelty 用 first_seen / recurring。\n"
        f"{scope_instruction}"
        f"{'7' if scope_instruction else '6'}. 严格输出 JSON（不要 markdown 代码块）：\n"
        '{"events":[{"title":"...","summary":"...","board_code":"880xxx",'
        '"direction":"positive","confidence":0.0,"novelty":"first_seen",'
        '"lifecycle_state":"emerging","ferment_days":0,"propagation_path":"...",'
        f'"evidence_ids":["..."],"stock_code":"","stock_name":""{scope_schema}}}]}}\n'
        "无合格事件时输出 {\"events\":[]}。"
    )


def _to_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return max(0.0, min(1.0, number))


def _to_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _normalize_novelty(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = _NOVELTY_ALIASES.get(text, text)
    return text if text in ("first_seen", "recurring") else "first_seen"


def _event_id(as_of: Any, title: str, board_code: str) -> str:
    digest = hashlib.sha1(f"{as_of}|{title}|{board_code}".encode("utf-8")).hexdigest()[:12]
    return f"ev:{digest}"


def _stable_text_direction(raw_direction: Any, text: str) -> str:
    direction = str(raw_direction or "").strip().lower()
    if direction in _VALID_DIRECTIONS:
        return direction
    return detect_direction(text)


def _normalize_event(
    raw: Any,
    bucket: str,
    vocab: BoardVocabulary,
    allowed_ids: set[str],
    id_to_item: dict[str, dict],
    stats: dict[str, Any],
    as_of: Any,
) -> Optional[dict]:
    """单桶 LLM 事件 → 受控 dict；任何硬约束失败返回 ``None`` 并计入 stats。"""
    if not isinstance(raw, dict):
        stats["dropped_invalid_shape"] = stats.get("dropped_invalid_shape", 0) + 1
        return None

    title = str(raw.get("title") or "").strip()
    if not title:
        stats["dropped_empty_title"] = stats.get("dropped_empty_title", 0) + 1
        return None

    # ── 314 白名单接地（代码、名称、别名均可，解析后统一回 canonical code）──
    codes: list[str] = []
    invalid_refs = 0

    def _append_ref(ref: Any) -> None:
        nonlocal invalid_refs
        text = str(ref or "").strip()
        if not text:
            return
        entry = vocab.resolve(text) if vocab is not None else None
        if entry is None:
            invalid_refs += 1
            return
        if entry.code not in codes:
            codes.append(entry.code)

    _append_ref(raw.get("board_code"))
    raw_codes = raw.get("board_codes")
    if isinstance(raw_codes, str):
        raw_codes = [raw_codes]
    if isinstance(raw_codes, (list, tuple)):
        for ref in raw_codes:
            _append_ref(ref)
    if not codes:
        _append_ref(raw.get("board_name"))

    if invalid_refs:
        stats["invalid_board_refs"] = stats.get("invalid_board_refs", 0) + invalid_refs
    supplied_refs = bool(
        raw.get("board_code")
        or raw.get("board_codes")
        or raw.get("board_name")
    )
    if supplied_refs and not codes:
        stats["dropped_invalid_board"] = stats.get("dropped_invalid_board", 0) + 1
        return None

    # ── evidence_ids 闭包：非空且必须是本次 prompt 输入 ID 的子集 ──
    raw_evidence = raw.get("evidence_ids")
    if isinstance(raw_evidence, str):
        raw_evidence = [raw_evidence]
    evidence: list[str] = []
    if isinstance(raw_evidence, (list, tuple)):
        for value in raw_evidence:
            text = str(value or "").strip()
            if text and text not in evidence:
                evidence.append(text)
    if not evidence or any(item_id not in allowed_ids for item_id in evidence):
        stats["dropped_evidence"] = stats.get("dropped_evidence", 0) + 1
        return None

    summary = str(raw.get("summary") or "").strip()
    direction = _stable_text_direction(raw.get("direction"), f"{title} {summary}")

    confidence = _to_float(raw.get("confidence"))
    ferment_days = _to_int(raw.get("ferment_days"))
    lifecycle_state = str(raw.get("lifecycle_state") or "").strip().lower()
    if lifecycle_state not in _VALID_LIFECYCLE:
        lifecycle_state = "emerging"

    propagation_path = str(raw.get("propagation_path") or "").strip()
    if len(propagation_path) > 30:
        propagation_path = propagation_path[:30]

    # ── 证据回连：来源 / 链接 / 发布时间 / 相关个股（取全部命中条目的并集）──
    source_type = ""
    source_url = ""
    published_at = ""
    affected_stocks: list[str] = []
    for item_id in evidence:
        item = id_to_item.get(item_id) or {}
        source_type = source_type or str(item.get("source_type") or item.get("source") or "").strip()
        source_url = source_url or str(item.get("url") or "").strip()
        published_at = published_at or str(
            item.get("published_date") or item.get("published_at") or ""
        ).strip()
        raw_stocks = item.get("affected_stocks")
        if isinstance(raw_stocks, str):
            affected_stocks.append(raw_stocks)
        elif isinstance(raw_stocks, (list, tuple)):
            affected_stocks.extend(str(code) for code in raw_stocks if code)
        if item.get("stock_code"):
            affected_stocks.append(str(item["stock_code"]))
    seen_stocks: set[str] = set()
    unique_stocks: list[str] = []
    for stock_code in affected_stocks:
        if stock_code and stock_code not in seen_stocks:
            seen_stocks.add(stock_code)
            unique_stocks.append(stock_code)
    affected_stocks = unique_stocks

    event: dict[str, Any] = {}
    if as_of and len(codes) == 1:
        event["event_id"] = _event_id(as_of, title, codes[0])
    if codes:
        event["board_code"] = codes[0]
        if len(codes) > 1:
            event["board_codes"] = list(codes)
            event["board_name"] = vocab.by_code[codes[0]].name
            event["board_names"] = {code: vocab.by_code[code].name for code in codes}
        else:
            event["board_name"] = vocab.by_code[codes[0]].name
    event.update(
        {
            "event_bucket": bucket,
            "direction": direction,
            "confidence": confidence,
            "novelty": _normalize_novelty(raw.get("novelty")),
            "lifecycle_state": lifecycle_state,
            "ferment_days": ferment_days,
            "propagation_path": propagation_path,
            "evidence_ids": evidence,
            "source_channel": str(raw.get("source_channel") or "llm_extracted"),
        }
    )
    stock_code = str(raw.get("stock_code") or "").strip()
    if stock_code:
        event["stock_code"] = stock_code
    stock_name = str(raw.get("stock_name") or "").strip()
    if stock_name:
        event["stock_name"] = stock_name
    event_type = str(raw.get("event_type") or "").strip()
    if event_type:
        event["event_type"] = event_type
    alert_scope = str(raw.get("alert_scope") or "").strip()
    if alert_scope:
        event["alert_scope"] = alert_scope
    impact_scope = str(raw.get("impact_scope") or "").strip().lower()
    if impact_scope not in ("sector", "company"):
        impact_scope = "company" if bucket == "negative_risk" else ""
    if impact_scope:
        event["impact_scope"] = impact_scope
    event.update(
        {
            "title": title,
            "summary": summary,
            "source_type": source_type or None,
            "source_url": source_url or None,
            "published_at": published_at or None,
            "affected_stocks": affected_stocks,
        }
    )
    return event


def _looks_truncated(text: str) -> bool:
    """粗判 LLM 输出是否被 max_tokens 截断（清洗后末尾不是右花括号）。"""
    if not text:
        return False
    cleaned = re.sub(r"```(?:json)?\s*", "", text).strip().rstrip("`").strip()
    return bool(cleaned) and not cleaned.endswith("}")


def extract_buckets(
    raw_news: list[dict],
    vocab: BoardVocabulary,
    llm_call: LLMCall,
    *,
    cap: int = 60,
    max_tokens: int = 1600,
    negative_max_tokens: Optional[int] = None,
    negative_quota: Optional[int] = None,
    as_of: Any = None,
) -> list[BucketExtractionResult]:
    """四桶独立抽取；任一桶失败只降级该桶，整体永不上抛。

    ``negative_max_tokens`` / ``negative_quota`` 仅覆盖 negative_risk 桶的
    token 预算与输出配额（缺省沿用 ``max_tokens`` / 桶配置）。
    """
    results: list[BucketExtractionResult] = []
    try:
        routed = route_news_to_buckets(raw_news or [], cap=cap)
    except Exception as exc:
        logger.warning("[Node 4 v2] 新闻分桶失败（fail-open 空结果）: %s", exc)
        routed = {key: [] for key in BUCKET_KEYS}

    for bucket in BUCKET_KEYS:
        bucket_items = routed.get(bucket) or []
        stats: dict[str, Any] = {
            "input_items": len(bucket_items),
            "raw_items": 0,
            "output_items": 0,
            "parse_ok": False,
            "truncated": False,
            "dropped_invalid_board": 0,
            "dropped_evidence": 0,
            "invalid_board_refs": 0,
            "dropped_empty_title": 0,
            "dropped_invalid_shape": 0,
            "llm_error": None,
            "finish_reason": None,
            "as_of": str(as_of) if as_of else None,
        }
        if not bucket_items:
            results.append(BucketExtractionResult(bucket=bucket, events=[], stats=stats))
            continue

        pairs = _assign_item_ids(bucket_items)
        allowed_ids = {item_id for item_id, _ in pairs}
        id_to_item = {item_id: item for item_id, item in pairs}
        bucket_quota = (
            negative_quota
            if bucket == "negative_risk" and negative_quota is not None
            else BUCKET_META[bucket].get("quota")
        )
        bucket_max_tokens = (
            negative_max_tokens
            if bucket == "negative_risk" and negative_max_tokens is not None
            else max_tokens
        )
        try:
            prompt = _build_prompt(bucket, pairs, vocab, bucket_quota)
        except Exception as exc:
            logger.warning("[Node 4 v2] 桶 %s prompt 构建失败（fail-open）: %s", bucket, exc)
            stats["llm_error"] = str(exc)
            results.append(BucketExtractionResult(bucket=bucket, events=[], stats=stats))
            continue
        task_id = f"node4.bucket.{bucket}"

        try:
            text = llm_call(prompt, task_id, bucket_max_tokens)
        except BucketLLMError as exc:
            truncated = bool(getattr(exc, "truncated", False))
            stats["llm_error"] = str(exc) or "llm_error"
            stats["truncated"] = truncated
            stats["finish_reason"] = (
                getattr(exc, "finish_reason", None) or ("length" if truncated else None)
            )
            logger.warning("[Node 4 v2] 桶抽取 LLM 失败（%s，fail-open）: %s", bucket, exc)
            results.append(BucketExtractionResult(bucket=bucket, events=[], stats=stats))
            continue
        except Exception as exc:
            logger.warning("[Node 4 v2] 桶抽取 LLM 调用失败（%s，fail-open）: %s", bucket, exc)
            stats["llm_error"] = str(exc)
            results.append(BucketExtractionResult(bucket=bucket, events=[], stats=stats))
            continue

        stats["truncated"] = _looks_truncated(str(text or ""))
        data = extract_json(str(text or ""))
        raw_events = data.get("events") if isinstance(data, dict) else None
        if not isinstance(raw_events, list):
            stats["llm_error"] = "json_parse_failed"
            logger.warning(
                "[Node 4 v2] 桶 %s JSON 解析失败/无 events（输出前120字: %s）",
                bucket, str(text or "")[:120],
            )
            results.append(BucketExtractionResult(bucket=bucket, events=[], stats=stats))
            continue

        stats["parse_ok"] = True
        stats["raw_items"] = len(raw_events)
        events: list[dict] = []
        for raw in raw_events:
            normalized = _normalize_event(
                raw, bucket, vocab, allowed_ids, id_to_item, stats, as_of,
            )
            if normalized is not None:
                events.append(normalized)
        if (
            bucket == "negative_risk"
            and bucket_quota is not None
            and len(events) > bucket_quota
        ):
            stats["quota_trimmed"] = len(events) - int(bucket_quota)
            events = sorted(
                events,
                key=lambda item: float(item.get("confidence") or 0.0),
                reverse=True,
            )[: int(bucket_quota)]
        stats["output_items"] = len(events)
        results.append(BucketExtractionResult(bucket=bucket, events=events, stats=stats))
        logger.info(
            "[Node 4 v2] 桶 %s：输入 %d 条 → 输出 %d 条（截断=%s，无效板=%d，证据丢弃=%d）",
            bucket, len(bucket_items), len(events), stats["truncated"],
            stats["dropped_invalid_board"], stats["dropped_evidence"],
        )

    return results


def _expand_for_boards(event: dict, as_of: Any) -> list[dict]:
    """多板块事件拆为按 board_code 的单板事件（保持 314 主键可分组）。"""
    board_code = str(event.get("board_code") or "").strip()
    board_codes = [str(code) for code in (event.get("board_codes") or []) if str(code).strip()]
    if board_code and board_code not in board_codes:
        board_codes.insert(0, board_code)
    if not board_codes:
        copy = dict(event)
        copy.pop("board_names", None)
        return [copy]

    names = event.get("board_names") or {}
    expanded: list[dict] = []
    for code in dict.fromkeys(board_codes):
        copy = dict(event)
        copy["board_code"] = code
        if names.get(code):
            copy["board_name"] = names[code]
        copy.pop("board_codes", None)
        copy.pop("board_names", None)
        if as_of:
            copy["event_id"] = _event_id(as_of, str(copy.get("title") or ""), code)
        expanded.append(copy)
    return expanded


def _dedupe_key(event: dict) -> tuple:
    event_id = event.get("event_id")
    if event_id:
        return ("id", event_id, event.get("board_code") or "")
    return (
        "sig",
        event.get("board_code") or "",
        event.get("title") or "",
        event.get("direction") or "",
        event.get("event_bucket") or "",
    )


def merge_bucket_events(
    results: list[BucketExtractionResult],
) -> tuple[dict[str, list[dict]], list[dict], list[dict]]:
    """四桶结果 → ``(board_events, macro_events, normalized_events)``。

    - ``board_events``：按 314 ``board_code`` 分组，多板块事件按板拆开；
    - ``macro_events``：宏观桶且无板块归属的事件；
    - ``normalized_events``：按板展平后的全部事件（供账本/观测复用）。
    """
    board_events: dict[str, list[dict]] = {}
    macro_events: list[dict] = []
    normalized: list[dict] = []
    seen_board: set[tuple] = set()
    seen_macro: set[tuple] = set()
    seen_flat: set[tuple] = set()

    for result in results or []:
        as_of = (result.stats or {}).get("as_of")
        for event in result.events or []:
            for expanded in _expand_for_boards(event, as_of):
                flat_key = _dedupe_key(expanded)
                if flat_key not in seen_flat:
                    seen_flat.add(flat_key)
                    normalized.append(expanded)
                board_code = expanded.get("board_code")
                if board_code:
                    key = _dedupe_key(expanded)
                    bucket = board_events.setdefault(board_code, [])
                    if key not in seen_board:
                        seen_board.add(key)
                        bucket.append(expanded)
                elif expanded.get("event_bucket") == "macro_policy":
                    key = _dedupe_key(expanded)
                    if key not in seen_macro:
                        seen_macro.add(key)
                        macro_events.append(expanded)

    return board_events, macro_events, normalized


__all__ = [
    "BUCKET_META",
    "BucketExtractionResult",
    "BucketLLMError",
    "extract_buckets",
    "merge_bucket_events",
    "route_news_to_buckets",
]
