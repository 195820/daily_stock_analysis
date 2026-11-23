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
from typing import Any, Iterable, Optional

from src.got.board_aliases import normalize_sector_name
from src.got.indicators import clip
from src.got.node6.identity import IdentityIndex, Match, find_flow_key
from src.got.node6.score import MODE_TERMS, score_evidence

__all__ = [
    "MODE_TERMS",
    "BoardEvidence",
    "board_ai_evidence",
    "board_events",
    "build_evidence_package",
]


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


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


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
            ai_rows = board_ai_evidence(news, entry.code)
            if ai_rows:
                terms["catalyst"], catalyst_meta = _ai_catalyst_term(ai_rows)
                match_meta["catalyst"] = {
                    "method": "ai_attribution", "source": "board_news_evidence",
                    "rows": len(ai_rows), **catalyst_meta,
                }
                if catalyst_meta.get("events"):
                    term_matched["catalyst"] += 1
                else:
                    missing.append("catalyst")
            else:
                events = board_events(news, entry.code, entry.name, identity)
                terms["catalyst"], catalyst_meta = _catalyst_term(events, as_of)
                match_meta["catalyst"] = {
                    "method": "calendar" if events else "missing", **catalyst_meta,
                }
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
