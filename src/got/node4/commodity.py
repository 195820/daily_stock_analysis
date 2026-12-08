# -*- coding: utf-8 -*-
"""Node 4 v2.0：商品期货异动 → 板块供给冲击事件。

用同花顺期货热榜的当日涨跌，配合本地历史序列算出 5 日累计涨跌；超过阈值时
按 ``COMMODITY_BOARD_KEYWORDS`` 映射到 314 板块，产出 ``supply_shock`` 事件。
零 LLM：涨跌口径完全规则化，历史序列原子写盘（保留最近 10 个交易日）。

供数 fail-open：网络/文件异常返回空事件 + 状态，不阻断 GOT。
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any, Mapping, Optional

import requests

from src.got.node4.lexicon import COMMODITY_BOARD_KEYWORDS

logger = logging.getLogger(__name__)

__all__ = [
    "fetch_commodity_quotes",
    "parse_futures_payload",
    "compute_weekly_change",
    "build_commodity_events",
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
_HISTORY_MAX_DATES = 10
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


def _to_int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


# --------------------------------------------------------------------------- #
# 采集 / 解析
# --------------------------------------------------------------------------- #
def fetch_commodity_quotes(timeout: int = 10) -> list[dict]:
    """拉取同花顺期货热榜；失败返回空列表。"""
    try:
        response = requests.get(_FUTURES_URL, headers=_HEADERS, timeout=timeout)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # noqa: BLE001 — 期货源失败不阻断 GOT
        logger.warning("[Node4/commodity] 期货行情拉取失败: %s", exc)
        return []
    if isinstance(payload, Mapping) and payload.get("status_code") not in (0, None):
        logger.warning("[Node4/commodity] 接口错误: %s", payload.get("status_msg", "unknown"))
        return []
    return parse_futures_payload(payload)


def parse_futures_payload(payload: Any) -> list[dict]:
    """``data.futures_list`` -> ``{name, code, change_pct, order}``。"""
    if not isinstance(payload, Mapping):
        return []
    data = payload.get("data")
    if not isinstance(data, Mapping):
        return []
    items = data.get("futures_list")
    if not isinstance(items, list):
        return []
    quotes: list[dict] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "").strip()
        code = str(item.get("code") or "").strip()
        change = _finite(item.get("rise_and_fall"))
        if not name or not code or change is None:
            continue
        quotes.append({
            "name": name,
            "code": code,
            "change_pct": change,
            "order": _to_int(item.get("order")),
        })
    return quotes


# --------------------------------------------------------------------------- #
# 历史累计
# --------------------------------------------------------------------------- #
def compute_weekly_change(history: Mapping[str, Mapping], code: str) -> Optional[float]:
    """按最近 ≤5 个有该品种的交易日复合累计涨跌幅（%）。"""
    if not history or not code:
        return None
    values: list[float] = []
    for _day, row in sorted(history.items(), key=lambda item: str(item[0])):
        if not isinstance(row, Mapping) or code not in row:
            continue
        pct = _finite(row.get(code))
        if pct is not None:
            values.append(pct)
    if not values:
        return None
    factor = 1.0
    for pct in values[-_WEEK_WINDOW:]:
        factor *= 1.0 + pct / 100.0
    return round((factor - 1.0) * 100.0, 4)


def _window_days(history: Mapping[str, Mapping], code: str) -> int:
    return min(
        _WEEK_WINDOW,
        sum(1 for row in history.values() if isinstance(row, Mapping) and code in row),
    )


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
    return history


def _write_history(path: Path, history: Mapping[str, Mapping]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(history, ensure_ascii=False, sort_keys=True, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp, path)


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
) -> tuple[list[dict], str]:
    """期货异动 → ``supply_shock`` 事件。

    Returns:
        ``(events, status)``，status ∈ ``ok / empty / disabled / failed``。
    """
    if not enabled:
        return [], "disabled"
    threshold = _finite(threshold_pct)
    if threshold is None:
        threshold = 3.0
    day = _as_date(as_of).isoformat()
    path = Path(
        history_path
        or os.environ.get("GOT_NODE4_COMMODITY_HISTORY_PATH")
        or _DEFAULT_HISTORY_PATH
    )
    try:
        quotes = fetch_commodity_quotes()
        if not quotes:
            return [], "failed"
        history = _load_history(path)
        history[day] = {quote["code"]: quote["change_pct"] for quote in quotes}
        history = dict(sorted(history.items())[-_HISTORY_MAX_DATES:])

        events: list[dict] = []
        for quote in quotes:
            change = compute_weekly_change(history, quote["code"])
            if change is None or abs(change) < threshold:
                continue
            board = _resolve_commodity_board(quote["name"], vocab)
            if board is None:
                continue
            window = _window_days(history, quote["code"])
            board_code = str(getattr(board, "code", "") or "")
            board_name = str(getattr(board, "name", "") or "")
            events.append({
                "event_id": f"n4c_{day}_{quote['code']}",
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
        return events, ("ok" if events else "empty")
    except Exception as exc:  # noqa: BLE001 — fail-open
        logger.warning("[Node4/commodity] 事件构建失败: %s", exc)
        return [], "failed"
