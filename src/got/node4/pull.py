# -*- coding: utf-8 -*-
"""Node 4 v2.0：资金异动板块 → 台账历史证据回拉。

Node 3 的板块级资金状态机（``CapitalContext.board_capital_state``）给出
``probing/confirming/climax`` 相位，持仓资金告警另行给出关注板块。这些板块
在当日新闻里可能没有新提及，但台账（``node4_board_ledger``）里存在近 N 日的
历史提及记录——本模块把历史台账行转换成证据行，写入
``NewsContext.board_ledger_evidence``，供 Node 6 v5 防御中枢消费。

约束：

- 只写 ``board_ledger_evidence``，**绝不**合并进 ``board_news_evidence``；
- 证据行置信度封顶 0.6（历史台账不是当日新证据，不能压过当日抽取）；
- 全路径 fail-open：任何异常只 warning，返回零/空摘要，不阻断 GOT。
"""

from __future__ import annotations

import logging
from typing import Any

from src.got.catalyst_config import (
    GOT_NODE4_PULL_LOOKBACK_DAYS,
    GOT_NODE4_PULL_MAX_BOARDS,
)

logger = logging.getLogger(__name__)

#: 资金相位 → 异动强度（仅用于排序/截断，不进任何决策分数）。
_PHASE_SCORE = {"probing": 1, "confirming": 2, "climax": 3}

