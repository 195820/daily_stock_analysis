# -*- coding: utf-8 -*-
"""Node 4 v2.0：全量标题批扫 + 四桶分流 + 314 白名单接地 + evidence_ids 闭包校验。

对去噪去重后的全量电报标题按 ~150 条/批（带显式输入字符/Token 预算与输出
max_tokens 上限）批送 LLM，一次性完成初筛、314 板块归属（支持跨界多挂）与
四桶分流（macro_policy / supply_shock / earnings_breakthrough / negative_risk）。

硬约束（全部在代码层执行，不信任 LLM 自由文本）：
- ``event_bucket`` 必须落在 ``BUCKET_KEYS`` 内（非法/缺失时按标题规则兜底并记统计）；
- ``board_code/board_codes`` 必须能接地到 Node 2 定稿 314 词表，编造代码/名称整条丢弃；
- ``evidence_ids`` 必须非空且是**本批** prompt 输入 ID 集合的子集，否则整条丢弃；
- 4 个机制枚举（novelty_type / economic_driver / driver_layer / pricing_horizon）
  统一白名单归一，非法/缺失归一为 ``"unknown"``，绝不丢字段；
- ``propagation_path`` 截断到 30 字，禁止长文发散。

侧路径全部 fail-open：单批 LLM 失败/JSON 解析失败/截断只记录 stats 并继续其余批次，
整体永不上抛。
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

#: 4 个机制枚举白名单（非法/缺失统一归一为 ``"unknown"``，字段永不丢失）。
NOVELTY_TYPES: tuple[str, ...] = ("first_seen", "recurring", "escalation", "unknown")
ECONOMIC_DRIVERS: tuple[str, ...] = (
    "demand",
    "supply",
    "cost",
    "policy",
    "technology",
    "risk",
    "unknown",
)
DRIVER_LAYERS: tuple[str, ...] = (
    "fundamental",
    "policy",
    "liquidity",
    "sentiment",
    "unknown",
)
PRICING_HORIZONS: tuple[str, ...] = (
    "intraday",
    "short_term",
    "medium_term",
    "long_term",
    "unknown",
)

#: 全量标题批扫预算（条目数 / 输入字符 / 输入 Token / 输出 max_tokens 上限）。
DEFAULT_BATCH_SIZE = 150
MAX_BATCH_INPUT_CHARS = 16000
MAX_BATCH_INPUT_TOKENS = 8000
DEFAULT_MAX_TOKENS = 4096
MAX_OUTPUT_TOKENS = 8000
MAX_SPLIT_DEPTH = 2
MIN_SPLIT_ITEMS = 20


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


def route_news_to_buckets(
    items: list[dict], cap: Optional[int] = None
) -> dict[str, list[dict]]:
    """按事件性质把原始新闻路由到四桶（兼容旧接口，默认不截断）。

    ``cap`` 为历史兼容参数：缺省 ``None`` 表示不截断全部保留；显式传入正整数时
    仍按每桶上限保留（仅兼容旧调用方，pipeline 已不再用它做 LLM 输入路由）。
    """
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
        if cap is None or len(bucket_items) < int(cap):
            bucket_items.append(item)
    return routed


def _candidate_line(pair: tuple[str, dict]) -> str:
    item_id, item = pair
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
    return " | ".join(parts)


def _candidate_lines(pairs: list[tuple[str, dict]]) -> str:
    return "\n".join(_candidate_line(pair) for pair in pairs)


def _estimate_tokens(text: str) -> int:
    """粗略 Token 估算：约 2 字符 ≈ 1 token（仅用于批大小预算控制）。"""
    return max(1, (len(str(text or "")) + 1) // 2)


def _split_batches(
    pairs: list[tuple[str, dict]],
    batch_size: int,
    char_budget: int,
    token_budget: int,
) -> list[list[tuple[str, dict]]]:
    """按条数 + 输入字符/Token 预算切批；单条超预算时独立成批。"""
    size_limit = max(1, int(batch_size or DEFAULT_BATCH_SIZE))
    char_limit = max(1, int(char_budget or MAX_BATCH_INPUT_CHARS))
    token_limit = max(1, int(token_budget or MAX_BATCH_INPUT_TOKENS))
    batches: list[list[tuple[str, dict]]] = []
    current: list[tuple[str, dict]] = []
    current_chars = 0
    current_tokens = 0
    for pair in pairs:
        line = _candidate_line(pair)
        line_chars = len(line) + 1  # 含换行
        line_tokens = _estimate_tokens(line)
        if current and (
            len(current) >= size_limit
            or current_chars + line_chars > char_limit
            or current_tokens + line_tokens > token_limit
        ):
            batches.append(current)
            current = []
            current_chars = 0
            current_tokens = 0
        current.append(pair)
        current_chars += line_chars
        current_tokens += line_tokens
    if current:
        batches.append(current)
    return batches


def _negative_batch_quota(negative_quota: Optional[int]) -> int:
    """负面桶单批输出硬上限（全局配额仍跨批后置 trim）。"""
    total = 8
    if negative_quota is not None and not isinstance(negative_quota, bool):
        try:
            total = max(1, int(negative_quota))
        except (TypeError, ValueError):
            total = 8
    return max(1, min(4, total))


def _build_batch_prompt(
    pairs: list[tuple[str, dict]],
    vocab: BoardVocabulary,
    negative_quota: Optional[int] = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> str:
    board_lines = vocab.prompt_lines() if vocab is not None else []
    whitelist = "\n".join(board_lines) if board_lines else "（词表不可用：禁止输出 board_code）"
    batch_caps = {
        key: (
            _negative_batch_quota(negative_quota)
            if key == "negative_risk"
            else int(BUCKET_META[key].get("quota") or 0)
        )
        for key in BUCKET_KEYS
    }
    total_cap = sum(batch_caps.values())
    bucket_lines = "\n".join(
        "- {key}（{label}{quota}）：{desc}".format(
            key=key,
            label=BUCKET_META[key]["label"],
            quota=(
                f"，本批硬性上限 {batch_caps[key]} 条"
                if batch_caps[key]
                else ""
            ),
            desc=BUCKET_META[key]["description"],
        )
        for key in BUCKET_KEYS
    )
    negative_instruction = (
        f"negative_risk 全局最多保留 {int(negative_quota)} 条最高置信度的实质性利空；"
        f"本批硬性上限 {batch_caps['negative_risk']} 条；宁缺毋滥。"
        if negative_quota is not None
        else f"negative_risk 只输出实质性利空；本批硬性上限 {batch_caps['negative_risk']} 条；宁缺毋滥。"
    )
    return (
        "你是 A 股消息面事实抽取员。请对下列全量电报标题做一次批处理：\n"
        "先做初筛（只保留可能影响 A 股板块/个股的实质事件；行情复述、综述、无实质信息不输出），"
        "再做 314 板块归属（支持跨界多挂）与四桶分流。\n\n"
        "四桶定义（event_bucket 必须四选一）：\n"
        f"{bucket_lines}\n\n"
        "板块白名单（只能使用下列 board_code / board_name，禁止编造，禁止父级/风格板）：\n"
        f"{whitelist}\n\n"
        "候选新闻（输入 ID | 标题 | 摘要 | 来源）：\n"
        f"{_candidate_lines(pairs)}\n\n"
        "输出要求（紧凑 schema，只输出下列字段）：\n"
        "1. event_bucket 必须是 macro_policy / supply_shock / earnings_breakthrough / negative_risk 之一。\n"
        "2. board_codes 仅可取自上方白名单（可多个）；纯宏观事件可不绑定 board_codes，禁止编造。\n"
        "3. evidence_ids 只能取自本批候选新闻的输入 ID，至少 1 个，不得越界或编造。\n"
        "4. direction 只能是 positive / negative / neutral；confidence 为 0~1。\n"
        "5. novelty 用 first_seen / recurring；lifecycle_state 用 emerging / fermenting / peak / fading / archived；"
        "propagation_path 不超过 30 字；禁止自由长文、禁止绝对数值打分。\n"
        "6. negative_risk 事件必须显式输出 impact_scope：板块级/行业普跌/关停限产取 sector，"
        "个股减持/立案/问询/业绩预亏取 company，不确定一律 company。\n"
        f"7. {negative_instruction}\n"
        "8. 4 个机制枚举（缺失或不适用填 unknown，禁止自造枚举）：\n"
        f"   - novelty_type ∈ {list(NOVELTY_TYPES)}\n"
        f"   - economic_driver ∈ {list(ECONOMIC_DRIVERS)}\n"
        f"   - driver_layer ∈ {list(DRIVER_LAYERS)}\n"
        f"   - pricing_horizon ∈ {list(PRICING_HORIZONS)}\n"
        f"9. 本批 events 总数硬性上限 {total_cap} 条（macro_policy≤{batch_caps['macro_policy']}、"
        f"supply_shock≤{batch_caps['supply_shock']}、earnings_breakthrough≤{batch_caps['earnings_breakthrough']}、"
        f"negative_risk≤{batch_caps['negative_risk']}）；严禁超限输出、解释或备注。\n"
        f"10. 严格输出 JSON（不要 markdown 代码块），输出 token 上限 {int(max_tokens)}：\n"
        '{"events":[{"title":"...","summary":"...","event_bucket":"macro_policy",'
        '"direction":"positive","confidence":0.0,"board_codes":["880xxx"],'
        '"novelty":"first_seen","lifecycle_state":"emerging","ferment_days":0,'
        '"propagation_path":"...","evidence_ids":["..."],"stock_code":"","stock_name":"",'
        '"impact_scope":"company","novelty_type":"first_seen","economic_driver":"demand",'
        '"driver_layer":"fundamental","pricing_horizon":"short_term"}]}\n'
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


def _normalize_enum(value: Any, allowed: tuple[str, ...]) -> str:
    """机制枚举白名单归一；非法/缺失统一归为 ``"unknown"``。"""
    text = str(value or "").strip().lower()
    return text if text in allowed else "unknown"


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
            "novelty_type": _normalize_enum(raw.get("novelty_type"), NOVELTY_TYPES),
            "economic_driver": _normalize_enum(
                raw.get("economic_driver"), ECONOMIC_DRIVERS
            ),
            "driver_layer": _normalize_enum(raw.get("driver_layer"), DRIVER_LAYERS),
            "pricing_horizon": _normalize_enum(
                raw.get("pricing_horizon"), PRICING_HORIZONS
            ),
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
    """粗判 LLM 输出是否被 max_tokens 截断（空/纯空白输出视为截断）。"""
    cleaned = re.sub(r"```(?:json)?\s*", "", str(text or "")).strip().rstrip("`").strip()
    if not cleaned:
        return True
    return not cleaned.endswith("}")


def _new_bucket_stats() -> dict[str, Any]:
    """单桶聚合统计（扫描级公共字段在汇总阶段合并）。"""
    return {
        "raw_items": 0,
        "output_items": 0,
        "dropped_invalid_board": 0,
        "dropped_evidence": 0,
        "invalid_board_refs": 0,
        "invalid_bucket_refs": 0,
        "dropped_empty_title": 0,
        "dropped_invalid_shape": 0,
        "quota_trimmed": 0,
    }


def _resolve_output_budget(max_tokens: Any, negative_max_tokens: Any) -> int:
    """输出 max_tokens 上限：取配置最大值并钳制在 ``MAX_OUTPUT_TOKENS`` 内。"""
    values: list[int] = []
    for raw in (max_tokens, negative_max_tokens):
        if raw is None or isinstance(raw, bool):
            continue
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value > 0:
            values.append(value)
    budget = max(values) if values else DEFAULT_MAX_TOKENS
    return max(256, min(MAX_OUTPUT_TOKENS, budget))


def _resolve_raw_bucket(raw: Any) -> tuple[str, bool]:
    """从 LLM 原始事件解析四桶归属；缺失/非法按标题规则兜底并返回 invalid 标记。"""
    if not isinstance(raw, dict):
        return BUCKET_KEYS[0], False
    raw_event_bucket = str(raw.get("event_bucket") or "").strip().lower()
    raw_signal_bucket = str(raw.get("signal_bucket") or "").strip().lower()
    for candidate in (raw_event_bucket, raw_signal_bucket):
        if candidate in BUCKET_KEYS:
            return candidate, False
    title = str(raw.get("title") or "").strip()
    summary = str(raw.get("summary") or "").strip()
    event_type = str(raw.get("event_type") or "").strip()
    try:
        fallback = classify_event_bucket(title, summary, event_type)
    except Exception:  # noqa: BLE001 — 分桶旁路失败回退首桶
        fallback = BUCKET_KEYS[0]
    if fallback not in BUCKET_KEYS:
        fallback = BUCKET_KEYS[0]
    return fallback, bool(raw_event_bucket or raw_signal_bucket)


def extract_buckets(
    raw_news: list[dict],
    vocab: BoardVocabulary,
    llm_call: LLMCall,
    *,
    cap: Optional[int] = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    negative_max_tokens: Optional[int] = None,
    negative_quota: Optional[int] = None,
    as_of: Any = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> list[BucketExtractionResult]:
    """全量标题批扫抽取；任一批失败只降级该批，整体永不上抛。

    对全量输入统一分配跨批唯一稳定 ID，按 ``batch_size``（缺省 ~150 条/批）与
    显式输入字符/Token 预算自动切批；每批 prompt 只允许引用本批输入 ID，
    并给出分桶硬上限以把输出 token 约束在 max_tokens 内。单批截断时自动二分重试
    （最多 ``MAX_SPLIT_DEPTH`` 层），仍失败才降级该批。
    返回仍为 ``list[BucketExtractionResult]``（每个 ``BUCKET_KEYS`` 一个），
    聚合多批事件与 stats。

    ``cap`` 仅为兼容旧调用方保留（已废除条数截断，传入值不再生效）。
    ``negative_max_tokens`` 与 ``max_tokens`` 共同决定输出 max_tokens 上限；
    ``negative_quota`` 在聚合全部批次后对 ``negative_risk`` 做全局截断。
    """
    _ = cap  # 兼容旧参数；全量批扫已不再按条数截断
    results: list[BucketExtractionResult] = []
    try:
        valid_items: list[dict] = []
        skipped_invalid = 0
        for item in raw_news or []:
            if isinstance(item, dict) and str(item.get("title") or "").strip():
                valid_items.append(item)
            else:
                skipped_invalid += 1
        pairs = _assign_item_ids(valid_items)
        output_budget = _resolve_output_budget(max_tokens, negative_max_tokens)
        batches = _split_batches(
            pairs,
            batch_size,
            MAX_BATCH_INPUT_CHARS,
            MAX_BATCH_INPUT_TOKENS,
        )

        common: dict[str, Any] = {
            "input_items": len(pairs),
            "raw_items": 0,
            "output_items": 0,
            "unmapped_count": len(pairs),
            "unmapped_rate": 1.0 if pairs else 0.0,
            "batches": 0,
            "parse_ok": False,
            "parse_failures": 0,
            "llm_error": None,
            "llm_error_batches": 0,
            "finish_reason": None,
            "truncated": False,
            "truncated_batches": 0,
            "split_retries": 0,
            "skipped_invalid_items": skipped_invalid,
            "as_of": str(as_of) if as_of else None,
        }
        bucket_stats: dict[str, dict[str, Any]] = {
            key: _new_bucket_stats() for key in BUCKET_KEYS
        }
        bucket_events: dict[str, list[dict]] = {key: [] for key in BUCKET_KEYS}
        batch_errors: list[str] = []
        mapped_ids: set[str] = set()

        for item_id, item in pairs:
            if (
                item.get("board_code")
                or item.get("board_codes")
                or item.get("board_name")
                or item.get("board_names")
            ):
                mapped_ids.add(item_id)

        pending: list[tuple[list[tuple[str, dict]], str, int]] = [
            (batch_pairs, f"node4.scan.batch.{batch_index}", 0)
            for batch_index, batch_pairs in enumerate(batches, 1)
        ]
        while pending:
            batch_pairs, task_id, split_depth = pending.pop(0)
            common["batches"] += 1
            allowed_ids = {item_id for item_id, _ in batch_pairs}
            id_to_item = {item_id: item for item_id, item in batch_pairs}
            try:
                prompt = _build_batch_prompt(
                    batch_pairs, vocab, negative_quota, output_budget
                )
            except Exception as exc:  # noqa: BLE001 — 单批 prompt 失败不阻断其余批
                common["parse_failures"] += 1
                common["llm_error_batches"] += 1
                batch_errors.append(str(exc) or "prompt_build_failed")
                logger.warning(
                    "[Node 4 v2] 跨批扫描 prompt 构建失败（task=%s，fail-open）: %s",
                    task_id, exc,
                )
                continue

            try:
                text = llm_call(prompt, task_id, output_budget)
            except BucketLLMError as exc:
                truncated = bool(getattr(exc, "truncated", False))
                finish_reason = getattr(exc, "finish_reason", None) or (
                    "length" if truncated else None
                )
                if (
                    truncated
                    and split_depth < MAX_SPLIT_DEPTH
                    and len(batch_pairs) >= MIN_SPLIT_ITEMS
                ):
                    mid = len(batch_pairs) // 2
                    pending[0:0] = [
                        (batch_pairs[:mid], f"{task_id}.s{split_depth + 1}a", split_depth + 1),
                        (batch_pairs[mid:], f"{task_id}.s{split_depth + 1}b", split_depth + 1),
                    ]
                    common["split_retries"] += 1
                    logger.warning(
                        "[Node 4 v2] 批扫输出截断（task=%s，%d 条），二分重试: %s",
                        task_id, len(batch_pairs), exc,
                    )
                    continue
                common["parse_failures"] += 1
                common["llm_error_batches"] += 1
                batch_errors.append(str(exc) or "llm_error")
                if truncated:
                    common["truncated"] = True
                    common["truncated_batches"] += 1
                if finish_reason:
                    common["finish_reason"] = finish_reason
                logger.warning(
                    "[Node 4 v2] 批扫 LLM 失败（task=%s，fail-open）: %s",
                    task_id, exc,
                )
                continue
            except Exception as exc:  # noqa: BLE001 — 单批 LLM 失败只降级
                common["parse_failures"] += 1
                common["llm_error_batches"] += 1
                batch_errors.append(str(exc) or "llm_error")
                logger.warning(
                    "[Node 4 v2] 批扫 LLM 调用失败（task=%s，fail-open）: %s",
                    task_id, exc,
                )
                continue

            text_str = str(text or "")
            if _looks_truncated(text_str):
                common["truncated"] = True
                common["truncated_batches"] += 1
            try:
                data = extract_json(text_str)
            except Exception as exc:  # noqa: BLE001 — JSON 解析旁路失败按解析失败处理
                logger.warning(
                    "[Node 4 v2] 批扫 JSON 解析异常（task=%s）: %s", task_id, exc
                )
                data = None
            raw_events = data.get("events") if isinstance(data, dict) else None
            if not isinstance(raw_events, list):
                common["parse_failures"] += 1
                batch_errors.append("json_parse_failed")
                logger.warning(
                    "[Node 4 v2] 批扫 JSON 解析失败/无 events（task=%s，输出前120字: %s）",
                    task_id, text_str[:120],
                )
                continue

            for raw in raw_events:
                bucket, invalid_bucket = _resolve_raw_bucket(raw)
                bstats = bucket_stats[bucket]
                if invalid_bucket:
                    bstats["invalid_bucket_refs"] += 1
                bstats["raw_items"] += 1
                normalized = _normalize_event(
                    raw, bucket, vocab, allowed_ids, id_to_item, bstats, as_of,
                )
                if normalized is None:
                    continue
                bucket_events[bucket].append(normalized)
                if normalized.get("board_code") or normalized.get("board_codes"):
                    for item_id in normalized.get("evidence_ids") or []:
                        if item_id in allowed_ids:
                            mapped_ids.add(item_id)

        # negative_risk 配额在聚合全部批次后做全局截断。
        neg_events = bucket_events["negative_risk"]
        if negative_quota is not None and len(neg_events) > max(0, int(negative_quota)):
            limit = max(0, int(negative_quota))
            bucket_stats["negative_risk"]["quota_trimmed"] = len(neg_events) - limit
            bucket_events["negative_risk"] = sorted(
                neg_events,
                key=lambda item: float(item.get("confidence") or 0.0),
                reverse=True,
            )[:limit]

        common["parse_ok"] = bool(common["batches"]) and common["parse_failures"] == 0
        if batch_errors:
            # 去重并保留前若干条错误摘要，保证 stats 可观测
            unique_errors = list(dict.fromkeys(batch_errors))
            common["llm_error"] = "; ".join(unique_errors[:4])
        total = len(pairs)
        mapped_count = sum(1 for item_id, _ in pairs if item_id in mapped_ids)
        unmapped = max(0, total - mapped_count)
        common["unmapped_count"] = unmapped
        common["unmapped_rate"] = (unmapped / total) if total else 0.0

        for bucket in BUCKET_KEYS:
            stats = dict(common)
            stats.update(bucket_stats[bucket])
            events = bucket_events[bucket]
            stats["output_items"] = len(events)
            results.append(
                BucketExtractionResult(bucket=bucket, events=events, stats=stats)
            )
            logger.info(
                "[Node 4 v2] 批扫桶 %s：扫描 %d 条（%d 批）→ 原始 %d 条 → 输出 %d 条"
                "（解析失败 %d 批，截断 %d 批，无效板 %d，证据丢弃 %d）",
                bucket,
                len(pairs),
                int(common["batches"]),
                int(stats.get("raw_items") or 0),
                len(events),
                int(common["parse_failures"]),
                int(common["truncated_batches"]),
                int(stats.get("dropped_invalid_board") or 0),
                int(stats.get("dropped_evidence") or 0),
            )
    except Exception as exc:  # noqa: BLE001 — 整体异常只降级空结果
        logger.warning("[Node 4 v2] 全量批扫失败（fail-open 空结果）: %s", exc)
        results = []
        for bucket in BUCKET_KEYS:
            stats = _new_bucket_stats()
            stats.update(
                {
                    "input_items": 0,
                    "output_items": 0,
                    "unmapped_count": 0,
                    "unmapped_rate": 0.0,
                    "batches": 0,
                    "parse_ok": False,
                    "parse_failures": 0,
                    "llm_error": str(exc),
                    "finish_reason": None,
                    "truncated": False,
                    "as_of": str(as_of) if as_of else None,
                }
            )
            results.append(BucketExtractionResult(bucket=bucket, events=[], stats=stats))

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
    "DEFAULT_BATCH_SIZE",
    "DRIVER_LAYERS",
    "ECONOMIC_DRIVERS",
    "MAX_BATCH_INPUT_CHARS",
    "MAX_BATCH_INPUT_TOKENS",
    "MAX_OUTPUT_TOKENS",
    "NOVELTY_TYPES",
    "PRICING_HORIZONS",
    "extract_buckets",
    "merge_bucket_events",
    "route_news_to_buckets",
]
