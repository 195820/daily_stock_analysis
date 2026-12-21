# -*- coding: utf-8 -*-
"""Node 7 持仓入库建档 Agent（Phase 2 前置，fail-open 不阻断）。

职责：
- 当前持仓（quantity > 0）若缺少 open thesis，或 open thesis 的
  ``primary_board_code`` 为空/不在该股当日 PIT 板块集合（旧别名/越界），
  触发一次建档归因；
- 输入当日 PIT 314 白名单（``load_tier_metadata`` → ``split_universe`` 的
  ``leaf_industry`` + ``concept_universe``）、板块 OHLCV 缓存的 20/60 日
  双窗口分位排序（``primary_board`` 纯函数）、以及当日 GOT 关联板块卡
  （unified / sector / capital context 归一化）；
- 默认复用 ``holdings_review._default_llm_call``，输出严格 JSON
  ``{primary_board_code, secondary_driver_codes, entry_thesis_summary}``；
- 越界/解析失败/LLM 异常/空白一律 fail-closed 回退 ``unknown_primary``
  （``primary_board_code=None``），并写入 ``last_onboarding_attempt_date``
  防同日重复调用 LLM；``manual_override`` 合法时最高优先且永不覆写；
- 新建记录保留 ``holdings_onboarding`` 来源与 ``entry_date=as_of``；
  已有 open 记录只更新归因新字段，绝不覆写真实 ``entry_date``。

环境开关：``GOT_HOLDINGS_ONBOARDING_AGENT``，缺省 ``1``，``0`` 关闭（回滚）。
板块 OHLCV 缓存路径可通过参数 ``board_cache_path`` 或环境变量
``GOT_BOARD_OHLCV_CACHE_PATH`` 注入，缺省 ``data/_replay/board_ohlcv_cache.json``。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, datetime
import json
import logging
import math
import os
from pathlib import Path
from typing import Any, Callable, Optional

from src.got.node7.primary_board import (
    MAX_METRICS_STALE_DAYS,
    board_returns_from_ohlcv,
    dual_window_attribution,
    parse_secondary_driver_codes,
)

logger = logging.getLogger(__name__)

ONBOARDING_ENV_KEY = "GOT_HOLDINGS_ONBOARDING_AGENT"
BOARD_CACHE_ENV_KEY = "GOT_BOARD_OHLCV_CACHE_PATH"
DEFAULT_BOARD_CACHE_PATH = Path("data/_replay/board_ohlcv_cache.json")
ONBOARDING_SOURCE = "holdings_onboarding"
ATTR_MANUAL_OVERRIDE = "manual_override"
ATTR_ONBOARDING_AGENT = "onboarding_agent"
ATTR_UNKNOWN_PRIMARY = "unknown_primary"
LLM_TIMEOUT_S = 30.0

_CARD_FIELDS = (
    "phase",
    "classification",
    "composite_score",
    "lane_hint",
    "capital_phase",
    "capital_semantic_card",
    "capital_game_card",
    "semantic_card",
    "tech_supply_card",
    "crowding_tag",
    "crowded_divergence",
    "distribution_risk",
    "soft_downgrade",
    "sector_negative",
    "excluded_reason",
    "tier",
    "ma60_position",
    "ma60_bias_pct",
    "strength_score",
    "sector_role",
    "verify_label",
)


# ---------------------------------------------------------------------------
# 通用只读工具
# ---------------------------------------------------------------------------


def _field(obj: Any, key: str, default: Any = None) -> Any:
    """兼容 dict / Pydantic / 对象字段读取；异常回退 default。"""
    if obj is None:
        return default
    try:
        if isinstance(obj, Mapping):
            return obj.get(key, default)
        return getattr(obj, key, default)
    except Exception:
        return default


def _opt_text(value: Any) -> str:
    if value is None:
        return ""
    try:
        return str(value).strip()
    except Exception:
        return ""


def _finite_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _normalize_stock_code(value: Any) -> str:
    """个股代码归一化：纯数字补足 6 位；带后缀取前缀纯数字。"""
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


def _normalize_board_code(value: Any) -> Optional[str]:
    """板块代码归一化；空值返回 None。"""
    text = _normalize_stock_code(value)
    return text or None


def _to_iso_date(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return None
    if "T" in text:
        text = text.split("T", 1)[0]
    elif " " in text and len(text) > 10:
        text = text.split(" ", 1)[0]
    return text


def _to_date(value: Any) -> Optional[date]:
    """把 date/datetime/ISO 字符串解析为 date；无法解析返回 None。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except (TypeError, ValueError):
        return None


