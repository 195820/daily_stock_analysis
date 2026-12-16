# -*- coding: utf-8 -*-
"""Node 3 v2.0 资金状态机与语义卡（零 LLM / 零网络）。

职责：
1. ``build_board_states``：把 Layer 1/2/3 的板块级观测收敛为确定性
   ``capital_phase``（climax > fading > confirming > probing > silent），
   并嵌入三层原始字典与单行语义卡。
2. ``build_semantic_card``：确定性生成 <=80 字的一行中文语义卡，
   缺失段直接省略，禁止 ``None`` / ``nan`` / ``inf`` 透出。
3. ``build_holdings_alerts``：持仓股的板块退潮/派发背离、个股大宗折价、
   机构净卖预警，``(symbol, trigger)`` 去重。

所有板块主键均为 Node 2 定稿 ``board_code``；本模块不做名称猜测以外的
任何外部访问。
"""

from __future__ import annotations

import math
from datetime import date
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from ..board_aliases import normalize_sector_name, sector_name_variants

__all__ = [
    "build_board_states",
    "build_semantic_card",
    "build_holdings_alerts",
]

CARD_MAX_CHARS = 80

PHASE_ZH = {
    "probing": "试探",
    "confirming": "确认",
    "climax": "高潮",
    "fading": "退潮",
    "silent": "静默",
}

GAME_ZH = {
    "inst_led": "机构主导",
    "hot_money_relay": "游资接力",
    "margin_chasing_risk": "融资接盘",
    "mixed_resonance": "合力共振",
    "neutral": "信号中性",
}


