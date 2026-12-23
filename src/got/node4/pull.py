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
- 全路径 fail-open：任何异常只 warning，返回零/空摘要，不阻断 GOT；
- 本模块零行情 IO：不导入/不调用行情拉取器，板块区间超额与 ``priced_in``
  仅消费调用方显式注入的 ``return_provider``。
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Optional

from src.got.catalyst_config import (
    GOT_NODE4_PULL_LOOKBACK_DAYS,
    GOT_NODE4_PULL_MAX_BOARDS,
)
from src.got.node4.announcements import is_negative_announcement_title
from src.got.node4.lexicon import is_macro_digest_title
from src.got.news_retrieval import normalize_title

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


def _parse_date_value(value: Any) -> Optional[date]:
    """把 date / datetime / ISO 字符串规整成 date；无法解析返回 None。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if len(text) >= 10:
            try:
                return date.fromisoformat(text[:10])
            except ValueError:
                return None
    return None


def _trading_days_between(start: date, end: date) -> int:
    """严格晚于 ``start`` 且不晚于 ``end`` 的交易日数（start 不计、end 计）。

    使用真实交易日历并叠加周末硬约束；日历不可用/异常时 fail-open 回退自然日。
    """
    if end <= start:
        return 0
    calendar_days = (end - start).days
    try:
        from src.core.trading_calendar import is_market_open
    except Exception as exc:  # noqa: BLE001 — 日历不可用降级自然日
        logger.debug("[Node4/pull] 交易日历不可用，降级为自然日: %s", exc)
        return calendar_days
    try:
        counted = 0
        cursor = start + timedelta(days=1)
        while cursor <= end:
            if cursor.weekday() < 5 and bool(is_market_open("cn", cursor)):
                counted += 1
            cursor += timedelta(days=1)
        return counted
    except Exception as exc:  # noqa: BLE001 — 计数失败降级自然日
        logger.debug("[Node4/pull] 交易日计数失败，降级为自然日: %s", exc)
        return calendar_days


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


def _impact_from_confidence(confidence: float) -> int:
    """置信度 → impact 分级（与 ``pipeline._evidence_impact`` 同口径）。"""
    if confidence >= 0.8:
        return 3
    if confidence >= 0.7:
        return 2
    return 1


def _parse_sources_seen(value: Any) -> list[str]:
    """``sources_seen``（JSON 字符串 / 列表）→ 去空字符串列表。"""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            value = json.loads(text)
        except (TypeError, ValueError):
            return [text]
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, (list, tuple, set)):
        return [
            str(entry).strip()
            for entry in value
            if str(entry or "").strip()
        ]
    return []


def _evidence_row(
    item: dict,
    *,
    as_of: Any = None,
    return_data: Any = None,
) -> dict:
    """台账行 → 证据行（``board_ledger_evidence`` 行形状）。

    台账行若带有效 ``first_seen`` / ``first_seen_date``，追加首见日期、交易日
    年龄、板块区间/基准/超额收益与 ``priced_in`` 标记；缺失首见日期时保持旧形状。
    """
    confidence = float(item.get("confidence") or 0.5)
    item_id = item.get("item_id")
    title = item.get("title") or ""
    macro_digest = bool(
        item.get("content_tag") == "macro_digest"
        or is_macro_digest_title(title)
    )
    row = {
        "cluster_id": item.get("cluster_id") or item_id,
        "title": title,
        "direction": str(item.get("direction") or "neutral"),
        "macro_digest": macro_digest,
        "impact": _impact_from_confidence(confidence),
        "confidence": min(confidence, _LEDGER_CONFIDENCE_CAP),
        "relevance": "ledger_pull",
        "match_method": "board_ledger",
        "match_confidence": confidence,
        "reviewed": False,
        "summary": item.get("summary"),
        "event_kind": item.get("event_kind"),
        "mention_count": item.get("mention_count"),
        "sources_seen": _parse_sources_seen(item.get("sources_seen")),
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
    first_seen_day = _parse_date_value(
        item.get("first_seen") or item.get("first_seen_date")
    )
    if first_seen_day is not None:
        row["first_seen_date"] = first_seen_day.isoformat()
        as_of_day = _parse_date_value(as_of)
        trading_days = (
            _trading_days_between(first_seen_day, as_of_day)
            if as_of_day is not None
            else None
        )
        row["trading_days_since_first_seen"] = trading_days
        data = return_data if isinstance(return_data, dict) else {}
        sector_return = data.get("sector_return_pct")
        benchmark_return = data.get("benchmark_return_pct")
        excess_return = data.get(
            "excess_return_pct", data.get("sector_excess_return_pct")
        )
        row["sector_return_pct"] = sector_return
        row["benchmark_return_pct"] = benchmark_return
        row["sector_excess_return_pct"] = excess_return
        if (
            trading_days is not None
            and isinstance(excess_return, (int, float))
            and not isinstance(excess_return, bool)
        ):
            row["priced_in"] = bool(
                trading_days >= 3 and float(excess_return) >= 8.0
            )
        else:
            row["priced_in"] = None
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


def _canonical_token(row: dict) -> str:
    """复用 Node 6 的 canonical token 归一化（延迟导入避免模块级耦合）。"""
    try:
        from src.got.node6.v5_defensive import _canonical_event_token
    except Exception:  # noqa: BLE001 — 极端导入失败时退回原始标识
        token = str(
            row.get("cluster_id")
            or row.get("item_id")
            or row.get("event_id")
            or ""
        )
        return token.strip()
    return str(_canonical_event_token(row) or "").strip()


def _row_key(row: dict, board_code: str) -> tuple[str, str, str]:
    """去重键：``(board_code, direction, normalize_title)``。

    同标题但 ``news:llm_extracted:*`` / ``evt:ev:*`` 双 cluster_id 的台账行
    会折叠到同一键；方向不同不合并。标题缺失时退化用 canonical token。
    """
    code = str(row.get("board_code") or board_code)
    direction = str(row.get("direction") or "neutral").strip().lower()
    norm_title = normalize_title(str(row.get("title") or ""))
    if not norm_title:
        norm_title = _canonical_token(row)
    return (code, direction or "neutral", norm_title)


def _row_completeness(row: dict) -> int:
    """字段非空计数：用于同标题折叠时保留信息更完整的一行。"""
    count = 0
    for value in row.values():
        if value is None:
            continue
        if isinstance(value, str):
            if value.strip():
                count += 1
        elif isinstance(value, (list, tuple, dict, set)):
            if value:
                count += 1
        else:
            count += 1
    return count


def _cluster_id_of(row: dict) -> str:
    return str(
        row.get("cluster_id")
        or row.get("item_id")
        or row.get("event_id")
        or ""
    )


def _cluster_preference(row: dict) -> int:
    """并列完整性时的来源偏好：``evt:ev:*`` > 其他 > ``news:llm_extracted:*``。"""
    cluster_id = _cluster_id_of(row)
    if cluster_id.startswith("evt:ev:"):
        return 2
    if cluster_id.startswith("news:llm_extracted:"):
        return 0
    return 1


def _should_replace_evidence(new_row: dict, old_row: dict) -> bool:
    """新行是否应替换已保留的同键行（字段更完整；并列时优先 evt:ev:*）。"""
    new_score = _row_completeness(new_row)
    old_score = _row_completeness(old_row)
    if new_score != old_score:
        return new_score > old_score
    return _cluster_preference(new_row) > _cluster_preference(old_row)


def _is_macro_excluded_item(
    item: dict,
    exclude_cluster_ids: set[str],
    exclude_normalized_titles: set[str],
) -> bool:
    """宏观-only 排除：标记行 / 新 ``cls:`` 簇 ID / 旧行归一化标题。"""
    if item.get("is_macro_only"):
        return True
    if exclude_cluster_ids:
        cluster_id = str(
            item.get("cluster_id") or item.get("item_id") or ""
        ).strip()
        if cluster_id and cluster_id in exclude_cluster_ids:
            return True
    if exclude_normalized_titles:
        norm_title = normalize_title(str(item.get("title") or ""))
        if norm_title and norm_title in exclude_normalized_titles:
            return True
    return False


def _is_exempted_announcement_item(item: dict) -> bool:
    """读端防御：公告负面旧误标行且标题已被否定句式豁免时跳过。"""
    kind = str(item.get("event_kind") or "").strip().lower()
    if kind not in ("announcement", "announcements", "ann"):
        return False
    direction = str(item.get("direction") or "").strip().lower()
    if direction != "negative":
        return False
    return not is_negative_announcement_title(str(item.get("title") or ""))


def _merge_ledger_evidence(
    news_ctx: Any,
    ledger: dict[str, Any],
    boards: list[str],
    *,
    as_of: Any = None,
    return_provider: Any = None,
    exclude_cluster_ids: Iterable[str] = (),
    exclude_normalized_titles: Iterable[str] = (),
) -> tuple[int, int, int]:
    """把台账行转换为证据行并合并进 ``board_ledger_evidence``（不覆盖其他板块）。

    合并后按 ``(board_code, direction, normalize_title)`` 折叠同标题双行
    （含已有行与本次拉取行），保留字段更完整的一行，并列时优先 ``evt:ev:*``；
    避免 ``news:llm_extracted:*`` / ``evt:ev:*`` 双 cluster_id 重复灌入。
    宏观/大盘综述等 ``macro_digest`` 行只计不合并（归档事实不动，消费侧屏蔽）。
    Returns ``(新增行数, 去重丢弃行数, 噪声过滤行数)``。

    ``return_provider(board_code, start_date, end_date)`` 须由调用方显式注入
    （本模块不主动拉取任何行情）；未注入时区间收益与 ``priced_in`` 保持 None，
    仅保留首见日期/交易日年龄。结果按板块+首见日缓存。
    """
    existing = getattr(news_ctx, "board_ledger_evidence", None)
    merged: dict[str, list[Any]] = (
        {code: list(rows or []) for code, rows in existing.items()}
        if isinstance(existing, dict)
        else {}
    )
    as_of_day = _parse_date_value(as_of)
    provider = return_provider
    return_cache: dict[tuple[str, str], Optional[dict]] = {}

    def _lookup_returns(board_code: str, first_seen_day: date) -> Optional[dict]:
        if as_of_day is None or provider is None:
            return None
        cache_key = (board_code, first_seen_day.isoformat())
        if cache_key in return_cache:
            return return_cache[cache_key]
        try:
            data = provider(board_code, first_seen_day, as_of_day)
        except Exception as exc:  # noqa: BLE001 — 收益供数 fail-open
            logger.warning(
                "[Node4/pull] 板块 %s 区间收益获取失败（fail-open）: %s",
                board_code, exc,
            )
            data = None
        if not isinstance(data, dict):
            data = None
        return_cache[cache_key] = data
        return data

    excluded_ids = {
        str(value).strip()
        for value in (exclude_cluster_ids or ())
        if str(value or "").strip()
    }
    excluded_titles = {
        str(value).strip()
        for value in (exclude_normalized_titles or ())
        if str(value or "").strip()
    }
    total = 0
    deduped = 0
    macro_digest_filtered = 0
    for code in boards:
        bucket = ledger.get(code) or {}
        items = bucket.get("items") or []
        board_rows: list[Any] = list(merged.get(code) or [])
        board_index: dict[tuple[str, str, str], int] = {}
        compacted: list[Any] = []
        for row in board_rows:
            if not isinstance(row, dict):
                compacted.append(row)
                continue
            key = _row_key(row, code)
            existing_idx = board_index.get(key)
            if existing_idx is not None:
                if _should_replace_evidence(row, compacted[existing_idx]):
                    compacted[existing_idx] = row
                continue
            board_index[key] = len(compacted)
            compacted.append(row)
        board_rows = compacted
        for item in items:
            if not isinstance(item, dict):
                continue
            if _is_macro_excluded_item(item, excluded_ids, excluded_titles):
                continue
            if _is_exempted_announcement_item(item):
                continue
            if (
                item.get("content_tag") == "macro_digest"
                or is_macro_digest_title(item.get("title") or "")
            ):
                macro_digest_filtered += 1
                continue
            first_seen_day = _parse_date_value(
                item.get("first_seen") or item.get("first_seen_date")
            )
            return_data = (
                _lookup_returns(code, first_seen_day)
                if first_seen_day is not None
                else None
            )
            row = _evidence_row(
                item, as_of=as_of_day, return_data=return_data,
            )
            if row.get("macro_digest"):
                macro_digest_filtered += 1
                continue
            row["board_code"] = code
            key = _row_key(row, code)
            existing_idx = board_index.get(key)
            if existing_idx is not None:
                deduped += 1
                if _should_replace_evidence(row, board_rows[existing_idx]):
                    board_rows[existing_idx] = row
                continue
            board_index[key] = len(board_rows)
            board_rows.append(row)
            total += 1
        if board_rows or code in merged:
            merged[code] = board_rows
    news_ctx.board_ledger_evidence = merged
    return total, deduped, macro_digest_filtered


def _pull_summary(
    boards: int,
    evidence_rows: int,
    deduped: int = 0,
    macro_digest_filtered: int = 0,
) -> dict:
    ledger_empty = bool(boards) and evidence_rows == 0
    return {
        "boards": boards,
        "evidence_rows": evidence_rows,
        "status": "ok" if evidence_rows else "empty",
        "ledger_empty": ledger_empty,
        "deduped": deduped,
        "macro_digest_filtered": macro_digest_filtered,
    }


def pull_for_capital_anomalies(
    news_ctx: Any,
    capital_ctx: Any,
    as_of: Any,
    max_boards: int | None = None,
    *,
    return_provider: Any = None,
    exclude_cluster_ids: Iterable[str] = (),
    exclude_normalized_titles: Iterable[str] = (),
) -> dict:
    """为资金异动板块回拉近 N 日台账证据，写入 ``news_ctx.board_ledger_evidence``。

    Args:
        max_boards: 最多回拉的板块数；``None`` 时取
            :data:`src.got.catalyst_config.GOT_NODE4_PULL_MAX_BOARDS`。

    Returns:
        ``{"boards": int, "evidence_rows": int,
        "status": "ok"|"empty"|"failed", "ledger_empty": bool,
        "deduped": int, "macro_digest_filtered": int}``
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

        total, deduped, macro_digest_filtered = _merge_ledger_evidence(
            news_ctx, ledger, boards,
            as_of=as_of, return_provider=return_provider,
            exclude_cluster_ids=exclude_cluster_ids,
            exclude_normalized_titles=exclude_normalized_titles,
        )
        summary = _pull_summary(
            len(boards), total, deduped, macro_digest_filtered,
        )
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
            "macro_digest_filtered": 0,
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
    *,
    return_provider: Any = None,
    exclude_cluster_ids: Iterable[str] = (),
    exclude_normalized_titles: Iterable[str] = (),
) -> dict:
    """按显式板块列表回拉台账证据（Node 4 v2.0 选股池/触发板块用）。

    去重、保序并截断到 ``max_boards``（``None`` 时取配置上限），回拉行经
    ``_evidence_row`` 转换后合并进 ``news_ctx.board_ledger_evidence``；摘要写入
    ``news_ctx.node4_v2_meta["pull_pool"]``。台账 0 行是正常 ``empty``，不抛异常。

    Returns:
        ``{"boards": int, "evidence_rows": int,
        "status": "ok"|"empty"|"failed", "ledger_empty": bool,
        "deduped": int, "macro_digest_filtered": int}``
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

        total, deduped, macro_digest_filtered = _merge_ledger_evidence(
            news_ctx, ledger, boards,
            as_of=as_of, return_provider=return_provider,
            exclude_cluster_ids=exclude_cluster_ids,
            exclude_normalized_titles=exclude_normalized_titles,
        )
        summary = _pull_summary(
            len(boards), total, deduped, macro_digest_filtered,
        )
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
            "macro_digest_filtered": 0,
        }
        try:
            _set_pull_pool_meta(news_ctx, summary)
        except Exception:  # noqa: BLE001
            pass
        return summary
