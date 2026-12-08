# -*- coding: utf-8 -*-
"""Node 6 v5-defensive：防御/唤醒与证据收口中枢（影子旁路）。

契约来源：`got_node_2_node_6_v5_defensive.md` §1/§2，红线：

1. **只增不删，生产 v2 零侵入**：本模块不被 v2 默认路径 import；调用方需显式
   `GOT_NODE6_CORE=v5_defensive` 且通常 `GOT_NODE6_SHADOW=1` 才写影子产物。
2. **孔径全量**：`features` 全量 + 持仓，无 `PRE_RANK_K=30` 截断、无 lane 过滤。
3. **硬删除仅两类**：`tier == "veto_shell"` 与 Node 4 实质 negative catalyst
   （`confidence >= 0.70`）。禁止用 `composite < 40` / `ma60` 高位 / overheat /
   crowded 做硬杀（反指风险）。
4. **去配额**：保留 `family_cap=2`，废除 `top_n=12` 凑数与 `coverage_floor=0.60`；
   冰点环境抬门槛并允许 `0 actionable`。
5. **持仓穿透休眠**：`supply.stocks` 内的每只持仓无条件产出 watch 告警，与
   新开仓推荐彻底解耦。

本模块只消费 Node 2 `defensive_supply` 的只读产物（duck-typed），不反向写
Node 2，也不改动 v2/v3 选择核心。
"""

from __future__ import annotations

import asyncio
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
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Mapping, Optional

from src.got.indicators import clip
from src.got.node6.aperture import build_aperture
from src.got.node6.evidence import BoardEvidence, build_evidence_package
from src.got.node6.identity import IdentityIndex
from src.got.node6.output import role_for_lane
from src.got.node6.policy import (
    POLICY_VERSION_V5_DEFENSIVE,
    Node6V5Policy,
    load_node6_policy,
)
from src.got.node6.select import v3_position
from src.got.schemas import SectorIntel

logger = logging.getLogger(__name__)

__all__ = [
    "V5Result",
    "build_shadow_payload",
    "build_v5_defensive",
    "render_shadow_summary",
    "write_shadow_artifact",
]

SHADOW_ARTIFACT_NAME = "shadow_node6_v5_defensive.json"
UNKNOWN_FAMILIES = frozenset({"", "其他", "无归属"})
DOWNGRADE_LABELS = frozenset({
    "logic_divergence_downgrade",
    "mystic_reject",
    "逻辑背离降权",
    "玄学剔除",
})


@dataclass
class V5Result:
    """v5 影子产物（不参与 v2 决策）。"""

    intels: list[SectorIntel] = field(default_factory=list)
    watch_alerts: list[dict] = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    position_limit: float = 0.0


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
        """把 code/name 之外的特征读取代理给底层 detail。

        `build_aperture` 会把本对象直接塞进 `ApertureEntry.detail`；若不代理，
        `lane_hint/frame_group/strength_score/lifecycle` 等在 v5 里全部丢失。
        """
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


def _default_policy() -> Node6V5Policy:
    try:
        base = load_node6_policy()
    except Exception:  # noqa: BLE001 — v3 pending veto 等环境问题不得阻断 v5 影子
        return Node6V5Policy(requested_core="v2", effective_core="v2")
    return Node6V5Policy(
        requested_core=base.requested_core,
        effective_core=base.effective_core,
    )


def _normalize_rows(items: Optional[Iterable[Any]]) -> list[_ApertureRow]:
    """dict / 持仓对象 → 统一孔径行；缺失 code 的行丢弃，name 缺省用 code。"""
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
        name = str(
            _get(item, "name")
            or _get(item, "stock_name")
            or ""
        ).strip() or code
        rows.append(_ApertureRow(code, name, _AttrView(item)))
    return rows


def _sector_rows(supply: Any) -> list[Any]:
    """供数 sectors → 带 code 的行（dict 原样补 code，对象保留原引用）。"""
    raw = _get(supply, "sectors") or {}
    if not isinstance(raw, Mapping):
        return []
    rows: list[Any] = []
    for key, value in raw.items():
        if isinstance(value, Mapping):
            row = dict(value)
            row.setdefault("code", str(key))
        else:
            row = value
            if not _get(row, "code"):
                # 对象缺 code 时无法参与身份匹配，跳过并留待调用方诊断。
                continue
        rows.append(row)
    return rows