# --------------------------------------------------------------------------- #
# 基础取值 / 清洗工具
# --------------------------------------------------------------------------- #
def _field(obj: Any, key: str, default: Any = None) -> Any:
    """同时兼容 dict / Pydantic 对象的字段读取。"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        value = obj.get(key, default)
        return default if value is None else value
    value = getattr(obj, key, default)
    return default if value is None else value


def _raw_field(obj: Any, key: str, default: Any = None) -> Any:
    """字段读取但保留 None（用于区分「缺失」与「无值」）。"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _finite(value: Any) -> Optional[float]:
    """转 float；None / bool / NaN / Infinity / 不可解析 -> None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(out) or math.isinf(out):
        return None
    return out


def _finite_int(value: Any) -> Optional[int]:
    out = _finite(value)
    if out is None:
        return None
    return int(round(out))


def _tri_bool(value: Any) -> Optional[bool]:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "y"}:
            return True
        if lowered in {"false", "0", "no", "n", ""}:
            return False
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if math.isnan(float(value)) or math.isinf(float(value)):
            return None
        return bool(value)
    return None


def _sanitize_value(value: Any) -> Any:
    """递归把 NaN/Infinity 归一化为 None（输出契约禁 NaN）。"""
    if isinstance(value, float):
        return None if (math.isnan(value) or math.isinf(value)) else value
    if isinstance(value, dict):
        return {key: _sanitize_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item) for item in value]
    return value


def _sanitize_mapping(mapping: Dict[str, Any]) -> Dict[str, Any]:
    return {key: _sanitize_value(item) for key, item in mapping.items()}


def _mapping(value: Any) -> Dict[str, Any]:
    """把 dict / Pydantic / 普通对象统一成 dict（缺失 -> {}）。"""
    if isinstance(value, dict):
        return value
    if value is None:
        return {}
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            out = dump()
            return out if isinstance(out, dict) else {}
        except Exception:  # noqa: BLE001 — 卡片生成不得因脏输入中断
            return {}
    data = getattr(value, "__dict__", None)
    return dict(data) if isinstance(data, dict) else {}


def _pct_int(fraction: Optional[float]) -> Optional[int]:
    """0.683 -> 68（整数百分点）。"""
    if fraction is None:
        return None
    return int(round(fraction * 100.0))


def _sign_pct(value: float) -> str:
    """0.018 -> '+1.8%'（带符号一位小数）。"""
    return f"{value * 100.0:+.1f}%"


def _phase_decision(
    l1: Dict[str, Any],
    l2: Dict[str, Any],
    l3: Dict[str, Any],
    *,
    market_ret: Optional[float] = None,
) -> tuple[str, Optional[str]]:
    """四阶段判定，返回 ``(phase, note)``。

    顺序固定 climax > fading > confirming > probing > silent：
    - ``confirming`` 必须有价格项（``board_ret`` 存在且 ``pv_confirm_tag``
      不是 ``missing_price``），无价格不得确认；
    - ``probing`` 需 ``up_breadth > 0.25`` 或板块收益不弱于大盘
      （无 ``market_ret`` 时退化为 ``board_ret > 0``），剔除纯 0% 宽度板块；
     - ``climax`` 需 ``board_ret > 0`` 或 ``up_breadth >= 0.50``；拥挤度触发
       但方向不成立时归 ``fading`` 并附 ``distribution_climax`` 语义标签；
    - ``confirming`` 要求拥挤度 ``pct60 < 0.90``，或 ``pct60 >= 0.90``
       但 ``amt_ratio_20d`` 存在且 ``< 1.3``（高位未放量），其余验证门不变。
    """
    pct60 = _finite(l1.get("amt_share_pct_60d"))
    ratio20 = _finite(l1.get("amt_ratio_20d"))
    delta3 = _finite(l1.get("amt_share_delta_3d"))
    up_breadth = _finite(l1.get("up_breadth"))
    pv_score = _finite(l1.get("pv_confirm_score"))
    pv_tag = str(l1.get("pv_confirm_tag") or "")
    board_ret = _finite(l1.get("board_ret"))
    ex_top2 = _finite(l1.get("ex_top2_median_ret"))
    leader = _tri_bool(l1.get("leader_continuity_3d"))
    game_tag = _field(l2, "position_game_tag", "")
    divergence = _field(l3, "divergence_tag", "")

    # 1) climax：高位拥挤 + 放量加速 / 融资接盘 + 方向不弱（价格或宽度）
    if (
        pct60 is not None
        and pct60 >= 0.90
        and (
            (ratio20 is not None and ratio20 >= 1.3)
            or game_tag == "margin_chasing_risk"
        )
    ):
        climax_direction = (board_ret is not None and board_ret > 0.0) or (
            up_breadth is not None and up_breadth >= 0.50
        )
        if climax_direction:
            return "climax", None
        return "fading", "distribution_climax"

    # 2) fading：龙头破位失血 / 派发背离 / 失血且内部承接不足
    if (
        (leader is False and delta3 is not None and delta3 < 0)
        or divergence == "distributing"
        or (
            delta3 is not None
            and delta3 < 0
            and up_breadth is not None
            and up_breadth < 0.45
        )
    ):
        return "fading", None

    # 3) confirming：蓄水 + 价量验证 + 普涨扩散 + 去头为正 + 龙头未破位 + 未到拥挤
    #    高位但未放量（pct60>=0.90 且 amt_ratio_20d<1.3）仍可确认；放量或缺失不猜。
    price_ok = board_ret is not None and pv_tag != "missing_price"
    if (
        delta3 is not None
        and delta3 > 0
        and pv_score is not None
        and pv_score > 0.15
        and price_ok
        and up_breadth is not None
        and up_breadth >= 0.55
        and ex_top2 is not None
        and ex_top2 > 0
        and leader is not False
        and pct60 is not None
        and (pct60 < 0.90 or (ratio20 is not None and ratio20 < 1.3))
    ):
        return "confirming", None

    # 4) probing：低位初现蓄水 + 方向地板（宽度 > 25% 或不弱于大盘）
    if delta3 is not None and delta3 > 0 and pct60 is not None and pct60 < 0.70:
        breadth_ok = up_breadth is not None and up_breadth > 0.25
        if market_ret is not None and board_ret is not None:
            direction_ok = board_ret >= market_ret
        else:
            direction_ok = board_ret is not None and board_ret > 0.0
        if breadth_ok or direction_ok:
            return "probing", None

    return "silent", None


# --------------------------------------------------------------------------- #
# 语义卡
# --------------------------------------------------------------------------- #
def _history_window_label(l1: Dict[str, Any]) -> str:
    """历史 < 3 行时用真实基期日期（``较 YYYY-MM-DD``），否则写 ``3日``。"""
    rows = _finite_int(l1.get("history_rows"))
    latest = str(l1.get("history_latest_date") or "")[:10]
    basis = str(l1.get("history_basis") or "")
    if latest and (
        (rows is not None and 0 < rows < 3) or basis == "single_point"
    ):
        return f"较 {latest}"
    return "3日"


def _migration_segment(l1: Dict[str, Any]) -> Optional[str]:
    delta3 = _finite(l1.get("amt_share_delta_3d"))
    pct60 = _finite(l1.get("amt_share_pct_60d"))
    pct = _pct_int(pct60)
    window = _history_window_label(l1)
    if delta3 is not None and delta3 > 0:
        if pct is not None:
            return f"流动:{window}蓄水(占比P{pct})"
        return f"流动:{window}蓄水"
    if delta3 is not None and delta3 < 0:
        if pct is not None:
            return f"流动:{window}失血(占比P{pct})"
        return f"流动:{window}失血"
    if pct is not None:
        return f"流动:占比P{pct}"
    return None


def _consensus_segment(l1: Dict[str, Any]) -> Optional[str]:
    up_breadth = _finite(l1.get("up_breadth"))
    ex_top2 = _finite(l1.get("ex_top2_median_ret"))
    breadth_pct = _pct_int(up_breadth)

    if breadth_pct is None and ex_top2 is None:
        return None

    if breadth_pct is not None:
        if up_breadth >= 0.55:
            label = "普涨合力"
        elif up_breadth >= 0.45:
            label = "局部合力"
        else:
            label = "承接不足"
        head = f"共识:{label}({breadth_pct}%上涨"
        if ex_top2 is not None:
            return f"{head},去头{_sign_pct(ex_top2)})"
        return f"{head})"

    return f"共识:去头{_sign_pct(ex_top2)}"


def _margin_label(l2: Dict[str, Any]) -> Optional[str]:
    mg1 = _finite(l2.get("margin_growth_1d"))
    mg3 = _finite(l2.get("margin_growth_3d"))
    if mg1 is None and mg3 is None:
        return None
    if (mg1 is not None and mg1 >= 0.03) or (mg3 is not None and mg3 >= 0.08):
        return "融资加速"
    if (mg1 is not None and mg1 > 0) or (mg3 is not None and mg3 > 0):
        return "融资温和"
    return "融资收缩"


def _game_segment(l2: Dict[str, Any]) -> Optional[str]:
    game_tag = str(_field(l2, "position_game_tag", "") or "")
    inst_buy_count = _finite_int(l2.get("inst_net_buy_count"))
    inst_sell_flag = _tri_bool(l2.get("inst_net_sell_flag"))
    block_alert = _tri_bool(l2.get("block_trade_discount_alert"))

    parts: List[str] = []
    label = GAME_ZH.get(game_tag, "")
    if label:
        if game_tag == "inst_led" and inst_buy_count is not None and inst_buy_count > 0:
            parts.append(f"{label}({inst_buy_count}股净买)")
        else:
            parts.append(label)
    elif inst_sell_flag is True:
        parts.append("机构净卖")

    margin = _margin_label(l2)
    if margin:
        parts.append(margin)
    if block_alert is True:
        parts.append("大宗折价")

    if not parts:
        return None
    # 主体标签与融资/大宗用 '+' 连接，保持单行紧凑
    return "博弈(T-1):" + "+".join(parts)


def _netflow_segment(l3: Dict[str, Any]) -> Optional[str]:
    if _tri_bool(l3.get("capital_flow_missing")) is True:
        return None

    divergence = str(_field(l3, "divergence_tag", "") or "")
    streak = _finite_int(l3.get("streak_days"))
    zscore = _finite(l3.get("zscore_20d"))

    base: Optional[str] = None
    if divergence == "distributing":
        base = "派发背离"
    elif divergence == "accumulating":
        base = "吸筹背离"
    elif streak is not None and streak > 0:
        base = f"{streak}日连入"
    elif streak is not None and streak < 0:
        base = f"{abs(streak)}日连出"

    if base and zscore is not None:
        return f"净流:{base}(Z={zscore:+.2f})"
    if base:
        return f"净流:{base}"
    if zscore is not None:
        return f"净流:Z={zscore:+.2f}"
    return None


def _sanitize_card(text: str) -> str:
    """兜底清除 None/nan 字符串与多余分隔符。"""
    cleaned = text
    for token in ("None", "none", "NaN", "nan", "Infinity", "inf"):
        cleaned = cleaned.replace(token, "")
    segments = [seg.strip() for seg in cleaned.split("|") if seg.strip()]
    return " | ".join(segments)


def build_semantic_card(state: Any) -> str:
    """生成确定性单行语义卡（<=80 字，缺失段省略，无 None/nan）。

    段落优先级固定为 阶段 -> 派发注记 -> 共识 -> 净流 -> 博弈 -> 迁移；
    超长时从尾部整段舍弃，优先保留阶段/派发/共识/净流，单段异常仍超长才硬裁。
    """
    if state is None:
        return ""

    phase = str(_field(state, "capital_phase", "silent") or "silent")
    layer1 = _mapping(_field(state, "layer1_flow", {}))
    layer2 = _mapping(_field(state, "layer2_game", {}))
    layer3 = _mapping(_field(state, "layer3_netflow", {}))

    segments: List[str] = [f"阶段:{PHASE_ZH.get(phase, '静默')}"]
    if str(_field(state, "phase_note", "") or "") == "distribution_climax":
        segments.append("派发:高潮拥挤")
    for segment in (
        _consensus_segment(layer1),
        _netflow_segment(layer3),
        _game_segment(layer2),
        _migration_segment(layer1),
    ):
        if segment:
            segments.append(segment)

    card = _sanitize_card(" | ".join(segments))
    # 超长时按段整段舍弃，避免截断出半截数字；单段异常仍超长才硬裁。
    while len(card) > CARD_MAX_CHARS and len(segments) > 1:
        segments.pop()
        card = _sanitize_card(" | ".join(segments))
    if len(card) > CARD_MAX_CHARS:
        card = card[:CARD_MAX_CHARS].rstrip(" |")
    return card


# --------------------------------------------------------------------------- #
# 板块状态
# --------------------------------------------------------------------------- #
_BULLISH_GAME_TAGS = {"inst_led", "hot_money_relay", "mixed_resonance"}
_FRAGILE_GAME_TAGS = {"margin_chasing_risk"}


def _text(value: Any) -> Optional[str]:
    """非空字符串归一化；None / 空白 -> None。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _iso_date(value: Any) -> Optional[str]:
    """任意日期文本（YYYYMMDD / ISO）-> 合法 ``YYYY-MM-DD``；无效返回 None。"""
    if value is None:
        return None
    text = str(value).strip()
    candidate = ""
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        candidate = text[:10]
    else:
        digits = "".join(ch for ch in text if ch.isdigit())
        if len(digits) >= 8:
            candidate = f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    if not candidate:
        return None
    try:
        date.fromisoformat(candidate)
    except ValueError:
        return None
    return candidate


