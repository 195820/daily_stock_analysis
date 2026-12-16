# -*- coding: utf-8 -*-
"""Node 7 v2.0 持仓防御（100% 确定性处置 + 局部 LLM 复核纯影子）。

职责边界：
- ``review_holdings``：纯函数动作表（硬止损 > 时间止损/漂移超时 > reduce 告警 >
  板块衰减/催化过期 > alert 告警 > 默认持有），不做任何 IO，便于单测逐行核对；
- ``load_open_theses`` / ``apply_thesis_states``：``holding_thesis_snapshots`` 四态
  确定性读写（intact / drift_watch / thesis_broken / closed），失败一律 fail-open；
- ``review_holdings_llm_shadow``：仅对非硬止损的红灯持仓做局部 LLM 复核留痕，
  绝不修改 ``HoldingDecision`` 或 allocation。

市场体制、账户风控与板块粗选分别由 ``risk`` / ``selector`` 负责，本模块只消费
``watch_alerts`` 与止损阈值，不直接读取 Node 1–5 原始字段。
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

SHADOW_ENV_KEY = "GOT_HOLDINGS_LLM_REVIEW_SHADOW"
_VALID_SHADOW_ACTIONS = {"HOLD", "REDUCE", "EXIT"}
_VALID_THESIS_STATES = {"intact", "drift_watch", "thesis_broken", "closed"}

# 时间/逻辑止损与板块-催化衰减阈值（交易日口径）
TIME_STOP_TRADING_DAYS = 20
DRIFT_TIMEOUT_TRADING_DAYS = 5
SECTOR_WEAK_REDUCE_DAYS = 3
_MISSING = object()


@dataclass
class HoldingDecision:
    """单只持仓的确定性处置结果（纯数据，不携带任何 IO 句柄）。"""

    symbol: str
    name: str
    quantity: int
    avg_cost: float
    last_price: float
    pnl_pct_decimal: float
    action: str              # HOLD / REDUCE / EXIT
    reason_code: str         # stop_loss / time_stop / drift_timeout / watch_reduce / watch_alert / no_alert / reduce_to_zero / sector_decay_* / catalyst_stale_*
    reason: str
    alert_level: str         # hold / alert / reduce
    freeze_add: bool
    reduce_quantity: int
    target_quantity: int
    thesis_state: str        # intact / drift_watch / thesis_broken / closed
    sector_name: str = ""


# ── 通用小工具（刻意保持无框架，便于纯函数测试）──


def _attr(obj: Any, key: str, default: Any = None) -> Any:
    """同时兼容 dataclass / 对象 / dict，避免测试构造方式耦合。"""
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _to_optional_float(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _to_int(value: Any) -> int:
    try:
        if value is None:
            return 0
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(number):
        return 0
    return int(number)


def _merged_positions(portfolio: Any) -> list[Any]:
    """全账户持仓合并（与 ``risk.merge_positions`` / 旧 ``_all_positions`` 同口径）。

    账户顺序即快照顺序；同一 symbol 先出现者优先；空 symbol 跳过。
    ``portfolio`` 也接受裸 positions 列表，便于单测直接喂数据。
    """
    if isinstance(portfolio, (list, tuple)):
        raw = list(portfolio)
    else:
        accounts = (portfolio or {}).get("accounts") or []
        raw = []
        for account in accounts:
            raw.extend((account or {}).get("positions") or [])
        if not raw:
            raw = (portfolio or {}).get("positions") or []

    merged: list[Any] = []
    seen: set[str] = set()
    for pos in raw:
        symbol = str(_attr(pos, "symbol", "") or "").strip()
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        merged.append(pos)
    return merged


def resolve_holding_name(symbol: str, raw_name: Any) -> str:
    """持仓名展示兜底：原名有效则用之，否则查离线股票索引，最后回退代码。

    仅做展示回退，不触碰 ``PortfolioService`` 真相源。
    """
    symbol = str(symbol or "").strip()
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    if name and name != symbol:
        return name
    try:
        from src.data.stock_index_loader import get_index_stock_name

        indexed = get_index_stock_name(symbol)
    except Exception:  # noqa: BLE001 — 展示兜底不得新增异常路径
        indexed = None
    return str(indexed or name or symbol)


def _pnl_pct_decimal(position: Any) -> float:
    """优先用快照 ``unrealized_pnl_pct/100``，缺失/非法时用价格回算，仍非法为 0。"""
    raw_pct = _to_optional_float(_attr(position, "unrealized_pnl_pct", None))
    if raw_pct is not None:
        return raw_pct / 100.0

    avg_cost = _to_float(_attr(position, "avg_cost", 0.0), 0.0)
    last_price = _to_float(_attr(position, "last_price", 0.0), 0.0)
    if avg_cost <= 0:
        return 0.0
    return (last_price - avg_cost) / avg_cost


def _alert_reasons_text(alert: Any) -> str:
    reasons = _attr(alert, "reasons", ())
    if isinstance(reasons, str):
        return reasons.strip()
    try:
        parts = [str(r).strip() for r in (reasons or []) if str(r).strip()]
    except TypeError:
        parts = []
    return "、".join(parts)


def _thesis_sector_name(thesis: Any) -> str:
    if thesis is None:
        return ""
    return str(_attr(thesis, "sector_name", "") or "").strip()


def _normalize_date(value: Any) -> Optional[date]:
    """把 date / datetime / ISO 字符串归一化为 ``date``；非法值返回 None。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return date.fromisoformat(text)
        except ValueError:
            try:
                return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
            except ValueError:
                return None
    return None