def _find_sector(
    code: str,
    name: str,
    sectors_by_code: Mapping[str, dict],
    identity: Optional[IdentityIndex],
) -> Optional[dict]:
    if code in sectors_by_code:
        return sectors_by_code[code]
    if identity is not None:
        match = identity.match(name)
        if match and match.code in sectors_by_code:
            return sectors_by_code[match.code]
        match = identity.match(code)
        if match and match.code in sectors_by_code:
            return sectors_by_code[match.code]
    return None


def _canonicalize_rows(
    rows: Iterable[_ApertureRow],
    sectors_by_code: Mapping[str, dict],
    identity: Optional[IdentityIndex],
) -> list[_ApertureRow]:
    """把 feature/持仓 code 归一到供数板块 code（同名不同码时）。"""
    out: list[_ApertureRow] = []
    for row in rows:
        sector = _find_sector(row.code, row.name, sectors_by_code, identity)
        code = str(_get(sector, "code") or row.code) if sector else row.code
        out.append(_ApertureRow(code, row.name, row.detail))
    return out


def _calendar_events(news: Any) -> list[Any]:
    calendar = _get(news, "catalyst_calendar")
    events = _get(calendar, "events")
    return list(events or ())


def _ai_rows_for(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
) -> list[dict]:
    evidence = _get(news, "board_news_evidence")
    if not isinstance(evidence, Mapping):
        return []
    rows: list[dict] = []
    for key, value in evidence.items():
        matched = str(key) == sector_code
        if not matched and identity is not None:
            match = identity.match(str(key))
            matched = bool(match and match.code == sector_code)
        if not matched:
            continue
        for row in value or ():
            if isinstance(row, dict):
                rows.append(row)
    return rows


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
    """Node 4 实质利空：日历事件或 AI 归属证据行，`confidence >= 0.70`。"""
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
    # v2.0 负面告警（sector_wide / leader_spillover 才跨板块生效；
    # holding_direct 只打个股、suppressed_to_ledger 已降级，均不进板块理由）
    alerts = getattr(news, "negative_alerts", None) or []
    for alert in alerts:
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
    # v2.0 板块事件（bucket events）：置信度→impact 映射（≥0.8→3 / ≥0.7→2 / 其余 1）
    board_events = getattr(news, "board_events", None) or {}
    if isinstance(board_events, Mapping):
        for key, rows in board_events.items():
            matched = str(key) == sector_code
            if not matched and identity is not None:
                match = identity.match(str(key))
                matched = bool(match and match.code == sector_code)
            if not matched:
                continue
            for row in rows or ():
                if not isinstance(row, Mapping):
                    continue
                if str(row.get("direction") or "").lower() != "positive":
                    continue
                confidence = _num(row.get("confidence")) or 0.0
                if confidence < min_conf:
                    continue
                impact = 3 if confidence >= 0.8 else 2 if confidence >= 0.7 else 1
                if impact < min_impact:
                    continue
                details.append(
                    str(row.get("title") or row.get("summary") or "positive_event")
                )
    return bool(details), details


def _sector_risk(sector: Optional[dict]) -> Optional[float]:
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


def _sector_soft(sector: Optional[dict], policy: Node6V5Policy) -> bool:
    """软降权（caution，不硬删）：派发超线 / 拥挤背离 / 供数显式标。"""
    if not sector:
        return False
    if bool(_get(sector, "soft_downgrade", False)):
        return True
    if bool(_get(sector, "crowded_divergence", False)):
        return True
    risk = _sector_risk(sector)
    return risk is not None and risk >= float(policy.distribution_risk_limit)


