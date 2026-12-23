# -*- coding: utf-8 -*-
"""Node 4 v2.0：商品期货异动 → 板块供给冲击事件。

用同花顺期货热榜的当日涨跌，配合本地历史序列算出 5 日累计涨跌；超过阈值时
按 ``COMMODITY_BOARD_KEYWORDS`` 映射到 314 板块，产出 ``supply_shock`` 事件。
零 LLM：涨跌口径完全规则化，历史序列按根品种代码原子写盘（保留最近 60 个交易日）。

供数 fail-open：网络/文件异常返回空事件 + 状态，不阻断 GOT。
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Optional

import requests

from src.got.node4.lexicon import COMMODITY_BOARD_KEYWORDS

logger = logging.getLogger(__name__)

__all__ = [
    "fetch_commodity_quotes",
    "parse_futures_payload",
    "compute_weekly_change",
    "compute_window_change",
    "compute_commodity_windows",
    "normalize_commodity_history",
    "migrate_commodity_history_file",
    "build_commodity_events",
    "to_commodity_signals",
]

_FUTURES_URL = "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/future"
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://eq.10jqka.com.cn/",
    "Accept": "application/json, text/plain, */*",
}
_DEFAULT_HISTORY_PATH = "data/got_node4/commodity_history.json"
_HISTORY_MAX_DATES = 60
_WEEK_WINDOW = 5


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def _as_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if text:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
    return date.today()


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


def _parse_iso_date(value: Any) -> Optional[date]:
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


def _default_is_trading_day(day: date) -> bool:
    """周末硬跳过 + 真实 A 股交易日历；日历不可用/异常时 fail-open 视作交易日。"""
    if day.weekday() >= 5:
        return False
    try:
        from src.core.trading_calendar import is_market_open
    except Exception as exc:  # noqa: BLE001 — 日历不可用 fail-open
        logger.debug("[Node4/commodity] 交易日历不可用，按工作日放行: %s", exc)
        return True
    try:
        return bool(is_market_open("cn", day))
    except Exception as exc:  # noqa: BLE001 — 日历异常 fail-open
        logger.debug("[Node4/commodity] 交易日判断异常，按工作日放行: %s", exc)
        return True


def _to_int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _empty_feed_detail() -> dict[str, Any]:
    """结构化 feed_detail 缺省骨架（与 trace/meta 契约一致）。"""
    return {
        "raw_rows": 0,
        "valid_rows": 0,
        "null_count": 0,
        "exact_coverage": None,
        "root_coverage": None,
        "reason": None,
        "history_gap_days": None,
    }


def _write_detail(sink: Optional[dict], detail: Mapping[str, Any]) -> None:
    """原地填充调用方传入的 detail_sink（不传时保持旧调用行为）。"""
    if sink is None:
        return
    try:
        sink.clear()
        sink.update(detail)
    except Exception as exc:  # noqa: BLE001 — 诊断写入失败不阻断主流程
        logger.debug("[Node4/commodity] feed_detail 写入失败（已忽略）: %s", exc)


def _root_code(code: Any) -> str:
    """根品种代码：剥离尾部月份/连续合约数字（RB2410 -> RB，大小写不敏感）。"""
    text = str(code or "").strip().upper()
    root = re.sub(r"\d+$", "", text)
    return root or text


def _impact_level_for_change(change: Any) -> int:
    """商品异动影响等级（1~3）：|涨跌幅| <5%→1，5%~8%→2，>=8%→3。"""
    pct = abs(_finite(change) or 0.0)
    if pct >= 8.0:
        return 3
    if pct >= 5.0:
        return 2
    return 1


def _is_payload_null(detail: Mapping[str, Any]) -> bool:
    return (
        int(detail.get("raw_rows") or 0) > 0
        and int(detail.get("valid_rows") or 0) == 0
        and int(detail.get("null_count") or 0) > 0
    )


def _history_gap_checker() -> Any:
    """返回交易日判定器；交易日历不可用时返回 None（调用方回退自然日）。"""
    try:
        from src.core import trading_calendar
    except Exception:  # noqa: BLE001 — 日历不可用
        return None
    if not getattr(trading_calendar, "_XCALS_AVAILABLE", False):
        return None
    is_open = getattr(trading_calendar, "is_market_open", None)
    if not callable(is_open):
        return None

    def _check(day: date) -> bool:
        if day.weekday() >= 5:
            return False
        return bool(is_open("cn", day))

    return _check


def _history_gap_days(
    prev_day: date, current_day: date, checker: Any = None
) -> int:
    """最近历史日到当前日之间的缺口（交易日口径；日历不可用回退自然日）。

    只统计两端之间缺失的交易日（连续交易日缺口为 0）；回退自然日时同样只统计
    两端之间缺失的自然日。
    """
    if current_day <= prev_day:
        return 0
    natural_gap = max((current_day - prev_day).days - 1, 0)
    if checker is None:
        checker = _history_gap_checker()
    if checker is None:
        return natural_gap
    gap = 0
    cursor = prev_day + timedelta(days=1)
    while cursor < current_day:
        try:
            if checker(cursor):
                gap += 1
        except Exception as exc:  # noqa: BLE001 — 日历异常回退自然日
            logger.debug("[Node4/commodity] 缺口交易日计算异常，回退自然日: %s", exc)
            return natural_gap
        cursor += timedelta(days=1)
    return gap


# --------------------------------------------------------------------------- #
# 采集 / 解析
# --------------------------------------------------------------------------- #
def fetch_commodity_quotes(
    timeout: int = 10,
    detail_sink: Optional[dict] = None,
    *,
    diag: Optional[dict] = None,
) -> list[dict]:
    """拉取同花顺期货热榜；失败返回空列表，可选写入抓取诊断。"""
    sink = detail_sink if detail_sink is not None else diag
    if sink is not None:
        sink.update({
            "raw_rows": 0,
            "valid_rows": 0,
            "null_count": 0,
            "reason": None,
        })
    try:
        response = requests.get(_FUTURES_URL, headers=_HEADERS, timeout=timeout)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # noqa: BLE001 — 期货源失败不阻断 GOT
        logger.warning("[Node4/commodity] 期货行情拉取失败: %s", exc, exc_info=True)
        if sink is not None:
            sink["reason"] = "request_error"
        return []
    if isinstance(payload, Mapping) and payload.get("status_code") not in (0, None):
        logger.warning(
            "[Node4/commodity] 接口错误: %s", payload.get("status_msg", "unknown")
        )
        if sink is not None:
            sink["reason"] = "api_error"
        return []
    return parse_futures_payload(payload, detail_sink=sink)


def parse_futures_payload(
    payload: Any,
    detail_sink: Optional[dict] = None,
    *,
    diag: Optional[dict] = None,
) -> list[dict]:
    """``data.futures_list`` -> ``{name, code, change_pct, order}``。

    可选 ``detail_sink`` / ``diag`` 原地写入字段诊断：
    ``raw_rows / valid_rows / null_count / reason``（``payload_null`` 表示原始
    行存在但 ``rise_and_fall`` 全缺失/无效；``payload_empty`` 表示无原始行）。
    """
    sink = detail_sink if detail_sink is not None else diag
    raw_rows = 0
    valid_rows = 0
    null_count = 0
    quotes: list[dict] = []
    items: Optional[list] = None
    if isinstance(payload, Mapping):
        data = payload.get("data")
        if isinstance(data, Mapping):
            maybe_items = data.get("futures_list")
            if isinstance(maybe_items, list):
                items = maybe_items
    if items is not None:
        for item in items:
            raw_rows += 1
            if not isinstance(item, Mapping):
                null_count += 1
                continue
            change = _finite(item.get("rise_and_fall"))
            if change is None:
                null_count += 1
                continue
            name = str(item.get("name") or "").strip()
            code = str(item.get("code") or "").strip()
            if not name or not code:
                continue
            quotes.append({
                "name": name,
                "code": code,
                "change_pct": change,
                "order": _to_int(item.get("order")),
            })
            valid_rows += 1
    reason: Optional[str] = None
    if raw_rows == 0:
        reason = "payload_empty"
    elif valid_rows == 0 and null_count > 0:
        reason = "payload_null"
    elif valid_rows == 0:
        reason = "payload_invalid"
    if sink is not None:
        sink["raw_rows"] = raw_rows
        sink["valid_rows"] = valid_rows
        sink["null_count"] = null_count
        sink["reason"] = reason
    return quotes


# --------------------------------------------------------------------------- #
# 历史累计
# --------------------------------------------------------------------------- #
def compute_weekly_change(history: Mapping[str, Mapping], code: str) -> Optional[float]:
    """按最近 ≤5 个有该品种的交易日复合累计涨跌幅（%）。"""
    if not history or not code:
        return None
    root = _root_code(code)
    normalized = normalize_commodity_history(history)
    values: list[float] = []
    for _day, row in sorted(normalized.items(), key=lambda item: str(item[0])):
        if not isinstance(row, Mapping) or root not in row:
            continue
        pct = _finite(row.get(root))
        if pct is not None:
            values.append(pct)
    if not values:
        return None
    factor = 1.0
    for pct in values[-_WEEK_WINDOW:]:
        factor *= 1.0 + pct / 100.0
    return round((factor - 1.0) * 100.0, 4)


def normalize_commodity_history(history: Mapping[str, Mapping]) -> dict[str, dict[str, float]]:
    """归一化商品历史：按日把合约代码映射为根品种代码，幂等且确定性。

    同一根品种在同一天出现多个有限涨跌幅时，按原始代码排序后取算术均值
    （仅保留 4 位小数，与历史落盘精度一致）；无效/非有限值丢弃。
    """
    normalized: dict[str, dict[str, float]] = {}
    if not isinstance(history, Mapping):
        return normalized
    for day, row in history.items():
        if not isinstance(row, Mapping):
            continue
        grouped: dict[str, list[tuple[str, float]]] = {}
        for code, value in row.items():
            pct = _finite(value)
            if pct is None:
                continue
            grouped.setdefault(_root_code(code), []).append((str(code), pct))
        if not grouped:
            continue
        clean: dict[str, float] = {}
        for root in sorted(grouped):
            items = sorted(grouped[root], key=lambda item: item[0])
            if len(items) == 1:
                clean[root] = items[0][1]
            else:
                mean = sum(pct for _code, pct in items) / len(items)
                clean[root] = round(mean, 4)
        normalized[str(day)[:10]] = clean
    return dict(sorted(normalized.items()))


def _history_by_date(history: Mapping[str, Mapping]) -> dict[date, Mapping]:
    parsed: dict[date, Mapping] = {}
    if not isinstance(history, Mapping):
        return parsed
    for key, row in normalize_commodity_history(history).items():
        day = _parse_iso_date(key)
        if day is None or not isinstance(row, Mapping):
            continue
        parsed[day] = row
    return parsed


def _value_for_day(
    by_date: Mapping[date, Mapping], day: date, code: str
) -> Optional[float]:
    row = by_date.get(day)
    if not isinstance(row, Mapping):
        return None
    return _finite(row.get(_root_code(code)))


def _trading_sessions_ending(
    anchor: date, count: int, checker: Any
) -> Optional[list[date]]:
    """自 ``anchor`` 向前收集连续 ``count`` 个交易日（降序）；不足/锚点非交易日返回 None。"""
    if count <= 0:
        return None
    try:
        if not checker(anchor):
            return None
    except Exception:  # noqa: BLE001 — 注入判定异常按非交易日处理
        return None
    sessions = [anchor]
    cursor = anchor
    scanned = 0
    limit = count * 14 + 14
    while len(sessions) < count and scanned < limit:
        cursor -= timedelta(days=1)
        scanned += 1
        try:
            is_open = bool(checker(cursor))
        except Exception:  # noqa: BLE001
            is_open = False
        if is_open:
            sessions.append(cursor)
    if len(sessions) < count:
        return None
    return sessions


def compute_window_change(
    history: Mapping[str, Mapping],
    code: str,
    window_days: int,
    as_of: Any = None,
    *,
    is_trading_day: Any = None,
) -> Optional[float]:
    """固定 N 个连续交易日复合涨跌幅（%），截至 ``as_of``。

    - 锚点日为 ``as_of``（缺省取历史中最新日期），锚点必须是交易日且历史中存在有限值；
    - 向前逐交易日回溯（非交易日如周末/节假日不计入），任一所需交易日缺数据返回 None；
    - ``window_days=1`` 返回锚点当日涨跌幅。
    """
    if not history or not code:
        return None
    try:
        count = int(window_days)
    except (TypeError, ValueError):
        return None
    if count <= 0:
        return None
    root = _root_code(code)
    by_date = _history_by_date(history)
    if as_of is not None:
        anchor = _parse_iso_date(as_of)
    else:
        anchor = max(by_date) if by_date else None
    if anchor is None:
        return None
    checker = is_trading_day or _default_is_trading_day
    sessions = _trading_sessions_ending(anchor, count, checker)
    if not sessions:
        return None
    values: list[float] = []
    for day in reversed(sessions):  # 时间正序
        value = _value_for_day(by_date, day, root)
        if value is None:
            return None
        values.append(value)
    factor = 1.0
    for pct in values:
        factor *= 1.0 + pct / 100.0
    return round((factor - 1.0) * 100.0, 4)


def compute_commodity_windows(
    history: Mapping[str, Mapping],
    code: str,
    as_of: Any = None,
    *,
    is_trading_day: Any = None,
) -> dict:
    """返回 JSON 安全的固定窗口涨跌幅与连续交易日数。"""
    result: dict[str, Any] = {"1d": None, "3d": None, "5d": None, "continuous_days": 0}
    if not history or not code:
        return result
    root = _root_code(code)
    by_date = _history_by_date(history)
    if as_of is not None:
        anchor = _parse_iso_date(as_of)
    else:
        anchor = max(by_date) if by_date else None
    if anchor is None:
        return result
    checker = is_trading_day or _default_is_trading_day
    normalized_history = normalize_commodity_history(history)
    for count in (1, 3, 5):
        result[f"{count}d"] = compute_window_change(
            normalized_history, root, count, anchor, is_trading_day=checker
        )
    try:
        anchor_open = bool(checker(anchor))
    except Exception:  # noqa: BLE001
        anchor_open = False
    if not anchor_open or _value_for_day(by_date, anchor, root) is None:
        return result
    continuous = 0
    cursor = anchor
    scanned = 0
    limit = 5 * 14 + 14
    while continuous < _WEEK_WINDOW and scanned < limit:
        try:
            is_open = bool(checker(cursor))
        except Exception:  # noqa: BLE001
            is_open = False
        if is_open:
            if _value_for_day(by_date, cursor, root) is None:
                break
            continuous += 1
        cursor -= timedelta(days=1)
        scanned += 1
    result["continuous_days"] = continuous
    return result


def _load_history(path: Path) -> dict[str, dict[str, float]]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — 坏档按空历史重建
        logger.warning("[Node4/commodity] 历史序列损坏 %s: %s", path, exc)
        return {}
    if not isinstance(payload, Mapping):
        return {}
    history: dict[str, dict[str, float]] = {}
    for day, row in payload.items():
        if not isinstance(row, Mapping):
            continue
        clean = {str(code): value for code, value in row.items() if _finite(value) is not None}
        if clean:
            history[str(day)[:10]] = {code: float(value) for code, value in clean.items()}
    return normalize_commodity_history(history)


def _write_history(path: Path, history: Mapping[str, Mapping]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(history, ensure_ascii=False, sort_keys=True, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def migrate_commodity_history_file(path: str | Path) -> dict[str, int]:
    """原子迁移历史文件中的完整合约键为根品种键，幂等。

    Returns:
        ``{"changed_dates": int, "changed_contracts": int}``；已是根键时均为 0
        且不重写文件。文件缺失或损坏时返回 0（fail-open）。
    """
    stats = {"changed_dates": 0, "changed_contracts": 0}
    target = Path(path)
    if not target.exists():
        return stats
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — 坏档不覆盖
        logger.warning("[Node4/commodity] 历史迁移读取失败 %s: %s", target, exc)
        return stats
    if not isinstance(payload, Mapping):
        return stats
    changed_dates: set[str] = set()
    changed_contracts = 0
    for day, row in payload.items():
        if not isinstance(row, Mapping):
            continue
        for code, value in row.items():
            if _finite(value) is None or str(code) != _root_code(code):
                changed_contracts += 1
                changed_dates.add(str(day)[:10])
    if changed_contracts <= 0:
        return stats
    normalized = normalize_commodity_history(payload)
    _write_history(target, normalized)
    stats["changed_dates"] = len(changed_dates)
    stats["changed_contracts"] = changed_contracts
    return stats


# --------------------------------------------------------------------------- #
# 板块映射 / 事件构建
# --------------------------------------------------------------------------- #
def _resolve_commodity_board(name: str, vocab: Any) -> Any:
    """商品名 -> 板块条目：商品关键词 → 板块名/别名关键词 → 行业板块优先。"""
    if not name:
        return None
    entries = list(getattr(vocab, "entries", []) or [])
    for commodity, board_keywords in COMMODITY_BOARD_KEYWORDS.items():
        if commodity not in name and name not in commodity:
            continue
        for keyword in board_keywords or ():
            matches = [
                entry
                for entry in entries
                if keyword in str(getattr(entry, "name", "") or "")
                or any(keyword in str(alias) for alias in (getattr(entry, "aliases", []) or []))
            ]
            if not matches:
                continue
            industry = next(
                (entry for entry in matches if getattr(entry, "board_type", "") == "industry"),
                None,
            )
            return industry or matches[0]
    return None


def build_commodity_events(
    as_of: Any,
    vocab: Any,
    *,
    enabled: bool = True,
    threshold_pct: float = 3.0,
    history_path: str | Path | None = None,
    min_coverage: float = 0.8,
    detail_sink: Optional[dict] = None,
) -> tuple[list[dict], str]:
    """期货异动 → ``supply_shock`` 事件。

    覆盖度门禁：按**根品种代码**（剥离尾部月份数字，大小写不敏感）比较最近历史日
    与当日品种代码集合，``root_coverage = |根交集| / |前日根数|``（前日空集按 1.0）；
    同时保留精确合约覆盖率 ``exact_coverage`` 留痕。低于 ``min_coverage`` 时返回
    ``degraded`` 且不改写历史（防止稀疏快照污染序列）。

    全 null 处理：原始行 > 0 但 ``rise_and_fall`` 全缺失/无效时打独立 warning、
    自动重试 1 次；仍全 null 返回 ``degraded`` 且 detail ``reason="payload_null"``。

    事件窗口：1d/3d/5d 中仅取数据连续且 ``abs(change) >= threshold`` 的窗口，
    选 ``abs(change)`` 最大者；平绝对值按短窗口优先（1d → 3d → 5d）。

    ``detail_sink``：可选 dict，原地填充结构化 ``feed_detail``
    （``raw_rows / valid_rows / null_count / exact_coverage / root_coverage /
    reason / history_gap_days``）；不传时行为与旧版兼容。

    Returns:
        ``(events, status)``，status ∈ ``ok / empty / disabled / failed / degraded``。
    """
    detail = _empty_feed_detail()
    try:
        if not enabled:
            detail["reason"] = "disabled"
            return [], "disabled"
        threshold = _finite(threshold_pct)
        if threshold is None:
            threshold = 3.0
        min_cov = _finite(min_coverage)
        if min_cov is None:
            min_cov = 0.8
        as_of_date = _as_date(as_of)
        day = as_of_date.isoformat()
        path = Path(
            history_path
            or os.environ.get("GOT_NODE4_COMMODITY_HISTORY_PATH")
            or _DEFAULT_HISTORY_PATH
        )

        def _fetch_once() -> tuple[list[dict], dict[str, Any]]:
            fetch_diag: dict[str, Any] = {
                "raw_rows": 0,
                "valid_rows": 0,
                "null_count": 0,
                "reason": None,
            }
            try:
                try:
                    quotes_raw = fetch_commodity_quotes(detail_sink=fetch_diag)
                except TypeError as exc:
                    if "detail_sink" not in str(exc):
                        raise
                    quotes_raw = fetch_commodity_quotes()
            except Exception as exc:  # noqa: BLE001 — 期货源失败不阻断 GOT
                logger.warning(
                    "[Node4/commodity] 期货行情拉取失败（reason=request_error）: %s",
                    exc,
                    exc_info=True,
                )
                fetch_diag["reason"] = "request_error"
                return [], fetch_diag
            fetched = list(quotes_raw or [])
            if fetched:
                if not fetch_diag.get("raw_rows"):
                    fetch_diag["raw_rows"] = len(fetched)
                if not fetch_diag.get("valid_rows"):
                    fetch_diag["valid_rows"] = len(fetched)
                fetch_diag["null_count"] = int(fetch_diag.get("null_count") or 0)
                fetch_diag["reason"] = None
            elif fetch_diag.get("reason") is None:
                if int(fetch_diag.get("raw_rows") or 0) == 0:
                    fetch_diag["reason"] = "payload_empty"
                elif _is_payload_null(fetch_diag):
                    fetch_diag["reason"] = "payload_null"
                else:
                    fetch_diag["reason"] = "payload_invalid"
            return fetched, fetch_diag

        def _sync_fetch_detail(fetch_diag: Mapping[str, Any]) -> None:
            detail["raw_rows"] = int(fetch_diag.get("raw_rows") or 0)
            detail["valid_rows"] = int(fetch_diag.get("valid_rows") or 0)
            detail["null_count"] = int(fetch_diag.get("null_count") or 0)
            detail["reason"] = fetch_diag.get("reason")

        quotes, fetch_diag = _fetch_once()
        _sync_fetch_detail(fetch_diag)
        if not quotes:
            if _is_payload_null(fetch_diag):
                logger.warning(
                    "[Node4/commodity] 期货接口 rise_and_fall 全为空（raw_rows=%d, "
                    "valid_rows=%d, null_count=%d），自动重试 1 次",
                    detail["raw_rows"],
                    detail["valid_rows"],
                    detail["null_count"],
                )
                quotes, fetch_diag = _fetch_once()
                _sync_fetch_detail(fetch_diag)
                if not quotes:
                    if _is_payload_null(fetch_diag):
                        logger.warning(
                            "[Node4/commodity] 期货接口重试后 rise_and_fall 仍全为空"
                            "（raw_rows=%d, null_count=%d），返回 degraded(payload_null)",
                            detail["raw_rows"],
                            detail["null_count"],
                        )
                        detail["reason"] = "payload_null"
                        return [], "degraded"
                    detail["reason"] = str(fetch_diag.get("reason") or "payload_empty")
                    return [], "failed"
            else:
                detail["reason"] = str(fetch_diag.get("reason") or "payload_empty")
                return [], "failed"

        history = normalize_commodity_history(_load_history(path))
        all_quotes = list(quotes or [])
        primary_by_root: dict[str, dict] = {}
        for quote in all_quotes:
            root = _root_code(quote.get("code", ""))
            if not root:
                continue
            prior = primary_by_root.get(root)
            value = _finite(quote.get("change_pct")) or 0.0
            prior_value = abs(_finite(prior.get("change_pct")) or 0.0) if prior else -1.0
            if prior is None or abs(value) > prior_value:
                primary_by_root[root] = quote
        primary_quotes = list(primary_by_root.values())
        exact_coverage = 1.0
        root_coverage = 1.0
        history_gap_days: Optional[int] = None
        prior_dates = sorted(str(key) for key in history if str(key) < day)
        if prior_dates:
            prev_key = prior_dates[-1]
            prev_row = history.get(prev_key)
            prev_codes = set(prev_row.keys()) if isinstance(prev_row, Mapping) else set()
            if prev_codes:
                current_codes = {quote["code"] for quote in all_quotes}
                exact_coverage = len(prev_codes & current_codes) / len(prev_codes)
                prev_roots = {_root_code(code) for code in prev_codes}
                current_roots = {_root_code(code) for code in current_codes}
                root_coverage = (
                    len(prev_roots & current_roots) / len(prev_roots)
                    if prev_roots
                    else 1.0
                )
            prev_day = _parse_iso_date(prev_key)
            if prev_day is not None:
                history_gap_days = _history_gap_days(prev_day, as_of_date)
        detail["exact_coverage"] = exact_coverage
        detail["root_coverage"] = root_coverage
        detail["history_gap_days"] = history_gap_days
        if root_coverage < min_cov:
            logger.warning(
                "[Node4/commodity] 根品种覆盖度不足 %.2f < %.2f"
                "（exact_coverage=%.2f, %s），跳过当日写入",
                root_coverage,
                min_cov,
                exact_coverage,
                day,
            )
            detail["reason"] = "low_coverage"
            return [], "degraded"
        # 历史根品种落盘：同一 root 多合约取最大绝对变动主合约（确定性），
        # 事件生成同样只用主合约，避免同根多合约重复产事件。
        day_values: dict[str, float] = {}
        for quote in primary_quotes:
            root = _root_code(quote.get("code", ""))
            value = _finite(quote.get("change_pct"))
            if root and value is not None:
                day_values[root] = float(value)
        if day_values:
            history[day] = day_values
        history = dict(sorted(history.items())[-_HISTORY_MAX_DATES:])

        events: list[dict] = []
        for quote in primary_quotes:
            windows = compute_commodity_windows(
                history, _root_code(quote["code"]), as_of=day
            )
            window_changes = {
                "1d": windows.get("1d"),
                "3d": windows.get("3d"),
                "5d": windows.get("5d"),
            }
            window = 0
            change: Optional[float] = None
            for candidate_days in (1, 3, 5):
                candidate = windows.get(f"{candidate_days}d")
                if candidate is None or abs(candidate) < threshold:
                    continue
                if change is None or abs(candidate) > abs(change):
                    window = candidate_days
                    change = candidate
            if change is None:
                continue
            board = _resolve_commodity_board(quote["name"], vocab)
            if board is None:
                continue
            board_code = str(getattr(board, "code", "") or "")
            board_name = str(getattr(board, "name", "") or "")
            events.append({
                "event_id": f"n4c_{day}_{quote['code']}",
                "root_code": _root_code(quote["code"]),
                "board_codes": [board_code],
                "impact_level": _impact_level_for_change(change),
                "title": f"{quote['name']} {window}日累计{change:+.2f}%",
                "summary": (
                    f"{quote['name']}期货近{window}日累计{change:+.2f}%"
                    f"（阈值±{threshold:.1f}%），成本/供需传导至{board_name}"
                ),
                "board_code": board_code,
                "board_name": board_name,
                "event_bucket": "supply_shock",
                "direction": "positive" if change > 0 else "negative",
                "confidence": 0.7,
                "novelty": "first_seen",
                "lifecycle_state": "emerging",
                "ferment_days": 0,
                "propagation_path": f"期货周涨跌异动→成本/供需传导→{board_name}",
                "evidence_ids": [f"commodity:{quote['code']}:{day}"],
                "source_channel": "commodity_rule",
                "event_type": "commodity_move",
                "signal_bucket": "supply_shock",
                "window_days": window,
                "change_pct": change,
                "window_changes": window_changes,
                "continuous_days": windows.get("continuous_days", 0),
                "coverage": root_coverage,
                "exact_coverage": exact_coverage,
                "root_coverage": root_coverage,
                "as_of": day,
            })
        _write_history(path, history)
        events.sort(key=lambda item: (-abs(item["change_pct"]), item["event_id"]))
        logger.info(
            "[Node4/commodity] 期货异动事件: %d 条（阈值±%.1f%%，历史 %d 日）",
            len(events),
            threshold,
            len(history),
        )
        detail["reason"] = None
        return events, ("ok" if events else "empty")
    except Exception as exc:  # noqa: BLE001 — fail-open
        logger.warning("[Node4/commodity] 事件构建失败: %s", exc, exc_info=True)
        detail["reason"] = str(detail.get("reason") or "exception")
        return [], "failed"
    finally:
        _write_detail(detail_sink, detail)


_COMMODITY_SIGNAL_FIELDS = (
    "root_code",
    "board_codes",
    "impact_level",
    "direction",
    "confidence",
    "window_days",
    "change_pct",
    "window_changes",
    "continuous_days",
    "coverage",
    "as_of",
    "board_code",
    "board_name",
    "event_type",
)


def to_commodity_signals(events: Any) -> list[dict]:
    """商品事件 → 精简结构化信号 dict 列表（独立供数通道，不依赖文本通道）。"""
    return [
        {key: event.get(key) for key in _COMMODITY_SIGNAL_FIELDS}
        for event in (events or ())
        if isinstance(event, Mapping)
    ]
