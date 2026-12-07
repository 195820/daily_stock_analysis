# -*- coding: utf-8 -*-
"""Node 6 v4 召回层（离线审计 + C 段生产复用）。

设计口径见 `docs/got/archive/node2_node6/GOT_NODE6_V4_RECALL_PREREGISTRATION_20261202.md`
（第二轮；第一轮 `_20261201.md` 的三路并集已证伪，埋伏路删除）：

- 二路提名并集：LLM 全量事件归属 ∪ T2 资金提名（自身时序 Z-Score，历史不足日
  回退绝对额 Top-40）；
- 先否决（`apply_vetoes`）后折叠（`fold_to_cap`，cap=60 / family_cap=2）；
- R 评分 = `0.5*capital_pct + 0.5*catalyst_pct`，两个分位都用
  `AggregatorNode._pct_rank`（中点口径 `(k+0.5)/n`），惰性导入避免循环依赖；
  `capital_pct` 对 T2 score（z 或回退日绝对额）取分位。

本模块纯函数、零 LLM、零网络；LLM 调用与 prompt 装配由调用方
（`scripts/audit_node6_v4_recall.py` / C 段生产路径）负责，prompt/证据注册
的输入块与 A6 现行实现（`_build_glue_prompt` / `_register_glue_evidence`）对齐。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import date as _date
from datetime import datetime as _datetime
from typing import Any, Iterable, Optional

from src.got.board_filter import is_noise_pattern
from src.got.capital_flow_metrics import is_capital_channel
from src.got.node6.identity import IdentityIndex

#: v4 否决键（`active` 是它的子集；只有 active 内的键可以触发否决）
VETO_KEYS: tuple[str, ...] = ("stale", "invalid_data", "extreme_overheat", "negative_catalyst")

#: 家族折叠时不受 `family_cap` 约束的兜底家族
OTHER_FAMILY = "其他"

_STALE_DAYS_LIMIT = 20
_NEGATIVE_CONF_LIMIT = 0.5

#: Stage 2 relations-only 提示词加固（默认 strict=False，行为与旧实现逐字节一致）
RELATIONS_MAX_TOKENS = 8000
RELATIONS_BATCH_EVENTS = 40
RELATIONS_MIN_CONFIDENCE = 0.70


@dataclass
class Row:
    """并集层的一行（板块级）。"""

    code: str
    name: str
    sources: list[str] = field(default_factory=list)
    family: str = "其他"
    capital_pct: float = 0.5
    catalyst_pct: float = 0.0
    # 诊断字段（不进排序）：T2 路原始 score 与当日 T2 口径（zscore / abs）
    t2_score: Optional[float] = None
    t2_mode: str = ""

    @property
    def r_score(self) -> float:
        return 0.5 * self.capital_pct + 0.5 * self.catalyst_pct


# =========================================================================
# 基础工具
# =========================================================================

def _as_float(value: Any, default: Optional[float] = 0.0) -> Optional[float]:
    """宽松转 float；None/NaN/inf/非数值 → default。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(number) or math.isinf(number):
        return default
    return number


def _clip01(value: float) -> float:
    return 0.0 if value < 0.0 else 1.0 if value > 1.0 else value


