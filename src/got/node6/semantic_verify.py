# -*- coding: utf-8 -*-
"""Node 6 小池语义核验（Stage 2；由 `v5_defensive` 消费，纯 prompt/解析/落盘，零决策改动）。

对进入精评的小池（`active_core` ∪ 唤醒板块，Top 25–40）做「双卡（Node 2 技术供给卡 +
Node 3 资金博弈卡）+ 事件时间线 + 拥挤度」的 LLM 逻辑背离核验：专查高位放量派发 /
利好兑现 / 纯玄学题材。本模块只做 prompt 装配、响应解析与标签落盘，零决策改动。

标签四态（冻结）：
- `resonance_confirm`：卡片与事件/资金互相印证，逻辑成立；
- `logic_divergence_downgrade`：高位派发/利好兑现/事件与盘面背离，需降级；
- `mystic_reject`：纯玄学或无产业逻辑题材，剔除本次事件归因（不拉黑成分股）；
- `insufficient_evidence_watch`：证据不足，留待观察。

落盘口径（#5 审计修订）：严格 Fail-Closed。默认全部 `caution`，只有带合法
`evidence_ids` 闭包的 `resonance_confirm` 才能进入 `actionable`；
`insufficient_evidence_watch` 落 `watch`；其余标签与缺判定一律 `caution`。
"""

from __future__ import annotations

import json
from typing import Any, Iterable, Mapping, Optional

#: 核验标签（顺序固定，输出/统计都以此为准）
VERIFY_LABELS: tuple[str, ...] = (
    "resonance_confirm",
    "logic_divergence_downgrade",
    "mystic_reject",
    "insufficient_evidence_watch",
)

#: 需要降级的标签（标注为 caution）
CAUTION_LABELS: frozenset[str] = frozenset(
    {"logic_divergence_downgrade", "mystic_reject"}
)

#: reason 最大字符数
REASON_MAX_CHARS = 40

#: 无合法证据时追加的 reason 前缀
NO_EVIDENCE_PREFIX = "[no_valid_evidence] "

_CLASS_ACTIONABLE = "actionable"
_CLASS_CAUTION = "caution"
_CLASS_WATCH = "watch"

#: 单卡在 prompt 中透传的字段（双卡并列，不互相覆盖）
_CARD_FIELDS: tuple[str, ...] = (
    "tech_supply_card",
    "capital_game_card",
    "event_timeline",
    "crowding",
    "semantic_card",
    "evidence_score",
)


def _as_code(value: Any) -> str:
    return str(value or "").strip()


def _normalize_evidence_ids(value: Any) -> list[str]:
    """evidence_ids 归一化：str / list → list[str]（丢空串、保序去重）。"""
    if isinstance(value, (list, tuple, set)):
        items: Iterable[Any] = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        text = text.replace("，", ",").replace("；", ";").replace(";", ",")
        items = text.split(",")
    else:
        return []
    normalized: list[str] = []
    for item in items:
        evidence_id = str(item or "").strip()
        if evidence_id and evidence_id not in normalized:
            normalized.append(evidence_id)
    return normalized


def _normalize_evidence_index(value: Any) -> dict[str, dict[str, str]]:
    """evidence 索引归一化：str / list / mapping → `{evidence_id: {title, source}}`。

    兼容三种输入：
    - `{"ledger:1": {"title": "...", "source": "pull"}}`；
    - `[{"evidence_id": "ledger:1", "title": "...", "source": "pull"}]`；
    - `["ledger:1", "push:2"]`（无标题/来源）。
    """
    entries: dict[str, dict[str, str]] = {}

    def _add(identifier: Any, meta: Any = None) -> None:
        evidence_id = _as_code(identifier)
        if not evidence_id:
            return
        if isinstance(meta, Mapping):
            title = str(
                meta.get("title")
                or meta.get("event_title")
                or meta.get("name")
                or ""
            ).strip()
            source = str(
                meta.get("source")
                or meta.get("source_type")
                or meta.get("origin")
                or ""
            ).strip()
        else:
            title = str(meta or "").strip()
            source = ""
        entries.setdefault(evidence_id, {"title": title, "source": source})

    if value is None:
        return entries
    if isinstance(value, Mapping):
        for key, meta in value.items():
            _add(key, meta)
        return entries
    if not isinstance(value, str) and hasattr(value, "__iter__"):
        for item in value:
            if isinstance(item, Mapping):
                _add(
                    item.get("evidence_id") or item.get("id") or item.get("eid"),
                    item,
                )
            else:
                _add(item)
        return entries
    _add(value)
    return entries


