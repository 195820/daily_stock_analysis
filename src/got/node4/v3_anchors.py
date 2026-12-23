# -*- coding: utf-8 -*-
"""Node 4 v3.0 Phase 3 anchors：慢变量潜伏池 + 商品期货交叉快照。

两个锚均为只读旁路（写入 ``node4_v3_trace.json``），fail-open：
- ``update_slow_burn_radar`` / ``backfill_slow_burn_rows``：
  ``relevance_tier == "indirect_1hop"`` 的簇进入 ``node4_slow_burn_state``，
  冷启动 14 个交易日后转 ``active`` 并输出 14 日台账提及回归斜率；
- ``build_commodity_snapshot``：
  根品种 1D/5D/20D 累计涨跌 + 5D 滚动收益 20 日标准差（``min_periods=10``），
  5D 涨幅 > 2σ 且无当日对应新闻时产出 ``commodity_driven_alert``，
  反查最近 30 天同向台账 / 慢变量条目。
"""

from __future__ import annotations

import json
import logging
import os
import statistics
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from sqlalchemy import select

from src.got.node4.commodity import (
    compute_window_change,
    normalize_commodity_history,
)
from src.got.node4.lexicon import COMMODITY_BOARD_KEYWORDS
from src.storage import (
    DatabaseManager,
    Node4BoardLedgerRecord,
    Node4SlowBurnStateRecord,
)

logger = logging.getLogger(__name__)

__all__ = [
    "update_slow_burn_radar",
    "backfill_slow_burn_rows",
    "build_commodity_snapshot",
]

_INDIRECT_TIER = "indirect_1hop"
_ACTIVE_MIN_TRADING_DAYS = 14
_SLOPE_SESSIONS = 14
_LOOKBACK_DAYS = 30
_MATCH_LIMIT = 10
_ALERT_SIGMA_MULTIPLE = 2.0
_SIGMA_WINDOW = 20
_SIGMA_MIN_PERIODS = 10
_ROLLING_RETURN_WINDOW = 5
_DEFAULT_HISTORY_PATH = "data/got_node4/commodity_history.json"
_COMMODITY_SOURCE = "node4:commodity_history"

# 期货根品种代码 → 大宗商品中文标签（COMMODITY_BOARD_KEYWORDS 的键）。
_COMMODITY_CODE_LABELS: dict[str, str] = {
    "RB": "螺纹钢",
    "HC": "螺纹钢",
    "I": "铁矿石",
    "CU": "铜",
    "AL": "铝",
    "AO": "铝",
    "ZN": "锌",
    "NI": "镍",
    "AU": "黄金",
    "AG": "白银",
    "SC": "原油",
    "FU": "原油",
    "LU": "原油",
    "RU": "橡胶",
    "NR": "橡胶",
    "BR": "橡胶",
    "LH": "生猪",
    "JM": "焦煤",
    "J": "焦煤",
    "MA": "甲醇",
    "SA": "纯碱",
    "C": "玉米",
    "A": "大豆",
    "M": "豆粕",
    "P": "棕榈油",
    "SR": "白糖",
    "CF": "棉花",
    "WH": "小麦",
    "LC": "碳酸锂",
    "PS": "多晶硅",
    "SI": "多晶硅",
    "UR": "尿素",
    "SP": "纸浆",
    "V": "PVC",
}


