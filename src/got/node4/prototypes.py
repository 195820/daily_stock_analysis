# -*- coding: utf-8 -*-
"""Node 4 v3.0：314 板块语义原型卡加载与确定性词法召回。

设计口径：
- 零 LLM / 零网络 / 零重依赖，纯标准库；
- 词法召回是 Embedding 不可用时的确定性降级路径，只做「精确子串命中」
  （板块名 / 别名 / PIT cache_name / Top10 成分股名与代码 / 家族主题词），
  不做同义扩展或模糊编辑距离；
- 保守阈值：单个泛化家族词命中不构成候选，至少需要强字段命中或
  多个主题词共同命中才进入 Top-K。

离线原型卡由 ``scripts/build_board_prototypes_314.py`` 生成于
``data/got_node4/board_prototypes_314.json``。
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PROTOTYPES_PATH = _REPO_ROOT / "data" / "got_node4" / "board_prototypes_314.json"
_PROTOTYPES_FILENAME = "board_prototypes_314.json"

# 词法打分权重（exact substring / digit-token match）。
NAME_WEIGHT = 8.0
ALIAS_WEIGHT = 5.0
CACHE_NAME_WEIGHT = 4.0
STOCK_NAME_WEIGHT = 2.0
STOCK_CODE_WEIGHT = 3.0
FAMILY_KEYWORD_WEIGHT = 0.8
MIN_FAMILY_KEYWORD_LEN = 2
# 保守召回阈值：单个 family keyword（0.8）不过线；单个股票名（2.0）过线。
MIN_RECALL_SCORE = 1.6
DEFAULT_TOP_K = 12

_WS_RE = re.compile(r"\s+")


def _normalize(value: Any) -> str:
    """NFKC + casefold + 去空白，保留标点以阻止跨句误拼接。"""
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = _WS_RE.sub("", text)
    return text


def _as_str_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Iterable):
        return [str(item) for item in value if item is not None]
    return []


def load_board_prototypes(path: Optional[Path | str] = None) -> dict[str, dict[str, Any]]:
    """加载原型卡，返回 ``code -> card`` 映射；异常 fail-open 返回空 dict。"""
    try:
        target = Path(path) if path is not None else DEFAULT_PROTOTYPES_PATH
        if target.is_dir():
            target = target / _PROTOTYPES_FILENAME
        if not target.is_file():
            logger.warning("[Node 4 v3] 板块原型卡不存在: %s", target)
            return {}
        with open(target, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        boards = payload.get("boards") if isinstance(payload, dict) else None
        if not isinstance(boards, Mapping):
            logger.warning("[Node 4 v3] 板块原型卡缺少 boards 映射: %s", target)
            return {}
        cards: dict[str, dict[str, Any]] = {}
        for code, card in boards.items():
            if not isinstance(card, Mapping):
                continue
            item = dict(card)
            item.setdefault("code", str(code))
            cards[str(item.get("code") or code)] = item
        return cards
    except (OSError, ValueError, TypeError) as exc:
        logger.warning("[Node 4 v3] 板块原型卡加载失败（已降级空映射）: %s", exc)
        return {}


def prototype_embedding_text(card: Mapping[str, Any]) -> str:
    """返回用于 embedding 的原型卡文本（优先持久化 ``prototype_text``）。"""
    if not isinstance(card, Mapping):
        return str(card or "").strip()
    cached = str(card.get("prototype_text") or "").strip()
    if cached:
        return cached
    tokens: list[str] = []
    seen: set[str] = set()
    raw_values: list[Any] = [card.get("name")]
    raw_values.extend(_as_str_list(card.get("aliases")))
    raw_values.append(card.get("cache_name"))
    raw_values.extend(_as_str_list(card.get("top10_stocks")))
    raw_values.extend(_as_str_list(card.get("family_keywords")))
    for raw in raw_values:
        token = str(raw or "").strip()
        if not token or token in seen:
            continue
        seen.add(token)
        tokens.append(token)
    return " ".join(tokens)


def _card_weighted_terms(card: Mapping[str, Any]) -> dict[str, float]:
    terms: dict[str, float] = {}

    def _add(raw: Any, weight: float) -> None:
        key = _normalize(raw)
        if not key:
            return
        if weight > terms.get(key, 0.0):
            terms[key] = weight

    _add(card.get("name"), NAME_WEIGHT)
    for alias in _as_str_list(card.get("aliases")):
        _add(alias, ALIAS_WEIGHT)
    _add(card.get("cache_name"), CACHE_NAME_WEIGHT)
    for stock_name in _as_str_list(card.get("top10_stocks")):
        _add(stock_name, STOCK_NAME_WEIGHT)
    for keyword in _as_str_list(card.get("family_keywords")):
        key = _normalize(keyword)
        if len(key) < MIN_FAMILY_KEYWORD_LEN:
            continue
        _add(keyword, FAMILY_KEYWORD_WEIGHT)
    return terms


def _contains_code(text: str, code: str) -> bool:
    """代码精确命中且两侧不是其他数字（避免 6 位代码落入更长数字串）。"""
    if not code:
        return False
    start = 0
    while True:
        index = text.find(code, start)
        if index < 0:
            return False
        before = text[index - 1] if index > 0 else ""
        after_index = index + len(code)
        after = text[after_index] if after_index < len(text) else ""
        if not before.isdigit() and not after.isdigit():
            return True
        start = index + 1


def lexical_recall_score(text: Any, card: Mapping[str, Any]) -> float:
    """确定性词法打分：精确命中板块名/别名/cache/成分股/家族主题词。"""
    if not isinstance(card, Mapping):
        return 0.0
    norm_text = _normalize(text)
    if not norm_text:
        return 0.0
    score = 0.0
    for term, weight in _card_weighted_terms(card).items():
        if term in norm_text:
            score += weight
    for code in _as_str_list(card.get("top10_stock_codes")):
        code_text = _normalize(code)
        if code_text and _contains_code(norm_text, code_text):
            score += STOCK_CODE_WEIGHT
    return round(score, 6)


def _iter_cards(prototypes: Any) -> list[dict[str, Any]]:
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


def recall_prototype_candidates(
    text: Any,
    prototypes: Any,
    top_k: int = DEFAULT_TOP_K,
) -> list[dict[str, Any]]:
    """确定性词法召回 Top-K 板块原型卡（返回带 ``score`` 的卡副本）。

    ``prototypes`` 可为 ``load_board_prototypes()`` 返回的 code->card 映射、
    持久化 payload（含 ``boards``）或卡列表。低于 ``MIN_RECALL_SCORE`` 的
    候选一律丢弃；排序按 ``score`` 降序、``code`` 升序保证确定性。
    """
    try:
        limit = int(top_k)
    except (TypeError, ValueError):
        limit = DEFAULT_TOP_K
    if limit <= 0:
        return []
    scored: list[dict[str, Any]] = []
    for card in _iter_cards(prototypes):
        score = lexical_recall_score(text, card)
        if score < MIN_RECALL_SCORE:
            continue
        item = dict(card)
        item["score"] = score
        scored.append(item)
    scored.sort(
        key=lambda item: (
            -float(item.get("score") or 0.0),
            str(item.get("code") or ""),
            str(item.get("name") or ""),
        )
    )
    return scored[:limit]


__all__ = [
    "DEFAULT_PROTOTYPES_PATH",
    "DEFAULT_TOP_K",
    "FAMILY_KEYWORD_WEIGHT",
    "MIN_RECALL_SCORE",
    "lexical_recall_score",
    "load_board_prototypes",
    "prototype_embedding_text",
    "recall_prototype_candidates",
]