def _field(obj: Any, key: str, default: Any = None) -> Any:
    """dict / pydantic / SimpleNamespace 统一取字段。"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _pct_rank(values: dict[str, float]) -> dict[str, float]:
    """复用 `AggregatorNode._pct_rank`（中点口径），惰性导入避免循环依赖。"""
    if not values:
        return {}
    from src.got.nodes.aggregator import AggregatorNode

    return AggregatorNode._pct_rank(values)


def _normalize_ids(value: Any) -> list[str]:
    """evidence_ids 归一化：str / list → list[str]（保持原顺序、丢空串）。"""
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _normalize_path(value: Any) -> list[str]:
    """propagation_path 归一化：str / list → list[str]。"""
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    if value is None:
        return []
    return [str(value)]


def _iso_date(value: Any) -> str:
    """date / datetime / str → ISO 日期字符串。"""
    if isinstance(value, _datetime):
        return value.date().isoformat()
    if isinstance(value, _date):
        return value.isoformat()
    return str(value or "")


def _loads_json_object(raw: str) -> dict:
    """解析 LLM 输出 JSON：```json fence + 截断抢救（照抄 `_parse_glue_response`）。"""
    text = raw or ""
    if not text.strip():
        raise ValueError("empty LLM output")

    cleaned = text.strip()
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    elif cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    cleaned = cleaned.strip()

    parsed: Any = None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        parsed = None

    if parsed is None:
        # 截断抢救：找最后一个完整对象，补齐未闭合的数组/对象
        last_brace = cleaned.rfind("}")
        if last_brace > 0:
            truncated = cleaned[: last_brace + 1]
            open_brackets = truncated.count("[") - truncated.count("]")
            open_braces = truncated.count("{") - truncated.count("}")
            truncated += "]" * open_brackets + "}" * open_braces
            try:
                parsed = json.loads(truncated)
            except json.JSONDecodeError:
                parsed = None

    if parsed is None:
        match = re.search(r"\{[\s\S]*\}", text)
        if not match:
            raise ValueError("无 JSON 对象")
        parsed = json.loads(match.group())

    if not isinstance(parsed, dict):
        raise ValueError("LLM 输出不是 JSON 对象")
    return parsed


# =========================================================================
# 白名单 / 家族
# =========================================================================

def build_universe(ohlcv_cache: dict) -> dict[str, dict]:
    """板块白名单：`{code: {"code","name"}}`，code = 缓存键，无 name 的条目跳过。"""
    universe: dict[str, dict] = {}
    for raw_code, payload in (ohlcv_cache or {}).items():
        code = str(raw_code)
        name = _field(payload, "name")
        if not name:
            continue
        universe[code] = {"code": code, "name": str(name)}
    return universe


def family_of(code: str, features: list[dict]) -> str:
    """家族归属：`features[*].frame_group` 有则用，否则 `其他`。"""
    target = str(code)
    for feature in features or []:
        if str(_field(feature, "code", "") or "") != target:
            continue
        group = _field(feature, "frame_group")
        return str(group) if group else OTHER_FAMILY
    return OTHER_FAMILY


# =========================================================================
# T2 资金提名
# =========================================================================

def resolve_flows(sector_flow: dict) -> tuple[dict[str, float], bool]:
    """取资金流口径：3d 非空用之，否则回退当日绝对额（fallback=True）。"""
    payload = sector_flow or {}
    flows_3d = payload.get("sector_flow_all_3d") or {}
    fallback = not flows_3d
    raw = (payload.get("sector_flow_all") or {}) if fallback else flows_3d
    flows: dict[str, float] = {}
    for key, value in (raw or {}).items():
        number = _as_float(value, None)
        if number is None:
            continue
        flows[str(key)] = number
    return flows, fallback


def map_flows_to_codes(
    flows: dict,
    universe: dict,
    *,
    min_confidence: float = 0.75,
    resolver: Any = None,
) -> tuple[dict[str, float], dict]:
    """资金流键 → 板块 code：先剔通道/噪声键，再走 IdentityIndex 匹配（≥ min_confidence）。

    同一 code 被多个键命中时取 flow 最大值。`resolver`（`BoardNameResolver`）接入
    匹配级联第 3 步（TDX/THS → 东财口径，置信 0.75）；缺省 None 时该步不生效。
    """
    index = IdentityIndex(list((universe or {}).values()), resolver=resolver)
    counters = {
        "n_flow_keys": len(flows or {}),
        "n_channel_dropped": 0,
        "n_unmatched": 0,
        "n_matched": 0,
        "n_resolver_matched": 0,
    }
    by_code: dict[str, float] = {}
    for raw_key, raw_flow in (flows or {}).items():
        key = str(raw_key)
        if is_capital_channel(key) or is_noise_pattern(key):
            counters["n_channel_dropped"] += 1
            continue
        match = index.match(key)
        if match is None or match.confidence < min_confidence:
            counters["n_unmatched"] += 1
            continue
        counters["n_matched"] += 1
        if getattr(match, "method", "") == "resolver":
            counters["n_resolver_matched"] += 1
        flow = _as_float(raw_flow, 0.0) or 0.0
        previous = by_code.get(match.code)
        by_code[match.code] = flow if previous is None else max(previous, flow)
    return by_code, counters


def t2_capital_nominees(
    sector_flow: dict,
    universe: dict,
    *,
    top_k: int = 40,
    resolver: Any = None,
) -> tuple[dict[str, float], dict]:
    """T2 路提名：资金流绝对额 Top-K（`(-flow, code)` 排序）。"""
    flows, fallback = resolve_flows(sector_flow)
    by_code, counters = map_flows_to_codes(flows, universe, resolver=resolver)
    ranked = sorted(by_code.items(), key=lambda kv: (-kv[1], kv[0]))[: max(int(top_k), 0)]
    counters["capital_fallback"] = bool(fallback)
    return dict(ranked), counters


def t2_zscore_nominees(
    today_flow: dict,
    history: list[dict[str, float]],
    universe: dict,
    *,
    top_k: int = 40,
    window: int = 20,
    min_obs: int = 15,
    resolver: Any = None,
) -> tuple[dict[str, float], dict]:
    """T2 路提名：板块自身资金流时序 Z-Score Top-K。

    `history` 升序（旧→新）、**不含当日**，只取末尾 `window` 个有 flow 的归档日；
    每个 flow map 经同一 `map_flows_to_codes`（通道/噪声过滤 + 身份匹配）落到 code。
    `z = (flow_t − mean_w) / std_w`，`std` 用 ddof=1；每个板块只取其出现过的窗口日观测
    （缺失日不插值）。前序观测日数 `len(history) < min_obs` → 当日整体回退绝对额
    Top-K（`t2_mode="abs"`）；`std < 1e-9` 或观测 < 2 → 该板块不提名。
    """
    window_days = list(history or [])[-max(int(window), 1):]
    if len(window_days) < max(int(min_obs), 1):
        nominees, counters = t2_capital_nominees(
            {"sector_flow_all": today_flow or {}},
            universe,
            top_k=top_k,
            resolver=resolver,
        )
        counters["n_flow_matched"] = int(counters.get("n_matched", 0))
        counters["n_history_days"] = len(window_days)
        counters["t2_mode"] = "abs"
        counters["n_zscore_ok"] = 0
        counters["n_zero_var"] = 0
        return nominees, counters

    today_by_code, counters = map_flows_to_codes(today_flow or {}, universe, resolver=resolver)

    series: dict[str, list[float]] = {}
    for flow_map in window_days:
        by_code, _ = map_flows_to_codes(flow_map or {}, universe, resolver=resolver)
        for code, flow in by_code.items():
            series.setdefault(code, []).append(float(flow))

    z_scores: dict[str, float] = {}
    n_zero_var = 0
    for code, flow_today in today_by_code.items():
        observations = series.get(code) or []
        if len(observations) < 2:
            continue
        mean = sum(observations) / float(len(observations))
        variance = sum((value - mean) ** 2 for value in observations) / float(len(observations) - 1)
        std = math.sqrt(variance) if variance > 0 else 0.0
        if std < 1e-9:
            n_zero_var += 1
            continue
        z_scores[code] = (float(flow_today) - mean) / std

    ranked = sorted(z_scores.items(), key=lambda kv: (-kv[1], kv[0]))[: max(int(top_k), 0)]
    counters["n_flow_matched"] = int(counters.get("n_matched", 0))
    counters["n_history_days"] = len(window_days)
    counters["t2_mode"] = "zscore"
    counters["n_zscore_ok"] = len(z_scores)
    counters["n_zero_var"] = n_zero_var
    return dict(ranked), counters


def ma60_bias_pct(
    ohlcv_cache: dict,
    date,
    *,
    min_periods: int = 60,
) -> dict[str, float]:
    """当日 `ma60_bias = close/ma60 − 1` 的截面分位（供过热否决，0-1）。

    每个 code 需 `dates` 含当日且当日索引 ≥ `min_periods-1`（足够历史）；
    close 窗口任一点非有限数值 → 跳过该 code。返回全 universe 截面分位（中点口径）。
    """
    iso_date = _iso_date(date)
    bias: dict[str, float] = {}
    for raw_code, entry in (ohlcv_cache or {}).items():
        if not isinstance(entry, dict):
            continue
        dates = entry.get("dates") or []
        closes = entry.get("close") or []
        try:
            index = dates.index(iso_date)
        except (ValueError, AttributeError):
            continue
        if index < int(min_periods) - 1:
            continue
        window = list(closes[index - int(min_periods) + 1: index + 1])
        if len(window) < int(min_periods):
            continue
        values = [_as_float(value, None) for value in window]
        if any(value is None for value in values):
            continue
        ma = sum(values) / float(min_periods)
        if ma <= 0:
            continue
        bias[str(raw_code)] = float(values[-1]) / ma - 1.0

    percentiles = _pct_rank(bias)
    return {code: percentiles[code] for code in bias}


# =========================================================================
# R 评分两维
# =========================================================================

def capital_pct_of(universe: dict, flows_by_code: dict) -> dict[str, float]:
    """资金分位：universe 内有 flow 的板块做 `_pct_rank`，无 flow 默认 0.5。"""
    values = {
        code: _as_float((flows_by_code or {}).get(code), 0.0) or 0.0
        for code in (universe or {})
        if code in (flows_by_code or {})
    }
    pct = _pct_rank(values)
    return {code: pct.get(code, 0.5) for code in (universe or {})}


def catalyst_pct_of(universe: dict, relations: list[dict]) -> dict[str, float]:
    """催化分位：非 negative relation 的 `strength/100 × confidence` 取 max 后 `_pct_rank`。

    无归属板块（无任何非 negative relation）默认 0.0，排名垫底于任何有归属板块。
    """
    raw: dict[str, float] = {}
    for relation in relations or []:
        if not isinstance(relation, dict):
            continue
        if str(relation.get("direction", "") or "").strip() == "negative":
            continue
        code = str(relation.get("board_code", "") or "").strip()
        if not code:
            continue
        strength = _as_float(relation.get("strength"), 0.0) or 0.0
        confidence = _as_float(relation.get("confidence"), 0.0) or 0.0
        value = (strength / 100.0) * confidence
        previous = raw.get(code)
        raw[code] = value if previous is None else max(previous, value)
    pct = _pct_rank(raw)
    return {code: pct.get(code, 0.0) for code in (universe or {})}


def build_rows(
    universe: dict,
    sources_by_code: dict[str, Iterable[str]],
    flows_by_code: dict,
    relations: list[dict],
    features: list[dict],
    *,
    t2_scores: Optional[dict[str, float]] = None,
    t2_mode: str = "",
) -> list[Row]:
    """并集层：universe 内出现在 `sources_by_code` 的板块各一行（按 code 升序）。

    `capital_pct` 对 **T2 score**（z 或 abs 回退日绝对额）取分位；`t2_scores` 缺省时
    退回 `flows_by_code`（兼容仅资金流的调用方）。`t2_score`/`t2_mode` 只落盘诊断，
    不参与排序。
    """
    score_source = t2_scores if t2_scores is not None else (flows_by_code or {})
    capital_pct = capital_pct_of(universe, score_source)
    catalyst_pct = catalyst_pct_of(universe, relations or [])
    rows: list[Row] = []
    for code in sorted((sources_by_code or {})):
        if code not in (universe or {}):
            continue
        payload = universe[code] or {}
        sources = sorted({str(item) for item in (sources_by_code.get(code) or [])})
        t2_value = (t2_scores or {}).get(code)
        rows.append(
            Row(
                code=str(code),
                name=str(_field(payload, "name", "") or ""),
                sources=sources,
                family=family_of(code, features or []),
                capital_pct=capital_pct.get(code, 0.5),
                catalyst_pct=catalyst_pct.get(code, 0.0),
                t2_score=None if t2_value is None else float(t2_value),
                t2_mode=str(t2_mode or ""),
            )
        )
    return rows


# =========================================================================
# LLM 路：prompt / 证据注册 / 解析
# =========================================================================

def build_relations_prompt(
    universe: dict,
    news,
    capital,
    sentiment,
    evidence: Optional[list] = None,
    *,
    strict: bool = False,
    max_relations: Optional[int] = None,
) -> str:
    """relations-only prompt：输入块对齐 `_build_glue_prompt`，输出 schema 只留 relations。

    `strict=False`（默认）逐字节复刻旧实现；`strict=True` 启用 Stage 2 加固口径：
    仅喂 confidence>=0.70 的催化事件、禁止玄学题材、每个传导跳点 ≤30 个汉字、
    relations 条数封顶（缺省 `min(60, max(10, len(universe)//8))`），输出仅 relations。
    `max_relations` 仅在 strict 模式下生效。
    """
    if strict:
        if max_relations is None:
            max_relations = min(60, max(10, len(universe or {}) // 8))
        max_relations = max(1, int(max_relations))

    from src.got.nodes.aggregator import AggregatorNode

    sector_lines = [
        f"- {code} | {_field(universe[code] or {}, 'name', '')}"
        for code in sorted(universe or {})
    ]
    sectors_text = "\n".join(sector_lines)

    events: list[dict] = []
    cal = getattr(news, "catalyst_calendar", None)
    if cal and getattr(cal, "events", None):
        events = [AggregatorNode._glue_strip_event(ev) for ev in cal.events[:60]]

    # strict：只喂 confidence>=0.70 的催化事件（重大事件无 confidence 字段，保留）
    if strict:
        events = [
            ev
            for ev in events
            if (_as_float(ev.get("confidence"), 0.0) or 0.0) >= RELATIONS_MIN_CONFIDENCE
        ]

    major_events: list[dict] = []
    for me in (getattr(news, "major_events", None) or [])[:30]:
        major_events.append(
            {
                "event_id": AggregatorNode._major_event_id(me),
                "event_type": getattr(me, "event_type", ""),
                "title": getattr(me, "title", ""),
                "impact_level": getattr(me, "impact_level", ""),
                "sentiment": getattr(me, "sentiment", ""),
                "affected_sectors": list(getattr(me, "affected_sectors", None) or []),
                "lifecycle_state": getattr(me, "lifecycle_state", None),
            }
        )

    flow_3d: dict = {}
    sf = capital.evidence.sector_flow if capital and getattr(capital, "evidence", None) else None
    if sf:
        flow_3d = sf.get("sector_flow_all_3d") or {}

    sentiment_global = (
        {
            "overall_sentiment": getattr(sentiment, "overall_sentiment", ""),
            "sentiment_score": getattr(sentiment, "sentiment_score", 0.0),
            "sentiment_stage": getattr(sentiment, "sentiment_stage", ""),
            "forum_mood": getattr(sentiment, "forum_mood", ""),
            "market_temperature": getattr(sentiment, "market_temperature", 0.5),
            "fear_greed_index": getattr(sentiment, "fear_greed_index", 0.5),
            "news_drift": getattr(sentiment, "news_drift", "neutral"),
            "hot_topics": list(getattr(sentiment, "hot_topics", None) or [])[:20],
        }
        if sentiment
        else {}
    )

    evidence_lines = [
        f"- {ref.evidence_id} | {ref.kind} | {ref.locator} | {(ref.quote or ref.locator or '')[:140]}"
        for ref in (evidence or [])
    ]
    evidence_text = "\n".join(evidence_lines)

    if strict:
        return _build_strict_relations_prompt(
            sectors_text=sectors_text,
            events=events,
            major_events=major_events,
            flow_3d=flow_3d,
            sentiment_global=sentiment_global,
            evidence_text=evidence_text,
            max_relations=max_relations,
        )

    return f"""你是一个 A 股板块语义分析引擎。请把催化事件与重大事件归属到候选板块。

## 候选板块（受控词表 — 你只能使用这些板块代码）
{sectors_text}

## 催化事件（{len(events)} 条）
{json.dumps(events, ensure_ascii=False, default=str)}

## 重大事件（{len(major_events)} 条）
{json.dumps(major_events, ensure_ascii=False, default=str)}

> relations.event_id 必须原样引用上方给出的 event_id；重大事件的 id 以 `major_` 开头，
> 未给出 id 的条目不得编造归属。

## 资金流 3d 日均（单位：亿元，全量 {len(flow_3d)} 板块）
{json.dumps(flow_3d, ensure_ascii=False, default=str)}

## 情绪全局基调
{json.dumps(sentiment_global, ensure_ascii=False, default=str)}

## 证据索引（输出 evidence_ids 只能引用这些 ID）
{evidence_text or "（无）"}
> 规则：evidence_ids 必须来自上方证据索引；引用不存在的 ID 会让该条 relation 被判为失败。

## 任务: relations — 事件→板块归属
- board_code 必须从上方候选板块白名单中选择（禁止编造板块代码）
- propagation_path 是传导链，每跳是一个实体（公司/产品/技术），终点必须是候选板块
- strength: 事件对该板块的影响强度 (0-1)
- direction: positive / negative
- confidence: 你对这个归属判断的置信度 (0-1)
- evidence_ids: 支撑该归属的输入证据 ID 列表（只能引用证据索引中的 ID；无证据时 confidence 必须 ≤0.5）
- **去重**：每个 (event_id, board_code) 组合只输出 1 条 relation，选最强的传播路径
- 没把握的事件不要输出（不要编造）

## 输出格式（严格 JSON）
```json
{{"relations": [{{"event_id": "...", "board_code": "...", "strength": 0.8, "direction": "positive", "confidence": 0.9, "propagation_path": ["实体A", "实体B"], "evidence_ids": ["ev_..."]}}]}}
```
只输出 JSON，不要其他内容。"""


def _build_strict_relations_prompt(
    *,
    sectors_text: str,
    events: list[dict],
    major_events: list[dict],
    flow_3d: dict,
    sentiment_global: dict,
    evidence_text: str,
    max_relations: int,
) -> str:
    """Stage 2 加固版 relations-only prompt：高置信实质事件 + 传导链长度/条数约束。"""
    return f"""你是一个 A 股板块语义分析引擎。严格模式下只做高置信实质事件的板块归属。

## 候选板块（受控词表 — 你只能使用这些板块代码）
{sectors_text}

## 催化事件（{len(events)} 条；已按 confidence >= {RELATIONS_MIN_CONFIDENCE:.2f} 预筛）
{json.dumps(events, ensure_ascii=False, default=str)}

## 重大事件（{len(major_events)} 条；无 confidence 字段，仅在有明确产业逻辑时归属）
{json.dumps(major_events, ensure_ascii=False, default=str)}

> relations.event_id 必须原样引用上方给出的 event_id；重大事件的 id 以 `major_` 开头，
> 未给出 id 的条目不得编造归属。

## 资金流 3d 日均（单位：亿元，全量 {len(flow_3d)} 板块）
{json.dumps(flow_3d, ensure_ascii=False, default=str)}

## 情绪全局基调
{json.dumps(sentiment_global, ensure_ascii=False, default=str)}

## 证据索引（输出 evidence_ids 只能引用这些 ID）
{evidence_text or "（无）"}
> 规则：evidence_ids 必须来自上方证据索引；引用不存在的 ID 会让该条 relation 被判为失败。

## 任务: relations — 事件→板块归属（严格模式）
- board_code 必须从上方候选板块白名单中选择（禁止编造板块代码）
- 只输出 confidence >= {RELATIONS_MIN_CONFIDENCE:.2f} 的实质事件归因；confidence 不足 {RELATIONS_MIN_CONFIDENCE:.2f} 的事件一律不输出
- 禁止输出玄学题材与无产业逻辑的概念炒作（如数字谐音、星象占卜等无产业链落地的题材）
- propagation_path 是传导链，每跳是一个实体（公司/产品/技术），终点必须是候选板块；每跳不超过 30 个汉字
- strength: 事件对该板块的影响强度 (0-1)
- direction: positive / negative
- confidence: 你对这个归属判断的置信度 (0-1)，必须 >= {RELATIONS_MIN_CONFIDENCE:.2f}
- evidence_ids: 支撑该归属的输入证据 ID 列表（只能引用证据索引中的 ID；无证据时不要输出该条）
- **去重**：每个 (event_id, board_code) 组合只输出 1 条 relation，选最强的传播路径
- 最多输出 {max_relations} 条 relations（按 confidence × strength 从高到低截断）
- 只输出 relations 字段；禁止输出 strengths、narrative 或任何解释性文字

## 输出格式（严格 JSON）
```json
{{"relations": [{{"event_id": "...", "board_code": "...", "strength": 0.8, "direction": "positive", "confidence": 0.9, "propagation_path": ["实体A", "实体B"], "evidence_ids": ["ev_..."]}}]}}
```
只输出 JSON，不要其他内容。"""


def plan_relations_batches(
    events: Iterable[Any],
    max_events: int = RELATIONS_BATCH_EVENTS,
) -> list[list[Any]]:
    """把事件按固定大小切块（保序、确定性）：`[[e0..e39], [e40..e79], ...]`。

    用于把 relations-only 调用拆成多个 `max_tokens=8000` 批次，缓解输出截断。
    空输入 → `[]`；`max_events<=0` → ValueError。
    """
    size = int(max_events)
    if size <= 0:
        raise ValueError("max_events must be positive")
    items = list(events or [])
    return [items[start : start + size] for start in range(0, len(items), size)]


def register_evidence(node, universe: dict, news, capital, sentiment) -> list:
    """注册 LLM 输入证据（四类全局 + universe 全量 `board:` 证据），返回 EvidenceRef 列表。"""
    from src.got.nodes.aggregator import AggregatorNode

    runtime = node._ensure_runtime()
    refs = []

    cal = getattr(news, "catalyst_calendar", None)
    for ev in (cal.events if cal else [])[:60]:
        refs.append(
            runtime.register_evidence(
                kind="event",
                source=f"catalyst:{ev.source}",
                locator=ev.event_id,
                content=AggregatorNode._glue_strip_event(ev),
                quote=ev.title,
            )
        )
    for me in (getattr(news, "major_events", None) or [])[:30]:
        refs.append(
            runtime.register_evidence(
                kind="news",
                source="node4",
                locator=AggregatorNode._major_event_id(me),
                content={
                    "title": getattr(me, "title", ""),
                    "summary": getattr(me, "summary", ""),
                    "impact_level": getattr(me, "impact_level", ""),
                    "sentiment": getattr(me, "sentiment", ""),
                    "affected_sectors": list(getattr(me, "affected_sectors", None) or []),
                },
                quote=getattr(me, "title", ""),
            )
        )

    sf = capital.evidence.sector_flow if capital and getattr(capital, "evidence", None) else None
    flow_3d = (sf or {}).get("sector_flow_all_3d") or {}
    refs.append(
        runtime.register_evidence(
            kind="capital",
            source="node3",
            locator="capital.sector_flow_all_3d",
            content=flow_3d,
            quote=f"institutional_score={getattr(capital, 'institutional_score', 0.0)}",
        )
    )

    refs.append(
        runtime.register_evidence(
            kind="sentiment",
            source="node5",
            locator="sentiment.global",
            content={
                "overall_sentiment": getattr(sentiment, "overall_sentiment", ""),
                "sentiment_score": getattr(sentiment, "sentiment_score", 0.0),
                "sentiment_stage": getattr(sentiment, "sentiment_stage", ""),
                "fear_greed_index": getattr(sentiment, "fear_greed_index", 0.5),
                "hot_topics": list(getattr(sentiment, "hot_topics", None) or [])[:20],
            },
            quote=(getattr(sentiment, "reasoning", "") or "")[:120],
        )
    )

    for code in sorted(universe or {}):
        name = str(_field(universe[code] or {}, "name", "") or "")
        refs.append(
            runtime.register_evidence(
                kind="market",
                source="node2",
                locator=f"board:{code}",
                content={"name": name},
                quote=name,
            )
        )
    return refs


def parse_relations(
    raw: str,
    universe: dict,
    closure: set[str],
    *,
    min_confidence: float = 0.0,
) -> tuple[list[dict], dict]:
    """解析 relations：白名单外板块丢弃、闭包外证据整条丢弃（不 raise，不重试）。

    `min_confidence<=0`（默认）行为与旧实现完全一致；`>0` 时额外丢弃最终置信度
    低于阈值的 relation，并在 counters 中记 `confidence_dropped`（未启用不新增键）。
    """
    parsed = _loads_json_object(raw)

    counters = {
        "board_total": 0,
        "board_dropped": 0,
        "evidence_dropped": 0,
        "n_out": 0,
    }
    if min_confidence > 0:
        counters["confidence_dropped"] = 0
    relations: list[dict] = []
    seen_keys: set[tuple[str, str]] = set()
    universe_codes = set(universe or {})
    allowed = set(closure or ())

    for item in parsed.get("relations") or []:
        if not isinstance(item, dict):
            continue
        event_id = str(item.get("event_id", "") or "").strip()
        board_code = str(item.get("board_code", "") or "").strip()
        if not event_id or not board_code:
            continue
        counters["board_total"] += 1
        if board_code not in universe_codes:
            counters["board_dropped"] += 1
            continue
        evidence_ids = _normalize_ids(item.get("evidence_ids"))
        if any(eid not in allowed for eid in evidence_ids):
            counters["evidence_dropped"] += 1
            continue
        key = (event_id, board_code)
        if key in seen_keys:
            continue

        path = _normalize_path(item.get("propagation_path"))
        confidence = _clip01(_as_float(item.get("confidence"), 0.5) or 0.0)
        # 空传播路径/无证据不能作为高置信事实
        if not path or not evidence_ids:
            confidence = min(confidence, 0.5)
        if min_confidence > 0 and confidence < min_confidence:
            counters["confidence_dropped"] += 1
            continue
        seen_keys.add(key)
        relations.append(
            {
                "event_id": event_id,
                "board_code": board_code,
                "strength": _clip01(_as_float(item.get("strength"), 0.0) or 0.0),
                "direction": str(item.get("direction", "positive") or "positive"),
                "confidence": confidence,
                "propagation_path": path,
                "evidence_ids": evidence_ids,
            }
        )
        counters["n_out"] += 1

    return relations, counters


# =========================================================================
# 否决 / 折叠 / 召回
# =========================================================================

def _has_valid_close(cache_entry: Any, iso_date: str) -> bool:
    """当日 K 线有效性：dates 含当日且 close 为有限数值。"""
    if not isinstance(cache_entry, dict):
        return False
    dates = cache_entry.get("dates") or []
    closes = cache_entry.get("close") or []
    try:
        index = dates.index(iso_date)
    except (ValueError, AttributeError):
        return False
    if index >= len(closes):
        return False
    value = closes[index]
    if value is None:
        return False
    number = _as_float(value, None)
    return number is not None


def apply_vetoes(
    rows: list[Row],
    universe: dict,
    ohlcv_cache: dict,
    date,
    relations: list[dict],
    *,
    active: set[str],
    features_by_code: Optional[dict] = None,
    overheat_pct: Optional[dict[str, float]] = None,
    overheat_pct_limit: float = 0.90,
) -> tuple[list[Row], dict, dict[str, list[str]]]:
    """四键否决（先否决后折叠）。只有 `active` 内的键能触发，同一行多键全记、不去重。

    `extreme_overheat` 读当日 `ma60_bias` 截面分位 `overheat_pct`（> `overheat_pct_limit`
    即否决），不再依赖归档 `sector.features.overheat_severity`（归档日 70/72 为空）。
    返回 `(kept, veto_by_key, veto_keys_by_code)`：第三项只含被否决行，
    `{code: [triggered_keys]}`，顺序与内部 `triggered` 列表一致。
    """
    active_set = {str(key) for key in (active or ())}
    iso_date = _iso_date(date)
    features_by_code = features_by_code or {}
    cache = ohlcv_cache or {}
    overheat_pct = overheat_pct or {}

    negative_codes: set[str] = set()
    if "negative_catalyst" in active_set:
        for relation in relations or []:
            if not isinstance(relation, dict):
                continue
            if str(relation.get("direction", "") or "").strip() != "negative":
                continue
            if (_as_float(relation.get("confidence"), 0.0) or 0.0) < _NEGATIVE_CONF_LIMIT:
                continue
            code = str(relation.get("board_code", "") or "").strip()
            if code:
                negative_codes.add(code)

    kept: list[Row] = []
    veto_by_key: dict[str, int] = {}
    veto_keys_by_code: dict[str, list[str]] = {}
    for row in rows or []:
        triggered: list[str] = []

        if "invalid_data" in active_set and not _has_valid_close(cache.get(row.code), iso_date):
            triggered.append("invalid_data")

        feature = features_by_code.get(row.code)
        days_since_launch: Optional[float] = None
        if feature is not None:
            lifecycle = _field(feature, "lifecycle") or {}
            days_since_launch = _as_float(_field(lifecycle, "days_since_launch"), None)

        if (
            "stale" in active_set
            and days_since_launch is not None
            and days_since_launch > _STALE_DAYS_LIMIT
        ):
            triggered.append("stale")

        if "extreme_overheat" in active_set:
            pct = overheat_pct.get(row.code)
            if pct is not None and float(pct) > overheat_pct_limit:
                triggered.append("extreme_overheat")

        if "negative_catalyst" in active_set and row.code in negative_codes:
            triggered.append("negative_catalyst")

        if triggered:
            for key in triggered:
                veto_by_key[key] = veto_by_key.get(key, 0) + 1
            veto_keys_by_code[row.code] = list(triggered)
            continue
        kept.append(row)

    return kept, veto_by_key, veto_keys_by_code


def fold_to_cap(
    rows: list[Row],
    *,
    cap: int = 60,
    family_cap: int = 2,
) -> tuple[list[Row], dict]:
    """折叠到 cap：家族非「其他」最多 family_cap 个；排序 `(-r_score, -len(sources), code)`。"""
    ordered = sorted(rows or [], key=lambda row: (-row.r_score, -len(row.sources), row.code))
    out: list[Row] = []
    family_counts: dict[str, int] = {}
    family_trimmed = 0
    cap_trimmed = 0

    for row in ordered:
        if row.family != OTHER_FAMILY:
            if family_counts.get(row.family, 0) >= family_cap:
                family_trimmed += 1
                continue
        if len(out) >= cap:
            cap_trimmed += 1
            continue
        out.append(row)
        if row.family != OTHER_FAMILY:
            family_counts[row.family] = family_counts.get(row.family, 0) + 1

    return out, {"family_trimmed": family_trimmed, "cap_trimmed": cap_trimmed}


def compute_recalls(
    folded: Iterable[Any],
    raw: Iterable[Any],
    labels: set[str],
) -> dict:
    """Recall@Cap60 / Recall@Raw；labels 为空 → 两者 None（不参与均值）。"""
    label_set = {str(item) for item in (labels or ())}

    def _codes(items: Iterable[Any]) -> set[str]:
        codes: set[str] = set()
        for item in items or []:
            code = item.code if isinstance(item, Row) else item
            if code is not None:
                codes.add(str(code))
        return codes

    if not label_set:
        return {"recall_cap60": None, "recall_raw": None}

    denominator = len(label_set)
    return {
        "recall_cap60": len(_codes(folded) & label_set) / denominator,
        "recall_raw": len(_codes(raw) & label_set) / denominator,
    }