def _semantic_card(sector: Optional[dict], policy: Node6V5Policy) -> str:
    """1 行盘面语义卡；供数已给则逐字透传，否则按契约字段重建。"""
    if sector:
        existing = _get(sector, "semantic_card")
        if existing:
            return str(existing)
    tier = str(_get(sector, "tier") or "NA") if sector else "NA"
    position = _get(sector, "ma60_position") if sector else None
    position_text = "NA" if position is None else str(position)
    healthy = _get(sector, "healthy_tradeable_count") if sector else None
    members = _get(sector, "n_members") if sector else None
    risk = _sector_risk(sector)
    risk_text = f"{risk:.0%}" if risk is not None else "NA"
    if risk is None:
        safety = "NA"
    else:
        safety = "警戒" if risk >= float(policy.distribution_risk_limit) else "安全"
    streak = _get(sector, "streak_days") if sector else None
    streak_text = "NA" if streak is None else str(streak)
    zscore = _num(_get(sector, "zscore_20d")) if sector else None
    z_text = f"{zscore:+.1f}" if zscore is not None else "NA"
    return (
        f"状态:{tier} | 位置:MA60{position_text} | "
        f"健康股:{'NA' if healthy is None else healthy}/{'NA' if members is None else members} | "
        f"派发占比:{risk_text}({safety}) | 资金:{streak_text}日连流(Z={z_text})"
    )


def _position_limit(market: Any, regime: Any, policy: Node6V5Policy) -> float:
    if isinstance(market, Mapping):
        market = SimpleNamespace(**market)
    if isinstance(regime, Mapping):
        regime = SimpleNamespace(**regime)
    return v3_position(
        market,
        regime,
        cap=float(policy.position_cap),
        transition_penalty=float(policy.transition_penalty),
        transition_min_count=int(policy.transition_penalty_min_count),
        missing_fallback=float(policy.position_missing_fallback),
    )


def _build_intel(
    board: BoardEvidence,
    sector: Optional[dict],
    classification: str,
    reasons: list[str],
    selection_rank: Optional[int],
    policy: Node6V5Policy,
) -> SectorIntel:
    detail = board.detail
    terms = board.terms or {}
    term_count = max(1, len(terms))
    missing = sum(1 for term in board.missing_terms if term in terms)
    coverage = clip(1.0 - missing / term_count, 0.0, 1.0)
    confidence = clip(0.5 + 0.5 * coverage, 0.0, 1.0)
    card = _semantic_card(sector, policy)
    reason_text = f"{board.name}: {classification}"
    if reasons:
        reason_text += " | " + "; ".join(reasons)
    reason_text += f" | semantic_card: {card}"

    lifecycle = _get(detail, "lifecycle")
    indicators = _get(detail, "indicators") or {}
    ma60_bias = _num(_get(indicators, "ma60_bias"))
    tech_score = _num(_get(detail, "strength_score")) or 0.0
    sector_code = str(_get(sector, "code") or board.code) if sector else board.code
    sector_type = str(_get(sector, "type") or "concept") if sector else "concept"
    overheat = _num(_get(detail, "overheat_severity"))
    if overheat is not None:
        overheat = clip(overheat, 0.0, 1.0)
    return SectorIntel(
        sector_name=board.name,
        sector_code=sector_code,
        sector_type=sector_type,
        phase=_get(lifecycle, "continuous_phase"),
        sector_role=role_for_lane(_get(detail, "lane_hint"), board.source),
        lane_hint=_get(detail, "lane_hint"),
        tech_score=clip(tech_score, 0.0, 100.0),
        tech_detail=f"source={board.source}, v5_full_aperture",
        capital_check="neutral",
        news_check="negative" if any(r.startswith("negative_catalyst") for r in reasons) else "neutral",
        sentiment_check="missing",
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
    )


