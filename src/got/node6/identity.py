# -*- coding: utf-8 -*-
"""Node 6 v3 身份层：canonical ID + 匹配级联（计划 §2.3）。

canonical ID = Node 2 `SectorDetail.code`。所有证据共用同一映射；未命中留痕，
不允许仅凭名称新建板块。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Optional

from src.got.board_aliases import normalize_sector_name, sector_name_variants

# 匹配级联置信度（§2.3）；≥0.75 才允许进评分
CONF_A6_RELATION = 1.0
CONF_EXACT = 0.95
CONF_ALIAS = 0.85
CONF_RESOLVER = 0.75
CONF_SUBSTRING = 0.4
SCORE_ADMISSION = 0.75


@dataclass(frozen=True)
class BoardIdentity:
    code: str
    name: str
    aliases: tuple[str, ...] = ()
    family: str = ""


@dataclass(frozen=True)
class Match:
    code: str
    name: str
    method: str
    confidence: float

    @property
    def admitted(self) -> bool:
        return self.confidence >= SCORE_ADMISSION


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def build_identity(boards: Iterable[Any]) -> list[BoardIdentity]:
    result: list[BoardIdentity] = []
    seen: set[str] = set()
    for item in boards or []:
        code = str(_get(item, "code") or _get(item, "sector_code") or "").strip()
        name = str(_get(item, "name") or _get(item, "sector_name") or "").strip()
        if not code or not name or code in seen:
            continue
        seen.add(code)
        aliases = tuple(_get(item, "aliases") or ()) or tuple(sorted(sector_name_variants(name)))
        result.append(BoardIdentity(
            code=code, name=name, aliases=tuple(sorted(set(aliases))),
            family=str(_get(item, "family") or _get(item, "frame_group") or ""),
        ))
    return result


class IdentityIndex:
    """名称 → canonical code 的级联匹配器（纯规则，无 LLM）。"""

    def __init__(self, boards: Iterable[Any], resolver: Any = None):
        self.boards = build_identity(boards)
        self.by_code = {board.code: board for board in self.boards}
        self._exact: dict[str, BoardIdentity] = {}
        self._alias: dict[str, BoardIdentity] = {}
        self._resolver = resolver
        for board in self.boards:
            for name in {board.name, *board.aliases}:
                key = normalize_sector_name(name)
                if name == board.name:
                    self._exact.setdefault(key, board)
                    self._exact.setdefault(name, board)
                self._alias.setdefault(key, board)
                for variant in sector_name_variants(key):
                    self._alias.setdefault(normalize_sector_name(variant), board)

    def match(self, raw_name: str) -> Optional[Match]:
        name = (raw_name or "").strip()
        if not name:
            return None
        # 1) 精确（原名 / 归一化名）
        board = self._exact.get(name) or self._exact.get(normalize_sector_name(name))
        if board:
            return Match(board.code, board.name, "exact", CONF_EXACT)
        # 2) 别名表（双向 variants）
        for variant in sector_name_variants(name):
            board = self._alias.get(normalize_sector_name(variant))
            if board:
                return Match(board.code, board.name, "alias", CONF_ALIAS)
        board = self._alias.get(normalize_sector_name(name))
        if board:
            return Match(board.code, board.name, "alias", CONF_ALIAS)
        # 3) BoardNameResolver（TDX/THS → 东财口径）
        if self._resolver is not None:
            try:
                resolved, _kind = self._resolver.resolve_with_kind(name)
            except Exception:  # noqa: BLE001 — 别名表/文件异常不得阻断匹配
                resolved = ""
            if resolved:
                board = self._exact.get(resolved) or self._exact.get(normalize_sector_name(resolved))
                if board:
                    return Match(board.code, board.name, "resolver", CONF_RESOLVER)
        # 4) 受控子串（仅诊断，不进评分）
        if len(name) >= 3:
            for board in self.boards:
                if name in board.name or board.name in name:
                    return Match(board.code, board.name, "substring", CONF_SUBSTRING)
        return None

    def match_a6_relation(self, board_code: str) -> Optional[Match]:
        board = self.by_code.get((board_code or "").strip())
        if board is None:
            return None
        return Match(board.code, board.name, "a6_relation", CONF_A6_RELATION)


def find_flow_key(
    index: IdentityIndex,
    flows: dict,
    code: str,
    *,
    min_confidence: float = SCORE_ADMISSION,
) -> tuple[Optional[Match], Optional[str]]:
    """在资金流键集合中找指定 board code 的可信匹配（只接受 ≥min_confidence）。"""
    for key in flows:
        match = index.match(key)
        if match and match.confidence >= min_confidence and match.code == code:
            return match, key
    return None, None
