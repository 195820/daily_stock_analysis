# -*- coding: utf-8 -*-
"""Node 6 v5-defensive：唯一 Node 6 核心（防御/唤醒 + 双卡 + Fail-Closed 核验）。

契约来源：`got_node_6_v2_0.md` §三。红线：

1. **单一核心**：不保留 v2/v3 分支、A6 glue、埋伏通道、T3 仲裁、跨节点共振。
2. **硬删除仅两类**：`tier == "veto_shell"` 与 Node 4 实质利空
   （`confidence >= policy.negative_min_confidence`，sector_wide / leader_spillover）。
   高位 / overheat / 拥挤只做软降级，禁止硬杀。
3. **双轴小池**：`active_core` 由 Node 3 资金相位驱动（probing/confirming 入池，
   climax 软降级，fading/silent 出池）；`dormant` 仅 `confirming` 或 Node 4 正向
   催化 / 发酵簇解冻。Node 3 引擎关闭（空字典）与供数缺失（全量 silent）显式区分，
   均降级为全量 `active_core` 入池，不塌池。
4. **持仓旁路**：`HoldingBrief.board_codes` 穿透 dormant / veto_shell 直连红灯，
   纯确定性执行，LLM 故障时照常产出 `watch_alerts`。
5. **Fail-Closed**：只有 `resonance_confirm` 可进 `actionable`；LLM 缺失/异常/空
   返回/解析失败一律 `actionable = 0`，并落盘 `llm_status = "failed"`。
   离线/回放显式 `enforce_verify=False` 才保留证据分类。

本模块纯函数式构建，不写归档；归档由 `write_defensive_artifact` 单独完成。
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import math
import os
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from src.got.indicators import clip
from src.got.node6.aperture import build_aperture
from src.got.node6.evidence import BoardEvidence, build_evidence_package
from src.got.node6.identity import IdentityIndex
from src.got.node6.output import role_for_lane
from src.got.node6.policy import (
    POLICY_VERSION_V5_DEFENSIVE,
    Node6V5Policy,
    load_node6_v5_policy,
)
from src.got.schemas import SectorIntel

logger = logging.getLogger(__name__)

__all__ = [
    "DEFENSIVE_ARTIFACT_NAME",
    "V5Result",
    "build_artifact_payload",
    "build_v5_defensive",
    "render_defensive_summary",
    "write_defensive_artifact",
]

DEFENSIVE_ARTIFACT_NAME = "node6_v5_defensive.json"
UNKNOWN_FAMILIES = frozenset({"", "其他", "无归属"})

CAPITAL_ACTIVE_PHASES = frozenset({"probing", "confirming"})
CAPITAL_OFF_PHASES = frozenset({"fading", "silent"})
CAPITAL_PHASE_ZH = {
    "silent": "静默",
    "probing": "试探",
    "confirming": "确认",
    "climax": "高潮",
    "fading": "衰竭",
}

VERIFY_RESONANCE = "resonance_confirm"
VERIFY_INSUFFICIENT = "insufficient_evidence_watch"
VERIFY_CAUTION = frozenset({"logic_divergence_downgrade", "mystic_reject"})


@dataclass
class V5Result:
    """v5-defensive 运行产物。"""

    intels: list[SectorIntel] = field(default_factory=list)
    watch_alerts: list[dict] = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    position_limit: float = 0.0


@dataclass
class _Holding:
    """持仓旁路的最小事实集（dict / HoldingBrief 统一解析）。"""

    symbol: str
    name: str
    sector_name: str = ""
    board_codes: list[str] = field(default_factory=list)


class _AttrView:
    """dict / 对象统一属性视图（`build_evidence_package` 只读属性）。"""

    __slots__ = ("_raw",)

    def __init__(self, raw: Any):
        self._raw = raw

    def __getattr__(self, key: str) -> Any:
        raw = object.__getattribute__(self, "_raw")
        if isinstance(raw, Mapping):
            return raw.get(key)
        return getattr(raw, key, None)


@dataclass
class _ApertureRow:
    code: str
    name: str
    detail: Any

    def __getattr__(self, key: str) -> Any:
        """把 code/name 之外的特征读取代理给底层 detail。"""
        detail = object.__getattribute__(self, "detail")
        return getattr(detail, key, None)


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _coerce_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return date.today()


def _short(text: Any, limit: int = 32) -> str:
    value = str(text or "").strip().replace("\n", " ")
    return value if len(value) <= limit else value[:limit] + "…"


def _title_token(text: Any) -> str:
    value = str(text or "").strip()
    if not value:
        return ""
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------------------
# 归一化：供数 / 特征 / 持仓
# ---------------------------------------------------------------------------


def _board_codes_of(stock: Any) -> list[str]:
    raw = _get(stock, "board_codes") or ()
    if isinstance(raw, str):
        raw = [raw]
    return [str(code) for code in raw if code]


def _normalize_rows(items: Optional[Iterable[Any]]) -> list[_ApertureRow]:
    """dict / 特征对象 → 统一孔径行；缺失 code 的行丢弃。"""
    rows: list[_ApertureRow] = []
    for item in items or ():
        if isinstance(item, str):
            code = item.strip()
            if code:
                rows.append(_ApertureRow(code, code, _AttrView({})))
            continue
        code = str(
            _get(item, "code")
            or _get(item, "symbol")
            or _get(item, "stock_code")
            or ""
        ).strip()
        if not code:
            continue
        name = str(_get(item, "name") or _get(item, "stock_name") or "").strip() or code
        rows.append(_ApertureRow(code, name, _AttrView(item) if not hasattr(item, "code") else item))
    return rows


def _sector_rows(supply: Any) -> list[Any]:
    """供数 sectors → 带 code 的行（dict 复制补 code，对象保留原引用）。"""
    raw = _get(supply, "sectors") or {}
    if not isinstance(raw, Mapping):
        return []
    rows: list[Any] = []
    for key, value in raw.items():
        if isinstance(value, Mapping):
            row = dict(value)
            row.setdefault("code", str(key))
            rows.append(row)
        elif _get(value, "code"):
            rows.append(value)
    return rows


def _sector_code(sector: Any) -> str:
    return str(_get(sector, "code") or "").strip()


def _sector_name(sector: Any) -> str:
    return str(_get(sector, "name") or "").strip()


def _find_sector(
    code: str,
    name: str,
    sectors_by_code: Mapping[str, Any],
    identity: Optional[IdentityIndex],
) -> Optional[Any]:
    if code in sectors_by_code:
        return sectors_by_code[code]
    if identity is not None:
        for candidate in (name, code):
            match = identity.match(candidate) if candidate else None
            if match and match.code in sectors_by_code:
                return sectors_by_code[match.code]
    return None


def _canonicalize_rows(
    rows: Iterable[_ApertureRow],
    sectors_by_code: Mapping[str, Any],
    identity: Optional[IdentityIndex],
) -> list[_ApertureRow]:
    """把 feature code 归一到供数板块 code（同名不同码时）。"""
    out: list[_ApertureRow] = []
    for row in rows:
        sector = _find_sector(row.code, row.name, sectors_by_code, identity)
        code = _sector_code(sector) or row.code
        out.append(_ApertureRow(code, row.name, row.detail))
    return out


def _tier_map(sector_tiers: Any) -> dict[str, str]:
    """PIT 314 词表 → {code: tier}；支持 Mapping 或 `SectorTierReport.tiers`。"""
    if sector_tiers is None:
        return {}
    if isinstance(sector_tiers, Mapping):
        inner = sector_tiers.get("tiers")
        if isinstance(inner, Mapping):
            source: Mapping = inner
        else:
            source = sector_tiers
    else:
        inner = getattr(sector_tiers, "tiers", None)
        if not isinstance(inner, Mapping):
            return {}
        source = inner
    return {
        str(code): str(tier or "").strip().lower()
        for code, tier in source.items()
        if code
    }


def _tier_of(code: str, sector: Any, tier_map: Mapping[str, str]) -> str:
    tier = tier_map.get(code)
    if not tier and sector is not None:
        tier = str(_get(sector, "tier") or "").strip().lower()
    return tier or "active_core"


def _holding_specs(holdings: Any) -> list[_Holding]:
    specs: list[_Holding] = []
    seen: set[str] = set()
    for item in holdings or ():
        symbol = str(
            _get(item, "symbol")
            or _get(item, "code")
            or _get(item, "stock_code")
            or ""
        ).strip()
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        name = str(_get(item, "name") or _get(item, "stock_name") or symbol).strip()
        sector_name = str(_get(item, "sector_name") or "").strip()
        raw = _get(item, "board_codes") or ()
        if isinstance(raw, str):
            raw = [raw]
        codes = [str(code).strip() for code in raw if str(code or "").strip()]
        specs.append(_Holding(symbol, name or symbol, sector_name, codes))
    return specs


# ---------------------------------------------------------------------------
# Node 3 资金状态
# ---------------------------------------------------------------------------


def _capital_lookup(capital: Any) -> dict[str, Any]:
    states = _get(capital, "board_capital_state") or {}
    if not isinstance(states, Mapping):
        return {}
    out: dict[str, Any] = {}
    for key, state in states.items():
        code = str(_get(state, "board_code") or key or "").strip()
        if code:
            out[code] = state
    return out


def _capital_phase(state: Any) -> str:
    if state is None:
        return ""
    return str(_get(state, "capital_phase") or "silent").strip().lower()


def _capital_mode(states: Mapping[str, Any]) -> tuple[str, int]:
    """引擎关闭（空字典）/ 供数缺失（全量 silent）/ 正常三态。"""
    if not states:
        return "engine_off", 0
    phases = [_capital_phase(state) for state in states.values()]
    if phases and all(phase == "silent" for phase in phases):
        return "silent_all", len(phases)
    return "active", len(phases)


# ---------------------------------------------------------------------------
# Node 4：利空硬删除 / 冷门唤醒 / 发酵簇
# ---------------------------------------------------------------------------


def _calendar_events(news: Any) -> list[Any]:
    calendar = _get(news, "catalyst_calendar")
    return list(_get(calendar, "events") or ())


def _rows_for_board(
    mapping: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
) -> list[dict]:
    """按 board_code 直取；identity 命中名称键时并入（不代表评分准入）。"""
    if not isinstance(mapping, Mapping):
        return []
    rows: list[dict] = []
    for key, value in mapping.items():
        matched = str(key) == sector_code
        if not matched and identity is not None:
            match = identity.match(str(key))
            matched = bool(match and match.code == sector_code)
        if not matched:
            continue
        for row in value or ():
            if isinstance(row, Mapping):
                rows.append(dict(row))
    return rows


def _ai_rows_for(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
) -> list[dict]:
    return _rows_for_board(_get(news, "board_news_evidence") or {}, sector_code, identity)


def _event_names(event: Any) -> list[str]:
    names = [_get(event, "sector")]
    names.extend(list(_get(event, "affected_sectors") or ()))
    return [str(name) for name in names if name]


def _names_match_board(
    names: Iterable[str],
    sector_code: str,
    identity: Optional[IdentityIndex],
) -> bool:
    if identity is None:
        return False
    for name in names:
        match = identity.match(name)
        if match and match.code == sector_code:
            return True
    return False


def _negative_reasons(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
    policy: Node6V5Policy,
) -> list[str]:
    """Node 4 实质利空：日历事件 / AI 归属行 / sector_wide|leader_spillover 告警。"""
    reasons: list[str] = []
    threshold = float(policy.negative_min_confidence)
    for event in _calendar_events(news):
        direction = str(_get(event, "direction", "") or "").lower()
        confidence = _num(_get(event, "confidence", 0.0)) or 0.0
        if direction != "negative" or confidence < threshold:
            continue
        if _names_match_board(_event_names(event), sector_code, identity):
            title = str(_get(event, "title", "") or "").strip()
            reasons.append(f"negative_catalyst:{title or sector_code}")
    for row in _ai_rows_for(news, sector_code, identity):
        direction = str(row.get("direction") or "").lower()
        confidence = _num(row.get("confidence")) or 0.0
        if direction == "negative" and confidence >= threshold:
            title = str(row.get("title") or row.get("summary") or "").strip()
            reasons.append(f"negative_catalyst:{title or sector_code}")
    # v2.0 负面告警（仅 sector_wide / leader_spillover 跨板块生效；
    # holding_direct 只打个股、suppressed_to_ledger 已降级，均不进板块理由）
    for alert in _get(news, "negative_alerts") or []:
        if not isinstance(alert, Mapping):
            continue
        scope = str(alert.get("alert_scope") or "")
        if scope not in {"sector_wide", "leader_spillover"}:
            continue
        confidence = _num(alert.get("confidence")) or 0.0
        if confidence < threshold:
            continue
        codes = [str(alert.get("board_code") or "")]
        codes.extend(str(code or "") for code in (alert.get("board_codes") or ()))
        matched = sector_code in {code for code in codes if code}
        if not matched:
            board_name = alert.get("board_name")
            names = [str(board_name)] if board_name else []
            matched = _names_match_board(names, sector_code, identity)
        if not matched:
            continue
        event_type = str(alert.get("event_type") or "negative")
        alert_id = str(alert.get("alert_id") or "").strip()
        reason = f"negative_alert:{event_type}:{alert_id or sector_code}"
        if reason not in reasons:
            reasons.append(reason)
    return reasons


def _positive_wake(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
    policy: Node6V5Policy,
) -> tuple[bool, list[str]]:
    """冷门唤醒：仅高置信（≥0.70）且实质（impact ≥ wake_min_impact）正向事件。"""
    details: list[str] = []
    min_conf = float(policy.wake_min_confidence)
    min_impact = float(policy.wake_min_impact)
    for event in _calendar_events(news):
        direction = str(_get(event, "direction", "") or "").lower()
        confidence = _num(_get(event, "confidence", 0.0)) or 0.0
        impact = _num(_get(event, "impact_level", 1)) or 1.0
        if direction != "positive" or confidence < min_conf or impact < min_impact:
            continue
        if _names_match_board(_event_names(event), sector_code, identity):
            details.append(str(_get(event, "title", "") or "positive_event"))
    for row in _ai_rows_for(news, sector_code, identity):
        direction = str(row.get("direction") or "").lower()
        confidence = _num(row.get("confidence")) or 0.0
        impact = _num(row.get("impact", 1)) or 1.0
        if direction == "positive" and confidence >= min_conf and impact >= min_impact:
            details.append(str(row.get("title") or row.get("summary") or "positive_event"))
    for row in _rows_for_board(_get(news, "board_events") or {}, sector_code, identity):
        if str(row.get("direction") or "").lower() != "positive":
            continue
        confidence = _num(row.get("confidence")) or 0.0
        if confidence < min_conf:
            continue
        impact = 3 if confidence >= 0.8 else 2 if confidence >= 0.7 else 1
        if impact < min_impact:
            continue
        details.append(str(row.get("title") or row.get("summary") or "positive_event"))
    return bool(details), details


def _fermenting_wake(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
) -> Optional[str]:
    """台账发酵簇解冻：命中板块且方向非负（mentions 已在 Node 4 侧阈值化）。"""
    for cluster in _get(news, "fermenting_clusters") or []:
        if not isinstance(cluster, Mapping):
            continue
        if str(cluster.get("direction") or "").lower() == "negative":
            continue
        code = str(cluster.get("board_code") or "").strip()
        matched = code == sector_code
        if not matched and identity is not None:
            names = [str(cluster.get("board_name") or "")]
            matched = _names_match_board([name for name in names if name], sector_code, identity)
        if not matched:
            continue
        mentions = cluster.get("mentions")
        return f"fermenting_cluster:{mentions if mentions is not None else '?'}提及"
    return None


# ---------------------------------------------------------------------------
# 软信号 / 卡片 / 拥挤度
# ---------------------------------------------------------------------------


def _sector_risk(sector: Any) -> Optional[float]:
    if not sector:
        return None
    values = [
        value for value in (
            _num(_get(sector, "distribution_risk")),
            _num(_get(sector, "distribution_risk_weighted")),
        )
        if value is not None
    ]
    return max(values) if values else None


def _sector_soft(sector: Any, policy: Node6V5Policy) -> bool:
    """软降权（caution，不硬删）：派发超线 / 拥挤背离 / 供数显式标。"""
    if not sector:
        return False
    if bool(_get(sector, "soft_downgrade", False)):
        return True
    if bool(_get(sector, "crowded_divergence", False)):
        return True
    risk = _sector_risk(sector)
    return risk is not None and risk >= float(policy.distribution_risk_limit)


def _position_limit(market: Any, regime: Any, policy: Node6V5Policy) -> float:
    """仓位上限（原 v3 公式内联，不再依赖已退役的 select.py）。"""
    raw = _get(market, "position_limit")
    pos = _num(raw)
    budget = _num(_get(regime, "risk_budget"))
    fallback = float(policy.position_missing_fallback)
    if pos is None:
        pos = min(fallback, budget if budget is not None else fallback)
    elif pos <= 0.0:
        return 0.0
    if int(_get(regime, "transition_count", 0) or 0) >= int(policy.transition_penalty_min_count):
        pos *= float(policy.transition_penalty)
    pos = min(pos, budget if budget is not None else pos, float(policy.position_cap))
    return clip(pos, 0.0, 1.0)


def _semantic_card(
    sector: Any,
    code: str,
    name: str,
    tier: str,
    policy: Node6V5Policy,
) -> str:
    """Node 2 供给侧 1 行语义卡；供数已给则逐字透传，否则按契约字段重建。"""
    if sector:
        existing = _get(sector, "semantic_card")
        if existing:
            return str(existing)
    tier_text = tier or (str(_get(sector, "tier") or "") if sector else "") or "NA"
    position = _get(sector, "ma60_position") if sector else None
    position_text = "NA" if position is None else str(position)
    healthy = _get(sector, "healthy_tradeable_count") if sector else None
    members = _get(sector, "n_members") if sector else None
    risk = _sector_risk(sector)
    risk_text = f"{risk:.0%}" if risk is not None else "NA"
    safety = "NA" if risk is None else ("警戒" if risk >= float(policy.distribution_risk_limit) else "安全")
    streak = _get(sector, "streak_days") if sector else None
    streak_text = "NA" if streak is None else str(streak)
    zscore = _num(_get(sector, "zscore_20d")) if sector else None
    z_text = f"{zscore:+.1f}" if zscore is not None else "NA"
    return (
        f"状态:{tier_text} | 位置:MA60{position_text} | "
        f"健康股:{'NA' if healthy is None else healthy}/{'NA' if members is None else members} | "
        f"派发占比:{risk_text}({safety}) | 资金:{streak_text}日连流(Z={z_text})"
    )


def _capital_card(state: Any) -> str:
    """Node 3 资金博弈 1 行语义卡；无状态时也给出可读占位。"""
    if state is None:
        return "资金:无状态 | 份额分位:NA | 价量:NA | 净流比:NA | 背离:NA"
    existing = _get(state, "semantic_card")
    if existing:
        return str(existing)
    phase = _capital_phase(state) or "silent"
    layer1 = _get(state, "layer1_flow") or {}
    layer3 = _get(state, "layer3_netflow") or {}
    share = _num(_get(layer1, "amt_share_pct_60d"))
    share_text = f"{share:.2f}" if share is not None else "NA"
    pv = str(_get(layer1, "pv_confirm_tag") or "NA")
    flow_ratio = _num(_get(layer3, "flow_ratio"))
    flow_text = f"{flow_ratio:+.2%}" if flow_ratio is not None else "NA"
    divergence = str(_get(layer3, "divergence_tag") or "NA")
    return (
        f"资金:{CAPITAL_PHASE_ZH.get(phase, phase)} | 份额分位:{share_text} | "
        f"价量:{pv} | 净流比:{flow_text} | 背离:{divergence}"
    )


def _capital_alert_text(state: Any) -> Optional[str]:
    if state is None:
        return None
    alerts: list[str] = []
    if _capital_phase(state) == "fading":
        alerts.append("资金衰竭")
    layer3 = _get(state, "layer3_netflow") or {}
    if str(_get(layer3, "divergence_tag") or "").lower() == "distributing":
        alerts.append("派发背离")
    return "；".join(alerts) or None


def _ths_hot_rows(*sources: Any) -> dict[str, float]:
    """THS 板块热度查找：调用方可将 SectorContext 挂在 supply/market/sector_tiers 上。"""
    for source in sources:
        rows = _get(source, "ths_hot_sectors")
        if not rows:
            rows = _get(_get(source, "meta"), "ths_hot_sectors")
        if not rows and isinstance(source, Mapping):
            rows = source.get("ths_hot_sectors")
        if isinstance(rows, Mapping) and rows:
            return {
                str(name): (_num(value) or 0.0)
                for name, value in rows.items()
                if name
            }
    return {}


def _hot_lookup(rows: Mapping[str, float]) -> dict[str, tuple[int, float]]:
    ordered = sorted(rows.items(), key=lambda item: -item[1])
    return {name: (index + 1, value) for index, (name, value) in enumerate(ordered)}


def _crowding_tag(
    name: str,
    hot_lookup: Mapping[str, tuple[int, float]],
    has_ths: bool,
    sentiment: Any,
) -> Optional[str]:
    parts: list[str] = []
    hit = hot_lookup.get(name)
    if hit is None:
        for key, value in hot_lookup.items():
            if len(name) >= 2 and (name in key or key in name):
                hit = value
                break
    parts.append(f"THS热榜#{hit[0]}({hit[1]:.1f})" if hit else ("THS未上榜" if has_ths else "THS缺失"))
    temperature = _num(_get(sentiment, "market_temperature"))
    fear_greed = _num(_get(sentiment, "fear_greed_index"))
    if temperature is not None:
        parts.append(f"温度{temperature:.2f}")
    if fear_greed is not None:
        parts.append(f"恐贪{fear_greed:.2f}")
    if temperature is not None and temperature >= 0.80:
        parts.append("高温拥挤")
    if fear_greed is not None and fear_greed >= 0.80:
        parts.append("贪婪")
    return " | ".join(parts) if parts else None


# ---------------------------------------------------------------------------
# 事件时间线 / 证据闭包
# ---------------------------------------------------------------------------


def _event_timeline(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
) -> list[str]:
    """推送事件 + AI 负面 + 台账历史 → 紧凑时间线（最多 8 行）。"""
    lines: list[str] = []
    for row in _rows_for_board(_get(news, "board_events") or {}, sector_code, identity):
        direction = str(row.get("direction") or "neutral").lower()
        title = _short(row.get("title") or row.get("summary") or "")
        if title:
            lines.append(f"push:{direction}:{title}")
    for row in _ai_rows_for(news, sector_code, identity):
        if str(row.get("direction") or "").lower() != "negative":
            continue
        title = _short(row.get("title") or row.get("summary") or "")
        if title:
            lines.append(f"ai-:{title}")
    for row in _rows_for_board(_get(news, "board_ledger_evidence") or {}, sector_code, identity):
        direction = str(row.get("direction") or "neutral").lower()
        title = _short(row.get("title") or row.get("summary") or "")
        if title:
            lines.append(f"ledger:{direction}:{title}")
    return lines[:8]


def _row_token(row: Mapping[str, Any]) -> str:
    token = str(
        row.get("event_id")
        or row.get("cluster_id")
        or row.get("item_id")
        or ""
    ).strip()
    if token:
        return token
    return _title_token(row.get("title") or row.get("summary") or "")


def _evidence_ids(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
) -> list[str]:
    """为板块收集合法证据闭包：ledger:{item_id} / news:{event_id|hash} / push:…。"""
    ids: list[str] = []

    def _add(value: str) -> None:
        if value and value not in ids:
            ids.append(value)

    for row in _rows_for_board(_get(news, "board_ledger_evidence") or {}, sector_code, identity):
        item_id = str(row.get("item_id") or row.get("cluster_id") or "").strip()
        if item_id:
            _add(f"ledger:{item_id}")
    for row in _ai_rows_for(news, sector_code, identity):
        token = _row_token(row)
        if token:
            _add(f"news:{token}")
    for row in _rows_for_board(_get(news, "board_events") or {}, sector_code, identity):
        token = _row_token(row)
        if token:
            _add(f"push:{token}")
    return ids


# ---------------------------------------------------------------------------
# SectorIntel 装配（双卡并列）
# ---------------------------------------------------------------------------


def _build_intel(
    *,
    board: BoardEvidence,
    sector: Any,
    tier: str,
    state: Any,
    classification: str,
    reasons: list[str],
    selection_rank: Optional[int],
    policy: Node6V5Policy,
    hot_lookup: Mapping[str, tuple[int, float]],
    has_ths: bool,
    sentiment: Any,
    timeline: list[str],
) -> SectorIntel:
    detail = board.detail
    terms = board.terms or {}
    term_count = max(1, len(terms))
    missing = sum(1 for term in board.missing_terms if term in terms)
    coverage = clip(1.0 - missing / term_count, 0.0, 1.0)
    confidence = clip(0.5 + 0.5 * coverage, 0.0, 1.0)

    tech_card = _semantic_card(sector, board.code, board.name, tier, policy)
    capital_card = _capital_card(state)
    crowding = _crowding_tag(board.name, hot_lookup, has_ths, sentiment)
    phase = _capital_phase(state) or None

    reason_text = f"{board.name}: {classification}"
    if reasons:
        reason_text += " | " + "; ".join(reasons)
    if timeline:
        reason_text += " | 事件: " + " / ".join(timeline[:4])
    reason_text += f" | tech: {tech_card} | capital: {capital_card}"
    if crowding:
        reason_text += f" | 拥挤: {crowding}"

    lifecycle = _get(detail, "lifecycle")
    indicators = _get(detail, "indicators") or {}
    ma60_bias = _num(_get(indicators, "ma60_bias"))
    tech_score = _num(_get(detail, "strength_score")) or 0.0
    overheat = _num(_get(detail, "overheat_severity"))
    if overheat is not None:
        overheat = clip(overheat, 0.0, 1.0)
    temperature = _num(_get(sentiment, "market_temperature"))
    if sentiment is None:
        sentiment_check = "missing"
    elif temperature is not None and temperature >= 0.80:
        sentiment_check = "high"
    else:
        sentiment_check = "low"

    return SectorIntel(
        sector_name=board.name,
        sector_code=board.code,
        sector_type=str(_get(sector, "type") or "concept") if sector else "concept",
        phase=_get(lifecycle, "continuous_phase"),
        sector_role=role_for_lane(_get(detail, "lane_hint"), board.source),
        lane_hint=_get(detail, "lane_hint"),
        tech_score=clip(tech_score, 0.0, 100.0),
        tech_detail=f"source={board.source}, tier={tier}, v5_defensive",
        capital_check="neutral",
        capital_detail=capital_card,
        news_check="catalyzed" if any(r.startswith("dormant_woken") for r in reasons) else "neutral",
        sentiment_check=sentiment_check,
        sentiment_detail=crowding or "",
        composite_score=round(clip(board.evidence_score * 100.0, 0.0, 100.0), 1),
        confidence=round(confidence, 3),
        classification=classification,
        reasoning=reason_text,
        overheat_severity=overheat,
        frame_group=board.family or None,
        momentum_state=_get(detail, "momentum_state"),
        rs_mom_decay_2d=_num(_get(detail, "rs_mom_decay_2d")),
        selection_source=board.source,
        shortlist_rank=None,
        ma60_bias=ma60_bias,
        policy_version=POLICY_VERSION_V5_DEFENSIVE,
        evidence_score=clip(float(board.evidence_score), 0.0, 1.0),
        score_contributions=dict(board.contributions),
        selection_rank=selection_rank,
        veto_reason=None,
        capital_phase=phase,
        capital_semantic_card=capital_card,
        capital_alert=_capital_alert_text(state),
        tech_supply_card=tech_card,
        capital_game_card=capital_card,
        crowding_tag=crowding,
    )


# ---------------------------------------------------------------------------
# 持仓旁路：watch_alerts（纯确定性，LLM 故障照常产出）
# ---------------------------------------------------------------------------


def _capital_alert_matches(
    alert: Mapping[str, Any],
    symbol: str,
    board_codes: list[str],
    sector_names: list[str],
) -> bool:
    alert_symbol = str(alert.get("symbol") or "").strip()
    if alert_symbol and alert_symbol == symbol:
        return True
    alert_code = str(alert.get("board_code") or "").strip()
    if alert_code and alert_code in board_codes:
        return True
    alert_name = str(alert.get("board_name") or "").strip()
    if not alert_name:
        return False
    for name in sector_names:
        if not name:
            continue
        if alert_name == name:
            return True
        if len(alert_name) >= 3 and (alert_name in name or name in alert_name):
            return True
    return False


def _build_watch_alerts(
    holding_specs: list[_Holding],
    supply: Any,
    sectors_by_code: Mapping[str, Any],
    identity: Optional[IdentityIndex],
    news: Any,
    capital: Any,
    policy: Node6V5Policy,
) -> list[dict]:
    """持仓/自选防雷旁路：每只持仓一条告警，穿透 dormant / veto_shell。"""
    stocks = _get(supply, "stocks") or {}
    if not isinstance(stocks, Mapping):
        stocks = {}
    else:
        stocks = {str(key): value for key, value in stocks.items()}
    states = _capital_lookup(capital)
    capital_alerts = list(_get(capital, "holdings_capital_alerts") or [])
    news_alerts = list(_get(news, "negative_alerts") or [])

    alerts: list[dict] = []
    for spec in holding_specs:
        stock = stocks.get(spec.symbol)
        board_codes = list(spec.board_codes)
        if not board_codes and stock is not None:
            board_codes = _board_codes_of(stock)

        sector_rows: list[Any] = []
        seen_sectors: set[str] = set()
        for code in board_codes:
            sector = sectors_by_code.get(code)
            if sector is None and identity is not None and spec.sector_name:
                match = identity.match(spec.sector_name)
                if match and match.code in sectors_by_code:
                    sector = sectors_by_code[match.code]
            if sector is None:
                continue
            key = _sector_code(sector) or str(code)
            if key in seen_sectors:
                continue
            seen_sectors.add(key)
            sector_rows.append(sector)

        sector_names = [_sector_name(sector) for sector in sector_rows if _sector_name(sector)]
        if spec.sector_name:
            sector_names.append(spec.sector_name)

        reasons: list[str] = []

        def _add(reason: str) -> None:
            if reason and reason not in reasons:
                reasons.append(reason)

        alert_flag = False
        reduce_flag = False
        sector_dist_alert = False
        capital_flag = False
        news_flag = False

        if stock is None:
            _add("supply_missing")
        elif bool(_get(stock, "veto_red", False)):
            alert_flag = True
            _add("stock_veto_red")
            veto_score = _num(_get(stock, "veto_score"))
            if veto_score is not None:
                _add(f"veto_score={veto_score:.2f}")

        for sector in sector_rows:
            code = _sector_code(sector)
            tier = str(_get(sector, "tier") or "").lower()
            if tier == "veto_shell":
                alert_flag = True
                _add("sector_veto_shell")
            negative = _negative_reasons(news, code, identity, policy)
            if negative:
                alert_flag = True
                _add("sector_negative_catalyst")
                for reason in negative:
                    _add(reason)
            risk = _sector_risk(sector)
            if risk is not None and risk >= float(policy.distribution_risk_limit):
                sector_dist_alert = True
                reduce_flag = True
                _add("distribution_risk")
                _add(f"distribution_risk={risk:.0%}")
            if bool(_get(sector, "crowded_divergence", False)):
                sector_dist_alert = True
                reduce_flag = True
                _add("crowded_divergence")
            state = states.get(code)
            if _capital_phase(state) == "fading":
                reduce_flag = True
                _add("capital_phase_fading")
            layer3 = _get(state, "layer3_netflow") or {}
            if str(_get(layer3, "divergence_tag") or "").lower() == "distributing":
                reduce_flag = True
                _add("capital_distributing")

        for alert in capital_alerts:
            if not isinstance(alert, Mapping):
                continue
            if not _capital_alert_matches(alert, spec.symbol, board_codes, sector_names):
                continue
            capital_flag = True
            reduce_flag = True
            severity = str(alert.get("severity") or "").lower()
            if severity in {"high", "critical"}:
                alert_flag = True
            trigger = str(alert.get("trigger") or "capital_alert")
            _add(f"capital_alert:{trigger}:{severity or 'unknown'}")

        for alert in news_alerts:
            if not isinstance(alert, Mapping):
                continue
            if str(alert.get("alert_scope") or "") != "holding_direct":
                continue
            if str(alert.get("stock_code") or "").strip() != spec.symbol:
                continue
            news_flag = True
            alert_flag = True
            event_type = str(alert.get("event_type") or "negative")
            alert_id = str(alert.get("alert_id") or "").strip()
            _add(f"holding_negative:{event_type}:{alert_id}" if alert_id else f"holding_negative:{event_type}")

        if not reasons:
            _add("no_alert")

        if alert_flag:
            level = "alert"
        elif reduce_flag:
            level = "reduce"
        else:
            level = "hold"

        sector_name = sector_names[0] if sector_names else (spec.sector_name or None)
        alerts.append({
            "code": spec.symbol,
            "name": spec.name,
            "level": level,
            "stock_veto_alert": bool(stock is not None and _get(stock, "veto_red", False)),
            "sector_dist_alert": sector_dist_alert,
            "capital_alert": capital_flag,
            "news_alert": news_flag,
            "reasons": reasons,
            "sector_name": sector_name,
        })
    return alerts


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def _counts(intels: Iterable[SectorIntel], excluded: Mapping[str, str]) -> dict[str, int]:
    counts = {"actionable": 0, "caution": 0, "watch": 0, "exclude": len(excluded)}
    for intel in intels:
        if intel.classification in counts:
            counts[intel.classification] += 1
    return counts


def _build_core(
    *,
    supply: Any,
    features: Optional[Iterable[Any]],
    holdings: Optional[Iterable[Any]],
    news: Any,
    capital: Any,
    sentiment: Any,
    market: Any,
    regime: Any,
    sector_tiers: Any,
    as_of: Any,
    policy: Optional[Node6V5Policy],
    pull_ledger: bool = False,
) -> tuple[V5Result, Optional[IdentityIndex]]:
    as_of_date = _coerce_date(as_of)
    if not isinstance(policy, Node6V5Policy):
        policy = load_node6_v5_policy()
    position_limit = _position_limit(market, regime, policy)
    feature_rows = _normalize_rows(features)
    holding_specs = _holding_specs(holdings)

    if supply is None:
        watch_alerts = _build_watch_alerts(
            holding_specs, None, {}, None, news, capital, policy,
        )
        meta = {
            "status": "missing_supply",
            "policy_version": POLICY_VERSION_V5_DEFENSIVE,
            "requested_core": policy.requested_core,
            "effective_core": policy.effective_core,
            "policy_snapshot": policy.snapshot(),
            "as_of": as_of_date.isoformat(),
            "aperture_size": 0,
            "features_size": len(feature_rows),
            "supply_only_size": 0,
            "holdings_size": len(holding_specs),
            "holdings_unchecked": len(holding_specs),
            "capital_state_mode": "engine_off",
            "capital_state_size": 0,
            "capital_coverage": 0.0,
            "counts": {"actionable": 0, "caution": 0, "watch": 0, "exclude": 0},
            "excluded": {},
            "woken_dormant": [],
            "soft_downgrade": [],
            "watch_alerts": len(watch_alerts),
            "position_limit": position_limit,
        }
        return V5Result(intels=[], watch_alerts=watch_alerts, meta=meta, position_limit=position_limit), None

    sector_rows = _sector_rows(supply)
    sectors_by_code = {
        _sector_code(row): row for row in sector_rows if _sector_code(row)
    }
    supply_identity = IdentityIndex(sector_rows) if sector_rows else None

    feature_rows = _canonicalize_rows(feature_rows, sectors_by_code, supply_identity)
    feature_by_code: dict[str, _ApertureRow] = {}
    for row in feature_rows:
        feature_by_code.setdefault(row.code, row)

    tier_map = _tier_map(sector_tiers)
    extra_boards = [
        {
            "code": code,
            "name": row.name,
            "family": str(_get(row.detail, "frame_group") or ""),
        }
        for code, row in feature_by_code.items()
        if code not in sectors_by_code
    ]
    extra_boards.extend(
        {"code": code, "name": code, "family": ""}
        for code in tier_map
        if code not in sectors_by_code and code not in feature_by_code
    )
    identity = IdentityIndex(sector_rows + extra_boards)

    states = _capital_lookup(capital)
    capital_mode, capital_size = _capital_mode(states)

    for spec in holding_specs:
        if not spec.board_codes:
            stocks = _get(supply, "stocks") or {}
            stock = stocks.get(spec.symbol) if isinstance(stocks, Mapping) else None
            spec.board_codes = _board_codes_of(stock)
        if not spec.board_codes and spec.sector_name:
            match = identity.match(spec.sector_name)
            if match:
                spec.board_codes = [match.code]

    candidate_codes = sorted(set(sectors_by_code) | set(feature_by_code) | set(tier_map))
    pool_rows: list[_ApertureRow] = []
    excluded: dict[str, str] = {}
    woken: list[str] = []
    soft_codes: list[str] = []
    capital_missing: list[str] = []
    reasons_by_code: dict[str, list[str]] = {}
    tier_by_code: dict[str, str] = {}
    active_total = 0
    active_covered = 0

    for code in candidate_codes:
        if tier_map and code not in tier_map:
            # 314 词表是唯一左表：style/industry_x/历史残留不进入新买池。
            excluded[code] = "not_in_314_vocab"
            continue
        sector = sectors_by_code.get(code)
        feature = feature_by_code.get(code)
        name = _sector_name(sector) or (feature.name if feature else "") or code
        tier = _tier_of(code, sector, tier_map)
        if tier not in {"active_core", "dormant", "veto_shell"}:
            tier = "active_core"
        tier_by_code[code] = tier

        if tier == "veto_shell":
            excluded[code] = "veto_shell"
            continue

        negative = _negative_reasons(news, code, identity, policy)
        if negative:
            excluded[code] = "negative_catalyst:" + "; ".join(negative)
            continue

        state = states.get(code)
        phase = _capital_phase(state)
        reasons: list[str] = []

        if tier == "active_core":
            active_total += 1
            if state is not None:
                active_covered += 1
            if capital_mode in {"engine_off", "silent_all"}:
                reasons.append(
                    "capital_engine_off" if capital_mode == "engine_off" else "capital_silent_all"
                )
                if state is None and code not in capital_missing:
                    capital_missing.append(code)
            elif state is None:
                reasons.append("capital_missing")
                if code not in capital_missing:
                    capital_missing.append(code)
            elif phase in CAPITAL_ACTIVE_PHASES:
                reasons.append(f"capital_{phase}")
            elif phase == "climax":
                if code not in soft_codes:
                    soft_codes.append(code)
                reasons.append("capital_climax")
            elif phase in CAPITAL_OFF_PHASES:
                excluded[code] = f"capital_{phase}"
                continue
            else:
                reasons.append("capital_missing")
                if code not in capital_missing:
                    capital_missing.append(code)
        else:  # dormant：confirming / 正向催化 / 发酵簇 才解冻
            woke = False
            wake_reasons: list[str] = []
            if phase == "confirming":
                woke = True
                wake_reasons = ["capital_confirming"]
            else:
                woke, wake_reasons = _positive_wake(news, code, identity, policy)
                if not woke:
                    cluster = _fermenting_wake(news, code, identity)
                    if cluster:
                        woke = True
                        wake_reasons = [cluster]
            if not woke:
                excluded[code] = "dormant_no_wake"
                continue
            woken.append(code)
            reasons.append("dormant_woken:" + "; ".join(wake_reasons))

        if _sector_soft(sector, policy):
            if code not in soft_codes:
                soft_codes.append(code)
            reasons.append("soft_downgrade")

        detail = feature.detail if feature is not None else _AttrView(sector or {"code": code, "name": name})
        pool_rows.append(_ApertureRow(code, name, detail))
        reasons_by_code[code] = reasons

    pool_codes = {row.code for row in pool_rows}
    ledger_pull: Optional[dict] = None
    if pull_ledger and pool_codes:
        try:
            from src.got.node4.pull import pull_for_boards  # noqa: PLC0415

            ledger_pull = pull_for_boards(
                news, sorted(pool_codes), as_of_date,
            )
        except Exception as exc:  # noqa: BLE001 — 账本旁路失败静默降级为仅 Push 证据
            logger.warning("[Node6/v5] 小池台账回拉失败（fail-open）: %s", exc)
            ledger_pull = {"boards": len(pool_codes), "evidence_rows": 0, "status": "failed"}
    holding_rows: list[_ApertureRow] = []
    seen_hold_codes: set[str] = set()
    for spec in holding_specs:
        for code in spec.board_codes:
            if not code or code in pool_codes or code in seen_hold_codes:
                continue
            sector = sectors_by_code.get(code)
            name = _sector_name(sector) or spec.sector_name or code
            detail = _AttrView(sector or {"code": code, "name": name})
            holding_rows.append(_ApertureRow(code, name, detail))
            seen_hold_codes.add(code)

    holding_extra_boards = [
        {
            "code": row.code,
            "name": row.name,
            "family": str(_get(row.detail, "frame_group") or ""),
        }
        for row in holding_rows
        if row.code not in identity.by_code
    ]
    if holding_extra_boards:
        identity = IdentityIndex(sector_rows + extra_boards + holding_extra_boards)

    aperture = build_aperture(pool_rows, holding_rows)
    package = build_evidence_package(
        aperture,
        None,
        capital,
        news,
        sentiment,
        glue=None,  # glue 已退役
        mode="R",
        as_of=as_of_date,
        identity=identity,
        policy=policy,
    )

    macro = _get(supply, "macro") or {}
    ice_point = bool(_get(macro, "ice_point", False))
    floor = (
        float(policy.ice_point_evidence_floor)
        if ice_point
        else float(policy.actionable_evidence_floor)
    )
    hot_rows = _ths_hot_rows(sector_tiers, supply, market)
    hot_lookup = _hot_lookup(hot_rows)

    ordered = sorted(package, key=lambda board: (-float(board.evidence_score), board.name))
    intels: list[SectorIntel] = []
    timelines: dict[str, list[str]] = {}
    family_counts: dict[str, int] = {}
    family_trimmed = 0
    actionable_rank = 0

    for board in ordered:
        sector = sectors_by_code.get(board.code)
        state = states.get(board.code)
        tier = tier_by_code.get(board.code) or _tier_of(board.code, sector, tier_map)
        reasons = list(reasons_by_code.get(board.code, []))
        timeline = _event_timeline(news, board.code, identity)
        if timeline:
            timelines[board.code] = timeline

        selection_rank: Optional[int] = None
        if board.source == "holdings":
            classification = "watch"
        elif board.code in soft_codes:
            classification = "caution"
        elif float(board.evidence_score) + 1e-12 >= floor:
            family = (board.family or "").strip()
            capped = family not in UNKNOWN_FAMILIES
            if capped and family_counts.get(family, 0) >= max(1, int(policy.family_cap)):
                classification = "caution"
                family_trimmed += 1
                reasons.append("family_cap")
            else:
                classification = "actionable"
                actionable_rank += 1
                selection_rank = actionable_rank
                if capped:
                    family_counts[family] = family_counts.get(family, 0) + 1
        else:
            classification = "caution"
            reasons.append(f"evidence_below_floor:{floor:.2f}")

        intels.append(_build_intel(
            board=board,
            sector=sector,
            tier=tier,
            state=state,
            classification=classification,
            reasons=reasons,
            selection_rank=selection_rank,
            policy=policy,
            hot_lookup=hot_lookup,
            has_ths=bool(hot_rows),
            sentiment=sentiment,
            timeline=timeline,
        ))

    intels.sort(
        key=lambda intel: (
            0 if intel.classification == "actionable" else 1,
            -intel.composite_score,
            intel.sector_name,
        )
    )

    watch_alerts = _build_watch_alerts(
        holding_specs, supply, sectors_by_code, identity, news, capital, policy,
    )
    counts = _counts(intels, excluded)
    supply_meta = _get(supply, "meta") or {}
    meta = {
        "status": "ok",
        "policy_version": POLICY_VERSION_V5_DEFENSIVE,
        "requested_core": policy.requested_core,
        "effective_core": policy.effective_core,
        "policy_snapshot": policy.snapshot(),
        "as_of": as_of_date.isoformat(),
        "aperture_size": len(aperture.entries),
        "features_size": len(feature_by_code),
        "supply_only_size": sum(1 for row in pool_rows if row.code not in feature_by_code),
        "holdings_size": len(holding_specs),
        "holdings_board_size": len(holding_rows),
        "capital_state_mode": capital_mode,
        "capital_state_size": capital_size,
        "capital_degraded": capital_mode in {"engine_off", "silent_all"},
        "capital_coverage": (
            round(active_covered / active_total, 4) if active_total else 0.0
        ),
        "capital_missing": capital_missing,
        "ice_point": ice_point,
        "evidence_floor": round(floor, 4),
        "family_cap": int(policy.family_cap),
        "family_cap_trimmed": family_trimmed,
        "counts": counts,
        "excluded": excluded,
        "woken_dormant": woken,
        "soft_downgrade": soft_codes,
        "watch_alerts": len(watch_alerts),
        "event_timeline": timelines,
        "ledger_pull": ledger_pull,
        "flow_metrics_missing": bool(_get(supply_meta, "flow_metrics_missing", False)),
        "supply_status": _get(supply_meta, "status"),
        "position_limit": position_limit,
    }
    return V5Result(
        intels=intels,
        watch_alerts=watch_alerts,
        meta=meta,
        position_limit=position_limit,
    ), identity


# ---------------------------------------------------------------------------
# Step 5：语义核验（严格 Fail-Closed）
# ---------------------------------------------------------------------------


def _run_awaitable(value: Any) -> Any:
    """同步入口内消费 `verify_fn` 的协程（不在既有事件循环里破坏调用方）。"""
    if not inspect.isawaitable(value):
        return value
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(value)

    box: dict[str, Any] = {}

    def _runner() -> None:
        try:
            box["value"] = asyncio.run(value)
        except BaseException as exc:  # noqa: BLE001 — 原样回抛给调用方
            box["error"] = exc

    thread = threading.Thread(target=_runner, name="node6-v5-verify", daemon=True)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _verify_cards(
    intels: Iterable[SectorIntel],
    timelines: Mapping[str, list[str]],
) -> list[dict]:
    cards: list[dict] = []
    for intel in intels:
        if intel.classification != "actionable":
            continue
        card_text = " | ".join(
            part for part in (
                intel.tech_supply_card,
                intel.capital_game_card,
                intel.crowding_tag,
            ) if part
        )
        cards.append({
            "board_code": intel.sector_code,
            "board_name": intel.sector_name,
            "semantic_card": card_text,
            "tech_supply_card": intel.tech_supply_card,
            "capital_game_card": intel.capital_game_card,
            "crowding": intel.crowding_tag,
            "event_timeline": list(timelines.get(intel.sector_code) or []),
            "evidence_score": intel.evidence_score,
        })
    return cards


def _capital_summary(capital: Any, codes: Iterable[str]) -> Optional[dict]:
    summary: dict[str, Any] = {}
    evidence = _get(capital, "evidence")
    sector_flow = _get(evidence, "sector_flow")
    if isinstance(sector_flow, Mapping):
        subset = {
            key: sector_flow[key]
            for key in (
                "sector_flow_all_3d", "sector_flow_all", "market_flow",
                "score_v1", "score_v2",
            )
            if key in sector_flow
        }
        if subset:
            summary["sector_flow"] = subset
    states = _capital_lookup(capital)
    phases = {
        code: _capital_phase(states.get(code))
        for code in codes
        if code in states
    }
    if phases:
        summary["board_phases"] = phases
    migration = _get(capital, "migration_summary")
    if migration is not None:
        summary["migration_summary"] = migration
    return summary or None


def _verify_prompt(
    module: Any,
    cards: list[dict],
    events: list[Any],
    capital_summary: Optional[dict],
    migration_summary: Any,
    allowed_evidence_ids: list[str],
) -> Optional[str]:
    builder = getattr(module, "build_verify_prompt", None)
    if not callable(builder):
        return None
    try:
        prompt = _run_awaitable(builder(
            cards,
            events,
            capital_summary,
            migration_summary=migration_summary,
            allowed_evidence_ids=allowed_evidence_ids,
        ))
    except TypeError:
        # 兼容旧签名（单测/旧调用方）；语义核验仍按严格四档解析。
        prompt = _run_awaitable(builder(cards, events, capital_summary))
    return str(prompt) if prompt else None


def _parse_verify(
    module: Any,
    raw: Any,
    allowed_codes: list[str],
    allowed_evidence_ids: list[str],
) -> tuple[Optional[list[dict]], dict, str]:
    parser = getattr(module, "parse_verify_response", None)
    if not callable(parser):
        return None, {}, "parser_missing"
    try:
        parsed = _run_awaitable(parser(
            raw, allowed_codes, allowed_evidence_ids=allowed_evidence_ids,
        ))
    except TypeError:
        parsed = _run_awaitable(parser(raw, allowed_codes))
    except Exception as exc:  # noqa: BLE001 — 解析失败走 Fail-Closed
        return None, {}, f"parse_error:{exc}"

    if isinstance(parsed, tuple) and len(parsed) == 2:
        verdicts, counters = parsed
    else:
        verdicts, counters = parsed, {}
    verdicts = list(verdicts or [])
    counters = counters or {}
    if counters.get("error"):
        return None, counters, f"parse_error:{counters['error']}"
    return verdicts, counters, ""


def _strict_classification(label: Optional[str]) -> str:
    """四档 → 分类：仅 resonance 可 actionable；insufficient → watch；其余 caution。"""
    if label == VERIFY_RESONANCE:
        return "actionable"
    if label == VERIFY_INSUFFICIENT:
        return "watch"
    return "caution"


def _recount(result: V5Result) -> None:
    counts = result.meta.get("counts")
    if not isinstance(counts, dict):
        counts = {}
        result.meta["counts"] = counts
    counts["actionable"] = sum(
        1 for intel in result.intels if intel.classification == "actionable"
    )
    counts["caution"] = sum(
        1 for intel in result.intels if intel.classification == "caution"
    )
    counts["watch"] = sum(
        1 for intel in result.intels if intel.classification == "watch"
    )


def _fail_closed(
    result: V5Result,
    actionable: list[SectorIntel],
    reason: str,
    *,
    counters: Optional[dict] = None,
) -> None:
    """LLM 缺失/异常/空返回/解析失败：全部 actionable 降级 caution。"""
    for intel in actionable:
        intel.classification = "caution"
        intel.selection_rank = None
        intel.reasoning += f" | semantic_verify=failed:{reason}"
    verify_meta: dict[str, Any] = {
        "status": "failed",
        "llm_status": "failed",
        "reason": reason,
        "demoted": len(actionable),
        "actionable": 0,
    }
    if counters:
        verify_meta["counters"] = counters
    result.meta["verify"] = verify_meta
    _recount(result)


def _apply_verify(
    result: V5Result,
    *,
    identity: Optional[IdentityIndex],
    news: Any,
    capital: Any,
    verify_fn: Optional[Callable[[str], Any]],
    enforce_verify: bool,
) -> None:
    actionable = [
        intel for intel in result.intels
        if intel.classification == "actionable"
    ]
    if verify_fn is None:
        if enforce_verify:
            _fail_closed(result, actionable, "verify_fn_missing")
        else:
            result.meta["verify"] = {
                "status": "skipped_no_verify_fn",
                "llm_status": "skipped",
            }
        return
    if not actionable:
        result.meta["verify"] = {
            "status": "skipped_no_actionable",
            "llm_status": "skipped",
        }
        return

    try:
        from src.got.node6 import semantic_verify as module  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001 — 模块缺失按核验失败处理
        _fail_closed(result, actionable, f"module_missing:{exc}")
        return

    cards = _verify_cards(actionable, result.meta.get("event_timeline") or {})
    allowed_codes = [card["board_code"] for card in cards]
    allowed_evidence_ids: list[str] = []
    events: list[dict] = []
    for card in cards:
        code = card["board_code"]
        for evidence_id in _evidence_ids(news, code, identity):
            if evidence_id not in allowed_evidence_ids:
                allowed_evidence_ids.append(evidence_id)
        for line in _event_timeline(news, code, identity):
            events.append({"board_code": code, "fact": line})

    capital_summary = _capital_summary(capital, allowed_codes)
    migration_summary = _get(capital, "migration_summary")

    try:
        prompt = _verify_prompt(
            module, cards, events, capital_summary,
            migration_summary, allowed_evidence_ids,
        )
    except Exception as exc:  # noqa: BLE001 — 提示词构造失败不得放行
        _fail_closed(result, actionable, f"prompt_builder_failed:{exc}")
        return
    if prompt is None:
        _fail_closed(result, actionable, "prompt_builder_missing")
        return

    try:
        raw = _run_awaitable(verify_fn(prompt))
    except Exception as exc:  # noqa: BLE001 — 核验异常强制 0 新开仓
        _fail_closed(result, actionable, f"verify_call_failed:{exc}")
        return
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if raw is None or not str(raw).strip():
        _fail_closed(result, actionable, "empty_response")
        return

    try:
        verdicts, counters, error = _parse_verify(
            module, raw, allowed_codes, allowed_evidence_ids,
        )
    except Exception as exc:  # noqa: BLE001
        _fail_closed(result, actionable, f"parse_failed:{exc}")
        return
    if error or verdicts is None:
        _fail_closed(result, actionable, error or "parse_failed", counters=counters)
        return
    if not verdicts:
        _fail_closed(result, actionable, "no_verdicts", counters=counters)
        return

    label_by_code: dict[str, str] = {}
    for verdict in verdicts:
        if not isinstance(verdict, Mapping):
            continue
        code = str(verdict.get("board_code") or "").strip()
        label = str(verdict.get("label") or "").strip()
        if code and label and code not in label_by_code:
            label_by_code[code] = label

    if not label_by_code:
        _fail_closed(result, actionable, "no_valid_verdicts", counters=counters)
        return

    applied: dict[str, str] = {}
    summary: Optional[dict] = None
    applier_error = ""
    applier = getattr(module, "apply_verify_labels", None)
    if callable(applier):
        try:
            applied, summary = applier(
                allowed_codes, verdicts, allowed_evidence_ids=allowed_evidence_ids,
            )
        except TypeError:
            try:
                applied, summary = applier(allowed_codes, verdicts)
            except Exception as exc:  # noqa: BLE001 — 严格映射仍由本地执行
                applied, summary = {}, None
                applier_error = f"{type(exc).__name__}: {exc}"
        except Exception as exc:  # noqa: BLE001 — 兼容旧版模块
            applied, summary = {}, None
            applier_error = f"{type(exc).__name__}: {exc}"

    demoted: list[dict] = []
    for intel in actionable:
        code = intel.sector_code
        label = label_by_code.get(code)
        target = _strict_classification(label)
        if target == "actionable" and applied.get(code, "actionable") != "actionable":
            target = "caution"
        intel.verify_label = label
        if target == "actionable":
            continue
        intel.classification = target
        intel.selection_rank = None
        intel.reasoning += f" | semantic_verify={label or 'missing'}"
        demoted.append({
            "code": code,
            "name": intel.sector_name,
            "label": label,
            "to": target,
        })

    verify_meta: dict[str, Any] = {
        "status": "ok",
        "llm_status": "ok",
        "mapping_source": "module" if summary is not None else "local_strict",
        "labels": label_by_code,
        "demoted": demoted,
        "actionable": sum(
            1 for intel in result.intels if intel.classification == "actionable"
        ),
        "allowed_evidence_ids": allowed_evidence_ids,
    }
    if applier_error:
        verify_meta["applier_error"] = applier_error
    if counters:
        verify_meta["counters"] = counters
    if summary is not None:
        verify_meta["summary"] = summary
    result.meta["verify"] = verify_meta
    _recount(result)


def build_v5_defensive(
    *,
    supply: Any,
    features: Optional[Iterable[Any]],
    holdings: Optional[Iterable[Any]] = None,
    news: Any = None,
    capital: Any = None,
    sentiment: Any = None,
    market: Any = None,
    regime: Any = None,
    sector_tiers: Any = None,
    as_of: Any,
    policy: Optional[Node6V5Policy] = None,
    verify_fn: Optional[Callable[[str], Any]] = None,
    enforce_verify: bool = True,
    pull_ledger: bool = False,
) -> V5Result:
    """构建 v5-defensive 结果（纯函数式，不写归档）。

    `verify_fn` 为可选同步/异步回调：接收语义核验 prompt，返回原始文本。
    `enforce_verify=True`（默认）时任何核验失败/缺失都强制 `actionable=0`；
    离线回放显式传 `False` 才保留证据分类。
    """
    result, identity = _build_core(
        supply=supply,
        features=features,
        holdings=holdings,
        news=news,
        capital=capital,
        sentiment=sentiment,
        market=market,
        regime=regime,
        sector_tiers=sector_tiers,
        as_of=as_of,
        policy=policy,
        pull_ledger=pull_ledger,
    )
    if result.meta.get("status") == "missing_supply":
        result.meta["verify"] = {
            "status": "skipped_no_actionable",
            "llm_status": "skipped",
        }
        return result
    _apply_verify(
        result,
        identity=identity,
        news=news,
        capital=capital,
        verify_fn=verify_fn,
        enforce_verify=enforce_verify,
    )
    return result


# ---------------------------------------------------------------------------
# 归档
# ---------------------------------------------------------------------------


def _json_safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Path):
        return str(value)
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return _json_safe(dump())
    return value


def build_artifact_payload(result: V5Result, *, as_of: Any = None) -> dict:
    """把 `V5Result` 压成归档 payload（含 actionable / intels 摘要）。"""
    actionable = [
        {
            "code": intel.sector_code,
            "name": intel.sector_name,
            "composite_score": intel.composite_score,
            "confidence": intel.confidence,
            "reasoning": intel.reasoning,
            "tech_supply_card": intel.tech_supply_card,
            "capital_game_card": intel.capital_game_card,
            "crowding_tag": intel.crowding_tag,
            "verify_label": intel.verify_label,
        }
        for intel in result.intels
        if intel.classification == "actionable"
    ]
    intel_summary = [
        {
            "sector_name": intel.sector_name,
            "sector_code": intel.sector_code,
            "classification": intel.classification,
            "composite_score": intel.composite_score,
            "confidence": intel.confidence,
            "reasoning": intel.reasoning,
            "policy_version": intel.policy_version,
            "verify_label": intel.verify_label,
        }
        for intel in result.intels
    ]
    return _json_safe({
        "as_of": as_of or result.meta.get("as_of"),
        "meta": result.meta,
        "watch_alerts": result.watch_alerts,
        "actionable": actionable,
        "intels": intel_summary,
        "position_limit": result.position_limit,
    })


def write_defensive_artifact(
    run_date: Any,
    payload: Any,
    base_dir: Optional[Any] = None,
) -> Path:
    """原子写 `data/got_daily/YYYYMMDD/node6_v5_defensive.json`。"""
    day = _coerce_date(run_date)
    if isinstance(payload, V5Result):
        payload = build_artifact_payload(payload, as_of=day)
    if base_dir is None:
        root = Path("data") / "got_daily"
    else:
        root = Path(base_dir)
    target_dir = root / day.strftime("%Y%m%d")
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / DEFENSIVE_ARTIFACT_NAME
    safe_payload = _json_safe(payload)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".node6_v5_defensive.", suffix=".tmp", dir=str(target_dir),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(safe_payload, handle, ensure_ascii=False, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


def render_defensive_summary(payload: Any) -> list[str]:
    """终端/归档用中文摘要（短行，不渲染全量 intel）。"""
    if isinstance(payload, V5Result):
        payload = build_artifact_payload(payload)
    payload = payload or {}
    meta = payload.get("meta") or {}
    alerts = payload.get("watch_alerts") or []
    actionable = payload.get("actionable") or []
    counts = meta.get("counts") or {}
    verify = meta.get("verify") or {}
    lines = [
        f"🧠 Node 6 v5-defensive（{payload.get('as_of') or meta.get('as_of') or '-'}）",
        (
            f"- 孔径 {meta.get('aperture_size', '-')}（features {meta.get('features_size', '-')}"
            f" + 供数独有 {meta.get('supply_only_size', '-')}"
            f" + 持仓 {meta.get('holdings_size', '-')}）"
        ),
        (
            f"- 资金状态 {meta.get('capital_state_mode', '-')}"
            f"（覆盖 {meta.get('capital_coverage', '-')}）｜"
            f"actionable {counts.get('actionable', len(actionable))} | "
            f"caution {counts.get('caution', '-')} | watch {counts.get('watch', '-')} | "
            f"exclude {counts.get('exclude', '-')}"
        ),
    ]
    if meta.get("ice_point"):
        lines.append(
            f"- 冰点环境：证据门槛抬至 {meta.get('evidence_floor')}，允许 0 actionable"
        )
    if meta.get("family_cap_trimmed"):
        lines.append(f"- 家族上限裁剪 {meta.get('family_cap_trimmed')} 个")
    if meta.get("woken_dormant"):
        lines.append(f"- 休眠唤醒：{', '.join(meta.get('woken_dormant') or [])}")
    if alerts:
        level_counts: dict[str, int] = {}
        for alert in alerts:
            level = str(alert.get("level") or "hold")
            level_counts[level] = level_counts.get(level, 0) + 1
        lines.append(
            "- 持仓预警："
            + " / ".join(
                f"{key} {level_counts.get(key, 0)}" for key in ("alert", "reduce", "hold")
            )
        )
        for alert in alerts:
            if alert.get("level") in ("alert", "reduce"):
                lines.append(
                    f"  · {alert.get('name')}({alert.get('code')}) "
                    f"{alert.get('level')}：{'；'.join(alert.get('reasons') or [])}"
                )
    if verify:
        lines.append(
            f"- 语义核验：{verify.get('status')}（llm={verify.get('llm_status', '-')}）"
        )
    return lines