def _build_watch_alerts(
    holding_rows: list[_ApertureRow],
    supply: Any,
    sectors_by_code: Mapping[str, dict],
    identity: Optional[IdentityIndex],
    news: Any,
    policy: Node6V5Policy,
) -> list[dict]:
    """持仓/自选防雷旁路：每只持仓一条告警，穿透 dormant 规则。"""
    stocks = _get(supply, "stocks") or {}
    if not isinstance(stocks, Mapping):
        stocks = {}
    else:
        stocks = {str(key): value for key, value in stocks.items()}
    alerts: list[dict] = []
    for row in holding_rows:
        stock = stocks.get(row.code)
        if stock is None:
            alerts.append({
                "code": row.code,
                "name": row.name,
                "level": "hold",
                "stock_veto_alert": False,
                "sector_dist_alert": False,
                "reasons": ["supply_missing"],
                "sector_name": None,
            })
            continue

        raw_codes = _get(stock, "board_codes") or ()
        board_codes = [raw_codes] if isinstance(raw_codes, str) else list(raw_codes)
        sector = None
        for board_code in board_codes:
            sector = sectors_by_code.get(str(board_code))
            if sector is not None:
                break
        if sector is None:
            sector = _find_sector(row.code, row.name, sectors_by_code, identity)
        sector_code = str(_get(sector, "code") or (board_codes[0] if board_codes else ""))
        sector_name = _get(sector, "name")
        if sector_name is None:
            raw_boards = _get(stock, "boards") or ()
            boards = [raw_boards] if isinstance(raw_boards, str) else list(raw_boards)
            sector_name = boards[0] if boards else None

        tier = str(_get(sector, "tier") or "").lower() if sector else ""
        negative = _negative_reasons(news, sector_code, identity, policy)
        stock_veto = bool(_get(stock, "veto_red", False))
        risk = _sector_risk(sector)
        soft = _sector_soft(sector, policy)
        sector_dist = bool(
            soft
            or (risk is not None and risk >= float(policy.distribution_risk_limit))
            or bool(_get(sector, "crowded_divergence", False))
        )
        sector_negative = bool(negative) or tier == "veto_shell"

        reasons: list[str] = []
        if stock_veto:
            reasons.append("stock_veto_red")
            veto_score = _num(_get(stock, "veto_score"))
            if veto_score is not None:
                reasons.append(f"veto_score={veto_score:.2f}")
        if tier == "veto_shell":
            reasons.append("sector_veto_shell")
        if negative:
            reasons.append("sector_negative_catalyst")
            reasons.extend(negative)
        if soft:
            reasons.append("sector_soft_downgrade")
        if risk is not None and risk >= float(policy.distribution_risk_limit):
            reasons.append("distribution_risk")
            reasons.append(f"distribution_risk={risk:.0%}")
        if bool(_get(sector, "crowded_divergence", False)):
            reasons.append("crowded_divergence")
        if not reasons:
            reasons.append("no_alert")

        if stock_veto or sector_negative:
            level = "alert"
        elif sector_dist:
            level = "reduce"
        else:
            level = "hold"
        alerts.append({
            "code": row.code,
            "name": row.name,
            "level": level,
            "stock_veto_alert": stock_veto,
            "sector_dist_alert": sector_dist,
            "reasons": reasons,
            "sector_name": sector_name,
        })
    return alerts