def _coerce_as_of(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return date.today()
    text = str(value).strip()
    if len(text) >= 8 and text[:8].isdigit():
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            return date.today()
    parsed = _to_date(text)
    return parsed if parsed is not None else date.today()


def _iter_rows(value: Any) -> list[Any]:
    if value is None or isinstance(value, (str, bytes, Mapping)):
        return []
    if isinstance(value, Iterable):
        try:
            return list(value)
        except Exception:
            return []
    return []


def _iter_positions(portfolio: Any) -> list[tuple[str, Any]]:
    """全账户持仓合并（按账户顺序；同 symbol 先出现者优先；空 symbol 跳过）。"""
    raw: list[Any] = []
    if isinstance(portfolio, (list, tuple)):
        raw = list(portfolio)
    else:
        accounts = _field(portfolio, "accounts", None)
        if accounts:
            for account in _iter_rows(accounts):
                raw.extend(_iter_rows(_field(account, "positions", None)))
        if not raw:
            raw = _iter_rows(_field(portfolio, "positions", None))

    out: list[tuple[str, Any]] = []
    seen: set[str] = set()
    for pos in raw:
        symbol = _normalize_stock_code(_field(pos, "symbol", ""))
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        out.append((symbol, pos))
    return out


def _position_quantity(pos: Any) -> float:
    quantity = _finite_float(_field(pos, "quantity", 0.0))
    return quantity if quantity is not None else 0.0


def _position_entry_price(pos: Any) -> float:
    avg_cost = _finite_float(_field(pos, "avg_cost", None))
    if avg_cost is not None and avg_cost > 0:
        return avg_cost
    last_price = _finite_float(_field(pos, "last_price", None))
    if last_price is not None and last_price > 0:
        return last_price
    return 0.0


def _agent_enabled() -> bool:
    raw = os.getenv(ONBOARDING_ENV_KEY, "1")
    text = str(raw if raw is not None else "1").strip().lower()
    return text not in {"0", "false", "no", "off", "disabled"}


def _empty_stats(enabled: bool = True) -> dict[str, Any]:
    return {
        "enabled": enabled,
        "attempted": 0,
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "same_day_skipped": 0,
        "manual_override": 0,
        "onboarding_agent": 0,
        "unknown_primary": 0,
        "llm_calls": 0,
        "errors": [],
    }


# ---------------------------------------------------------------------------
# PIT 白名单与板块指标
# ---------------------------------------------------------------------------


def _load_pit_universe(
    as_of: date,
) -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    """加载当日 PIT 314 白名单（leaf_industry + concept_universe）与个股板块反查。

    返回 ``(board_code -> board_name, stock_code -> (board_code, ...))``；
    任一环节失败返回空映射（调用方 fail-closed unknown_primary，不调 LLM）。
    """
    try:
        from src.got.node2.sector_tiers import load_tier_metadata, split_universe
    except Exception as exc:  # noqa: BLE001 — 依赖缺失按无 PIT 白名单降级
        logger.warning("[Node7Onboarding] 无法导入 sector_tiers（按无 PIT 白名单降级）: %s", exc)
        return {}, {}

    try:
        meta = load_tier_metadata(as_of=as_of)
    except Exception as exc:  # noqa: BLE001 — PIT 加载失败 fail-closed
        logger.warning("[Node7Onboarding] PIT 元数据加载失败（按无白名单降级）: %s", exc)
        return {}, {}

    members = _field(meta, "members", None)
    if not isinstance(members, Mapping) or not members:
        return {}, {}
    leaf_codes = _field(meta, "leaf_codes", None)
    try:
        universe = split_universe(members, leaf_codes or ())
    except Exception as exc:  # noqa: BLE001 — 白名单切分失败 fail-closed
        logger.warning("[Node7Onboarding] PIT 板块白名单切分失败（降级为空）: %s", exc)
        return {}, {}

    boards: dict[str, Any] = {}
    for chunk_key in ("leaf_industry", "concept_universe"):
        chunk = universe.get(chunk_key) if isinstance(universe, Mapping) else None
        if isinstance(chunk, Mapping):
            boards.update(chunk)
    if not boards:
        return {}, {}

    board_names: dict[str, str] = {}
    stock_boards: dict[str, list[str]] = {}
    for raw_code, payload in boards.items():
        code = _normalize_board_code(raw_code)
        if not code:
            continue
        name = (
            _opt_text(_field(payload, "name", None))
            or _opt_text(_field(payload, "cache_name", None))
            or code
        )
        board_names[code] = name
        raw_codes = _field(payload, "codes", None)
        if isinstance(raw_codes, str):
            raw_codes = [raw_codes]
        if not isinstance(raw_codes, Iterable) or isinstance(raw_codes, (bytes, Mapping)):
            continue
        for raw_symbol in raw_codes:
            symbol = _normalize_stock_code(raw_symbol)
            if not symbol:
                continue
            bucket = stock_boards.setdefault(symbol, [])
            if code not in bucket:
                bucket.append(code)

    return board_names, {sym: tuple(sorted(codes)) for sym, codes in stock_boards.items()}


def _resolve_board_cache_path(explicit: Optional[str | Path]) -> Path:
    if explicit is not None:
        return Path(explicit)
    raw = os.getenv(BOARD_CACHE_ENV_KEY)
    if raw and raw.strip():
        return Path(raw.strip())
    return DEFAULT_BOARD_CACHE_PATH


def _load_board_cache(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — 缓存损坏按无指标降级
        logger.warning("[Node7Onboarding] 板块 OHLCV 缓存读取失败（降级为空）: %s", exc)
        return {}
    return payload if isinstance(payload, dict) else {}


def _cache_latest_date(cache: Mapping[str, Any]) -> Optional[str]:
    latest: Optional[str] = None
    for profile in cache.values():
        dates = _field(profile, "dates", None)
        if not isinstance(dates, (list, tuple)):
            continue
        for raw in dates:
            iso = _to_iso_date(raw)
            if iso and (latest is None or iso > latest):
                latest = iso
    return latest


def _name_to_code(board_names: Mapping[str, str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for code in sorted(board_names):
        name = _opt_text(board_names.get(code))
        if name and name not in mapping:
            mapping[name] = code
    return mapping


# ---------------------------------------------------------------------------
# 当日 GOT 关联板块卡提取
# ---------------------------------------------------------------------------


def _entry_for(
    meta: dict[str, dict[str, Any]],
    raw_code: Any,
    name: Any = None,
) -> Optional[dict[str, Any]]:
    code = _normalize_board_code(raw_code)
    if not code:
        return None
    entry = meta.get(code)
    if entry is None:
        entry = {"board_code": _opt_text(raw_code) or code, "board_name": ""}
        meta[code] = entry
    text_name = _opt_text(name)
    if text_name and not entry.get("board_name"):
        entry["board_name"] = text_name
    return entry


def _copy_card_fields(entry: dict[str, Any], source: Any) -> None:
    for key in _CARD_FIELDS:
        value = _field(source, key, None)
        if value is None:
            continue
        if isinstance(value, str):
            text = value.strip()
            if not text:
                continue
            entry[key] = text
        elif isinstance(value, bool):
            entry[key] = value
        elif isinstance(value, (int, float)):
            if math.isfinite(float(value)):
                entry[key] = value
        # 嵌套结构不进入卡片（保持 prompt 可读与 JSON 安全）


def _merge_card_rows(
    meta: dict[str, dict[str, Any]],
    rows: Any,
    *,
    code_keys: tuple[str, ...] = ("sector_code", "board_code", "code"),
    name_keys: tuple[str, ...] = ("sector_name", "board_name", "name"),
) -> None:
    for row in _iter_rows(rows):
        try:
            raw_code = ""
            for key in code_keys:
                value = _field(row, key, None)
                if _opt_text(value):
                    raw_code = value
                    break
            if not _opt_text(raw_code):
                continue
            name = ""
            for key in name_keys:
                value = _field(row, key, None)
                if _opt_text(value):
                    name = value
                    break
            entry = _entry_for(meta, raw_code, name)
            if entry is None:
                continue
            _copy_card_fields(entry, row)
            if not entry.get("board_name"):
                entry["board_name"] = _opt_text(name) or _opt_text(_field(row, "name", None))
        except Exception as exc:  # noqa: BLE001 — 单行卡片失败跳过
            logger.debug("[Node7Onboarding] 板块卡片行解析失败（跳过）: %s", exc)


def _merge_card_mapping(
    meta: dict[str, dict[str, Any]],
    mapping: Any,
) -> None:
    if not isinstance(mapping, Mapping):
        return
    for raw_code, row in mapping.items():
        if not isinstance(row, Mapping) and not hasattr(row, "__dict__"):
            continue
        code = _field(row, "board_code", None) or _field(row, "code", None) or raw_code
        name = _field(row, "board_name", None) or _field(row, "name", None)
        entry = _entry_for(meta, code, name)
        if entry is None:
            continue
        _copy_card_fields(entry, row)
        if not entry.get("board_name"):
            entry["board_name"] = _opt_text(name)


def _collect_board_cards(
    unified: Any,
    sector_context: Any,
    capital_context: Any,
) -> dict[str, dict[str, Any]]:
    """从 unified / sector / capital contexts 归一化当日 GOT 关联板块卡。"""
    meta: dict[str, dict[str, Any]] = {}
    try:
        _merge_card_rows(meta, _field(unified, "confirmed_sectors", None))
        _merge_card_rows(meta, _field(unified, "holdings_intel", None))
        _merge_card_mapping(meta, _field(unified, "board_cards", None))

        node6_meta = _field(unified, "node6_v5_meta", None)
        excluded = _field(node6_meta, "excluded", None)
        if isinstance(excluded, Mapping):
            for raw_code, raw_reason in excluded.items():
                entry = _entry_for(meta, raw_code)
                if entry is None:
                    continue
                reason = _opt_text(raw_reason)
                if reason:
                    entry["excluded_reason"] = reason
                    if "negative_catalyst" in reason.lower():
                        entry["sector_negative"] = True
        for raw_code in _iter_rows(_field(node6_meta, "soft_downgrade", None)):
            entry = _entry_for(meta, raw_code)
            if entry is not None:
                entry["soft_downgrade"] = True

        # sector_context.defensive_supply.sectors
        supply = _field(sector_context, "defensive_supply", None)
        if isinstance(supply, str):
            try:
                supply = json.loads(supply)
            except Exception:
                supply = None
        if isinstance(supply, Mapping):
            sectors = supply.get("sectors")
            if isinstance(sectors, Mapping):
                for raw_code, raw_row in sectors.items():
                    if not isinstance(raw_row, Mapping):
                        continue
                    code = raw_row.get("code") or raw_code
                    name = raw_row.get("name")
                    entry = _entry_for(meta, code, name)
                    if entry is None:
                        continue
                    _copy_card_fields(entry, raw_row)
                    if not entry.get("board_name"):
                        entry["board_name"] = _opt_text(name)

        _merge_card_rows(
            meta,
            _field(sector_context, "features", None),
            code_keys=("code", "board_code"),
            name_keys=("name", "board_name"),
        )
        _merge_card_rows(
            meta,
            _field(sector_context, "holdings_sectors", None),
            code_keys=("code", "board_code"),
            name_keys=("name", "board_name"),
        )
        tiers = _field(sector_context, "sector_tiers", None)
        if isinstance(tiers, Mapping):
            for raw_code, tier in tiers.items():
                entry = _entry_for(meta, raw_code)
                if entry is not None and _opt_text(tier) and not entry.get("tier"):
                    entry["tier"] = _opt_text(tier)

        # capital_context.board_capital_state
        states = _field(capital_context, "board_capital_state", None)
        if isinstance(states, Mapping):
            for raw_code, state in states.items():
                code = _field(state, "board_code", None) or raw_code
                name = _field(state, "board_name", None)
                entry = _entry_for(meta, code, name)
                if entry is None:
                    continue
                _copy_card_fields(entry, state)
                if not entry.get("board_name"):
                    entry["board_name"] = _opt_text(name)
                semantic = _opt_text(_field(state, "semantic_card", None))
                if semantic:
                    if not entry.get("semantic_card"):
                        entry["semantic_card"] = semantic
                    if not entry.get("capital_semantic_card"):
                        entry["capital_semantic_card"] = semantic
                phase = _opt_text(_field(state, "capital_phase", None))
                if phase:
                    entry["capital_phase"] = phase
        _merge_card_mapping(meta, _field(capital_context, "board_cards", None))
        _merge_card_mapping(meta, _field(capital_context, "sector_cards", None))
    except Exception as exc:  # noqa: BLE001 — 卡片提取失败降级为空，不阻断建档
        logger.warning("[Node7Onboarding] 关联板块卡提取失败（降级为空）: %s", exc)
    return meta


def _card_for_prompt(card: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    if not isinstance(card, Mapping):
        return {}
    out: dict[str, Any] = {}
    for key in sorted(card):
        if key in {"board_code", "board_name"}:
            continue
        value = card.get(key)
        if value is None:
            continue
        if isinstance(value, str):
            text = value.strip()
            if text:
                out[key] = text
        elif isinstance(value, bool):
            out[key] = value
        elif isinstance(value, (int, float)):
            if math.isfinite(float(value)):
                out[key] = value
    return out


# ---------------------------------------------------------------------------
# LLM prompt / 严格解析
# ---------------------------------------------------------------------------


def _build_onboarding_prompt(
    *,
    symbol: str,
    name: str,
    as_of: date,
    board_codes: tuple[str, ...],
    board_names: Mapping[str, str],
    metrics: Mapping[str, Any],
    base: Mapping[str, Any],
    cards: Mapping[str, Mapping[str, Any]],
    existing_primary: Optional[str],
    existing_sector_name: str,
) -> str:
    candidate_lines: list[str] = []
    scores = base.get("scores") if isinstance(base, Mapping) else {}
    scores = scores if isinstance(scores, Mapping) else {}
    for code in board_codes:
        metric_row = metrics.get(code)
        metric_row = metric_row if isinstance(metric_row, Mapping) else {}
        card = cards.get(code) or {}
        board_name = _opt_text(board_names.get(code)) or _opt_text(card.get("board_name")) or code
        item: dict[str, Any] = {
            "board_code": code,
            "board_name": board_name,
            "return_20d": _finite_float(metric_row.get("return_20d")),
            "return_60d": _finite_float(metric_row.get("return_60d")),
            "rank_score": _finite_float(scores.get(code)),
        }
        prompt_card = _card_for_prompt(card)
        if prompt_card:
            item["card"] = prompt_card
        candidate_lines.append(json.dumps(item, ensure_ascii=False, sort_keys=True))

    base_ref = {
        "primary_board_code": base.get("primary_board_code"),
        "secondary_driver_codes": list(base.get("secondary_driver_codes") or ()),
        "scores": dict(scores),
        "method": base.get("method"),
        "window_basis": base.get("window_basis"),
        "legacy_board_code": base.get("legacy_board_code"),
    }
    lines = [
        "你是 A 股持仓「入库建档」归因 Agent。请仅依据下列事实确定该持仓的主驱动板块、次级驱动板块与入场逻辑摘要。",
        "必须只输出一个 JSON 对象，不要 Markdown 代码块、不要额外解释。",
        'JSON schema: {"primary_board_code": "板块代码", "secondary_driver_codes": ["板块代码", ...], "entry_thesis_summary": "一句中文摘要"}',
        "",
        f"持仓: {symbol} {name or ''}".strip(),
        f"评估日: {as_of.isoformat()}",
        f"已有论点: primary_board_code={existing_primary or '无'} sector_name={existing_sector_name or '无'}",
        "",
        "候选板块（当日 PIT 白名单与个股交集；primary 与 secondary 必须且只能从以下代码选择）:",
        *candidate_lines,
        "",
        f"20/60 日双窗口分位排名参考: {json.dumps(base_ref, ensure_ascii=False, sort_keys=True)}",
        "",
        "规则:",
        "1. primary_board_code 必须是上述候选列表中的某个 board_code；无法判断时输出空字符串 \"\"（将被判为 unknown_primary）。",
        "2. secondary_driver_codes 必须是候选代码的子集，去除重复且不得包含 primary_board_code。",
        "3. entry_thesis_summary 用一句简洁中文概括该持仓的入场逻辑/主驱动，不得为空。",
        "4. 只输出 JSON 对象。",
    ]
    return "\n".join(lines)


def _strip_json_fences(text: str) -> str:
    value = (text or "").strip()
    if value.startswith("```"):
        first_newline = value.find("\n")
        if first_newline != -1:
            value = value[first_newline + 1 :]
        else:
            value = value[3:]
        if value.rstrip().endswith("```"):
            value = value.rstrip()[:-3]
    return value.strip()


def _parse_agent_output(
    raw: Any,
    board_codes: tuple[str, ...],
) -> Optional[tuple[str, tuple[str, ...], str]]:
    """严格校验 Agent 输出；任何越界/缺字段/空白返回 None（fail-closed）。"""
    if raw is None:
        return None
    text = _strip_json_fences(str(raw))
    if not text:
        return None
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, Mapping):
        return None
    if not all(
        key in payload
        for key in ("primary_board_code", "secondary_driver_codes", "entry_thesis_summary")
    ):
        return None

    allowed = set(board_codes)
    primary = _normalize_board_code(payload.get("primary_board_code"))
    if not primary or primary not in allowed:
        return None

    raw_secondary = payload.get("secondary_driver_codes")
    if not isinstance(raw_secondary, (str, list, tuple)):
        return None
    parsed_secondary = parse_secondary_driver_codes(raw_secondary)
    secondary: list[str] = []
    for item in parsed_secondary:
        code = _normalize_board_code(item)
        if not code or code not in allowed:
            return None
        if code == primary or code in secondary:
            continue
        secondary.append(code)

    summary_raw = payload.get("entry_thesis_summary")
    if not isinstance(summary_raw, str) or not summary_raw.strip():
        return None
    return primary, tuple(secondary), summary_raw.strip()


def _safe_attribution(
    board_codes: tuple[str, ...],
    metrics: Mapping[str, Any],
    *,
    manual_override: Optional[str] = None,
    current_primary: Optional[str] = None,
    existing_sector_name: Optional[str] = None,
    name_to_code: Optional[Mapping[str, str]] = None,
    as_of: date,
    metrics_as_of: Optional[str],
) -> dict[str, Any]:
    try:
        return dual_window_attribution(
            board_codes,
            metrics,
            manual_override=manual_override,
            current_primary=current_primary,
            existing_sector_name=existing_sector_name,
            name_to_code=name_to_code,
            as_of=as_of,
            metrics_as_of=metrics_as_of,
        )
    except Exception as exc:  # noqa: BLE001 — 纯函数异常按 unknown_primary 降级
        logger.warning("[Node7Onboarding] 双窗口归因失败（降级 unknown_primary）: %s", exc)
        return {
            "primary_board_code": None,
            "secondary_driver_codes": (),
            "unknown_primary": True,
            "stale_metrics": False,
            "drift_detected": False,
            "drift_from": None,
            "drift_to": None,
            "scores": {},
            "method": "error",
            "window_basis": "20d+60d",
            "legacy_board_code": None,
        }


def _drift_value(result: Mapping[str, Any]) -> Optional[str]:
    if not result.get("drift_detected"):
        return None
    drift_from = _normalize_board_code(result.get("drift_from"))
    drift_to = _normalize_board_code(result.get("drift_to"))
    if drift_from and drift_to:
        return f"drift:{drift_from}->{drift_to}"[:32]
    return "drift"


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def onboard_holdings(
    portfolio: Any,
    *,
    as_of: Any,
    unified_context: Any = None,
    sector_context: Any = None,
    capital_context: Any = None,
    news_context: Any = None,
    llm_call: Optional[Callable[[str, float], str]] = None,
    board_cache_path: Optional[str | Path] = None,
    timeout_s: float = LLM_TIMEOUT_S,
) -> dict[str, Any]:
    """持仓入库建档：缺档/旧别名补档，返回统计 dict，任何异常不回抛。

    统计字段：enabled / attempted / created / updated / skipped /
    same_day_skipped / manual_override / onboarding_agent / unknown_primary /
    llm_calls / errors。
    """
    stats = _empty_stats()
    if not _agent_enabled():
        stats["enabled"] = False
        return stats

    try:
        as_of_date = _coerce_as_of(as_of)
        positions = _iter_positions(portfolio)
        candidates = [
            (symbol, pos)
            for symbol, pos in positions
            if _position_quantity(pos) > 0
        ]
        if not candidates:
            return stats

        if llm_call is None:
            from src.got.node7.holdings_review import _default_llm_call

            llm_call = _default_llm_call

        board_names_map, stock_boards_map = _load_pit_universe(as_of_date)
        cache_path = _resolve_board_cache_path(board_cache_path)
        cache = _load_board_cache(cache_path)
        cache_latest = _cache_latest_date(cache)
        metrics_as_of: Optional[str] = None
        metrics: dict[str, Any] = {}
        if cache_latest:
            as_of_iso = as_of_date.isoformat()
            metrics_as_of = as_of_iso if cache_latest >= as_of_iso else cache_latest
            try:
                metrics = board_returns_from_ohlcv(cache, metrics_as_of)
            except Exception as exc:  # noqa: BLE001 — 指标计算失败降级为空
                logger.warning(
                    "[Node7Onboarding] 板块收益指标计算失败（降级为空）: %s", exc
                )
                metrics = {}
        name_to_code = _name_to_code(board_names_map)
        cards = _collect_board_cards(unified_context, sector_context, capital_context)

    except Exception as exc:  # noqa: BLE001 — 预处理失败 fail-open
        logger.warning("[Node7Onboarding] 建档预处理失败（跳过）: %s", exc)
        stats["errors"].append(str(exc))
        return stats

    session = None
    try:
        from src.storage import DatabaseManager, HoldingThesisRecord

        session = DatabaseManager().get_session()
        symbols = sorted({symbol for symbol, _ in candidates})
        rows = (
            session.query(HoldingThesisRecord)
            .filter(
                HoldingThesisRecord.is_open == True,  # noqa: E712
                HoldingThesisRecord.symbol.in_(symbols),
            )
            .order_by(
                HoldingThesisRecord.entry_date.desc(),
                HoldingThesisRecord.id.desc(),
            )
            .all()
        )
        open_by_symbol: dict[str, Any] = {}
        for row in rows:
            if row.symbol not in open_by_symbol:
                open_by_symbol[row.symbol] = row

        for symbol, pos in candidates:
            try:
                existing = open_by_symbol.get(symbol)
                board_codes = tuple(stock_boards_map.get(symbol, ()) or ())
                existing_primary = (
                    _normalize_board_code(_field(existing, "primary_board_code", None))
                    if existing is not None
                    else None
                )
                existing_sector_name = (
                    _opt_text(_field(existing, "sector_name", None))
                    if existing is not None
                    else ""
                )
                manual_override = (
                    _normalize_board_code(_field(existing, "manual_override", None))
                    if existing is not None
                    else None
                )
                override_valid = bool(
                    manual_override and manual_override in board_codes
                )
                primary_valid = bool(
                    existing is not None
                    and existing_primary
                    and existing_primary in board_codes
                )

                # 已有有效主板块且无待生效人工覆写 → 无需建档
                if primary_valid and not (
                    override_valid and existing_primary != manual_override
                ):
                    stats["skipped"] += 1
                    continue

                position_name = _opt_text(_field(pos, "name", None))
                position_sector = _opt_text(_field(pos, "sector_name", None))

                def _write(
                    *,
                    primary: Optional[str],
                    secondary: tuple[str, ...],
                    summary: Optional[str],
                    attribution_source: str,
                    drift: Optional[str],
                ) -> None:
                    nonlocal existing
                    if existing is None:
                        primary_name = (
                            _opt_text(board_names_map.get(primary)) if primary else ""
                        )
                        fallback_name = primary_name or position_sector or ""
                        record = HoldingThesisRecord(
                            symbol=symbol,
                            sector_name=fallback_name,
                            family_name=fallback_name,
                            entry_date=as_of_date,
                            entry_price=_position_entry_price(pos),
                            composite_at_entry=None,
                            source=ONBOARDING_SOURCE,
                            lifecycle_state="intact",
                            is_open=True,
                            primary_board_code=primary,
                            secondary_driver_codes=json.dumps(
                                list(secondary), ensure_ascii=False
                            ),
                            entry_thesis_summary=summary
                            if summary is not None
                            else "",
                            attribution_source=attribution_source,
                            manual_override=None,
                            last_onboarding_attempt_date=as_of_date,
                            primary_board_drift=drift,
                        )
                        session.add(record)
                        existing = record
                        stats["created"] += 1
                    else:
                        existing.primary_board_code = primary
                        existing.secondary_driver_codes = json.dumps(
                            list(secondary), ensure_ascii=False
                        )
                        if attribution_source == ATTR_MANUAL_OVERRIDE and primary:
                            override_board_name = _opt_text(board_names_map.get(primary))
                            if override_board_name:
                                existing.sector_name = override_board_name
                        if summary is not None:
                            existing.entry_thesis_summary = summary
                        existing.attribution_source = attribution_source
                        existing.last_onboarding_attempt_date = as_of_date
                        existing.primary_board_drift = drift
                        stats["updated"] += 1
                    if attribution_source == ATTR_MANUAL_OVERRIDE:
                        stats["manual_override"] += 1
                    elif attribution_source == ATTR_ONBOARDING_AGENT:
                        stats["onboarding_agent"] += 1
                    else:
                        stats["unknown_primary"] += 1

                # 人工覆写最高优先：合法（∈ PIT 集合）直接使用，不调 LLM
                if override_valid:
                    override_result = _safe_attribution(
                        board_codes,
                        metrics,
                        manual_override=manual_override,
                        current_primary=existing_primary,
                        existing_sector_name=existing_sector_name,
                        name_to_code=name_to_code,
                        as_of=as_of_date,
                        metrics_as_of=metrics_as_of,
                    )
                    raw_secondary = override_result.get("secondary_driver_codes") or ()
                    secondaries = tuple(
                        code
                        for code in raw_secondary
                        if code in board_codes and code != manual_override
                    )
                    override_name = (
                        _opt_text(board_names_map.get(manual_override))
                        or manual_override
                    )
                    new_summary = (
                        f"人工覆写主驱动板：{override_name}"
                        if existing is None
                        else None
                    )
                    _write(
                        primary=manual_override,
                        secondary=secondaries,
                        summary=new_summary,
                        attribution_source=ATTR_MANUAL_OVERRIDE,
                        drift=None,
                    )
                    continue

                # 防同日重跑：当日已尝试且仍缺有效 primary → 跳过 LLM
                if existing is not None:
                    last_attempt = _to_date(
                        _field(existing, "last_onboarding_attempt_date", None)
                    )
                    if last_attempt == as_of_date:
                        stats["same_day_skipped"] += 1
                        continue

                stats["attempted"] += 1

                # 无 PIT 白名单 / 无个股板块交集 → 直接 fail-closed，不调 LLM
                if not board_names_map or not board_codes:
                    _write(
                        primary=None,
                        secondary=(),
                        summary=None if existing is not None else "",
                        attribution_source=ATTR_UNKNOWN_PRIMARY,
                        drift=None,
                    )
                    continue

                base = _safe_attribution(
                    board_codes,
                    metrics,
                    manual_override=None,
                    current_primary=existing_primary,
                    existing_sector_name=existing_sector_name,
                    name_to_code=name_to_code,
                    as_of=as_of_date,
                    metrics_as_of=metrics_as_of,
                )
                # 指标陈旧（> MAX_METRICS_STALE_DAYS）或无可用指标 → fail-closed，不调 LLM
                staleness_days = _finite_float(base.get("staleness_days"))
                if (
                    not metrics
                    or metrics_as_of is None
                    or base.get("stale_metrics")
                    or base.get("unknown_primary")
                    or (
                        staleness_days is not None
                        and staleness_days > MAX_METRICS_STALE_DAYS
                    )
                ):
                    _write(
                        primary=None,
                        secondary=(),
                        summary=None if existing is not None else "",
                        attribution_source=ATTR_UNKNOWN_PRIMARY,
                        drift=None,
                    )
                    continue

                prompt = _build_onboarding_prompt(
                    symbol=symbol,
                    name=position_name,
                    as_of=as_of_date,
                    board_codes=board_codes,
                    board_names=board_names_map,
                    metrics=metrics,
                    base=base,
                    cards=cards,
                    existing_primary=existing_primary,
                    existing_sector_name=existing_sector_name,
                )

                stats["llm_calls"] += 1
                try:
                    raw = llm_call(prompt, timeout_s)
                except Exception as exc:  # noqa: BLE001 — LLM 异常 fail-closed
                    logger.warning(
                        "[Node7Onboarding] 建档 LLM 调用失败（fail-closed unknown_primary）: %s - %s",
                        symbol,
                        exc,
                    )
                    raw = None

                parsed = _parse_agent_output(raw, board_codes)
                if parsed is None:
                    logger.info(
                        "[Node7Onboarding] 建档输出无效/空白（fail-closed unknown_primary）: %s",
                        symbol,
                    )
                    _write(
                        primary=None,
                        secondary=(),
                        summary=None if existing is not None else "",
                        attribution_source=ATTR_UNKNOWN_PRIMARY,
                        drift=None,
                    )
                    continue

                primary, secondary, summary = parsed
                _write(
                    primary=primary,
                    secondary=secondary,
                    summary=summary,
                    attribution_source=ATTR_ONBOARDING_AGENT,
                    drift=_drift_value(base),
                )
            except Exception as exc:  # noqa: BLE001 — 单只持仓失败不拖垮其余
                logger.warning(
                    "[Node7Onboarding] 持仓建档单票失败（跳过）: %s - %s", symbol, exc
                )
                stats["errors"].append(f"{symbol}: {exc}")

        session.commit()
    except Exception as exc:  # noqa: BLE001 — 写库整体失败 fail-open，不阻断 Phase 2
        logger.warning(
            "[Node7Onboarding] 持仓建档写库失败（降级，不阻断 Phase 2）: %s", exc
        )
        stats["errors"].append(str(exc))
        stats["created"] = 0
        stats["updated"] = 0
        if session is not None:
            try:
                session.rollback()
            except Exception:  # noqa: BLE001
                pass
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass

    return stats


__all__ = [
    "ONBOARDING_ENV_KEY",
    "BOARD_CACHE_ENV_KEY",
    "DEFAULT_BOARD_CACHE_PATH",
    "onboard_holdings",
]
