# -*- coding: utf-8 -*-
"""Node 6 v5-defensive：唯一 Node 6 核心（防御/唤醒 + 双卡 + Fail-Closed 核验）。

契约来源：`got_node_6_v2_0.md` §三。红线：

1. **单一核心**：不保留 v2/v3 分支、A6 glue、埋伏通道、T3 仲裁、跨节点共振。
2. **硬删除仅两类**：`tier == "veto_shell"` 与 Node 4 实质利空
   （`confidence >= policy.negative_min_confidence`，sector_wide 且 impact_scope=sector）；
   company 级 leader_spillover 仅软 caution。
   高位 / overheat / 拥挤只做软降级，禁止硬杀。
3. **双轴小池（D4 确定性准入）**：不再使用 v3 `evidence_score` 门槛与缺失 0.5
   填充。第一梯队 `confirming` ∪ 高置信正向 Push/发酵簇唤醒（任何 tier/相位）∪
   持仓；第二梯队 `active_core` `probing` 按 `up_breadth`/`amt_share_delta_3d`
   确定性截断（`step5_probing_cap`）后准入；`climax` 与软降级只降 caution，
   `fading`/`silent`（未唤醒）与无唤醒 `dormant` 出池。Node 3 引擎关闭
   （空字典）与供数缺失（全量 silent）显式区分，均降级为 caution 入池，不塌池。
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
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from src.got.catalyst_config import GOT_NODE4_COMMODITY_HARD_EXCLUDE_PCT
from src.got.indicators import clip
from src.got.node6.evidence import (
    COMMODITY_SYNC_5D_RETURN_PCT,
    MECHANISM_ENUM_DEFAULT,
    MECHANISM_ENUM_FIELDS,
    BoardEvidence,
    board_mechanism_enums,
    commodity_signal_priced_in,
    commodity_signal_title,
    commodity_signals_for,
    detail_price_chg_5d,
)
from src.got.node6.identity import IdentityIndex
from src.got.node6.output import role_for_lane
from src.got.node6.policy import (
    POLICY_VERSION_V5_DEFENSIVE,
    Node6V5Policy,
    load_node6_v5_policy,
)
from src.got.news_retrieval import normalize_title
from src.got.schemas import SectorIntel

logger = logging.getLogger(__name__)

__all__ = [
    "DEFENSIVE_ARTIFACT_NAME",
    "V5Result",
    "build_artifact_payload",
    "build_v5_defensive",
    "load_previous_board_memory",
    "render_defensive_summary",
    "write_defensive_artifact",
]

DEFENSIVE_ARTIFACT_NAME = "node6_v5_defensive.json"
WAKE_EPISODE_MAX_NO_FOLLOWUP_DAYS = 3
WAKE_FOLLOWUP_PHASES = frozenset({"probing", "confirming", "climax"})
LEAD_LAG_TAG_PRICED_IN = "price_ahead_priced_in"
LEAD_LAG_TAG_NEWS_FIRST = "news_first_early"
LEAD_LAG_TAG_CAPITAL_FIRST = "capital_first_confirm"
LEAD_LAG_TAG_UNCLEAR = "unclear"
UNKNOWN_FAMILIES = frozenset({"", "其他", "无归属"})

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
#: 单次语义核验最多提交的板块数（防止 100+ verdicts 超 max_tokens 截断）
VERIFY_BATCH_SIZE = 30


@dataclass
class V5Result:
    """v5-defensive 运行产物。"""

    intels: list[SectorIntel] = field(default_factory=list)
    watch_alerts: list[dict] = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    position_limit: float = 0.0
    board_memory: dict = field(default_factory=dict)


@dataclass
class _Holding:
    """持仓旁路的最小事实集（dict / HoldingBrief 统一解析）。"""

    symbol: str
    name: str
    sector_name: str = ""
    board_codes: list[str] = field(default_factory=list)


class _AttrView:
    """dict / 对象统一属性视图（选择层与卡片只读属性）。"""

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


#: D4 确定性准入分组 → (composite_score, confidence)。无证据分、无缺失 0.5 填充。
RULE_SCORES: dict[str, tuple[float, float]] = {
    "confirming": (85.0, 0.90),
    "wake": (80.0, 0.85),
    "probing": (70.0, 0.80),
    "watch": (60.0, 0.70),
    "climax": (55.0, 0.60),
    "soft": (55.0, 0.60),
    "caution": (50.0, 0.50),
}

ACTIONABLE_ORDER = {"confirming": 0, "wake": 1, "probing": 2}


@dataclass
class _AdmissionRow:
    """D4 选择层的一行：先定分类，再统一填确定性分数。"""

    code: str
    name: str
    detail: Any
    tier: str
    source: str
    family: str
    phase: str = ""
    group: str = "caution"
    classification: str = "caution"
    reasons: list[str] = field(default_factory=list)
    selection_rank: Optional[int] = None
    up_breadth: Optional[float] = None
    delta3: Optional[float] = None
    composite_score: float = 50.0
    confidence: float = 0.50

    @property
    def evidence_score(self) -> float:
        return round(self.composite_score / 100.0, 4)

    def apply_scores(self) -> None:
        score, confidence = RULE_SCORES.get(self.group, RULE_SCORES["caution"])
        self.composite_score = score
        self.confidence = confidence


def _admission_sort_key(row: _AdmissionRow) -> tuple[float, float, str]:
    """第二梯队排序键：up_breadth desc → amt_share_delta_3d desc → code。"""
    up = row.up_breadth if row.up_breadth is not None else float("-inf")
    delta = row.delta3 if row.delta3 is not None else float("-inf")
    return (-up, -delta, row.code)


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


def _parse_date_value(value: Any) -> Optional[date]:
    """可选日期解析（缺失/非法返回 None，不回落 today）。"""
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


def _signed_trading_day_distance(target_date: date, event_date: date) -> int:
    """as_of→event_date 带符号交易日距离（复用 catalyst_calendar 口径）。

    0=当日，正=未来，负=过去；日历模块异常时回退工作日计数（纯函数零 IO）。
    """
    try:
        from src.got.catalyst_calendar import (  # noqa: PLC0415
            _signed_trading_day_distance as _distance,
        )
        return int(_distance(target_date, event_date))
    except Exception:  # noqa: BLE001 — 工具函数缺失时回退工作日口径
        if event_date == target_date:
            return 0
        step = timedelta(days=1)
        if event_date > target_date:
            count = 0
            current = target_date + step
            while current <= event_date:
                if current.weekday() < 5:
                    count += 1
                current += step
            return count
        count = 0
        current = target_date
        while current > event_date:
            if current.weekday() < 5:
                count += 1
            current -= step
        return -count


def _tk_label(days: Any) -> str:
    """事件距离展示：T-5..T-1 / T0 / T+1..（未知返回空串）。"""
    value = _clean_int(days)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ""
    if value == 0:
        return "T0"
    if value > 0:
        return f"T-{int(value)}"
    return f"T+{int(abs(value))}"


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


def _layer3_zscore_stats(states: Mapping[str, Any]) -> tuple[int, int, float]:
    """从 Node 3 状态统计 `layer3_netflow.zscore_20d` 真实覆盖（分母=状态数）。"""
    total = len(states)
    if not total:
        return 0, 0, 0.0
    available = sum(
        1
        for state in states.values()
        if _num(_get(_get(state, "layer3_netflow") or {}, "zscore_20d")) is not None
    )
    return available, total, round(available / total, 4)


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


_COMMODITY_EVIDENCE_PREFIX = "commodity:"


def _is_commodity_evidence(row: Any) -> bool:
    """商品期货事件识别：新行带 source_channel/event_type，旧行靠 evidence_ids。"""
    source = str(_get(row, "source_channel") or "").strip().lower()
    event_type = str(_get(row, "event_type") or "").strip().lower()
    if source == "commodity_rule" or event_type in {"commodity_move", "commodity"}:
        return True
    evidence_ids = _get(row, "evidence_ids") or ()
    if isinstance(evidence_ids, str):
        evidence_ids = (evidence_ids,)
    return any(
        str(item).startswith(_COMMODITY_EVIDENCE_PREFIX) for item in evidence_ids
    )


def _commodity_hard_exclude(row: Any) -> bool:
    """商品负向硬删仅用于极端回撤；常规 3%–8% 只落证据/账本。"""
    change = _num(_get(row, "change_pct"))
    if change is None:
        return False
    return abs(change) >= float(GOT_NODE4_COMMODITY_HARD_EXCLUDE_PCT)


def _commodity_signals_for(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex] = None,
    state: Any = None,
    feature: Any = None,
    detail: Any = None,
    phase: Optional[str] = None,
) -> list[dict]:
    """读取 `news.commodity_signals` 并按板块匹配，标注 `priced_in`。

    相位取 Node3 state；板块 5 日收益取 `feature.detail.break_signals.price_chg_5d`
    （或 detail.indicators 5 日收益）。同步大涨或 climax 标 `priced_in=True`。
    """
    resolved_phase = phase
    if resolved_phase is None and state is not None:
        resolved_phase = _capital_phase(state)
    resolved_detail = detail if detail is not None else feature
    return commodity_signals_for(
        news,
        sector_code,
        identity,
        phase=resolved_phase,
        detail=resolved_detail,
    )


def _event_names(event: Any) -> list[str]:
    names = [_get(event, "sector")]
    names.extend(list(_get(event, "affected_sectors") or ()))
    return [str(name) for name in names if name]


def _event_matches_board(
    event: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
) -> bool:
    codes = [str(_get(event, "board_code") or "").strip()]
    raw_codes = _get(event, "board_codes") or ()
    if isinstance(raw_codes, str):
        raw_codes = (raw_codes,)
    codes.extend(str(code).strip() for code in raw_codes if str(code).strip())
    if sector_code in codes:
        return True
    if _names_match_board(_event_names(event), sector_code, identity):
        return True
    return any(str(name).strip() == sector_code for name in _event_names(event))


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


def _resolve_impact_scope(row: Any, alert_scope: str) -> str:
    """兼容 legacy 缺省：仅 sector_wide 缺 impact_scope 推为 sector，其余 company。"""
    raw = str(_get(row, "impact_scope") or "").strip().lower()
    if not raw:
        return "sector" if alert_scope == "sector_wide" else "company"
    if raw in {"sector", "company"}:
        return raw
    return "company"


def _negative_reasons(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
    policy: Node6V5Policy,
) -> list[str]:
    """Node 4 实质利空：日历事件 / sector_wide 且 impact_scope=sector 的 AI 行/告警。"""
    reasons: list[str] = []
    threshold = float(policy.negative_min_confidence)
    for event in _calendar_events(news):
        direction = str(_get(event, "direction", "") or "").lower()
        confidence = _num(_get(event, "confidence", 0.0)) or 0.0
        if direction != "negative" or confidence < threshold:
            continue
        if _is_commodity_evidence(event) and not _commodity_hard_exclude(event):
            continue
        if _names_match_board(_event_names(event), sector_code, identity):
            title = str(_get(event, "title", "") or "").strip()
            reasons.append(f"negative_catalyst:{title or sector_code}")
    for row in _ai_rows_for(news, sector_code, identity):
        direction = str(row.get("direction") or "").lower()
        confidence = _num(row.get("confidence")) or 0.0
        if direction != "negative" or confidence < threshold:
            continue
        if _is_commodity_evidence(row) and not _commodity_hard_exclude(row):
            continue
        # 纵深防御：硬删仅限 alert_scope=sector_wide 且解析后 impact_scope=sector；
        # holding_direct / leader_spillover 与 company 级均不进板块硬删理由。
        alert_scope = str(row.get("alert_scope") or "").strip().lower()
        impact_scope = _resolve_impact_scope(row, alert_scope)
        if alert_scope != "sector_wide" or impact_scope != "sector":
            continue
        title = str(row.get("title") or row.get("summary") or "").strip()
        reasons.append(f"negative_catalyst:{title or sector_code}")
    # 负面告警硬删：仅 sector_wide + impact_scope=sector；holding_direct、
    # leader_spillover、suppressed_to_ledger 均不进板块硬删理由。
    for alert in _get(news, "negative_alerts") or []:
        if not isinstance(alert, Mapping):
            continue
        scope = str(alert.get("alert_scope") or "").strip().lower()
        if scope != "sector_wide":
            continue
        if _resolve_impact_scope(alert, scope) != "sector":
            continue
        confidence = _num(alert.get("confidence")) or 0.0
        if confidence < threshold:
            continue
        if _is_commodity_evidence(alert) and not _commodity_hard_exclude(alert):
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
    # 商品独立供数通道：负向极端（|change| >= 硬删阈值）才进板块硬删；
    # 常规回撤不硬杀（仅留供数/证据参考），与正向防二次共振对称。
    for signal in _commodity_signals_for(news, sector_code, identity):
        direction = str(signal.get("direction") or "").strip().lower()
        if direction != "negative":
            continue
        change = _num(signal.get("change_pct"))
        if change is None or abs(change) < float(GOT_NODE4_COMMODITY_HARD_EXCLUDE_PCT):
            continue
        reason = f"negative_catalyst:{commodity_signal_title(signal)}"
        if reason not in reasons:
            reasons.append(reason)
    return reasons


def _strip_negative_catalyst_prefix(reason: str) -> str:
    """剥掉条目自带的 `negative_catalyst:`，统一由上层拼唯一外层前缀。"""
    text = str(reason)
    while text.startswith("negative_catalyst:"):
        text = text[len("negative_catalyst:"):]
    return text


def _soft_negative_alerts(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
    policy: Node6V5Policy,
) -> list[str]:
    """公司级龙头外溢：leader_spillover + impact_scope=company 降级为软 caution。"""
    reasons: list[str] = []
    threshold = float(policy.negative_min_confidence)
    for alert in _get(news, "negative_alerts") or []:
        if not isinstance(alert, Mapping):
            continue
        scope = str(alert.get("alert_scope") or "").strip().lower()
        if scope != "leader_spillover":
            continue
        if _resolve_impact_scope(alert, scope) != "company":
            continue
        confidence = _num(alert.get("confidence")) or 0.0
        if confidence < threshold:
            continue
        if _is_commodity_evidence(alert) and not _commodity_hard_exclude(alert):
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
        reason = f"company_spillover_caution:{event_type}:{alert_id or sector_code}"
        if reason not in reasons:
            reasons.append(reason)
    return reasons


def _wake_dedup_keys(row: Any, display: str) -> list[str]:
    """唤醒详情稳定去重键：规范化事件 token + `normalize_title` 标题。"""
    if isinstance(row, Mapping):
        mapping = row
    else:
        mapping = {
            "event_id": _get(row, "event_id"),
            "cluster_id": _get(row, "cluster_id"),
            "item_id": _get(row, "item_id"),
            "title": _get(row, "title"),
            "summary": _get(row, "summary"),
        }
    token = _canonical_event_token(mapping)
    title_text = str(
        _get(row, "title") or _get(row, "summary") or display or ""
    ).strip()
    norm = normalize_title(title_text)
    keys: list[str] = []
    if token:
        keys.append(f"token:{token}")
    if norm:
        keys.append(f"title:{norm}")
    if not keys:
        keys.append(f"text:{display}")
    return keys


def _positive_wake(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
    policy: Node6V5Policy,
    state: Any = None,
    feature: Any = None,
) -> tuple[bool, list[str]]:
    """冷门唤醒：仅高置信（≥0.70）且实质（impact ≥ wake_min_impact）正向事件。

    日历 / `board_news_evidence` / `board_events` / `commodity_signals` 四源
    异构，同一事件可能同时出现在多处：按规范化事件 token 与
    `normalize_title` 归一化标题去重，保持首次出现顺序，不改变
    `(bool, details)` 返回契约。

    商品防二次共振：板块同期 5 日收益 >= `COMMODITY_SYNC_5D_RETURN_PCT` 或
    Node3 相位为 `climax` 时，商品信号标 `priced_in`，不得叠加正向唤醒加分。
    """
    details: list[str] = []
    seen: set[str] = set()
    min_conf = float(policy.wake_min_confidence)
    min_impact = float(policy.wake_min_impact)
    phase = _capital_phase(state)
    price_5d = detail_price_chg_5d(feature)

    def _append(row: Any, display: str) -> None:
        keys = _wake_dedup_keys(row, display)
        if not any(key in seen for key in keys):
            details.append(display)
        seen.update(keys)

    def _priced_in_commodity(row: Any) -> bool:
        return _is_commodity_evidence(row) and commodity_signal_priced_in(
            row, phase=phase, price_chg_5d=price_5d,
        )

    for event in _calendar_events(news):
        direction = str(_get(event, "direction", "") or "").lower()
        confidence = _num(_get(event, "confidence", 0.0)) or 0.0
        impact = _num(_get(event, "impact_level", 1)) or 1.0
        if direction != "positive" or confidence < min_conf or impact < min_impact:
            continue
        if _priced_in_commodity(event):
            continue
        if _names_match_board(_event_names(event), sector_code, identity):
            _append(event, str(_get(event, "title", "") or "positive_event"))
    for row in _ai_rows_for(news, sector_code, identity):
        direction = str(row.get("direction") or "").lower()
        confidence = _num(row.get("confidence")) or 0.0
        impact = _num(row.get("impact", 1)) or 1.0
        if direction == "positive" and confidence >= min_conf and impact >= min_impact:
            if _priced_in_commodity(row):
                continue
            _append(
                row,
                str(row.get("title") or row.get("summary") or "positive_event"),
            )
    for row in _rows_for_board(_get(news, "board_events") or {}, sector_code, identity):
        if str(row.get("direction") or "").lower() != "positive":
            continue
        confidence = _num(row.get("confidence")) or 0.0
        if confidence < min_conf:
            continue
        impact = 3 if confidence >= 0.8 else 2 if confidence >= 0.7 else 1
        if impact < min_impact:
            continue
        if _priced_in_commodity(row):
            continue
        _append(
            row,
            str(row.get("title") or row.get("summary") or "positive_event"),
        )
    # 商品独立供数通道：仅在「商品先动、股票滞后」（未同步大涨且非 climax）时
    # 参与唤醒；priced_in 的同步信号不重复加分。
    for signal in _commodity_signals_for(
        news, sector_code, identity, state=state, feature=feature,
    ):
        direction = str(signal.get("direction") or "").strip().lower()
        if direction != "positive" or signal.get("priced_in"):
            continue
        confidence = _num(signal.get("confidence"))
        if confidence is not None and confidence < min_conf:
            continue
        impact = _num(signal.get("impact_level"))
        if impact is not None and impact < min_impact:
            continue
        title = commodity_signal_title(signal)
        row = {
            "event_id": (
                f"commodity:{signal.get('root_code') or sector_code}:"
                f"{signal.get('window_days')}:{signal.get('change_pct')}:{title}"
            ),
            "title": title,
        }
        _append(row, f"commodity:{title}")
    return bool(details), details


def _fermenting_positive_ratio(cluster: Mapping[str, Any]) -> float:
    raw = cluster.get("positive_ratio")
    if raw is not None:
        try:
            return float(raw)
        except (TypeError, ValueError):
            return 0.0
    counts = cluster.get("direction_counts")
    if isinstance(counts, Mapping):
        positive = 0.0
        total = 0.0
        for key, value in counts.items():
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if str(key).lower() == "positive":
                positive += number
            if number > 0:
                total += number
        return positive / total if total > 0 else 0.0
    # 兼容旧簇/测试簇：无比例字段时，positive 方向视为全正向。
    return 1.0


def _fermenting_wake(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
) -> Optional[str]:
    """台账发酵簇解冻：命中板块且明确正向且正向占比 > 0.5（阈值已在 Node 4 侧）。"""
    for cluster in _get(news, "fermenting_clusters") or []:
        if not isinstance(cluster, Mapping):
            continue
        direction = str(cluster.get("direction") or "").lower()
        if direction != "positive":
            continue
        if _fermenting_positive_ratio(cluster) <= 0.5:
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


def _fermenting_rows_for(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
) -> list[dict]:
    """发酵簇 → 证据行；真实样本标题必须进 `title`（prompt 只渲染 title）。"""
    rows: list[dict] = []
    for cluster in _get(news, "fermenting_clusters") or []:
        if not isinstance(cluster, Mapping):
            continue
        code = str(cluster.get("board_code") or "").strip()
        matched = code == sector_code
        if not matched and identity is not None:
            names = [str(cluster.get("board_name") or "")]
            matched = _names_match_board(
                [name for name in names if name], sector_code, identity,
            )
        if not matched:
            continue
        raw_titles = cluster.get("titles") or []
        if isinstance(raw_titles, str):
            raw_titles = [raw_titles]
        titles = [str(title).strip() for title in raw_titles if str(title).strip()]
        mentions = cluster.get("mentions")
        days = cluster.get("ferment_days")
        head = (
            f"发酵簇({mentions if mentions is not None else '?'}提及/"
            f"{days if days is not None else '?'}日)"
        )
        sample = " / ".join(titles[:3])
        title = f"{head}: {sample}" if sample else head
        rows.append({
            "event_id": f"fermenting:{sector_code}",
            "title": title,
            "summary": " | ".join(titles) if titles else title,
            "source": "fermenting_cluster",
            "date": str(cluster.get("last_seen") or "")[:10],
            "direction": str(cluster.get("direction") or "neutral"),
        })
    return rows


def _calendar_rows_for(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
    as_of: Any = None,
) -> list[dict]:
    """催化剂日历 → 证据行；日历事件是唤醒/促升的直接触发源。

    日历事件可同时命中多个 `affected_sectors`，因此证据 token 必须带
    `sector_code` 后缀；否则富索引按全局 `setdefault` 只保留首个板块，
    第二个板块引用会被 `cross_board_dropped`。

    T-k 状态机：行内补齐 `days_to_event`（as_of→event_date 带符号交易日距离，
    0=当日，正=未来）与 `event_phase`（pre_run=T-5..T-1 / landing=T0 /
    post_surprise=T+1 / far=更远 / past=更早）；`as_of` 缺省时仅消费事件
    自带的 `days_to_event`（保持旧调用兼容且零隐式 IO）。
    """
    rows: list[dict] = []
    as_of_date = _parse_date_value(as_of) if as_of is not None else None
    for event in _calendar_events(news):
        if not _event_matches_board(event, sector_code, identity):
            continue
        title = str(_get(event, "title") or "").strip()
        summary = str(_get(event, "summary") or title).strip()
        raw_event_id = str(_get(event, "event_id") or "").strip()
        token = raw_event_id or _title_token(title or summary)
        event_date = _parse_date_value(_get(event, "event_date"))
        if as_of_date is not None and event_date is not None:
            days: Any = _signed_trading_day_distance(as_of_date, event_date)
        else:
            days = _clean_int(_get(event, "days_to_event"))
        if days is not None:
            event_phase = _phase_from_days(days)
        else:
            event_phase = str(_get(event, "event_phase") or "").strip() or None
        row = {
            "title": title,
            "summary": summary,
            "source": str(_get(event, "source") or "catalyst_calendar"),
            "date": str(
                _get(event, "event_date") or _get(event, "created_at") or ""
            )[:10],
            "direction": str(_get(event, "direction") or ""),
            "days_to_event": days,
            "event_phase": event_phase,
        }
        if token:
            row["event_id"] = f"{token}:{sector_code}"
        rows.append(row)
    return rows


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


def _risk_basis(sector: Any) -> str:
    return str(_get(sector, "distribution_risk_basis") or "").strip().lower()


def _crowded_divergence(
    sector: Any, state: Any, policy: Node6V5Policy
) -> Optional[bool]:
    """拥挤背离（Node 6 唯一 owner）：份额高位 + 资金净流出。

    双输入缺一即 `None`（缺失不是信号，也不等于 False-as-signal）：
    Node 2 `turnover_share_pct60` 与 Node 3 `layer3_netflow.zscore_20d`。
    """
    share = _num(_get(sector, "turnover_share_pct60"))
    zscore = _num(_get(_get(state, "layer3_netflow") or {}, "zscore_20d"))
    if share is None or zscore is None:
        return None
    return bool(share >= float(policy.crowded_turnover_pct) and zscore < 0.0)


def _sector_soft(sector: Any, state: Any, policy: Node6V5Policy) -> bool:
    """软降权（caution，不硬删）：派发超线 / 拥挤背离 / 供数显式标。

    D2 显式 NA：`distribution_risk_basis` 为 partial/missing 或两个风险字段
    都缺失时，派发占比不构成软降级信号（缺失不等于安全，也不等于超限）。
    拥挤背离只认 `_crowded_divergence` 的实时双输入，忽略供给侧遗留字段。
    """
    if not sector:
        return False
    if bool(_get(sector, "soft_downgrade", False)):
        return True
    if _crowded_divergence(sector, state, policy) is True:
        return True
    if _risk_basis(sector) in {"partial", "missing"}:
        return False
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


def _ma60_position_text(sector: Any) -> str:
    """板块 MA60 位置文案：优先结构化 ma60_position，其次 ma60_bias_pct/bias。"""
    if not sector:
        return "NA"
    raw = _get(sector, "ma60_position")
    if raw is not None:
        text = str(raw).strip()
        if text and text.upper() != "NA":
            return text[4:].strip() if text.upper().startswith("MA60") else text
    pct = _num(_get(sector, "ma60_bias_pct"))
    if pct is not None:
        if 1.0 < pct <= 100.0:
            pct = pct / 100.0
        pct = clip(pct, 0.0, 1.0)
        band = "低位" if pct <= 0.33 else ("高位" if pct >= 0.67 else "中位")
        return f"{band}(P{round(pct * 100):d})"
    bias = _num(_get(sector, "ma60_bias"))
    if bias is not None:
        return f"{bias:+.1%}"
    return "NA"


def _ma60_position_from_card(card: Any) -> Optional[str]:
    """从技术供给卡解析 MA60 位置（用于证据索引导出）。"""
    for segment in str(card or "").split("|"):
        text = segment.strip()
        if not text.startswith("位置:MA60"):
            continue
        value = text[len("位置:MA60"):].strip()
        if value and value.upper() not in {"NA", "MA60NA"}:
            return value
    return None


def _semantic_card(
    sector: Any,
    code: str,
    name: str,
    tier: str,
    policy: Node6V5Policy,
    woken: bool = False,
    state: Any = None,
) -> str:
    """Node 2 供给侧 1 行语义卡（只保留供给/技术段，资金归口 Node 3）。

    D5 单一事实源：首段 `状态:` 强制用 314 定稿 tier 覆写（dormant 被唤醒标
    `dormant(已唤醒)`），`派发占比:` 用当前 `distribution_risk`/basis 覆写
    （缺失渲染 `NA(缺失)`）；`拥挤背离:` 由 `_crowded_divergence` 实时计算
    （`是/否/NA`）；其余供数段逐字保留；旧 `资金:` 段（归 Node 3 资金卡）不再展示。
    """
    existing = str(_get(sector, "semantic_card") or "") if sector else ""
    if existing:
        segments = [seg.strip() for seg in existing.split("|") if seg.strip()]
    else:
        position_text = _ma60_position_text(sector)
        healthy = _get(sector, "healthy_tradeable_count") if sector else None
        members = _get(sector, "n_members") if sector else None
        streak = _get(sector, "streak_days") if sector else None
        zscore = _num(_get(sector, "zscore_20d")) if sector else None
        segments = [
            f"位置:MA60{position_text}",
            f"健康股:{'NA' if healthy is None else healthy}/"
            f"{'NA' if members is None else members}",
        ]

    tier_text = tier or (str(_get(sector, "tier") or "") if sector else "") or "NA"
    status_text = f"{tier_text}(已唤醒)" if tier_text == "dormant" and woken else tier_text

    risk = _num(_get(sector, "distribution_risk")) if sector else None
    if risk is None or _risk_basis(sector) == "missing":
        risk_segment = "派发占比:NA(缺失)"
    else:
        safety = "警戒" if risk >= float(policy.distribution_risk_limit) else "安全"
        risk_segment = f"派发占比:{risk:.0%}({safety})"

    crowded = _crowded_divergence(sector, state, policy)
    crowded_segment = (
        "拥挤背离:NA" if crowded is None else ("拥挤背离:是" if crowded else "拥挤背离:否")
    )

    out = [f"状态:{status_text}"]
    risk_done = False
    for segment in segments:
        if segment.startswith(("状态:", "资金:")):
            continue
        if segment.startswith("派发占比:"):
            if not risk_done:
                out.append(risk_segment)
                risk_done = True
            continue
        if segment.startswith(("拥挤:", "拥挤背离:")):
            continue
        out.append(segment)
    if not risk_done:
        out.insert(1, risk_segment)
    out.append(crowded_segment)
    return " | ".join(out)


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
    """THS 板块热度查找。

    兼容 SectorContext（属性）与 `{板块名: 热度}` 直接映射；忽略不含热度
    数值的普通映射（如 sector_tiers 的 code→tier 映射）。
    """
    for source in sources:
        rows = _get(source, "ths_hot_sectors")
        if not rows:
            rows = _get(_get(source, "meta"), "ths_hot_sectors")
        if not rows and isinstance(source, Mapping):
            rows = source.get("ths_hot_sectors")
            if not rows and source and all(
                isinstance(value, (int, float)) and not isinstance(value, bool)
                for value in source.values()
            ):
                rows = source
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
    as_of: Any = None,
) -> list[str]:
    """唤醒触发 + 推送事件 + AI 负面 + 台账历史 → 紧凑时间线（最多 8 行）。

    跨 cal/ferment/push/ai-/ledger 按规范化事件 token 与 `normalize_title`
    去重（与 `_wake_dedup_keys` 同口径），保持既有行格式与最多 8 行上限；
    日历行展示 T-k 标识（如 `cal:positive:T-2:标题` / `T0` / `T+1`）。

    日历行若带 `days_to_event`，标题去重增加 T-k/日距离作用域：避免
    `normalize_title` 去符号后把 `T-1事件` 与 `T+1事件` 误并为同一标题，
    同时仍按原 title key 与跨源行（push/ai/ledger）去重。
    """
    lines: list[str] = []
    seen_tokens: set[str] = set()
    seen_title_scopes: dict[str, set[Optional[str]]] = {}

    def _append(
        row: Mapping[str, Any],
        raw_title: str,
        label: str,
        day_key: Optional[str] = None,
    ) -> None:
        title = _short(raw_title or "")
        if not title:
            return
        keys = _wake_dedup_keys(row, raw_title or title)
        title_keys = [key for key in keys if key.startswith("title:")]
        token_keys = [key for key in keys if not key.startswith("title:")]
        if any(key in seen_tokens for key in token_keys):
            return
        scope = day_key if title_keys else None
        for title_key in title_keys:
            scopes = seen_title_scopes.get(title_key)
            if scopes is None:
                continue
            if scope is None:
                return
            if None in scopes or scope in scopes:
                return
        seen_tokens.update(token_keys)
        for title_key in title_keys:
            seen_title_scopes.setdefault(title_key, set()).add(scope)
        lines.append(f"{label}{title}")

    for row in _calendar_rows_for(news, sector_code, identity, as_of=as_of):
        label = f"cal:{row.get('direction') or 'neutral'}:"
        tk = _tk_label(row.get("days_to_event"))
        if tk:
            label += f"{tk}:"
        _append(
            row,
            str(row.get("title") or ""),
            label,
            day_key=tk or None,
        )
    for row in _fermenting_rows_for(news, sector_code, identity):
        _append(
            row,
            str(row.get("title") or ""),
            f"ferment:{row.get('direction') or 'neutral'}:",
        )
    for row in _rows_for_board(_get(news, "board_events") or {}, sector_code, identity):
        direction = str(row.get("direction") or "neutral").lower()
        _append(
            row,
            str(row.get("title") or row.get("summary") or ""),
            f"push:{direction}:",
        )
    for row in _ai_rows_for(news, sector_code, identity):
        if str(row.get("direction") or "").lower() != "negative":
            continue
        _append(
            row,
            str(row.get("title") or row.get("summary") or ""),
            "ai-:",
        )
    for row in _rows_for_board(_get(news, "board_ledger_evidence") or {}, sector_code, identity):
        direction = str(row.get("direction") or "neutral").lower()
        _append(
            row,
            str(row.get("title") or row.get("summary") or ""),
            f"ledger:{direction}:",
        )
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


_EVENT_TOKEN_PREFIXES: tuple[str, ...] = ("evt:ev:", "evt:", "ev:")
_EVIDENCE_KIND_PRIORITY = {"news": 0, "ledger": 1, "push": 2}
#: source/date 兜底优先级：ledger 的 `ledger_pull` 是占位符，不得覆盖真实来源
_EVIDENCE_META_PRIORITY = {"news": 0, "push": 1, "ledger": 2}
_EVIDENCE_DATE_KEYS: tuple[str, ...] = (
    "published_at",
    "pub_date",
    "event_date",
    "date",
    "biz_date",
    "trade_date",
    "as_of",
)
_EVIDENCE_SOURCE_KEYS: tuple[str, ...] = (
    "source",
    "source_type",
    "source_channel",
    "origin",
)


def _canonical_event_token(row: Mapping[str, Any]) -> str:
    """跨 `news:/push:/ledger:` 前缀归一化：剥掉 `evt:ev:` / `evt:` / `ev:`。"""
    token = _row_token(row)
    for prefix in _EVENT_TOKEN_PREFIXES:
        if token.startswith(prefix):
            return token[len(prefix):]
    return token


def _row_date_text(row: Mapping[str, Any]) -> str:
    for key in _EVIDENCE_DATE_KEYS:
        value = row.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        text = str(value).strip()
        if text:
            return text[:10]
    return ""


def _row_source_text(row: Mapping[str, Any], fallback: str) -> str:
    for key in _EVIDENCE_SOURCE_KEYS:
        value = str(row.get(key) or "").strip()
        if value:
            return value
    return fallback


def _board_evidence_index(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
    state: Any = None,
    as_of: Any = None,
    *,
    woken: bool = False,
    lead_lag: Optional[str] = None,
    ma60_position: Optional[str] = None,
) -> dict[str, dict[str, str]]:
    """单板块富证据索引：`{id: {board_code, kind, title, source, date, summary, phase?, status?}}`。

    ledger/news/push 同一事件按 `evt:`/`ev:` 归一化 token 去重，保留优先级
    news > ledger > push，缺失标题/来源/日期由同事件低优先级行补齐；
    每个板块固定签发 `cap:{board_code}` 资金证据（相位/宽度/3日份额），
    `dormant(已唤醒)` 板块额外标 `status=dormant_woken`（禁止仅凭 cap 判 resonance）。
    """
    candidates: dict[str, list[tuple[int, str, dict[str, str]]]] = {}

    def _collect(kind: str, rows: Iterable[Any]) -> None:
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            token = _canonical_event_token(row)
            if not token:
                continue
            title = str(row.get("title") or "").strip()
            summary = str(row.get("summary") or row.get("description") or "").strip()
            if not title:
                title = _short(summary, 48)
            if not summary:
                summary = title
            entry = {
                "board_code": sector_code,
                "kind": kind,
                "title": title,
                "source": _row_source_text(row, ""),
                "date": _row_date_text(row),
                "summary": summary,
            }
            for field_name in MECHANISM_ENUM_FIELDS:
                value = str(row.get(field_name) or "").strip()
                if value:
                    entry[field_name] = value
            for field_name in ("days_to_event", "event_phase"):
                value = row.get(field_name)
                if value not in (None, ""):
                    entry[field_name] = value
            candidates.setdefault(token, []).append(
                (_EVIDENCE_KIND_PRIORITY[kind], f"{kind}:{token}", entry)
            )

    _collect(
        "news",
        _calendar_rows_for(news, sector_code, identity, as_of=as_of),
    )
    _collect("news", _fermenting_rows_for(news, sector_code, identity))
    _collect("news", _ai_rows_for(news, sector_code, identity))
    _collect(
        "ledger",
        _rows_for_board(_get(news, "board_ledger_evidence") or {}, sector_code, identity),
    )
    _collect(
        "push",
        _rows_for_board(_get(news, "board_events") or {}, sector_code, identity),
    )

    index: dict[str, dict[str, str]] = {}
    for entries in candidates.values():
        _, evidence_id, entry = min(entries, key=lambda item: item[0])
        for field in ("title", "source", "date", "summary"):
            if entry.get(field):
                continue
            if field in {"source", "date"}:
                # 真实来源/日期优先 news > push，ledger_pull 仅最后兜底
                ordered = sorted(
                    entries,
                    key=lambda item: _EVIDENCE_META_PRIORITY.get(
                        item[1].split(":", 1)[0], 3
                    ),
                )
            else:
                ordered = entries
            for _, _, other in ordered:
                if other.get(field):
                    entry[field] = other[field]
                    break
        kind = evidence_id.split(":", 1)[0]
        if not entry.get("title"):
            entry["title"] = f"{kind}:{evidence_id.split(':', 1)[-1]}"
        if not entry.get("source"):
            entry["source"] = kind
        if not entry.get("summary"):
            entry["summary"] = entry["title"]
        index[evidence_id] = entry

    phase = _capital_phase(state) or "silent"
    layer1 = _get(state, "layer1_flow") or {}
    width = _num(_get(layer1, "up_breadth"))
    delta3 = _num(_get(layer1, "amt_share_delta_3d"))
    width_text = f"{width:.0%}" if width is not None else "NA"
    delta_text = f"{delta3:+.2%}" if delta3 is not None else "NA"
    history_basis = str(_get(layer1, "history_basis") or "")
    history_latest = str(_get(layer1, "history_latest_date") or "")[:10]
    if history_basis == "single_point" and history_latest:
        delta_label = f"较 {history_latest}份额"
    else:
        delta_label = "3日份额"
    cap_title = (
        f"资金:{CAPITAL_PHASE_ZH.get(phase, phase)} | "
        f"宽度:{width_text} | {delta_label}:{delta_text}"
    )
    position_text = str(ma60_position or "").strip()
    if position_text.upper().startswith("MA60"):
        position_text = position_text[4:].strip()
    if position_text and position_text.upper() != "NA":
        cap_title += f" | 位置:MA60{position_text}"
    cap_entry = {
        "board_code": sector_code,
        "kind": "capital",
        "title": cap_title,
        "source": "capital",
        "date": _coerce_date(as_of).isoformat() if as_of not in (None, "") else "",
        "summary": cap_title,
        "phase": phase,
    }
    if isinstance(lead_lag, Mapping):
        tag = str(lead_lag.get("tag") or "").strip()
    else:
        tag = str(lead_lag or "").strip()
    if tag:
        cap_entry["lead_lag"] = tag
    index[f"cap:{sector_code}"] = cap_entry
    if woken:
        index[f"cap:{sector_code}"]["status"] = "dormant_woken"
    return index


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
    composite_score: float,
    confidence: float,
    evidence_score: float,
    lead_lag: Optional[Mapping[str, Any]] = None,
) -> SectorIntel:
    detail = board.detail
    confidence = clip(float(confidence), 0.0, 1.0)

    tech_card = _semantic_card(
        sector,
        board.code,
        board.name,
        tier,
        policy,
        woken=any(reason.startswith("dormant_woken") for reason in reasons),
        state=state,
    )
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
        reason_text += f" | 热榜热度: {crowding}"
    lead_lag_dict = dict(lead_lag) if isinstance(lead_lag, Mapping) else None
    lead_lag_tag = (
        str(lead_lag_dict.get("tag") or "").strip()
        if lead_lag_dict is not None
        else ""
    )
    if lead_lag_tag:
        reason_text += f" | 时序:{lead_lag_tag}"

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
        news_check=(
            "catalyzed"
            if any(
                r.startswith("woken:")
                or (
                    r.startswith("dormant_woken:")
                    and r != "dormant_woken:capital_confirming"
                )
                for r in reasons
            )
            else "neutral"
        ),
        sentiment_check=sentiment_check,
        sentiment_detail=crowding or "",
        composite_score=round(clip(float(composite_score), 0.0, 100.0), 1),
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
        evidence_score=clip(float(evidence_score), 0.0, 1.0),
        score_contributions={"rule": clip(float(evidence_score), 0.0, 1.0)},
        selection_rank=selection_rank,
        veto_reason=None,
        capital_phase=phase,
        capital_semantic_card=capital_card,
        capital_alert=_capital_alert_text(state),
        tech_supply_card=tech_card,
        capital_game_card=capital_card,
        crowding_tag=crowding,
        lead_lag=lead_lag_dict,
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


def _capital_alert_targets_board(
    alert: Mapping[str, Any],
    board_code: str,
    board_name: str,
    symbol: str,
) -> bool:
    """资金告警归属到单个持仓板块：显式 board 码/名优先，纯 symbol 告警归属全板。"""
    target_codes: list[str] = []
    alert_code = str(alert.get("board_code") or "").strip()
    if alert_code:
        target_codes.append(alert_code)
    raw_codes = alert.get("board_codes")
    if isinstance(raw_codes, str):
        raw_codes = [raw_codes]
    if isinstance(raw_codes, Iterable) and not isinstance(
        raw_codes, (str, bytes, Mapping)
    ):
        for item in raw_codes:
            text = str(item or "").strip()
            if text and text not in target_codes:
                target_codes.append(text)
    if target_codes:
        return board_code in target_codes

    alert_name = str(alert.get("board_name") or "").strip()
    if alert_name:
        for name in (board_name, board_code):
            if not name:
                continue
            if alert_name == name:
                return True
            if len(alert_name) >= 3 and (alert_name in name or name in alert_name):
                return True
        return False

    alert_symbol = str(alert.get("symbol") or "").strip()
    return bool(alert_symbol and alert_symbol == symbol)


def _build_watch_alerts(
    holding_specs: list[_Holding],
    supply: Any,
    sectors_by_code: Mapping[str, Any],
    identity: Optional[IdentityIndex],
    news: Any,
    capital: Any,
    policy: Node6V5Policy,
) -> list[dict]:
    """持仓/自选防雷旁路：每只持仓一条告警，穿透 dormant / veto_shell。

    顶层保留归档/通知兼容字段；`board_facts` 按板块逐条输出结构化事实，
    彻底取消 15 板平权 OR 与 `board_codes[0]`/`sector_names[0]` 占位。
    """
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
        raw_board_codes = list(spec.board_codes)
        if not raw_board_codes and stock is not None:
            raw_board_codes = _board_codes_of(stock)
        board_codes: list[str] = []
        for raw_code in raw_board_codes:
            code_text = str(raw_code or "").strip()
            if code_text and code_text not in board_codes:
                board_codes.append(code_text)

        reasons: list[str] = []

        def _add(reason: str) -> None:
            if reason and reason not in reasons:
                reasons.append(reason)

        alert_flag = False
        sector_dist_alert = False
        capital_flag = False
        news_flag = False
        stock_veto = bool(stock is not None and _get(stock, "veto_red", False))

        if stock is None:
            _add("supply_missing")
        elif stock_veto:
            alert_flag = True
            _add("stock_veto_red")
            veto_score = _num(_get(stock, "veto_score"))
            if veto_score is not None:
                _add(f"veto_score={veto_score:.2f}")

        board_facts: list[dict] = []
        seen_board_codes: set[str] = set()
        sector_names: list[str] = []
        for raw_code in board_codes:
            sector = sectors_by_code.get(raw_code)
            if sector is None and identity is not None and spec.sector_name:
                match = identity.match(spec.sector_name)
                if match and match.code in sectors_by_code:
                    sector = sectors_by_code[match.code]
            board_code = (
                _sector_code(sector) if sector is not None else ""
            ) or raw_code
            if board_code in seen_board_codes:
                continue
            seen_board_codes.add(board_code)

            board_name = _sector_name(sector) if sector is not None else ""
            if board_name and board_name not in sector_names:
                sector_names.append(board_name)

            state = states.get(board_code)
            if state is None and raw_code != board_code:
                state = states.get(raw_code)
            phase = _capital_phase(state)
            fading = phase == "fading"
            risk = _sector_risk(sector)
            crowded = _crowded_divergence(sector, state, policy) is True
            tier = str(_get(sector, "tier") or "").strip().lower()
            sector_veto_shell = tier == "veto_shell"
            negative = _negative_reasons(news, board_code, identity, policy)
            sector_negative = bool(negative)
            layer3 = _get(state, "layer3_netflow") or {}
            capital_distributing = (
                str(_get(layer3, "divergence_tag") or "").strip().lower()
                == "distributing"
            )

            board_reasons: list[str] = []

            def _add_board(reason: str) -> None:
                if reason and reason not in board_reasons:
                    board_reasons.append(reason)

            if sector_veto_shell:
                alert_flag = True
                _add_board("sector_veto_shell")
            if sector_negative:
                alert_flag = True
                _add_board("sector_negative_catalyst")
                for reason in negative:
                    _add_board(reason)
            if risk is not None and risk >= float(policy.distribution_risk_limit):
                sector_dist_alert = True
                _add_board("distribution_risk")
                _add_board(f"distribution_risk={risk:.0%}")
            if crowded:
                sector_dist_alert = True
                _add_board("crowded_divergence")
            if fading:
                _add_board("capital_phase_fading")
            if capital_distributing:
                _add_board("capital_distributing")

            for reason in board_reasons:
                _add(reason)

            board_facts.append({
                "board_code": board_code,
                "board_name": board_name,
                "capital_phase": phase,
                "fading": bool(fading),
                "crowded_divergence": bool(crowded),
                "distribution_risk": risk,
                "sector_negative": bool(sector_negative),
                "sector_veto_shell": bool(sector_veto_shell),
                "capital_distributing": bool(capital_distributing),
                "capital_alert": False,
                "capital_alert_high": False,
                "reasons": board_reasons,
            })

        if spec.sector_name and spec.sector_name not in sector_names:
            sector_names.append(spec.sector_name)

        for alert in capital_alerts:
            if not isinstance(alert, Mapping):
                continue
            if not _capital_alert_matches(alert, spec.symbol, board_codes, sector_names):
                continue
            capital_flag = True
            severity = str(alert.get("severity") or "").strip().lower()
            high = severity in {"high", "critical"}
            if high:
                alert_flag = True
            trigger = str(alert.get("trigger") or "capital_alert")
            reason = f"capital_alert:{trigger}:{severity or 'unknown'}"
            _add(reason)
            for fact in board_facts:
                if not _capital_alert_targets_board(
                    alert, fact["board_code"], fact["board_name"], spec.symbol,
                ):
                    continue
                fact["capital_alert"] = True
                if high:
                    fact["capital_alert_high"] = True
                if reason not in fact["reasons"]:
                    fact["reasons"].append(reason)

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

        level = "alert" if alert_flag else "hold"
        sector_name = spec.sector_name or None
        alerts.append({
            "code": spec.symbol,
            "name": spec.name,
            "level": level,
            "stock_veto_alert": bool(stock_veto),
            "sector_dist_alert": bool(sector_dist_alert),
            "capital_alert": bool(capital_flag),
            "news_alert": bool(news_flag),
            "reasons": reasons,
            "sector_name": sector_name,
            "board_facts": board_facts,
        })
    return alerts


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def _iso_date_text(value: Any) -> Optional[str]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def _clean_int(value: Any) -> Any:
    number = _num(value)
    if number is None:
        return None
    return int(number) if float(number).is_integer() else number


def _opt_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"true", "1", "yes", "y", "是"}:
        return True
    if text in {"false", "0", "no", "n", "否"}:
        return False
    return None


def _previous_board_map(previous_memory: Any) -> dict[str, dict]:
    """归一化跨日 memory：支持 board_memory 本体/完整 payload/嵌套 board_memory。"""
    if not isinstance(previous_memory, Mapping):
        return {}
    memory: Any = previous_memory
    nested = memory.get("board_memory")
    if isinstance(nested, Mapping):
        memory = nested
    boards = memory.get("boards")
    if not isinstance(boards, Mapping):
        return {}
    out: dict[str, dict] = {}
    for code, entry in boards.items():
        key = str(code or "").strip()
        if key and isinstance(entry, Mapping):
            out[key] = dict(entry)
    return out


_SEEN_EVENT_HASH_LIMIT = 100


def _board_event_content_hash(board_code: str, row: Any) -> str:
    """去日期稳定内容身份：board_code + direction + normalize_title(title/summary)。

    不包含 as_of / event_date / event_id 中任何日期，跨日同内容保持同一 hash。
    """
    code = str(board_code or "").strip()
    direction = str(_get(row, "direction") or "").strip().lower()
    title = str(_get(row, "title") or _get(row, "summary") or "").strip()
    normalized = normalize_title(title)
    payload = f"{code}|{direction}|{normalized}"
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _normalized_seen_hashes(raw: Any) -> list[str]:
    if raw is None or isinstance(raw, (str, bytes, Mapping)):
        if isinstance(raw, str):
            raw = [raw]
        else:
            return []
    if not isinstance(raw, Iterable):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _previous_seen_event_hashes(prev_board: Any) -> list[str]:
    if not isinstance(prev_board, Mapping):
        return []
    return _normalized_seen_hashes(prev_board.get("seen_event_hashes"))


def _merge_seen_event_hashes(
    prev_hashes: Iterable[str],
    board_code: str,
    rows: Iterable[Any],
) -> list[str]:
    """prev seen ∪ 当日 board_events 内容 hash：保序去重，截断保留最近上限。"""
    merged = list(prev_hashes)
    seen = set(merged)
    for row in rows:
        digest = _board_event_content_hash(board_code, row)
        if digest and digest not in seen:
            seen.add(digest)
            merged.append(digest)
    if len(merged) > _SEEN_EVENT_HASH_LIMIT:
        merged = merged[-_SEEN_EVENT_HASH_LIMIT:]
    return merged


def _fresh_high_impact_board_push(
    board_code: str,
    rows: Iterable[Any],
    prev_hashes: Iterable[str],
) -> bool:
    """当日首次高影响正向 Push：confidence >= 0.80 且 impact >= 3 且内容 hash 未见过。"""
    prev_seen = set(prev_hashes)
    for row in rows:
        direction = str(_get(row, "direction") or "").strip().lower()
        if direction != "positive":
            continue
        confidence = _num(_get(row, "confidence")) or 0.0
        if confidence < 0.80:
            continue
        impact: Optional[float] = None
        for key in ("impact", "impact_level"):
            parsed = _num(_get(row, key))
            if parsed is not None:
                impact = parsed
                break
        if impact is None:
            impact = 3.0 if confidence >= 0.80 else 2.0 if confidence >= 0.70 else 1.0
        if impact < 3.0:
            continue
        digest = _board_event_content_hash(board_code, row)
        if digest and digest not in prev_seen:
            return True
    return False


def _previous_episode(prev_board: Any) -> dict:
    if not isinstance(prev_board, Mapping):
        return {}
    episode = prev_board.get("wake_episode")
    return dict(episode) if isinstance(episode, Mapping) else {}


def _update_wake_episode(
    prev_episode: Any,
    *,
    woken: bool,
    phase: str,
    today: date,
    fresh_high_impact_push: bool = False,
) -> dict:
    """更新唤醒回合：news/confirming 开启或续期；无跟随 3 日自动到期。

    `fresh_high_impact_push=True` 表示当日首次出现的 `board_events` 高影响正向
    Push（confidence >= 0.80 且 impact >= 3），直接重置窗口不受旧窗口/phase 影响。
    """
    if fresh_high_impact_push:
        return {
            "active": True,
            "start_date": today.isoformat(),
            "no_followup_days": 1,
        }
    prev = prev_episode if isinstance(prev_episode, Mapping) else {}
    prev_active = bool(prev.get("active"))
    prev_start = _iso_date_text(prev.get("start_date"))
    prev_no_raw = _clean_int(prev.get("no_followup_days"))
    prev_no = max(0, int(prev_no_raw)) if isinstance(prev_no_raw, (int, float)) else 0
    followup = phase in WAKE_FOLLOWUP_PHASES
    trigger = bool(woken) or phase == "confirming"

    if prev_active:
        active = True
        start = prev_start or today.isoformat()
        no_followup = 0 if followup else prev_no + 1
    elif trigger:
        active = True
        start = today.isoformat()
        no_followup = 0 if followup else 1
    else:
        no_followup = 0 if followup else (prev_no if prev else 0)
        return {
            "active": False,
            "start_date": None,
            "no_followup_days": int(no_followup),
        }

    if no_followup >= WAKE_EPISODE_MAX_NO_FOLLOWUP_DAYS:
        active = False
        start = None
    return {
        "active": bool(active),
        "start_date": start,
        "no_followup_days": int(no_followup),
    }


def _wake_suppressed_by_expired(
    prev_episode: Any,
    episode: Any,
    *,
    woken: bool,
    phase: str,
) -> bool:
    """仅当上一日已有活跃回合、今日刚过期且只剩消息唤醒时抑制。"""
    if not isinstance(prev_episode, Mapping) or not bool(prev_episode.get("active")):
        return False
    if isinstance(episode, Mapping) and bool(episode.get("active")):
        return False
    if not woken:
        return False
    if phase in WAKE_FOLLOWUP_PHASES:
        return False
    return True


def _episode_payload(episode: Any) -> dict:
    ep = episode if isinstance(episode, Mapping) else {}
    no_followup = _clean_int(ep.get("no_followup_days"))
    return {
        "active": bool(ep.get("active")),
        "start_date": _iso_date_text(ep.get("start_date")),
        "no_followup_days": int(no_followup) if isinstance(no_followup, (int, float)) else 0,
    }


def _board_memory_entry(
    classification: str,
    group: str,
    phase: str,
    lead_lag_tag: Optional[str],
    episode: Any,
    seen_event_hashes: Any = None,
) -> dict:
    return {
        "classification": str(classification or ""),
        "group": str(group or ""),
        "capital_phase": str(phase or ""),
        "lead_lag_tag": str(lead_lag_tag) if lead_lag_tag else None,
        "wake_episode": _episode_payload(episode),
        "seen_event_hashes": _normalized_seen_hashes(seen_event_hashes),
    }


def _lookup_text(row: Any, *keys: str) -> str:
    for key in keys:
        value = _get(row, key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _phase_from_days(days: Any) -> Optional[str]:
    """T-k 三段状态机：T-5..T-1 pre_run / T0 landing / T+1 post_surprise。"""
    value = _clean_int(days)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if 1 <= value <= 5:
        return "pre_run"
    if value == 0:
        return "landing"
    if value == -1:
        return "post_surprise"
    if value > 5:
        return "far"
    return "past"


def _extract_phase_transition(state: Any) -> Optional[str]:
    if state is None:
        return None
    for key in ("phase_transition", "transition", "transition_type"):
        raw = _get(state, key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    path = _get(state, "phase_path")
    if isinstance(path, (list, tuple)) and len(path) >= 2:
        def _path_phase(item: Any) -> str:
            if isinstance(item, Mapping):
                return str(
                    item.get("phase") or item.get("capital_phase") or ""
                ).strip()
            if isinstance(item, str):
                return item.strip()
            return str(getattr(item, "phase", "") or "").strip()

        prev = _path_phase(path[-2])
        cur = _path_phase(path[-1])
        if prev and cur and prev != cur:
            return f"{prev}→{cur}"
    return None


def _extract_game_realization_status(state: Any) -> Optional[str]:
    raw = _get(state, "game_realization_status")
    if raw is None:
        raw = _get(state, "game_realization")
    if raw is None:
        return None
    if isinstance(raw, bool):
        return "realized" if raw else "unrealized"
    if isinstance(raw, Mapping):
        for key in (
            "status",
            "realization_status",
            "state",
            "label",
            "tag",
            "verdict",
            "mode",
            "result",
        ):
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, bool):
                return "realized" if value else "unrealized"
        realized = raw.get("realized")
        if isinstance(realized, bool):
            return "realized" if realized else "unrealized"
        return None
    text = str(raw).strip()
    return text or None


def _node2_phase_values(feature: Any, sector: Any) -> tuple[Any, Any]:
    lifecycle = None
    for source in (feature, sector):
        if source is None:
            continue
        candidate = _get(source, "lifecycle")
        if candidate is not None:
            lifecycle = candidate
            break
    age = _clean_int(_get(lifecycle, "phase_age")) if lifecycle is not None else None
    if age is None and lifecycle is not None:
        age = _clean_int(_get(lifecycle, "days_since_launch"))
    if age is None:
        age = _clean_int(_get(feature, "phase_age"))
    dwell = _clean_int(_get(lifecycle, "phase_dwell")) if lifecycle is not None else None
    if dwell is None:
        dwell = _clean_int(_get(feature, "phase_dwell"))
    return age, dwell


def _lead_lag_rows(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
    as_of: Any = None,
) -> list[Any]:
    rows: list[Any] = []
    for key in ("board_ledger_evidence", "board_news_evidence", "board_events"):
        rows.extend(_rows_for_board(_get(news, key) or {}, sector_code, identity))
    rows.extend(_calendar_rows_for(news, sector_code, identity, as_of=as_of))
    return rows


def _is_confirm_transition(transition: Optional[str]) -> bool:
    text = str(transition or "").strip().lower()
    if not text:
        return False
    if any(
        token in text
        for token in ("startup", "start_up", "reaccel", "re_accel", "启动", "再加速")
    ):
        return True
    compact = text.replace(" ", "").replace("→", "->")
    if "->" in compact:
        left, right = compact.split("->", 1)
        if any(token in right for token in ("confirming", "climax")) and any(
            token in left for token in ("silent", "probing")
        ):
            return True
    if "_to_" in compact:
        left, right = compact.split("_to_", 1)
        if any(token in right for token in ("confirming", "climax")) and any(
            token in left for token in ("silent", "probing")
        ):
            return True
    return False


def _lead_lag(
    sector: Any,
    state: Any,
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex] = None,
    as_of: Any = None,
    *,
    feature: Any = None,
) -> dict:
    """结构化时序证据：价格领先/资金先确认/消息先早期/不明（确定性规则）。

    纯函数零 DB/网络 IO：只读证据行已带 `priced_in / sector_excess_return_pct /
    trading_days_since_first_seen`（orchestrator/Phase 1 预注入，缺失保持 None）。

    优先级（文档化、单义）：price_ahead_priced_in > news_first_early >
    capital_first_confirm > unclear：
    - price_ahead_priced_in：priced_in=true（已有字段优先），或缺失时由预计算
      `trading_days>=3 and excess>=8.0` 推导；
    - news_first_early：新鲜消息（age<=1）/日历 pre_run/ferment/正向证据，
      且资金仍 silent/probing（或缺失）、未 priced_in；
    - capital_first_confirm：资金 confirming/climax 且 dwell>=2 或
      startup/reacceleration 迁移（非纯消息驱动）；
    - unclear：其余。
    """
    phase = _capital_phase(state)
    dwell_raw = _get(state, "phase_dwell_days")
    if dwell_raw is None:
        dwell_raw = _get(state, "phase_dwell")
    if dwell_raw is None:
        dwell_raw = _get(state, "dwell_days")
    dwell = _clean_int(dwell_raw)
    transition = _extract_phase_transition(state)
    game_status = _extract_game_realization_status(state)
    node2_age, node2_dwell = _node2_phase_values(feature, sector)

    news_ages: list[float] = []
    excess_values: list[float] = []
    priced_flags: list[bool] = []
    row_priced_by_precomputed = False
    event_candidates: list[tuple[float, Any, Optional[str]]] = []
    early_positive = False

    for row in _lead_lag_rows(news, sector_code, identity, as_of):
        age = _num(_get(row, "trading_days_since_first_seen"))
        if age is None:
            age = _num(_get(row, "days_since_first_seen"))
        if age is not None:
            news_ages.append(age)
        excess = _num(_get(row, "sector_excess_return_pct"))
        if excess is not None:
            excess_values.append(excess)
        if (
            age is not None
            and excess is not None
            and age >= 3
            and excess >= 8.0
        ):
            row_priced_by_precomputed = True
        priced = _opt_bool(_get(row, "priced_in"))
        if priced is not None:
            priced_flags.append(priced)
        days = _clean_int(_get(row, "days_to_event"))
        event_phase = _lookup_text(row, "event_phase")
        if not event_phase and isinstance(days, (int, float)):
            event_phase = _phase_from_days(days)
        if isinstance(days, (int, float)) or event_phase:
            abs_days = abs(float(days)) if isinstance(days, (int, float)) else 1e9
            event_candidates.append((abs_days, days, event_phase or None))
        direction = _lookup_text(row, "direction", "sentiment").lower()
        if direction in {"positive", "bullish"}:
            early_positive = True

    news_age = _clean_int(min(news_ages)) if news_ages else None
    excess = max(excess_values) if excess_values else None
    priced_by_precomputed = row_priced_by_precomputed
    if any(priced_flags):
        priced_in: Optional[bool] = True
    elif priced_flags:
        priced_in = False
    elif priced_by_precomputed:
        priced_in = True
    else:
        priced_in = None

    days_to_event = None
    event_phase_value: Optional[str] = None
    if event_candidates:
        event_candidates.sort(key=lambda item: item[0])
        _, days_to_event, event_phase_value = event_candidates[0]

    early_calendar_phase = any(
        (phase_text or "") in {"pre_run", "ferment", "positive"}
        for _, _, phase_text in event_candidates
    )
    fresh_news = news_age is not None and news_age <= 1
    early_news = fresh_news or early_calendar_phase or early_positive
    non_confirm_capital = phase in {"", "silent", "probing"}
    capital_confirm = (
        phase in {"confirming", "climax"}
        and (
            (isinstance(dwell, (int, float)) and dwell >= 2)
            or _is_confirm_transition(transition)
        )
    )
    price_ahead = priced_in is True or priced_by_precomputed

    if price_ahead:
        tag = LEAD_LAG_TAG_PRICED_IN
    elif early_news and non_confirm_capital and priced_in is not True:
        tag = LEAD_LAG_TAG_NEWS_FIRST
    elif capital_confirm:
        # 纯 fresh-news 不满足 capital_confirm（需资金自身确认），避免误标。
        tag = LEAD_LAG_TAG_CAPITAL_FIRST
    else:
        tag = LEAD_LAG_TAG_UNCLEAR

    return {
        "tag": tag,
        "news_age_days": news_age,
        "priced_in": priced_in,
        "sector_excess_return_pct": excess,
        "days_to_event": days_to_event,
        "event_phase": event_phase_value,
        "capital_phase": phase or None,
        "phase_dwell_days": dwell,
        "phase_transition": transition,
        "game_realization_status": game_status,
        "node2_phase_age": node2_age,
        "node2_phase_dwell": node2_dwell,
    }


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
    ths_hot_sectors: Any = None,
    as_of: Any,
    policy: Optional[Node6V5Policy],
    pull_ledger: bool = False,
    previous_memory: Optional[Mapping[str, Any]] = None,
) -> tuple[V5Result, Optional[IdentityIndex]]:
    as_of_date = _coerce_date(as_of)
    if not isinstance(policy, Node6V5Policy):
        policy = load_node6_v5_policy()
    position_limit = _position_limit(market, regime, policy)
    feature_rows = _normalize_rows(features)
    holding_specs = _holding_specs(holdings)
    previous_boards = _previous_board_map(previous_memory)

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
            "layer3_zscore_available": 0,
            "layer3_zscore_total": 0,
            "layer3_zscore_coverage": 0.0,
            "flow_metrics_missing": True,
            "counts": {"actionable": 0, "caution": 0, "watch": 0, "exclude": 0},
            "excluded": {},
            "woken_dormant": [],
            "soft_downgrade": [],
            "ice_point": False,
            "evidence_floor": 0.0,
            "step5_rule": "deterministic_v1",
            "step5_probing_cap": int(policy.step5_probing_cap),
            "step5_probing_trimmed": 0,
            "family_cap_trimmed": 0,
            "watch_alerts": len(watch_alerts),
            "position_limit": position_limit,
        }
        return V5Result(
            intels=[],
            watch_alerts=watch_alerts,
            meta=meta,
            position_limit=position_limit,
            board_memory={"as_of": as_of_date.isoformat(), "boards": {}},
        ), None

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

    macro = _get(supply, "macro") or {}
    ice_point = bool(_get(macro, "ice_point", False))

    candidate_codes = sorted(set(sectors_by_code) | set(feature_by_code) | set(tier_map))
    excluded: dict[str, str] = {}
    woken: list[str] = []
    soft_codes: list[str] = []
    capital_missing: list[str] = []
    admitted: list[_AdmissionRow] = []
    tier2_rows: list[_AdmissionRow] = []
    active_total = 0
    active_covered = 0
    episodes: dict[str, dict] = {}
    memory_phase: dict[str, str] = {}
    lead_lag_tags: dict[str, Optional[str]] = {}
    seen_event_hashes: dict[str, list[str]] = {}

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

        if tier == "veto_shell":
            excluded[code] = "veto_shell"
            continue

        negative = _negative_reasons(news, code, identity, policy)
        if negative:
            # 统一外层前缀供 Node 7 `"negative_catalyst" in reason.lower()` 命中；
            # 内部条目自带的同名前缀仅剥离一次，避免双前缀。
            excluded[code] = "negative_catalyst:" + "; ".join(
                _strip_negative_catalyst_prefix(item) for item in negative
            )
            continue
        soft_reasons = _soft_negative_alerts(news, code, identity, policy)

        state = states.get(code)
        phase = _capital_phase(state)
        reasons: list[str] = []
        if tier == "active_core":
            active_total += 1
            if state is not None:
                active_covered += 1

        # D4：消息权拉平——任何 314 板块都计算 confirm/wake，不再看证据分。
        woke, wake_reasons = _positive_wake(
            news, code, identity, policy, state=state, feature=feature,
        )
        if not woke:
            cluster = _fermenting_wake(news, code, identity)
            if cluster:
                woke = True
                wake_reasons = [cluster]

        prev_board = previous_boards.get(code)
        prev_episode = _previous_episode(prev_board)
        prev_seen = _previous_seen_event_hashes(prev_board)
        board_event_rows = _rows_for_board(
            _get(news, "board_events") or {}, code, identity,
        )
        fresh_push = _fresh_high_impact_board_push(
            code, board_event_rows, prev_seen,
        )
        seen_event_hashes[code] = _merge_seen_event_hashes(
            prev_seen, code, board_event_rows,
        )
        episode = _update_wake_episode(
            prev_episode,
            woken=woke,
            phase=phase,
            today=as_of_date,
            fresh_high_impact_push=fresh_push,
        )
        episodes[code] = episode
        memory_phase[code] = phase
        if _wake_suppressed_by_expired(
            prev_episode, episode, woken=woke, phase=phase,
        ) and not soft_reasons:
            excluded[code] = (
                "dormant_no_wake" if tier == "dormant" else "wake_episode_expired"
            )
            continue

        if phase == "confirming":
            group = "confirming"
            if tier == "dormant":
                woken.append(code)
                reasons.append("dormant_woken:capital_confirming")
            else:
                reasons.append("capital_confirming")
        elif woke:
            group = "wake"
            wake_text = "; ".join(wake_reasons)
            if tier == "dormant":
                woken.append(code)
                reasons.append("dormant_woken:" + wake_text)
            else:
                reasons.append("woken:" + wake_text)
        elif tier == "active_core" and capital_mode in {"engine_off", "silent_all"}:
            # Node 3 降级模式显式入池（caution，不塌池）。
            group = "caution"
            reasons.append(
                "capital_engine_off" if capital_mode == "engine_off" else "capital_silent_all"
            )
            if state is None and code not in capital_missing:
                capital_missing.append(code)
        elif tier == "active_core" and state is None:
            group = "caution"
            reasons.append("capital_missing")
            capital_missing.append(code)
        elif tier == "active_core" and phase == "probing":
            group = "probing"
            reasons.append("capital_probing")
        elif tier == "active_core" and phase == "climax":
            group = "climax"
            reasons.append("capital_climax")
            if code not in soft_codes:
                soft_codes.append(code)
        elif tier == "active_core" and phase in CAPITAL_OFF_PHASES and not soft_reasons:
            excluded[code] = f"capital_{phase}"
            continue
        elif tier == "dormant" and not soft_reasons:
            excluded[code] = "dormant_no_wake"
            continue
        else:
            group = "caution"
            if not soft_reasons:
                reasons.append("capital_missing")
                if code not in capital_missing:
                    capital_missing.append(code)

        if _sector_soft(sector, state, policy):
            if code not in soft_codes:
                soft_codes.append(code)
            if "soft_downgrade" not in reasons:
                reasons.append("soft_downgrade")
            group = "soft"

        if soft_reasons:
            if code not in soft_codes:
                soft_codes.append(code)
            for reason in soft_reasons:
                if reason not in reasons:
                    reasons.append(reason)
            group = "soft"

        layer1 = _get(state, "layer1_flow") or {}
        family = str(_get(sector, "frame_group") or "")
        if not family and feature is not None:
            family = str(_get(feature.detail, "frame_group") or "")
        if not family:
            family = identity.by_code[code].family if code in identity.by_code else ""
        row = _AdmissionRow(
            code=code,
            name=name,
            detail=feature.detail if feature is not None else _AttrView(
                sector or {"code": code, "name": name}
            ),
            tier=tier,
            source="shortlist",
            family=family,
            phase=phase,
            group=group,
            classification="actionable" if group in ACTIONABLE_ORDER else "caution",
            reasons=reasons,
            up_breadth=_num(_get(layer1, "up_breadth")),
            delta3=_num(_get(layer1, "amt_share_delta_3d")),
        )
        if group == "probing":
            tier2_rows.append(row)
        else:
            row.apply_scores()
            admitted.append(row)

    step5_probing_trimmed = 0
    family_trimmed = 0
    if tier2_rows and ice_point:
        for row in tier2_rows:
            row.group = "caution"
            row.classification = "caution"
            row.reasons.append("ice_point")
            row.apply_scores()
            admitted.append(row)
    elif tier2_rows:
        tier2_rows.sort(key=_admission_sort_key)
        cap = max(0, int(policy.step5_probing_cap))
        kept, trimmed = tier2_rows[:cap], tier2_rows[cap:]
        for row in trimmed:
            row.group = "caution"
            row.classification = "caution"
            row.reasons.append("step5_cap")
            step5_probing_trimmed += 1
            row.apply_scores()
            admitted.append(row)
        family_counts: dict[str, int] = {}
        for row in kept:
            family = (row.family or "").strip()
            capped = family not in UNKNOWN_FAMILIES
            if capped and family_counts.get(family, 0) >= max(1, int(policy.family_cap)):
                row.group = "caution"
                row.classification = "caution"
                row.reasons.append("family_cap")
                family_trimmed += 1
            elif capped:
                family_counts[family] = family_counts.get(family, 0) + 1
            row.apply_scores()
            admitted.append(row)

    actionable = [row for row in admitted if row.classification == "actionable"]
    actionable.sort(
        key=lambda row: (ACTIONABLE_ORDER.get(row.group, 9), _admission_sort_key(row))
    )
    for rank, row in enumerate(actionable, start=1):
        row.selection_rank = rank

    included_codes = {row.code for row in admitted}

    holding_rows: list[_AdmissionRow] = []
    seen_hold_codes: set[str] = set()
    for spec in holding_specs:
        for code in spec.board_codes:
            if not code or code in included_codes or code in seen_hold_codes:
                continue
            sector = sectors_by_code.get(code)
            name = _sector_name(sector) or spec.sector_name or code
            detail = _AttrView(sector or {"code": code, "name": name})
            family = str(_get(sector, "frame_group") or "")
            if not family and code in identity.by_code:
                family = identity.by_code[code].family
            row = _AdmissionRow(
                code=code,
                name=name,
                detail=detail,
                tier=_tier_of(code, sector, tier_map),
                source="holdings",
                family=family,
                phase=_capital_phase(states.get(code)),
                group="watch",
                classification="watch",
            )
            row.apply_scores()
            holding_rows.append(row)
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

    pool_rows = [row for row in admitted if row.source != "holdings"]
    step5_codes = [row.code for row in actionable]
    step5_set = set(step5_codes)
    pull_codes = step5_codes + [
        row.code for row in pool_rows if row.code not in step5_set
    ]
    ledger_pull: Optional[dict] = None
    if pull_ledger and pull_codes:
        try:
            from src.got.node4.pull import pull_for_boards  # noqa: PLC0415

            # 纯函数红线：不传任何会抓行情的 return_provider；已计价字段仅
            # 消费 orchestrator 预注入的 precomputed 行，缺失保持 None。
            ledger_pull = pull_for_boards(
                news, pull_codes, as_of_date,
            )
        except Exception as exc:  # noqa: BLE001 — 账本旁路失败静默降级为仅 Push 证据
            logger.warning("[Node6/v5] 小池台账回拉失败（fail-open）: %s", exc)
            ledger_pull = {"boards": len(pull_codes), "evidence_rows": 0, "status": "failed"}

    hot_rows = _ths_hot_rows(ths_hot_sectors, sector_tiers, supply, market)
    hot_lookup = _hot_lookup(hot_rows)

    intels: list[SectorIntel] = []
    timelines: dict[str, list[str]] = {}
    for row in admitted + holding_rows:
        sector = sectors_by_code.get(row.code)
        state = states.get(row.code)
        if row.code not in episodes:
            prev_board = previous_boards.get(row.code)
            prev_episode = _previous_episode(prev_board)
            prev_seen = _previous_seen_event_hashes(prev_board)
            board_event_rows = _rows_for_board(
                _get(news, "board_events") or {}, row.code, identity,
            )
            fresh_push = _fresh_high_impact_board_push(
                row.code, board_event_rows, prev_seen,
            )
            seen_event_hashes[row.code] = _merge_seen_event_hashes(
                prev_seen, row.code, board_event_rows,
            )
            phase_for_hold = _capital_phase(state)
            episodes[row.code] = _update_wake_episode(
                prev_episode,
                woken=False,
                phase=phase_for_hold,
                today=as_of_date,
                fresh_high_impact_push=fresh_push,
            )
            memory_phase[row.code] = phase_for_hold
        lead_lag = _lead_lag(
            sector,
            state,
            news,
            row.code,
            identity,
            as_of_date,
            feature=row.detail,
        )
        lead_lag_tags[row.code] = str(lead_lag.get("tag") or "") or None
        timeline = _event_timeline(news, row.code, identity, as_of=as_of_date)
        if timeline:
            timelines[row.code] = timeline
        board = BoardEvidence(
            code=row.code,
            name=row.name,
            detail=row.detail,
            source=row.source,
            shortlist_rank=None,
            family=row.family,
            evidence_score=row.evidence_score,
        )
        intels.append(_build_intel(
            board=board,
            sector=sector,
            tier=row.tier,
            state=state,
            classification=row.classification,
            reasons=list(row.reasons),
            selection_rank=row.selection_rank,
            policy=policy,
            hot_lookup=hot_lookup,
            has_ths=bool(hot_rows),
            sentiment=sentiment,
            timeline=timeline,
            composite_score=row.composite_score,
            confidence=row.confidence,
            evidence_score=row.evidence_score,
            lead_lag=lead_lag,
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
    row_by_code = {row.code: row for row in admitted + holding_rows}
    memory_boards: dict[str, dict] = {}
    for code, episode in episodes.items():
        row = row_by_code.get(code)
        if row is not None:
            classification, group = row.classification, row.group
        else:
            classification, group = "excluded", "excluded"
        memory_boards[code] = _board_memory_entry(
            classification,
            group,
            memory_phase.get(code, ""),
            lead_lag_tags.get(code),
            episode,
            seen_event_hashes=seen_event_hashes.get(code),
        )
    board_memory = {"as_of": as_of_date.isoformat(), "boards": memory_boards}
    supply_meta = _get(supply, "meta") or {}
    layer3_available, layer3_total, layer3_coverage = _layer3_zscore_stats(states)
    meta = {
        "status": "ok",
        "policy_version": POLICY_VERSION_V5_DEFENSIVE,
        "requested_core": policy.requested_core,
        "effective_core": policy.effective_core,
        "policy_snapshot": policy.snapshot(),
        "as_of": as_of_date.isoformat(),
        "aperture_size": len(intels),
        "features_size": len(feature_by_code),
        "supply_only_size": sum(1 for row in admitted if row.code not in feature_by_code),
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
        "evidence_floor": 0.0,
        "step5_rule": "deterministic_v1",
        "step5_probing_cap": int(policy.step5_probing_cap),
        "step5_probing_trimmed": step5_probing_trimmed,
        "family_cap": int(policy.family_cap),
        "family_cap_trimmed": family_trimmed,
        "counts": counts,
        "excluded": excluded,
        "woken_dormant": woken,
        "soft_downgrade": soft_codes,
        "watch_alerts": len(watch_alerts),
        "event_timeline": timelines,
        "ledger_pull": ledger_pull,
        "layer3_zscore_available": layer3_available,
        "layer3_zscore_total": layer3_total,
        "layer3_zscore_coverage": layer3_coverage,
        "flow_metrics_missing": layer3_available == 0,
        "supply_status": _get(supply_meta, "status") or "unknown",
        "position_limit": position_limit,
    }
    return V5Result(
        intels=intels,
        watch_alerts=watch_alerts,
        meta=meta,
        position_limit=position_limit,
        board_memory=board_memory,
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
    states: Mapping[str, Any],
    news: Any = None,
    identity: Optional[IdentityIndex] = None,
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
        state = states.get(intel.sector_code)
        layer1 = _get(state, "layer1_flow") or {}
        lead_lag_tag = ""
        if isinstance(intel.lead_lag, Mapping):
            lead_lag_tag = str(intel.lead_lag.get("tag") or "").strip()
        if news is not None:
            mechanism = board_mechanism_enums(
                news, intel.sector_code, identity,
            )
        else:
            mechanism = {
                field_name: MECHANISM_ENUM_DEFAULT
                for field_name in MECHANISM_ENUM_FIELDS
            }
        cards.append({
            "board_code": intel.sector_code,
            "board_name": intel.sector_name,
            "semantic_card": card_text,
            "tech_supply_card": intel.tech_supply_card,
            "capital_game_card": intel.capital_game_card,
            "crowding": intel.crowding_tag,
            "event_timeline": list(timelines.get(intel.sector_code) or []),
            "evidence_score": intel.evidence_score,
            "capital_phase": _capital_phase(state) or "silent",
            "up_breadth": _num(_get(layer1, "up_breadth")),
            "amt_share_delta_3d": _num(_get(layer1, "amt_share_delta_3d")),
            "lead_lag": lead_lag_tag or None,
            "novelty_type": mechanism.get(
                "novelty_type", MECHANISM_ENUM_DEFAULT,
            ),
            "economic_driver": mechanism.get(
                "economic_driver", MECHANISM_ENUM_DEFAULT,
            ),
            "driver_layer": mechanism.get(
                "driver_layer", MECHANISM_ENUM_DEFAULT,
            ),
            "pricing_horizon": mechanism.get(
                "pricing_horizon", MECHANISM_ENUM_DEFAULT,
            ),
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
    allowed_evidence_ids: Any,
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
    allowed_evidence_ids: Any,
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

    states = _capital_lookup(capital)
    cards = _verify_cards(
        actionable,
        result.meta.get("event_timeline") or {},
        states,
        news=news,
        identity=identity,
    )
    allowed_codes = [card["board_code"] for card in cards]
    allowed_evidence_ids: list[str] = []
    evidence_index: dict[str, dict[str, str]] = {}
    as_of = result.meta.get("as_of")
    woken_codes = {
        intel.sector_code
        for intel in actionable
        if "dormant_woken" in intel.reasoning
    }
    intel_by_code = {intel.sector_code: intel for intel in result.intels}
    migration_summary = _get(capital, "migration_summary")
    batches = [
        cards[index:index + VERIFY_BATCH_SIZE]
        for index in range(0, len(cards), VERIFY_BATCH_SIZE)
    ] or [[]]
    verdicts: list[dict] = []
    counters: dict[str, Any] = {}
    batch_count = 0
    for batch_cards in batches:
        batch_codes = [card["board_code"] for card in batch_cards]
        batch_evidence_index: dict[str, dict[str, str]] = {}
        events: list[dict] = []
        for card in batch_cards:
            code = card["board_code"]
            intel = intel_by_code.get(code)
            lead_lag_tag = ""
            if intel is not None and isinstance(intel.lead_lag, Mapping):
                lead_lag_tag = str(intel.lead_lag.get("tag") or "").strip()
            ma60_position = (
                _ma60_position_from_card(intel.tech_supply_card)
                if intel is not None
                else None
            )
            board_index = _board_evidence_index(
                news, code, identity, states.get(code), as_of,
                woken=code in woken_codes,
                lead_lag=lead_lag_tag or None,
                ma60_position=ma60_position,
            )
            for evidence_id, meta in board_index.items():
                if evidence_id not in allowed_evidence_ids:
                    allowed_evidence_ids.append(evidence_id)
                evidence_index.setdefault(evidence_id, meta)
                batch_evidence_index.setdefault(evidence_id, meta)
            for line in _event_timeline(news, code, identity, as_of=as_of):
                events.append({"board_code": code, "fact": line})

        capital_summary = _capital_summary(capital, batch_codes)
        try:
            prompt = _verify_prompt(
                module, batch_cards, events, capital_summary,
                migration_summary, batch_evidence_index,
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
            batch_verdicts, batch_counters, error = _parse_verify(
                module, raw, batch_codes, batch_evidence_index,
            )
        except Exception as exc:  # noqa: BLE001
            _fail_closed(result, actionable, f"parse_failed:{exc}")
            return
        if error or batch_verdicts is None:
            _fail_closed(
                result, actionable, error or "parse_failed",
                counters=batch_counters,
            )
            return
        if not batch_verdicts:
            _fail_closed(
                result, actionable, "no_verdicts", counters=batch_counters,
            )
            return
        verdicts.extend(batch_verdicts)
        for key, value in (batch_counters or {}).items():
            if isinstance(value, bool):
                counters[key] = value
            elif isinstance(value, (int, float)):
                counters[key] = counters.get(key, 0) + value
            else:
                counters[key] = value
        batch_count += 1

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
                allowed_codes, verdicts, allowed_evidence_ids=evidence_index,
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
        "batches": batch_count,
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


def _sync_board_memory(result: V5Result) -> None:
    """核验降级后同步板级分类到 board_memory（供次日续读）。"""
    if not isinstance(result.board_memory, Mapping):
        return
    boards = result.board_memory.get("boards")
    if not isinstance(boards, dict):
        return
    for intel in result.intels:
        entry = boards.get(intel.sector_code)
        if not isinstance(entry, dict):
            continue
        entry["classification"] = str(intel.classification or "")
        if not entry.get("lead_lag_tag") and isinstance(intel.lead_lag, Mapping):
            tag = str(intel.lead_lag.get("tag") or "").strip()
            if tag:
                entry["lead_lag_tag"] = tag


def _catalyst_freshness_tier(timeline_entries: Optional[Sequence[Any]]) -> int:
    """催化新鲜度确定性分层（零魔数权重）：
    0 (Tier-A): 当日新鲜正面催化（push:positive / ferment:positive / cal:positive）
    1 (Tier-B): 近期正面台账或中性新鲜事件（ledger:positive / push:neutral / ferment:neutral / cal:neutral）
    2 (Tier-C): 无正面/新鲜事件（纯资金或仅负向）
    """
    tier = 2
    for raw in timeline_entries or ():
        entry = str(raw or "").strip()
        if entry.startswith(("push:positive:", "ferment:positive:", "cal:positive:")):
            return 0
        if entry.startswith(
            ("ledger:positive:", "push:neutral:", "ferment:neutral:", "cal:neutral:")
        ):
            tier = min(tier, 1)
    return tier


def _rank_and_cap_actionable(
    result: V5Result,
    policy: Optional[Node6V5Policy],
) -> None:
    """核验后对 actionable 做催化新鲜度分级排序并按 Top K 封顶。

    排序键（确定性、零调参权重）：
    1. `-composite_score`（confirming 85 > wake 80 > probing 70）
    2. 催化新鲜度分层（Tier-A > Tier-B > Tier-C）
    3. 核验前 `_admission_sort_key` 产出的 `selection_rank`（上涨宽度 → 3日资金占比变化 → 代码）
    4. `sector_code` 升序兜底

    超出 `policy.actionable_cap`（默认 8；0 表示不封顶）的板块落入 `watch`
    并追加 `actionable_cap_trimmed`，同时在 `meta.actionable_pre_cap_codes`
    保留截断前完整排名供 60 日新鲜窗口对照。
    """
    active_policy = policy or load_node6_v5_policy()
    cap = max(0, int(getattr(active_policy, "actionable_cap", 8)))
    timelines = result.meta.get("event_timeline")
    timeline_map = timelines if isinstance(timelines, Mapping) else {}

    verified_actionable = [
        intel for intel in result.intels if intel.classification == "actionable"
    ]
    verified_actionable.sort(
        key=lambda intel: (
            -float(intel.composite_score or 0.0),
            _catalyst_freshness_tier(timeline_map.get(intel.sector_code)),
            intel.selection_rank if intel.selection_rank is not None else 10**9,
            str(intel.sector_code or ""),
        )
    )

    result.meta["actionable_cap"] = cap
    result.meta["actionable_pre_cap_codes"] = [
        intel.sector_code for intel in verified_actionable
    ]

    trimmed_codes: list[str] = []
    if cap > 0 and len(verified_actionable) > cap:
        kept = verified_actionable[:cap]
        trimmed = verified_actionable[cap:]
        for rank, intel in enumerate(kept, start=1):
            intel.selection_rank = rank
        for intel in trimmed:
            intel.classification = "watch"
            intel.selection_rank = None
            intel.reasoning = (
                f"{intel.reasoning} | actionable_cap_trimmed"
                if intel.reasoning
                else "actionable_cap_trimmed"
            )
            trimmed_codes.append(intel.sector_code)
    else:
        for rank, intel in enumerate(verified_actionable, start=1):
            intel.selection_rank = rank

    result.meta["actionable_cap_trimmed"] = len(trimmed_codes)
    if trimmed_codes:
        result.meta["actionable_cap_trimmed_codes"] = trimmed_codes

    result.intels.sort(
        key=lambda intel: (
            0 if intel.classification == "actionable" else 1,
            intel.selection_rank if intel.selection_rank is not None else 10**9,
            -float(intel.composite_score or 0.0),
            str(intel.sector_name or ""),
        )
    )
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
    ths_hot_sectors: Any = None,
    as_of: Any,
    policy: Optional[Node6V5Policy] = None,
    verify_fn: Optional[Callable[[str], Any]] = None,
    enforce_verify: bool = True,
    pull_ledger: bool = False,
    previous_memory: Optional[Mapping[str, Any]] = None,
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
        ths_hot_sectors=ths_hot_sectors,
        as_of=as_of,
        policy=policy,
        pull_ledger=pull_ledger,
        previous_memory=previous_memory,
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
    _rank_and_cap_actionable(result, policy)
    _sync_board_memory(result)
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
            "selection_rank": intel.selection_rank,
            "composite_score": intel.composite_score,
            "confidence": intel.confidence,
            "reasoning": intel.reasoning,
            "tech_supply_card": intel.tech_supply_card,
            "capital_game_card": intel.capital_game_card,
            "crowding_tag": intel.crowding_tag,
            "verify_label": intel.verify_label,
            "lead_lag": intel.lead_lag,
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
            "lead_lag": intel.lead_lag,
        }
        for intel in result.intels
    ]
    return _json_safe({
        "as_of": as_of or result.meta.get("as_of"),
        "meta": result.meta,
        "watch_alerts": result.watch_alerts,
        "actionable": actionable,
        "intels": intel_summary,
        "board_memory": result.board_memory,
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


def load_previous_board_memory(
    as_of: Any,
    *,
    base_dir: Optional[Any] = None,
    archive_root: Optional[Any] = None,
) -> Optional[dict]:
    """读取早于 `as_of` 的最近一份 `node6_v5_defensive.json` 的 board_memory。

    扫描 `data/got_daily/YYYYMMDD/node6_v5_defensive.json`（可通过 `base_dir` /
    `archive_root` 注入根目录，兼容传 `data` 或 `data/got_daily`）；只选日期
    严格小于 `as_of` 且带 board_memory dict 的最新归档。任何失败 fail-open None。
    """
    try:
        target = _coerce_date(as_of)
        root_arg = archive_root if archive_root is not None else base_dir
        root = Path(root_arg) if root_arg is not None else Path("data") / "got_daily"
        if not root.is_dir():
            return None
        scan_root = root
        has_date_dirs = any(
            child.is_dir()
            and len(child.name) == 8
            and child.name.isdigit()
            for child in root.iterdir()
        )
        if not has_date_dirs:
            nested = root / "got_daily"
            if nested.is_dir():
                scan_root = nested
        candidates: list[tuple[date, Path]] = []
        for child in scan_root.iterdir():
            if not child.is_dir():
                continue
            name = child.name.strip()
            if len(name) != 8 or not name.isdigit():
                continue
            try:
                day = date(int(name[:4]), int(name[4:6]), int(name[6:8]))
            except ValueError:
                continue
            if day >= target:
                continue
            candidates.append((day, child))
        candidates.sort(key=lambda item: item[0], reverse=True)
        for _, day_dir in candidates:
            artifact = day_dir / DEFENSIVE_ARTIFACT_NAME
            if not artifact.is_file():
                continue
            try:
                with open(artifact, "r", encoding="utf-8") as handle:
                    payload = json.load(handle)
            except (OSError, ValueError):
                continue
            if not isinstance(payload, Mapping):
                continue
            memory = payload.get("board_memory")
            if isinstance(memory, Mapping) and memory:
                return dict(memory)
        return None
    except Exception as exc:  # noqa: BLE001 — 跨日记忆读取失败不阻塞主链
        logger.warning("[Node6/v5] 读取跨日 board_memory 失败（fail-open）: %s", exc)
        return None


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
            "- 冰点环境：仅放行 confirming + 高置信唤醒，"
            f"probing 降级（{meta.get('step5_probing_cap', '-')} 上限）"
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