def _is_trading_day(check_date: date) -> bool:
    """周末硬保护；工作日走交易日历，日历异常时按工作日 fail-open。"""
    if check_date.weekday() >= 5:
        return False
    try:
        from src.core.trading_calendar import is_market_open

        return bool(is_market_open("cn", check_date))
    except Exception:  # noqa: BLE001 — 日历不可用时按工作日 fail-open
        return True


def _trading_day_age(start: Any, end: Any) -> Optional[int]:
    """统计 ``(start, end]`` 区间内的交易日数（同日 0，下一交易日 1）。"""
    start_date = _normalize_date(start)
    end_date = _normalize_date(end)
    if start_date is None or end_date is None:
        return None
    if end_date <= start_date:
        return 0
    age = 0
    cursor = start_date + timedelta(days=1)
    while cursor <= end_date:
        if _is_trading_day(cursor):
            age += 1
        cursor += timedelta(days=1)
    return age


def _safe_get(mapping: Any, key: str) -> Any:
    """Mapping 取值，缺失返回 ``_MISSING``（避免 None 与缺键混淆）。"""
    if mapping is None or not key:
        return _MISSING
    try:
        getter = getattr(mapping, "get", None)
        if callable(getter):
            sentinel = object()
            value = getter(key, sentinel)
            return _MISSING if value is sentinel else value
        if key in mapping:
            return mapping[key]
    except Exception:  # noqa: BLE001 — 上下文映射异常按缺失处理
        return _MISSING
    return _MISSING


def _sector_weak_days(
    symbol: str,
    sector_candidates: Iterable[str],
    sector_weak_days: Any,
) -> int:
    """先按 symbol 再按板块名查连续走弱天数；缺失/非法按 0。"""
    value = _safe_get(sector_weak_days, symbol)
    if value is _MISSING:
        for sector in sector_candidates:
            if not sector:
                continue
            value = _safe_get(sector_weak_days, sector)
            if value is not _MISSING:
                break
    if value is _MISSING or value is None:
        return 0
    return max(_to_int(value), 0)


def _half_reduce_decision(
    *,
    symbol: str,
    name: str,
    quantity: int,
    avg_cost: float,
    last_price: float,
    pnl_pct: float,
    alert_level: str,
    sector_name: str,
    reduce_reason_code: str,
    exit_reason_code: str,
    base_reason: str,
    freeze_add: bool = False,
) -> HoldingDecision:
    """半仓减仓/不足 1 手清仓的统一构造（100 股整手向下取整）。"""
    reduce_qty = int(quantity * 0.5 / 100) * 100
    if reduce_qty <= 0 or quantity - reduce_qty < 100:
        return HoldingDecision(
            symbol=symbol,
            name=name,
            quantity=quantity,
            avg_cost=avg_cost,
            last_price=last_price,
            pnl_pct_decimal=pnl_pct,
            action="EXIT",
            reason_code=exit_reason_code,
            reason=f"{base_reason}，减半后不足 1 手，全部清仓",
            alert_level=alert_level,
            freeze_add=freeze_add,
            reduce_quantity=quantity,
            target_quantity=0,
            thesis_state="closed",
            sector_name=sector_name,
        )
    return HoldingDecision(
        symbol=symbol,
        name=name,
        quantity=quantity,
        avg_cost=avg_cost,
        last_price=last_price,
        pnl_pct_decimal=pnl_pct,
        action="REDUCE",
        reason_code=reduce_reason_code,
        reason=(
            f"{base_reason}，减半仓 {reduce_qty} 股，保留 {quantity - reduce_qty} 股"
        ),
        alert_level=alert_level,
        freeze_add=freeze_add,
        reduce_quantity=reduce_qty,
        target_quantity=quantity - reduce_qty,
        thesis_state="thesis_broken",
        sector_name=sector_name,
    )