def _filter_evidence_ids(
    value: Any,
    allowed: set[str],
    *,
    strict: bool,
) -> tuple[list[str], int]:
    """按白名单过滤 evidence_ids；`strict=False` 表示调用方未提供闭包上下文。"""
    normalized = _normalize_evidence_ids(value)
    if not strict:
        return normalized, 0
    valid = [evidence_id for evidence_id in normalized if evidence_id in allowed]
    return valid, len(normalized) - len(valid)


def _loads_json(raw: str) -> tuple[dict, str]:
    """宽松解析 JSON：```json fence + 首尾花括号抢救；失败返回 ({}, 错误码)。"""
    text = str(raw or "").strip()
    if text.startswith("```"):
        # 去掉 ```json / ``` 围栏，保留内部正文
        first_newline = text.find("\n")
        text = text[first_newline + 1 :] if first_newline >= 0 else text[3:]
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return {}, "invalid_json"
        try:
            parsed = json.loads(text[start : end + 1])
        except (TypeError, ValueError):
            return {}, "invalid_json"
    if not isinstance(parsed, dict):
        return {}, "invalid_shape"
    return parsed, ""


def _card_payload(card: Mapping[str, Any]) -> dict:
    code = _as_code(card.get("board_code"))
    payload: dict[str, Any] = {
        "board_code": code,
        "board_name": str(card.get("board_name", "") or ""),
    }
    for field in _CARD_FIELDS:
        if field not in card:
            continue
        value = card.get(field)
        if value is None:
            continue
        if isinstance(value, (str, list, tuple, dict)) and not value:
            continue
        payload[field] = value
    return payload


def _evidence_index_text(index: Mapping[str, Mapping[str, str]]) -> str:
    lines: list[str] = []
    for evidence_id, meta in index.items():
        title = str(meta.get("title") or "（无标题）")
        source = str(meta.get("source") or "（未知来源）")
        lines.append(f"- {evidence_id} | {title} | 来源: {source}")
    return "\n".join(lines)