def _build_core(
    *,
    supply: Any,
    features: Optional[Iterable[Any]],
    holdings: Optional[Iterable[Any]],
    news: Any,
    capital: Any,
    sentiment: Any,
    glue: Any,
    market: Any,
    regime: Any,
    as_of: Any,
    policy: Optional[Node6V5Policy],
) -> V5Result:
    as_of_date = _coerce_date(as_of)
    if policy is None:
        policy = _default_policy()
    elif not isinstance(policy, Node6V5Policy):
        # 兼容误传 v3 policy：沿用 requested/effective，其余取 v5 冻结值，
        # 避免 v3 的 evidence_coverage_floor=0.60 污染 v5 去配额语义。
        policy = Node6V5Policy(
            requested_core=str(getattr(policy, "requested_core", "v2")),
            effective_core=str(getattr(policy, "effective_core", "v2")),
        )
    position_limit = _position_limit(market, regime, policy)
    feature_rows = _normalize_rows(features)
    holding_rows = _normalize_rows(holdings)

    if supply is None:
        return V5Result(
            intels=[],
            watch_alerts=[],
            meta={
                "status": "missing_supply",
                "policy_version": POLICY_VERSION_V5_DEFENSIVE,
                "requested_core": getattr(policy, "requested_core", None),
                "effective_core": getattr(policy, "effective_core", None),
                "policy_snapshot": policy.snapshot(),
                "as_of": as_of_date.isoformat(),
                "features_size": len(feature_rows),
                "holdings_size": len(holding_rows),
                "holdings_unchecked": len(holding_rows),
                "position_limit": position_limit,
            },
            position_limit=position_limit,
        )

    sector_rows = _sector_rows(supply)
    sectors_by_code = {
        str(_get(row, "code")): row for row in sector_rows if _get(row, "code")
    }
    supply_identity = IdentityIndex(sector_rows) if sector_rows else None

    feature_rows = _canonicalize_rows(feature_rows, sectors_by_code, supply_identity)
    holding_rows = _canonicalize_rows(holding_rows, sectors_by_code, supply_identity)

    # 全量供数：Node 2 特征未覆盖的 active_core/dormant 也必须进孔径
    # （计划 §1「全量清洗、零 K30 截断」；veto_shell 由后续硬删除处理）。
    covered_codes = {row.code for row in feature_rows}
    supply_only_rows: list[_ApertureRow] = []
    for code, sector in sorted(sectors_by_code.items()):
        if code in covered_codes:
            continue
        tier = str(_get(sector, "tier") or "").lower()
        if tier not in {"active_core", "dormant"}:
            continue
        supply_only_rows.append(
            _ApertureRow(
                code,
                str(_get(sector, "name") or code),
                _AttrView(sector),
            )
        )

    aperture = build_aperture(feature_rows + supply_only_rows, holding_rows)
    # 合并身份：供数板块优先；孔径内未进入 base identity 的 code 追加，
    # 避免 evidence 内部 `identity.by_code[entry.code]` KeyError。
    base_identity = supply_identity
    known_codes = set(base_identity.by_code) if base_identity is not None else set()
    extra_boards = [
        {
            "code": entry.code,
            "name": entry.name,
            "family": str(_get(entry.detail, "frame_group") or ""),
        }
        for entry in aperture.entries
        if entry.code not in known_codes
    ]
    identity = IdentityIndex(sector_rows + extra_boards)

    package = build_evidence_package(
        aperture,
        None,
        capital,
        news,
        sentiment,
        glue,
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

    ordered = sorted(
        package,
        key=lambda board: (-float(board.evidence_score), board.name),
    )
    intels: list[SectorIntel] = []
    excluded: dict[str, str] = {}
    woken: list[str] = []
    soft_codes: list[str] = []
    family_counts: dict[str, int] = {}
    family_trimmed = 0
    actionable_rank = 0

    for board in ordered:
        sector = sectors_by_code.get(board.code)
        if sector is None:
            sector = _find_sector(board.code, board.name, sectors_by_code, identity)
        sector_code = str(_get(sector, "code") or board.code) if sector else board.code
        tier = str(_get(sector, "tier") or "").lower() if sector else ""

        negative = _negative_reasons(news, sector_code, identity, policy)
        if tier == "veto_shell":
            excluded[board.code] = "veto_shell"
            continue
        if negative:
            excluded[board.code] = "negative_catalyst:" + "; ".join(negative)
            continue

        reasons: list[str] = []
        wake_reasons: list[str] = []
        if tier == "dormant":
            woke, wake_reasons = _positive_wake(
                news, sector_code, identity, policy,
            )
            if not woke:
                excluded[board.code] = "dormant_no_wake"
                continue
            woken.append(board.code)
            reasons.append("dormant_woken:" + "; ".join(wake_reasons))

        soft = _sector_soft(sector, policy)
        if soft:
            soft_codes.append(board.code)
            reasons.append("soft_downgrade")

        selection_rank: Optional[int] = None
        if board.source == "holdings":
            classification = "watch"
        elif soft:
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
            board, sector, classification, reasons, selection_rank, policy,
        ))

    intels.sort(
        key=lambda intel: (
            0 if intel.classification == "actionable" else 1,
            -intel.composite_score,
            intel.sector_name,
        )
    )

    watch_alerts = _build_watch_alerts(
        holding_rows, supply, sectors_by_code, identity, news, policy,
    )

    counts: dict[str, int] = {"actionable": 0, "caution": 0, "watch": 0, "exclude": 0}
    for intel in intels:
        if intel.classification in counts:
            counts[intel.classification] += 1
    counts["exclude"] = len(excluded)

    supply_meta = _get(supply, "meta") or {}
    meta = {
        "status": "ok",
        "policy_version": POLICY_VERSION_V5_DEFENSIVE,
        "requested_core": getattr(policy, "requested_core", None),
        "effective_core": getattr(policy, "effective_core", None),
        "policy_snapshot": policy.snapshot(),
        "as_of": as_of_date.isoformat(),
        "aperture_size": len(aperture.entries),
        "features_size": len(feature_rows),
        "supply_only_size": len(supply_only_rows),
        "holdings_size": len(holding_rows),
        "no_k_cutoff": True,
        "no_lane_filter": True,
        "ice_point": ice_point,
        "evidence_floor": round(floor, 4),
        "family_cap": int(policy.family_cap),
        "family_cap_trimmed": family_trimmed,
        "counts": counts,
        "excluded": excluded,
        "woken_dormant": woken,
        "soft_downgrade": soft_codes,
        "watch_alerts": len(watch_alerts),
        "flow_metrics_missing": bool(_get(supply_meta, "flow_metrics_missing", False)),
        "supply_status": _get(supply_meta, "status"),
        "position_limit": position_limit,
    }
    return V5Result(
        intels=intels,
        watch_alerts=watch_alerts,
        meta=meta,
        position_limit=position_limit,
    )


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