def review_holdings(
    portfolio: Any,
    watch_alerts: Mapping[str, Any],
    stop_loss_threshold: float,
    theses: Optional[Mapping[str, Any]] = None,
    name_resolver: Optional[Any] = None,
    *,
    as_of: Optional[date] = None,
    sector_weak_days: Optional[Mapping[str, int]] = None,
    catalyst_stale: Optional[Mapping[str, bool]] = None,
) -> list[HoldingDecision]:
    """确定性的持仓处置表（无 IO、无 LLM、无随机性）。

    严格顺序（命中即返回，不叠加）：
    1. ``pnl < stop_loss_threshold`` → EXIT（stop_loss）；
    2. 提供 ``as_of`` + 有效 ``entry_date`` + 交易日年龄 >= 20 且 ``pnl <= 0``
       → EXIT（time_stop，closed）；
    3. 提供 ``as_of`` + 有效 ``drift_watch_since`` + 交易日年龄 >= 5
       → EXIT（drift_timeout，closed）；
    4. 告警 ``reduce`` → 减半仓（100 股向下取整）；减后不足 1 手 → EXIT（reduce_to_zero）；
    5. 提供 ``as_of`` + 板块连续走弱 >= 3 个交易日且 ``pnl < 0`` →
       减半仓（sector_decay_reduce）；不足 1 手 → EXIT（sector_decay_to_zero）；
    6. 提供 ``as_of`` + 催化过期且 ``pnl < 0`` →
       减半仓（catalyst_stale_reduce）；不足 1 手 → EXIT（catalyst_stale_to_zero）；
    7. 告警 ``alert`` → HOLD + 冻结加仓 + drift_watch；
    8. 其余 → HOLD（no_alert）+ intact。

    ``as_of`` 为 None 时完全关闭 2/3/5/6 新增时间与逻辑路径，保持既有行为。
    """
    alerts = watch_alerts or {}
    thesis_map = theses or {}
    resolver = name_resolver or resolve_holding_name
    threshold = _to_float(stop_loss_threshold, 0.0)
    as_of_date = _normalize_date(as_of) if as_of is not None else None
    weak_map = sector_weak_days if isinstance(sector_weak_days, Mapping) else {}
    stale_map = catalyst_stale if isinstance(catalyst_stale, Mapping) else {}

    decisions: list[HoldingDecision] = []
    for position in _merged_positions(portfolio):
        symbol = str(_attr(position, "symbol", "") or "").strip()
        quantity = _to_int(_attr(position, "quantity", 0))
        if not symbol or quantity <= 0:
            continue

        raw_name = _attr(position, "name", "")
        try:
            name = str(resolver(symbol, raw_name) or "").strip()
        except Exception:  # noqa: BLE001 — 名称兜底失败不应中断处置
            name = resolve_holding_name(symbol, raw_name)
        name = name or symbol

        avg_cost = _to_float(_attr(position, "avg_cost", 0.0), 0.0)
        last_price = _to_float(_attr(position, "last_price", 0.0), 0.0)
        pnl_pct = _pnl_pct_decimal(position)

        alert = alerts.get(symbol) if hasattr(alerts, "get") else None
        alert_level = str(_attr(alert, "level", "hold") or "hold").strip().lower()
        if alert_level not in {"alert", "reduce"}:
            alert_level = "hold"

        thesis = thesis_map.get(symbol) if hasattr(thesis_map, "get") else None
        alert_sector = str(_attr(alert, "sector_name", "") or "").strip()
        thesis_sector = _thesis_sector_name(thesis)
        sector_name = alert_sector or thesis_sector
        reasons_text = _alert_reasons_text(alert)
        entry_date = _normalize_date(_attr(thesis, "entry_date", None))
        drift_since = _normalize_date(_attr(thesis, "drift_watch_since", None))

        # 1) 体制硬止损优先，压过一切告警
        if pnl_pct < threshold:
            decisions.append(
                HoldingDecision(
                    symbol=symbol,
                    name=name,
                    quantity=quantity,
                    avg_cost=avg_cost,
                    last_price=last_price,
                    pnl_pct_decimal=pnl_pct,
                    action="EXIT",
                    reason_code="stop_loss",
                    reason=(
                        f"浮动盈亏 {pnl_pct:.2%} 跌破体制硬止损线 {threshold:.2%}，全部清仓"
                    ),
                    alert_level=alert_level,
                    freeze_add=False,
                    reduce_quantity=quantity,
                    target_quantity=0,
                    thesis_state="closed",
                    sector_name=sector_name,
                )
            )
            continue

        # 2) 时间止损：买入满 20 个交易日仍未盈利（pnl <= 0）
        if as_of_date is not None and entry_date is not None:
            age = _trading_day_age(entry_date, as_of_date)
            if (
                age is not None
                and age >= TIME_STOP_TRADING_DAYS
                and pnl_pct <= 0
            ):
                decisions.append(
                    HoldingDecision(
                        symbol=symbol,
                        name=name,
                        quantity=quantity,
                        avg_cost=avg_cost,
                        last_price=last_price,
                        pnl_pct_decimal=pnl_pct,
                        action="EXIT",
                        reason_code="time_stop",
                        reason=(
                            f"持有满 {age} 个交易日（买入日 {entry_date.isoformat()}）"
                            f"浮动盈亏 {pnl_pct:.2%} 未转正，触发时间止损，全部清仓"
                        ),
                        alert_level=alert_level,
                        freeze_add=False,
                        reduce_quantity=quantity,
                        target_quantity=0,
                        thesis_state="closed",
                        sector_name=sector_name,
                    )
                )
                continue

        # 3) 漂移超时：进入 drift_watch 满 5 个交易日仍未修复
        if as_of_date is not None and drift_since is not None:
            drift_age = _trading_day_age(drift_since, as_of_date)
            if (
                drift_age is not None
                and drift_age >= DRIFT_TIMEOUT_TRADING_DAYS
            ):
                decisions.append(
                    HoldingDecision(
                        symbol=symbol,
                        name=name,
                        quantity=quantity,
                        avg_cost=avg_cost,
                        last_price=last_price,
                        pnl_pct_decimal=pnl_pct,
                        action="EXIT",
                        reason_code="drift_timeout",
                        reason=(
                            f"进入漂移观察已满 {drift_age} 个交易日"
                            f"（自 {drift_since.isoformat()} 起），论点未修复，"
                            f"触发漂移超时，全部清仓"
                        ),
                        alert_level=alert_level,
                        freeze_add=False,
                        reduce_quantity=quantity,
                        target_quantity=0,
                        thesis_state="closed",
                        sector_name=sector_name,
                    )
                )
                continue

        # 4) reduce 告警：固定减半仓；减后不足 1 手直接清仓
        if alert_level == "reduce":
            decisions.append(
                _half_reduce_decision(
                    symbol=symbol,
                    name=name,
                    quantity=quantity,
                    avg_cost=avg_cost,
                    last_price=last_price,
                    pnl_pct=pnl_pct,
                    alert_level=alert_level,
                    sector_name=sector_name,
                    reduce_reason_code="watch_reduce",
                    exit_reason_code="reduce_to_zero",
                    base_reason=f"触发 reduce 告警（{reasons_text or '无明细'}）",
                    freeze_add=False,
                )
            )
            continue

        # 5) 板块衰减：连续走弱 >= 3 个交易日且持仓浮亏 → 减半/清仓
        if as_of_date is not None and weak_map:
            weak_days = _sector_weak_days(
                symbol,
                (thesis_sector, alert_sector, sector_name),
                weak_map,
            )
            if weak_days >= SECTOR_WEAK_REDUCE_DAYS and pnl_pct < 0:
                decisions.append(
                    _half_reduce_decision(
                        symbol=symbol,
                        name=name,
                        quantity=quantity,
                        avg_cost=avg_cost,
                        last_price=last_price,
                        pnl_pct=pnl_pct,
                        alert_level=alert_level,
                        sector_name=sector_name,
                        reduce_reason_code="sector_decay_reduce",
                        exit_reason_code="sector_decay_to_zero",
                        base_reason=(
                            f"所属板块 {sector_name or '未知板块'} 连续 "
                            f"{weak_days} 个交易日走弱且浮动盈亏 {pnl_pct:.2%} 为负，"
                            f"触发板块衰减"
                        ),
                        freeze_add=True,
                    )
                )
                continue

        # 6) 催化过期：标的催化 stale 且持仓浮亏 → 减半/清仓
        if as_of_date is not None and stale_map:
            stale_value = _safe_get(stale_map, symbol)
            if stale_value is not _MISSING and bool(stale_value) and pnl_pct < 0:
                decisions.append(
                    _half_reduce_decision(
                        symbol=symbol,
                        name=name,
                        quantity=quantity,
                        avg_cost=avg_cost,
                        last_price=last_price,
                        pnl_pct=pnl_pct,
                        alert_level=alert_level,
                        sector_name=sector_name,
                        reduce_reason_code="catalyst_stale_reduce",
                        exit_reason_code="catalyst_stale_to_zero",
                        base_reason=(
                            f"催化逻辑过期（catalyst stale）且浮动盈亏 "
                            f"{pnl_pct:.2%} 为负，触发催化衰减"
                        ),
                        freeze_add=True,
                    )
                )
                continue

        # 7) alert 告警：维持持有但冻结加仓，进入漂移观察
        if alert_level == "alert":
            decisions.append(
                HoldingDecision(
                    symbol=symbol,
                    name=name,
                    quantity=quantity,
                    avg_cost=avg_cost,
                    last_price=last_price,
                    pnl_pct_decimal=pnl_pct,
                    action="HOLD",
                    reason_code="watch_alert",
                    reason=(
                        f"触发 alert 告警（{reasons_text or '无明细'}），"
                        f"维持持有并冻结加仓（浮动盈亏 {pnl_pct:.2%}）"
                    ),
                    alert_level=alert_level,
                    freeze_add=True,
                    reduce_quantity=0,
                    target_quantity=quantity,
                    thesis_state="drift_watch",
                    sector_name=sector_name,
                )
            )
            continue

        # 8) 未命中红灯：默认持有，论点 intact
        decisions.append(
            HoldingDecision(
                symbol=symbol,
                name=name,
                quantity=quantity,
                avg_cost=avg_cost,
                last_price=last_price,
                pnl_pct_decimal=pnl_pct,
                action="HOLD",
                reason_code="no_alert",
                reason=f"未触发红灯，当前浮动盈亏 {pnl_pct:.2%}，维持持有",
                alert_level="hold",
                freeze_add=False,
                reduce_quantity=0,
                target_quantity=quantity,
                thesis_state="intact",
                sector_name=sector_name,
            )
        )

    return decisions


