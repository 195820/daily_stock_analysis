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

#: reason 最大字符数
REASON_MAX_CHARS = 40

#: 无合法证据时追加的 reason 前缀
NO_EVIDENCE_PREFIX = "[no_valid_evidence] "

#: 仅引用非 confirming 资金 ID 时追加的 reason 前缀
CAPITAL_ONLY_PREFIX = "[capital_only] "

_CLASS_ACTIONABLE = "actionable"
_CLASS_CAUTION = "caution"
_CLASS_WATCH = "watch"

#: Node 4 v2 四机制枚举（缺省 unknown；仅作 LLM 参考，不硬写加减分公式）
_MECHANISM_FIELDS: tuple[str, ...] = (
    "novelty_type",
    "economic_driver",
    "driver_layer",
    "pricing_horizon",
)

#: 单卡在 prompt 中透传的字段（双卡并列，不互相覆盖）
_CARD_FIELDS: tuple[str, ...] = (
    "tech_supply_card",
    "capital_game_card",
    "event_timeline",
    "crowding",
    "semantic_card",
    "evidence_score",
    "capital_phase",
    "up_breadth",
    "amt_share_delta_3d",
    "lead_lag",
    "novelty_type",
    "economic_driver",
    "driver_layer",
    "pricing_horizon",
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


#: 富索引透传的元数据字段（title/source 之外）
_INDEX_META_FIELDS: tuple[str, ...] = (
    "board_code",
    "kind",
    "phase",
    "status",
    "date",
    "summary",
    "lead_lag",
    "days_to_event",
    "event_phase",
    "novelty_type",
    "economic_driver",
    "driver_layer",
    "pricing_horizon",
)


def _normalize_evidence_index(value: Any) -> dict[str, dict[str, str]]:
    """evidence 索引归一化：str / list / mapping → `{evidence_id: {rich meta}}`。

    兼容三种输入：
    - `{"ledger:1": {"board_code": "880491", "title": "...", "source": "pull"}}`；
    - `[{"evidence_id": "ledger:1", "title": "...", "source": "pull"}]`；
    - `["ledger:1", "push:2"]`（无标题/来源，legacy 无归属）。
    """
    entries: dict[str, dict[str, str]] = {}

    def _add(identifier: Any, meta: Any = None) -> None:
        evidence_id = _as_code(identifier)
        if not evidence_id or evidence_id in entries:
            return
        entry: dict[str, str] = {"title": "", "source": ""}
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
            for field in _INDEX_META_FIELDS:
                raw = meta.get(field)
                if raw is None:
                    continue
                text = str(raw).strip()
                if text:
                    entry[field] = text
        else:
            title = str(meta or "").strip()
            source = ""
        entry["title"] = title
        entry["source"] = source
        entries[evidence_id] = entry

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


def _is_capital_evidence(evidence_id: str, meta: Mapping[str, Any]) -> bool:
    return str(evidence_id or "").startswith("cap:") or str(
        meta.get("kind") or ""
    ).strip().lower() == "capital"


def _capital_meta_for(
    index: Mapping[str, Mapping[str, Any]], code: str
) -> Optional[Mapping[str, Any]]:
    meta = index.get(f"cap:{code}")
    if meta is not None:
        return meta
    for evidence_id, candidate in index.items():
        if _is_capital_evidence(evidence_id, candidate) and _as_code(
            candidate.get("board_code")
        ) == code:
            return candidate
    return None


def _cap_only_allowed(index: Mapping[str, Mapping[str, Any]], code: str) -> bool:
    """纯凭 `cap:{code}` 达成 resonance 的条件：confirming 且非 dormant(已唤醒)。"""
    meta = _capital_meta_for(index, code)
    if meta is None:
        return False
    phase = _as_code(meta.get("phase")).lower()
    status = _as_code(meta.get("status")).lower()
    return phase == "confirming" and status not in {"dormant", "dormant_woken"}


def _filter_owned_evidence_ids(
    value: Any,
    index: Mapping[str, Mapping[str, Any]],
    code: str,
    *,
    strict: bool,
) -> tuple[list[str], int, int, list[dict[str, Any]]]:
    """按板块归属过滤 evidence_ids。

    - `strict=False`：调用方未提供闭包上下文，原样返回（legacy）；
    - 索引条目没有 `board_code` 视为 legacy/unscoped，接受；
    - 有 `board_code` 且不等于 verdict 板块 → 跨板块丢弃并计数。
    """
    normalized = _normalize_evidence_ids(value)
    if not strict:
        return normalized, 0, 0, []
    valid: list[str] = []
    owned: list[dict[str, Any]] = []
    dropped = 0
    cross_board = 0
    for evidence_id in normalized:
        meta = index.get(evidence_id)
        if meta is None:
            dropped += 1
            continue
        owner = _as_code(meta.get("board_code"))
        if owner and owner != code:
            cross_board += 1
            continue
        valid.append(evidence_id)
        owned.append(dict(meta))
    return valid, dropped, cross_board, owned


def _only_non_confirming_capital(
    evidence_ids: Iterable[str],
    owned: Iterable[Mapping[str, Any]],
    index: Mapping[str, Mapping[str, Any]],
    code: str,
) -> bool:
    """是否「仅引用了非 confirming 的资金证据」（无任何新闻/账本/推送）。"""
    ids = list(evidence_ids)
    if not ids:
        return False
    metas = list(owned)
    if not all(
        _is_capital_evidence(evidence_id, meta)
        for evidence_id, meta in zip(ids, metas)
    ):
        return False
    if len(metas) < len(ids):
        return False
    return not _cap_only_allowed(index, code)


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


def _evidence_index_text(index: Mapping[str, Mapping[str, Any]]) -> str:
    lines: list[str] = []
    for evidence_id, meta in index.items():
        title = str(meta.get("title") or "（无标题）")
        source = str(meta.get("source") or "（未知来源）")
        parts = [f"- {evidence_id}", title, f"来源: {source}"]
        board_code = str(meta.get("board_code") or "").strip()
        kind = str(meta.get("kind") or "").strip()
        phase = str(meta.get("phase") or "").strip()
        date_text = str(meta.get("date") or "").strip()
        lead_lag = str(meta.get("lead_lag") or "").strip()
        if board_code:
            parts.append(f"板块: {board_code}")
        if kind:
            parts.append(f"类型: {kind}")
        if phase:
            parts.append(f"相位: {phase}")
        if date_text:
            parts.append(f"日期: {date_text}")
        if lead_lag:
            parts.append(f"时序: {lead_lag}")
        for field_name in ("days_to_event", "event_phase"):
            raw_value = meta.get(field_name)
            raw = "" if raw_value is None else str(raw_value).strip()
            if raw:
                label = "T-k" if field_name == "days_to_event" else "相位"
                parts.append(f"{label}: {raw}")
        mechanism = [
            f"{field_name}={str(meta.get(field_name) or '').strip()}"
            for field_name in _MECHANISM_FIELDS
            if str(meta.get(field_name) or "").strip()
        ]
        if mechanism:
            parts.append("机制: " + ", ".join(mechanism))
        lines.append(" | ".join(parts))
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
    has_evidence_index = allowed_evidence_ids is not None
    if not has_evidence_index:
        evidence_rule = "evidence_ids 输出空列表 []（本期未提供证据闭包上下文）"
    elif not evidence_index:
        evidence_rule = (
            "本期证据索引为空：每个 verdict 一律输出 insufficient_evidence_watch，"
            "actionable 必须为空"
        )
    else:
        evidence_rule = (
            "evidence_ids 只能从上方「证据索引」原样选取，禁止编造，且必须全部属于该 "
            "verdict 的 board_code（禁止跨板块引用）；cap: 资金证据仅允许 confirming "
            "且非 dormant(已唤醒) 板块单独支撑 resonance_confirm；probing / "
            "dormant(已唤醒) 板块必须至少引用 "
            "1 条本板块的 news:/ledger:/push: 证据，仅引用 cap: 资金 ID 最多判 "
            "insufficient_evidence_watch；无任何合法证据时判 insufficient_evidence_watch"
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
- 卡片/证据索引中的 lead_lag 时序标签（price_ahead_priced_in=价格领先/已计价、capital_first_confirm=资金先确认、news_first_early=消息先早期、unclear=未明）仅作辅助证据
- 卡片与证据索引中的机制枚举（novelty_type / economic_driver / driver_layer / pricing_horizon，缺失为 unknown）仅作逻辑背离与利好兑现参考；不得据此自行套用确定性扣分或加减分公式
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
    - `evidence_ids` 归一化并按索引白名单 + 板块归属过滤，越界/跨板块丢弃并计数；
    - `allowed_evidence_ids=None`：legacy 无闭包，保留 resonance；
    - 显式空索引 `[]`：Fail-Closed，全部降 `insufficient_evidence_watch`；
    - `resonance_confirm` 无本板块证据降 `insufficient_evidence_watch`；
      仅引用非 confirming 的 `cap:` 资金证据同样降级。

    永不 raise；坏 JSON 返回 `([], counters + error)`。
    """
    allowed = {_as_code(code) for code in (allowed_codes or []) if _as_code(code)}
    has_evidence_index = allowed_evidence_ids is not None
    evidence_index = _normalize_evidence_index(allowed_evidence_ids)
    empty_index = has_evidence_index and not evidence_index
    counters = {
        "total": 0,
        "kept": 0,
        "code_dropped": 0,
        "label_dropped": 0,
        "duplicate_dropped": 0,
        "reason_truncated": 0,
        "evidence_dropped": 0,
        "cross_board_dropped": 0,
        "resonance_without_evidence": 0,
        "capital_only_downgrade": 0,
        "empty_index_downgrade": 0,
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
        evidence_ids, dropped, cross_board, owned = _filter_owned_evidence_ids(
            item.get("evidence_ids"),
            evidence_index,
            code,
            strict=has_evidence_index,
        )
        counters["evidence_dropped"] += dropped
        counters["cross_board_dropped"] += cross_board
        reason = str(item.get("reason", "") or "").strip()
        if len(reason) > REASON_MAX_CHARS:
            counters["reason_truncated"] += 1
            reason = reason[:REASON_MAX_CHARS]
        if empty_index:
            label = "insufficient_evidence_watch"
            counters["empty_index_downgrade"] += 1
            evidence_ids = []
            reason = (NO_EVIDENCE_PREFIX + reason)[:REASON_MAX_CHARS]
        elif label == "resonance_confirm":
            if not evidence_ids:
                label = "insufficient_evidence_watch"
                counters["resonance_without_evidence"] += 1
                reason = (NO_EVIDENCE_PREFIX + reason)[:REASON_MAX_CHARS]
            elif _only_non_confirming_capital(
                evidence_ids, owned, evidence_index, code,
            ):
                label = "insufficient_evidence_watch"
                counters["capital_only_downgrade"] += 1
                reason = (CAPITAL_ONLY_PREFIX + reason)[:REASON_MAX_CHARS]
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
    - 只有 `resonance_confirm` 进 `actionable`；存在证据索引时必须带本板块合法
      `evidence_ids`，否则降回 `caution` 并记 `evidence_closure_failures`；
    - 仅引用非 confirming / dormant(已唤醒) 的 `cap:` 资金证据 → `watch`
      （`capital_only_downgrade`）；
    - 显式空索引 `[]` → 无一 actionable；
    - `insufficient_evidence_watch` 落 `watch`；
    - `logic_divergence_downgrade` / `mystic_reject` 落 `caution`；
    - 没有任何有效 verdict 的 code 落 `caution` 并记 `missing_verdict`。
    """
    mapping: dict[str, str] = {}
    for code in actionable_codes or []:
        normalized = _as_code(code)
        if normalized and normalized not in mapping:
            mapping[normalized] = _CLASS_CAUTION

    has_evidence_index = allowed_evidence_ids is not None
    evidence_index = _normalize_evidence_index(allowed_evidence_ids)
    empty_index = has_evidence_index and not evidence_index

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
    cross_board_dropped = 0
    capital_only_downgrade = 0
    empty_index_downgrade = 0
    for code in mapping:
        record = label_by_code.get(code)
        if record is None:
            missing_verdict += 1
            continue
        label = record["label"]
        label_counts[label] += 1
        if empty_index:
            mapping[code] = _CLASS_WATCH
            watch_codes.append(code)
            empty_index_downgrade += 1
            continue
        if label == "resonance_confirm":
            if not has_evidence_index:
                mapping[code] = _CLASS_ACTIONABLE
                continue
            valid_ids, _, cross, owned = _filter_owned_evidence_ids(
                record["evidence_ids"],
                evidence_index,
                code,
                strict=True,
            )
            cross_board_dropped += cross
            if not valid_ids:
                evidence_closure_failures += 1
                continue
            if _only_non_confirming_capital(
                valid_ids, owned, evidence_index, code,
            ):
                capital_only_downgrade += 1
                mapping[code] = _CLASS_WATCH
                watch_codes.append(code)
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
        "cross_board_dropped": cross_board_dropped,
        "capital_only_downgrade": capital_only_downgrade,
        "empty_index_downgrade": empty_index_downgrade,
    }
    return mapping, summary_counts