def _history_rows(history: Optional[Mapping[str, Sequence[Mapping[str, Any]]]], code: str) -> List[Mapping[str, Any]]:
    """取单个板块的历史行（按日期升序；缺失日期视为最旧）。"""
    if not isinstance(history, Mapping):
        return []
    raw = history.get(code)
    if raw is None or isinstance(raw, (str, bytes, Mapping)):
        return []
    try:
        rows = [row for row in raw if isinstance(row, Mapping)]
    except TypeError:
        return []
    return sorted(rows, key=lambda row: _iso_date(row.get("date")) or "")


def _phase_dwell_days(rows: Sequence[Mapping[str, Any]], phase: str) -> int:
    """当日 + 连续干净且阶段相同的历史行数（遇到脏行 / 缺阶段 / 换阶段即停）。"""
    dwell = 1
    for row in reversed(rows):
        if not bool(row.get("clean", True)):
            break
        row_phase = _text(row.get("capital_phase"))
        if not row_phase or row_phase != phase:
            break
        dwell += 1
    return dwell


def _phase_path(
    rows: Sequence[Mapping[str, Any]],
    phase: str,
    as_of: Any,
) -> List[Dict[str, Any]]:
    """最近最多 5 个阶段观测（含今日）；日期统一 ISO，无法解析为 None。"""
    entries: List[Dict[str, Any]] = []
    for row in rows:
        row_phase = _text(row.get("capital_phase"))
        if not row_phase:
            continue
        entries.append(
            {"date": _iso_date(row.get("date")), "phase": row_phase}
        )
    entries.append({"date": _iso_date(as_of), "phase": phase})
    return entries[-5:]