# ── thesis 四态持久化 ──


def load_open_theses(
    symbols: Iterable[str],
    session: Any = None,
) -> dict[str, Any]:
    """读取每 symbol ``entry_date`` 最新的一条 open thesis。

    读失败返回空 dict（调用方按无锚处理），不抛异常。
    """
    symbol_list = [str(s).strip() for s in (symbols or []) if str(s).strip()]
    if not symbol_list:
        return {}

    own_session = session is None
    try:
        from src.storage import DatabaseManager, HoldingThesisRecord

        if own_session:
            session = DatabaseManager().get_session()
        records = (
            session.query(HoldingThesisRecord)
            .filter(
                HoldingThesisRecord.is_open == True,  # noqa: E712
                HoldingThesisRecord.symbol.in_(symbol_list),
            )
            .order_by(
                HoldingThesisRecord.entry_date.desc(),
                HoldingThesisRecord.id.desc(),
            )
            .all()
        )
        result: dict[str, Any] = {}
        for record in records:
            if record.symbol not in result:
                result[record.symbol] = record
        return result
    except Exception as exc:  # noqa: BLE001 — 读降级，绝不阻断 Phase 2
        logger.debug("[Node7] 持仓论点读取失败（降级为空）: %s", exc)
        return {}
    finally:
        if own_session and session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass


