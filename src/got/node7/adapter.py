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

import json
import logging
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

logger = logging.getLogger(__name__)

__all__ = [
    "BoardAlertFact",
    "BoardSpec",
    "WatchAlert",
    "Phase2Inputs",
    "Phase2InputAdapter",
]

_ALERT_LEVELS = frozenset({"alert", "reduce"})
_ALERT_LEVEL_RANK = {"alert": 1, "reduce": 2}


@dataclass(frozen=True)
class BoardSpec:
    """可买板块的最小描述（按 composite_score 与 Node 6 selection_rank 排序）。"""

    board_code: str  # SectorIntel.sector_code（不是 board_code）
    board_name: str  # SectorIntel.sector_name
    composite_score: float = 0.0  # 一级排序
    selection_rank: Optional[int] = None  # Node 6 确定性二级排序位次


@dataclass(frozen=True)
class BoardAlertFact:
    """Node 6 按板输出的结构化告警事实（只读快照，供 Node 7 按 L1/L2/L3 裁决）。"""

    code: str  # board_code
    name: str = ""  # board_name
    capital_phase: str = ""
    fading: bool = False
    crowded_divergence: bool = False
    distribution_risk: bool = False
    sector_negative: bool = False
    sector_veto_shell: bool = False
    capital_distributing: bool = False
    capital_alert: bool = False
    capital_alert_high: bool = False
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class WatchAlert:
    """持仓红灯（只保留 alert / reduce 两级）。"""

    code: str
    level: str  # "alert" | "reduce"
    name: str = ""
    sector_name: str = ""
    reasons: tuple[str, ...] = ()
    board_facts: tuple[BoardAlertFact, ...] = ()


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
    # 持仓主/辅驱动板证据：symbol -> board_code -> 归一化卡片（纯只读）
    holding_board_cards: Mapping[str, Mapping[str, Mapping[str, Any]]] = field(
        default_factory=dict
    )
    blocked_symbols: tuple[str, ...] = ()


