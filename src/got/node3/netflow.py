# -*- coding: utf-8 -*-
"""Layer 3：同花顺板块真实净流交叉验证（零 LLM、零 IO）。

把「同花顺行业/概念即时净流」映射到 Node 2 的 314 个 ``board_code``，并与
Layer 1 的成交占比合成规模无关的 ``flow_ratio``，输出价资背离标签
``divergence_tag``。源缺失、名称映射失败或行数门禁未通过时逐板块显式降级
（``capital_flow_missing`` / ``zscore_blocked`` / ``warmup``），绝不抛错。

单位约定：
- ``sector_flow`` 值为亿元（与 ``capital_flow_metrics`` 输出一致）；
- ``market_amount_total`` 为元；``board_amount_yi`` 与 ``flow_ratio`` 均为亿元口径。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, Optional

from src.got.board_aliases import normalize_sector_name, sector_name_variants

# LAYER3 输出键（下游按此契约消费，顺序固定）
LAYER3_KEYS = (
    "capital_flow_missing",
    "warmup",
    "flow_ratio",
    "inflow_breadth",
    "zscore_20d",
    "zscore_20d_n",
    "streak_days",
    "divergence_tag",
    "mapped_sector_name",
    "flow_source",
    "board_amount_yi",
    "zscore_blocked",
)

ZSCORE_MIN_OBS = 5          # 历史自算 z-score 的最少观测数（含当日）
# z-score 基准最多取最近 20 个干净历史观测（+ 当日 = 最多 21 个观测）。
ZSCORE_HISTORY_DAYS = 20
FLOW_SOURCE_THS = "ths_sector"
FLOW_SOURCE_MISSING = "missing"


# =============================================================================
# 基础工具（NaN/Infinity 一律收敛为 None）
# =============================================================================

def _as_float(value: Any) -> Optional[float]:
    """宽松转 float；布尔/非数值/NaN/Infinity → None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _as_int(value: Any) -> Optional[int]:
    number = _as_float(value)
    if number is None:
        return None
    return int(round(number))


def _as_mapping(value: Any) -> Mapping:
    return value if isinstance(value, Mapping) else {}


def _gate_flag(gates: Any, key: str, default: bool) -> bool:
    """读取门禁标记：支持 dict / 带属性的对象。"""
    if gates is None:
        return default
    if isinstance(gates, Mapping):
        if key in gates:
            return bool(gates[key])
        return default
    if hasattr(gates, key):
        return bool(getattr(gates, key))
    return default


def _name_candidates(name: str) -> list[str]:
    """板块名的匹配候选（去重且保持稳定顺序）。"""
    ordered: list[str] = []

    def _push(value: str) -> None:
        text = str(value or "").strip()
        if text and text not in ordered:
            ordered.append(text)

    _push(name)
    _push(normalize_sector_name(name))
    for variant in sorted(sector_name_variants(name), key=str):
        _push(variant)
    for variant in list(ordered):
        _push(normalize_sector_name(variant))
    return ordered


def _build_name_index(rows: Mapping[str, Any]) -> dict[str, list[str]]:
    """归一化名 → 原始键列表（按键排序保证确定性）。"""
    index: dict[str, list[str]] = {}
    for raw_key in sorted(rows.keys(), key=str):
        normalized = normalize_sector_name(str(raw_key))
        index.setdefault(normalized, []).append(str(raw_key))
    return index


def _match_name(
    candidates: Sequence[str],
    rows: Mapping[str, Any],
    index: Mapping[str, list[str]],
) -> Optional[str]:
    """按候选顺序精确匹配，再按归一化名匹配；同组取最小原始键。"""
    for candidate in candidates:
        if candidate in rows:
            return candidate
    for candidate in candidates:
        hits = index.get(normalize_sector_name(candidate))
        if hits:
            return sorted(hits, key=str)[0]
    return None


def _slice_value(container: Mapping[str, Any], key: str) -> Any:
    value = container.get(key)
    if isinstance(value, Mapping):
        return value.get("net")
    return value


def _history_rows(history: Optional[Mapping[str, Any]], code: str) -> list[dict]:
    if not history:
        return []
    rows = history.get(code)
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, Mapping)]