def _coerce_as_of(as_of: Any) -> date:
    if isinstance(as_of, datetime):
        return as_of.date()
    if isinstance(as_of, date):
        return as_of
    if as_of is None:
        return date.today()
    try:
        return date.fromisoformat(str(as_of))
    except (TypeError, ValueError):
        return date.today()


def apply_thesis_states(
    decisions: Iterable[HoldingDecision],
    buy_entries: Iterable[Mapping[str, Any]],
    as_of: date,
    session: Any = None,
) -> dict:
    """把确定性处置结果落到 ``holding_thesis_snapshots`` 四态，并 UPSERT 当日买入锚。

    - 只更新已存在的 open thesis（每 symbol ``entry_date`` 最新一条）；
    - 买入条目按 ``(symbol, entry_date=as_of)`` UPSERT；
    - 一律 fail-open：失败仅 ``logger.warning``，返回 ``{updated, created, closed, errors}``。
    """
    as_of_date = _coerce_as_of(as_of)
    result: dict[str, Any] = {"updated": 0, "created": 0, "closed": 0, "errors": []}

    own_session = session is None
    try:
        from src.storage import DatabaseManager, HoldingThesisRecord

        if own_session:
            session = DatabaseManager().get_session()

        # ── 1) 持仓四态：仅更新最新 open 行 ──
        decision_list = list(decisions or [])
        symbols = [
            str(_attr(d, "symbol", "") or "").strip()
            for d in decision_list
            if str(_attr(d, "symbol", "") or "").strip()
        ]
        latest_open: dict[str, Any] = {}
        if symbols:
            rows = (
                session.query(HoldingThesisRecord)
                .filter(
                    HoldingThesisRecord.is_open == True,  # noqa: E712
                    HoldingThesisRecord.symbol.in_(sorted(set(symbols))),
                )
                .order_by(
                    HoldingThesisRecord.entry_date.desc(),
                    HoldingThesisRecord.id.desc(),
                )
                .all()
            )
            for row in rows:
                if row.symbol not in latest_open:
                    latest_open[row.symbol] = row

        for decision in decision_list:
            symbol = str(_attr(decision, "symbol", "") or "").strip()
            if not symbol:
                continue
            state = str(_attr(decision, "thesis_state", "") or "").strip()
            if state not in _VALID_THESIS_STATES:
                result["errors"].append(f"{symbol}: 非法 thesis_state={state!r}")
                continue
            row = latest_open.get(symbol)
            if row is None:
                # 无入口锚的持仓不凭空造 thesis（只更新已有行）
                continue
            try:
                row.lifecycle_state = state
                row.is_open = state != "closed"
                if state == "intact":
                    row.drift_watch_since = None
                    row.drift_family = None
                elif state == "drift_watch":
                    if row.drift_watch_since is None:
                        row.drift_watch_since = as_of_date
                result["updated"] += 1
                if state == "closed":
                    result["closed"] += 1
            except Exception as exc:  # noqa: BLE001 — 单行失败不拖垮其余持仓
                logger.warning("[Node7] 持仓论点状态更新失败（跳过）: %s - %s", symbol, exc)
                result["errors"].append(f"{symbol}: {exc}")

        # ── 2) 当日买入锚 UPSERT（symbol + as_of 唯一）──
        # sessionmaker 为 autoflush=False，先记内存引用避免同日重复条目查不到刚 add 的行
        pending_buys: dict[str, Any] = {}
        for entry in (buy_entries or []):
            symbol = str(_attr(entry, "symbol", "") or "").strip()
            if not symbol:
                result["errors"].append("buy_entry: 缺少 symbol")
                continue
            sector_name = str(_attr(entry, "sector_name", "") or "").strip()
            family_name = str(_attr(entry, "family_name", "") or "").strip()
            entry_price = _to_float(_attr(entry, "entry_price", 0.0), 0.0)
            composite = _to_optional_float(_attr(entry, "composite_at_entry", None))
            catalyst_event_id = _attr(entry, "catalyst_event_id", None) or None
            try:
                existing = pending_buys.get(symbol)
                if existing is None:
                    existing = (
                        session.query(HoldingThesisRecord)
                        .filter(
                            HoldingThesisRecord.symbol == symbol,
                            HoldingThesisRecord.entry_date == as_of_date,
                        )
                        .first()
                    )
                if existing is not None:
                    if sector_name:
                        existing.sector_name = sector_name
                    if family_name:
                        existing.family_name = family_name
                    existing.entry_price = entry_price
                    existing.composite_at_entry = composite
                    existing.source = "got_buy"
                    existing.lifecycle_state = "intact"
                    existing.is_open = True
                    existing.drift_watch_since = None
                    existing.drift_family = None
                    existing.catalyst_event_id = catalyst_event_id
                    logger.info(
                        "[Node7] 持仓论点已更新（同日重跑）: %s @ %s", symbol, as_of_date
                    )
                else:
                    record = HoldingThesisRecord(
                        symbol=symbol,
                        sector_name=sector_name or family_name,
                        family_name=family_name or sector_name,
                        entry_date=as_of_date,
                        entry_price=entry_price,
                        composite_at_entry=composite,
                        source="got_buy",
                        lifecycle_state="intact",
                        catalyst_event_id=catalyst_event_id,
                        is_open=True,
                    )
                    session.add(record)
                    pending_buys[symbol] = record
                    result["created"] += 1
                    logger.info("[Node7] 持仓论点已创建: %s @ %s", symbol, as_of_date)
            except Exception as exc:  # noqa: BLE001 — 单条失败仅留痕
                logger.warning("[Node7] 持仓论点买入锚写入失败（跳过）: %s - %s", symbol, exc)
                result["errors"].append(f"{symbol}: {exc}")

        if own_session:
            session.commit()
        else:
            # 外部 session 生命周期归调用方；flush 仅让本次写入对调用方可见
            session.flush()

    except Exception as exc:  # noqa: BLE001 — 写库整体失败降级，不阻断 Phase 2
        logger.warning("[Node7] 持仓论点四态写入失败（降级，不阻塞 Phase 2）: %s", exc)
        result["errors"].append(str(exc))
        result["updated"] = 0
        result["created"] = 0
        result["closed"] = 0
        if own_session and session is not None:
            try:
                session.rollback()
            except Exception:  # noqa: BLE001
                pass

    finally:
        if own_session and session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass

    return result


