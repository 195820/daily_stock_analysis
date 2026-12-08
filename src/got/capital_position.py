# -*- coding: utf-8 -*-
"""Node 3 资金位置轴：三类资金的个股级净进出（零 LLM）。

「流向」轴（capital_flow_metrics）回答「板块间资金往哪走」；本模块回答
「**谁的钱**在进出」——按资金类型拆成三条独立真源：

| 类型 | 数据源 | 字段 | 单位 |
|---|---|---|---|
| `leverage` 杠杆盘 | `ak.stock_margin_detail_sse/szse` | 融资余额、融资买入额、净买入(=Δ余额) | 元 → 亿 |
| `institution` 机构 | `ak.stock_lhb_jgmmtj_em` | 机构买入/卖出净额、买卖席位家数 | 元 → 亿 |
| `hot_money` 游资 | 龙虎榜(`efinance.get_daily_billboard`) − 机构 | 营业部净买 = 龙虎榜净买额 − 机构净买 | 元 → 亿 |
| `block_trade` 大宗 | `ak.stock_dzjy_mrtj` | 成交额、成交额加权折溢率 | 万元 → 亿 |

设计约束：
- 每类各自带 `as_of`：两融与大宗是 T+1 披露（滞后一日），龙虎榜/机构是当日。
  `hot_money` 只在龙虎榜日期与机构日期一致时计算（否则 None，不跨日相减）。
- 个股→板块的成分表当前不可得（东财 push2 整域封锁、问财逐板调用太慢），
  故本模块只出**个股级**读数；板块归属由消费方（Phase 2 候选/持仓的 sector 标签）join。
- 任一源失败 → 该类型整体 None，其余类型照常输出；全部失败 → 返回 None。
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any, Optional

import pandas as pd

from src.got.board_constituents import load_board_map, rollup_positions

logger = logging.getLogger(__name__)

# =============================================================================
# 常量
# =============================================================================

YI = 1e8            # 元 → 亿
WAN = 1e4           # 万元 → 亿
MAX_STOCKS = 120     # 落盘个股条数上限（按活跃度降序截断，summary 仍统计全量）
POSITION_TOP_N = 20  # 位置层「杠杆存量方位」落盘只数（按融资余额降序，不受 MAX_STOCKS 限制）
PREV_LOOKBACK_DAYS = 10  # 回溯找上一交易日的最多自然日数

MARGIN_CODE_COLUMNS = ["标的证券代码", "证券代码"]
MARGIN_NAME_COLUMNS = ["标的证券简称", "证券简称"]
MARGIN_BALANCE_COLUMNS = ["融资余额"]
MARGIN_BUY_COLUMNS = ["融资买入额"]
MARGIN_REPAY_COLUMNS = ["融资偿还额"]

BILLBOARD_CODE_COLUMNS = ["股票代码", "代码"]
BILLBOARD_NAME_COLUMNS = ["股票名称", "名称"]
BILLBOARD_NET_COLUMNS = ["龙虎榜净买额"]
BILLBOARD_REASON_COLUMNS = ["上榜原因"]
BILLBOARD_DATE_COLUMNS = ["上榜日期"]

INST_CODE_COLUMNS = ["代码", "股票代码"]
INST_NAME_COLUMNS = ["名称", "股票名称"]
INST_NET_COLUMNS = ["机构买入净额"]
INST_BUY_COLUMNS = ["机构买入总额"]
INST_SELL_COLUMNS = ["机构卖出总额"]
INST_BUY_SEATS_COLUMNS = ["买方机构数"]
INST_SELL_SEATS_COLUMNS = ["卖方机构数"]

BT_CODE_COLUMNS = ["证券代码", "代码"]
BT_NAME_COLUMNS = ["证券简称", "名称"]
BT_DISCOUNT_COLUMNS = ["折溢率"]
BT_AMOUNT_COLUMNS = ["成交总额"]
BT_DEAL_COUNT_COLUMNS = ["成交笔数"]


# =============================================================================
# 工具
# =============================================================================

def _find_column(df: pd.DataFrame, candidates: list[str]) -> Optional[str]:
    """列名匹配：先精确同名，再子串模糊（与 capital_flow_metrics 同口径）。"""
    columns = list(df.columns)
    for candidate in candidates:
        for col in columns:
            if str(col) == candidate:
                return col
    for col in columns:
        text = str(col)
        for candidate in candidates:
            if candidate in text:
                return col
    return None


def _as_float(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number


def _norm_code(value: Any) -> str:
    """证券代码归一化为 6 位字符串（去前后空白/小数点尾巴）。"""
    text = str(value).strip()
    if text.endswith(".0"):
        text = text[:-2]
    if "." in text:  # 600519.SH / 000001.sz
        text = text.split(".", 1)[0]
    return text.zfill(6) if text.isdigit() and len(text) < 6 else text


_FUND_PREFIXES = ("15", "16", "18", "50", "51", "52", "56", "58")
_FUND_NAME_KEYWORDS = ("ETF", "LOF", "基金", "转债")


def is_fund_code(code: str, name: str = "") -> bool:
    """ETF/LOF/债券等非股票标的（两融明细含大量 ETF 标的，对个股方位是噪声）。"""
    text = (name or "").upper()
    if text and any(keyword.upper() in text for keyword in _FUND_NAME_KEYWORDS):
        return True
    return bool(code) and code.startswith(_FUND_PREFIXES)


def _num_series(df: pd.DataFrame, col: Optional[str]) -> list:
    if col is None:
        return [None] * len(df)
    return pd.to_numeric(df[col], errors="coerce").tolist()


def prev_trading_day(as_of: date) -> Optional[date]:
    """as_of 之前最近的交易日（用仓库交易日历；日历不可用返回 None）。"""
    from src.core.trading_calendar import is_market_open

    cursor = as_of - timedelta(days=1)
    for _ in range(PREV_LOOKBACK_DAYS):
        try:
            if is_market_open("cn", cursor):
                return cursor
        except Exception:  # noqa: BLE001 —— 日历异常不阻断位置轴
            return None
        cursor -= timedelta(days=1)
    return None


def trading_days_between(start: Optional[str], end: Optional[str]) -> Optional[int]:
    """``end`` 相对 ``start`` 的交易日间隔（start 不计、end 计）；无法判定返回 None。"""
    if not start or not end:
        return None
    try:
        start_day = date.fromisoformat(start)
        end_day = date.fromisoformat(end)
    except ValueError:
        return None
    if end_day <= start_day:
        return 0
    from src.core.trading_calendar import is_market_open

    cursor = start_day + timedelta(days=1)
    counted = 0
    while cursor <= end_day:
        try:
            if is_market_open("cn", cursor):
                counted += 1
        except Exception:  # noqa: BLE001
            return None
        cursor += timedelta(days=1)
    return counted


# =============================================================================
# 规范化（纯函数，可单测）
# =============================================================================

def _merge_margin_frames(frames: list[tuple[str, Optional[pd.DataFrame]]]) -> dict[str, dict]:
    """SSE/SZSE 两表合并 → {code: {name, balance, buy, repay}}（单位 元）。"""
    rows: dict[str, dict] = {}
    for label, df in frames:
        if not isinstance(df, pd.DataFrame) or df.empty:
            continue
        code_col = _find_column(df, MARGIN_CODE_COLUMNS)
        if code_col is None:
            logger.warning(f"[Node 3 位置] {label} 两融表缺代码列，跳过")
            continue
        name_col = _find_column(df, MARGIN_NAME_COLUMNS)
        balance_col = _find_column(df, MARGIN_BALANCE_COLUMNS)
        buy_col = _find_column(df, MARGIN_BUY_COLUMNS)
        repay_col = _find_column(df, MARGIN_REPAY_COLUMNS)
        names = df[name_col].tolist() if name_col else [""] * len(df)
        for code, name, balance, buy, repay in zip(
            df[code_col].tolist(),
            names,
            _num_series(df, balance_col),
            _num_series(df, buy_col),
            _num_series(df, repay_col),
        ):
            normalized = _norm_code(code)
            if not normalized:
                continue
            rows[normalized] = {
                "name": str(name).strip(),
                "balance": _as_float(balance),
                "buy": _as_float(buy),
                "repay": _as_float(repay),
            }
    return rows


def _billboard_date(df: Optional[pd.DataFrame]) -> Optional[str]:
    """龙虎榜数据实际日期（取 `上榜日期` 列最大值，YYYY-MM-DD）。

    efinance 只返回「最近一次披露」的榜单，无法按日期拉取 → 日期必须从数据本身取，
    不能假定为运行日（否则会把 T-1 的榜单当成 T 的流量）。
    """
    if not isinstance(df, pd.DataFrame) or df.empty:
        return None
    date_col = _find_column(df, BILLBOARD_DATE_COLUMNS)
    if date_col is None:
        return None
    dates: list[str] = []
    for value in df[date_col].tolist():
        text = str(value).strip()[:10]
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            dates.append(text)
        elif len(text) == 8 and text.isdigit():
            dates.append(f"{text[:4]}-{text[4:6]}-{text[6:]}")
    return max(dates) if dates else None


def _norm_billboard(df: Optional[pd.DataFrame]) -> dict[str, dict]:
    """龙虎榜 → {code: {name, net, reason_count}}（同一股多上榜原因取 |净额| 最大行）。"""
    if not isinstance(df, pd.DataFrame) or df.empty:
        return {}
    code_col = _find_column(df, BILLBOARD_CODE_COLUMNS)
    net_col = _find_column(df, BILLBOARD_NET_COLUMNS)
    if code_col is None or net_col is None:
        logger.warning("[Node 3 位置] 龙虎榜缺代码/净买列，跳过")
        return {}
    name_col = _find_column(df, BILLBOARD_NAME_COLUMNS)
    reason_col = _find_column(df, BILLBOARD_REASON_COLUMNS)
    names = df[name_col].tolist() if name_col else [""] * len(df)
    reasons = df[reason_col].tolist() if reason_col else [""] * len(df)
    rows: dict[str, dict] = {}
    for code, name, net, reason in zip(
        df[code_col].tolist(), names, _num_series(df, net_col), reasons
    ):
        normalized = _norm_code(code)
        net_value = _as_float(net)
        if not normalized or net_value is None:
            continue
        prev = rows.get(normalized)
        if prev is None:
            rows[normalized] = {"name": str(name).strip(), "net": net_value, "reason_count": 1,
                                "reason": str(reason).strip()}
        else:
            prev["reason_count"] += 1
            if abs(net_value) > abs(prev["net"]):
                prev["net"] = net_value
                prev["reason"] = str(reason).strip()
    return rows


def _norm_institution(df: Optional[pd.DataFrame]) -> dict[str, dict]:
    """机构买卖统计 → {code: {name, net, buy, sell, buy_seats, sell_seats}}（元）。"""
    if not isinstance(df, pd.DataFrame) or df.empty:
        return {}
    code_col = _find_column(df, INST_CODE_COLUMNS)
    net_col = _find_column(df, INST_NET_COLUMNS)
    if code_col is None or net_col is None:
        logger.warning("[Node 3 位置] 机构统计缺代码/净额列，跳过")
        return {}
    name_col = _find_column(df, INST_NAME_COLUMNS)
    names = df[name_col].tolist() if name_col else [""] * len(df)
    buy_values = _num_series(df, _find_column(df, INST_BUY_COLUMNS))
    sell_values = _num_series(df, _find_column(df, INST_SELL_COLUMNS))
    buy_seats = _num_series(df, _find_column(df, INST_BUY_SEATS_COLUMNS))
    sell_seats = _num_series(df, _find_column(df, INST_SELL_SEATS_COLUMNS))
    rows: dict[str, dict] = {}
    for code, name, net, buy, sell, bseats, sseats in zip(
        df[code_col].tolist(), names, _num_series(df, net_col),
        buy_values, sell_values, buy_seats, sell_seats,
    ):
        normalized = _norm_code(code)
        net_value = _as_float(net)
        if not normalized or net_value is None:
            continue
        prev = rows.get(normalized)
        if prev is not None and abs(prev["net"]) >= abs(net_value):
            continue
        rows[normalized] = {
            "name": str(name).strip(),
            "net": net_value,
            "buy": _as_float(buy),
            "sell": _as_float(sell),
            "buy_seats": _as_float(bseats),
            "sell_seats": _as_float(sseats),
        }
    return rows


def _norm_block_trade(df: Optional[pd.DataFrame]) -> dict[str, dict]:
    """大宗交易 → {code: {name, amount, discount, deals}}；金额万元、折溢率按成交额加权。"""
    if not isinstance(df, pd.DataFrame) or df.empty:
        return {}
    code_col = _find_column(df, BT_CODE_COLUMNS)
    amount_col = _find_column(df, BT_AMOUNT_COLUMNS)
    if code_col is None or amount_col is None:
        logger.warning("[Node 3 位置] 大宗表缺代码/成交额列，跳过")
        return {}
    name_col = _find_column(df, BT_NAME_COLUMNS)
    discount_col = _find_column(df, BT_DISCOUNT_COLUMNS)
    deals_col = _find_column(df, BT_DEAL_COUNT_COLUMNS)
    names = df[name_col].tolist() if name_col else [""] * len(df)
    rows: dict[str, dict] = {}
    for code, name, amount, discount, deals in zip(
        df[code_col].tolist(), names, _num_series(df, amount_col),
        _num_series(df, discount_col), _num_series(df, deals_col),
    ):
        normalized = _norm_code(code)
        amount_value = _as_float(amount)
        if not normalized or amount_value is None:
            continue
        discount_value = _as_float(discount)
        deals_value = _as_float(deals) or 0.0
        prev = rows.get(normalized)
        if prev is None:
            rows[normalized] = {
                "name": str(name).strip(),
                "amount": amount_value,
                "discount": discount_value,
                "deals": deals_value,
                "_weighted": (discount_value or 0.0) * amount_value if discount_value is not None else None,
            }
        else:
            prev["amount"] += amount_value
            prev["deals"] += deals_value
            if discount_value is not None:
                prev["_weighted"] = (prev["_weighted"] or 0.0) + discount_value * amount_value
    for row in rows.values():
        weighted = row.pop("_weighted", None)
        row["discount"] = (
            round(weighted / row["amount"], 4) if weighted is not None and row["amount"] else None
        )
    return rows


# =============================================================================
# 组装（纯函数）
# =============================================================================

def build_position_block(
    *,
    margin: dict[str, dict],
    margin_prev: dict[str, dict],
    billboard: dict[str, dict],
    institution: dict[str, dict],
    block_trade: dict[str, dict],
    as_of: dict[str, Optional[str]],
    flow_date: Optional[date] = None,
    board_map: Optional[dict] = None,
    stock_boards: Optional[dict] = None,
    sse_margin_missing: bool = False,
) -> Optional[dict]:
    """四类规范化记录 → evidence.position。

    跨日契约（本模块的核心不变式）：
    - **位置层**：`leverage.balance` = `as_of["leverage"]` **收盘存量**；`leverage.net` =
      该日**当日增量**（Δ融资余额）。两者都是「起点」侧，描述 flow_date 开盘时的杠杆盘踞。
    - **流量层**：`institution` / `hot_money` / `block_trade` 与板块净额同为**当日流量**。
    - `alignment` 显式给出 position_date / flow_date / lag_trading_days / 禁止相减规则，
      消费方不得把两层的数字直接相减或相加。

    Args:
        margin / margin_prev: 当期 / 上一交易日两融（元）
        billboard / institution: 当日龙虎榜与机构统计（元）
        block_trade: 大宗交易（万元）
        as_of: 各类型数据日期，形如 {"leverage": "2026-11-23", "lhb": ..., ...}
        flow_date: 板块流向（今日快照）的日期，用于算 lag 与写对齐契约
        board_map: `board_constituents.load_board_map()` 的产物；有则把个股读数
            聚合到板块（industry 可加总 / concept 标 overlapping），无则跳过
        stock_boards: ``{stock_code: [board_code, ...]}``（Node 2 314 词表）；有则
            在 **120 条截断之前** 用全量个股聚合 ``boards_by_code``
        sse_margin_missing: 当日 SSE 两融缓存缺失标记（T-1 缓存未刷新）
    """
    stocks: dict[str, dict] = {}

    def _slot(code: str, name: str) -> dict:
        slot = stocks.setdefault(code, {"name": name, "leverage": None, "institution": None,
                                        "hot_money": None, "block_trade": None})
        if not slot["name"] and name:
            slot["name"] = name
        return slot

    leverage_total = 0.0
    leverage_balance_total = 0.0
    fund_excluded = 0
    for code, row in margin.items():
        prev_balance = (margin_prev.get(code) or {}).get("balance")
        balance = row.get("balance")
        if balance is None:
            continue
        if is_fund_code(code, row.get("name", "")):
            fund_excluded += 1
            continue
        net = balance - prev_balance if prev_balance is not None else (
            (row.get("buy") or 0.0) - (row.get("repay") or 0.0)
            if row.get("buy") is not None else None
        )
        if net is None:
            continue
        leverage_total += net
        leverage_balance_total += balance
        _slot(code, row.get("name", ""))["leverage"] = {
            "net": round(net / YI, 4),
            "balance": round(balance / YI, 4),
            "buy": round(row["buy"] / YI, 4) if row.get("buy") is not None else None,
        }

    institution_total = 0.0
    for code, row in institution.items():
        institution_total += row["net"]
        _slot(code, row.get("name", ""))["institution"] = {
            "net": round(row["net"] / YI, 4),
            "buy": round(row["buy"] / YI, 4) if row.get("buy") is not None else None,
            "sell": round(row["sell"] / YI, 4) if row.get("sell") is not None else None,
            "buy_seats": int(row["buy_seats"]) if row.get("buy_seats") is not None else None,
            "sell_seats": int(row["sell_seats"]) if row.get("sell_seats") is not None else None,
        }

    # 游资 = 龙虎榜净买 − 机构净买（同日才相减；缺机构数据时整只票不给游资读数）
    hot_money_total = 0.0
    hot_money_available = as_of.get("lhb") is not None and as_of.get("lhb") == as_of.get("institution")
    if hot_money_available:
        for code, row in billboard.items():
            inst = institution.get(code)
            if inst is None:
                continue
            net = row["net"] - inst["net"]
            hot_money_total += net
            _slot(code, row.get("name", ""))["hot_money"] = {
                "net": round(net / YI, 4),
                "lhb_net": round(row["net"] / YI, 4),
                "reason_count": row.get("reason_count", 1),
            }

    block_trade_total = 0.0
    for code, row in block_trade.items():
        block_trade_total += row["amount"]
        _slot(code, row.get("name", ""))["block_trade"] = {
            "amount": round(row["amount"] / WAN, 4),
            "discount": row.get("discount"),
            "deals": int(row.get("deals") or 0),
        }

    if not stocks:
        return None

    def _activity(slot: dict) -> float:
        total = 0.0
        for key in ("leverage", "institution", "hot_money"):
            value = (slot.get(key) or {}).get("net")
            if value is not None:
                total += abs(value)
        return total + abs((slot.get("block_trade") or {}).get("amount") or 0.0)

    ordered = sorted(stocks.items(), key=lambda kv: _activity(kv[1]), reverse=True)

    # ── 位置层：杠杆存量方位（flow_date 开盘时的盘踞结构），独立于下方 120 条截断 ──
    by_balance = sorted(
        ((code, slot) for code, slot in stocks.items()
         if (slot.get("leverage") or {}).get("balance")),
        key=lambda kv: kv[1]["leverage"]["balance"],
        reverse=True,
    )[:POSITION_TOP_N]
    positions = {
        "leverage": {
            "as_of": as_of.get("leverage"),
            "total_balance": round(leverage_balance_total / YI, 2),
            "top": [
                {
                    "code": code,
                    "name": slot["name"],
                    "balance": slot["leverage"]["balance"],
                    "share": round(slot["leverage"]["balance"] / (leverage_balance_total / YI), 6)
                    if leverage_balance_total else None,
                }
                for code, slot in by_balance
            ],
        },
    }

    # ── 跨日契约：位置层(position_date) 与 流量层(flow_dates) 显式分离，禁止相减 ──
    position_date = as_of.get("leverage")
    board_flow_iso = flow_date.isoformat() if flow_date else None
    flow_dates = {
        label: as_of.get(label)
        for label in ("lhb", "institution", "block_trade")
        if as_of.get(label)
    }
    distinct_flow_dates = sorted(set(flow_dates.values()))
    flow_layer_date = distinct_flow_dates[0] if len(distinct_flow_dates) == 1 else None
    alignment = {
        "position_date": position_date,
        "board_flow_date": board_flow_iso,
        "flow_dates": flow_dates,
        "flow_layer_date": flow_layer_date,
        "lag_trading_days": trading_days_between(position_date, board_flow_iso),
        "flow_lag_trading_days": trading_days_between(flow_layer_date, board_flow_iso),
        "comparable_layers": {
            "position": ["leverage.balance", "leverage.net"],
            "flow": ["institution", "hot_money", "block_trade"],
            "board_flow": ["sector_flow.market_flow"],
        },
        "rule": (
            "两融 T+1 披露：position_date 收盘融资余额 = board_flow_date 的杠杆起点；"
            "leverage.net 是 position_date 当日增量，与 board_flow_date 的板块净额相差"
            " lag_trading_days 个交易日，禁止相减/相加。"
            "flow_dates 给出机构/游资/大宗各自实际日期，与 board_flow_date 不一致时"
            "只能在同一 flow_layer_date 内部互相比较。"
        ),
    }

    # ── 板块级方位：用截断前的全量个股聚合（成分表存在时） ──
    boards = rollup_positions(stocks, board_map) if board_map else None

    # ── Node 2 314 词表口径：截断前全量聚合，避免 120 条上限吞掉小票所在板块 ──
    boards_by_code: dict[str, dict] = {}
    if stock_boards:
        for code, slot in stocks.items():
            for board_code in stock_boards.get(code) or ():
                board_code = str(board_code or "").strip()
                if not board_code:
                    continue
                row = boards_by_code.setdefault(board_code, {
                    "stocks": 0,
                    "leverage_net": 0.0,
                    "leverage_balance": 0.0,
                    "institution_net": 0.0,
                    "institution_buy_count": 0,
                    "institution_sell_count": 0,
                    "institution_buy_amt": 0.0,
                    "institution_sell_amt": 0.0,
                    "hot_money_net": 0.0,
                    "hot_money_count": 0,
                    "block_trade_amount": 0.0,
                    "block_trade_discount_amt": 0.0,
                    "block_trade_count": 0,
                })
                row["stocks"] += 1

                leverage = slot.get("leverage") or {}
                if leverage.get("net") is not None:
                    row["leverage_net"] += leverage["net"]
                if leverage.get("balance") is not None:
                    row["leverage_balance"] += leverage["balance"]

                institution = slot.get("institution") or {}
                inst_net = institution.get("net")
                if inst_net is not None:
                    row["institution_net"] += inst_net
                    if inst_net > 0:
                        row["institution_buy_count"] += 1
                        row["institution_buy_amt"] += inst_net
                    elif inst_net < 0:
                        row["institution_sell_count"] += 1
                        row["institution_sell_amt"] += abs(inst_net)

                hot_money = slot.get("hot_money") or {}
                if hot_money:
                    row["hot_money_count"] += 1
                    if hot_money.get("net") is not None:
                        row["hot_money_net"] += hot_money["net"]

                block_trade = slot.get("block_trade") or {}
                if block_trade:
                    amount = block_trade.get("amount") or 0.0
                    row["block_trade_amount"] += amount
                    discount = block_trade.get("discount")
                    # 折溢率可能以百分比（-5.2）或小数（-0.052）出现 → 统一成百分比
                    discount_pct = (
                        discount * 100.0 if discount is not None and abs(discount) <= 1.0
                        else discount
                    )
                    # 高折价大宗成交额合计：只计折价 ≥5% 的成交额，不乘折价率
                    if discount_pct is not None and discount_pct <= -5.0:
                        row["block_trade_discount_amt"] += amount
                    row["block_trade_count"] += int(block_trade.get("deals") or 0)

        for row in boards_by_code.values():
            for key in ("leverage_net", "leverage_balance", "institution_net",
                        "institution_buy_amt", "institution_sell_amt", "hot_money_net",
                        "block_trade_amount", "block_trade_discount_amt"):
                row[key] = round(row[key], 4)
        boards_by_code = dict(sorted(boards_by_code.items()))

    # 稀缺类型优先保留：龙虎榜/机构/大宗个股数量有限（数十只），若按活跃度截断会被
    # 两融大票挤掉 → 先保这些票，剩余额度再按活跃度补两融-only 的票。
    def _has_rare_type(slot: dict) -> bool:
        return any(slot.get(key) is not None for key in ("institution", "hot_money", "block_trade"))

    rare = [item for item in ordered if _has_rare_type(item[1])]
    rest = [item for item in ordered if not _has_rare_type(item[1])]
    kept = (rare + rest)[:MAX_STOCKS]

    counts = {key: sum(1 for slot in stocks.values() if slot.get(key) is not None)
              for key in ("leverage", "institution", "hot_money", "block_trade")}
    summary = {
        "leverage_net": round(leverage_total / YI, 2) if margin else None,
        "leverage_balance_total": round(leverage_balance_total / YI, 2) if margin else None,
        "institution_net": round(institution_total / YI, 2) if institution else None,
        "hot_money_net": round(hot_money_total / YI, 2) if hot_money_available else None,
        "block_trade_amount": round(block_trade_total / WAN, 2) if block_trade else None,
        "stocks": len(stocks),
    }
    return {
        "stocks": {code: slot for code, slot in kept},
        "positions": positions,
        "summary": summary,
        "coverage": {"stocks_with_data": counts,
                     "fund_excluded": fund_excluded,
                     "truncated": max(0, len(stocks) - len(kept))},
        "as_of": as_of,
        "alignment": alignment,
        "boards": boards,
        "boards_by_code": boards_by_code,
        "sse_margin_missing": bool(sse_margin_missing),
        "board_mapping": (
            f"files:{board_map['path']} ({board_map['meta']['stocks']} 股 / "
            f"{board_map['meta']['boards']} 板, skipped "
            f"{board_map['meta'].get('skipped_non_a', 0)} 非A / "
            f"{board_map['meta'].get('skipped_noise_boards', 0)} 噪声板, "
            f"stale {board_map['meta']['stale_days']}d)"
            if board_map else
            "unavailable: 个股→板块成分表未接入（放 data/board_constituents/stock_board_map.csv "
            "后自动生效；无表时由 Phase 2 用候选/持仓 sector join）"
        ),
    }


# =============================================================================
# IO 编排
# =============================================================================

def _load_sse_margin_cached(day: date) -> Optional[dict]:
    """默认 SSE 两融读取器：只读本地 T-1 缓存，不触网（延迟导入避免循环依赖）。"""
    from src.got.node3.margin_cache import load_sse_margin

    return load_sse_margin(day)


def compute_position_block(
    as_of_day: Optional[date] = None,
    *,
    fetch_margin: Optional[Any] = None,
    fetch_billboard: Optional[Any] = None,
    fetch_institution: Optional[Any] = None,
    fetch_block_trade: Optional[Any] = None,
    flow_date: Optional[date] = None,
    use_board_map: bool = True,
    stock_boards: Optional[dict] = None,
    sse_margin_loader: Optional[Any] = None,
    fetch_sse_inline: bool = False,
) -> Optional[dict]:
    """拉取三类资金并组装修。任一源失败只降级该类型，全失败返回 None。

    ``flow_date`` 是板块流向（今日快照）的日期；缺省取 ``as_of_day``。
    两融固定落在上一交易日（T+1 披露），由 ``alignment`` 显式标注 lag。

    SSE 两融**只读本地 T-1 缓存**（``sse_margin_loader``，缺省
    ``margin_cache.load_sse_margin``），13:30 主链不调用 ``ak.stock_margin_detail_sse``；
    仅 ``fetch_sse_inline=True`` 的手动刷新路径才触网。SZSE 两融仍走 inline 接口。
    """
    day = as_of_day or date.today()
    ymd = day.strftime("%Y%m%d")

    def _trading_day_before(base: Optional[date]) -> Optional[date]:
        if base is None:
            return None
        try:
            return prev_trading_day(base)
        except Exception:  # noqa: BLE001
            return None

    # 两融是 T+1 披露：盘后当天仍取不到当日明细 → 用上一交易日(及其前一日算 Δ余额)
    margin_day = _trading_day_before(day)
    margin_prev_day = _trading_day_before(margin_day)
    margin_ymd = margin_day.strftime("%Y%m%d") if margin_day else None
    margin_prev_ymd = margin_prev_day.strftime("%Y%m%d") if margin_prev_day else None

    margin: dict[str, dict] = {}
    margin_prev: dict[str, dict] = {}
    sse_margin_missing = False
    # 显式 loader / inline 刷新也可单独开启 SSE 缓存读取（不连带 SZSE 网络调用）
    sse_enabled = bool(fetch_margin) or sse_margin_loader is not None or fetch_sse_inline
    if sse_enabled and margin_ymd:
        # ── SSE：T-1 本地缓存（主链零网络）；手动刷新路径才 inline 抓取 ──
        if fetch_sse_inline:
            from src.got.node3 import margin_cache
            try:
                margin = dict(margin_cache.refresh_sse_margin(margin_day) or {})
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[Node 3 位置] SSE 两融手动刷新失败（{margin_ymd}）: {e}")
                margin = {}
            if margin_prev_day:
                try:
                    margin_prev = dict(margin_cache.refresh_sse_margin(margin_prev_day) or {})
                except Exception as e:  # noqa: BLE001
                    logger.warning(
                        f"[Node 3 位置] SSE 两融前一日手动刷新失败（{margin_prev_ymd}）: {e}"
                    )
                    margin_prev = {}
        else:
            loader = sse_margin_loader or _load_sse_margin_cached
            try:
                margin = dict(loader(margin_day) or {})
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[Node 3 位置] SSE 两融缓存读取失败（{margin_ymd}）: {e}")
                margin = {}
            if margin_prev_day:
                try:
                    margin_prev = dict(loader(margin_prev_day) or {})
                except Exception as e:  # noqa: BLE001
                    logger.warning(
                        f"[Node 3 位置] SSE 两融前一日缓存读取失败（{margin_prev_ymd}）: {e}"
                    )
                    margin_prev = {}
        sse_margin_missing = not margin

    if fetch_margin and margin_ymd:
        # ── SZSE：仍走 inline 接口（< 2s，稳定） ──
        margin_df_szse = prev_szse = None
        try:
            import akshare as ak
            margin_df_szse = ak.stock_margin_detail_szse(date=margin_ymd)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Node 3 位置] SZSE 两融明细获取失败（{margin_ymd}）: {e}")
            margin_df_szse = None
        if margin_prev_ymd:
            try:
                import akshare as ak
                prev_szse = ak.stock_margin_detail_szse(date=margin_prev_ymd)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[Node 3 位置] SZSE 两融前一日明细获取失败（{margin_prev_ymd}）: {e}")
                prev_szse = None

        margin.update(_merge_margin_frames([("szse", margin_df_szse)]))
        margin_prev.update(_merge_margin_frames([("szse_prev", prev_szse)]))

    billboard: dict[str, dict] = {}
    billboard_iso: Optional[str] = None
    if fetch_billboard is not None:
        try:
            billboard_df = fetch_billboard()
            billboard = _norm_billboard(billboard_df)
            # efinance 只给「最近一次披露」的榜单 → 日期从数据取，不假定为运行日
            billboard_iso = _billboard_date(billboard_df) or (
                day.isoformat() if billboard else None
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Node 3 位置] 龙虎榜获取失败: {e}")

    # 机构/大宗当日榜单常在收盘后延迟披露：当日取空则回落上一交易日，并记录实际日期。
    def _fetch_with_prev_day(fetch_fn, label: str) -> tuple[dict, Optional[str]]:
        for candidate in (ymd, margin_ymd):
            if not candidate:
                continue
            try:
                rows = _norm_institution(fetch_fn(candidate)) if label == "institution" else (
                    _norm_block_trade(fetch_fn(candidate))
                )
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[Node 3 位置] {label} 获取失败（{candidate}）: {e}")
                continue
            if rows:
                iso = f"{candidate[:4]}-{candidate[4:6]}-{candidate[6:]}"
                return rows, iso
        return {}, None

    institution: dict[str, dict] = {}
    institution_iso: Optional[str] = None
    if fetch_institution is not None:
        institution, institution_iso = _fetch_with_prev_day(fetch_institution, "institution")

    block_trade: dict[str, dict] = {}
    block_trade_iso: Optional[str] = None
    if fetch_block_trade is not None:
        block_trade, block_trade_iso = _fetch_with_prev_day(fetch_block_trade, "block_trade")

    if not (margin or billboard or institution or block_trade):
        return None

    board_map = load_board_map() if use_board_map else None
    if board_map is None:
        logger.info("[Node 3 位置] 未找到个股→板块成分表（data/board_constituents/），板块方位跳过")

    return build_position_block(
        margin=margin,
        margin_prev=margin_prev,
        billboard=billboard,
        institution=institution,
        block_trade=block_trade,
        as_of={
            "leverage": margin_day.isoformat() if (margin and margin_day) else None,
            "lhb": billboard_iso,
            "institution": institution_iso,
            "block_trade": block_trade_iso,
        },
        flow_date=flow_date or day,
        board_map=board_map,
        stock_boards=stock_boards,
        sse_margin_missing=sse_margin_missing,
    )