def build_verify_prompt(
    cards: Iterable[dict],
    events: Iterable[Any],
    capital_summary: Optional[dict],
    migration_summary: Optional[dict] = None,
    allowed_evidence_ids: Optional[Iterable[Any]] = None,
) -> str:
    """装配小池语义核验 prompt。

    只读双卡（Node 2 `tech_supply_card` + Node 3 `capital_game_card`）、事件时间线、
    拥挤度、全局行业迁移摘要与合法证据索引；不要求数值打分，evidence_ids 必须闭包。
    """
    normalized_cards: list[dict] = []
    allowed_codes: list[str] = []
    for card in cards or []:
        if not isinstance(card, dict):
            continue
        code = _as_code(card.get("board_code"))
        if not code or code in allowed_codes:
            continue
        allowed_codes.append(code)
        normalized_cards.append(_card_payload(card))

    evidence_index = _normalize_evidence_index(allowed_evidence_ids)
    cards_text = "\n".join(
        "- " + json.dumps(card, ensure_ascii=False, default=str)
        for card in normalized_cards
    )
    events_text = "\n".join(
        json.dumps(event, ensure_ascii=False, default=str) for event in (events or [])
    )
    capital_text = (
        json.dumps(capital_summary, ensure_ascii=False, default=str)
        if capital_summary is not None
        else "（无）"
    )
    migration_text = (
        json.dumps(migration_summary, ensure_ascii=False, default=str)
        if migration_summary is not None
        else "（无）"
    )
    allowed_text = "、".join(allowed_codes) if allowed_codes else "（无）"
    evidence_text = _evidence_index_text(evidence_index) or "（无）"
    evidence_rule = (
        "evidence_ids 只能从上方「证据索引」原样选取，禁止编造；"
        "resonance_confirm 至少引用 1 个合法 ID，否则判定作废并降为 insufficient_evidence_watch"
        if evidence_index
        else "本期无证据索引，evidence_ids 输出空列表 []"
    )

    return f"""你是一个 A 股小池语义核验引擎。只依据下方的「双卡盘面语义」
（Node 2 技术供给卡 + Node 3 资金博弈卡）、事件时间线、拥挤度、全局行业迁移与资金事实，
判断高位资金派发、利好兑现与逻辑背离。不要重新打分，不要排名。

## 待核验板块（只能使用这些 board_code）
{allowed_text}

## 盘面语义卡（逐板块双卡并列，不互相覆盖）
{cards_text or "（无）"}

## 事件事实与证据索引
{events_text or "（无）"}

### 证据索引（每条 verdict 的 evidence_ids 必须是该列表的子集）
{evidence_text}

## 全局行业迁移摘要（migration_summary）
{migration_text}

## 资金事实
{capital_text}

## 判定标签（只能选一个）
- resonance_confirm：双卡、事件/资金与证据索引互相印证，逻辑成立
- logic_divergence_downgrade：高位放量派发、利好兑现或事件与盘面背离，需要降级
- mystic_reject：纯玄学/无产业逻辑题材（数字谐音、星象占卜等），剔除本次事件归因
- insufficient_evidence_watch：卡片、事件/资金或证据不足，无法判定，留待观察

## 判定规则
- 只能依据上方双卡 + 事件时间线 + 拥挤度 + 迁移/资金事实与证据索引，禁止引入外部知识
- 双卡（tech_supply_card / capital_game_card）必须同时阅读，冲突时优先警惕高位派发
- 不要输出数值分数或排名，只输出标签、短理由与证据 ID
- 不得输出上方未列出的 board_code；每个 board_code 最多输出 1 条判定
- {evidence_rule}
- 证据不足时一律使用 insufficient_evidence_watch
- reason 不超过 {REASON_MAX_CHARS} 个字符

## 输出格式（严格 JSON）
```json
{{"verdicts": [{{"board_code": "...", "label": "...", "evidence_ids": ["..."], "reason": "..."}}]}}
```
只输出 JSON，不要其他内容。"""


def parse_verify_response(
    raw: str,
    allowed_codes: Iterable[str],
    allowed_evidence_ids: Optional[Iterable[Any]] = None,
) -> tuple[list[dict], dict]:
    """解析核验响应。

    - 白名单板块、标签白名单、reason 截断 40 字符、按板块去重（首条）；
    - `evidence_ids` 归一化并按白名单过滤，越界 ID 丢弃并计数；
    - `resonance_confirm` 在存在证据索引却无合法 ID 时降为
      `insufficient_evidence_watch`（reason 前缀 `[no_valid_evidence]`）。

    永不 raise；坏 JSON 返回 `([], counters + error)`。
    """
    allowed = {_as_code(code) for code in (allowed_codes or []) if _as_code(code)}
    has_evidence_index = allowed_evidence_ids is not None
    allowed_evidence = set(_normalize_evidence_index(allowed_evidence_ids))
    counters = {
        "total": 0,
        "kept": 0,
        "code_dropped": 0,
        "label_dropped": 0,
        "duplicate_dropped": 0,
        "reason_truncated": 0,
        "evidence_dropped": 0,
        "resonance_without_evidence": 0,
    }
    parsed, error = _loads_json(raw)
    if error:
        counters["error"] = error
        return [], counters

    raw_verdicts = parsed.get("verdicts")
    if not isinstance(raw_verdicts, list):
        counters["error"] = "invalid_shape"
        return [], counters

    verdicts: list[dict] = []
    seen_codes: set[str] = set()
    for item in raw_verdicts:
        if not isinstance(item, dict):
            continue
        counters["total"] += 1
        code = _as_code(item.get("board_code"))
        if not code or code not in allowed:
            counters["code_dropped"] += 1
            continue
        if code in seen_codes:
            counters["duplicate_dropped"] += 1
            continue
        label = _as_code(item.get("label"))
        if label not in VERIFY_LABELS:
            counters["label_dropped"] += 1
            continue
        evidence_ids, dropped = _filter_evidence_ids(
            item.get("evidence_ids"),
            allowed_evidence,
            strict=has_evidence_index,
        )
        counters["evidence_dropped"] += dropped
        reason = str(item.get("reason", "") or "").strip()
        if len(reason) > REASON_MAX_CHARS:
            counters["reason_truncated"] += 1
            reason = reason[:REASON_MAX_CHARS]
        if (
            label == "resonance_confirm"
            and allowed_evidence
            and not evidence_ids
        ):
            label = "insufficient_evidence_watch"
            counters["resonance_without_evidence"] += 1
            reason = (NO_EVIDENCE_PREFIX + reason)[:REASON_MAX_CHARS]
        seen_codes.add(code)
        verdicts.append(
            {
                "board_code": code,
                "label": label,
                "evidence_ids": evidence_ids,
                "reason": reason,
            }
        )
        counters["kept"] += 1

    return verdicts, counters