def close_orphan_theses(
    active_symbols: Iterable[str],
    as_of: date,
    session: Any = None,
) -> dict:
    """清理不在权威持仓集合中的 open thesis（清仓后的孤立论点）。

    - ``active_symbols`` 为空表示当前无持仓，全部 open thesis 视为孤立行；
    - 仅置 ``is_open=False`` 与 ``lifecycle_state='closed'``，保留其余复盘字段；
    - 一律 fail-open：异常仅 ``logger.warning``，返回 ``{closed, symbols, errors}``；
    - 外部 session 生命周期归调用方（只 flush，不 commit/close）；自身 session 自行
      commit/close，失败回滚，closed 只反映已提交行数。
    """
    as_of_date = _coerce_as_of(as_of)
    result: dict[str, Any] = {"closed": 0, "symbols": [], "errors": []}

    normalized: set[str] = set()
    for raw in active_symbols or []:
        if raw is None:
            continue
        symbol = str(raw).strip()
        if symbol:
            normalized.add(symbol)

    own_session = session is None
    try:
        from src.storage import DatabaseManager, HoldingThesisRecord

        if own_session:
            session = DatabaseManager().get_session()

        query = session.query(HoldingThesisRecord).filter(
            HoldingThesisRecord.is_open == True,  # noqa: E712
        )
        if normalized:
            query = query.filter(HoldingThesisRecord.symbol.notin_(sorted(normalized)))
        rows = query.all()

        closed_symbols: set[str] = set()
        for row in rows:
            row.is_open = False
            row.lifecycle_state = "closed"
            closed_symbols.add(str(row.symbol))
            result["closed"] += 1

        if own_session:
            session.commit()
        else:
            session.flush()

        result["symbols"] = sorted(closed_symbols)
        if result["closed"]:
            logger.info(
                "[Node7] 孤立持仓论点已闭环: closed=%d as_of=%s",
                result["closed"],
                as_of_date,
            )
    except Exception as exc:  # noqa: BLE001 — 清理失败降级，绝不阻断 Phase 2
        logger.warning(
            "[Node7] 孤立持仓论点清理失败（降级，不阻塞 Phase 2）: %s", exc
        )
        result["errors"].append(str(exc))
        result["closed"] = 0
        result["symbols"] = []
        if own_session and session is not None:
            try:
                session.rollback()
            except Exception:  # noqa: BLE001
                pass
    finally:
        if own_session and session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass

    return result


