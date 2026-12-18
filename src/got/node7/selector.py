# -*- coding: utf-8 -*-
"""Node 7 板块内粗选：只用 PIT 板块成分与防御供数挑“容量中军”。

规则（与共享契约一致）：
- 买入预算 <= 0 或无可行板块 -> 空；
- 逐板块按 ``(-avg_amt_20d, code)`` 排序，仅保留健康可交易个股，最多 2 只；
- 先取各板块第 1 名，再取各板块第 2 名，截断到 ``max_new_positions``；
- 纯函数，不读数据库/网络/LLM，缺供数行直接跳过。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Optional

from src.got.node7.adapter import Phase2Inputs


@dataclass(frozen=True)
class Candidate:
    """粗选候选：板块内按 20 日均额降序的容量中军。"""

    symbol: str
    name: str
    board_code: str
    board_name: str
    avg_amt_20d: float
    rank_in_board: int


def _to_finite_float(value: Any) -> float:
    """转 float；缺失、非法或非有限值均回退 0.0。"""
    try:
        result = float(value)
    except (TypeError, ValueError):
        return 0.0
    return result if math.isfinite(result) else 0.0


def _row_avg_amt(row: Mapping[str, Any]) -> float:
    return _to_finite_float(row.get("avg_amt_20d"))


def _row_name(row: Mapping[str, Any], symbol: str) -> str:
    raw_name = row.get("name")
    if raw_name is None:
        return symbol
    name = str(raw_name).strip()
    return name or symbol


def _normalize_cooldown_symbols(
    cooldown_symbols: Optional[Iterable[str]],
) -> set[str]:
    """归一化冷却名单：去空白、非空、大小写一致并去重。"""
    normalized: set[str] = set()
    if cooldown_symbols is None:
        return normalized
    try:
        iterator = iter(cooldown_symbols)
    except TypeError:
        return normalized
    for raw in iterator:
        if raw is None:
            continue
        symbol = str(raw).strip()
        if symbol:
            normalized.add(symbol.upper())
    return normalized


def _board_picks(
    members: Sequence[Any],
    held_symbols: set[str],
    supply_stocks: Mapping[str, Mapping[str, Any]],
    cooldown_symbols: Optional[set[str]] = None,
    blocked_symbols: Optional[set[str]] = None,
) -> list[tuple[str, str, float]]:
    """返回该板块健康可交易成员，按 (-avg_amt_20d, code) 排序并截断 2 只。

    冷却/黑名单标的按归一化符号排除，且不占用 2 只名额。
    """
    cooldown = cooldown_symbols or set()
    blocked = blocked_symbols or set()
    picks: list[tuple[str, str, float]] = []
    for raw_code in members:
        code = str(raw_code).strip()
        normalized = code.upper()
        if (
            not code
            or code in held_symbols
            or normalized in cooldown
            or normalized in blocked
        ):
            continue
        row = supply_stocks.get(code)
        if not isinstance(row, Mapping):
            continue
        if row.get("is_healthy_tradeable") is not True:
            continue
        picks.append((code, _row_name(row, code), _row_avg_amt(row)))
    picks.sort(key=lambda item: (-item[2], item[0]))
    return picks[:2]


def _select_board_candidates(
    inputs: Phase2Inputs,
    held_symbols: set[str],
    max_new_positions: int,
    *,
    cooldown_symbols: Optional[Iterable[str]] = None,
    blocked_symbols: Optional[Iterable[str]] = None,
) -> list[Candidate]:
    """共享粗选核心：排序/主次轮交错/cap 截断；纯函数无 IO。"""
    if not inputs.actionable_boards:
        return []
    cap = max(0, int(max_new_positions))
    if cap == 0:
        return []

    cooldown = _normalize_cooldown_symbols(cooldown_symbols)
    blocked = _normalize_cooldown_symbols(blocked_symbols)
    board_picks: list[tuple[Any, list[tuple[str, str, float]]]] = []
    for board in inputs.actionable_boards:
        members = inputs.board_members.get(board.board_code, ())
        if not members:
            continue
        picks = _board_picks(
            members,
            held_symbols,
            inputs.supply_stocks,
            cooldown,
            blocked,
        )
        if picks:
            board_picks.append((board, picks))

    selected: list[Candidate] = []
    # 先每板块第 1 名，再每板块第 2 名；不足不补位。
    for rank_index in range(2):
        for board, picks in board_picks:
            if rank_index >= len(picks):
                continue
            if len(selected) >= cap:
                return selected
            symbol, name, avg_amt = picks[rank_index]
            selected.append(
                Candidate(
                    symbol=symbol,
                    name=name,
                    board_code=board.board_code,
                    board_name=board.board_name,
                    avg_amt_20d=avg_amt,
                    rank_in_board=rank_index + 1,
                )
            )
    return selected


def select_candidates(
    inputs: Phase2Inputs,
    held_symbols: set[str],
    buy_budget: float,
    max_new_positions: int = 3,
    *,
    cooldown_symbols: Optional[Iterable[str]] = None,
) -> list[Candidate]:
    """从可行板块中粗选新开仓候选；结果确定且不做任何 IO。

    ``cooldown_symbols`` / ``inputs.blocked_symbols`` 中的标的按归一化符号排除，
    且不占用 cap 名额。买入预算 <= 0 时返回空。
    """
    if buy_budget <= 0:
        return []
    return _select_board_candidates(
        inputs,
        held_symbols,
        max_new_positions,
        cooldown_symbols=cooldown_symbols,
        blocked_symbols=inputs.blocked_symbols,
    )


def select_watchlist_candidates(
    inputs: Phase2Inputs,
    held_symbols: set[str],
    max_new_positions: int = 3,
    *,
    cooldown_symbols: Optional[Iterable[str]] = None,
) -> list[Candidate]:
    """只读观察池粗选：忽略买入预算，仅用于满仓/预算为 0 时的展示。

    与 ``select_candidates`` 共享排序/过滤/cap 逻辑（含持仓、黑名单、冷却、
    健康可交易过滤），结果不得进入 allocation/trade_plans；纯函数无 IO。
    """
    return _select_board_candidates(
        inputs,
        held_symbols,
        max_new_positions,
        cooldown_symbols=cooldown_symbols,
        blocked_symbols=inputs.blocked_symbols,
    )


__all__ = ["Candidate", "select_candidates", "select_watchlist_candidates"]
