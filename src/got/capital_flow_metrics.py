# -*- coding: utf-8 -*-
"""Node 3 板块资金流结构指标（零 LLM、零 IO）。

把「概念/行业即时资金流」从「净额一个数」扩成结构指标，并输出双版本基础分
（v1 旧口径 / v2 剔通道 + 资金宽度）。上游列缺失时逐项降级为 None，绝不抛错。

本模块只负责「流向」轴（位置/状态轴另轮独立落地）。

指标口径（金额单位 亿，其余无量纲）：
- ``net``          净额
- ``gross``        流入 + 流出（板块资金总量）
- ``flow_ratio``   net / gross ∈ [-1, 1]，规模无关的强弱，取代绝对净额排名
- ``participation`` inflow / gross ∈ [0, 1]，流入占总量比例
- ``per_stock``    net / 公司家数（亿/家）
- ``divergence``   pct_rank(net) − pct_rank(涨跌幅)，资金-价格背离

通道聚合项（融资融券/沪深股通等）不是真实板块，从**所有**输出中剔除，
名单见 ``src.got.board_filter.CAPITAL_CHANNEL_TERMS``。
"""

from __future__ import annotations

from typing import Any, Optional

import pandas as pd

from src.got.board_filter import CAPITAL_CHANNEL_TERMS
from src.got.indicators import clip

# =============================================================================
# 常量（评分口径唯一真源，capital_analysis 不再自带一份）
# =============================================================================

CONCEPT_TOP_N = 20          # 概念板块取净额 Top N 均值
INDUSTRY_TOP_N = 10         # 行业板块取净额 Top N 均值
CONCEPT_WEIGHT = 0.65       # 概念在 sector_flow 基础分中的权重
INDUSTRY_WEIGHT = 0.35      # 行业权重
CONCEPT_SCALE = 200.0       # 归一化：概念均值 200 亿 → +1
INDUSTRY_SCALE = 100.0      # 归一化：行业均值 100 亿 → +1
BREADTH_ADJ_SCALE = 0.2     # v2 资金宽度微调：宽度偏离 0.5 每 1.0 → ±0.2

TOP_CONCEPT_ROWS = 5        # top_concepts 展示条数
TOP_INDUSTRY_ROWS = 3       # top_industries 展示条数

# 列名候选（按优先级子串匹配）
NAME_COLUMNS = ["行业", "板块名称", "名称"]
NET_COLUMNS = ["净额", "净流"]
INFLOW_COLUMNS = ["流入资金", "流入"]
OUTFLOW_COLUMNS = ["流出资金", "流出"]
COMPANY_COLUMNS = ["公司家数"]
# 「行业-涨跌幅」必须排在「涨跌幅」前：后者是「领涨股-涨跌幅」的子串
CHANGE_COLUMNS = ["行业-涨跌幅", "涨跌幅"]

DIVERGENCE_MIN_SAMPLE = 3   # 截面百分位最少样本数


# =============================================================================
# 工具函数
# =============================================================================

def _find_column(df: pd.DataFrame, candidates: list[str]) -> Optional[str]:
    """在 DataFrame 列名中匹配：先精确同名，再退化为子串模糊匹配。"""
    columns = list(df.columns)
    for candidate in candidates:
        for col in columns:
            if str(col) == candidate:
                return col
    for col in columns:
        col_text = str(col)
        for candidate in candidates:
            if candidate in col_text:
                return col
    return None