def _clean_flow_ratios(rows: Sequence[Mapping]) -> list[float]:
    """升序历史中提取干净 ``flow_ratio``，最多保留最近 ``ZSCORE_HISTORY_DAYS`` 条。"""
    values: list[float] = []
    for row in rows:
        if not row.get("clean"):
            continue
        ratio = _as_float(row.get("flow_ratio"))
        if ratio is not None:
            values.append(ratio)
    if len(values) > ZSCORE_HISTORY_DAYS:
        values = values[-ZSCORE_HISTORY_DAYS:]
    return values


def _history_streak(rows: Sequence[Mapping], net: float) -> int:
    """以当日净额方向为锚，向前数连续为正的干净历史 ``flow_ratio`` 天数。"""
    if net <= 0:
        return 0
    streak = 1
    for row in reversed(list(rows)):
        if not row.get("clean"):
            break
        ratio = _as_float(row.get("flow_ratio"))
        if ratio is None or ratio <= 0:
            break
        streak += 1
    return streak


def _history_observations(
    rows: Sequence[Mapping], current_ratio: Optional[float]
) -> list[float]:
    """干净历史（≤20 条）+ 当日观测；总数最多 21。"""
    observations = _clean_flow_ratios(rows)
    if current_ratio is not None:
        observations.append(current_ratio)
    return observations


def _zscore_from_observations(
    observations: Sequence[float], current_ratio: Optional[float]
) -> Optional[float]:
    """对观测样本计算当日 z-score（ddof=1）；样本不足 5 或零方差返回 None。"""
    if current_ratio is None or len(observations) < ZSCORE_MIN_OBS:
        return None
    mean = sum(observations) / len(observations)
    variance = sum((value - mean) ** 2 for value in observations) / (
        len(observations) - 1
    )
    if variance <= 0:
        return None
    return round((current_ratio - mean) / math.sqrt(variance), 4)


def _history_zscore(rows: Sequence[Mapping], current_ratio: Optional[float]) -> Optional[float]:
    """干净历史 ``flow_ratio``（≤20 条）+ 当日观测的样本 z-score（ddof=1）。"""
    if current_ratio is None:
        return None
    return _zscore_from_observations(
        _history_observations(rows, current_ratio), current_ratio
    )


# =============================================================================
# 背离分类
# =============================================================================

def _divergence_tag(
    net: Optional[float],
    pct60: Optional[float],
    board_ret: Optional[float],
    zscore: Optional[float],
    streak: Optional[int],
) -> str:
    if net is None:
        return "missing"

    # 低位滞涨但真实净流持续为正：压盘吸筹
    if (
        pct60 is not None
        and pct60 < 0.5
        and net > 0
        and (board_ret is None or board_ret <= 0.01)
        and ((streak or 0) >= 2 or (zscore or 0) > 0.5)
    ):
        return "accumulating"

    # 高位且资金转弱：拉高派发
    if (
        pct60 is not None
        and pct60 >= 0.75
        and (board_ret is None or board_ret >= 0)
        and ((zscore is not None and zscore < 0) or net < 0)
    ):
        return "distributing"

    # 价资同向：零涨幅时仅净流入视为同向
    if board_ret is None or board_ret == 0:
        return "aligned" if net > 0 else "diverging"
    net_sign = 1 if net > 0 else (-1 if net < 0 else 0)
    ret_sign = 1 if board_ret > 0 else -1
    return "aligned" if net_sign == ret_sign else "diverging"


# =============================================================================
# 主入口
# =============================================================================