def _phase_transition(path: Sequence[Mapping[str, Any]], phase: str) -> str:
    """阶段转换标签（始终返回字符串）：``startup`` / ``reacceleration`` / ``steady``。

    - 仅当日为 ``confirming`` 时才可能非 steady；
    - 之前路径含 ``climax`` 或 ``fading`` → ``reacceleration``；
    - 之前路径非空且仅由 ``silent`` / ``probing`` 组成 → ``startup``；
    - 其余一律 ``steady``。
    """
    if phase != "confirming":
        return "steady"
    prior = [str(entry.get("phase") or "") for entry in path[:-1]]
    if not prior:
        return "steady"
    if any(item in {"climax", "fading"} for item in prior):
        return "reacceleration"
    if all(item in {"silent", "probing"} for item in prior):
        return "startup"
    return "steady"


def _game_realization(
    rows: Sequence[Mapping[str, Any]],
    l1: Mapping[str, Any],
    l3: Mapping[str, Any],
) -> Dict[str, Any]:
    """昨日博弈标签 vs 今日资金/价格兑现判定（确定性、JSON-safe）。

    规则：
    - 取最近一条 ``clean`` 且 ``position_game_tag`` 非空的历史行作为昨日标签；
    - ``bullish``（inst_led / hot_money_relay / mixed_resonance）：确认条件为
      ``board_ret > 0``，缺失价格时退回 ``flow_ratio > 0``；其余可用观测判
      ``diverged``；
    - ``fragile``（margin_chasing_risk）：确认条件为 ``board_ret < 0``，缺失
      价格时退回 ``flow_ratio < 0``；其余可用观测判 ``diverged``；
    - 无昨日标签、今日两项观测全缺、或昨日标签为中性/未知（无方向预期）时
      判 ``missing`` 且 ``realized=None``。
    """
    yesterday_tag: Optional[str] = None
    yesterday_date: Optional[str] = None
    for row in reversed(rows):
        if not bool(row.get("clean", True)):
            continue
        tag = _text(row.get("position_game_tag"))
        if not tag:
            continue
        yesterday_tag = tag
        yesterday_date = _iso_date(row.get("date"))
        break

    flow_ratio = _finite(l3.get("flow_ratio"))
    board_ret = _finite(l1.get("board_ret"))

    expectation: Optional[str]
    if yesterday_tag is None:
        expectation = None
    elif yesterday_tag in _BULLISH_GAME_TAGS:
        expectation = "bullish"
    elif yesterday_tag in _FRAGILE_GAME_TAGS:
        expectation = "fragile"
    else:
        expectation = "neutral"

    status = "missing"
    realized: Optional[bool] = None
    if (
        yesterday_tag is not None
        and expectation in {"bullish", "fragile"}
        and (flow_ratio is not None or board_ret is not None)
    ):
        if expectation == "bullish":
            if board_ret is not None:
                confirmed = board_ret > 0.0
            else:
                confirmed = flow_ratio is not None and flow_ratio > 0.0
        else:
            if board_ret is not None:
                confirmed = board_ret < 0.0
            else:
                confirmed = flow_ratio is not None and flow_ratio < 0.0
        status = "confirmed" if confirmed else "diverged"
        realized = bool(confirmed)

    return {
        "yesterday_game_tag": yesterday_tag,
        "date": yesterday_date,
        "expectation": expectation,
        "today_flow_ratio": flow_ratio,
        "today_board_ret": board_ret,
        "status": status,
        "realized": realized,
    }