# ── 局部 LLM 复核（纯影子，绝不改决策）──


def _default_llm_call(prompt: str, timeout_s: float) -> str:
    """默认 LLM 入口：惰性导入，避免无 LLM 依赖的纯函数测试被拖入。"""
    from src.agent.llm_adapter import LLMToolAdapter

    response = LLMToolAdapter().call_text(
        [{"role": "user", "content": prompt}],
        temperature=0.2,
        timeout=timeout_s,
    )
    return str(getattr(response, "content", "") or "")


def _strip_json_fences(text: str) -> str:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        if text.endswith("```"):
            text = text[:-3]
    return text.strip()


def _build_shadow_prompt(decision: HoldingDecision, regime: str) -> str:
    # decision.reason 已包含告警理由与盈亏，作为唯一证据来源，避免额外 IO
    reasons = str(_attr(decision, "reason", "") or "").strip() or "无明细"
    return (
        "你是 A 股持仓风险复核助手。只输出严格 JSON，不要 markdown 代码块或解释。\n"
        f"市场体制: {regime}\n"
        f"持仓: {decision.name}({decision.symbol}) 板块: {decision.sector_name or '未知'}\n"
        f"数量: {decision.quantity} 股，成本: {decision.avg_cost:.3f}，"
        f"现价: {decision.last_price:.3f}，浮动盈亏: {decision.pnl_pct_decimal:.2%}\n"
        f"确定性动作: {decision.action}，原因码: {decision.reason_code}，"
        f"告警级别: {decision.alert_level}\n"
        f"告警理由: {reasons}\n"
        "请结合成本安全垫与告警证据，判断应 HOLD / REDUCE / EXIT。\n"
        '输出格式: {"action":"HOLD|REDUCE|EXIT","reason":"不超过60字"}'
    )


