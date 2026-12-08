"""Node 3 v2.0 Layer 2：多主体博弈矩阵（零 LLM，纯规则）。

把 ``evidence.position``（机构 / 游资 / 两融 / 大宗）按 314 板块
``board_code`` 聚合，输出每个板块的 T-1 博弈读数与 ``position_game_tag``。

聚合优先读取 ``position['boards_by_code']`` 的板块级汇总行；缺省时按
``supply['stocks'][code]['board_codes']`` 做零名称匹配的个股→板块扇出。
所有金额均为 **亿元**（与 ``capital_position.build_position_block`` 一致），
大宗折溢率为百分数（-5.2 表示折价 5.2%；若绝对值 <= 1 视为小数比例，
-0.052 等价 -5.2%）。

任何非有限值（NaN / Infinity）一律归一为 ``None``，不向下游透出。
"""

from __future__ import annotations

import math
from collections import OrderedDict
from typing import Any, Iterable, Mapping, Optional

__all__ = ["build_layer2_game"]

_MARGIN_GROWTH_3D_LOOKBACK = 3
_BLOCK_DISCOUNT_ALERT_PCT = -5.0
_INST_SELL_AMT_THRESHOLD = -0.5

_ROW_KEY_ALIASES: dict[str, tuple[str, ...]] = {
    "inst_net_buy_count": ("institution_buy_count", "inst_net_buy_count"),
    "inst_net_buy_amt": ("institution_buy_amt", "inst_net_buy_amt"),
    "inst_net_sell_count": ("institution_sell_count", "inst_net_sell_count"),
    "institution_net": ("institution_net",),
    "hot_money_board_count": ("hot_money_count", "hot_money_board_count"),
    "hot_money_net": ("hot_money_net",),
    "hot_money_concentration": ("hot_money_concentration",),
    "margin_balance": ("leverage_balance", "margin_balance"),
    "margin_net": ("leverage_net", "margin_net"),
    "block_trade_discount_amt": ("block_trade_discount_amt",),
    "block_trade_count": ("block_trade_count", "block_trade_deals"),
}


