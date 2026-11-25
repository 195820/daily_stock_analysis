# -*- coding: utf-8 -*-
"""Node 6 融合评分特征层（v1）。

职责：把 Node 1/2/3/4/5 + A6 的原始产出，转成「板块-日」的扁平特征行。
本模块**不调用 LLM、不读归档、不写文件、不做决策**；生产推理与离线面板共用。

Node 3 2026-11-25 更新后的资金面字段：
- 流向轴：`evidence.sector_flow.sector_flow_metrics`（net/flow_ratio/participation/
  per_stock/divergence/source）+ `market_flow`；
- 位置轴：`evidence.position.boards.exclusive/overlapping`（杠杆/机构/游资/大宗）。
旧归档只有 `sector_flow_all/all_3d/all_5d/mainline_consistency_days` 时自动降级，
不伪造 `flow_ratio`/`divergence` 的分子分母。

硬约束（计划 §2.2/§3.6）：
- `a6_strength` 不得进入主特征；只在 `a6_strength_diag` 留诊断。
- 同一信息只进一层：A6 只提供 relations/families/confidence 等比对特征。
- 缺失 = None，由模型层统一按 0（中性）处理，不在特征层补零。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable, Mapping, Optional

from src.got.board_aliases import normalize_sector_name
from src.got.capital_flow_metrics import is_capital_channel
from src.got.node6.identity import IdentityIndex

FEATURE_VERSION = "fusion_features_v1"

# ── 特征分组：组内等权，组间由模型卡决定（F0 = 0.20 × 5）──
T_FEATURES: tuple[str, ...] = (
    "t_ma60_bias",
    "t_relative_strength",
    "t_momentum_5d",
    "t_momentum_10d",
    "t_breadth_health",
    "t_drawdown_20d",
    "t_turnover_expansion",
    "t_overheat_severity",
)
C_FEATURES: tuple[str, ...] = (
    "c_flow_ratio",
    "c_flow_net",
    "c_flow_3d",
    "c_flow_5d",
    "c_mainline_consistency",
    "c_flow_divergence",
    "c_position_leverage_net",
    "c_position_institution_net",
    "c_position_hot_money_net",
)
N_FEATURES: tuple[str, ...] = (
    "n_catalyst_count",
    "n_catalyst_max",
    "n_catalyst_direction",
    "n_catalyst_freshness",
    "n_ai_attribution_count",
    "n_ai_attribution_conf",
    "n_negative_flag",
)
S_FEATURES: tuple[str, ...] = (
    "s_sentiment_score",
    "s_hot_topic_match",
    "s_sentiment_dispersion",
    "s_sentiment_momentum",
    "s_fear_greed",
)
A_FEATURES: tuple[str, ...] = (
    "a6_rel_count",
    "a6_rel_max_strength",
    "a6_rel_mean_strength",
    "a6_rel_conf_mean",
    "a6_rel_dir_consistency",
    "a6_rel_depth_max",
    "a6_family_crowd",
    "a6_family_present",
    "a6_confidence_mean",
    "a6_coverage",
    "a6_degraded",
)

FEATURE_GROUPS: dict[str, tuple[str, ...]] = {
    "T": T_FEATURES,
    "C": C_FEATURES,
    "N": N_FEATURES,
    "S": S_FEATURES,
    "A": A_FEATURES,
}
ALL_FEATURES: tuple[str, ...] = tuple(
    feature for group in FEATURE_GROUPS.values() for feature in group
)

# 方向：+1 = 越大越好；-1 = 越大越差（波动/过热/负面）。
NEGATIVE_FEATURES: frozenset[str] = frozenset({
    "t_overheat_severity",
    "n_negative_flag",
    "a6_degraded",
})
FEATURE_DIRECTIONS: dict[str, float] = {
    feature: (-1.0 if feature in NEGATIVE_FEATURES else 1.0)
    for feature in ALL_FEATURES
}

CATALYST_WINDOW_DAYS = 14
CATALYST_MIN_CONFIDENCE = 0.7
# A6 不可用状态：不把降级产物当有效语义特征。
A6_BAD_STATUS = frozenset({
    "S1_call_failed",
    "S1_empty",
    "S2_parse_failed",
    "S2_validate_failed",
    "S6_disabled",
    "failed",
})


@dataclass
class FeatureBatch:
    """一次特征提取结果：`rows[code]` + 当日元信息。"""

    rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _as_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _as_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _clip(value: float, low: float, high: float) -> float:
    return low if value < low else high if value > high else value


def _name_key(name: Any) -> str:
    """板块名归一化：别名表 + 去层级罗马数字/概念/板块后缀。

    只用于**精确**键匹配；不做子串匹配（子串只允许 IdentityIndex 诊断层使用）。
    """
    value = normalize_sector_name(str(name or "")).strip()
    if not value:
        return ""
    for suffix in ("Ⅲ", "Ⅱ", "Ⅰ", "III", "II", "I"):
        if value.endswith(suffix):
            value = value[: -len(suffix)]
            break
    value = value.replace("概念", "").replace("板块", "").strip()
    return value.casefold()


def _name_map(entries: Iterable[Any]) -> dict[str, str]:
    """name_key -> code；同名多板块时丢弃（不猜）。"""
    buckets: dict[str, list[str]] = {}
    for entry in entries:
        code = str(_get(entry, "code") or "").strip()
        name = str(_get(entry, "name") or "").strip()
        key = _name_key(name)
        if code and key:
            buckets.setdefault(key, []).append(code)
    return {key: codes[0] for key, codes in buckets.items() if len(codes) == 1}


def _match_named_row(
    name: Any,
    *,
    name_to_code: Mapping[str, str],
    identity: IdentityIndex,
) -> Optional[str]:
    """名称行 -> canonical code：先精确键，再身份准入匹配。"""
    key = _name_key(name)
    code = name_to_code.get(key)
    if code:
        return code
    match = identity.match(str(name or ""))
    if match is not None and match.admitted:
        return match.code
    return None


def _metric_row(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _capital_maps(
    capital: Any,
    *,
    name_to_code: Mapping[str, str],
    identity: IdentityIndex,
) -> dict[str, Any]:
    """拆 Node 3 资金面：旧/新流向字段 + 位置轴。"""
    evidence = _get(capital, "evidence", capital)
    sector_flow = _get(evidence, "sector_flow") or {}
    metrics = sector_flow.get("sector_flow_metrics") or {}
    old_all = sector_flow.get("sector_flow_all") or {}
    old_3d = sector_flow.get("sector_flow_all_3d") or {}
    old_5d = sector_flow.get("sector_flow_all_5d") or {}
    consistency = sector_flow.get("mainline_consistency_days") or {}
    market_flow = sector_flow.get("market_flow") or {}

    flow_by_code: dict[str, dict[str, Any]] = {}
    if isinstance(metrics, Mapping):
        for name, raw in metrics.items():
            code = _match_named_row(name, name_to_code=name_to_code, identity=identity)
            if code:
                flow_by_code[code] = _metric_row(raw)
    # 旧归档：没有 metrics，但有全量净额/3d/5d；仍可按名称匹配。
    for name, raw in old_all.items():
        if is_capital_channel(str(name)):
            continue
        code = _match_named_row(name, name_to_code=name_to_code, identity=identity)
        if code and code not in flow_by_code:
            flow_by_code[code] = {"net": _as_float(raw)}
    old_3d_by_code = {
        code: _as_float(raw)
        for name, raw in old_3d.items()
        if not is_capital_channel(str(name))
        for code in [_match_named_row(name, name_to_code=name_to_code, identity=identity)]
        if code
    }
    old_5d_by_code = {
        code: _as_float(raw)
        for name, raw in old_5d.items()
        if not is_capital_channel(str(name))
        for code in [_match_named_row(name, name_to_code=name_to_code, identity=identity)]
        if code
    }
    consistency_by_code = {
        code: _as_float(raw)
        for name, raw in consistency.items()
        for code in [_match_named_row(name, name_to_code=name_to_code, identity=identity)]
        if code
    }

    position = _get(evidence, "position") or {}
    boards = _get(position, "boards") or {}
    position_by_code: dict[str, dict[str, Any]] = {}
    for bucket in ("exclusive", "overlapping"):
        rows = boards.get(bucket) or {}
        if not isinstance(rows, Mapping):
            continue
        for name, raw in rows.items():
            code = _match_named_row(name, name_to_code=name_to_code, identity=identity)
            if not code:
                continue
            row = _metric_row(raw)
            row["_overlap"] = bucket == "overlapping"
            # 行业 exclusive 优先；concept 通常只在 overlapping，保留。
            if code not in position_by_code or not row["_overlap"]:
                position_by_code[code] = row
    return {
        "flow_by_code": flow_by_code,
        "old_3d_by_code": old_3d_by_code,
        "old_5d_by_code": old_5d_by_code,
        "consistency_by_code": consistency_by_code,
        "position_by_code": position_by_code,
        "market_flow": dict(market_flow) if isinstance(market_flow, Mapping) else {},
        "has_metrics": bool(metrics),
        "has_position": bool(position_by_code),
    }


def _a6_maps(
    glue: Any,
    *,
    entries: list[Any],
    codes: list[str],
) -> dict[str, Any]:
    """A6 原始产物 -> 按 board_code 索引；strength 只留诊断。"""
    if glue is None:
        return {
            "relations": {}, "strengths": {}, "families": {},
            "coverage": None, "status": "", "degraded": None,
            "usable": False, "aperture_size": len(codes),
        }
    relations: dict[str, list[Any]] = {}
    for row in _get(glue, "relations") or []:
        code = str(_get(row, "board_code") or "").strip()
        if code:
            relations.setdefault(code, []).append(row)
    strengths: dict[str, Any] = {}
    for row in _get(glue, "strengths") or []:
        code = str(_get(row, "board_code") or "").strip()
        if code:
            strengths[code] = row
    families: dict[str, str] = {}
    for row in _get(glue, "families") or []:
        code = str(_get(row, "board_code") or "").strip()
        family = str(_get(row, "family") or "").strip()
        if code:
            families[code] = family

    status = str(_get(glue, "status") or "").strip()
    degraded = bool(_get(glue, "degraded", False))
    usable = status not in A6_BAD_STATUS and not (status == "" and not strengths and not relations)
    covered = {code for code in codes if code in strengths or code in relations}
    coverage = (len(covered) / len(codes)) if codes else 0.0
    if not usable:
        coverage = 0.0
    return {
        "relations": relations,
        "strengths": strengths,
        "families": families,
        "coverage": round(coverage, 4),
        "status": status,
        "degraded": degraded,
        "usable": usable,
        "aperture_size": len(codes),
    }


def _a6_features(
    code: str,
    *,
    maps: Mapping[str, Any],
    family_crowd: Mapping[str, int],
) -> dict[str, Any]:
    if not maps.get("usable"):
        return {
            "a6_rel_count": None,
            "a6_rel_max_strength": None,
            "a6_rel_mean_strength": None,
            "a6_rel_conf_mean": None,
            "a6_rel_dir_consistency": None,
            "a6_rel_depth_max": None,
            "a6_family_crowd": None,
            "a6_family_present": None,
            "a6_confidence_mean": None,
            "a6_coverage": 0.0,
            "a6_degraded": 1.0,
            "a6_strength_diag": None,
        }

    relations = list(maps["relations"].get(code) or [])
    strengths = maps["strengths"].get(code)
    family = str(maps["families"].get(code) or "").strip()
    rel_strengths = [v for rel in relations if (v := _as_float(_get(rel, "strength"))) is not None]
    rel_confidences = [v for rel in relations if (v := _as_float(_get(rel, "confidence"))) is not None]
    directions = [str(_get(rel, "direction") or "neutral").lower() for rel in relations]
    positive = sum(1 for d in directions if d == "positive")
    negative = sum(1 for d in directions if d == "negative")
    depths = [
        len(_get(rel, "propagation_path") or [])
        for rel in relations
        if isinstance(_get(rel, "propagation_path") or [], (list, tuple))
    ]
    strength_value = _as_float(_get(strengths, "strength")) if strengths is not None else None
    confidence_value = _as_float(_get(strengths, "confidence")) if strengths is not None else None
    family_present = bool(family and family not in ("无归属", "其他"))
    return {
        "a6_rel_count": float(len(relations)),
        "a6_rel_max_strength": max(rel_strengths) if rel_strengths else None,
        "a6_rel_mean_strength": (sum(rel_strengths) / len(rel_strengths)) if rel_strengths else None,
        "a6_rel_conf_mean": (sum(rel_confidences) / len(rel_confidences)) if rel_confidences else None,
        "a6_rel_dir_consistency": (
            (positive - negative) / len(relations) if relations else None
        ),
        "a6_rel_depth_max": float(max(depths)) if depths else None,
        "a6_family_crowd": float(family_crowd.get(family, 0)) if family_present else 0.0,
        "a6_family_present": 1.0 if family_present else 0.0,
        "a6_confidence_mean": confidence_value,
        "a6_coverage": float(maps.get("coverage") or 0.0),
        "a6_degraded": 1.0 if maps.get("degraded") or not maps.get("usable") else 0.0,
        "a6_strength_diag": strength_value,
    }


def _family_crowd(families: Mapping[str, str], codes: Iterable[str]) -> dict[str, int]:
    crowd: dict[str, int] = {}
    for code in codes:
        family = str(families.get(code) or "").strip()
        if family and family not in ("无归属", "其他"):
            crowd[family] = crowd.get(family, 0) + 1
    return crowd


def _news_features(
    news: Any,
    *,
    code: str,
    name: str,
    identity: IdentityIndex,
    as_of: date,
    board_news_evidence: Optional[Mapping[str, list[dict]]] = None,
) -> tuple[dict[str, Any], bool]:
    status = str(_get(news, "status") or "").strip()
    calendar = _get(news, "catalyst_calendar")
    if news is None or status == "failed" or calendar is None:
        return (
            {
                "n_catalyst_count": None,
                "n_catalyst_max": None,
                "n_catalyst_direction": None,
                "n_catalyst_freshness": None,
                "n_ai_attribution_count": None,
                "n_ai_attribution_conf": None,
                "n_negative_flag": None,
            },
            True,
        )

    positives: list[float] = []
    negatives: list[float] = []
    magnitudes: list[float] = []
    freshness: list[float] = []
    count = 0
    for event in _get(calendar, "events") or []:
        names = [str(_get(event, "sector") or "")]
        names.extend(str(item) for item in (_get(event, "affected_sectors") or []))
        match = None
        for candidate in names:
            match = identity.match(candidate)
            if match is not None and match.admitted and match.code == code:
                break
            match = None
        if match is None:
            continue
        confidence = _as_float(_get(event, "confidence"))
        event_date = _as_date(_get(event, "event_date"))
        if confidence is None or confidence < CATALYST_MIN_CONFIDENCE or event_date is None:
            continue
        days = (event_date - as_of).days
        if days < 0 or days > CATALYST_WINDOW_DAYS:
            continue
        proximity = 1.0 - days / float(CATALYST_WINDOW_DAYS)
        impact = _as_float(_get(event, "impact_level")) or 1.0
        score = _clip(impact / 3.0 * confidence * proximity, 0.0, 1.0)
        count += 1
        magnitudes.append(score)
        freshness.append(proximity)
        direction = str(_get(event, "direction") or "positive").lower()
        if direction == "positive":
            positives.append(score)
        elif direction == "negative":
            negatives.append(score)

    evidence_map = board_news_evidence
    if evidence_map is None:
        evidence_map = _get(news, "board_news_evidence") or {}
    ai_rows = list((evidence_map or {}).get(code) or []) if isinstance(evidence_map, Mapping) else []
    ai_conf: list[float] = []
    ai_negative = False
    for row in ai_rows:
        if not isinstance(row, Mapping):
            continue
        confidence = _as_float(row.get("confidence"))
        relevance = _as_float(row.get("relevance"))
        if confidence is None or relevance is None or confidence <= 0 or relevance <= 0:
            continue
        ai_conf.append(confidence * relevance)
        if str(row.get("direction") or "").lower() == "negative":
            ai_negative = True

    positive = max(positives) if positives else 0.0
    negative = max(negatives) if negatives else 0.0
    return (
        {
            "n_catalyst_count": float(count),
            "n_catalyst_max": max(magnitudes) if magnitudes else 0.0,
            "n_catalyst_direction": _clip(positive - negative, -1.0, 1.0),
            "n_catalyst_freshness": max(freshness) if freshness else 0.0,
            "n_ai_attribution_count": float(len(ai_conf)),
            "n_ai_attribution_conf": (sum(ai_conf) / len(ai_conf)) if ai_conf else 0.0,
            "n_negative_flag": 1.0 if (negative > 0 or ai_negative) else 0.0,
        },
        False,
    )


def _sentiment_features(
    sentiment: Any,
    *,
    name: str,
    family: str,
    identity: IdentityIndex,
    code: str,
) -> tuple[dict[str, Any], bool]:
    status = str(_get(sentiment, "status") or "").strip()
    if sentiment is None or status == "failed":
        return (
            {
                "s_sentiment_score": None,
                "s_hot_topic_match": None,
                "s_sentiment_dispersion": None,
                "s_sentiment_momentum": None,
                "s_fear_greed": None,
            },
            True,
        )
    topics = [str(item) for item in (_get(sentiment, "hot_topics") or [])]
    needles = {
        normalize_sector_name(value)
        for value in (name, family)
        if value and normalize_sector_name(value)
    }
    hot_match = 0
    for topic in topics:
        normal = normalize_sector_name(topic)
        if not normal:
            continue
        if normal in needles:
            hot_match = 1
            break
        match = identity.match(topic)
        if match is not None and match.admitted and match.code == code:
            hot_match = 1
            break
    return (
        {
            "s_sentiment_score": _as_float(_get(sentiment, "sentiment_score")),
            "s_hot_topic_match": float(hot_match),
            "s_sentiment_dispersion": _as_float(_get(sentiment, "sentiment_dispersion")),
            "s_sentiment_momentum": _as_float(_get(sentiment, "sentiment_momentum")),
            "s_fear_greed": _as_float(_get(sentiment, "fear_greed_index")),
        },
        False,
    )


def build_feature_rows(
    *,
    aperture: Any,
    sector: Any = None,
    capital: Any = None,
    news: Any = None,
    sentiment: Any = None,
    glue: Any = None,
    market: Any = None,
    regime: Any = None,
    as_of: date,
    board_news_evidence: Optional[Mapping[str, list[dict]]] = None,
) -> FeatureBatch:
    """构建当日所有孔径板块的扁平特征行。

    `aperture` 接受 `Aperture` 或任意含 `.entries` 的对象；`entries` 元素需有
    `code/name/detail/source/shortlist_rank`。`sector` 仅在需要 `ths_hot_sectors`
    等上下文时使用，可为 None。
    """
    entries = list(_get(aperture, "entries") or [])
    coded_entries: list[tuple[Any, str]] = []
    for entry in entries:
        code = str(_get(entry, "code") or "").strip()
        if code:
            coded_entries.append((entry, code))
    codes = [code for _entry, code in coded_entries]
    identity = IdentityIndex(entries)
    name_to_code = _name_map(entries)
    capital_maps = _capital_maps(capital, name_to_code=name_to_code, identity=identity)
    a6 = _a6_maps(glue, entries=entries, codes=codes)

    # A6 家族集中度：按当日孔径计数，避免跨日混池。
    families_for_crowd = dict(a6.get("families") or {})
    family_crowd = _family_crowd(families_for_crowd, codes)

    rows: dict[str, dict[str, Any]] = {}
    for entry, code in coded_entries:
        detail = _get(entry, "detail")
        indicators = _get(detail, "indicators") or {}
        lifecycle = _get(detail, "lifecycle")
        name = str(_get(entry, "name") or _get(detail, "name") or "").strip()
        lane = _get(detail, "lane_hint")
        phase = _get(lifecycle, "continuous_phase") or _get(lifecycle, "phase")
        frame_group = str(_get(detail, "frame_group") or "").strip()
        a6_row = _a6_features(code, maps=a6, family_crowd=family_crowd)
        family = str((a6.get("families") or {}).get(code) or frame_group or "").strip()

        today_change = _as_float(_get(detail, "today_change"))
        flow = capital_maps["flow_by_code"].get(code) or {}
        position = capital_maps["position_by_code"].get(code) or {}
        flow_net = _as_float(flow.get("net"))
        flow_ratio = _as_float(flow.get("flow_ratio"))
        flow_3d = _as_float(capital_maps["old_3d_by_code"].get(code))
        flow_5d = _as_float(capital_maps["old_5d_by_code"].get(code))
        flow_divergence = _as_float(flow.get("divergence"))
        mainline_consistency = _as_float(capital_maps["consistency_by_code"].get(code))

        n_row, missing_news = _news_features(
            news, code=code, name=name, identity=identity, as_of=as_of,
            board_news_evidence=board_news_evidence,
        )
        s_row, missing_sentiment = _sentiment_features(
            sentiment, name=name, family=family, identity=identity, code=code,
        )

        row: dict[str, Any] = {
            "code": code,
            "name": name,
            "source": str(_get(entry, "source") or ""),
            "shortlist_rank": _get(entry, "shortlist_rank"),
            "lane_hint": lane,
            "phase": phase,
            "family": family,
            "frame_group": frame_group,
            "today_change": today_change,
            "t_ma60_bias": _as_float(indicators.get("ma60_bias")),
            "t_relative_strength": _as_float(indicators.get("relative_strength")),
            "t_momentum_5d": _as_float(indicators.get("lifecycle_r5")),
            "t_momentum_10d": _as_float(indicators.get("lifecycle_r10")),
            "t_breadth_health": _as_float(indicators.get("breadth_health")),
            "t_drawdown_20d": _as_float(indicators.get("lifecycle_high20_dist")),
            "t_turnover_expansion": _as_float(indicators.get("turnover_expansion")),
            "t_overheat_severity": _as_float(_get(detail, "overheat_severity")),
            "c_flow_ratio": flow_ratio,
            "c_flow_net": flow_net,
            "c_flow_3d": flow_3d,
            "c_flow_5d": flow_5d,
            "c_mainline_consistency": mainline_consistency,
            "c_flow_divergence": flow_divergence,
            "c_position_leverage_net": _as_float(position.get("leverage_net")),
            "c_position_institution_net": _as_float(position.get("institution_net")),
            "c_position_hot_money_net": _as_float(position.get("hot_money_net")),
            "c_position_overlap": 1.0 if position.get("_overlap") else 0.0,
            **n_row,
            **s_row,
            **a6_row,
            "missing_capital": 0.0,
            "missing_catalyst": 1.0 if missing_news else 0.0,
            "missing_sentiment": 1.0 if missing_sentiment else 0.0,
            "missing_a6": 0.0 if a6.get("usable") else 1.0,
            "capital_has_metrics": 1.0 if capital_maps["has_metrics"] else 0.0,
            "capital_has_position": 1.0 if capital_maps["has_position"] else 0.0,
        }
        c_present = any(
            row.get(feature) is not None
            for feature in C_FEATURES
        )
        row["missing_capital"] = 0.0 if c_present else 1.0
        rows[code] = row

    # 旧归档没有预计算 divergence 时，用同一 t 日截面 rank 差补足（与 Node 3 口径一致）。
    _fill_flow_divergence(rows)

    # 市场/regime 控制变量（不进 per-board 分数，供回测分层/审计）。
    market_breadth = _breadth_ratio(_get(market, "market_breadth"))
    for row in rows.values():
        row.update({
            "market_regime": str(_get(regime, "regime") or ""),
            "risk_budget": _as_float(_get(regime, "risk_budget")),
            "position_limit": _as_float(_get(market, "position_limit")),
            "market_breadth_ratio": market_breadth,
            "realized_volatility": _as_float(_get(market, "realized_volatility")),
            "market_flow_breadth": _as_float((capital_maps["market_flow"] or {}).get("breadth")),
            "market_flow_net_to_gross": _as_float(
                (capital_maps["market_flow"] or {}).get("net_to_gross")
            ),
        })

    meta = {
        "feature_version": FEATURE_VERSION,
        "as_of": as_of.isoformat(),
        "aperture_size": len(rows),
        "a6_status": a6.get("status") or "",
        "a6_degraded": a6.get("degraded"),
        "a6_usable": bool(a6.get("usable")),
        "a6_coverage": a6.get("coverage"),
        "capital_has_metrics": capital_maps["has_metrics"],
        "capital_has_position": capital_maps["has_position"],
        "news_status": str(_get(news, "status") or ""),
        "sentiment_status": str(_get(sentiment, "status") or ""),
        "market_flow": capital_maps["market_flow"],
    }
    return FeatureBatch(rows=rows, meta=meta)


def _breadth_ratio(raw: Any) -> Optional[float]:
    if not isinstance(raw, Mapping):
        return None
    up = _as_float(raw.get("up_count"))
    down = _as_float(raw.get("down_count"))
    flat = _as_float(raw.get("flat_count")) or 0.0
    if up is None or down is None:
        return None
    total = up + down + flat
    return (up / total) if total > 0 else None


def _fill_flow_divergence(rows: Mapping[str, Mapping[str, Any]]) -> None:
    """旧归档补 `c_flow_divergence`：pct_rank(flow_net) − pct_rank(today_change)。"""
    pending = [
        code for code, row in rows.items()
        if row.get("c_flow_divergence") is None
        and row.get("c_flow_net") is not None
        and row.get("today_change") is not None
    ]
    if len(pending) < 3:
        return
    net_ranks = _pct_ranks({code: float(rows[code]["c_flow_net"]) for code in pending})
    change_ranks = _pct_ranks({code: float(rows[code]["today_change"]) for code in pending})
    for code in pending:
        rows[code]["c_flow_divergence"] = round(net_ranks[code] - change_ranks[code], 4)


def _pct_ranks(values: Mapping[str, float]) -> dict[str, float]:
    ordered = sorted(values.items(), key=lambda kv: (kv[1], kv[0]))
    n = len(ordered)
    result: dict[str, float] = {}
    index = 0
    while index < n:
        end = index
        while end + 1 < n and ordered[end + 1][1] == ordered[index][1]:
            end += 1
        rank = ((index + end) / 2.0 + 0.5) / n
        for slot in range(index, end + 1):
            result[ordered[slot][0]] = rank
        index = end + 1
    return result
