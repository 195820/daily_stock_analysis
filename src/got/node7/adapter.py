# -*- coding: utf-8 -*-
"""Node 7 输入适配层：只读提取 Phase 1 的五项隔离输入。

本模块是 Phase 1 与 Phase 2 之间唯一的数据入口。Node 7 其余模块不得
绕过本适配器直接读取 Node 1–5 的原始字段；适配器本身也不做任何决策。

五项输入：

1. ``regime``：``unified.market_regime.regime``；
2. ``final_position_limit``：``unified.final_position_limit``（严禁读
   ``node6_v5_meta["position_limit"]``）；
3. ``actionable_boards``：``unified.confirmed_sectors`` 中
   ``classification == "actionable"`` 的板块（使用 ``sector_code`` 命名空间）；
4. ``watch_alerts``：``unified.node6_v5_meta["watch_alerts"]`` 中
   ``level != "hold"`` 的持仓红灯；
5. ``board_members`` / ``supply_stocks``：当日 PIT 成分股与
   ``sector_context.defensive_supply["stocks"]`` 个股卫生底表。

适配层纯本地只读：不写数据库、不触网、不调用 LLM；任何缺失或结构异常
一律 fail-open（返回空映射并 ``logger.warning``），绝不向上抛异常。
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

logger = logging.getLogger(__name__)

__all__ = [
    "BoardSpec",
    "WatchAlert",
    "Phase2Inputs",
    "Phase2InputAdapter",
]

_ALERT_LEVELS = frozenset({"alert", "reduce"})
_ALERT_LEVEL_RANK = {"alert": 1, "reduce": 2}


@dataclass(frozen=True)
class BoardSpec:
    """可买板块的最小描述（排序依据仅为 composite_score）。"""

    board_code: str  # SectorIntel.sector_code（不是 board_code）
    board_name: str  # SectorIntel.sector_name
    composite_score: float = 0.0  # 仅用于排序


@dataclass(frozen=True)
class WatchAlert:
    """持仓红灯（只保留 alert / reduce 两级）。"""

    code: str
    level: str  # "alert" | "reduce"
    name: str = ""
    sector_name: str = ""
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class Phase2Inputs:
    """Phase 2 唯一允许消费的五项隔离输入。"""

    as_of: date
    regime: str  # bull / transition / bear
    final_position_limit: float  # 0..1，来自 unified.final_position_limit
    actionable_boards: tuple[BoardSpec, ...]
    board_members: Mapping[str, tuple[str, ...]]  # board_code -> stock codes
    supply_stocks: Mapping[str, Mapping[str, Any]]  # stock code -> defensive_supply row
    watch_alerts: Mapping[str, WatchAlert]  # code -> alert，level != "hold"


class Phase2InputAdapter:
    """从 ``UnifiedContext`` / ``SectorContext`` 提取 Phase 2 输入。"""

    @classmethod
    def from_contexts(
        cls,
        unified: Any,
        sector_context: Any,
        as_of: Any = None,
    ) -> Phase2Inputs:
        """只读提取五项输入；不修改传入的 context。"""
        day = _coerce_as_of(as_of)
        boards = _extract_actionable_boards(unified)
        return Phase2Inputs(
            as_of=day,
            regime=_extract_regime(unified),
            final_position_limit=_extract_position_limit(unified),
            actionable_boards=boards,
            board_members=_extract_board_members(day, boards),
            supply_stocks=_extract_supply_stocks(sector_context),
            watch_alerts=_extract_watch_alerts(unified),
        )


# ---------------------------------------------------------------------------
# 通用只读工具（dict / Pydantic 模型统一视图）
# ---------------------------------------------------------------------------


def _get(obj: Any, key: str, default: Any = None) -> Any:
    """统一读取 dict / 对象字段；不展开模型、不写回源对象。"""
    if obj is None:
        return default
    try:
        if isinstance(obj, Mapping):
            return obj.get(key, default)
        return getattr(obj, key, default)
    except Exception:
        return default


def _to_float(value: Any, default: float = 0.0) -> float:
    """宽松转 float；无法解析或非有限值返回 default。"""
    try:
        number = float(value)
    except Exception:
        return default
    if not math.isfinite(number):
        return default
    return number


def _norm_stock_code(value: Any) -> str:
    """个股代码归一化：纯数字补足 6 位；带交易所后缀时取前缀纯数字。"""
    text = str(value if value is not None else "").strip()
    if not text:
        return ""
    if text.endswith(".0"):
        text = text[:-2]
    if "." in text:
        head = text.split(".", 1)[0]
        if head.isdigit():
            text = head
    if text.isdigit():
        return text.zfill(6)
    return text


def _coerce_as_of(value: Any) -> date:
    """把 as_of 归一为 date；无法解析时回退当日并告警。"""
    if value is None:
        return date.today()
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return date.today()
    if len(text) >= 8 and text[:8].isdigit():
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            logger.warning("[Node7Adapter] as_of 无法解析为日期: %r，回退当日", value)
            return date.today()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        logger.warning("[Node7Adapter] as_of 无法解析为日期: %r，回退当日", value)
        return date.today()


# ---------------------------------------------------------------------------
# 1. regime / final_position_limit
# ---------------------------------------------------------------------------


def _extract_regime(unified: Any) -> str:
    """``unified.market_regime.regime``；缺失回退 ``transition``。"""
    market_regime = _get(unified, "market_regime", None)
    raw = _get(market_regime, "regime", None)
    text = str(raw).strip().lower() if raw is not None else ""
    if not text:
        logger.warning("[Node7Adapter] market_regime.regime 缺失，回退 transition")
        return "transition"
    return text


def _extract_position_limit(unified: Any) -> float:
    """``unified.final_position_limit`` → 截断到 [0, 1]。"""
    raw = _get(unified, "final_position_limit", None)
    if raw is None:
        logger.warning("[Node7Adapter] final_position_limit 缺失，回退 0")
        return 0.0
    value = _to_float(raw, 0.0)
    return min(1.0, max(0.0, value))


# ---------------------------------------------------------------------------
# 2. 可买板块
# ---------------------------------------------------------------------------


def _extract_actionable_boards(unified: Any) -> tuple[BoardSpec, ...]:
    """仅保留 classification=actionable 且有 sector_code 的板块。"""
    confirmed = _get(unified, "confirmed_sectors", None)
    if confirmed is None:
        logger.warning("[Node7Adapter] confirmed_sectors 缺失，无可用板块")
        return ()
    if not isinstance(confirmed, Iterable) or isinstance(confirmed, (str, bytes, Mapping)):
        logger.warning(
            "[Node7Adapter] confirmed_sectors 结构异常: %s，无可用板块",
            type(confirmed).__name__,
        )
        return ()

    by_code: dict[str, BoardSpec] = {}
    for intel in confirmed:
        try:
            classification = str(_get(intel, "classification", "") or "").strip().lower()
            if classification != "actionable":
                continue
            code = str(_get(intel, "sector_code", "") or "").strip()
            if not code:
                continue
            name = str(_get(intel, "sector_name", "") or "").strip() or code
            score = _to_float(_get(intel, "composite_score", 0.0), 0.0)
        except Exception as exc:
            logger.warning("[Node7Adapter] confirmed_sectors 单行不可读（已跳过）: %s", exc)
            continue
        existing = by_code.get(code)
        if existing is None:
            by_code[code] = BoardSpec(
                board_code=code,
                board_name=name,
                composite_score=score,
            )
        elif score > existing.composite_score:
            by_code[code] = BoardSpec(
                board_code=code,
                board_name=name,
                composite_score=score,
            )

    return tuple(
        sorted(by_code.values(), key=lambda board: (-board.composite_score, board.board_code))
    )


# ---------------------------------------------------------------------------
# 3. 持仓红灯
# ---------------------------------------------------------------------------


def _as_reasons(value: Any) -> tuple[str, ...]:
    """原因码归一为去空字符串元组；字符串按单条处理。"""
    if value is None:
        return ()
    if isinstance(value, str):
        text = value.strip()
        return (text,) if text else ()
    if not isinstance(value, Iterable):
        return ()
    reasons: list[str] = []
    for item in value:
        text = str(item).strip() if item is not None else ""
        if text:
            reasons.append(text)
    return tuple(reasons)


def _extract_watch_alerts(unified: Any) -> Mapping[str, WatchAlert]:
    """从 ``node6_v5_meta["watch_alerts"]`` 提取 alert/reduce，reduce 优先去重。"""
    meta = _get(unified, "node6_v5_meta", None)
    if meta is None:
        logger.warning("[Node7Adapter] node6_v5_meta 缺失，无持仓红灯")
        return {}
    alerts = _get(meta, "watch_alerts", None)
    if alerts is None:
        logger.warning("[Node7Adapter] node6_v5_meta.watch_alerts 缺失，无持仓红灯")
        return {}
    if not isinstance(alerts, Iterable) or isinstance(alerts, (str, bytes, Mapping)):
        logger.warning(
            "[Node7Adapter] watch_alerts 结构异常: %s，无持仓红灯",
            type(alerts).__name__,
        )
        return {}

    extracted: dict[str, WatchAlert] = {}
    for item in alerts:
        try:
            code = _norm_stock_code(_get(item, "code", ""))
            level = str(_get(item, "level", "") or "").strip().lower()
            if not code or level not in _ALERT_LEVELS:
                continue
            name = str(_get(item, "name", "") or "").strip()
            sector_name = str(_get(item, "sector_name", "") or "").strip()
            alert = WatchAlert(
                code=code,
                level=level,
                name=name,
                sector_name=sector_name,
                reasons=_as_reasons(_get(item, "reasons", None)),
            )
        except Exception as exc:
            logger.warning("[Node7Adapter] watch_alerts 单行不可读（已跳过）: %s", exc)
            continue
        existing = extracted.get(code)
        if existing is None or _ALERT_LEVEL_RANK[level] > _ALERT_LEVEL_RANK[existing.level]:
            extracted[code] = alert
    return extracted


# ---------------------------------------------------------------------------
# 4. PIT 板块成分股
# ---------------------------------------------------------------------------


def _codes_of(payload: Any) -> Any:
    """从成分 payload 取 ``codes``（dict 键或对象属性）。"""
    if payload is None:
        return None
    if isinstance(payload, Mapping):
        return payload.get("codes")
    return getattr(payload, "codes", None)


def _extract_board_members(
    as_of: date,
    boards: tuple[BoardSpec, ...],
) -> Mapping[str, tuple[str, ...]]:
    """按当日 PIT 元数据加载可买板块成分股；单板块失败跳过，全局失败空映射。"""
    if not boards:
        return {}
    try:
        from src.got.node2.sector_tiers import load_tier_metadata
    except Exception as exc:  # pragma: no cover - 依赖缺失时的 fail-open
        logger.warning("[Node7Adapter] 无法导入 load_tier_metadata（已降级为空映射）: %s", exc)
        return {}

    try:
        metadata = load_tier_metadata(as_of=as_of)
    except Exception as exc:
        logger.warning("[Node7Adapter] load_tier_metadata(as_of=%s) 失败（已降级为空映射）: %s", as_of, exc)
        return {}

    members = _get(metadata, "members", None)
    if not isinstance(members, Mapping):
        logger.warning(
            "[Node7Adapter] PIT 元数据 members 结构异常: %s，已降级为空映射",
            type(members).__name__,
        )
        return {}

    # board_code -> 原始 SectorIntel 代码（成员表键可能已被补零归一）
    actionable: dict[str, str] = {}
    for board in boards:
        actionable.setdefault(_norm_stock_code(board.board_code), board.board_code)

    try:
        member_items = list(members.items())
    except Exception as exc:
        logger.warning("[Node7Adapter] PIT 成分表不可遍历（已降级为空映射）: %s", exc)
        return {}

    result: dict[str, tuple[str, ...]] = {}
    for metadata_code, payload in member_items:
        try:
            normalized_board = _norm_stock_code(metadata_code)
            if normalized_board not in actionable:
                continue
            output_code = actionable[normalized_board]
            raw_codes = _codes_of(payload)
            if raw_codes is None:
                logger.warning(
                    "[Node7Adapter] 板块 %s 成分 payload 缺少 codes，该板块按空成分处理",
                    output_code,
                )
                result[output_code] = ()
                continue
            if isinstance(raw_codes, str):
                raw_codes = (raw_codes,)
            elif not isinstance(raw_codes, Iterable):
                logger.warning(
                    "[Node7Adapter] 板块 %s 成分 codes 结构异常: %s，该板块按空成分处理",
                    output_code,
                    type(raw_codes).__name__,
                )
                result[output_code] = ()
                continue

            seen: set[str] = set()
            codes: list[str] = []
            for raw in raw_codes:
                code = _norm_stock_code(raw)
                if not code or code in seen:
                    continue
                seen.add(code)
                codes.append(code)
            result[output_code] = tuple(codes)
        except Exception as exc:
            logger.warning(
                "[Node7Adapter] 板块 %s 成分读取失败（该板块按空成分处理）: %s",
                metadata_code,
                exc,
            )
            continue
    return result


# ---------------------------------------------------------------------------
# 5. 个股卫生底表
# ---------------------------------------------------------------------------


def _supply_mapping(raw: Any) -> Any:
    """把 defensive_supply 归一为 ``{"stocks": ...}`` 视图。"""
    if raw is None:
        return None
    if isinstance(raw, Mapping):
        return raw
    try:
        stocks = getattr(raw, "stocks", None)
    except Exception:
        stocks = None
    if stocks is not None:
        return {"stocks": stocks}
    try:
        to_dict = getattr(raw, "to_dict", None)
    except Exception:
        return None
    if callable(to_dict):
        try:
            data = to_dict()
        except Exception:
            return None
        return data if isinstance(data, Mapping) else None
    return None


def _row_mapping(row: Any) -> Mapping[str, Any] | None:
    """个股行归一为只读映射（支持 Pydantic v2/兼容 dict 对象）。"""
    if isinstance(row, Mapping):
        return row
    try:
        model_dump = getattr(row, "model_dump", None)
    except Exception:
        return None
    if callable(model_dump):
        try:
            data = model_dump()
        except Exception:
            return None
        return data if isinstance(data, Mapping) else None
    return None


def _extract_supply_stocks(sector_context: Any) -> Mapping[str, Mapping[str, Any]]:
    """``sector_context.defensive_supply["stocks"]``；失败 → {} + warning。"""
    raw = _get(sector_context, "defensive_supply", None)
    payload = _supply_mapping(raw)
    if payload is None:
        logger.warning("[Node7Adapter] defensive_supply 缺失或结构不可读，个股卫生底表为空")
        return {}
    stocks = payload.get("stocks")
    if not isinstance(stocks, Mapping):
        logger.warning(
            "[Node7Adapter] defensive_supply.stocks 结构异常: %s，个股卫生底表为空",
            type(stocks).__name__,
        )
        return {}

    result: dict[str, Mapping[str, Any]] = {}
    skipped = 0
    try:
        for raw_code, row in stocks.items():
            code = _norm_stock_code(raw_code)
            if not code:
                continue
            mapping_row = _row_mapping(row)
            if mapping_row is None:
                skipped += 1
                continue
            result[code] = mapping_row
    except Exception as exc:
        logger.warning("[Node7Adapter] defensive_supply.stocks 读取失败（已降级为空映射）: %s", exc)
        return {}
    if skipped:
        logger.warning(
            "[Node7Adapter] defensive_supply.stocks 有 %d 行结构不可读，已跳过",
            skipped,
        )
    return result