def build_board_states(
    universe: Dict[str, Dict[str, Any]],
    layer1: Optional[Dict[str, Dict[str, Any]]],
    layer2: Optional[Dict[str, Dict[str, Any]]],
    layer3: Optional[Dict[str, Dict[str, Any]]],
    *,
    market_ret: Optional[float] = None,
    history: Optional[Mapping[str, Sequence[Mapping[str, Any]]]] = None,
    as_of: Any = None,
) -> Dict[str, Dict[str, Any]]:
    """为 universe 全量板块生成状态；universe 外代码不输出。

    ``market_ret`` 为大盘当日收益率（小数）；提供时 ``probing`` 用
    「板块收益不弱于大盘」判方向，缺失时退化为 ``board_ret > 0``。
    ``history`` 为 ``load_board_state_history`` 产出的跨日序列，用于阶段
    存续天数、阶段路径/转换与昨日博弈兑现；缺省时 dwell=1、路径仅含今日、
    博弈兑现为 missing。
    """
    universe = universe or {}
    layer1 = layer1 or {}
    layer2 = layer2 or {}
    layer3 = layer3 or {}

    states: Dict[str, Dict[str, Any]] = {}
    for raw_code, row in sorted(universe.items(), key=lambda item: str(item[0])):
        code = str(raw_code)
        row = row or {}
        l1 = layer1.get(code) or {}
        l2 = layer2.get(code) or {}
        l3 = layer3.get(code) or {}

        if not isinstance(l1, dict):
            l1 = {}
        if not isinstance(l2, dict):
            l2 = {}
        if not isinstance(l3, dict):
            l3 = {}

        phase, phase_note = _phase_decision(l1, l2, l3, market_ret=market_ret)
        rows = _history_rows(history, code)
        phase_path = _phase_path(rows, phase, as_of)
        state: Dict[str, Any] = {
            "board_code": code,
            "board_name": str(_field(row, "name", "") or ""),
            "capital_phase": phase,
            "phase_note": phase_note,
            "phase_dwell_days": _phase_dwell_days(rows, phase),
            "phase_path": phase_path,
            "phase_transition": _phase_transition(phase_path, phase),
            "game_realization": _game_realization(rows, l1, l3),
            "layer1_flow": _sanitize_mapping(l1),
            "layer2_game": _sanitize_mapping(l2),
            "layer3_netflow": _sanitize_mapping(l3),
            "semantic_card": "",
        }
        state["semantic_card"] = build_semantic_card(state)
        states[code] = state
    return states