def _extract_semantic_card(reasoning: str) -> str:
    marker = "semantic_card: "
    text = reasoning or ""
    index = text.find(marker)
    return text[index + len(marker):] if index >= 0 else text


def _verify_cards(intels: Iterable[SectorIntel]) -> list[dict]:
    cards: list[dict] = []
    for intel in intels:
        if intel.classification != "actionable":
            continue
        cards.append({
            "board_code": intel.sector_code,
            "board_name": intel.sector_name,
            "semantic_card": _extract_semantic_card(intel.reasoning),
            "evidence_score": intel.evidence_score,
        })
    return cards


def _capital_summary(capital: Any) -> Optional[dict]:
    evidence = _get(capital, "evidence")
    sector_flow = _get(evidence, "sector_flow")
    if not isinstance(sector_flow, Mapping):
        return None
    summary = {
        key: sector_flow[key]
        for key in (
            "sector_flow_all_3d", "sector_flow_all", "market_flow",
            "score_v1", "score_v2",
        )
        if key in sector_flow
    }
    return summary or None


def _verify_prompt(
    module: Any,
    cards: list[dict],
    events: list[Any],
    capital_summary: Optional[dict],
    pool: list[dict],
) -> Optional[str]:
    builder = getattr(module, "build_verify_prompt", None)
    if callable(builder):
        try:
            prompt = _run_awaitable(builder(cards, events, capital_summary))
        except TypeError:
            prompt = _run_awaitable(
                builder(cards=cards, events=events, capital_summary=capital_summary)
            )
        if prompt:
            return str(prompt)
    for name in ("build_small_pool_prompt", "build_prompt"):
        builder = getattr(module, name, None)
        if not callable(builder):
            continue
        try:
            prompt = builder(pool)
        except TypeError:
            prompt = builder(pool=pool)
        prompt = _run_awaitable(prompt)
        if prompt:
            return str(prompt)
    return None


def _normalize_labels(raw: Any) -> dict[str, str]:
    labels: dict[str, str] = {}
    if isinstance(raw, Mapping):
        if isinstance(raw.get("verdicts"), (list, tuple)):
            return _normalize_labels(raw["verdicts"])
        for key, value in raw.items():
            if isinstance(value, Mapping):
                label = value.get("label") or value.get("verdict") or ""
            else:
                label = value
            labels[str(key)] = str(label or "").strip().lower()
        return labels
    if isinstance(raw, (list, tuple)):
        for row in raw:
            if not isinstance(row, Mapping):
                continue
            code = (
                row.get("board_code")
                or row.get("code")
                or row.get("sector_code")
                or row.get("name")
            )
            label = row.get("label") or row.get("verdict") or ""
            if code:
                labels[str(code)] = str(label or "").strip().lower()
    return labels


def _parse_labels(module: Any, raw: Any) -> dict[str, str]:
    for name in ("parse_labels", "parse_verify_labels", "parse_response"):
        parser = getattr(module, name, None)
        if callable(parser):
            try:
                return _normalize_labels(_run_awaitable(parser(raw)))
            except Exception:  # noqa: BLE001 — 解析失败走兜底
                break
    if isinstance(raw, str):
        try:
            return _normalize_labels(json.loads(raw))
        except (TypeError, ValueError):
            return {}
    return _normalize_labels(raw)