def build_layer3_netflow(
    universe: Mapping[str, dict],
    sector_flow: Optional[Mapping[str, Any]],
    *,
    sector_flow_metrics: Optional[Mapping[str, Any]] = None,
    layer1: Optional[Mapping[str, dict]] = None,
    gates: Any = None,
    history: Optional[Mapping[str, list[dict]]] = None,
    market_amount_total: Optional[float] = None,
) -> dict[str, dict]:
    """为 ``universe`` 中每个 board_code 构建 LAYER3 净流交叉验证块。

    Args:
        universe: ``{board_code: {"code","name","type","supply","today_change"}}``。
        sector_flow: 同花顺板块名 → 当日净额（亿元）。
        sector_flow_metrics: 板块名 → 指标行（可含 ``zscore_20d``/``streak_days``）。
        layer1: ``build_layer1_flow`` 输出（读取 ``amt_share``/``amt_share_pct_60d``/
            ``board_ret``）。
        gates: 行数完整性门禁，读取 ``concept_ok`` 与 ``zscore_blocked``。
        history: ``{board_code: [{date, flow_ratio, clean, ...}]}`` 升序历史。
        market_amount_total: 全市场当日成交额（元）。

    Returns:
        ``{board_code: {LAYER3_KEYS}}``，按 board_code 升序。
    """
    universe_rows = {str(key): value for key, value in universe.items()}
    flow_rows = _as_mapping(sector_flow)
    metric_rows = _as_mapping(sector_flow_metrics)
    layer1_rows = _as_mapping(layer1)
    market_total = _as_float(market_amount_total)

    flow_index = _build_name_index(flow_rows)
    metric_index = _build_name_index(metric_rows)

    concept_ok = _gate_flag(gates, "concept_ok", True)
    gate_blocked = _gate_flag(gates, "zscore_blocked", False)
    zscore_allowed = concept_ok and not gate_blocked
    effective_blocked = (not concept_ok) or gate_blocked

    result: dict[str, dict] = {}
    for code in sorted(universe_rows, key=str):
        board = _as_mapping(universe_rows.get(code))
        board_name = str(board.get("name") or "").strip()
        candidates = _name_candidates(board_name)

        layer1_row = _as_mapping(layer1_rows.get(code))
        supply_row = _as_mapping(board.get("supply"))

        # ---- 名称映射 + 当日净额 ----
        flow_key = _match_name(candidates, flow_rows, flow_index)
        net = _as_float(_slice_value(flow_rows, flow_key)) if flow_key is not None else None
        mapped_sector_name = flow_key

        # ---- 成交额基准 ----
        amt_share = _as_float(layer1_row.get("amt_share"))
        if amt_share is None:
            amt_share = _as_float(supply_row.get("turnover_share"))
        board_amount_yi: Optional[float] = None
        if amt_share is not None and market_total is not None and market_total > 0:
            board_amount_yi = round(amt_share * market_total / 1e8, 4)

        flow_ratio: Optional[float] = None
        if net is not None and board_amount_yi is not None and board_amount_yi > 0:
            flow_ratio = round(net / board_amount_yi, 4)

        # ---- z-score / 连续流入 ----
        zscore: Optional[float] = None
        zscore_n = 0
        streak: Optional[int] = None
        if net is not None:
            metric_key = _match_name(candidates, metric_rows, metric_index)
            metric_row = _as_mapping(metric_rows.get(metric_key)) if metric_key is not None else {}
            if metric_key is None and flow_key is not None:
                metric_row = _as_mapping(metric_rows.get(flow_key))

            if zscore_allowed:
                zscore = _as_float(metric_row.get("zscore_20d"))
                metric_streak = _as_int(metric_row.get("streak_days"))
                if metric_streak is not None:
                    streak = max(0, metric_streak)

                hist_rows = _history_rows(history, code)
                if zscore is None:
                    observations = _history_observations(hist_rows, flow_ratio)
                    zscore = _zscore_from_observations(observations, flow_ratio)
                    zscore_n = len(observations)
                else:
                    # 指标行来自旧多日链路，样本数优先用其自带元数据；缺失记 0
                    metric_n = _as_int(metric_row.get("zscore_20d_n"))
                    zscore_n = max(0, metric_n) if metric_n is not None else 0
                if streak is None:
                    streak = _history_streak(hist_rows, net)
            else:
                # 门禁未过：拒绝当日 z-score，连续天数仅用干净历史重算
                streak = _history_streak(_history_rows(history, code), net)

        # ---- 价格 / 位置 ----
        pct60 = _as_float(layer1_row.get("amt_share_pct_60d"))
        if pct60 is None:
            pct60 = _as_float(supply_row.get("turnover_share_pct60"))
        board_ret = _as_float(layer1_row.get("board_ret"))
        if board_ret is None:
            today_change = _as_float(board.get("today_change"))
            if today_change is not None:
                board_ret = today_change / 100.0

        result[code] = {
            "capital_flow_missing": net is None,
            "warmup": zscore is None,
            "flow_ratio": flow_ratio,
            "inflow_breadth": None,
            "zscore_20d": zscore,
            "zscore_20d_n": zscore_n,
            "streak_days": streak,
            "divergence_tag": _divergence_tag(net, pct60, board_ret, zscore, streak),
            "mapped_sector_name": mapped_sector_name,
            "flow_source": FLOW_SOURCE_THS if net is not None else FLOW_SOURCE_MISSING,
            "board_amount_yi": board_amount_yi,
            "zscore_blocked": effective_blocked,
        }

    return result
