# -*- coding: utf-8 -*-
"""Node 6 v3 证据包：Node1/3/4/5 + A6，R/G/H 互斥（计划 §2.1）。

A2 纪律：
- 身份准入只看 `Match.admitted`（≥0.75）；substring 0.4 仅诊断，不进证据。
- 催化项优先消费 `news.board_news_evidence`（AI 归属），日历兜底。
- 情绪项用归一化精确/家族匹配，禁止裸子串。
- `evidence_coverage_floor` 按日按项计算：低于阈值该项全员置 0.5 并标
  `disabled_insufficient_coverage`；`evidence_min_match_confidence` 接线资金流匹配。
- `strength_in_scoring=True` 直接报错（strength 不得进评分）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable, Mapping, Optional

from src.got.board_aliases import normalize_sector_name
from src.got.indicators import clip
from src.got.node6.identity import IdentityIndex, Match, find_flow_key
from src.got.node6.score import MODE_TERMS, score_evidence

__all__ = [
    "MODE_TERMS",
    "COMMODITY_SYNC_5D_RETURN_PCT",
    "MECHANISM_ENUM_DEFAULT",
    "MECHANISM_ENUM_FIELDS",
    "BoardEvidence",
    "board_ai_evidence",
    "board_events",
    "board_mechanism_enums",
    "build_evidence_package",
    "commodity_signal_priced_in",
    "commodity_signal_title",
    "commodity_signals_for",
    "detail_price_chg_5d",
]

#: Node 4 v2 机制枚举字段（缺省值固定 unknown，不静默丢失）。
MECHANISM_ENUM_FIELDS: tuple[str, ...] = (
    "novelty_type",
    "economic_driver",
    "driver_layer",
    "pricing_horizon",
)
MECHANISM_ENUM_DEFAULT = "unknown"

#: 商品信号防二次共振：板块同期 5 日收益 >= 阈值视为已同步计价。
COMMODITY_SYNC_5D_RETURN_PCT = 8.0
_PRICE_5D_KEYS: tuple[str, ...] = (
    "price_chg_5d",
    "price_chg_5d_pct",
    "change_5d",
    "return_5d",
    "ret_5d",
    "pct_chg_5d",
    "sector_return_5d",
    "sector_change_5d",
)


@dataclass
class BoardEvidence:
    code: str
    name: str
    detail: Any
    source: str
    shortlist_rank: Optional[int]
    family: str
    terms: dict[str, float] = field(default_factory=dict)
    contributions: dict[str, float] = field(default_factory=dict)
    missing_terms: list[str] = field(default_factory=list)
    match_meta: dict[str, dict] = field(default_factory=dict)
    evidence_score: float = 0.5
    mode: str = "R"
    novelty_type: str = MECHANISM_ENUM_DEFAULT
    economic_driver: str = MECHANISM_ENUM_DEFAULT
    driver_layer: str = MECHANISM_ENUM_DEFAULT
    pricing_horizon: str = MECHANISM_ENUM_DEFAULT


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def _opt_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"true", "1", "yes", "y"}:
        return True
    if text in {"false", "0", "no", "n"}:
        return False
    return None


def _rows_for_board_mapping(
    mapping: Any,
    sector_code: str,
    identity: Optional[IdentityIndex] = None,
) -> list[dict]:
    """按 board_code 直取；identity 命中名称键时并入（与 v5 同口径）。"""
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


def board_mechanism_enums(
    news: Any,
    code: str,
    identity: Optional[IdentityIndex] = None,
) -> dict[str, str]:
    """汇总该板块 board_news_evidence / ledger / board_events 行四枚举。

    每字段取首个非空（忽略字面 unknown）并按首次出现保序去重，多值以 `/` 连接；
    全缺失返回 `unknown`。
    """
    rows: list[dict] = []
    for key in ("board_news_evidence", "board_ledger_evidence", "board_events"):
        rows.extend(_rows_for_board_mapping(_get(news, key) or {}, code, identity))
    result: dict[str, str] = {}
    for field_name in MECHANISM_ENUM_FIELDS:
        values: list[str] = []
        for row in rows:
            value = str(_get(row, field_name) or "").strip()
            if not value or value.lower() == MECHANISM_ENUM_DEFAULT:
                continue
            if value not in values:
                values.append(value)
        result[field_name] = "/".join(values) if values else MECHANISM_ENUM_DEFAULT
    return result


def _signal_matches_board(
    signal: Mapping[str, Any],
    sector_code: str,
    identity: Optional[IdentityIndex],
) -> bool:
    codes: list[str] = []
    direct = signal.get("board_code")
    if direct:
        codes.append(str(direct).strip())
    raw_codes = signal.get("board_codes") or ()
    if isinstance(raw_codes, str):
        raw_codes = (raw_codes,)
    codes.extend(str(item).strip() for item in raw_codes if str(item).strip())
    if sector_code in codes:
        return True
    names: list[str] = []
    board_name = signal.get("board_name")
    if board_name:
        names.append(str(board_name).strip())
    raw_names = signal.get("board_names") or ()
    if isinstance(raw_names, str):
        raw_names = (raw_names,)
    names.extend(str(item).strip() for item in raw_names if str(item).strip())
    for name in names:
        if not name:
            continue
        if name == sector_code:
            return True
        if identity is not None:
            match = identity.match(name)
            if match is not None and match.code == sector_code:
                return True
    return False


def detail_price_chg_5d(detail: Any) -> Optional[float]:
    """读取板块 5 日收益：`detail.break_signals.price_chg_5d` 优先，回退 indicators 等。"""
    current = detail
    seen: set[int] = set()
    for _ in range(3):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        for section in (
            _get(current, "break_signals"),
            _get(current, "indicators"),
            current,
        ):
            if section is None:
                continue
            for key in _PRICE_5D_KEYS:
                value = _num(_get(section, key))
                if value is not None:
                    return value
        nested = _get(current, "detail")
        if nested is None or nested is current:
            break
        current = nested
    return None


def commodity_signal_priced_in(
    signal: Any,
    phase: Optional[str] = None,
    price_chg_5d: Optional[float] = None,
) -> bool:
    """商品信号已计价判定：板块 climax 或同期 5 日收益 >= 阈值。"""
    if str(phase or "").strip().lower() == "climax":
        return True
    if price_chg_5d is not None and float(price_chg_5d) >= COMMODITY_SYNC_5D_RETURN_PCT:
        return True
    existing = _opt_bool(_get(signal, "priced_in"))
    return bool(existing) if existing is not None else False


def commodity_signal_title(signal: Any) -> str:
    """商品信号标题/原因文本（显式 title 缺失时由根品种+窗口+涨跌幅拼装）。"""
    explicit = str(
        _get(signal, "title") or _get(signal, "summary") or ""
    ).strip()
    if explicit:
        return explicit
    root = str(
        _get(signal, "root_code") or _get(signal, "board_name") or "商品"
    ).strip()
    window = _get(signal, "window_days")
    change = _num(_get(signal, "change_pct"))
    pieces = [root]
    if window not in (None, ""):
        pieces.append(f"{window}日累计")
    if change is not None:
        pieces.append(f"{change:+.2f}%")
    return " ".join(pieces)


def commodity_signals_for(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex] = None,
    phase: Optional[str] = None,
    detail: Any = None,
) -> list[dict]:
    """读取 `news.commodity_signals`，匹配板块并标注 `priced_in`。

    匹配顺序：`board_code` / `board_codes` 直连，其次 `board_name` 经身份索引；
    `priced_in`：板块 climax 或板块同期 5 日收益 >= `COMMODITY_SYNC_5D_RETURN_PCT`
    （或信号自带 priced_in）。返回副本，不修改上游列表。
    """
    raw = _get(news, "commodity_signals") or ()
    if isinstance(raw, Mapping):
        raw = list(raw.values())
    if not isinstance(raw, (list, tuple)):
        return []
    price_5d = detail_price_chg_5d(detail)
    matched: list[dict] = []
    for signal in raw:
        if not isinstance(signal, Mapping):
            continue
        if not _signal_matches_board(signal, sector_code, identity):
            continue
        row = dict(signal)
        priced = commodity_signal_priced_in(
            row, phase=phase, price_chg_5d=price_5d,
        )
        existing = _opt_bool(row.get("priced_in"))
        row["priced_in"] = bool(priced or existing is True)
        matched.append(row)
    return matched


def _is_commodity_evidence_row(row: Any) -> bool:
    source = str(_get(row, "source_channel") or "").strip().lower()
    event_type = str(_get(row, "event_type") or "").strip().lower()
    if source == "commodity_rule" or event_type in {"commodity_move", "commodity"}:
        return True
    evidence_ids = _get(row, "evidence_ids") or ()
    if isinstance(evidence_ids, str):
        evidence_ids = (evidence_ids,)
    return any(str(item).startswith("commodity:") for item in evidence_ids)


def _commodity_catalyst_rows(
    news: Any,
    sector_code: str,
    identity: Optional[IdentityIndex],
    phase: Optional[str] = None,
    detail: Any = None,
) -> list[dict]:
    """正向且未 priced_in 的商品信号 → 催化项行（防二次共振）。"""
    rows: list[dict] = []
    for signal in commodity_signals_for(
        news, sector_code, identity, phase=phase, detail=detail,
    ):
        if signal.get("priced_in"):
            continue
        if str(signal.get("direction") or "").strip().lower() != "positive":
            continue
        confidence = _num(signal.get("confidence")) or 0.0
        if confidence <= 0.0:
            continue
        impact = _num(signal.get("impact_level")) or 1.0
        rows.append({
            "title": commodity_signal_title(signal),
            "direction": "positive",
            "confidence": confidence,
            "impact": impact,
            "relevance": 1.0,
            "source": "commodity_signals",
        })
    return rows


def _pct_rank(values: dict[str, float]) -> dict[str, float]:
    ordered = sorted(values.items(), key=lambda kv: kv[1])
    n = len(ordered)
    if n == 0:
        return {}
    return {key: (idx + 0.5) / n for idx, (key, _) in enumerate(ordered)}


def _event_proximity(event_date: date, as_of: date, window_days: int = 14) -> float:
    days = (event_date - as_of).days
    if days < 0 or days > window_days:
        return 0.0
    return 1.0 - days / float(window_days)


def _admitted_match(match: Optional[Match], code: str) -> bool:
    return match is not None and match.admitted and match.code == code


def board_events(
    news: Any,
    code: str,
    name: str,
    identity: IdentityIndex,
) -> list[Any]:
    """日历事件归属；只接受身份准入匹配（substring 0.4 不计入）。"""
    calendar = getattr(news, "catalyst_calendar", None)
    events = getattr(calendar, "events", None) or []
    matched = []
    for event in events:
        if _admitted_match(identity.match(getattr(event, "sector", "") or ""), code):
            matched.append(event)
            continue
        for sector_name in getattr(event, "affected_sectors", None) or []:
            if _admitted_match(identity.match(sector_name), code):
                matched.append(event)
                break
    return matched


def board_ai_evidence(news: Any, code: str) -> list[dict]:
    """AI 归属证据行（`NewsContext.board_news_evidence[board_code]`）。"""
    evidence = getattr(news, "board_news_evidence", None) or {}
    if not isinstance(evidence, dict):
        return []
    rows = evidence.get(code) or []
    return [row for row in rows if isinstance(row, dict)]


def _catalyst_term(events: Iterable[Any], as_of: date) -> tuple[float, dict]:
    positives: list[float] = []
    negatives: list[float] = []
    for event in events:
        confidence = float(getattr(event, "confidence", 0.0) or 0.0)
        if confidence < 0.7:
            continue
        proximity = _event_proximity(getattr(event, "event_date", as_of), as_of)
        if proximity <= 0.0:
            continue
        impact = float(getattr(event, "impact_level", 1) or 1) / 3.0
        score = clip(impact * confidence * proximity, 0.0, 1.0)
        direction = getattr(event, "direction", "positive") or "positive"
        if direction == "negative":
            negatives.append(score)
        elif direction == "positive":
            positives.append(score)
    if not positives and not negatives:
        return 0.5, {"events": 0}
    positive = max(positives) if positives else 0.0
    negative = max(negatives) if negatives else 0.0
    return clip(0.5 + (positive - negative) / 2.0, 0.0, 1.0), {
        "events": len(positives) + len(negatives),
        "positive": round(positive, 4),
        "negative": round(negative, 4),
    }


def _ai_catalyst_term(rows: Iterable[dict]) -> tuple[float, dict]:
    """AI 归属催化项：impact/3 × confidence × relevance；正面取最大、负面取最大。"""
    positives: list[float] = []
    negatives: list[float] = []
    for row in rows:
        confidence = float(row.get("confidence") or 0.0)
        relevance = float(row.get("relevance") or 0.0)
        if confidence <= 0.0 or relevance <= 0.0:
            continue
        impact = float(row.get("impact") or 1) / 3.0
        score = clip(impact * confidence * relevance, 0.0, 1.0)
        direction = str(row.get("direction") or "neutral").lower()
        if direction == "negative":
            negatives.append(score)
        elif direction == "positive":
            positives.append(score)
    if not positives and not negatives:
        return 0.5, {"events": 0}
    positive = max(positives) if positives else 0.0
    negative = max(negatives) if negatives else 0.0
    return clip(0.5 + (positive - negative) / 2.0, 0.0, 1.0), {
        "events": len(positives) + len(negatives),
        "positive": round(positive, 4),
        "negative": round(negative, 4),
    }


def _sentiment_term(
    sentiment: Any,
    code: str,
    name: str,
    family: str,
    identity: IdentityIndex,
    min_confidence: float,
) -> tuple[float, dict]:
    """情绪项：归一化精确名/家族，或身份准入匹配；不做裸子串。"""
    if sentiment is None or getattr(sentiment, "status", "") == "failed":
        return 0.5, {"matched": False}
    topics = [str(t) for t in (getattr(sentiment, "hot_topics", None) or [])]
    needles = {
        normalize_sector_name(value)
        for value in (name, family)
        if value and normalize_sector_name(value)
    }
    matched = False
    for topic in topics:
        normal = normalize_sector_name(topic)
        if not normal:
            continue
        if normal in needles:
            matched = True
            break
        match = identity.match(topic)
        if match is not None and match.confidence >= min_confidence and match.code == code:
            matched = True
            break
    if not matched:
        return 0.5, {"matched": False, "topics": len(topics)}
    strength = float(getattr(sentiment, "sentiment_score", 0.0) or 0.0)
    return clip(0.5 + 0.5 * strength, 0.0, 1.0), {"matched": True, "topics": len(topics)}


def build_evidence_package(
    aperture: Any,
    sector: Any,
    capital: Any,
    news: Any,
    sentiment: Any,
    glue: Any,
    *,
    mode: str = "R",
    as_of: Optional[date] = None,
    identity: Optional[IdentityIndex] = None,
    residual_by_code: Optional[dict[str, float]] = None,
    policy: Any = None,
) -> list[BoardEvidence]:
    """逐板块证据包；缺失项固定 0.5、固定分母（不重归一化）。"""
    as_of = as_of or date.today()
    mode = (mode or "R").upper()
    slots = MODE_TERMS.get(mode, MODE_TERMS["R"])
    if bool(getattr(policy, "strength_in_scoring", False)):
        raise ValueError("[Node 6][v3] strength_in_scoring=True 非法：strength 不得进入评分")
    missing_value = float(getattr(policy, "evidence_missing_value", 0.5) or 0.5)
    coverage_floor = float(getattr(policy, "evidence_coverage_floor", 0.0) or 0.0)
    min_confidence = float(getattr(policy, "evidence_min_match_confidence", 0.75) or 0.75)
    entries = list(getattr(aperture, "entries", None) or [])
    identity = identity or IdentityIndex(entries)

    flow_all: dict = {}
    sector_flow = getattr(getattr(capital, "evidence", None), "sector_flow", None) or {}
    if isinstance(sector_flow, dict):
        flow_all = sector_flow.get("sector_flow_all_3d") or sector_flow.get("sector_flow_all") or {}
    matched_flows: dict[str, tuple[Match, str, float]] = {}
    for entry in entries:
        match, key = find_flow_key(
            identity, flow_all, entry.code, min_confidence=min_confidence,
        )
        if match and key is not None:
            try:
                matched_flows[entry.code] = (match, key, float(flow_all[key]))
            except (TypeError, ValueError):
                continue
    flow_ranks = _pct_rank({code: value for code, (_m, _k, value) in matched_flows.items()})

    glue_strength: dict[str, float] = {}
    if glue is not None and getattr(glue, "status", "") == "ok":
        for item in getattr(glue, "strengths", None) or []:
            code = str(getattr(item, "board_code", "") or "")
            if code:
                glue_strength[code] = float(getattr(item, "strength", 0.5) or 0.5)

    residual_by_code = residual_by_code or {}
    package: list[BoardEvidence] = []
    term_matched: dict[str, int] = {term: 0 for term in slots}
    for entry in entries:
        family = str(getattr(entry.detail, "frame_group", "") or "") or identity.by_code[entry.code].family
        terms: dict[str, float] = {}
        match_meta: dict[str, dict] = {}
        missing: list[str] = []

        if "capital" in slots:
            hit = matched_flows.get(entry.code)
            if hit:
                match, key, _value = hit
                terms["capital"] = flow_ranks.get(entry.code, 0.5)
                match_meta["capital"] = {
                    "method": match.method, "confidence": match.confidence, "key": key,
                }
                term_matched["capital"] += 1
            else:
                terms["capital"] = missing_value
                missing.append("capital")
                match_meta["capital"] = {"method": "missing", "confidence": 0.0, "key": None}

        if "catalyst" in slots:
            states = _get(capital, "board_capital_state") or {}
            state = states.get(entry.code) if isinstance(states, Mapping) else None
            phase = str(
                _get(state, "capital_phase") or _get(state, "phase") or ""
            ).strip().lower() or None
            price_5d = detail_price_chg_5d(entry.detail)
            matched_commodity = commodity_signals_for(
                news, entry.code, identity, phase=phase, detail=entry.detail,
            )
            ai_rows = [
                row for row in board_ai_evidence(news, entry.code)
                if not (
                    _is_commodity_evidence_row(row)
                    and commodity_signal_priced_in(
                        row, phase=phase, price_chg_5d=price_5d,
                    )
                )
            ]
            commodity_rows = _commodity_catalyst_rows(
                news, entry.code, identity, phase=phase, detail=entry.detail,
            )
            catalyst_rows = list(ai_rows) + commodity_rows
            if catalyst_rows:
                terms["catalyst"], catalyst_meta = _ai_catalyst_term(catalyst_rows)
                meta_entry = {
                    "method": "ai_attribution" if ai_rows else "commodity_signal",
                    "source": "board_news_evidence" if ai_rows else "commodity_signals",
                    "rows": len(catalyst_rows),
                    **catalyst_meta,
                }
                if matched_commodity:
                    meta_entry["commodity_signals"] = len(matched_commodity)
                    meta_entry["commodity_priced_in"] = sum(
                        1 for signal in matched_commodity if signal.get("priced_in")
                    )
                match_meta["catalyst"] = meta_entry
                if catalyst_meta.get("events"):
                    term_matched["catalyst"] += 1
                else:
                    missing.append("catalyst")
            else:
                events = board_events(news, entry.code, entry.name, identity)
                terms["catalyst"], catalyst_meta = _catalyst_term(events, as_of)
                meta_entry = {
                    "method": "calendar" if events else "missing", **catalyst_meta,
                }
                if matched_commodity:
                    meta_entry["commodity_signals"] = len(matched_commodity)
                    meta_entry["commodity_priced_in"] = sum(
                        1 for signal in matched_commodity if signal.get("priced_in")
                    )
                match_meta["catalyst"] = meta_entry
                if events:
                    term_matched["catalyst"] += 1
                else:
                    missing.append("catalyst")

        if "sentiment" in slots:
            terms["sentiment"], sentiment_meta = _sentiment_term(
                sentiment, entry.code, entry.name, family, identity, min_confidence,
            )
            match_meta["sentiment"] = {
                "method": "family" if sentiment_meta.get("matched") else "missing",
                **sentiment_meta,
            }
            if sentiment_meta.get("matched"):
                term_matched["sentiment"] += 1
            else:
                missing.append("sentiment")

        if "a6_strength" in slots:
            value = glue_strength.get(entry.code)
            if value is None:
                terms["a6_strength"] = missing_value
                missing.append("a6_strength")
                match_meta["a6_strength"] = {"method": "missing", "confidence": 0.0}
            else:
                terms["a6_strength"] = clip(value, 0.0, 1.0)
                match_meta["a6_strength"] = {"method": "a6_relation", "confidence": 1.0}
                term_matched["a6_strength"] += 1

        if "a6_residual" in slots:
            residual = residual_by_code.get(entry.code)
            if residual is None:
                terms["a6_residual"] = missing_value
                missing.append("a6_residual")
                match_meta["a6_residual"] = {"method": "missing", "confidence": 0.0}
            else:
                terms["a6_residual"] = 0.5 + float(residual)
                match_meta["a6_residual"] = {"method": "train_residual", "confidence": 1.0}
                term_matched["a6_residual"] += 1

        mechanism = board_mechanism_enums(news, entry.code, identity)
        package.append(BoardEvidence(
            code=entry.code,
            name=entry.name,
            detail=entry.detail,
            source=entry.source,
            shortlist_rank=entry.shortlist_rank,
            family=family,
            terms=terms,
            missing_terms=missing,
            match_meta=match_meta,
            mode=mode,
            novelty_type=mechanism["novelty_type"],
            economic_driver=mechanism["economic_driver"],
            driver_layer=mechanism["driver_layer"],
            pricing_horizon=mechanism["pricing_horizon"],
        ))

    # 覆盖率下限：按日按项；低于阈值该项全员置 0.5 并标 disabled。
    n_boards = len(package)
    coverage_by_term: dict[str, float] = {}
    for term in slots:
        coverage = (term_matched.get(term, 0) / n_boards) if n_boards else 0.0
        coverage_by_term[term] = round(coverage, 4)
        if coverage_floor > 0.0 and coverage < coverage_floor:
            for board in package:
                board.terms[term] = missing_value
                meta = board.match_meta.setdefault(term, {})
                meta["prior_method"] = meta.get("method")
                meta["method"] = "disabled_insufficient_coverage"
                meta["coverage"] = coverage_by_term[term]
                if term not in board.missing_terms:
                    board.missing_terms.append(term)

    for board in package:
        result = score_evidence(board.terms, mode=mode, missing_value=missing_value)
        board.evidence_score = result.evidence_score
        board.contributions = result.contributions
        for term in result.missing_terms:
            if term not in board.missing_terms:
                board.missing_terms.append(term)
        board.match_meta.setdefault("_coverage", {})["by_term"] = dict(coverage_by_term)
    return package
