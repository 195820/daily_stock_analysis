# -*- coding: utf-8 -*-
"""Node 3 v2.0 Layer 1：成交份额迁移与板块内部结构（零 LLM / 零网络）。

本模块只消费三份只读供数：
- Node 2 ``SectorContext``（314 个定稿 ``board_code`` + 特征行 + 防御供数）；
- ``defensive_supply`` 快照（个股 + 板块 + 宏观成交额）；
- ``data/got_daily/YYYYMMDD/capital.json`` 归档（跨日份额 / 龙头 / 两融 / 流向）。

输出严格以 Node 2 的 ``board_code`` 为主键，绝不新增板块名或代码。所有非有限值
（NaN / Infinity）归一为 ``None``，JSON 可安全落盘。确定性排序，便于回归。
"""

from __future__ import annotations

import json
import math
from datetime import date
from pathlib import Path
from statistics import median
from typing import Any, Iterable, Mapping, Optional, Sequence

from src.got import persistence

__all__ = [
    "V2_HISTORY_DAYS",
    "resolve_board_universe",
    "load_board_state_history",
    "build_layer1_flow",
    "build_migration_summary",
]

# Node 3 v2.0 跨日历史窗口：z-score 需要最多 20 个干净历史观测（+ 当日），
# 额外缓冲 10 天用于容忍 THS 残缺 / 降级日；v2 调用点必须显式传入
# ``days=V2_HISTORY_DAYS``（``load_board_state_history`` 默认 6 仅保留给旧调用/测试）。
V2_HISTORY_DAYS = 30

# 定稿分级为「行业/概念」之外的类型（如 style）不进入回退 universe。
_UNIVERSE_TYPES = {"industry_t", "concept"}

# 归档降级状态：这些状态下的跨日读数不参与 delta / 龙头连续性。
_DIRTY_STATUSES = {"degraded_industry_only", "degraded_concept_only"}

# 风格关键词（仅用于名称归类，不产生新板块）。
_STYLE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "科技成长": (
        "科技", "半导体", "芯片", "软件", "计算机", "通信", "电子", "人工智能",
        "机器人", "算力", "数据", "互联网", "游戏", "传媒", "军工", "创新药",
    ),
    "顺周期": (
        "银行", "券商", "保险", "地产", "房地产", "建材", "有色", "煤炭", "钢铁",
        "化工", "石油", "机械", "交运", "航空", "水泥", "资源", "航运",
    ),
    "防御红利": (
        "电力", "公用", "水务", "高速", "红利", "白酒", "食品", "饮料", "医药",
        "农业", "黄金",
    ),
}


