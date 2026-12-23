# -*- coding: utf-8 -*-
"""Node 4 v2.0：负面预警分类（四类 alert_scope 闸门）。

本模块把「负面事件」按影响范围分流为四类，决定哪些进入推送、哪些只落证据账本：

- ``holding_direct``：命中持仓/自选股，无条件推送；
- ``sector_wide``：板块级负面（政策/关税/出口管制/价格战/产能过剩/行业普跌），
  置信度达标后推送；
- ``leader_spillover``：板块内龙头（流通市值/成交额 Top3、权重超阈）或同板块
  多股同时负面（≥3 只）的外溢推送；
- ``suppressed_to_ledger``：其余负面只落 ``node4_board_ledger`` 证据账本，不推送。

供数全部 fail-open：板块权重快照缺失 → 返回空表，非持仓负面自动降级为
``suppressed_to_ledger``，绝不阻断 GOT。零网络、零 LLM。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from src.got.news_retrieval import normalize_title

logger = logging.getLogger(__name__)

__all__ = [
    "SCOPE_KEYS",
    "classify_negative_alerts",
    "is_hk_routine_disclosure",
    "load_board_metrics",
    "load_stock_identity",
]

#: 四类 alert_scope（顺序即判定优先级）。
SCOPE_KEYS = (
    "holding_direct",
    "sector_wide",
    "leader_spillover",
    "suppressed_to_ledger",
)

#: 影响范围合法值；缺失/非法一律按 ``company`` 轻路径处理。
_IMPACT_SCOPES = ("sector", "company")

#: 港股例行权益披露：URL 命中港股频道 + 标题命中减持数量/作价句式。
_HK_STOCK_URL_MARKER = "/stock/hkstock/"
_HK_ROUTINE_TITLE_RE = re.compile(r"减持.{0,20}(?:万股|亿股)|每股作价")

#: 快照加载状态（仅内部观测，不进入返回值）。
_LAST_METRICS_STATUS = "missing"

_DEFAULT_MIN_CONFIDENCE = 0.7
_DEFAULT_LEADER_WEIGHT = 0.10
_DEFAULT_CLUSTER_MIN_STOCKS = 3


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def _as_date(value: Any) -> date:
    """str/date/datetime -> date；不可解析回退今天。"""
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
    """任意值 -> 有限 float；None/bool/NaN/inf/不可解析 -> None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out or out in (float("inf"), float("-inf")):
        return None
    return out


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    value = _finite(raw)
    return default if value is None else value


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(float(str(raw).strip()))
    except (TypeError, ValueError):
        return default


def _norm_code(value: Any) -> str:
    """股票/板块代码归一：六位数字补零，带后缀代码提取前六位。"""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value or "").strip()
    if not text:
        return ""
    if text.isdigit():
        return text.zfill(6)
    for token in text.replace("_", ".").split("."):
        if token.isdigit() and len(token) == 6:
            return token
    digits = "".join(ch for ch in text if ch.isdigit())
    return digits[:6].zfill(6) if len(digits) >= 6 else text


def _resolve_board(vocab: Any, ref: Any) -> Any:
    """把板块代码/名称解析成 vocab 条目；失败返回 None（不抛）。"""
    if not ref or vocab is None:
        return None
    text = str(ref).strip()
    if not text:
        return None
    entry = None
    resolver = getattr(vocab, "resolve", None)
    if callable(resolver):
        try:
            entry = resolver(text)
        except Exception:  # noqa: BLE001 — 解析失败按未命中处理
            entry = None
    if entry is None:
        by_code = getattr(vocab, "by_code", {}) or {}
        by_name = getattr(vocab, "by_name", {}) or {}
        entry = by_code.get(_norm_code(text)) or by_code.get(text) or by_name.get(text)
    if entry is None or not str(getattr(entry, "code", "") or ""):
        return None
    return entry