class Phase2InputAdapter:
    """从 ``UnifiedContext`` / ``SectorContext`` 提取 Phase 2 输入。"""

    @classmethod
    def from_contexts(
        cls,
        unified: Any,
        sector_context: Any,
        as_of: Any = None,
        *,
        holdings: Any = None,
        theses: Any = None,
        news_context: Any = None,
    ) -> Phase2Inputs:
        """只读提取五项输入 + 持仓驱动板证据；不修改传入的 context。"""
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
            holding_board_cards=_extract_holding_board_cards(
                unified,
                sector_context,
                day,
                holdings=holdings,
                theses=theses,
            ),
            blocked_symbols=_extract_blocked_symbols(news_context),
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
            raw_rank = _get(intel, "selection_rank", None)
            selection_rank: Optional[int] = None
            if raw_rank is not None and not isinstance(raw_rank, bool):
                try:
                    parsed_rank = int(raw_rank)
                    if parsed_rank > 0:
                        selection_rank = parsed_rank
                except (TypeError, ValueError):
                    selection_rank = None
        except Exception as exc:
            logger.warning("[Node7Adapter] confirmed_sectors 单行不可读（已跳过）: %s", exc)
            continue
        existing = by_code.get(code)
        if existing is None:
            by_code[code] = BoardSpec(
                board_code=code,
                board_name=name,
                composite_score=score,
                selection_rank=selection_rank,
            )
        elif score > existing.composite_score or (
            score == existing.composite_score
            and selection_rank is not None
            and (existing.selection_rank is None or selection_rank < existing.selection_rank)
        ):
            by_code[code] = BoardSpec(
                board_code=code,
                board_name=name,
                composite_score=score,
                selection_rank=selection_rank,
            )

    return tuple(
        sorted(
            by_code.values(),
            key=lambda board: (
                -board.composite_score,
                board.selection_rank if board.selection_rank is not None else 10**9,
                board.board_code,
            ),
        )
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


def _fact_flag(value: Any) -> bool:
    """结构化事实布尔容错：支持 bool / 数值 / 数值字符串 / true 词表。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return False
        return math.isfinite(number) and number != 0.0
    text = str(value).strip().lower()
    if not text:
        return False
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off", "none"}:
        return False
    try:
        number = float(text)
    except ValueError:
        return False
    return math.isfinite(number) and number != 0.0


def _parse_board_alert_facts(value: Any) -> tuple[BoardAlertFact, ...]:
    """解析 watch_alert.board_facts；缺失/非法降级为空 tuple，单行异常跳过。"""
    if value is None or isinstance(value, (str, bytes, bytearray, Mapping)):
        return ()
    if not isinstance(value, Iterable):
        return ()
    try:
        rows = list(value)
    except Exception:
        return ()
    facts: list[BoardAlertFact] = []
    for row in rows:
        try:
            code = _norm_board_code(
                _get(row, "board_code", None) or _get(row, "code", None)
            )
            if not code:
                continue
            name = _opt_text(
                _get(row, "board_name", None) or _get(row, "name", None)
            )
            facts.append(
                BoardAlertFact(
                    code=code,
                    name=name,
                    capital_phase=_opt_text(
                        _get(row, "capital_phase", None)
                    ).lower(),
                    fading=_fact_flag(_get(row, "fading", False)),
                    crowded_divergence=_fact_flag(
                        _get(row, "crowded_divergence", False)
                    ),
                    distribution_risk=_fact_flag(
                        _get(row, "distribution_risk", False)
                    ),
                    sector_negative=_fact_flag(
                        _get(row, "sector_negative", False)
                    ),
                    sector_veto_shell=_fact_flag(
                        _get(row, "sector_veto_shell", False)
                    ),
                    capital_distributing=_fact_flag(
                        _get(row, "capital_distributing", False)
                    ),
                    capital_alert=_fact_flag(_get(row, "capital_alert", False)),
                    capital_alert_high=_fact_flag(
                        _get(row, "capital_alert_high", False)
                    ),
                    reasons=_as_reasons(_get(row, "reasons", None)),
                )
            )
        except Exception as exc:  # noqa: BLE001 — 单板事实不可读仅跳过
            logger.warning(
                "[Node7Adapter] watch_alerts.board_facts 单行不可读（已跳过）: %s",
                exc,
            )
            continue
    return tuple(facts)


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
                board_facts=_parse_board_alert_facts(
                    _get(item, "board_facts", None)
                ),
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


# ---------------------------------------------------------------------------
# 6. 持仓驱动板证据（主/辅板卡片）
# ---------------------------------------------------------------------------


def _norm_board_code(value: Any) -> str:
    """板块代码归一化（去掉交易所/浮点尾巴；纯数字补足 6 位）。"""
    return _norm_stock_code(value)


def _opt_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _opt_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _truthy_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _opt_bool(value: Any) -> bool | None:
    if value is None:
        return None
    return _truthy_flag(value)


def _merge_field(entry: dict[str, Any], key: str, value: Any) -> None:
    """仅写入非 None 且非空字符串的字段，避免低优先级源覆盖已有证据。"""
    if value is None:
        return
    if isinstance(value, str) and not value.strip():
        return
    entry[key] = value


def _iter_rows(value: Any) -> list[Any]:
    if value is None or isinstance(value, (str, bytes, Mapping)):
        return []
    if isinstance(value, Iterable):
        try:
            return list(value)
        except Exception:
            return []
    return []


def _merge_intel_source(meta: dict[str, dict[str, Any]], rows: Any) -> None:
    for intel in _iter_rows(rows):
        try:
            raw_code = _get(intel, "sector_code", None) or _get(intel, "code", None)
            code = _opt_text(raw_code)
            if not code:
                continue
            norm = _norm_board_code(code)
            entry = meta.setdefault(
                norm, {"board_code": code, "board_name": ""}
            )
            _merge_field(entry, "board_name", _opt_text(_get(intel, "sector_name", None)))
            for key in (
                "phase",
                "composite_score",
                "classification",
                "lane_hint",
                "capital_phase",
                "capital_semantic_card",
                "capital_game_card",
                "tech_supply_card",
                "crowding_tag",
                "verify_label",
                "ma60_bias",
                "lifecycle",
            ):
                _merge_field(entry, key, _get(intel, key, None))
        except Exception as exc:  # noqa: BLE001 — 单行失败仅跳过
            logger.warning("[Node7Adapter] 板块情报行不可读（已跳过）: %s", exc)


def _merge_supply_sectors(meta: dict[str, dict[str, Any]], sector_context: Any) -> None:
    raw = _get(sector_context, "defensive_supply", None)
    payload = _supply_mapping(raw)
    if not isinstance(payload, Mapping):
        return
    sectors = payload.get("sectors")
    if not isinstance(sectors, Mapping):
        return
    for raw_code, raw_row in sectors.items():
        try:
            row = _row_mapping(raw_row)
            if row is None:
                continue
            code = _opt_text(row.get("code")) or _opt_text(raw_code)
            if not code:
                continue
            norm = _norm_board_code(code)
            entry = meta.setdefault(
                norm, {"board_code": code, "board_name": ""}
            )
            _merge_field(entry, "board_name", _opt_text(row.get("name")))
            for key in (
                "tier",
                "ma60_position",
                "ma60_bias_pct",
                "distribution_risk",
                "semantic_card",
                "soft_downgrade",
                "crowded_divergence",
                "turnover_share_pct60",
            ):
                _merge_field(entry, key, row.get(key))
        except Exception as exc:  # noqa: BLE001 — 单行失败仅跳过
            logger.warning("[Node7Adapter] defensive_supply.sectors 行不可读（已跳过）: %s", exc)


def _merge_features(meta: dict[str, dict[str, Any]], sector_context: Any) -> None:
    for feature in _iter_rows(_get(sector_context, "features", None)):
        try:
            code = _opt_text(_get(feature, "code", None) or _get(feature, "board_code", None))
            if not code:
                continue
            norm = _norm_board_code(code)
            entry = meta.setdefault(
                norm, {"board_code": code, "board_name": ""}
            )
            _merge_field(entry, "board_name", _opt_text(_get(feature, "name", None)))
            for key in ("lane_hint", "strength_score", "lifecycle"):
                _merge_field(entry, key, _get(feature, key, None))
        except Exception as exc:  # noqa: BLE001 — 单行失败仅跳过
            logger.warning("[Node7Adapter] features 行不可读（已跳过）: %s", exc)


def _merge_excluded_and_soft(meta: dict[str, dict[str, Any]], unified: Any) -> None:
    meta_obj = _get(unified, "node6_v5_meta", None)
    excluded = _get(meta_obj, "excluded", None)
    if isinstance(excluded, Mapping):
        for raw_code, raw_reason in excluded.items():
            code = _opt_text(raw_code)
            if not code:
                continue
            norm = _norm_board_code(code)
            entry = meta.setdefault(norm, {"board_code": code, "board_name": ""})
            reason = _opt_text(raw_reason)
            if reason:
                entry["excluded_reason"] = reason
            if "negative_catalyst" in reason.lower():
                entry["sector_negative"] = True
    soft = _get(meta_obj, "soft_downgrade", None)
    for raw_code in _iter_rows(soft):
        code = _opt_text(raw_code)
        if not code:
            continue
        norm = _norm_board_code(code)
        entry = meta.setdefault(norm, {"board_code": code, "board_name": ""})
        entry["soft_downgrade"] = True


def _extract_holding_boards(holdings: Any, theses: Any) -> dict[str, list[str]]:
    """返回 symbol -> 板块代码列表（保留输入顺序并去重）。"""
    symbol_boards: dict[str, list[str]] = {}

    def _add(symbol: Any, boards: Any = ()) -> None:
        sym = _norm_stock_code(_opt_text(symbol))
        if not sym:
            return
        bucket = symbol_boards.setdefault(sym, [])
        for raw in _iter_rows(boards):
            board = _opt_text(raw)
            if board and board not in bucket:
                bucket.append(board)

    # 1) theses：键即 symbol（也兼容对象列表）
    if isinstance(theses, Mapping):
        for key, thesis in theses.items():
            sym = _get(thesis, "symbol", None) or key
            _add(sym)
    else:
        for thesis in _iter_rows(theses):
            _add(_get(thesis, "symbol", None))

    # 2) holdings：HoldingsContext.positions / 快照 accounts[].positions / 裸列表
    positions = _iter_rows(_get(holdings, "positions", None))
    if not positions and isinstance(holdings, Mapping):
        accounts = holdings.get("accounts")
        for account in _iter_rows(accounts):
            positions.extend(_iter_rows(_get(account, "positions", None)))
        if not positions:
            positions = _iter_rows(holdings.get("positions"))
    elif not positions:
        positions = _iter_rows(holdings)

    for pos in positions:
        _add(_get(pos, "symbol", None), _get(pos, "board_codes", None))

    return symbol_boards


def _invert_pit_members(as_of: date) -> dict[str, list[str]]:
    """PIT members 反查：symbol -> board_code 列表；失败返回 {}。"""
    try:
        from src.got.node2.sector_tiers import load_tier_metadata
    except Exception as exc:  # pragma: no cover - 依赖缺失时 fail-open
        logger.warning("[Node7Adapter] 无法导入 load_tier_metadata（持仓板块降级为空）: %s", exc)
        return {}
    try:
        metadata = load_tier_metadata(as_of=as_of)
    except Exception as exc:
        logger.warning(
            "[Node7Adapter] PIT 元数据加载失败（持仓板块降级为空）: %s", exc
        )
        return {}
    members = _get(metadata, "members", None)
    if not isinstance(members, Mapping):
        return {}

    inverse: dict[str, list[str]] = {}
    for board_code, payload in members.items():
        raw_codes = _codes_of(payload)
        if raw_codes is None:
            continue
        if isinstance(raw_codes, str):
            raw_codes = (raw_codes,)
        if not isinstance(raw_codes, Iterable) or isinstance(raw_codes, (bytes, Mapping)):
            continue
        board = _opt_text(board_code)
        if not board:
            continue
        for raw in raw_codes:
            sym = _norm_stock_code(_opt_text(raw))
            if not sym:
                continue
            bucket = inverse.setdefault(sym, [])
            if board not in bucket:
                bucket.append(board)
    return inverse


def _parse_board_list(value: Any) -> list[str]:
    """解析 thesis.secondary_driver_codes（JSON 字符串 / 列表）；失败返回 []。"""
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except Exception:
            return [text]
        if isinstance(parsed, (list, tuple, set)):
            value = parsed
        elif isinstance(parsed, (str, int, float)):
            value = [parsed]
        else:
            return []
    if isinstance(value, Mapping):
        return []
    if isinstance(value, (str, bytes)):
        return [str(value).strip()] if str(value).strip() else []
    if not isinstance(value, Iterable):
        return []
    out: list[str] = []
    for item in value:
        text = _opt_text(item)
        if text and text not in out:
            out.append(text)
    return out


def _normalize_holding_card(meta: dict[str, Any]) -> dict[str, Any]:
    """归一化为 JSON 安全卡片（只含契约字段）。"""
    capital_card = _opt_text(meta.get("capital_game_card")) or _opt_text(
        meta.get("capital_semantic_card")
    )
    return {
        "board_code": _opt_text(meta.get("board_code")),
        "board_name": _opt_text(meta.get("board_name")),
        "phase": _opt_text(meta.get("phase")),
        "composite_score": _opt_float(meta.get("composite_score")),
        "classification": _opt_text(meta.get("classification")),
        "lane_hint": _opt_text(meta.get("lane_hint")),
        "tier": _opt_text(meta.get("tier")),
        "ma60_position": _opt_text(meta.get("ma60_position")),
        "ma60_bias_pct": _opt_float(meta.get("ma60_bias_pct")),
        "distribution_risk": _opt_float(meta.get("distribution_risk")),
        "crowded_divergence": _opt_bool(meta.get("crowded_divergence")),
        "capital_phase": _opt_text(meta.get("capital_phase")),
        "capital_card": capital_card,
        "tech_supply_card": _opt_text(meta.get("tech_supply_card")),
        "crowding_tag": _opt_text(meta.get("crowding_tag")),
        "semantic_card": _opt_text(meta.get("semantic_card")),
        "soft_downgrade": _truthy_flag(meta.get("soft_downgrade")),
        "sector_negative": _truthy_flag(meta.get("sector_negative")),
        "excluded_reason": _opt_text(meta.get("excluded_reason")),
    }


def _extract_holding_board_cards(
    unified: Any,
    sector_context: Any,
    as_of: date,
    *,
    holdings: Any = None,
    theses: Any = None,
) -> Mapping[str, Mapping[str, Mapping[str, Any]]]:
    """汇总持仓主/辅驱动板证据卡片；无持仓返回空映射，失败 fail-open。"""
    try:
        symbol_boards = _extract_holding_boards(holdings, theses)
        if not symbol_boards:
            return {}

        meta: dict[str, dict[str, Any]] = {}
        _merge_intel_source(meta, _get(unified, "confirmed_sectors", None))
        _merge_intel_source(meta, _get(unified, "holdings_intel", None))
        _merge_supply_sectors(meta, sector_context)
        _merge_features(meta, sector_context)
        _merge_excluded_and_soft(meta, unified)

        # PIT 成分反查（仅对缺失板块的持仓；失败 fail-open）
        if any(not boards for boards in symbol_boards.values()):
            inverse = _invert_pit_members(as_of)
            for sym, boards in symbol_boards.items():
                for board in inverse.get(sym, ()):
                    if board not in boards:
                        boards.append(board)

        # thesis 主/辅板 + sector_name 板块名兜底
        thesis_by_symbol: dict[str, Any] = {}
        if isinstance(theses, Mapping):
            for key, thesis in theses.items():
                sym = _norm_stock_code(_opt_text(_get(thesis, "symbol", None) or key))
                if sym:
                    thesis_by_symbol[sym] = thesis
        else:
            for thesis in _iter_rows(theses):
                sym = _norm_stock_code(_opt_text(_get(thesis, "symbol", None)))
                if sym:
                    thesis_by_symbol[sym] = thesis

        names_to_codes: dict[str, list[str]] = {}
        for norm, entry in meta.items():
            name = _opt_text(entry.get("board_name"))
            if name:
                names_to_codes.setdefault(name, []).append(norm)

        for sym, boards in symbol_boards.items():
            thesis = thesis_by_symbol.get(sym)
            if thesis is None:
                continue
            for field_name in ("primary_board_code", "secondary_driver_codes"):
                raw = _get(thesis, field_name, None)
                parsed = (
                    _parse_board_list(raw)
                    if field_name == "secondary_driver_codes"
                    else ([_opt_text(raw)] if _opt_text(raw) else [])
                )
                for board in parsed:
                    if board and board not in boards:
                        boards.append(board)
            if not boards:
                sector_name = _opt_text(_get(thesis, "sector_name", None))
                for code in names_to_codes.get(sector_name, ()):
                    if code not in boards:
                        boards.append(code)

        cards_by_symbol: dict[str, dict[str, Mapping[str, Any]]] = {}
        for sym, boards in symbol_boards.items():
            cards: dict[str, Mapping[str, Any]] = {}
            for raw_board in boards:
                norm = _norm_board_code(raw_board)
                entry = meta.get(norm)
                if entry is None:
                    if not norm:
                        continue
                    entry = {"board_code": _opt_text(raw_board), "board_name": ""}
                card = _normalize_holding_card(entry)
                key = card["board_code"] or _opt_text(raw_board)
                cards[key] = card
            if cards:
                cards_by_symbol[sym] = cards
        return cards_by_symbol
    except Exception as exc:  # noqa: BLE001 — 证据提取失败绝不阻断 Phase 2
        logger.warning("[Node7Adapter] 持仓驱动板卡片提取失败（降级为空）: %s", exc)
        return {}


def _extract_blocked_symbols(news_context: Any) -> tuple[str, ...]:
    """从 news_context 提取 blocked_symbols（对象字段或 dict 键），去重归一。"""
    if news_context is None:
        return ()
    try:
        raw = _get(news_context, "blocked_symbols", None)
        if raw is None and isinstance(news_context, Mapping):
            raw = news_context.get("blocked_symbols")
        if raw is None:
            return ()
        if isinstance(raw, str):
            items: Iterable[Any] = (raw,) if raw.strip() else ()
        elif isinstance(raw, Mapping):
            items = raw.keys()
        elif isinstance(raw, Iterable):
            items = raw
        else:
            return ()
        seen: set[str] = set()
        ordered: list[str] = []
        for item in items:
            code = _norm_stock_code(_opt_text(item))
            if code and code not in seen:
                seen.add(code)
                ordered.append(code)
        return tuple(ordered)
    except Exception as exc:  # noqa: BLE001 — 失败降级为空
        logger.warning("[Node7Adapter] blocked_symbols 读取失败（降级为空）: %s", exc)
        return ()