# --------------------------------------------------------------------------- #
# 基础取值 / 清洗工具
# --------------------------------------------------------------------------- #
def _finite(value: Any) -> Optional[float]:
    """转 float；None / bool / NaN / Infinity / 不可解析 -> None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _round(value: Any, digits: int = 6) -> Optional[float]:
    """有限值四舍五入；非有限值 -> None。-0.0 归一为 0.0。"""
    number = _finite(value)
    if number is None:
        return None
    out = round(number, digits)
    return 0.0 if out == 0.0 else out


def _get(obj: Any, key: str, default: Any = None) -> Any:
    """同时兼容 dict / Pydantic 对象 / SimpleNamespace 的字段读取。"""
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        value = obj.get(key, default)
    else:
        value = getattr(obj, key, default)
    return default if value is None else value


def _raw_get(obj: Any, key: str, default: Any = None) -> Any:
    """字段读取，保留 None。"""
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _mapping(value: Any) -> Mapping[str, Any]:
    """非 Mapping 一律视为空表，避免上游脏数据炸链。"""
    return value if isinstance(value, Mapping) else {}


def _clip(value: float, low: float, high: float) -> float:
    return min(max(value, low), high)


def _mean(values: Sequence[float]) -> Optional[float]:
    if not values:
        return None
    return sum(values) / float(len(values))


def _median(values: Sequence[float]) -> Optional[float]:
    if not values:
        return None
    return float(median(values))


def _sort_rows(rows: Iterable[Any]) -> list[Any]:
    """按 date 升序，缺失日期视为最旧；非 Mapping 行丢弃。"""
    clean = [row for row in rows if isinstance(row, Mapping)]
    return sorted(clean, key=lambda row: str(row.get("date") or ""))


# --------------------------------------------------------------------------- #
# Universe 解析
# --------------------------------------------------------------------------- #
def _tier_universe_from_supply(
    sectors: Mapping[str, Any],
    stocks: Mapping[str, Any],
    as_of: Any = None,
) -> Optional[set[str]]:
    """tiers 缺失时，用 Node 2 定稿分级报告恢复 314 有效板块词表。

    仅在供数同时具备 sectors / stocks 时尝试；本地成分表或 tdxhy 缺失、
    报告为空、依赖导入失败等任何异常都返回 None，由调用方保持旧的
    supply 类型回退，绝不因分级旁路失败清空 universe。

    ``as_of`` 透传给 ``load_tier_metadata``：PIT 优先，缺失回退 replay 并打标。
    """
    if not sectors or not stocks:
        return None
    try:
        from src.got.node2 import sector_tiers as tier_mod

        metadata = tier_mod.load_tier_metadata(as_of=as_of)
        report = tier_mod.build_sector_tier_report(
            sectors,
            stocks,
            metadata.members,
            metadata.leaf_codes,
            metadata_source=metadata.source,
            as_of=metadata.as_of,
        )
        report_tiers = getattr(report, "tiers", None)
        if not isinstance(report_tiers, Mapping) or not report_tiers:
            return None
        return {str(code) for code in report_tiers}
    except Exception:  # noqa: BLE001 — 分级旁路失败必须回退旧口径，不击穿 Node 3
        return None


def resolve_board_universe(
    sector_context: Any,
    supply: Optional[Mapping[str, Any]],
) -> dict[str, dict]:
    """把 Node 2 板块宇宙与供给快照合并为 Layer 1/2/3 的唯一入参。

    优先级：
    1. ``sector_context.sector_tiers`` 的全部 key（314 定稿分级，包括无供数板块）；
    2. tiers 为空时，优先用 Node 2 ``build_sector_tier_report`` 从 supply 重建
       314 有效词表（排除父级/风格 meta；元数据经 ``load_tier_metadata``
       按 ``supply['as_of']`` 走 PIT 优先/回退打标）；
    3. 分级不可用（导入/文件失败或空报告）时，回退到 supply ``sectors`` 中
       type ∈ {industry_t, concept} 的板块；
    4. ``sector_context.features`` 按 ``code`` 合并名称与今日涨跌幅。

    返回 ``{code: {"code","name","type","supply","today_change"}}``，按 code 升序。
    """
    supply_map = _mapping(supply)
    sectors = _mapping(supply_map.get("sectors"))
    stocks = _mapping(supply_map.get("stocks"))
    tiers = _mapping(_raw_get(sector_context, "sector_tiers", {}))

    feature_map: dict[str, Any] = {}
    for feature in _raw_get(sector_context, "features", []) or []:
        code = str(_get(feature, "code", "") or "").strip()
        if code and code not in feature_map:
            feature_map[code] = feature

    if tiers:
        codes = {str(code) for code in tiers if str(code or "").strip()}
    else:
        codes = _tier_universe_from_supply(
            sectors, stocks, supply_map.get("as_of")
        ) or set()
        if not codes:
            codes = {
                str(code)
                for code, row in sectors.items()
                if str(_get(row, "type", "") or "").strip().lower() in _UNIVERSE_TYPES
            }

    universe: dict[str, dict] = {}
    for code in sorted(codes):
        row = _mapping(sectors.get(code))
        feature = feature_map.get(code)
        feature_name = str(_get(feature, "name", "") or "").strip()
        row_name = str(_get(row, "name", "") or "").strip()
        name = feature_name or row_name or code
        board_type = str(_get(row, "type", "") or "").strip() or "unknown"
        today_change = _finite(_raw_get(feature, "today_change"))
        universe[code] = {
            "code": code,
            "name": name,
            "type": board_type,
            "supply": dict(row) if row else None,
            "today_change": today_change,
        }
    return universe


# --------------------------------------------------------------------------- #
# 跨日归档读取
# --------------------------------------------------------------------------- #
def _load_json(path: Path) -> Optional[dict]:
    """单文件 JSON 读取；缺失/损坏一律 None（不阻断整套归档）。"""
    if not path.is_file():
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError, TypeError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _payload_date(payload: Mapping[str, Any]) -> Optional[str]:
    """从 payload 的日期字段兜底提取 YYYYMMDD（显式目录名非日期时）。"""
    for key in ("as_of", "date", "trade_date", "run_date"):
        raw = payload.get(key)
        if raw is None:
            continue
        digits = "".join(ch for ch in str(raw) if ch.isdigit())
        if len(digits) >= 8:
            return digits[:8]
    return None


def load_board_state_history(
    codes: Iterable[str],
    *,
    days: int = 6,
    archive_dir: Optional[str | Path] = None,
) -> dict[str, list[dict]]:
    """读取逐日 ``capital.json`` 的 ``board_capital_state``，构造跨日序列。

    - 默认 ``days=6`` 仅兼容旧调用；Node 3 v2.0 调用点须显式传
      ``days=V2_HISTORY_DAYS`` 以获得 20 观测 z-score 所需的多周窗口；
    - 默认用 ``persistence.list_archive_dirs(reverse=True, before=today)``；
    - ``archive_dir`` 可为日期目录，也可为日期目录的父目录（测试/回放用）；显式
      传入时按目录内容全量扫描，不再叠加 ``before`` 截断；
    - 缺失文件、``status == "failed"``、无 ``board_capital_state`` 的日期跳过；
    - ``clean=False`` 当 ``data_quality_metrics.zscore_blocked`` 或状态属于
      ``degraded_industry_only`` / ``degraded_concept_only``；
    - 每个请求 code 保留最后 ``days`` 条，日期升序；无数据返回空列表。
    """
    requested = sorted({str(code) for code in (codes or []) if str(code or "").strip()})
    empty: dict[str, list[dict]] = {code: [] for code in requested}
    if not requested or days <= 0:
        return empty

    if archive_dir is not None:
        root = Path(archive_dir)
        if (root / "capital.json").is_file():
            dirs = [root]
        else:
            # 显式目录视为调用方给定的回放/测试窗口，不再叠加 before 截断。
            dirs = persistence.list_archive_dirs(reverse=True, base_dir=root)
    else:
        dirs = persistence.list_archive_dirs(reverse=True, before=date.today())

    buckets: dict[str, list[dict]] = {code: [] for code in requested}
    for date_dir in dirs:
        payload = _load_json(date_dir / "capital.json")
        if payload is None:
            continue
        status = str(payload.get("status") or "").strip()
        if status == "failed":
            continue
        states = payload.get("board_capital_state")
        if not isinstance(states, Mapping):
            continue

        date_str = date_dir.name if (
            len(date_dir.name) == 8 and date_dir.name.isdigit()
        ) else _payload_date(payload)
        if not date_str:
            continue

        blocked = bool(
            _mapping(payload.get("data_quality_metrics")).get("zscore_blocked")
        )
        clean = not (blocked or status in _DIRTY_STATUSES)

        for code in requested:
            state = states.get(code)
            if not isinstance(state, Mapping):
                continue
            layer1 = _mapping(state.get("layer1_flow"))
            layer2 = _mapping(state.get("layer2_game"))
            layer3 = _mapping(state.get("layer3_netflow"))
            raw_phase = state.get("capital_phase")
            capital_phase = (
                str(raw_phase).strip()
                if raw_phase not in (None, "") and str(raw_phase).strip()
                else None
            )
            raw_game_tag = layer2.get("position_game_tag")
            position_game_tag = (
                str(raw_game_tag).strip()
                if raw_game_tag not in (None, "") and str(raw_game_tag).strip()
                else None
            )
            buckets[code].append(
                {
                    "date": date_str,
                    "amt_share": _finite(layer1.get("amt_share")),
                    "leader_code": (
                        str(layer1.get("leader_code"))
                        if layer1.get("leader_code") not in (None, "")
                        else None
                    ),
                    "leader_ret": _finite(layer1.get("leader_ret")),
                    "margin_balance": _finite(layer2.get("margin_balance")),
                    "flow_ratio": _finite(layer3.get("flow_ratio")),
                    "capital_phase": capital_phase,
                    "position_game_tag": position_game_tag,
                    "clean": bool(clean),
                }
            )

    result: dict[str, list[dict]] = {}
    for code in requested:
        rows = _sort_rows(buckets[code])
        result[code] = rows[-days:]
    return result


# --------------------------------------------------------------------------- #
# Layer 1：成交份额迁移 + 板块内部结构
# --------------------------------------------------------------------------- #
def _members_index(stocks: Mapping[str, Any]) -> dict[str, list[Mapping[str, Any]]]:
    """供数个股 → ``{board_code: [stock_row, ...]}``（按个股代码升序；零名称匹配）。"""
    index: dict[str, list[Mapping[str, Any]]] = {}
    for stock_code in sorted(stocks):
        row = stocks.get(stock_code)
        if not isinstance(row, Mapping):
            continue
        board_codes = row.get("board_codes") or []
        if isinstance(board_codes, str):
            board_codes = [board_codes]
        elif not isinstance(board_codes, (list, tuple, set)):
            board_codes = [board_codes]
        for board_code in dict.fromkeys(str(item) for item in board_codes):
            if board_code:
                index.setdefault(board_code, []).append(row)
    return index


def _healthy_members(members: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [
        row
        for row in members
        if bool(row.get("is_healthy_tradeable")) and not bool(row.get("is_suspended"))
    ]


def _leader(
    healthy: Sequence[Mapping[str, Any]],
) -> tuple[Optional[str], Optional[float], Optional[float]]:
    """成交额最大的健康成员 → (code, 今日收益, 20 日均额)。"""
    candidates = []
    for row in healthy:
        ret = _finite(row.get("ret_1330"))
        if ret is None:
            continue
        candidates.append(
            (
                _finite(row.get("avg_amt_20d")) or 0.0,
                str(row.get("code") or ""),
                ret,
            )
        )
    if not candidates:
        return None, None, None
    candidates.sort(key=lambda item: (-item[0], item[1]))
    avg_amt, stock_code, ret = candidates[0]
    return stock_code or None, ret, avg_amt if avg_amt else None


def _ex_top2_median(
    rets: Sequence[float],
    ranked: Sequence[tuple[float, float, str]],
) -> Optional[float]:
    """剔除成交额/涨幅最高的两只后，剩余成员收益中位数。"""
    if len(rets) < 3:
        return None
    return _median([item[1] for item in ranked[2:]])


def _delta_from_history(
    current: Optional[float],
    rows: Sequence[Mapping[str, Any]],
    window: int,
) -> Optional[float]:
    if current is None:
        return None
    values = [
        value
        for value in (_finite(row.get("amt_share")) for row in rows)
        if value is not None
    ][-window:]
    if not values:
        return None
    base = _mean(values)
    if base is None:
        return None
    return current - base


def _pv_score(
    amt_ratio: Optional[float],
    board_ret: Optional[float],
) -> tuple[Optional[float], Optional[str]]:
    """价量确认分与标签（公式见 docs/got plan；缺失项按中性 0 处理）。

    价格缺失时只允许成交量单边读数，标签固定 ``missing_price``：
    无价格项不得成立 ``aligned``（更不得 downstream 成立 ``confirming``）。
    """
    if amt_ratio is None and board_ret is None:
        return None, None

    volume_term = 0.0
    if amt_ratio is not None:
        volume_term = 0.5 * _clip(amt_ratio - 1.0, -1.0, 1.0)
    price_term = 0.0
    if board_ret is not None:
        price_term = 0.5 * _clip(board_ret / 0.03, -1.0, 1.0)
    score = _clip(volume_term + price_term, -1.0, 1.0)

    if board_ret is None:
        return _round(score), "missing_price"
    if score > 0.15:
        tag = "aligned"
    elif amt_ratio is not None and amt_ratio >= 1.2 and board_ret < 0:
        tag = "distribution"
    elif amt_ratio is not None and amt_ratio < 0.8 and board_ret > 0:
        tag = "volume_lag"
    elif score < -0.15:
        tag = "weak"
    else:
        tag = "mixed"
    return _round(score), tag


def _iso_text(value: Any) -> Optional[str]:
    """任意日期文本（YYYYMMDD / ISO）-> ``YYYY-MM-DD``；无效返回 None。"""
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) < 8:
        return None
    return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"


def _stale_days(as_of: Any, date_text: Any) -> Optional[int]:
    """``as_of - date`` 的自然日差；任一无效返回 None。"""
    start = _iso_text(as_of)
    end = _iso_text(date_text)
    if start is None or end is None:
        return None
    try:
        return (date.fromisoformat(start) - date.fromisoformat(end)).days
    except ValueError:
        return None


def build_layer1_flow(
    universe: Mapping[str, Any],
    supply: Optional[Mapping[str, Any]],
    *,
    history: Optional[Mapping[str, Sequence[Mapping[str, Any]]]] = None,
    as_of: Any = None,
) -> dict[str, dict]:
    """构建每个板块的 Layer 1 读数（成交份额、广度、龙头、价量确认）。

    历史 delta 优先：当前份额 − 最近 3/5 条历史均值；无历史时回退
    ``turnover_share − turnover_share_20d``（basis=``20d_baseline``）。所有
    code 均返回完整 key 集合。

    板块当日涨跌幅缺失时，用健康成分股 ``ret_1330`` 中位数兜底
    （``board_ret_basis=members_median``）；仍无则显式缺失。``as_of``
    用于计算历史基座新鲜度（``history_stale_days``），缺省取供数
    ``as_of``。
    """
    supply_map = _mapping(supply)
    sectors = _mapping(supply_map.get("sectors"))
    stocks = _mapping(supply_map.get("stocks"))
    history_map = history or {}
    members_index = _members_index(stocks)
    target_as_of = _iso_text(as_of) or _iso_text(supply_map.get("as_of"))

    result: dict[str, dict] = {}
    for code in sorted(str(item) for item in (universe or {})):
        universe_row = _mapping((universe or {}).get(code))
        supply_row = _mapping(universe_row.get("supply"))
        if not supply_row:
            supply_row = _mapping(sectors.get(code))
        hist_rows = _sort_rows(history_map.get(code, []) or [])

        members = members_index.get(code, [])
        healthy = _healthy_members(members)
        healthy_rets = [
            ret
            for ret in (_finite(row.get("ret_1330")) for row in healthy)
            if ret is not None
        ]

        amt_share = _finite(supply_row.get("turnover_share"))
        share_20d = _finite(supply_row.get("turnover_share_20d"))
        pct60 = _finite(supply_row.get("turnover_share_pct60"))
        today_change = _finite(universe_row.get("today_change"))
        if today_change is None:
            today_change = _finite(supply_row.get("today_change"))
        if today_change is not None:
            board_ret = today_change / 100.0
            board_ret_basis = "supply"
        else:
            member_median = _median(healthy_rets)
            if member_median is not None:
                board_ret = member_median
                board_ret_basis = "members_median"
            else:
                board_ret = None
                board_ret_basis = "missing"
        board_ret_member_count = len(healthy_rets)

        delta3 = _delta_from_history(amt_share, hist_rows, 3)
        delta5 = _delta_from_history(amt_share, hist_rows, 5)
        single_point = len(hist_rows) == 1
        if delta3 is None and amt_share is not None and share_20d is not None:
            delta3 = amt_share - share_20d
            delta3_basis = "20d_baseline"
        else:
            if delta3 is None:
                delta3_basis = "none"
            else:
                delta3_basis = "single_point" if single_point else "history"
        if delta5 is None and amt_share is not None and share_20d is not None:
            delta5 = amt_share - share_20d
            delta5_basis = "20d_baseline"
        else:
            if delta5 is None:
                delta5_basis = "none"
            else:
                delta5_basis = "single_point" if single_point else "history"

        amt_ratio = (
            amt_share / share_20d
            if amt_share is not None and share_20d is not None and share_20d > 0
            else None
        )
        pv_confirm_score, pv_confirm_tag = _pv_score(amt_ratio, board_ret)

        up_count = sum(1 for ret in healthy_rets if ret > 0)
        up_breadth = (
            up_count / float(len(healthy_rets)) if healthy_rets else None
        )

        ranked = sorted(
            (
                (
                    _finite(row.get("avg_amt_20d")) or 0.0,
                    _finite(row.get("ret_1330")) or 0.0,
                    str(row.get("code") or ""),
                )
                for row in healthy
                if _finite(row.get("ret_1330")) is not None
            ),
            key=lambda item: (-item[0], -item[1], item[2]),
        )
        ex_top2_median_ret = _ex_top2_median(healthy_rets, ranked)

        leader_code, leader_ret, _leader_amt = _leader(healthy)
        if leader_code is None or leader_ret is None:
            leader_continuity: Optional[bool] = None
            leader_continuity_basis = "none"
        else:
            recent = hist_rows[-3:]
            if recent:
                same_count = sum(
                    1
                    for row in recent
                    if str(row.get("leader_code") or "") == leader_code
                )
                leader_continuity = same_count >= 2
                leader_continuity_basis = "history"
            else:
                leader_continuity = leader_ret > -0.02
                leader_continuity_basis = "intraday"

        data_available = bool(
            supply_row or members or amt_share is not None or board_ret is not None
        )
        history_rows = len(hist_rows)
        history_latest_date = (
            _iso_text(hist_rows[-1].get("date")) if history_rows else None
        )
        if history_rows >= 2:
            history_basis = "history"
        elif history_rows == 1:
            history_basis = "single_point"
        else:
            history_basis = "none"

        result[code] = {
            "amt_share": _round(amt_share),
            "amt_share_delta_3d": _round(delta3),
            "amt_share_delta_3d_basis": delta3_basis,
            "amt_share_delta_5d": _round(delta5),
            "amt_share_delta_5d_basis": delta5_basis,
            "amt_share_pct_60d": _round(pct60),
            "amt_ratio_20d": _round(amt_ratio),
            "board_ret": _round(board_ret),
            "board_ret_basis": board_ret_basis,
            "board_ret_member_count": int(board_ret_member_count),
            "up_breadth": _round(up_breadth),
            "ex_top2_median_ret": _round(ex_top2_median_ret),
            "leader_continuity_3d": leader_continuity,
            "leader_continuity_basis": leader_continuity_basis,
            "leader_code": leader_code,
            "leader_ret": _round(leader_ret),
            "pv_confirm_score": pv_confirm_score,
            "pv_confirm_tag": pv_confirm_tag,
            "history_rows": int(history_rows),
            "history_latest_date": history_latest_date,
            "history_stale_days": _stale_days(target_as_of, history_latest_date),
            "history_basis": history_basis,
            "member_count": len(members),
            "healthy_count": len(healthy),
            "data_available": data_available,
        }
    return result


# --------------------------------------------------------------------------- #
# 迁移摘要
# --------------------------------------------------------------------------- #
def _migration_delta(layer_row: Mapping[str, Any]) -> tuple[Optional[float], Optional[float], Optional[float]]:
    delta3 = _finite(layer_row.get("amt_share_delta_3d"))
    delta5 = _finite(layer_row.get("amt_share_delta_5d"))
    return delta3, delta5, (delta5 if delta5 is not None else delta3)


def _flow_item(code: str, universe_row: Mapping[str, Any], layer_row: Mapping[str, Any]) -> Optional[dict]:
    delta3, delta5, rank_delta = _migration_delta(layer_row)
    if rank_delta is None:
        return None
    return {
        "code": code,
        "name": str(universe_row.get("name") or code),
        "delta_3d": _round(delta3),
        "delta_5d": _round(delta5),
        "amt_share": _round(_finite(layer_row.get("amt_share"))),
        "_rank": rank_delta,
    }


def _style_label(name: str) -> Optional[str]:
    for label, keywords in _STYLE_KEYWORDS.items():
        if any(keyword in name for keyword in keywords):
            return label
    return None


def build_migration_summary(
    universe: Mapping[str, Any],
    layer1: Mapping[str, Any],
    *,
    leaf_industry_codes: Optional[Iterable[str]] = None,
) -> dict:
    """叶级行业迁移 Top 5 + 风格倾斜 + 覆盖计数。

    - 叶级行业：显式 ``leaf_industry_codes`` 优先，否则 universe 中
      ``type == "industry_t"`` 的板块；
    - 排序用 ``amt_share_delta_5d``，缺失回退 ``amt_share_delta_3d``；
    - 风格倾斜只用同一叶级行业集合，按名称关键词归类后求 delta 代数和，
      最大绝对值为标签，全零/无匹配为 ``均衡``。
    """
    universe_map = universe or {}
    layer1_map = layer1 or {}
    if leaf_industry_codes is not None:
        leaf = {str(code) for code in leaf_industry_codes if str(code or "").strip()}
    else:
        leaf = {
            str(code)
            for code, row in universe_map.items()
            if str(_get(row, "type", "") or "").strip() == "industry_t"
        }

    items: list[dict] = []
    for code in sorted(leaf):
        universe_row = _mapping(universe_map.get(code))
        if not universe_row:
            continue
        item = _flow_item(code, universe_row, _mapping(layer1_map.get(code)))
        if item is not None:
            items.append(item)

    inflow_items = [item for item in items if item["_rank"] > 0]
    outflow_items = [item for item in items if item["_rank"] < 0]
    top_inflow = sorted(inflow_items, key=lambda item: (-item["_rank"], item["code"]))[:5]
    top_outflow = sorted(outflow_items, key=lambda item: (item["_rank"], item["code"]))[:5]

    style_sums = {label: 0.0 for label in _STYLE_KEYWORDS}
    matched = 0
    delta3_count = delta5_count = amt_count = 0
    for code in sorted(universe_map):
        layer_row = _mapping(layer1_map.get(code))
        delta3, delta5, _rank_delta = _migration_delta(layer_row)
        if delta3 is not None:
            delta3_count += 1
        if delta5 is not None:
            delta5_count += 1
        if _finite(layer_row.get("amt_share")) is not None:
            amt_count += 1

    # 风格倾斜与迁徙摘要同口径：只用叶级行业（108）的 delta。
    for code in sorted(leaf):
        universe_row = _mapping(universe_map.get(code))
        layer_row = _mapping(layer1_map.get(code))
        _delta3, _delta5, rank_delta = _migration_delta(layer_row)
        if rank_delta is None:
            continue
        label = _style_label(str(universe_row.get("name") or ""))
        if label is not None:
            style_sums[label] += rank_delta
            matched += 1

    if not any(abs(value) > 0.0 for value in style_sums.values()):
        style_label = "均衡"
    else:
        style_label = max(_STYLE_KEYWORDS, key=lambda label: abs(style_sums[label]))

    def _public(item: dict) -> dict:
        return {key: value for key, value in item.items() if key != "_rank"}

    inflow_public = [_public(item) for item in top_inflow]
    outflow_public = [_public(item) for item in top_outflow]
    return {
        "top_inflow": inflow_public,
        "top_outflow": outflow_public,
        # 计划文档命名别名，供 Node 3 正文/旧消费方直读。
        "top_inflow_industries": inflow_public,
        "top_outflow_industries": outflow_public,
        "style_tilt": {
            **{label: _round(value) for label, value in style_sums.items()},
            "label": style_label,
        },
        "coverage": {
            "universe": len(universe_map),
            "leaf_industries": len(leaf),
            "leaf_with_delta": len(items),
            "with_delta_3d": delta3_count,
            "with_delta_5d": delta5_count,
            "with_amt_share": amt_count,
            "style_matched": matched,
        },
    }