def _as_list(value: Any) -> list[str]:
    """标量/序列 -> 非空字符串列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    return [str(item) for item in value if item]


def _held_symbols(holdings_ctx: Any) -> set[str]:
    """从 HoldingsContext（对象或 dict）提取 6 位持仓代码集合。"""
    raw = None
    if holdings_ctx is not None:
        raw = getattr(holdings_ctx, "symbols", None)
        if raw is None and isinstance(holdings_ctx, Mapping):
            raw = holdings_ctx.get("symbols")
    if not raw:
        return set()
    if isinstance(raw, str):
        raw = [raw]
    return {_norm_code(item) for item in raw if _norm_code(item)}


# --------------------------------------------------------------------------- #
# 板块权重快照
# --------------------------------------------------------------------------- #
def _snapshot_path(as_of: date, supply_dir: str | Path) -> Optional[Path]:
    """按「精确日 → 环境变量指定日 → <= as_of 的最新快照」顺序解析文件。"""
    base = Path(supply_dir)
    exact = base / f"{as_of.isoformat()}.json"
    if exact.exists():
        return exact
    env_date = str(os.environ.get("GOT_DEFENSIVE_SUPPLY_DATE") or "").strip()
    if env_date:
        candidate = base / f"{env_date[:10]}.json"
        if candidate.exists():
            return candidate
    latest: Optional[tuple[date, Path]] = None
    try:
        files = list(base.glob("*.json"))
    except OSError:
        return None
    for path in files:
        try:
            day = date.fromisoformat(path.stem[:10])
        except ValueError:
            continue
        if day <= as_of and (latest is None or day > latest[0]):
            latest = (day, path)
    return latest[1] if latest else None


def load_board_metrics(
    as_of: Any,
    vocab: Any,
    supply_dir: str | Path = "data/defensive_supply",
) -> dict[str, dict]:
    """读取防御供数快照，聚合出 314 板块的权重画像。

    Returns:
        ``{board_code: {stocks: {stock_code: {float_mv, avg_amt_20d}},
        total_float_mv, total_amount, top3_by_float_mv, top3_by_amount, max_weight}}``
        快照缺失/解析失败 → ``{}``（fail-open，状态仅内部记录）。
    """
    global _LAST_METRICS_STATUS
    _LAST_METRICS_STATUS = "missing"
    day = _as_date(as_of)
    path = _snapshot_path(day, supply_dir)
    if path is None:
        logger.info("[Node4/negative] 防御供数快照缺失（as_of=%s），负面闸门降级", day)
        return {}
    try:
        from src.got.node2.defensive_supply import load_supply_snapshot

        snapshot = load_supply_snapshot(path.stem[:10], base_dir=path.parent)
    except Exception as exc:  # noqa: BLE001 — 供数失败不阻断 GOT
        _LAST_METRICS_STATUS = "failed"
        logger.warning("[Node4/negative] 防御供数快照读取失败 %s: %s", path, exc)
        return {}
    if snapshot is None:
        return {}

    known_boards = getattr(vocab, "by_code", {}) or {}
    boards: dict[str, dict] = {}
    for code, row in (getattr(snapshot, "stocks", {}) or {}).items():
        if not isinstance(row, Mapping):
            continue
        stock_code = _norm_code(row.get("code") or code)
        if not stock_code:
            continue
        float_mv = _finite(row.get("float_mv"))
        avg_amt = _finite(row.get("avg_amt_20d"))
        for raw_board in row.get("board_codes") or []:
            board_code = _norm_code(raw_board)
            if not board_code or (known_boards and board_code not in known_boards):
                continue
            bucket = boards.setdefault(
                board_code,
                {"stocks": {}, "total_float_mv": 0.0, "total_amount": 0.0},
            )
            stock_row = {
                "float_mv": float_mv,
                "avg_amt_20d": avg_amt,
            }
            if "is_suspended" in row:
                raw_suspended = row.get("is_suspended")
                if isinstance(raw_suspended, str):
                    suspended = raw_suspended.strip().lower() in {
                        "1", "true", "yes", "y", "t",
                    }
                else:
                    suspended = bool(raw_suspended)
                stock_row["is_suspended"] = suspended
            bucket["stocks"][stock_code] = stock_row
            if float_mv:
                bucket["total_float_mv"] += float_mv
            if avg_amt:
                bucket["total_amount"] += avg_amt

    for bucket in boards.values():
        stocks = bucket["stocks"]
        bucket["top3_by_float_mv"] = [
            code
            for code, _ in sorted(
                stocks.items(),
                key=lambda item: (item[1].get("float_mv") or -1.0),
                reverse=True,
            )[:3]
        ]
        bucket["top3_by_amount"] = [
            code
            for code, _ in sorted(
                stocks.items(),
                key=lambda item: (item[1].get("avg_amt_20d") or -1.0),
                reverse=True,
            )[:3]
        ]
        total_mv = bucket["total_float_mv"]
        max_mv = max((item.get("float_mv") or 0.0) for item in stocks.values()) if stocks else 0.0
        bucket["max_weight"] = round(max_mv / total_mv, 6) if total_mv > 0 else 0.0
        bucket["total_float_mv"] = round(total_mv, 2)
        bucket["total_amount"] = round(bucket["total_amount"], 2)

    _LAST_METRICS_STATUS = "ok" if boards else "empty"
    logger.info(
        "[Node4/negative] 板块权重画像: %d 板块（快照 %s）", len(boards), path.name
    )
    return boards


def load_stock_identity(
    as_of: Any,
    supply_dir: str | Path = "data/defensive_supply",
) -> tuple[dict[str, str], dict[str, list[str]]]:
    """防御供数快照 → ``(stock_name -> stock_code, stock_code -> board_codes)``。

    只读本地快照，供负面闸门把「只有股票名称、没有股票代码」的个股事件落到
    个股轻路径（而不是误升格板块利空）。快照缺失/解析失败 → 两张空表（fail-open）。
    """
    day = _as_date(as_of)
    path = _snapshot_path(day, supply_dir)
    if path is None:
        return {}, {}
    try:
        from src.got.node2.defensive_supply import load_supply_snapshot

        snapshot = load_supply_snapshot(path.stem[:10], base_dir=path.parent)
    except Exception as exc:  # noqa: BLE001 — 供数失败不阻断 GOT
        logger.warning("[Node4/negative] 个股身份快照读取失败 %s: %s", path, exc)
        return {}, {}
    if snapshot is None:
        return {}, {}

    name_to_code: dict[str, str] = {}
    code_to_boards: dict[str, list[str]] = {}
    for code, row in (getattr(snapshot, "stocks", {}) or {}).items():
        if not isinstance(row, Mapping):
            continue
        stock_code = _norm_code(row.get("code") or code)
        if not stock_code:
            continue
        stock_name = str(row.get("name") or "").strip()
        if stock_name:
            name_to_code.setdefault(stock_name, stock_code)
        boards = [
            board
            for board in (_norm_code(raw_board) for raw_board in row.get("board_codes") or [])
            if board
        ]
        if boards:
            code_to_boards[stock_code] = boards
    return name_to_code, code_to_boards


def is_hk_routine_disclosure(title: Any, url: Any) -> bool:
    """港股例行权益披露（减持数量/作价）：仅当 URL 属港股频道且标题命中句式。

    保守判定：URL 不命中或标题不含减持数量/每股作价一律返回 ``False``，
    避免误伤港股基本面新闻。
    """
    if _HK_STOCK_URL_MARKER not in str(url or ""):
        return False
    return bool(_HK_ROUTINE_TITLE_RE.search(str(title or "")))


# --------------------------------------------------------------------------- #
# 事件归一 / 分类
# --------------------------------------------------------------------------- #
def _normalize_event(raw: Mapping, vocab: Any) -> Optional[dict]:
    """把原始新闻/公告/桶事件归一成内部分类输入；非负面或缺标题返回 None。"""
    if not isinstance(raw, Mapping):
        return None
    title = str(raw.get("title") or "").strip()
    if not title:
        return None
    direction = str(raw.get("direction") or "").strip().lower()
    if direction == "positive":
        return None

    boards: list[tuple[str, str]] = []
    seen: set[str] = set()
    refs: list[Any] = [raw.get("board_code")]
    extra_refs = raw.get("board_codes") or []
    if isinstance(extra_refs, str):
        extra_refs = [extra_refs]
    refs.extend(extra_refs)
    for ref in refs:
        entry = _resolve_board(vocab, ref)
        if entry is None:
            continue
        code = str(getattr(entry, "code", "") or "")
        if not code or code in seen:
            continue
        seen.add(code)
        boards.append((code, str(getattr(entry, "name", "") or "")))

    board_code, board_name = boards[0] if boards else ("", "")
    stock_code = _norm_code(raw.get("stock_code"))
    confidence = _finite(raw.get("confidence"))
    channel = str(
        raw.get("source_channel")
        or raw.get("source_type")
        or raw.get("source")
        or "news"
    ).strip()

    impact_scope = str(
        raw.get("impact_scope") or raw.get("event_scope") or raw.get("scope") or ""
    ).strip().lower()
    if impact_scope not in _IMPACT_SCOPES:
        impact_scope = "company"

    return {
        "title": title,
        "summary": str(raw.get("summary") or raw.get("snippet") or title).strip(),
        "event_type": str(raw.get("event_type") or "").strip(),
        "event_scope": str(raw.get("event_scope") or raw.get("scope") or "").strip(),
        "impact_scope": impact_scope,
        "board_code": board_code,
        "board_name": board_name,
        "board_codes": [code for code, _ in boards],
        "stock_code": stock_code,
        "stock_name": str(raw.get("stock_name") or "").strip(),
        "confidence": confidence if confidence is not None else 0.0,
        "evidence_ids": _as_list(raw.get("evidence_ids")),
        "source_channel": channel,
        "source": str(raw.get("source") or channel).strip(),
        "url": str(raw.get("url") or "").strip(),
        "published_at": str(raw.get("published_at") or raw.get("published_date") or "").strip(),
        "signal_bucket": str(raw.get("signal_bucket") or raw.get("event_bucket") or "negative_risk").strip(),
        "event_bucket": str(raw.get("event_bucket") or "negative_risk").strip(),
    }


def _canonical_trigger_board(
    event: Mapping,
    board_metrics: Mapping,
) -> tuple[str, bool]:
    """按流通市值权重 argmax 选规范触发板块；无效时回退事件板块。

    Returns:
        ``(trigger_board, used_fallback)``。
    """
    fallback = str(event.get("board_code") or "")
    stock_code = str(event.get("stock_code") or "")
    if not stock_code or not board_metrics:
        return fallback, True
    best_board = ""
    best_ratio = 0.0
    for board_code in event.get("board_codes") or ():
        board = board_metrics.get(board_code)
        if not isinstance(board, Mapping):
            continue
        row = (board.get("stocks") or {}).get(stock_code)
        if not isinstance(row, Mapping):
            continue
        if row.get("is_suspended"):
            return fallback, True
        float_mv = _finite(row.get("float_mv"))
        total_mv = _finite(board.get("total_float_mv"))
        if float_mv is None or total_mv is None or float_mv <= 0 or total_mv <= 0:
            continue
        ratio = float_mv / total_mv
        if ratio > best_ratio:
            best_ratio = ratio
            best_board = str(board_code)
    if not best_board:
        return fallback, True
    return best_board, False


def _spillover_reason(
    event: dict,
    metrics: Mapping,
    board_cluster: Mapping[str, int],
    leader_weight: float,
    cluster_min: int,
) -> str:
    """返回外溢原因；空串表示不满足龙头外溢。"""
    trigger_board = str(event.get("trigger_board") or event["board_code"])
    stock_code = event["stock_code"]
    reason = ""
    if stock_code and metrics:
        stocks_map = metrics.get("stocks") or {}
        is_member = stock_code in stocks_map
        if is_member and stock_code in (metrics.get("top3_by_float_mv") or []):
            reason = "top3_leader"
        elif is_member and stock_code in (metrics.get("top3_by_amount") or []):
            reason = "top3_leader"
        else:
            row = stocks_map.get(stock_code) or {}
            float_mv = _finite(row.get("float_mv"))
            total_mv = _finite(metrics.get("total_float_mv")) or 0.0
            if float_mv and total_mv > 0 and float_mv / total_mv >= leader_weight:
                reason = "top3_leader"
    if not reason and board_cluster.get(trigger_board, 0) >= cluster_min:
        reason = "cluster_3plus"
    return reason


def _alert_id(day: date, event: dict) -> str:
    key = "|".join(
        (
            event["stock_code"],
            event["board_code"],
            event["event_type"],
            event["title"],
        )
    )
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
    return f"neg:{day:%Y%m%d}:{digest}"


def _build_alert(day: date, event: dict, scope: str, reason: str) -> dict:
    board_code = event["board_code"]
    board_codes = list(event["board_codes"])
    board_name = event["board_name"]
    trigger_board = str(event.get("trigger_board") or board_code)
    if scope == "leader_spillover" or reason == "cluster_3plus":
        # 外溢只归属规范触发板块，不广播个股关联的其他板块。
        board_code = trigger_board
        board_codes = [trigger_board] if trigger_board else []
        if trigger_board != event["board_code"]:
            board_name = str(event.get("trigger_board_name") or board_name)
    return {
        "alert_id": _alert_id(day, event),
        "alert_scope": scope,
        "impact_scope": event["impact_scope"],
        "board_code": board_code,
        "board_codes": board_codes,
        "board_name": board_name,
        "stock_code": event["stock_code"],
        "stock_name": event["stock_name"],
        "event_type": event["event_type"],
        "confidence": round(event["confidence"], 4),
        "spillover_reason": reason,
        "summary": event["summary"],
        "evidence_ids": list(event["evidence_ids"]),
        "source_channel": event["source_channel"],
        "direction": "negative",
        "title": event["title"],
    }


def _build_suppressed(day: date, event: dict) -> dict:
    channel = event["source_channel"]
    return {
        "title": event["title"],
        "summary": event["summary"],
        "board_code": event["board_code"],
        "board_codes": list(event["board_codes"]),
        "board_name": event["board_name"],
        "stock_code": event["stock_code"],
        "stock_name": event["stock_name"],
        "event_type": event["event_type"],
        "event_bucket": event["event_bucket"],
        "signal_bucket": event["signal_bucket"],
        "direction": "negative",
        "confidence": round(event["confidence"], 4),
        "evidence_ids": list(event["evidence_ids"]),
        "source": event["source"],
        "source_channel": channel,
        "url": event["url"],
        "published_at": event["published_at"],
        "event_kind": "announcement" if channel == "structured_announcement" else "raw_news",
        "alert_scope": "suppressed_to_ledger",
        "impact_scope": event["impact_scope"],
        "as_of": day.isoformat(),
    }


def classify_negative_alerts(
    events: Sequence[Mapping],
    holdings_ctx: Any,
    vocab: Any,
    board_metrics: Mapping[str, Mapping],
    *,
    as_of: Any,
    watchlist: Optional[Iterable[str]] = None,
    stock_name_index: Optional[Mapping[str, str]] = None,
    stock_boards: Optional[Mapping[str, Iterable[str]]] = None,
    trace: Optional[dict] = None,
) -> tuple[list[dict], list[dict], dict]:
    """按四类 scope 分流负面事件。

    Args:
        events: 负面候选（原始新闻 / 公告 / 桶事件 dict）。
        holdings_ctx: ``HoldingsContext``（读 ``symbols``）；可为 None。
        vocab: ``BoardVocabulary``（``resolve`` / ``by_code`` / ``by_name``）。
        board_metrics: ``load_board_metrics`` 输出。
        as_of: 业务日。
        watchlist: 额外自选股代码（与持仓同等对待）。
        stock_name_index: ``stock_name -> stock_code``（``load_stock_identity`` 左表）；
            用于把缺代码的个股事件落个股轻路径。
        stock_boards: ``stock_code -> board_codes``（``load_stock_identity`` 右表）；
            用于给缺板块但已解析代码的事件补首个板块。
        trace: 可选观测 dict；写入 ``trigger_board_fallback_count``。

    Returns:
        ``(alerts, suppressed_rows, counts)``：
        alerts 推送，suppressed_rows 供 ``ledger.mount_events`` 落账，
        counts 含四类 scope 的条数（去重后）。
    """
    day = _as_date(as_of)
    held = _held_symbols(holdings_ctx)
    if watchlist:
        held |= {_norm_code(item) for item in watchlist if _norm_code(item)}
    board_metrics = board_metrics or {}
    name_index = stock_name_index or {}
    code_boards = stock_boards or {}
    if trace is not None:
        trace["trigger_board_fallback_count"] = 0

    min_confidence = _env_float("GOT_NODE4_NEGATIVE_MIN_CONFIDENCE", _DEFAULT_MIN_CONFIDENCE)
    leader_weight = _env_float("GOT_NODE4_LEADER_WEIGHT_PCT", _DEFAULT_LEADER_WEIGHT)
    cluster_min = max(1, _env_int("GOT_NODE4_CLUSTER_MIN_STOCKS", _DEFAULT_CLUSTER_MIN_STOCKS))

    normalized = [
        item
        for item in (_normalize_event(raw, vocab) for raw in events or [])
        if item is not None
    ]

    # 个股身份兜底：缺代码按名称反查，缺板块按代码首板补齐（先于持仓/外溢判定）。
    for event in normalized:
        if not event["stock_code"]:
            stock_name = event["stock_name"]
            resolved = name_index.get(stock_name) if stock_name else None
            if resolved:
                event["stock_code"] = _norm_code(resolved)
        if not event["board_code"] and event["stock_code"]:
            first_board = next(
                (str(code) for code in code_boards.get(event["stock_code"]) or () if code),
                "",
            )
            if first_board:
                board_code = _norm_code(first_board) or first_board
                entry = _resolve_board(vocab, board_code)
                event["board_code"] = board_code
                event["board_name"] = str(getattr(entry, "name", "") or "") if entry else ""
                if board_code not in event["board_codes"]:
                    event["board_codes"].insert(0, board_code)

    for event in normalized:
        trigger_board, used_fallback = _canonical_trigger_board(event, board_metrics)
        event["trigger_board"] = trigger_board or event["board_code"]
        if used_fallback and trace is not None:
            trace["trigger_board_fallback_count"] += 1
        if event["trigger_board"] != event["board_code"]:
            entry = _resolve_board(vocab, event["trigger_board"])
            event["trigger_board_name"] = str(getattr(entry, "name", "") or "")

    # 同规范触发板块今日出现负面事件的去重股票数（cluster 外溢判据）。
    board_stocks: dict[str, set[str]] = {}
    for event in normalized:
        trigger_board = event["trigger_board"]
        if event["stock_code"] and trigger_board:
            board_stocks.setdefault(trigger_board, set()).add(event["stock_code"])
    board_cluster = {code: len(stocks) for code, stocks in board_stocks.items()}

    deduped: dict[tuple[str, str, str, str], tuple[float, str, str, dict]] = {}
    for event in normalized:
        metrics = board_metrics.get(event["trigger_board"]) or {}
        reason = ""
        if event["stock_code"] and event["stock_code"] in held:
            scope = "holding_direct"
        elif (
            event["impact_scope"] == "sector"
            and event["board_code"]
            and event["confidence"] >= min_confidence
        ):
            scope = "sector_wide"
        else:
            reason = _spillover_reason(event, metrics, board_cluster, leader_weight, cluster_min)
            scope = "leader_spillover" if reason else "suppressed_to_ledger"

        key = (
            event["stock_code"],
            event["board_code"],
            event["event_type"],
            normalize_title(event["title"]),
        )
        previous = deduped.get(key)
        if previous is None or event["confidence"] > previous[0]:
            deduped[key] = (event["confidence"], scope, reason, event)

    alerts: list[dict] = []
    suppressed: list[dict] = []
    counts = {scope: 0 for scope in SCOPE_KEYS}
    for _confidence, scope, reason, event in deduped.values():
        counts[scope] += 1
        if scope == "suppressed_to_ledger":
            suppressed.append(_build_suppressed(day, event))
        else:
            alerts.append(_build_alert(day, event, scope, reason))

    alerts.sort(key=lambda item: (SCOPE_KEYS.index(item["alert_scope"]), item["alert_id"]))
    suppressed.sort(key=lambda item: (item["board_code"], item["stock_code"], item["title"]))
    logger.info(
        "[Node4/negative] 负面分流: %s（持仓 %d / 自选 %d）",
        counts,
        len(held),
        len(watchlist or ()),
    )
    return alerts, suppressed, counts