def review_holdings_llm_shadow(
    decisions: Iterable[HoldingDecision],
    regime: str,
    llm_call: Optional[Any] = None,
    max_targets: int = 3,
    timeout_s: float = 10.0,
) -> dict:
    """对红灯持仓做局部 LLM 复核留痕（纯影子，任何异常都不外抛）。

    仅覆盖 ``alert_level in {alert, reduce}`` 且未触发硬止损的持仓；
    结果只写入 ``holdings_llm_review_shadow``，不修改 ``HoldingDecision``。
    """
    enabled = os.getenv(SHADOW_ENV_KEY, "1") == "1"
    if not enabled:
        return {
            "mode": "shadow",
            "enabled": False,
            "reviewed": 0,
            "items": [],
            "note": "GOT_HOLDINGS_LLM_REVIEW_SHADOW=0",
        }

    decision_list = list(decisions or [])
    stop_loss_skipped = [
        d
        for d in decision_list
        if str(_attr(d, "alert_level", "hold") or "hold").strip().lower()
        in {"alert", "reduce"}
        and str(_attr(d, "reason_code", "") or "").strip() == "stop_loss"
    ]
    targets = [
        d
        for d in decision_list
        if str(_attr(d, "alert_level", "hold") or "hold").strip().lower()
        in {"alert", "reduce"}
        and str(_attr(d, "reason_code", "") or "").strip() != "stop_loss"
    ]

    try:
        cap = max(0, int(max_targets))
    except (TypeError, ValueError):
        cap = 0
    reviewed_targets = targets[:cap]
    skipped = max(0, len(targets) - len(reviewed_targets))

    call = llm_call
    if call is None:
        call = lambda prompt: _default_llm_call(prompt, timeout_s)  # noqa: E731

    items: list[dict] = []
    for decision in reviewed_targets:
        symbol = str(_attr(decision, "symbol", "") or "").strip()
        item: dict = {
            "symbol": symbol,
            "name": str(_attr(decision, "name", "") or ""),
            "alert_level": str(_attr(decision, "alert_level", "") or ""),
            "deterministic_action": str(_attr(decision, "action", "") or ""),
            "shadow_action": None,
            "shadow_reason": "",
            "error": None,
        }
        try:
            prompt = _build_shadow_prompt(decision, regime)
            raw = call(prompt)
            if hasattr(raw, "content"):
                raw = getattr(raw, "content", "")
            text = _strip_json_fences(str(raw or ""))
            payload = json.loads(text)
            if not isinstance(payload, Mapping):
                raise ValueError("LLM 输出不是 JSON 对象")
            action = str(payload.get("action", "") or "").strip().upper()
            if action not in _VALID_SHADOW_ACTIONS:
                raise ValueError(f"非法 shadow action={action!r}")
            item["shadow_action"] = action
            item["shadow_reason"] = str(payload.get("reason", "") or "").strip()
        except Exception as exc:  # noqa: BLE001 — 影子失败仅记录，绝不外抛
            item["error"] = str(exc) or exc.__class__.__name__
        items.append(item)

    stop_loss_symbols = [
        str(_attr(d, "symbol", "") or "").strip()
        for d in stop_loss_skipped
        if str(_attr(d, "symbol", "") or "").strip()
    ]
    reason_parts: list[str] = []
    if skipped:
        reason_parts.append(f"超过 max_targets={cap} 上限，{skipped} 只未复核")
    if stop_loss_symbols:
        reason_parts.append(
            f"硬止损跳过 {len(stop_loss_symbols)} 只（{'、'.join(stop_loss_symbols)}）"
        )
    skipped_reason = "；".join(reason_parts)
    return {
        "mode": "shadow",
        "enabled": True,
        "reviewed": len(items),
        "skipped": str(skipped),
        "skipped_stop_loss": str(len(stop_loss_skipped)),
        "skipped_stop_loss_symbols": stop_loss_symbols,
        "skipped_reason": skipped_reason,
        "items": items,
        "note": "纯影子：仅留痕供前瞻审计，不改变 allocation/持仓处置",
    }