def apply_verify_labels(
    actionable_codes: Iterable[str],
    verdicts: Iterable[dict],
    allowed_evidence_ids: Optional[Iterable[Any]] = None,
) -> tuple[dict[str, str], dict]:
    """把核验标签落到小池：返回 `({code: classification}, summary_counts)`。

    严格 Fail-Closed（口径冻结）：
    - 所有 code 默认 `caution`；
    - 只有 `resonance_confirm` 进 `actionable`；存在证据索引时必须带合法
      `evidence_ids`，否则降回 `caution` 并记 `evidence_closure_failures`；
    - `insufficient_evidence_watch` 落 `watch`；
    - `logic_divergence_downgrade` / `mystic_reject` 落 `caution`；
    - 没有任何有效 verdict 的 code 落 `caution` 并记 `missing_verdict`。
    """
    mapping: dict[str, str] = {}
    for code in actionable_codes or []:
        normalized = _as_code(code)
        if normalized and normalized not in mapping:
            mapping[normalized] = _CLASS_CAUTION

    allowed_evidence = set(_normalize_evidence_index(allowed_evidence_ids))

    label_by_code: dict[str, dict] = {}
    for verdict in verdicts or []:
        if not isinstance(verdict, dict):
            continue
        code = _as_code(verdict.get("board_code"))
        label = _as_code(verdict.get("label"))
        if (
            code
            and code not in label_by_code
            and label in VERIFY_LABELS
        ):
            label_by_code[code] = {
                "label": label,
                "evidence_ids": _normalize_evidence_ids(verdict.get("evidence_ids")),
            }

    label_counts = {label: 0 for label in VERIFY_LABELS}
    watch_codes: list[str] = []
    missing_verdict = 0
    evidence_closure_failures = 0
    for code in mapping:
        record = label_by_code.get(code)
        if record is None:
            missing_verdict += 1
            continue
        label = record["label"]
        label_counts[label] += 1
        if label == "resonance_confirm":
            if allowed_evidence:
                valid_ids = [
                    evidence_id
                    for evidence_id in record["evidence_ids"]
                    if evidence_id in allowed_evidence
                ]
                if not valid_ids:
                    evidence_closure_failures += 1
                    continue
            mapping[code] = _CLASS_ACTIONABLE
        elif label == "insufficient_evidence_watch":
            mapping[code] = _CLASS_WATCH
            watch_codes.append(code)

    class_counts = {_CLASS_ACTIONABLE: 0, _CLASS_CAUTION: 0, _CLASS_WATCH: 0}
    for classification in mapping.values():
        class_counts[classification] += 1

    summary_counts = {
        "n": len(mapping),
        _CLASS_ACTIONABLE: class_counts[_CLASS_ACTIONABLE],
        _CLASS_CAUTION: class_counts[_CLASS_CAUTION],
        "watch": len(watch_codes),
        "watch_codes": watch_codes,
        "labels": label_counts,
        "missing_verdict": missing_verdict,
        "evidence_closure_failures": evidence_closure_failures,
    }
    return mapping, summary_counts