# --------------------------------------------------------------------------- #
# 持仓告警
# --------------------------------------------------------------------------- #
def _iter_positions(holdings: Any) -> List[Any]:
    """兼容 dict / 对象 / list 三种持仓载体。"""
    if holdings is None:
        return []
    if hasattr(holdings, "positions"):
        return list(getattr(holdings, "positions") or [])
    if isinstance(holdings, dict):
        positions = holdings.get("positions")
        if positions is None:
            positions = []
            for account in holdings.get("accounts") or []:
                positions.extend(_raw_field(account, "positions", []) or [])
        return list(positions or [])
    if isinstance(holdings, (list, tuple)):
        return list(holdings)
    return []


def _position_symbol(pos: Any) -> str:
    symbol = str(
        _raw_field(pos, "symbol")
        or _raw_field(pos, "code")
        or _raw_field(pos, "stock_code")
        or ""
    ).strip()
    if not symbol:
        return ""
    return symbol.split(".")[0].upper()


def _normalize_board_codes(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw: Iterable[Any] = [value]
    elif isinstance(value, (list, tuple, set)):
        raw = value
    else:
        return []
    codes = {
        str(item).strip()
        for item in raw
        if item is not None and str(item).strip()
    }
    return sorted(codes)


def _match_boards_by_name(
    sector_name: str,
    universe: Dict[str, Dict[str, Any]],
) -> List[str]:
    """把持仓板块名归一化后与 universe 板块名精确/别名匹配。"""
    if not sector_name or not universe:
        return []
    target = normalize_sector_name(sector_name)
    variants = sector_name_variants(sector_name) | {target}

    exact: List[str] = []
    alias: List[str] = []
    for raw_code, row in sorted(universe.items(), key=lambda item: str(item[0])):
        code = str(raw_code)
        uname = str(_field(row or {}, "name", "") or "").strip()
        if not uname:
            continue
        if uname == sector_name or uname == target:
            exact.append(code)
            continue
        if (
            normalize_sector_name(uname) == target
            or uname in variants
            or normalize_sector_name(uname) in variants
        ):
            alias.append(code)
    return exact or alias


def _resolve_board_codes(
    pos: Any,
    supply_stock: Optional[Dict[str, Any]],
    universe: Dict[str, Dict[str, Any]],
) -> List[str]:
    codes = _normalize_board_codes(
        _raw_field(supply_stock, "board_codes") if supply_stock else None
    )
    if not codes:
        codes = _normalize_board_codes(
            _raw_field(pos, "board_codes") or _raw_field(pos, "board_code")
        )
    if codes:
        return codes
    sector_name = str(
        _raw_field(pos, "sector_name")
        or _raw_field(pos, "sector")
        or _raw_field(pos, "board_name")
        or ""
    ).strip()
    return _match_boards_by_name(sector_name, universe)


def _discount_to_percent(value: Any) -> Optional[float]:
    """把大宗折价统一成百分数（-5.2 或 -0.052 均可）。

    与 ``position_game`` 同口径：绝对值 <= 1 视为小数比例。
    """
    discount = _finite(value)
    if discount is None:
        return None
    if abs(discount) <= 1.0:
        return discount * 100.0
    return discount


def _severity_for_trigger(trigger: str, magnitude: Optional[float]) -> str:
    if trigger == "block_trade_discount":
        return "high" if magnitude is not None and magnitude <= -8.0 else "warn"
    if trigger == "inst_net_sell":
        return "high" if magnitude is not None and magnitude <= -2.0 else "warn"
    return "warn"


def _alert(
    symbol: str,
    name: str,
    board_code: str,
    board_name: str,
    trigger: str,
    severity: str,
    detail: str,
) -> Dict[str, Any]:
    return {
        "symbol": symbol,
        "name": name or "",
        "board_code": board_code or "",
        "board_name": board_name or "",
        "trigger": trigger,
        "severity": severity,
        "detail": detail,
    }


def build_holdings_alerts(
    holdings: Any,
    states: Dict[str, Dict[str, Any]],
    *,
    universe: Optional[Dict[str, Dict[str, Any]]] = None,
    supply: Optional[Dict[str, Any]] = None,
    position: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """持仓资金告警；按 ``(symbol, trigger)`` 去重，确定性排序输出。"""
    states = states or {}
    universe = universe or {}
    supply_stocks = (supply or {}).get("stocks") or {}
    position_stocks = (position or {}).get("stocks") or {}

    alerts: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def _emit(alert: Dict[str, Any]) -> None:
        key = (alert["symbol"], alert["trigger"])
        if key not in alerts:
            alerts[key] = alert

    for pos in _iter_positions(holdings):
        symbol = _position_symbol(pos)
        if not symbol:
            continue

        supply_stock = supply_stocks.get(symbol)
        if not isinstance(supply_stock, dict):
            supply_stock = None

        name = str(_raw_field(pos, "name") or "").strip()
        if not name and supply_stock:
            name = str(supply_stock.get("name") or "").strip()

        board_codes = _resolve_board_codes(pos, supply_stock, universe)

        # --- 板块级：退潮 / 派发背离 ---
        for board_code in board_codes:
            state = states.get(board_code)
            if state is None:
                continue
            board_name = str(_field(state, "board_name", "") or "")
            if not board_name:
                board_name = str(
                    _field(universe.get(board_code) or {}, "name", "") or ""
                )
            phase = str(_field(state, "capital_phase", "") or "")
            layer3 = _field(state, "layer3_netflow", {}) or {}
            divergence = str(_field(layer3, "divergence_tag", "") or "")

            if phase == "fading":
                _emit(
                    _alert(
                        symbol,
                        name,
                        board_code,
                        board_name,
                        "board_fading",
                        _severity_for_trigger("board_fading", None),
                        f"所属板块[{board_name or board_code}]进入资金退潮阶段",
                    )
                )
            if divergence == "distributing":
                _emit(
                    _alert(
                        symbol,
                        name,
                        board_code,
                        board_name,
                        "distributing_divergence",
                        _severity_for_trigger("distributing_divergence", None),
                        f"所属板块[{board_name or board_code}]出现拉高派发背离",
                    )
                )

        stock_row = position_stocks.get(symbol)
        if not isinstance(stock_row, dict):
            stock_row = None
        primary_board = board_codes[0] if board_codes else ""
        primary_name = ""
        if primary_board:
            primary_state = states.get(primary_board)
            primary_name = str(
                _field(primary_state, "board_name", "")
                or _field(universe.get(primary_board) or {}, "name", "")
                or ""
            )

        # --- 个股级：大宗高折价减持（金额 > 0，折价 <= -5%）---
        block_trade = _raw_field(stock_row, "block_trade") if stock_row else None
        if block_trade is not None:
            amount = _finite(_raw_field(block_trade, "amount"))
            discount_pct = _discount_to_percent(_raw_field(block_trade, "discount"))
            if (
                amount is not None
                and amount > 0
                and discount_pct is not None
                and discount_pct <= -5.0
            ):
                _emit(
                    _alert(
                        symbol,
                        name,
                        primary_board,
                        primary_name,
                        "block_trade_discount",
                        _severity_for_trigger("block_trade_discount", discount_pct),
                        f"大宗交易折价{discount_pct:.1f}%，成交{amount:.2f}亿元",
                    )
                )

        # --- 个股级：机构大额净卖（净额 <= -0.5 亿且卖出席位多于买入）---
        institution = _raw_field(stock_row, "institution") if stock_row else None
        if institution is not None:
            net = _finite(_raw_field(institution, "net"))
            buy_seats = _finite_int(_raw_field(institution, "buy_seats"))
            sell_seats = _finite_int(_raw_field(institution, "sell_seats"))
            if (
                net is not None
                and net <= -0.5
                and buy_seats is not None
                and sell_seats is not None
                and sell_seats > buy_seats
            ):
                _emit(
                    _alert(
                        symbol,
                        name,
                        primary_board,
                        primary_name,
                        "inst_net_sell",
                        _severity_for_trigger("inst_net_sell", net),
                        f"龙虎榜机构净卖{net:.2f}亿元，卖出席位{sell_seats}多于买入{buy_seats}",
                    )
                )

    return [alerts[key] for key in sorted(alerts.keys())]
