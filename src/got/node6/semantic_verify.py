# -*- coding: utf-8 -*-
"""Node 6 小池语义核验（Stage 2；影子/离线，生产 `GOT_NODE6_CORE=v2` 零侵入）。

对进入精评的小池（`active_core` ∪ 唤醒板块，Top 25–40）做「1 行盘面语义卡 + 事件/资金」
的 LLM 逻辑背离核验：专查高位放量派发 / 利好兑现 / 纯玄学题材。本模块只做
prompt 装配、响应解析与标签落盘，零决策改动；调用方按开关决定是否使用。

标签四态（冻结）：
- `resonance_confirm`：卡片与事件/资金互相印证，逻辑成立；
- `logic_divergence_downgrade`：高位派发/利好兑现/事件与盘面背离，需降级；
- `mystic_reject`：纯玄学或无产业逻辑题材，剔除本次事件归因（不拉黑成分股）；
- `insufficient_evidence_watch`：证据不足，留待观察。
"""

from __future__ import annotations

import json
from typing import Any, Iterable, Optional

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

_CLASS_ACTIONABLE = "actionable"
_CLASS_CAUTION = "caution"


def _as_code(value: Any) -> str:
    return str(value or "").strip()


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


def build_verify_prompt(
    cards: Iterable[dict],
    events: Iterable[Any],
    capital_summary: Optional[dict],
) -> str:
    """装配小池语义核验 prompt（只读 1 行语义卡 + 事件/资金事实，不要求数值打分）。"""
    normalized_cards: list[dict] = []
    allowed_codes: list[str] = []
    for card in cards or []:
        if not isinstance(card, dict):
            continue
        code = _as_code(card.get("board_code"))
        if not code or code in allowed_codes:
            continue
        allowed_codes.append(code)
        normalized_cards.append(
            {
                "board_code": code,
                "board_name": str(card.get("board_name", "") or ""),
                "semantic_card": str(card.get("semantic_card", "") or ""),
                "evidence_score": card.get("evidence_score"),
            }
        )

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
    allowed_text = "、".join(allowed_codes) if allowed_codes else "（无）"

    return f"""你是一个 A 股小池语义核验引擎。只依据下方的「1 行盘面语义卡」与事件/资金事实，
判断高位资金派发、利好兑现与逻辑背离。不要重新打分，不要排名。

## 待核验板块（只能使用这些 board_code）
{allowed_text}

## 盘面语义卡（逐板块 1 行）
{cards_text or "（无）"}

## 事件事实
{events_text or "（无）"}

## 资金事实
{capital_text}

## 判定标签（只能选一个）
- resonance_confirm：卡片与事件/资金互相印证，逻辑成立
- logic_divergence_downgrade：高位放量派发、利好兑现或事件与盘面背离，需要降级
- mystic_reject：纯玄学/无产业逻辑题材（数字谐音、星象占卜等），剔除本次事件归因
- insufficient_evidence_watch：卡片或事件/资金事实不足，无法判定，留待观察

## 判定规则
- 只能依据上方 1 行语义卡 + 事件/资金事实，禁止引入外部知识
- 不要输出数值分数或排名，只输出标签与短理由
- 不得输出上方未列出的 board_code；每个 board_code 最多输出 1 条判定
- 证据不足时一律使用 insufficient_evidence_watch
- reason 不超过 {REASON_MAX_CHARS} 个字符

## 输出格式（严格 JSON）
```json
{{"verdicts": [{{"board_code": "...", "label": "...", "reason": "..."}}]}}
```
只输出 JSON，不要其他内容。"""


def parse_verify_response(
    raw: str,
    allowed_codes: Iterable[str],
) -> tuple[list[dict], dict]:
    """解析核验响应：白名单板块、标签白名单、reason 截断 40 字符、按板块去重（首条）。

    永不 raise；坏 JSON 返回 `([], counters + error)`。
    """
    allowed = {_as_code(code) for code in (allowed_codes or []) if _as_code(code)}
    counters = {
        "total": 0,
        "kept": 0,
        "code_dropped": 0,
        "label_dropped": 0,
        "duplicate_dropped": 0,
        "reason_truncated": 0,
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
        reason = str(item.get("reason", "") or "").strip()
        if len(reason) > REASON_MAX_CHARS:
            counters["reason_truncated"] += 1
            reason = reason[:REASON_MAX_CHARS]
        seen_codes.add(code)
        verdicts.append({"board_code": code, "label": label, "reason": reason})
        counters["kept"] += 1

    return verdicts, counters


def apply_verify_labels(
    actionable_codes: Iterable[str],
    verdicts: Iterable[dict],
) -> tuple[dict[str, str], dict]:
    """把核验标签落到 actionable 池：返回 `({code: classification}, summary_counts)`。

    classification 只有两档（口径冻结）：
    - `actionable`：默认保留；`resonance_confirm` 保留；
      `insufficient_evidence_watch` 保持 actionable，但记入 summary 的 watch 通道；
    - `caution`：`logic_divergence_downgrade` / `mystic_reject`，需降级处理。

    未出现在 verdicts 中的 code 保持 `actionable`；verdicts 中不在 actionable 池的
    code 被忽略。summary_counts 同时给出分类计数、watch 列表与标签计数。
    """
    mapping: dict[str, str] = {}
    for code in actionable_codes or []:
        normalized = _as_code(code)
        if normalized:
            mapping[normalized] = _CLASS_ACTIONABLE

    label_by_code: dict[str, str] = {}
    for verdict in verdicts or []:
        if not isinstance(verdict, dict):
            continue
        code = _as_code(verdict.get("board_code"))
        label = _as_code(verdict.get("label"))
        if code and label in VERIFY_LABELS and code not in label_by_code:
            label_by_code[code] = label

    label_counts = {label: 0 for label in VERIFY_LABELS}
    watch_codes: list[str] = []
    for code, label in label_by_code.items():
        if code not in mapping:
            continue
        label_counts[label] += 1
        if label in CAUTION_LABELS:
            mapping[code] = _CLASS_CAUTION
        elif label == "insufficient_evidence_watch":
            watch_codes.append(code)

    class_counts = {_CLASS_ACTIONABLE: 0, _CLASS_CAUTION: 0}
    for classification in mapping.values():
        class_counts[classification] += 1

    summary_counts = {
        "n": len(mapping),
        _CLASS_ACTIONABLE: class_counts[_CLASS_ACTIONABLE],
        _CLASS_CAUTION: class_counts[_CLASS_CAUTION],
        "watch": len(watch_codes),
        "watch_codes": watch_codes,
        "labels": label_counts,
    }
    return mapping, summary_counts