def _parse_verify(
    module: Any,
    raw: Any,
    allowed_codes: list[str],
) -> tuple[dict[str, str], dict]:
    parser = getattr(module, "parse_verify_response", None)
    if callable(parser) and isinstance(raw, (str, bytes)):
        parsed = _run_awaitable(parser(raw, allowed_codes))
        if isinstance(parsed, tuple) and len(parsed) == 2:
            verdicts, counters = parsed
        else:
            verdicts, counters = parsed, {}
        verdicts = list(verdicts or [])
        labels: dict[str, str] = {}
        for verdict in verdicts:
            if not isinstance(verdict, Mapping):
                continue
            code = verdict.get("board_code") or verdict.get("code")
            label = verdict.get("label") or verdict.get("verdict")
            if code and label:
                labels[str(code)] = str(label).strip().lower()
        return labels, {"verdicts": verdicts, "counters": counters}
    return _parse_labels(module, raw), {}


def _apply_verify(
    result: V5Result,
    verify_fn: Callable[[str], Any],
    *,
    news: Any = None,
    capital: Any = None,
) -> None:
    """小池语义核验（可选）：只降级，不新增排序，不改底层合规成分股。"""
    actionable = [
        intel for intel in result.intels
        if intel.classification == "actionable"
    ]
    if not actionable:
        result.meta["verify"] = {"status": "skipped_no_actionable"}
        return
    try:
        from src.got.node6 import semantic_verify as module  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001 — 模块缺失不阻断影子产物
        result.meta["verify"] = {
            "status": "module_missing",
            "error": str(exc),
            "policy_version": POLICY_VERSION_V5_DEFENSIVE,
        }
        return

    cards = _verify_cards(actionable)
    pool = [
        {
            "code": card["board_code"],
            "name": card["board_name"],
            "composite_score": card["evidence_score"],
            "reasoning": card["semantic_card"],
        }
        for card in cards
    ]
    events = _calendar_events(news)
    capital_summary = _capital_summary(capital)
    try:
        prompt = _verify_prompt(module, cards, events, capital_summary, pool)
    except Exception as exc:  # noqa: BLE001 — 提示词构造失败不得阻断影子产物
        result.meta["verify"] = {"status": "prompt_builder_failed", "error": str(exc)}
        return
    if prompt is None:
        result.meta["verify"] = {"status": "prompt_builder_missing"}
        return
    try:
        raw = _run_awaitable(verify_fn(prompt))
    except Exception as exc:  # noqa: BLE001 — 核验失败保留原结果
        result.meta["verify"] = {"status": "failed", "error": str(exc)}
        return

    allowed_codes = [card["board_code"] for card in cards]
    try:
        labels, details = _parse_verify(module, raw, allowed_codes)
    except Exception as exc:  # noqa: BLE001 — 解析失败保留原结果
        result.meta["verify"] = {"status": "parse_failed", "error": str(exc)}
        return
    verdicts = details.get("verdicts") or [
        {"board_code": code, "label": label}
        for code, label in labels.items()
    ]
    mapping: Optional[dict[str, str]] = None
    summary: Optional[dict] = None
    applier = getattr(module, "apply_verify_labels", None)
    if callable(applier):
        try:
            mapping, summary = applier(allowed_codes, verdicts)
        except Exception:  # noqa: BLE001 — 兼容旧版模块，退回标签判定
            mapping = None

    downgraded: list[dict] = []
    for intel in actionable:
        label = (
            labels.get(intel.sector_code)
            or labels.get(intel.sector_name)
            or ""
        )
        if mapping is not None:
            should_downgrade = (
                mapping.get(intel.sector_code)
                or mapping.get(intel.sector_name)
            ) == "caution"
        else:
            should_downgrade = label in DOWNGRADE_LABELS
        if not should_downgrade:
            continue
        intel.classification = "caution"
        intel.reasoning += f" | semantic_verify={label or 'caution'}"
        downgraded.append({
            "code": intel.sector_code,
            "name": intel.sector_name,
            "label": label or "caution",
        })
    result.meta["verify"] = {
        "status": "ok",
        "labels": len(labels),
        "downgraded": downgraded,
        "downgrade_labels": sorted(DOWNGRADE_LABELS),
    }
    if summary is not None:
        result.meta["verify"]["summary"] = summary
    counters = details.get("counters")
    if counters:
        result.meta["verify"]["counters"] = counters
    counts = result.meta.setdefault("counts", {})
    if isinstance(counts, dict):
        counts["actionable"] = sum(
            1 for intel in result.intels if intel.classification == "actionable"
        )
        counts["caution"] = sum(
            1 for intel in result.intels if intel.classification == "caution"
        )