def _as_float(value: Any) -> Optional[float]:
    """宽松转 float；NaN/NA/非数值 → None。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number


def is_capital_channel(name: str) -> bool:
    """精确名，或去掉尾部「概念」后的名字命中通道聚合项。"""
    text = (name or "").strip()
    if not text:
        return False
    if text in CAPITAL_CHANNEL_TERMS:
        return True
    if text.endswith("概念") and text[:-len("概念")] in CAPITAL_CHANNEL_TERMS:
        return True
    return False


def _int_or_none(value: Optional[float]) -> Optional[int]:
    """家数等计数字段转 int（NaN/缺失去掉小数尾巴）；None → None。"""
    if value is None:
        return None
    return int(round(value))


def _pct_rank_map(values: dict[str, float]) -> dict[str, float]:
    """``count(v <= x) / n`` 截面百分位；样本不足 ``DIVERGENCE_MIN_SAMPLE`` 返回空。"""
    if len(values) < DIVERGENCE_MIN_SAMPLE:
        return {}
    pool = list(values.values())
    n = len(pool)
    return {name: sum(1 for x in pool if x <= value) / n for name, value in values.items()}


def _extract_rows(df: Any, source: str) -> list[dict]:
    """DataFrame → 行字典列表（净额缺失的行丢弃）。"""
    if not isinstance(df, pd.DataFrame) or df.empty:
        return []
    name_col = _find_column(df, NAME_COLUMNS)
    net_col = _find_column(df, NET_COLUMNS)
    if name_col is None or net_col is None:
        return []

    inflow_col = _find_column(df, INFLOW_COLUMNS)
    outflow_col = _find_column(df, OUTFLOW_COLUMNS)
    company_col = _find_column(df, COMPANY_COLUMNS)
    change_col = _find_column(df, CHANGE_COLUMNS)

    def _series(col: Optional[str]) -> list:
        if col is None:
            return [None] * len(df)
        return pd.to_numeric(df[col], errors="coerce").tolist()

    rows: list[dict] = []
    for name, net, inflow, outflow, companies, change_pct in zip(
        df[name_col].tolist(),
        _series(net_col),
        _series(inflow_col),
        _series(outflow_col),
        _series(company_col),
        _series(change_col),
    ):
        text = str(name).strip()
        if not text or text.lower() == "nan":
            continue
        net_f = _as_float(net)
        if net_f is None:
            continue
        inflow_f = _as_float(inflow)
        outflow_f = _as_float(outflow)
        gross = (
            round(inflow_f + outflow_f, 4)
            if inflow_f is not None and outflow_f is not None
            else None
        )
        rows.append({
            "name": text,
            "net": net_f,
            "inflow": inflow_f,
            "outflow": outflow_f,
            "gross": gross,
            "companies": _as_float(companies),
            "change_pct": _as_float(change_pct),
            "source": source,
        })
    return rows


def _merge_rank(row: dict) -> tuple[int, float]:
    """同名板块归并优先级：有 gross 按 gross 大者，双 None 按 |net| 大者。"""
    gross = row.get("gross")
    if gross is not None:
        return (1, gross)
    return (0, abs(row.get("net") or 0.0))


def _side_score(rows: list[dict], top_n: int, scale: float) -> Optional[float]:
    """单侧基础分：Top N 净额均值 / scale，裁剪到 [-1, 1]。"""
    if not rows:
        return None
    nets = sorted((r["net"] for r in rows), reverse=True)[:top_n]
    if not nets:
        return None
    return clip(sum(nets) / len(nets) / scale, -1.0, 1.0)


def _combine_scores(
    concept_rows: list[dict],
    industry_rows: list[dict],
    breadth_adj: float = 0.0,
) -> Optional[float]:
    """概念/行业加权合并（单侧缺失时权重归一化），再叠加资金宽度微调。"""
    sides = [
        (_side_score(concept_rows, CONCEPT_TOP_N, CONCEPT_SCALE), CONCEPT_WEIGHT),
        (_side_score(industry_rows, INDUSTRY_TOP_N, INDUSTRY_SCALE), INDUSTRY_WEIGHT),
    ]
    available = [(score, weight) for score, weight in sides if score is not None]
    if not available:
        return None
    total_weight = sum(weight for _, weight in available)
    blended = sum(score * weight / total_weight for score, weight in available)
    return clip(blended + breadth_adj, -1.0, 1.0)


def _top_labels(rows: list[dict], limit: int) -> list[str]:
    ordered = sorted(rows, key=lambda r: r["net"], reverse=True)[:limit]
    return [f"{r['name']}({r['net']:.1f}亿)" for r in ordered]


# =============================================================================
# 主入口
# =============================================================================

def compute_flow_block(
    concept_df: Any,
    industry_df: Any,
) -> Optional[dict]:
    """概念/行业即时资金流 → 结构化指标 + 双版本基础分。

    Returns:
        None（两表皆无可用行）或 dict：
        ``{sector_flow_all, sector_flow_metrics, market_flow, channels_excluded,
        top_concepts, top_industries, score_v1, score_v2}``
    """
    concept_rows = _extract_rows(concept_df, "concept")
    industry_rows = _extract_rows(industry_df, "industry")
    if not concept_rows and not industry_rows:
        return None

    # 通道/杠杆聚合项：不进板块排名/方位（sector_flow_all/metrics/top 全剔），
    # 但作为「资金类型总量」保留读数（融资融券=杠杆盘、沪深股通=北向通道）。
    channel_rows: dict[str, dict] = {}
    for row in concept_rows + industry_rows:
        if not is_capital_channel(row["name"]):
            continue
        prev = channel_rows.get(row["name"])
        if prev is None or _merge_rank(row) > _merge_rank(prev):
            channel_rows[row["name"]] = row
    channels_excluded = sorted(channel_rows)

    # 同名概念/行业归并（冲突罕见：记录 source 供核对）
    merged: dict[str, dict] = {}
    for row in concept_rows + industry_rows:
        if is_capital_channel(row["name"]):
            continue
        prev = merged.get(row["name"])
        if prev is None or _merge_rank(row) > _merge_rank(prev):
            merged[row["name"]] = row

    sector_flow_all = {name: round(row["net"], 2) for name, row in merged.items()}
    net_ranks = _pct_rank_map({name: row["net"] for name, row in merged.items()})
    change_values = {
        name: row["change_pct"]
        for name, row in merged.items()
        if row["change_pct"] is not None
    }
    change_ranks = _pct_rank_map(change_values)

    sector_flow_metrics: dict[str, dict] = {}
    for name, row in merged.items():
        net = row["net"]
        gross = row["gross"]
        companies = row["companies"]
        divergence = None
        if name in net_ranks and name in change_ranks:
            divergence = round(net_ranks[name] - change_ranks[name], 4)
        sector_flow_metrics[name] = {
            "net": round(net, 2),
            "gross": round(gross, 2) if gross is not None else None,
            "flow_ratio": net / gross if gross is not None and gross > 0 else None,
            "participation": (
                row["inflow"] / gross
                if gross is not None and gross > 0 and row["inflow"] is not None
                else None
            ),
            "per_stock": round(net / companies, 4) if companies is not None and companies > 0 else None,
            "change_pct": row["change_pct"],
            "divergence": divergence,
            "source": row["source"],
        }

    boards = len(sector_flow_all)
    positive = sum(1 for net in sector_flow_all.values() if net > 0)
    breadth = round(positive / boards, 4) if boards else 0.0
    total_net = round(sum(row["net"] for row in merged.values()), 2)
    gross_values = [row["gross"] for row in merged.values() if row["gross"] is not None]
    total_gross = round(sum(gross_values), 2) if gross_values else None
    market_flow = {
        "boards": boards,
        "breadth": breadth,
        "total_net": total_net,
        "total_gross": total_gross,
        "net_to_gross": round(total_net / total_gross, 4) if total_gross else None,
        # 资金类型总量（与板块方位正交）：通道聚合项读数，供「杠杆/北向今天净进出了多少」直接引用。
        # 不计入 total_net / breadth / 任何板块排名。
        "channels": {
            name: {
                "net": round(row["net"], 2),
                "gross": round(row["gross"], 2) if row["gross"] is not None else None,
                "companies": _int_or_none(row["companies"]),
                "change_pct": row["change_pct"],
                "source": row["source"],
            }
            for name, row in channel_rows.items()
        },
    }

    concept_boards = [r for r in merged.values() if r["source"] == "concept"]
    industry_boards = [r for r in merged.values() if r["source"] == "industry"]

    breadth_adj = BREADTH_ADJ_SCALE * (breadth - 0.5)
    score_v2 = _combine_scores(concept_boards, industry_boards, breadth_adj)
    # v1 旧口径：含通道项、无跨表归并、无资金宽度
    score_v1 = _combine_scores(concept_rows, industry_rows, 0.0)

    return {
        "sector_flow_all": sector_flow_all,
        "sector_flow_metrics": sector_flow_metrics,
        "market_flow": market_flow,
        "channels_excluded": channels_excluded,
        "top_concepts": _top_labels(concept_boards, TOP_CONCEPT_ROWS),
        "top_industries": _top_labels(industry_boards, TOP_INDUSTRY_ROWS),
        "score_v1": round(score_v1, 4) if score_v1 is not None else None,
        "score_v2": round(score_v2, 4) if score_v2 is not None else None,
    }
