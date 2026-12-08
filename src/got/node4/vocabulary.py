# -*- coding: utf-8 -*-
"""Node 4 v2.0：314 板块受限词表（零 LLM / 零网络）。

词表口径与 Node 2 定稿 ``Ind-1 + Con-A2`` 完全一致：
leaf industry 108 + concept 206 = 314。父级 ``raw_hierarchy``（21）与
风格 ``excluded_meta``（4）一律不得进入 Node 4 词表，防止下游把父级/风格板
当成可归属的 314 白名单。

``split_universe`` 的入参口径（``load_board_members_raw`` / ``load_leaf_industry_codes``）
由 Node 2 单一权威源提供，本模块只做只读投影，不新增、不改写任何板块身份。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Optional

from src.got.family_keywords import FAMILY_KEYWORDS
from src.got.node2.sector_tiers import (
    load_board_members_raw,
    load_leaf_industry_codes,
    split_universe,
)

logger = logging.getLogger(__name__)

BOARD_TYPE_INDUSTRY = "industry"
BOARD_TYPE_CONCEPT = "concept"
BOARD_TYPES = (BOARD_TYPE_INDUSTRY, BOARD_TYPE_CONCEPT)

_TYPE_ORDER = {BOARD_TYPE_INDUSTRY: 0, BOARD_TYPE_CONCEPT: 1}


@dataclass(frozen=True)
class BoardVocabEntry:
    """314 白名单内的单个板块条目。"""

    code: str
    name: str
    board_type: str
    aliases: tuple[str, ...] = ()
    family: str = ""
    description: str = ""


@dataclass
class BoardVocabulary:
    """Node 2 定稿词表的只读投影。

    ``entries`` 顺序固定为 leaf industry（按 code）后再 concept（按 code），
    保证 prompt 与回归输出确定性。别名只做查表辅助，不改变板块身份。
    """

    entries: list[BoardVocabEntry] = field(default_factory=list)
    by_code: dict[str, BoardVocabEntry] = field(default_factory=dict)
    by_name: dict[str, BoardVocabEntry] = field(default_factory=dict)
    stock_to_boards: dict[str, list[str]] = field(default_factory=dict)
    board_members: dict[str, list[str]] = field(default_factory=dict)
    status: dict[str, Any] = field(default_factory=dict)
    # 别名 / 大小写不敏感查表（不对外承诺，仅供 resolve 使用）。
    _by_alias: dict[str, BoardVocabEntry] = field(default_factory=dict, repr=False)
    _by_any_fold: dict[str, BoardVocabEntry] = field(default_factory=dict, repr=False)

    def resolve(self, ref: str) -> Optional[BoardVocabEntry]:
        """精确 code / 精确规范名 / 别名 → 条目；无法接地返回 ``None``。"""
        text = str(ref or "").strip()
        if not text:
            return None

        entry = self.by_code.get(_norm_code(text))
        if entry is not None:
            return entry
        entry = self.by_name.get(text)
        if entry is not None:
            return entry
        entry = self._by_alias.get(text)
        if entry is not None:
            return entry
        return self._by_any_fold.get(text.casefold())

    def validate(self, code: str, name: str = "") -> bool:
        """校验 ``code`` 在 314 白名单内；给定 ``name`` 时同时校验名/别名一致。"""
        entry = self.by_code.get(_norm_code(code))
        if entry is None:
            return False
        label = str(name or "").strip()
        if not label:
            return True
        if label == entry.name or label in entry.aliases:
            return True
        fold = label.casefold()
        if fold == entry.name.casefold():
            return True
        return any(fold == alias.casefold() for alias in entry.aliases)

    def prompt_lines(self) -> list[str]:
        """LLM prompt 白名单行：``code | name | board_type``（无父级/风格）。"""
        ordered = sorted(
            self.entries,
            key=lambda item: (_TYPE_ORDER.get(item.board_type, 9), item.code),
        )
        return [f"{item.code} | {item.name} | {item.board_type}" for item in ordered]


def _norm_code(value: Any) -> str:
    """板块代码归一化：6 位数字补零，其余原样 strip。"""
    text = str(value or "").strip()
    if text.isdigit() and len(text) <= 6:
        return text.zfill(6)
    return text


def _family_for(name: str) -> str:
    """按 ``FAMILY_KEYWORDS`` 声明序首个命中的家族；未命中返回空串。"""
    if not name:
        return ""
    for family, keywords in FAMILY_KEYWORDS:
        for keyword in keywords:
            if keyword and keyword in name:
                return family
    return ""


def _alias_candidates(name: str) -> tuple[str, ...]:
    """取别名变体（含自身时剔除），异常时降级为空。"""
    try:
        from src.got.board_aliases import sector_name_variants

        variants = sector_name_variants(name)
    except Exception as exc:  # 词表侧 fail-open：别名缺失不影响 314 主键
        logger.warning("[Node 4] 板块别名加载失败（降级空别名）: %s", exc)
        return ()
    return tuple(sorted(v for v in variants if v and v != name))


def _empty_status(as_of: Any = None, error: str = "") -> dict[str, Any]:
    return {
        "status": "failed" if error else "degraded",
        "boards": 0,
        "industry": 0,
        "concept": 0,
        "members_loaded": False,
        "as_of": str(as_of) if as_of else None,
        "error": error or None,
        "source": "node2:sector_tiers",
    }


def load_board_vocabulary(
    as_of: Any = None,
    members_path: Any = None,
    tdxhy_path: Any = None,
) -> BoardVocabulary:
    """加载 Node 2 定稿 314 板块词表；任何异常 fail-open 返回空词表。"""
    try:
        members = (
            load_board_members_raw(members_path)
            if members_path is not None
            else load_board_members_raw()
        )
        leaf_codes = (
            load_leaf_industry_codes(tdxhy_path)
            if tdxhy_path is not None
            else load_leaf_industry_codes()
        )
        universe = split_universe(members, leaf_codes)
    except Exception as exc:
        logger.warning("[Node 4] 314 词表加载失败（fail-open 空词表）: %s", exc)
        return BoardVocabulary(status=_empty_status(as_of, str(exc)))

    rows: list[tuple[str, dict, str]] = []
    for code, payload in (universe.get("leaf_industry") or {}).items():
        if isinstance(payload, dict):
            rows.append((_norm_code(code), payload, BOARD_TYPE_INDUSTRY))
    for code, payload in (universe.get("concept_universe") or {}).items():
        if isinstance(payload, dict):
            rows.append((_norm_code(code), payload, BOARD_TYPE_CONCEPT))
    rows.sort(key=lambda row: (_TYPE_ORDER.get(row[2], 9), row[0]))

    entries: list[BoardVocabEntry] = []
    by_code: dict[str, BoardVocabEntry] = {}
    by_name: dict[str, BoardVocabEntry] = {}
    board_members: dict[str, list[str]] = {}
    for code, payload, board_type in rows:
        name = str(payload.get("name") or code).strip() or code
        entry = BoardVocabEntry(
            code=code,
            name=name,
            board_type=board_type,
            family=_family_for(name),
        )
        entries.append(entry)
        by_code[code] = entry
        by_name.setdefault(name, entry)
        board_members[code] = sorted(
            {_norm_code(member) for member in (payload.get("codes") or []) if str(member).strip()}
        )

    # 别名：剔除与规范名（不区分大小写）冲突的变体，先到先得保证确定性。
    canonical_fold = {entry.name.casefold() for entry in entries}
    by_alias: dict[str, BoardVocabEntry] = {}
    aliased_entries: list[BoardVocabEntry] = []
    for entry in entries:
        aliases: list[str] = []
        for alias in _alias_candidates(entry.name):
            fold = alias.casefold()
            if fold in canonical_fold or fold in by_alias:
                continue
            existing = by_alias.get(alias)
            if existing is not None and existing.code != entry.code:
                continue
            by_alias[alias] = entry
            aliases.append(alias)
        if aliases:
            entry = BoardVocabEntry(
                code=entry.code,
                name=entry.name,
                board_type=entry.board_type,
                aliases=tuple(aliases),
                family=entry.family,
                description=entry.description,
            )
            by_code[entry.code] = entry
            if by_name.get(entry.name) is not None:
                by_name[entry.name] = entry
        aliased_entries.append(entry)
    entries = aliased_entries

    stock_to_boards: dict[str, list[str]] = {}
    for code in sorted(board_members):
        for stock_code in board_members[code]:
            stock_to_boards.setdefault(stock_code, []).append(code)
    stock_to_boards = {key: sorted(set(value)) for key, value in stock_to_boards.items()}

    by_any_fold: dict[str, BoardVocabEntry] = {}
    for entry in entries:
        by_any_fold.setdefault(entry.name.casefold(), entry)
    for alias, entry in by_alias.items():
        by_any_fold.setdefault(alias.casefold(), entry)

    industry_count = sum(1 for entry in entries if entry.board_type == BOARD_TYPE_INDUSTRY)
    concept_count = sum(1 for entry in entries if entry.board_type == BOARD_TYPE_CONCEPT)
    complete = len(entries) == 314 and industry_count == 108 and concept_count == 206
    status: dict[str, Any] = {
        "status": "ok" if complete else "degraded",
        "boards": len(entries),
        "industry": industry_count,
        "concept": concept_count,
        "members_loaded": bool(members),
        "as_of": str(as_of) if as_of else None,
        "error": None,
        "source": "node2:sector_tiers",
        "partition": universe.get("partition") or {},
    }
    if not entries:
        logger.warning("[Node 4] 314 词表为空（members=%s leaf=%d）", bool(members), len(leaf_codes))

    return BoardVocabulary(
        entries=entries,
        by_code=by_code,
        by_name=by_name,
        stock_to_boards=stock_to_boards,
        board_members=board_members,
        status=status,
        _by_alias=by_alias,
        _by_any_fold=by_any_fold,
    )


__all__ = [
    "BOARD_TYPE_CONCEPT",
    "BOARD_TYPE_INDUSTRY",
    "BOARD_TYPES",
    "BoardVocabEntry",
    "BoardVocabulary",
    "load_board_vocabulary",
]