def build_v5_defensive(
    *,
    supply: Any,
    features: Optional[Iterable[Any]],
    holdings: Optional[Iterable[Any]] = None,
    news: Any = None,
    capital: Any = None,
    sentiment: Any = None,
    glue: Any = None,
    market: Any = None,
    regime: Any = None,
    as_of: Any,
    policy: Optional[Node6V5Policy] = None,
    verify_fn: Optional[Callable[[str], Any]] = None,
) -> V5Result:
    """构建 v5-defensive 影子结果（纯函数式，不写归档）。

    `verify_fn` 为可选异步回调：接收小池 prompt，返回原始文本；仅当
    `src.got.node6.semantic_verify` 可用时才调用。同步调用方无需关心事件循环。
    """
    result = _build_core(
        supply=supply,
        features=features,
        holdings=holdings,
        news=news,
        capital=capital,
        sentiment=sentiment,
        glue=glue,
        market=market,
        regime=regime,
        as_of=as_of,
        policy=policy,
    )
    if verify_fn is not None and result.meta.get("status") != "missing_supply":
        _apply_verify(result, verify_fn, news=news, capital=capital)
    return result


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


def build_shadow_payload(result: V5Result, *, as_of: Any = None) -> dict:
    """把 `V5Result` 压成归档 payload（含 actionable / intels 摘要）。"""
    actionable = [
        {
            "code": intel.sector_code,
            "name": intel.sector_name,
            "composite_score": intel.composite_score,
            "confidence": intel.confidence,
            "reasoning": intel.reasoning,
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


def write_shadow_artifact(
    run_date: Any,
    payload: dict,
    base_dir: Optional[Any] = None,
) -> Path:
    """原子写 `data/got_daily/YYYYMMDD/shadow_node6_v5_defensive.json`。"""
    day = _coerce_date(run_date)
    if isinstance(payload, V5Result):
        payload = build_shadow_payload(payload, as_of=day)
    if base_dir is None:
        root = Path("data") / "got_daily"
    else:
        root = Path(base_dir)
    target_dir = root / day.strftime("%Y%m%d")
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / SHADOW_ARTIFACT_NAME
    safe_payload = _json_safe(payload)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".shadow_node6_v5_defensive.", suffix=".tmp", dir=str(target_dir),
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


def render_shadow_summary(payload: dict) -> list[str]:
    """终端/归档用中文摘要（短行，不渲染全量 intel）。"""
    if isinstance(payload, V5Result):
        payload = build_shadow_payload(payload)
    payload = payload or {}
    meta = payload.get("meta") or {}
    alerts = payload.get("watch_alerts") or []
    actionable = payload.get("actionable") or []
    counts = meta.get("counts") or {}
    lines = [
        f"🧪 Node 6 v5-defensive 影子（{payload.get('as_of') or meta.get('as_of') or '-'}）",
        (
            f"- 孔径 {meta.get('aperture_size', '-')}（features {meta.get('features_size', '-')}"
            f" + 持仓 {meta.get('holdings_size', '-')}），无 K30/lane 截断"
        ),
        (
            f"- actionable {counts.get('actionable', len(actionable))} | "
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
            + " / ".join(f"{key} {level_counts.get(key, 0)}" for key in ("alert", "reduce", "hold"))
        )
        for alert in alerts:
            if alert.get("level") in ("alert", "reduce"):
                lines.append(
                    f"  · {alert.get('name')}({alert.get('code')}) "
                    f"{alert.get('level')}：{'；'.join(alert.get('reasons') or [])}"
                )
    verify = meta.get("verify") or {}
    if verify:
        lines.append(f"- 小池语义核验：{verify.get('status')}")
    return lines