# --------------------------------------------------------------------------- #
# 通用工具
# --------------------------------------------------------------------------- #
def _finite(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out or out in (float("inf"), float("-inf")):
        return None
    return out


def _parse_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def _as_of_date(value: Any) -> date:
    parsed = _parse_date(value)
    return parsed or date.today()


def _as_str(value: Any, limit: Optional[int] = None) -> str:
    text = str(value or "").strip()
    if limit is not None:
        text = text[:limit]
    return text


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _get(row: Any, *keys: str, default: Any = None) -> Any:
    if row is None:
        return default
    if isinstance(row, Mapping):
        for key in keys:
            if key in row and row[key] is not None:
                return row[key]
        return default
    for key in keys:
        value = getattr(row, key, None)
        if value is not None:
            return value
    return default


def _as_list(value: Any) -> list[str]:
    """列表 / JSON 列表字符串 / 单个标量 → 去重保序字符串列表。"""
    if value is None:
        return []
    items: Iterable[Any]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except Exception:  # noqa: BLE001 — 坏 JSON 按标量处理
                parsed = None
            if isinstance(parsed, list):
                items = parsed
            else:
                items = [text]
        elif "," in text:
            items = [part.strip() for part in text.split(",")]
        else:
            items = [text]
    elif isinstance(value, (list, tuple, set, frozenset)):
        items = value
    else:
        items = [value]
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = _as_str(item)
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def _merge_lists(*values: Any) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for value in values:
        for item in _as_list(value):
            if item in seen:
                continue
            seen.add(item)
            merged.append(item)
    return merged


def _json_list(value: Any, *, sort: bool = False) -> str:
    items = _as_list(value)
    if sort:
        items = sorted(items)
    return json.dumps(items, ensure_ascii=False)


def _is_trading_day(day: date) -> bool:
    """A 股交易日；周末硬跳过，日历不可用/异常时按工作日 fail-open。"""
    if day.weekday() >= 5:
        return False
    try:
        from src.core.trading_calendar import is_market_open
    except Exception:  # noqa: BLE001 — 日历不可用回退工作日
        return True
    try:
        return bool(is_market_open("cn", day))
    except Exception:  # noqa: BLE001 — 日历异常回退工作日
        return True


def _observed_trading_days(first_day: date, as_of: date) -> int:
    if first_day > as_of:
        return 0
    count = 0
    cursor = first_day
    while cursor <= as_of:
        try:
            if _is_trading_day(cursor):
                count += 1
        except Exception:  # noqa: BLE001
            if cursor.weekday() < 5:
                count += 1
        cursor += timedelta(days=1)
    return count


def _last_trading_days(as_of: date, count: int) -> list[date]:
    days: list[date] = []
    cursor = as_of
    scanned = 0
    limit = max(count * 10 + 30, 60)
    while len(days) < count and scanned < limit:
        try:
            is_open = bool(_is_trading_day(cursor))
        except Exception:  # noqa: BLE001
            is_open = cursor.weekday() < 5
        if is_open:
            days.append(cursor)
        cursor -= timedelta(days=1)
        scanned += 1
    days.reverse()
    return days


@contextmanager
def _session_ctx(session: Any):
    if session is not None:
        try:
            yield session
            try:
                session.flush()
            except Exception:  # noqa: BLE001
                pass
        finally:
            pass
        return
    manager = DatabaseManager.get_instance()
    with manager.session_scope() as managed:
        yield managed


# --------------------------------------------------------------------------- #
# 慢变量潜伏池
# --------------------------------------------------------------------------- #
def _radar_row(
    *,
    cluster_id: str,
    title: Optional[str],
    status: str,
    observed_trading_days: int,
    slope_14d: Optional[float],
    board_codes: Any,
    mention_count: int,
    sources_seen: Any,
    backfilled: bool,
) -> dict[str, Any]:
    return {
        "cluster_id": cluster_id,
        "title": title,
        "status": status,
        "observed_trading_days": int(observed_trading_days),
        "slope_14d": slope_14d,
        "board_codes": _as_list(board_codes),
        "mention_count": int(mention_count),
        "sources_seen": _as_list(sources_seen),
        "backfilled": bool(backfilled),
    }


def _coalesce_indirect_events(events: Iterable[Any]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for event in events or ():
        if event is None:
            continue
        tier = _as_str(_get(event, "relevance_tier")).lower()
        if tier != _INDIRECT_TIER:
            continue
        cluster_id = _as_str(_get(event, "cluster_id"), 64)
        if not cluster_id:
            continue
        bucket = grouped.setdefault(
            cluster_id,
            {
                "title": None,
                "board_codes": [],
                "sources_seen": [],
                "evidence_ids": [],
                "mention_count": 0,
            },
        )
        title = _as_str(_get(event, "title"))
        if title and not bucket["title"]:
            bucket["title"] = title
        boards = _as_list(_get(event, "board_codes"))
        single_board = _as_str(_get(event, "board_code"), 16)
        if single_board:
            boards.append(single_board)
        bucket["board_codes"] = _merge_lists(bucket["board_codes"], boards)
        sources = _as_list(_get(event, "sources_seen"))
        source = _as_str(_get(event, "source"))
        if source:
            sources.append(source)
        bucket["sources_seen"] = _merge_lists(bucket["sources_seen"], sources)
        evidence = _as_list(_get(event, "evidence_ids"))
        single_evidence = _as_str(_get(event, "evidence_id"))
        if single_evidence:
            evidence.append(single_evidence)
        bucket["evidence_ids"] = _merge_lists(bucket["evidence_ids"], evidence)
        raw_mentions = _get(event, "mention_count")
        mentions = _as_int(raw_mentions, 1)
        if mentions < 1:
            mentions = 1
        bucket["mention_count"] += mentions
    return grouped


def _slopes_for_clusters(
    session: Any, cluster_ids: list[str], as_of: date
) -> dict[str, Optional[float]]:
    if not cluster_ids:
        return {}
    sessions = _last_trading_days(as_of, _SLOPE_SESSIONS)
    if len(sessions) < _SLOPE_SESSIONS:
        return {cluster_id: None for cluster_id in cluster_ids}
    start, end = sessions[0], sessions[-1]
    rows = []
    try:
        rows = session.execute(
            select(
                Node4BoardLedgerRecord.cluster_id,
                Node4BoardLedgerRecord.last_seen_date,
                Node4BoardLedgerRecord.mention_count,
            ).where(
                Node4BoardLedgerRecord.cluster_id.in_(cluster_ids),
                Node4BoardLedgerRecord.last_seen_date >= start,
                Node4BoardLedgerRecord.last_seen_date <= end,
            )
        ).all()
    except Exception as exc:  # noqa: BLE001 — 斜率查询 fail-open
        logger.debug("[Node4/v3_anchors] 慢变量斜率台账查询失败: %s", exc)
        return {cluster_id: None for cluster_id in cluster_ids}

    daily_counts: dict[str, dict[date, float]] = {
        cluster_id: {day: 0.0 for day in sessions} for cluster_id in cluster_ids
    }
    seen_rows: set[str] = set()
    for cluster_id, seen_day, mention_count in rows:
        cid = _as_str(cluster_id)
        day = _parse_date(seen_day)
        if cid not in daily_counts or day not in daily_counts[cid]:
            continue
        weight = _as_int(mention_count, 1)
        if weight < 1:
            weight = 1
        daily_counts[cid][day] += float(weight)
        seen_rows.add(cid)

    xs = list(range(len(sessions)))
    x_bar = sum(xs) / len(xs)
    denom = sum((x - x_bar) ** 2 for x in xs)
    out: dict[str, Optional[float]] = {}
    for cluster_id in cluster_ids:
        if cluster_id not in seen_rows or denom <= 0:
            out[cluster_id] = None
            continue
        ys = [daily_counts[cluster_id][day] for day in sessions]
        y_bar = sum(ys) / len(ys)
        slope = sum((x - x_bar) * (y - y_bar) for x, y in zip(xs, ys)) / denom
        out[cluster_id] = round(slope, 6)
    return out


def update_slow_burn_radar(
    events: Iterable[Any],
    *,
    as_of: Any,
    session: Any = None,
) -> list[dict[str, Any]]:
    """把 ``indirect_1hop`` 簇写入/更新慢变量潜伏池并返回雷达行。"""
    as_of_day = _as_of_date(as_of)
    as_of_iso = as_of_day.isoformat()
    grouped = _coalesce_indirect_events(events)
    if not grouped:
        return []

    try:
        with _session_ctx(session) as db_session:
            existing_map: dict[str, Node4SlowBurnStateRecord] = {}
            try:
                existing_rows = db_session.execute(
                    select(Node4SlowBurnStateRecord).where(
                        Node4SlowBurnStateRecord.cluster_id.in_(list(grouped))
                    )
                ).scalars().all()
                existing_map = {
                    _as_str(record.cluster_id): record for record in existing_rows
                }
            except Exception as exc:  # noqa: BLE001
                logger.debug("[Node4/v3_anchors] 慢变量状态查询失败: %s", exc)

            records: dict[str, Node4SlowBurnStateRecord] = {}
            active_ids: list[str] = []
            for cluster_id, payload in grouped.items():
                record = existing_map.get(cluster_id)
                backfilled = bool(record.backfilled) if record is not None else False
                if record is None:
                    record = Node4SlowBurnStateRecord(
                        cluster_id=cluster_id,
                        title=payload.get("title"),
                        board_code=(
                            payload["board_codes"][0]
                            if payload.get("board_codes")
                            else None
                        ),
                        board_codes=_json_list(payload.get("board_codes")),
                        status="warming_up",
                        first_seen_date=as_of_iso,
                        last_seen_date=as_of_iso,
                        mention_count=_as_int(payload.get("mention_count"), 1) or 1,
                        sources_seen=_json_list(payload.get("sources_seen"), sort=True),
                        slope_14d=None,
                        observed_trading_days=1,
                        backfilled=False,
                        evidence_ids=_json_list(payload.get("evidence_ids"), sort=True),
                    )
                    db_session.add(record)
                else:
                    first_seen_text = _as_str(record.first_seen_date)
                    if not first_seen_text:
                        record.first_seen_date = as_of_iso
                        first_day = as_of_day
                    else:
                        first_day = _parse_date(first_seen_text) or as_of_day
                    observed = max(
                        _observed_trading_days(first_day, as_of_day),
                        _as_int(record.observed_trading_days),
                    )
                    if observed < 1:
                        observed = 1
                    record.title = payload.get("title") or record.title
                    merged_boards = _merge_lists(
                        record.board_codes, payload.get("board_codes")
                    )
                    record.board_codes = _json_list(merged_boards)
                    if not _as_str(record.board_code) and merged_boards:
                        record.board_code = merged_boards[0]
                    record.sources_seen = _json_list(
                        _merge_lists(
                            record.sources_seen, payload.get("sources_seen")
                        ),
                        sort=True,
                    )
                    record.evidence_ids = _json_list(
                        _merge_lists(
                            record.evidence_ids, payload.get("evidence_ids")
                        ),
                        sort=True,
                    )
                    record.mention_count = _as_int(record.mention_count) + max(
                        1, _as_int(payload.get("mention_count"), 1)
                    )
                    record.observed_trading_days = observed
                    if observed >= _ACTIVE_MIN_TRADING_DAYS:
                        record.status = "active"
                        active_ids.append(cluster_id)
                    else:
                        record.status = "warming_up"
                        record.slope_14d = None
                    last_seen = _as_str(record.last_seen_date)
                    record.last_seen_date = (
                        as_of_iso if not last_seen or as_of_iso > last_seen else last_seen
                    )
                    record.backfilled = backfilled
                records[cluster_id] = record

            slopes = _slopes_for_clusters(db_session, active_ids, as_of_day)
            for cluster_id in active_ids:
                record = records[cluster_id]
                record.slope_14d = slopes.get(cluster_id)

            try:
                db_session.flush()
            except Exception:  # noqa: BLE001
                pass
            rows = [
                _radar_row(
                    cluster_id=cluster_id,
                    title=record.title,
                    status=_as_str(record.status) or "warming_up",
                    observed_trading_days=_as_int(record.observed_trading_days),
                    slope_14d=_finite(record.slope_14d),
                    board_codes=record.board_codes,
                    mention_count=_as_int(record.mention_count),
                    sources_seen=record.sources_seen,
                    backfilled=bool(record.backfilled),
                )
                for cluster_id, record in records.items()
            ]
    except Exception as exc:  # noqa: BLE001 — 慢变量旁路 fail-open
        logger.warning("[Node4/v3_anchors] 慢变量更新失败（fail-open）: %s", exc)
        return []
    rows.sort(key=lambda row: row["cluster_id"])
    return rows


def backfill_slow_burn_rows(
    clusters_or_rows: Iterable[Any],
    *,
    as_of: Any,
    session: Any = None,
) -> list[dict[str, Any]]:
    """离线 30d 台账重聚类回填：``backfilled=True``，按交易日数定状态。"""
    as_of_day = _as_of_date(as_of)
    as_of_iso = as_of_day.isoformat()
    prepared: dict[str, dict[str, Any]] = {}
    try:
        if isinstance(clusters_or_rows, Mapping):
            source_rows: list[Any] = []
            for key, value in clusters_or_rows.items():
                if isinstance(value, Mapping):
                    item = dict(value)
                    item.setdefault("cluster_id", key)
                else:
                    item = {"cluster_id": key}
                source_rows.append(item)
        else:
            source_rows = list(clusters_or_rows or ())
        for row in source_rows:
            if row is None:
                continue
            cluster_id = _as_str(_get(row, "cluster_id", "id"), 64)
            if not cluster_id:
                continue
            title = _as_str(_get(row, "title")) or None
            boards = _as_list(_get(row, "board_codes"))
            single_board = _as_str(_get(row, "board_code"), 16)
            if single_board:
                boards = _merge_lists(boards, [single_board])
            first_seen = _parse_date(
                _get(row, "first_seen_date", "first_seen")
            )
            last_seen = _parse_date(
                _get(row, "last_seen_date", "last_seen")
            )
            observed_raw = _get(row, "observed_trading_days")
            explicit_observed = _as_int(observed_raw, -1)
            if explicit_observed >= 0:
                observed = explicit_observed
            elif first_seen is not None:
                observed = _observed_trading_days(first_seen, as_of_day)
            else:
                observed = 0
            status = "active" if observed >= _ACTIVE_MIN_TRADING_DAYS else "warming_up"
            slope = None
            if status == "active":
                slope = _finite(_get(row, "slope_14d"))
            mention_count = _as_int(_get(row, "mention_count"), 1)
            if mention_count < 1:
                mention_count = 1
            first_iso = first_seen.isoformat() if first_seen else as_of_iso
            last_iso = last_seen.isoformat() if last_seen else as_of_iso
            if last_iso < first_iso:
                last_iso = first_iso
            prepared[cluster_id] = {
                "cluster_id": cluster_id,
                "title": title,
                "board_codes": boards,
                "board_code": boards[0] if boards else None,
                "first_seen_date": first_iso,
                "last_seen_date": last_iso,
                "observed_trading_days": observed,
                "status": status,
                "slope_14d": slope,
                "mention_count": mention_count,
                "sources_seen": _as_list(_get(row, "sources_seen")),
                "evidence_ids": _as_list(_get(row, "evidence_ids")),
                "backfilled": True,
            }
    except Exception as exc:  # noqa: BLE001 — 输入损坏 fail-open
        logger.warning("[Node4/v3_anchors] 慢变量回填输入解析失败（fail-open）: %s", exc)
        return []

    if not prepared:
        return []

    def _prepared_row(item: Mapping[str, Any]) -> dict[str, Any]:
        return _radar_row(
            cluster_id=item["cluster_id"],
            title=item.get("title"),
            status=item["status"],
            observed_trading_days=item["observed_trading_days"],
            slope_14d=item.get("slope_14d"),
            board_codes=item.get("board_codes"),
            mention_count=item["mention_count"],
            sources_seen=item.get("sources_seen"),
            backfilled=True,
        )

    rows = [_prepared_row(prepared[cid]) for cid in sorted(prepared)]
    try:
        with _session_ctx(session) as db_session:
            existing_map: dict[str, Node4SlowBurnStateRecord] = {}
            try:
                existing_rows = db_session.execute(
                    select(Node4SlowBurnStateRecord).where(
                        Node4SlowBurnStateRecord.cluster_id.in_(list(prepared))
                    )
                ).scalars().all()
                existing_map = {
                    _as_str(record.cluster_id): record for record in existing_rows
                }
            except Exception as exc:  # noqa: BLE001
                logger.debug("[Node4/v3_anchors] 回填查询失败: %s", exc)

            for cluster_id in sorted(prepared):
                item = prepared[cluster_id]
                record = existing_map.get(cluster_id)
                if record is None:
                    record = Node4SlowBurnStateRecord(cluster_id=cluster_id)
                    db_session.add(record)
                record.title = item.get("title")
                record.board_code = item.get("board_code")
                record.board_codes = _json_list(item.get("board_codes"))
                record.status = item["status"]
                record.first_seen_date = item["first_seen_date"]
                record.last_seen_date = item["last_seen_date"]
                record.mention_count = item["mention_count"]
                record.sources_seen = _json_list(
                    item.get("sources_seen"), sort=True
                )
                record.evidence_ids = _json_list(
                    item.get("evidence_ids"), sort=True
                )
                record.slope_14d = item.get("slope_14d")
                record.observed_trading_days = item["observed_trading_days"]
                record.backfilled = True
            try:
                db_session.flush()
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001 — DB 不可用仍返回确定性结果
        logger.warning("[Node4/v3_anchors] 慢变量回填落库失败（fail-open）: %s", exc)
    return rows


# --------------------------------------------------------------------------- #
# 商品期货交叉快照
# --------------------------------------------------------------------------- #
def _label_for_root(root: str) -> Optional[str]:
    upper = _as_str(root).upper()
    if not upper:
        return None
    label = _COMMODITY_CODE_LABELS.get(upper)
    if label:
        return label
    for key in COMMODITY_BOARD_KEYWORDS:
        if key.upper() == upper:
            return key
    return None


def _entry_aliases(entry: Any) -> list[str]:
    aliases = getattr(entry, "aliases", ()) or ()
    if isinstance(aliases, str):
        return [aliases]
    try:
        return [str(alias) for alias in aliases if str(alias).strip()]
    except TypeError:
        return []


def _resolve_root_boards(
    root: str, vocab: Any
) -> tuple[Optional[str], list[str], list[str], list[Any]]:
    """根品种 → (商品标签, board_codes, board_names, vocab entries)（best-effort）。"""
    label = _label_for_root(root)
    keywords = list(COMMODITY_BOARD_KEYWORDS.get(label or "", []) or [])
    entries_out: list[Any] = []
    codes: list[str] = []
    names: list[str] = []
    seen_codes: set[str] = set()
    if vocab is not None:
        all_entries = list(getattr(vocab, "entries", []) or [])
        resolver = getattr(vocab, "resolve", None)

        def _add(entry: Any) -> None:
            if entry is None:
                return
            code = _as_str(getattr(entry, "code", ""))
            if not code or code in seen_codes:
                return
            seen_codes.add(code)
            entries_out.append(entry)
            codes.append(code)
            names.append(_as_str(getattr(entry, "name", "")) or code)

        for keyword in keywords:
            found = None
            if callable(resolver):
                try:
                    found = resolver(keyword)
                except Exception:  # noqa: BLE001
                    found = None
            if found is None:
                matches = [
                    entry
                    for entry in all_entries
                    if keyword in _as_str(getattr(entry, "name", ""))
                    or any(
                        keyword in alias for alias in _entry_aliases(entry)
                    )
                ]
                if matches:
                    found = next(
                        (
                            entry
                            for entry in matches
                            if _as_str(getattr(entry, "board_type", ""))
                            == "industry"
                        ),
                        matches[0],
                    )
            _add(found)
        if not entries_out and label and callable(resolver):
            try:
                _add(resolver(label))
            except Exception:  # noqa: BLE001
                pass
    return label, codes, names, entries_out


def _load_history_file(path: Path) -> tuple[dict[str, dict[str, float]], Optional[str]]:
    if not path.exists():
        return {}, "missing"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — 坏档 fail-open
        logger.warning("[Node4/v3_anchors] 商品历史损坏 %s: %s", path, exc)
        return {}, "corrupt"
    if not isinstance(payload, Mapping):
        return {}, "corrupt"
    if not payload:
        return {}, "empty"
    try:
        normalized = normalize_commodity_history(payload)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Node4/v3_anchors] 商品历史归一化失败 %s: %s", path, exc)
        return {}, "corrupt"
    if not normalized:
        return {}, "corrupt"
    return normalized, None


def _compound_pct_raw(values: list[float]) -> float:
    factor = 1.0
    for pct in values:
        factor *= 1.0 + pct / 100.0
    return (factor - 1.0) * 100.0


def _sigma_n_for_root(
    observations: list[tuple[date, float]], as_of: date
) -> Optional[float]:
    """5D 滚动收益的最近 20 个观测标准差（样本 std，min_periods=10）。"""
    values = [pct for day, pct in observations if day <= as_of]
    if len(values) < _ROLLING_RETURN_WINDOW + _SIGMA_MIN_PERIODS - 1:
        return None
    returns: list[float] = []
    for idx in range(_ROLLING_RETURN_WINDOW - 1, len(values)):
        window = values[idx - _ROLLING_RETURN_WINDOW + 1 : idx + 1]
        returns.append(_compound_pct_raw(window))
    recent = returns[-_SIGMA_WINDOW:]
    if len(recent) < _SIGMA_MIN_PERIODS:
        return None
    try:
        sigma = statistics.stdev(recent)
    except (statistics.StatisticsError, ValueError):
        return None
    if sigma != sigma or sigma in (float("inf"), float("-inf")):
        return None
    return round(float(sigma), 6)


def _row_date(row: Any, *keys: str) -> Optional[date]:
    return _parse_date(_get(row, *keys))


def _normalize_direction(value: Any) -> str:
    text = _as_str(value).lower()
    if text in {"positive", "pos", "up", "rise", "bullish", "利好"}:
        return "positive"
    if text in {"negative", "neg", "down", "fall", "bearish", "利空"}:
        return "negative"
    return text


def _row_board_codes(row: Any) -> list[str]:
    boards = _as_list(_get(row, "board_codes"))
    single = _as_str(_get(row, "board_code"), 16)
    if single:
        boards = _merge_lists(boards, [single])
    return boards


def _row_text(row: Any) -> str:
    parts: list[str] = []
    for key in ("title", "board_name", "summary", "trigger_terms"):
        value = _get(row, key)
        if value is not None:
            parts.append(str(value))
    return " ".join(parts)


def _contains_any(text: str, needles: Iterable[str]) -> bool:
    folded = text.casefold()
    for needle in needles:
        token = _as_str(needle).casefold()
        if token and token in folded:
            return True
    return False


def _row_matches_commodity(
    row: Any,
    board_codes: set[str],
    label: Optional[str],
    keywords: list[str],
) -> bool:
    row_boards = set(_row_board_codes(row))
    if board_codes and row_boards & board_codes:
        return True
    needles = [token for token in [label, *keywords] if token]
    if not needles:
        return False
    return _contains_any(_row_text(row), needles)


def _same_day_news_suppresses(
    *,
    as_of_day: date,
    label: Optional[str],
    board_codes: list[str],
    board_names: list[str],
    keywords: list[str],
    board_ledger_rows: list[Any],
    news_titles: Iterable[Any],
) -> bool:
    news_needles = [token for token in [label, *board_names] if token]
    for item in news_titles or ():
        if isinstance(item, Mapping):
            text = " ".join(
                str(item.get(key) or "")
                for key in ("title", "text", "content", "summary")
            )
        else:
            text = str(item or "")
        if news_needles and _contains_any(text, news_needles):
            return True
    board_set = set(board_codes)
    for row in board_ledger_rows:
        seen_day = _row_date(row, "last_seen_date", "last_seen")
        if seen_day != as_of_day:
            continue
        if _row_matches_commodity(row, board_set, label, keywords):
            return True
    return False


def _ledger_match_view(row: Any) -> dict[str, Any]:
    day = _row_date(row, "last_seen_date", "last_seen")
    return {
        "item_id": _as_str(_get(row, "item_id")) or None,
        "cluster_id": _as_str(_get(row, "cluster_id")) or None,
        "board_code": _as_str(_get(row, "board_code"), 16) or None,
        "board_name": _as_str(_get(row, "board_name")) or None,
        "title": _as_str(_get(row, "title")) or None,
        "direction": _normalize_direction(_get(row, "direction")) or None,
        "last_seen_date": day.isoformat() if day else None,
        "mention_count": _as_int(_get(row, "mention_count"), 1),
        "source": _as_str(_get(row, "source")) or None,
    }


def _slow_burn_match_view(row: Any) -> dict[str, Any]:
    day = _row_date(row, "last_seen_date", "last_seen")
    return {
        "cluster_id": _as_str(_get(row, "cluster_id")) or None,
        "title": _as_str(_get(row, "title")) or None,
        "board_codes": _row_board_codes(row),
        "status": _as_str(_get(row, "status")) or None,
        "direction": _normalize_direction(_get(row, "direction")) or None,
        "last_seen_date": day.isoformat() if day else None,
        "mention_count": _as_int(_get(row, "mention_count"), 0),
    }


def _reverse_lookup(
    rows: Iterable[Any],
    *,
    as_of_day: date,
    expected_direction: str,
    board_codes: set[str],
    label: Optional[str],
    keywords: list[str],
    view_builder: Any,
) -> list[dict[str, Any]]:
    cutoff = as_of_day - timedelta(days=_LOOKBACK_DAYS)
    matches: list[tuple[str, str, Any]] = []
    for row in rows or ():
        seen_day = _row_date(row, "last_seen_date", "last_seen")
        if seen_day is None or seen_day < cutoff or seen_day > as_of_day:
            continue
        direction = _normalize_direction(_get(row, "direction"))
        if direction != expected_direction:
            continue
        if not _row_matches_commodity(row, board_codes, label, keywords):
            continue
        key_id = (
            _as_str(_get(row, "cluster_id"))
            or _as_str(_get(row, "item_id"))
            or _as_str(_get(row, "title"))
        )
        matches.append((seen_day.isoformat(), key_id, row))
    matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [view_builder(row) for _day, _key, row in matches[:_MATCH_LIMIT]]


def build_commodity_snapshot(
    as_of: Any,
    vocab: Any = None,
    *,
    history_path: Any = None,
    board_ledger_rows: Optional[Iterable[Any]] = None,
    slow_burn_rows: Optional[Iterable[Any]] = None,
    news_titles: Optional[Iterable[Any]] = None,
) -> dict[str, Any]:
    """构建商品期货交叉锚快照（fail-open，不抛异常）。"""
    as_of_day = _as_of_date(as_of)
    as_of_iso = as_of_day.isoformat()
    path = Path(
        history_path
        or os.environ.get("GOT_NODE4_COMMODITY_HISTORY_PATH")
        or _DEFAULT_HISTORY_PATH
    )
    result: dict[str, Any] = {
        "as_of": as_of_iso,
        "status": "degraded",
        "history_dates": [],
        "commodities": {},
        "alerts": [],
        "coverage": {"commodities_with_sigma": 0, "total": 0},
        "source": _COMMODITY_SOURCE,
    }
    try:
        history, reason = _load_history_file(path)
        if reason is not None or not history:
            logger.warning(
                "[Node4/v3_anchors] 商品历史不可用（fail-open，reason=%s）: %s",
                reason or "empty",
                path,
            )
            return result

        date_keys = sorted(history.keys())
        result["history_dates"] = date_keys
        result["status"] = "ok"

        ledger_rows = list(board_ledger_rows or ())
        slow_rows = list(slow_burn_rows or ())
        if isinstance(news_titles, str):
            news_items: Any = [news_titles]
        else:
            news_items = news_titles or ()

        roots: set[str] = set()
        observations_by_root: dict[str, list[tuple[date, float]]] = {}
        for day_key in date_keys:
            day = _parse_date(day_key)
            row = history.get(day_key)
            if day is None or not isinstance(row, Mapping):
                continue
            for root, value in row.items():
                pct = _finite(value)
                if pct is None:
                    continue
                root_text = _as_str(root).upper()
                if not root_text:
                    continue
                roots.add(root_text)
                observations_by_root.setdefault(root_text, []).append((day, pct))

        commodities: dict[str, dict[str, Any]] = {}
        alerts: list[dict[str, Any]] = []
        with_sigma = 0

        for root in sorted(roots):
            observations = sorted(observations_by_root.get(root, []), key=lambda x: x[0])
            label, board_codes, board_names, _entries = _resolve_root_boards(
                root, vocab
            )
            keywords = list(COMMODITY_BOARD_KEYWORDS.get(label or "", []) or [])
            change_1d = compute_window_change(
                history, root, 1, as_of_day, is_trading_day=_is_trading_day
            )
            change_5d = compute_window_change(
                history, root, 5, as_of_day, is_trading_day=_is_trading_day
            )
            change_20d = compute_window_change(
                history, root, 20, as_of_day, is_trading_day=_is_trading_day
            )
            sigma_n = _sigma_n_for_root(observations, as_of_day)
            if sigma_n is not None:
                with_sigma += 1

            alert_hit = (
                change_5d is not None
                and sigma_n is not None
                and sigma_n > 0
                and change_5d > _ALERT_SIGMA_MULTIPLE * sigma_n
            )
            suppressed = False
            if alert_hit and change_5d is not None and change_5d > 0:
                suppressed = _same_day_news_suppresses(
                    as_of_day=as_of_day,
                    label=label,
                    board_codes=board_codes,
                    board_names=board_names,
                    keywords=keywords,
                    board_ledger_rows=ledger_rows,
                    news_titles=news_items,
                )
            triggered = bool(alert_hit and not suppressed)
            commodity_row = {
                "commodity": label or root,
                "board_codes": board_codes,
                "board_names": board_names,
                "change_pct_1d": change_1d,
                "change_pct_5d": change_5d,
                "change_pct_20d": change_20d,
                "sigma_n": sigma_n,
                "commodity_driven_alert": triggered,
            }
            commodities[root] = commodity_row

            if triggered:
                expected_direction = (
                    "negative" if (change_5d or 0.0) < 0 else "positive"
                )
                board_set = set(board_codes)
                ledger_matches = _reverse_lookup(
                    ledger_rows,
                    as_of_day=as_of_day,
                    expected_direction=expected_direction,
                    board_codes=board_set,
                    label=label,
                    keywords=keywords,
                    view_builder=_ledger_match_view,
                )
                slow_matches = _reverse_lookup(
                    slow_rows,
                    as_of_day=as_of_day,
                    expected_direction=expected_direction,
                    board_codes=board_set,
                    label=label,
                    keywords=keywords,
                    view_builder=_slow_burn_match_view,
                )
                alerts.append(
                    {
                        "type": "commodity_driven_alert",
                        "root": root,
                        "commodity": label or root,
                        "board_codes": board_codes,
                        "direction": expected_direction,
                        "change_pct_1d": change_1d,
                        "change_pct_5d": change_5d,
                        "change_pct_20d": change_20d,
                        "sigma_n": sigma_n,
                        "threshold": round(
                            _ALERT_SIGMA_MULTIPLE * sigma_n, 6
                        )
                        if sigma_n is not None
                        else None,
                        "ledger_matches": ledger_matches,
                        "slow_burn_matches": slow_matches,
                    }
                )

        result["commodities"] = commodities
        result["alerts"] = alerts
        result["coverage"] = {
            "commodities_with_sigma": with_sigma,
            "total": len(commodities),
        }
        return result
    except Exception as exc:  # noqa: BLE001 — 旁路快照 fail-open
        logger.warning("[Node4/v3_anchors] 商品快照构建失败（fail-open）: %s", exc)
        result["status"] = "degraded"
        result["commodities"] = {}
        result["alerts"] = []
        result["coverage"] = {"commodities_with_sigma": 0, "total": 0}
        return result