#: 历史台账证据行的置信度上限（当日抽取证据的置信度不封顶）。
_LEDGER_CONFIDENCE_CAP = 0.6


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """dict / Pydantic / 对象统一字段读取。"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _capital_phase_score(state: Any) -> int:
    phase = str(_field(state, "capital_phase") or "").strip().lower()
    return int(_PHASE_SCORE.get(phase, 0))


def _board_code_of(state: Any, fallback: Any) -> str:
    code = _field(state, "board_code")
    if not code and isinstance(fallback, str):
        code = fallback
    return str(code or "").strip()


def detect_capital_anomaly_boards(capital_ctx: Any, max_boards: int = 10) -> list[str]:
    """挑出资金异动板块（相位 ≥ probing、Layer3 派发背离或持仓资金告警命中）。

    排序按相位强度降序（climax > confirming > probing），同强度保持输入顺序；
    ``divergence_tag == "distributing"`` 的板块按 probing 级（1 分）参与排序；
    持仓告警板块若同时有相位读数则沿用相位强度，否则按 probing 级参与排序。
    """
    scores: dict[str, int] = {}
    states = _field(capital_ctx, "board_capital_state") or {}
    if isinstance(states, dict):
        for key, state in states.items():
            score = _capital_phase_score(state)
            if score <= 0:
                # 相位静默但 Layer3 背离标记为派发（拉高派发）同样视作异动。
                layer3 = _field(state, "layer3_netflow") or {}
                divergence = str(
                    _field(layer3, "divergence_tag") or ""
                ).strip().lower()
                if divergence == "distributing":
                    score = 1
            if score <= 0:
                continue
            code = _board_code_of(state, key)
            if not code:
                continue
            if score > scores.get(code, 0):
                scores[code] = score

    alerts = _field(capital_ctx, "holdings_capital_alerts") or []
    for alert in alerts:
        code = str(_field(alert, "board_code") or "").strip()
        if not code:
            continue
        scores.setdefault(code, 1)

    if not scores:
        return []
    ordered = sorted(scores.items(), key=lambda pair: -pair[1])
    limit = max(0, int(max_boards or 0))
    return [code for code, _ in ordered[:limit]]


def _evidence_row(item: dict) -> dict:
    """台账行 → 证据行（``board_ledger_evidence`` 行形状）。"""
    confidence = float(item.get("confidence") or 0.5)
    item_id = item.get("item_id")
    row = {
        "cluster_id": item_id,
        "title": item.get("title") or "",
        "direction": str(item.get("direction") or "neutral"),
        "impact": 1,
        "confidence": min(confidence, _LEDGER_CONFIDENCE_CAP),
        "relevance": "ledger_pull",
        "match_method": "board_ledger",
        "match_confidence": confidence,
        "reviewed": False,
        "summary": item.get("summary"),
        "event_kind": item.get("event_kind"),
        "mention_count": item.get("mention_count"),
        "source": "ledger_pull",
    }
    if item_id:
        # 供 Step 5 证据闭包直接引用；已带前缀的 item_id 不重复加前缀。
        evidence_id = str(item_id)
        row["evidence_id"] = (
            evidence_id
            if evidence_id.startswith("ledger:")
            else f"ledger:{evidence_id}"
        )
    return row


def _set_meta(news_ctx: Any, payload: dict) -> None:
    meta = getattr(news_ctx, "node4_v2_meta", None)
    if isinstance(meta, dict):
        meta["pull"] = payload


def _set_pull_pool_meta(news_ctx: Any, payload: dict) -> None:
    meta = getattr(news_ctx, "node4_v2_meta", None)
    if isinstance(meta, dict):
        meta["pull_pool"] = payload


def _resolve_max_boards(max_boards: int | None) -> int:
    """未显式指定时使用配置上限（``GOT_NODE4_PULL_MAX_BOARDS``）。"""
    value = GOT_NODE4_PULL_MAX_BOARDS if max_boards is None else max_boards
    return max(0, int(value or 0))


def _clean_board_codes(board_codes: Any, limit: int) -> list[str]:
    """去空、去重、保序并截断到 ``limit``。"""
    boards: list[str] = []
    try:
        if isinstance(board_codes, str):
            board_codes = [board_codes]
        for ref in board_codes or []:
            code = str(ref or "").strip()
            if not code or code in boards:
                continue
            boards.append(code)
    except Exception as exc:  # noqa: BLE001 — 旁路供数，输入异常按空处理
        logger.warning("[Node4/pull] 板块列表解析失败（fail-open）: %s", exc)
        return []
    return boards[:limit]


def _row_key(row: dict, board_code: str) -> tuple[str, str, str]:
    """去重键：``(board_code, cluster_id, title)``。"""
    return (
        str(row.get("board_code") or board_code),
        str(row.get("cluster_id") or ""),
        str(row.get("title") or ""),
    )


def _merge_ledger_evidence(
    news_ctx: Any, ledger: dict[str, Any], boards: list[str],
) -> tuple[int, int]:
    """把台账行转换为证据行并合并进 ``board_ledger_evidence``（不覆盖其他板块）。

    合并后按 ``(board_code, cluster_id, title)`` 去重（含已有行与本次拉取行），
    避免重复回拉灌入重复簇。Returns ``(新增行数, 去重丢弃行数)``。
    """
    existing = getattr(news_ctx, "board_ledger_evidence", None)
    merged: dict[str, list[dict]] = (
        {code: list(rows or []) for code, rows in existing.items()}
        if isinstance(existing, dict)
        else {}
    )
    seen: dict[str, set[tuple[str, str, str]]] = {
        code: {
            _row_key(row, code)
            for row in rows
            if isinstance(row, dict)
        }
        for code, rows in merged.items()
    }
    total = 0
    deduped = 0
    for code in boards:
        bucket = ledger.get(code) or {}
        items = bucket.get("items") or []
        board_seen = seen.setdefault(code, set())
        for item in items:
            if not isinstance(item, dict):
                continue
            row = _evidence_row(item)
            row["board_code"] = code
            key = _row_key(row, code)
            if key in board_seen:
                deduped += 1
                continue
            board_seen.add(key)
            merged.setdefault(code, []).append(row)
            total += 1
    news_ctx.board_ledger_evidence = merged
    return total, deduped


def _pull_summary(boards: int, evidence_rows: int, deduped: int = 0) -> dict:
    ledger_empty = bool(boards) and evidence_rows == 0
    return {
        "boards": boards,
        "evidence_rows": evidence_rows,
        "status": "ok" if evidence_rows else "empty",
        "ledger_empty": ledger_empty,
        "deduped": deduped,
    }


def pull_for_capital_anomalies(
    news_ctx: Any,
    capital_ctx: Any,
    as_of: Any,
    max_boards: int | None = None,
) -> dict:
    """为资金异动板块回拉近 N 日台账证据，写入 ``news_ctx.board_ledger_evidence``。

    Args:
        max_boards: 最多回拉的板块数；``None`` 时取
            :data:`src.got.catalyst_config.GOT_NODE4_PULL_MAX_BOARDS`。

    Returns:
        ``{"boards": int, "evidence_rows": int,
        "status": "ok"|"empty"|"failed", "ledger_empty": bool,
        "deduped": int}``
    """
    try:
        boards = detect_capital_anomaly_boards(
            capital_ctx, max_boards=_resolve_max_boards(max_boards),
        )
        if not boards:
            summary = _pull_summary(0, 0)
            _set_meta(news_ctx, summary)
            return summary

        from src.got.node4.ledger import pull_ledger_for_boards

        ledger = pull_ledger_for_boards(
            boards, as_of, lookback_days=GOT_NODE4_PULL_LOOKBACK_DAYS,
        ) or {}

        total, deduped = _merge_ledger_evidence(news_ctx, ledger, boards)
        summary = _pull_summary(len(boards), total, deduped)
        _set_meta(news_ctx, summary)
        return summary
    except Exception as exc:  # noqa: BLE001 — 旁路供数，绝不阻断 GOT
        logger.warning("[Node4/pull] 资金异动板块台账回拉失败（fail-open）: %s", exc)
        summary = {
            "boards": 0,
            "evidence_rows": 0,
            "status": "failed",
            "ledger_empty": False,
            "deduped": 0,
        }
        try:
            _set_meta(news_ctx, summary)
        except Exception:  # noqa: BLE001
            pass
        return summary


def pull_for_boards(
    news_ctx: Any,
    board_codes: Any,
    as_of: Any,
    max_boards: int | None = None,
) -> dict:
    """按显式板块列表回拉台账证据（Node 4 v2.0 选股池/触发板块用）。

    去重、保序并截断到 ``max_boards``（``None`` 时取配置上限），回拉行经
    ``_evidence_row`` 转换后合并进 ``news_ctx.board_ledger_evidence``；摘要写入
    ``news_ctx.node4_v2_meta["pull_pool"]``。台账 0 行是正常 ``empty``，不抛异常。

    Returns:
        ``{"boards": int, "evidence_rows": int,
        "status": "ok"|"empty"|"failed", "ledger_empty": bool,
        "deduped": int}``
    """
    try:
        limit = _resolve_max_boards(max_boards)
        boards = _clean_board_codes(board_codes, limit)
        if not boards:
            summary = _pull_summary(0, 0)
            _set_pull_pool_meta(news_ctx, summary)
            return summary

        from src.got.node4.ledger import pull_ledger_for_boards

        ledger = pull_ledger_for_boards(
            boards, as_of, lookback_days=GOT_NODE4_PULL_LOOKBACK_DAYS,
        ) or {}

        total, deduped = _merge_ledger_evidence(news_ctx, ledger, boards)
        summary = _pull_summary(len(boards), total, deduped)
        _set_pull_pool_meta(news_ctx, summary)
        return summary
    except Exception as exc:  # noqa: BLE001 — 旁路供数，绝不阻断 GOT
        logger.warning("[Node4/pull] 板块台账回拉失败（fail-open）: %s", exc)
        summary = {
            "boards": 0,
            "evidence_rows": 0,
            "status": "failed",
            "ledger_empty": False,
            "deduped": 0,
        }
        try:
            _set_pull_pool_meta(news_ctx, summary)
        except Exception:  # noqa: BLE001
            pass
        return summary