def _finite(value: Any, digits: Optional[int] = None) -> Optional[float]:
    """转 float 并剔除 NaN/Infinity/bool；失败返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    if digits is not None:
        number = round(number, digits)
        if not math.isfinite(number):
            return None
    return number


def _count(value: Any) -> Optional[int]:
    """非负整数化；None/非法值返回 None。"""
    number = _finite(value)
    if number is None or number < 0:
        return None
    return int(round(number))


def _as_int(value: Any, default: int = 0) -> int:
    number = _count(value)
    return default if number is None else number


def _code_str(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return text


def _date_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        try:
            return str(value.isoformat())
        except Exception:  # noqa: BLE001 - 日期对象异常时退回 str
            return str(value)
    text = str(value).strip()
    return text or None


def _row_value(row: Mapping[str, Any], canonical: str) -> Any:
    for key in _ROW_KEY_ALIASES.get(canonical, (canonical,)):
        if key in row:
            return row.get(key)
    return None


def _normalize_discount_pct(discount: Any) -> Optional[float]:
    """折溢率统一为百分数；绝对值 <= 1 的输入按小数比例处理。"""
    value = _finite(discount)
    if value is None:
        return None
    if abs(value) <= 1.0:
        value *= 100.0
    return value


def _format_date_key(value: Any) -> str:
    text = _date_str(value) or ""
    return "".join(ch for ch in text if ch.isdigit())


def _margin_base(
    entries: Optional[Iterable[Mapping[str, Any]]],
    position_date: Optional[str],
) -> Optional[float]:
    """取 close 前约 3 个交易日的板块融资余额（与当前余额同单位）。

    按历史条目位置取倒数第 3 条；若该日余额缺失则返回 ``None``，不向前
    跨越到更早的日期（避免把 5 日增速伪装成 3 日）。
    """
    if not entries:
        return None
    position_key = _format_date_key(position_date)
    ordered: list[tuple[str, Optional[float]]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        date_key = _format_date_key(entry.get("date"))
        if position_key and date_key and date_key == position_key:
            continue
        ordered.append((date_key, _finite(entry.get("margin_balance"))))
    if len(ordered) < _MARGIN_GROWTH_3D_LOOKBACK:
        return None
    ordered.sort(key=lambda item: item[0])
    base = ordered[-_MARGIN_GROWTH_3D_LOOKBACK][1]
    if base is None or base <= 0.0:
        return None
    return base


def _growth(current: Optional[float], base: Optional[float]) -> Optional[float]:
    if current is None or current <= 0.0 or base is None or base <= 0.0:
        return None
    value = current / base - 1.0
    return _finite(value, 6)


def _empty_metrics() -> dict[str, Any]:
    return {
        "position_game_tag": "neutral",
        "inst_net_buy_count": 0,
        "inst_net_buy_amt": None,
        "inst_net_sell_flag": False,
        "inst_net_sell_count": 0,
        "institution_net": None,
        "hot_money_board_count": 0,
        "hot_money_concentration": None,
        "hot_money_net": None,
        "margin_growth_1d": None,
        "margin_growth_3d": None,
        "margin_balance": None,
        "margin_net": None,
        "block_trade_discount_amt": None,
        "block_trade_count": 0,
        "block_trade_discount_alert": False,
        "position_date": None,
        "flow_layer_date": None,
        "stocks": 0,
        "data_available": False,
    }


def _aggregate_members(members: Iterable[tuple[str, Mapping[str, Any]]]) -> dict[str, Any]:
    """从个股 slot 聚合一个板块的四类主体读数。"""
    metrics = _empty_metrics()
    stocks_count = 0
    institution_net = 0.0
    inst_buy_count = 0
    inst_buy_amt = 0.0
    inst_sell_count = 0
    inst_sell_flag = False
    hot_net = 0.0
    hot_abs_total = 0.0
    hot_abs_max = 0.0
    hot_count = 0
    margin_balance = 0.0
    margin_net = 0.0
    has_margin_balance = False
    has_margin_net = False
    discount_amt = 0.0
    discount_alert = False
    block_count = 0
    has_institution = False
    has_hot_money = False
    has_block_trade = False

    for _code, slot in members:
        stocks_count += 1
        if not isinstance(slot, Mapping):
            continue

        institution = slot.get("institution")
        if isinstance(institution, Mapping):
            net = _finite(institution.get("net"))
            if net is not None:
                has_institution = True
                institution_net += net
                if net > 0.0:
                    inst_buy_count += 1
                    inst_buy_amt += net
                elif net < 0.0:
                    inst_sell_count += 1
                buy_seats = _finite(institution.get("buy_seats"))
                sell_seats = _finite(institution.get("sell_seats"))
                seat_imbalance = (
                    net < 0.0
                    and sell_seats is not None
                    and buy_seats is not None
                    and sell_seats > buy_seats
                )
                if net <= _INST_SELL_AMT_THRESHOLD or seat_imbalance:
                    inst_sell_flag = True

        hot_money = slot.get("hot_money")
        if isinstance(hot_money, Mapping):
            net = _finite(hot_money.get("net"))
            if net is not None:
                has_hot_money = True
                hot_net += net
                if abs(net) > 0.0:
                    hot_count += 1
                    weight = abs(net)
                    hot_abs_total += weight
                    if weight > hot_abs_max:
                        hot_abs_max = weight

        leverage = slot.get("leverage")
        if isinstance(leverage, Mapping):
            balance = _finite(leverage.get("balance"))
            net = _finite(leverage.get("net"))
            if balance is not None:
                has_margin_balance = True
                margin_balance += balance
            if net is not None:
                has_margin_net = True
                margin_net += net

        block_trade = slot.get("block_trade")
        if isinstance(block_trade, Mapping):
            amount = _finite(block_trade.get("amount"))
            discount_pct = _normalize_discount_pct(block_trade.get("discount"))
            deals = _count(block_trade.get("deals"))
            if amount is not None or discount_pct is not None or deals is not None:
                has_block_trade = True
                block_count += 1 if deals is None else deals
            if (
                amount is not None
                and amount > 0.0
                and discount_pct is not None
                and discount_pct <= _BLOCK_DISCOUNT_ALERT_PCT
            ):
                discount_amt += amount
                discount_alert = True

    metrics["stocks"] = stocks_count
    if has_institution:
        metrics["inst_net_buy_count"] = inst_buy_count
        metrics["inst_net_buy_amt"] = _finite(inst_buy_amt, 6)
        metrics["inst_net_sell_count"] = inst_sell_count
        metrics["inst_net_sell_flag"] = bool(inst_sell_flag)
        metrics["institution_net"] = _finite(institution_net, 6)
    if has_hot_money:
        metrics["hot_money_board_count"] = hot_count
        metrics["hot_money_net"] = _finite(hot_net, 6)
        if hot_abs_total > 0.0:
            metrics["hot_money_concentration"] = _finite(hot_abs_max / hot_abs_total, 6)
    if has_margin_balance:
        metrics["margin_balance"] = _finite(margin_balance, 6)
    if has_margin_net:
        metrics["margin_net"] = _finite(margin_net, 6)
    if has_block_trade:
        metrics["block_trade_count"] = block_count
        metrics["block_trade_discount_amt"] = _finite(discount_amt, 6) if discount_amt else 0.0
        metrics["block_trade_discount_alert"] = bool(discount_alert)
    metrics["data_available"] = bool(
        has_institution or has_hot_money or has_margin_balance or has_margin_net or has_block_trade
    )
    return metrics


def _apply_board_row(
    metrics: dict[str, Any],
    row: Mapping[str, Any],
    members: list[tuple[str, Mapping[str, Any]]],
) -> dict[str, Any]:
    """用 boards_by_code 汇总行覆盖/补全指标；个股成员仅用于缺失字段。"""
    stock_value = row.get("stocks")
    if isinstance(stock_value, (list, tuple, set, dict)):
        stock_count = len(stock_value)
    else:
        parsed_stock_count = _count(stock_value)
        stock_count = parsed_stock_count if parsed_stock_count is not None else None
    if stock_count is None:
        stock_count = len(members)
    metrics["stocks"] = stock_count

    # 个股级明细（存在时）用于精确判定卖出旗标 / 集中度。
    detail = _aggregate_members(members) if members else None

    for canonical in (
        "inst_net_buy_count",
        "inst_net_buy_amt",
        "inst_net_sell_count",
        "institution_net",
        "hot_money_board_count",
        "hot_money_net",
        "hot_money_concentration",
        "margin_balance",
        "margin_net",
        "block_trade_discount_amt",
        "block_trade_count",
    ):
        raw = _row_value(row, canonical)
        if canonical in (
            "inst_net_buy_count",
            "inst_net_sell_count",
            "hot_money_board_count",
            "block_trade_count",
        ):
            # 保留 None 让个股明细补全；最终输出前统一整型化为 0。
            metrics[canonical] = _count(raw)
        else:
            metrics[canonical] = _finite(raw, 6)

    # 明细可得时，用精确口径补足汇总行未提供的字段。
    if detail is not None:
        for key in (
            "inst_net_buy_count",
            "inst_net_buy_amt",
            "inst_net_sell_count",
            "institution_net",
            "hot_money_board_count",
            "hot_money_net",
            "hot_money_concentration",
            "margin_balance",
            "margin_net",
            "block_trade_count",
            "block_trade_discount_amt",
        ):
            if metrics.get(key) is None and detail.get(key) is not None:
                metrics[key] = detail[key]

    explicit_flag = None
    for key in ("inst_net_sell_flag", "institution_sell_flag"):
        if key in row and row.get(key) is not None:
            explicit_flag = bool(row.get(key))
            break
    if explicit_flag is not None:
        metrics["inst_net_sell_flag"] = explicit_flag
    elif detail is not None and detail.get("institution_net") is not None:
        metrics["inst_net_sell_flag"] = bool(detail.get("inst_net_sell_flag"))
    else:
        sell_count = _count(_row_value(row, "inst_net_sell_count"))
        metrics["inst_net_sell_flag"] = bool(sell_count and sell_count > 0)

    # 大宗高折价必须按「单笔折价 <= -5% 的成交额合计」判定；汇总行的
    # block_trade_discount_amt 口径可能不同（如 amount×折价率），个股明细
    # 可得时以明细为准。
    if detail is not None and detail.get("block_trade_discount_amt") is not None:
        metrics["block_trade_discount_amt"] = detail.get("block_trade_discount_amt")
        metrics["block_trade_count"] = _as_int(detail.get("block_trade_count"))
        metrics["block_trade_discount_alert"] = bool(
            detail.get("block_trade_discount_alert")
        )
        metrics["data_available"] = True
        return metrics

    alert_raw = row.get("block_trade_discount_alert")
    if alert_raw is not None:
        metrics["block_trade_discount_alert"] = bool(alert_raw)
    else:
        amount = metrics.get("block_trade_discount_amt")
        metrics["block_trade_discount_alert"] = bool(amount is not None and amount > 0.0)

    metrics["data_available"] = True
    return metrics


def _game_tag(metrics: Mapping[str, Any]) -> str:
    """GAME TAG RULES（顺序敏感，规则逐字实现）。"""
    margin_growth_1d = _finite(metrics.get("margin_growth_1d")) or 0.0
    margin_growth_3d = _finite(metrics.get("margin_growth_3d")) or 0.0
    inst_net_buy_amt = _finite(metrics.get("inst_net_buy_amt")) or 0.0
    inst_net_buy_count = _as_int(metrics.get("inst_net_buy_count"))
    inst_net_sell_flag = bool(metrics.get("inst_net_sell_flag"))
    hot_money_net = _finite(metrics.get("hot_money_net")) or 0.0
    hot_money_board_count = _as_int(metrics.get("hot_money_board_count"))

    margin_risk = (
        margin_growth_1d >= 0.03 or margin_growth_3d >= 0.08
    ) and (inst_net_buy_amt <= 0.0 or inst_net_sell_flag)
    if margin_risk or (inst_net_sell_flag and margin_growth_1d > 0.01):
        return "margin_chasing_risk"
    if inst_net_buy_count >= 2 and inst_net_buy_amt > 0.0:
        return "inst_led"
    if inst_net_buy_amt > 0.0 and hot_money_net > 0.0 and margin_growth_1d > 0.0:
        return "mixed_resonance"
    if hot_money_board_count >= 2 and inst_net_buy_count <= 1:
        return "hot_money_relay"
    return "neutral"


def build_layer2_game(
    universe: Mapping[str, Mapping[str, Any]],
    position: Optional[Mapping[str, Any]],
    supply: Optional[Mapping[str, Any]],
    *,
    history: Optional[Mapping[str, list[dict]]] = None,
) -> dict[str, dict]:
    """构建 314 板块的 Layer 2 多主体博弈矩阵。

    Parameters
    ----------
    universe:
        ``{board_code: {"code", "name", ...}}``，来自 ``flow_base.resolve_board_universe``。
    position:
        ``CapitalContext.evidence.position``；优先消费 ``boards_by_code``。
    supply:
        Node 2 ``defensive_supply``；``supply["stocks"][code]["board_codes"]`` 是
        个股→板块的唯一映射（零名称匹配）。
    history:
        ``flow_base.load_board_state_history`` 形态（升序），仅用于
        ``margin_growth_3d`` 的余额基准。

    Returns
    -------
    dict[str, dict]
        键为 universe 内全部 ``board_code``（按 code 升序），值为 LAYER2
        契约字典；未命中任何位置轴数据的板块 ``data_available=False``。
    """
    position = position or {}
    supply = supply or {}
    universe = universe or {}

    alignment = position.get("alignment") or {}
    if not isinstance(alignment, Mapping):
        alignment = {}
    as_of = position.get("as_of") or {}
    if not isinstance(as_of, Mapping):
        as_of = {}
    position_date = _date_str(alignment.get("position_date") or as_of.get("leverage"))
    flow_layer_date = _date_str(alignment.get("flow_layer_date"))
    if flow_layer_date is None:
        flow_dates = alignment.get("flow_dates") or {}
        if isinstance(flow_dates, Mapping) and flow_dates:
            distinct = sorted({_date_str(value) for value in flow_dates.values() if value})
            if len(distinct) == 1:
                flow_layer_date = distinct[0]

    stocks = position.get("stocks") or {}
    if not isinstance(stocks, Mapping):
        stocks = {}
    supply_stocks = supply.get("stocks") or {}
    if not isinstance(supply_stocks, Mapping):
        supply_stocks = {}

    boards_by_code_raw = position.get("boards_by_code") or {}
    boards_by_code: dict[str, Mapping[str, Any]] = {}
    if isinstance(boards_by_code_raw, Mapping):
        for key, value in boards_by_code_raw.items():
            if isinstance(value, Mapping):
                boards_by_code[_code_str(key)] = value

    history_by_code: dict[str, list[dict]] = {}
    if isinstance(history, Mapping):
        for key, entries in history.items():
            if isinstance(entries, (list, tuple)):
                history_by_code[_code_str(key)] = list(entries)
            else:
                history_by_code[_code_str(key)] = []

    # 零名称匹配：仅当 boards_by_code 缺行时才需要个股扇出，但明细也用于补全旗标。
    members_by_board: dict[str, list[tuple[str, Mapping[str, Any]]]] = {}
    for stock_code in sorted(stocks, key=lambda item: str(item)):
        slot = stocks.get(stock_code)
        if not isinstance(slot, Mapping):
            slot = {}
        supply_row = supply_stocks.get(stock_code) or supply_stocks.get(str(stock_code))
        if not isinstance(supply_row, Mapping):
            continue
        board_codes = supply_row.get("board_codes") or []
        if not isinstance(board_codes, (list, tuple, set)):
            continue
        for board_code in board_codes:
            board_key = _code_str(board_code)
            if not board_key:
                continue
            members_by_board.setdefault(board_key, []).append((_code_str(stock_code), slot))

    result: "OrderedDict[str, dict]" = OrderedDict()
    for board_code in sorted(universe, key=lambda item: str(item)):
        board_key = _code_str(board_code)
        members = members_by_board.get(board_key, [])
        board_row = boards_by_code.get(board_key)

        if board_row is not None:
            metrics = _apply_board_row(_empty_metrics(), board_row, members)
        else:
            metrics = _aggregate_members(members)

        balance = _finite(metrics.get("margin_balance"))
        net = _finite(metrics.get("margin_net"))
        if net is not None and balance is not None and balance > 0.0:
            metrics["margin_growth_1d"] = _finite(net / balance, 6)
        else:
            metrics["margin_growth_1d"] = None
        base = _margin_base(history_by_code.get(board_key), position_date)
        metrics["margin_growth_3d"] = _growth(balance, base)

        metrics["position_game_tag"] = _game_tag(metrics)
        metrics["position_date"] = position_date
        metrics["flow_layer_date"] = flow_layer_date
        metrics["margin_balance"] = balance
        metrics["margin_net"] = net
        metrics["hot_money_board_count"] = _as_int(metrics.get("hot_money_board_count"))
        metrics["inst_net_buy_count"] = _as_int(metrics.get("inst_net_buy_count"))
        metrics["inst_net_sell_count"] = _as_int(metrics.get("inst_net_sell_count"))
        metrics["block_trade_count"] = _as_int(metrics.get("block_trade_count"))
        metrics["data_available"] = bool(metrics.get("data_available"))
        metrics["inst_net_sell_flag"] = bool(metrics.get("inst_net_sell_flag"))
        metrics["block_trade_discount_alert"] = bool(metrics.get("block_trade_discount_alert"))

        # 固定键顺序，保证归档 diff 稳定。
        result[board_key] = {
            "position_game_tag": metrics["position_game_tag"],
            "inst_net_buy_count": metrics["inst_net_buy_count"],
            "inst_net_buy_amt": metrics["inst_net_buy_amt"],
            "inst_net_sell_flag": metrics["inst_net_sell_flag"],
            "inst_net_sell_count": metrics["inst_net_sell_count"],
            "institution_net": metrics["institution_net"],
            "hot_money_board_count": metrics["hot_money_board_count"],
            "hot_money_concentration": metrics["hot_money_concentration"],
            "hot_money_net": metrics["hot_money_net"],
            "margin_growth_1d": metrics["margin_growth_1d"],
            "margin_growth_3d": metrics["margin_growth_3d"],
            "margin_balance": metrics["margin_balance"],
            "margin_net": metrics["margin_net"],
            "block_trade_discount_amt": metrics["block_trade_discount_amt"],
            "block_trade_count": metrics["block_trade_count"],
            "block_trade_discount_alert": metrics["block_trade_discount_alert"],
            "position_date": metrics["position_date"],
            "flow_layer_date": metrics["flow_layer_date"],
            "stocks": metrics["stocks"],
            "data_available": metrics["data_available"],
        }

    return dict(result)
