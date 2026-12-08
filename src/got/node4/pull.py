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

from src.got.catalyst_config import GOT_NODE4_PULL_LOOKBACK_DAYS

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
    """挑出资金异动板块（相位 ≥ probing 或持仓资金告警命中）。

    排序按相位强度降序（climax > confirming > probing），同强度保持输入顺序；
    持仓告警板块若同时有相位读数则沿用相位强度，否则按 probing 级参与排序。
    """
    scores: dict[str, int] = {}
    states = _field(capital_ctx, "board_capital_state") or {}
    if isinstance(states, dict):
        for key, state in states.items():
            score = _capital_phase_score(state)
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
    return {
        "cluster_id": item.get("item_id"),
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
    }


def _set_meta(news_ctx: Any, payload: dict) -> None:
    meta = getattr(news_ctx, "node4_v2_meta", None)
    if isinstance(meta, dict):
        meta["pull"] = payload


def pull_for_capital_anomalies(
    news_ctx: Any,
    capital_ctx: Any,
    as_of: Any,
    max_boards: int = 10,
) -> dict:
    """为资金异动板块回拉近 N 日台账证据，写入 ``news_ctx.board_ledger_evidence``。

    Returns:
        ``{"boards": int, "evidence_rows": int, "status": "ok"|"empty"|"failed"}``
    """
    try:
        boards = detect_capital_anomaly_boards(capital_ctx, max_boards=max_boards)
        if not boards:
            _set_meta(news_ctx, {"boards": 0, "evidence_rows": 0, "status": "empty"})
            return {"boards": 0, "evidence_rows": 0, "status": "empty"}

        from src.got.node4.ledger import pull_ledger_for_boards

        ledger = pull_ledger_for_boards(
            boards, as_of, lookback_days=GOT_NODE4_PULL_LOOKBACK_DAYS,
        ) or {}

        evidence: dict[str, list[dict]] = {}
        total = 0
        for code in boards:
            bucket = ledger.get(code) or {}
            items = bucket.get("items") or []
            rows = [_evidence_row(item) for item in items if isinstance(item, dict)]
            if not rows:
                continue
            evidence[code] = rows
            total += len(rows)

        news_ctx.board_ledger_evidence = evidence
        summary = {
            "boards": len(boards),
            "evidence_rows": total,
            "status": "ok" if total else "empty",
        }
        _set_meta(news_ctx, summary)
        return summary
    except Exception as exc:  # noqa: BLE001 — 旁路供数，绝不阻断 GOT
        logger.warning("[Node4/pull] 资金异动板块台账回拉失败（fail-open）: %s", exc)
        try:
            _set_meta(news_ctx, {"boards": 0, "evidence_rows": 0, "status": "failed"})
        except Exception:  # noqa: BLE001
            pass
        return {"boards": 0, "evidence_rows": 0, "status": "failed"}
